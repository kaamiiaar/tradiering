"""Turn detector probe (2026-11-26): why does LiveKit's cloud turn detector (v1) score live phone turns about half as high
as an offline replay of the same audio? This talks to the detector directly (no STT, no VAD, no session), one turn at a
time, so one input can be changed at a time.

  .venv/bin/python scripts/eot_probe.py <turns.json> <out.json> <variant> [variant ...]
  .venv/bin/python scripts/eot_probe.py report <out.json>

What the v1 client sends (livekit/agents/inference/eot/transports.py, 1.8.13): the caller's audio since the last flush
(16 kHz PCM, resampled with AudioResampler QUICK if the frames come at another rate), turn_samples (the turn's length,
counted from the VAD's start of speech), and the text of the LAST assistant message in the chat context, nothing else (no
system prompt, no tools, no tool results, no user text). Each request sent here is logged in out.json ("sent").

Per turn: [lead] + clip + 0.2 s of silence, then a prediction (as LiveKit asks for one after 200 ms of VAD silence), then
a flush (a committed turn). Variants are names joined with "+":
  base         16 kHz 20 ms frames, digital silence before the clip, the real agent line, turn counted from the clip
  r24          the clip as the room gives it on a call: 24 kHz, 50 ms frames (RoomIO's default), so the client resamples
  r48          the same at 48 kHz
  pcmu         the clip through 8 kHz G.711 mu-law and back (the phone leg)
  lead<N>      N seconds of the clip's own line noise (its quietest 20 ms frame, looped) before the clip, unflushed, as on
               a call where Jessa's reply plays while the caller's line is open; turn_samples still from the clip
  echo<N>      N seconds of the agent's own voice at -30 dB before the clip (handset echo), unflushed
  early<N>     turn_samples counted from N seconds before the clip (the turn started early: noise or echo opened it)
  noflush      no flush after the previous turn (the audio keeps piling up)
  noagent      no assistant message
  greet        the greeting ("Hi, thanks for calling ...") as the last assistant message, whatever she said since
  sil<MS>      predict after MS ms of silence instead of 200
  fast         push faster than real time (default real time: the cloud drops a session pushed too fast)
"""
import asyncio, json, os, re, sys, time, wave

import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import envfile; envfile.load()

RATE = 16000
GREETING = "Hi, thanks for calling Brightside Flooring, this is Jessa, Marco's AI assistant. How can I help?"


def read_wav(path: str) -> np.ndarray:
    with wave.open(path) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1, path
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


def resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst:
        return x
    n = int(round(len(x) * dst / src))
    t = np.linspace(0, len(x) - 1, n)
    if dst < src:      # crude low-pass before decimating (a phone leg is band-limited anyway)
        k = int(np.ceil(src / dst)) * 2 + 1
        x = np.convolve(x.astype(np.float32), np.hanning(k) / np.hanning(k).sum(), mode="same")
    return np.interp(t, np.arange(len(x)), x.astype(np.float32)).astype(np.int16)


def mulaw(x: np.ndarray) -> np.ndarray:
    """16 kHz -> 8 kHz G.711 mu-law -> 16 kHz."""
    y = resample(x, RATE, 8000).astype(np.float32) / 32768
    mu = 255.0
    enc = np.sign(y) * np.log1p(mu * np.abs(y)) / np.log1p(mu)
    q = np.round((enc + 1) / 2 * 255) / 255 * 2 - 1           # 8 bits
    dec = np.sign(q) * ((1 + mu) ** np.abs(q) - 1) / mu
    return resample(np.clip(dec * 32768, -32768, 32767).astype(np.int16), 8000, RATE)


def quietest_frame(x: np.ndarray, n: int = 320) -> np.ndarray:
    fr = x[: len(x) // n * n].reshape(-1, n)
    return fr[np.argmin(np.abs(fr.astype(np.float32)).mean(axis=1))]


def parse(variant: str) -> dict:
    o = {"rate": RATE, "frame_ms": 20, "pcmu": False, "lead": 0.0, "echo": 0.0, "early": 0.0, "flush": True,
         "agent": "real", "sil": 0.2, "rt": True, "up": "linear",
         "rtrip": False, "rtripq": False, "dith": 0, "gain": 0}
    for part in variant.split("+"):
        if part == "base":
            continue
        elif part == "r24":
            o.update(rate=24000, frame_ms=50)
        elif part == "r48":
            o.update(rate=48000, frame_ms=50)
        elif part == "pcmu":
            o["pcmu"] = True
        elif m := re.fullmatch(r"(lead|echo|early)([\d.]+)", part):
            o[m[1]] = float(m[2])
        elif part == "noflush":
            o["flush"] = False
        elif part in ("noagent", "greet"):
            o["agent"] = part
        elif m := re.fullmatch(r"sil(\d+)", part):
            o["sil"] = int(m[1]) / 1000
        elif m := re.fullmatch(r"dith(\d+)", part):   # white noise at -N dBFS over everything (no digital silence left)
            o["dith"] = int(m[1])
        elif m := re.fullmatch(r"gain(-?\d+)", part):  # the clip N dB louder or quieter
            o["gain"] = int(m[1])
        elif part == "fast":
            o["rt"] = False
        elif part == "r24h":     # 24 kHz 50 ms frames, upsampled with a proper (HIGH) resampler: the client's QUICK one goes back to 16k
            o.update(rate=24000, frame_ms=50, up="high")
        elif part == "rtrip":    # 16k -> 24k -> 16k both HIGH, pushed at 16 kHz (the client doesn't resample)
            o["rtrip"] = True
        elif part == "rtripq":   # 16k -> 24k HIGH -> 16k QUICK done here, pushed at 16 kHz (the client's QUICK step, by hand)
            o["rtripq"] = True
        else:
            raise SystemExit(f"unknown variant part {part}")
    return o


async def probe(variant: str, turns: list[dict], base: str, agent_audio: dict) -> list[dict]:
    from livekit import rtc
    from livekit.agents import inference, llm
    from livekit.agents.inference.eot import transports

    o = parse(variant)
    sent: list[dict] = []
    orig_send = transports._CloudTransport._send_message

    def spy(self, msg):          # what the client really sends, minus the audio
        kind = msg.WhichOneof("message")
        if kind == "eot_input_chat_context":
            sent.append({"chat_context": [c.text for m in msg.eot_input_chat_context.messages for c in m.content]})
        elif kind == "inference_start":
            sent.append({"turn_samples": msg.inference_start.turn_samples})
        return orig_send(self, msg)

    transports._CloudTransport._send_message = spy
    det = inference.TurnDetector(version="v1")
    stream = det.stream()
    await asyncio.sleep(1.5)     # the websocket and session_created

    def sdk_resample(x: np.ndarray, src: int, dst: int, quality: str) -> np.ndarray:
        r = rtc.AudioResampler(input_rate=src, output_rate=dst, num_channels=1,
                               quality=getattr(rtc.AudioResamplerQuality, quality.upper()))
        n = src // 50
        outs = []
        for i in range(0, len(x), n):
            c = x[i:i + n]
            if len(c) < n:
                c = np.pad(c, (0, n - len(c)))
            outs += [np.frombuffer(bytes(f.data), np.int16) for f in r.push(rtc.AudioFrame(c.tobytes(), src, 1, n))]
        outs += [np.frombuffer(bytes(f.data), np.int16) for f in r.flush()]
        return np.concatenate(outs)[: int(len(x) * dst / src)]

    rng = np.random.default_rng(0)

    async def push(pcm16: np.ndarray):
        if o["gain"]:
            pcm16 = np.clip(pcm16.astype(np.float32) * 10 ** (o["gain"] / 20), -32768, 32767).astype(np.int16)
        if o["dith"]:
            pcm16 = np.clip(pcm16 + rng.normal(0, 32768 * 10 ** (-o["dith"] / 20), len(pcm16)), -32768, 32767).astype(np.int16)
        if o["rtrip"] or o["rtripq"]:
            pcm16 = sdk_resample(sdk_resample(pcm16, RATE, 24000, "high"), 24000, RATE, "quick" if o["rtripq"] else "high")
        if o["rate"] != RATE:
            x = sdk_resample(pcm16, RATE, o["rate"], "high") if o["up"] == "high" else resample(pcm16, RATE, o["rate"])
        else:
            x = pcm16
        n = o["rate"] * o["frame_ms"] // 1000
        t0 = time.monotonic()
        for i in range(0, len(x), n):
            chunk = x[i:i + n]
            if len(chunk) < n:
                chunk = np.pad(chunk, (0, n - len(chunk)))
            stream.push_audio(rtc.AudioFrame(chunk.tobytes(), o["rate"], 1, n))
            if o["rt"]:
                await asyncio.sleep(max(0, t0 + (i + n) / o["rate"] - time.monotonic()))
            elif i % (n * 10) == 0:
                await asyncio.sleep(0)
        await asyncio.sleep(0.05)

    async def one_turn(t: dict):
        clip = read_wav(os.path.join(base, t["wav"]))
        if o["pcmu"]:
            clip = mulaw(clip)
        end = int(t["end"] * RATE) + int(0.05 * RATE)
        clip = np.concatenate([clip[:end], np.zeros(int(o["sil"] * RATE), np.int16)])
        lead = np.zeros(0, np.int16)
        if o["lead"]:
            q = quietest_frame(clip[: int(t["speech"][0][0] * RATE)] if t["speech"][0][0] > 0.05 else clip)
            lead = np.tile(q, int(o["lead"] * RATE) // len(q) + 1)[: int(o["lead"] * RATE)]
        if o["echo"]:
            a = agent_audio.get(t["id"])
            e = (a * 10 ** (-30 / 20)).astype(np.int16) if a is not None else np.zeros(0, np.int16)
            e = e[-int(o["echo"] * RATE):]
            lead = np.concatenate([lead, e]) if len(lead) else e
        if o["early"] and len(lead) < int(o["early"] * RATE):    # something to count the early turn over
            lead = np.concatenate([np.zeros(int(o["early"] * RATE) - len(lead), np.int16), lead])
        if len(lead):
            await push(lead)
        await push(clip)
        # the turn started at the clip's first speech (VAD), or `early` seconds before the clip
        speech0 = t["speech"][0][0]
        elapsed = len(clip) / RATE - speech0 + o["early"]
        stream.on_start_of_turn(time.time() - elapsed)
        ctx = llm.ChatContext.empty()
        ctx.add_message(role="system", content="replay")
        if o["agent"] == "real":
            ctx.add_message(role="assistant", content=t.get("agent") or "How can I help?")
        elif o["agent"] == "greet":
            ctx.add_message(role="assistant", content=GREETING)
        fut = stream.predict(chat_ctx=ctx)
        try:
            ev = await asyncio.wait_for(fut, 5)
            p = round(ev.end_of_turn_probability, 4)
        except asyncio.TimeoutError:
            p = None
        if o["flush"]:
            stream.flush()
        await asyncio.sleep(0.2)
        return p

    out = []
    for t in turns:
        p = None
        for attempt in range(3):
            sent.clear()
            p = await one_turn(t)
            if not (stream.is_fallback or stream.is_degraded):
                break
            p = None      # the cloud failed and the local mini model answered: not comparable; new stream, same turn again
            print(f"{variant} {t['id']}: cloud fell back, retrying on a new stream", flush=True)
            await stream.aclose()
            det = inference.TurnDetector(version="v1")
            stream = det.stream()
            await asyncio.sleep(2.0)
        out.append({"id": t["id"], "variant": variant, "p": p, "sent": list(sent)})
        print(f"{variant:24} {t['id']:16} p {p}  {sent}", flush=True)
    await stream.aclose()
    transports._CloudTransport._send_message = orig_send
    return out


def agent_lines_audio(turns: list[dict], base: str) -> dict:
    """The agent's voice just before each caller turn, from the call recording (mono mix), for the echo variant."""
    out = {}
    calls_dir = os.path.join(os.path.dirname(base), "calls")
    cache = {}
    for t in turns:
        wav = os.path.join(calls_dir, t["call"][-12:] + ".wav")
        if not os.path.exists(wav):
            continue
        if wav not in cache:
            cache[wav] = read_wav(wav)
        pcm = cache[wav]
        a = int(t["at_call_s"] * RATE)
        out[t["id"]] = pcm[max(0, a - 5 * RATE):a]
    return out


async def main(turns_path: str, out_path: str, variants: list[str]):
    import logging
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    from livekit.agents.utils import http_context
    turns = [t for t in json.load(open(turns_path)) if t.get("end_label", "finished") == "finished"]
    base = os.path.dirname(os.path.abspath(turns_path))
    results = json.load(open(out_path)) if os.path.exists(out_path) else {}
    audio = agent_lines_audio(turns, base)
    async with http_context.open():
        for v in variants:
            if v in results:
                continue
            results[v] = await probe(v, turns, base, audio)
            json.dump(results, open(out_path, "w"), indent=1)


def report(out_path: str):
    results = json.load(open(out_path))
    ids = [r["id"] for r in next(iter(results.values()))]
    print("| variant | median | " + " | ".join(i[-8:] for i in ids) + " |")
    for v, rs in results.items():
        ps = [r["p"] for r in rs if r["p"] is not None]
        print(f"| {v} | {np.median(ps):.3f} | " + " | ".join(f"{r['p']:.2f}" if r["p"] is not None else "-" for r in rs) + " |")


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report(sys.argv[2])
    else:
        asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3:]))
