"""STT and turn-taking bake-off on real and simulated caller audio.

  .venv/bin/python scripts/stt_bakeoff.py stt <manifest.json> <out.json> [config ...]
  .venv/bin/python scripts/stt_bakeoff.py eot <eot_manifest.json> <out.json>     (run under each SDK version's venv)
  .venv/bin/python scripts/stt_bakeoff.py segs <audio> [config]                  (transcribe every energy segment, to label a mix)

Each clip is streamed in real time (20 ms frames) from this server to the provider, with 1.5 s of silence after it,
the way a phone call reaches the agent. "Latency" is the time from the clip's last speech sample to the final
transcript that holds its last word. Audio is 16 kHz mono int16 wav.

Configs: nova3 (LiveKit Inference deepgram/nova-3 en-AU, the default), nova3_kt (the same with keyterms),
flux (deepgram/flux-general-en with keyterms; its final is its end of turn), scribe_v3 / scribe_v2 (ElevenLabs
realtime, manual commit 0.3 s after speech; needs a key with the speech_to_text permission),
soniox (Soniox stt-rt-v6 through livekit-plugins-soniox, the business's keyterms as its `context` terms plus a few
general facts) / soniox_nokt (the same with no context). Needs SONIOX_API_KEY (.env)
and the plugin, which is NOT in the main .venv: run it in a scratch venv (livekit-agents==1.8.13 +
livekit-plugins-soniox==1.8.13).
SONIOX_MODEL (default stt-rt-v6), SONIOX_MAX_ENDPOINT_MS (default 500), SONIOX_ENDPOINT_SENS (unset) tune it.
"""
import asyncio, base64, json, os, sys, time, wave

import numpy as np

import envfile; envfile.load()

RATE = 16000
FRAME = RATE // 50          # 20 ms
TAIL_S = 1.5


def read_wav(path: str) -> np.ndarray:
    with wave.open(path) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1, path
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


def speech_end(pcm: np.ndarray) -> float:
    """Seconds into the clip where speech ends (last 20 ms window above -45 dBFS)."""
    n = len(pcm) // FRAME * FRAME
    e = np.sqrt(np.mean((pcm[:n].astype(np.float32) / 32768).reshape(-1, FRAME) ** 2, axis=1))
    loud = np.nonzero(20 * np.log10(e + 1e-9) > -45)[0]
    return (loud[-1] + 1) * FRAME / RATE if len(loud) else len(pcm) / RATE


def make_soniox(config: str, keyterms: list[str], business: dict | None):
    """Soniox through the LiveKit plugin: language hint en, the business's words as context terms (16 kHz pcm_s16le)."""
    if not os.environ.get("SONIOX_API_KEY"):
        raise RuntimeError("SONIOX_API_KEY not set (put it in .env)")
    try:
        from livekit.plugins import soniox
    except ImportError as e:
        raise RuntimeError("livekit-plugins-soniox is not installed in this venv (use the scratch venv, see the docstring)") from e
    ctx = None
    if config == "soniox" and keyterms:
        b = business or {}
        general = [soniox.ContextGeneralItem(k, v) for k, v in (
            ("domain", f"{b.get('trade', 'trade')} business phone enquiries, Australia"),
            ("business name", b.get("name", "")), ("agent name", b.get("receptionist_name", "")),
            ("location", "Melbourne, Victoria, Australia")) if v]
        ctx = soniox.ContextObject(general=general, terms=keyterms)
    opts = dict(model=os.environ.get("SONIOX_MODEL", "stt-rt-v6"), language_hints=["en"], context=ctx,
                max_endpoint_delay_ms=int(os.environ.get("SONIOX_MAX_ENDPOINT_MS", "500")))
    if os.environ.get("SONIOX_ENDPOINT_SENS"):
        opts["endpoint_sensitivity"] = float(os.environ["SONIOX_ENDPOINT_SENS"])
    return soniox.STT(params=soniox.STTOptions(**opts))


async def run_livekit(config: str, pcm: np.ndarray, keyterms: list[str], business: dict | None = None) -> dict:
    from livekit import rtc
    from livekit.agents import inference, stt as lkstt
    kw = {}
    if config in ("nova3_kt", "flux") and keyterms:
        kw["extra_kwargs"] = {"keyterm": keyterms}
    if config.startswith("soniox"):
        s = make_soniox(config, keyterms, business)
    elif config == "flux":
        s = inference.STT("deepgram/flux-general-en", **kw)
    else:
        s = inference.STT("deepgram/nova-3", language="en-AU", **kw)
    stream = s.stream()
    finals: list[tuple[float, str]] = []
    first_interim = [None]
    t0 = [0.0]

    async def reader():
        async for ev in stream:
            if ev.type == lkstt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives and ev.alternatives[0].text.strip():
                finals.append((time.monotonic() - t0[0], ev.alternatives[0].text.strip()))
            elif ev.type == lkstt.SpeechEventType.INTERIM_TRANSCRIPT and first_interim[0] is None:
                first_interim[0] = time.monotonic() - t0[0]

    rt = asyncio.create_task(reader())
    audio = np.concatenate([pcm, np.zeros(int(TAIL_S * RATE), np.int16)])
    t0[0] = time.monotonic()
    for i in range(0, len(audio), FRAME):
        chunk = audio[i:i + FRAME]
        if len(chunk) < FRAME:
            chunk = np.pad(chunk, (0, FRAME - len(chunk)))
        stream.push_frame(rtc.AudioFrame(chunk.tobytes(), RATE, 1, FRAME))
        target = t0[0] + (i + FRAME) / RATE
        await asyncio.sleep(max(0, target - time.monotonic()))
    stream.end_input()
    try:
        await asyncio.wait_for(rt, 6)
    except asyncio.TimeoutError:
        rt.cancel()
    await stream.aclose()
    await s.aclose()
    return {"finals": finals}


async def run_scribe(model: str, pcm: np.ndarray, keyterms: list[str]) -> dict:
    import aiohttp
    from urllib.parse import quote
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    q = f"model_id={model}&audio_format=pcm_16000&commit_strategy=manual&language_code=en"
    q += "".join(f"&keyterms={quote(k)}" for k in keyterms[:50])
    finals: list[tuple[float, str]] = []
    end = speech_end(pcm)
    async with aiohttp.ClientSession() as http:
        async with http.ws_connect(f"wss://api.elevenlabs.io/v1/speech-to-text/realtime?{q}", headers={"xi-api-key": key}) as ws:
            first = await ws.receive_json()
            if first.get("message_type") != "session_started":
                return {"finals": [], "error": str(first)[:200]}
            t0 = time.monotonic()

            async def reader():
                async for m in ws:
                    d = json.loads(m.data)
                    if d.get("message_type") == "committed_transcript" and d.get("text", "").strip():
                        finals.append((time.monotonic() - t0, d["text"].strip()))

            rt = asyncio.create_task(reader())
            audio = np.concatenate([pcm, np.zeros(int(TAIL_S * RATE), np.int16)])
            committed = False
            for i in range(0, len(audio), FRAME):
                chunk = audio[i:i + FRAME]
                commit = not committed and (i + FRAME) / RATE >= end + 0.3
                committed = committed or commit
                await ws.send_json({"message_type": "input_audio_chunk", "audio_base_64": base64.b64encode(chunk.tobytes()).decode(),
                                    "commit": bool(commit), "sample_rate": RATE})
                await asyncio.sleep(max(0, t0 + (i + FRAME) / RATE - time.monotonic()))
            await asyncio.sleep(2.5)
            rt.cancel()
    return {"finals": finals}


async def transcribe(config: str, pcm: np.ndarray, keyterms: list[str], business: dict | None = None) -> dict:
    if config.startswith("scribe"):
        r = await run_scribe("scribe_v3_live" if config == "scribe_v3" else "scribe_v2_realtime", pcm, keyterms)
    else:
        r = await run_livekit(config, pcm, keyterms, business)
    end = speech_end(pcm)
    r["text"] = " ".join(t for _, t in r["finals"])
    # time from the end of speech to the last final that arrived after it (the one holding the last word)
    after = [t for t, _ in r["finals"] if t >= end]
    r["latency_s"] = round(after[-1] - end, 3) if after else (round(r["finals"][-1][0] - end, 3) if r["finals"] else None)
    return r


async def cmd_stt(manifest: str, out: str, configs: list[str]) -> None:
    clips = json.load(open(manifest))
    base = os.path.dirname(manifest)
    results = json.load(open(out)) if os.path.exists(out) else {}
    sem = asyncio.Semaphore(int(os.environ.get("BAKEOFF_PARALLEL", "4")))   # LiveKit Inference: 5 STT streams per project, shared with live calls (each uses 1)

    async def one(c, cfg):
        k = f"{c['id']}|{cfg}"
        if k in results:
            return
        async with sem:
            pcm = read_wav(os.path.join(base, c["wav"]))
            try:
                r = await transcribe(cfg, pcm, c.get("keyterms", []), c.get("business"))
            except Exception as e:
                r = {"text": "", "error": f"{type(e).__name__}: {e}"[:300], "latency_s": None}
            results[k] = {"id": c["id"], "config": cfg, **r}
            print(f"{cfg:9} {c['id']:28} {r.get('latency_s')}  {r['text'][:90]}", flush=True)
            json.dump(results, open(out, "w"), indent=1)

    await asyncio.gather(*(one(c, cfg) for c in clips for cfg in configs))


async def cmd_segs(path: str, config: str) -> None:
    pcm = read_wav(path)
    n = len(pcm) // FRAME * FRAME
    db = 20 * np.log10(np.sqrt(np.mean((pcm[:n].astype(np.float32) / 32768).reshape(-1, FRAME) ** 2, axis=1)) + 1e-9)
    segs, s, gap = [], None, 0
    for i, loud in enumerate(db > -40):
        if loud:
            s = i if s is None else s
            gap = 0
        elif s is not None:
            gap += 1
            if gap > 25:
                segs.append((s, i - gap + 1)); s, gap = None, 0
    if s is not None:
        segs.append((s, len(db)))
    for a, b in segs:
        if b - a < 6:
            continue
        a0, b0 = max(0, a * FRAME - 3200), min(len(pcm), b * FRAME + 3200)
        r = await transcribe(config, pcm[a0:b0], [])
        print(f"{a0 / RATE:7.2f} {b0 / RATE:7.2f}  {r['text']}", flush=True)


# ------------------------------------------------------------------ turn detector (v1 on SDK 1.8.9 vs v1.1 on 1.8.13)
async def cmd_eot(manifest: str, out: str) -> None:
    """For each clip, stream it to the cloud turn detector the way AudioRecognition does (start of turn at the first
    speech, a prediction 0.2 s into the silence after each pause), with the agent's last line in the chat context.
    Records the probability at every pause and the unlikely threshold, so the endpointing delay can be worked out:
    probability under the threshold -> max_delay (2.5 s), else min_delay."""
    import livekit.agents as la
    from livekit import rtc
    from livekit.agents import inference, llm
    clips = json.load(open(manifest))
    base = os.path.dirname(manifest)
    det = inference.TurnDetector(version="v1", local_fallback=False)
    thr = await det.unlikely_threshold(None)
    results = []
    for c in clips:
        pcm = read_wav(os.path.join(base, c["wav"]))
        st = det.stream()
        ctx = llm.ChatContext()
        if c.get("agent"):
            ctx.add_message(role="assistant", content=c["agent"])
        n = len(pcm) // FRAME * FRAME
        db = 20 * np.log10(np.sqrt(np.mean((pcm[:n].astype(np.float32) / 32768).reshape(-1, FRAME) ** 2, axis=1)) + 1e-9)
        loud = db > -42
        audio = np.concatenate([pcm[:n], np.zeros(RATE, np.int16)])
        flags = np.concatenate([loud, np.zeros(50, bool)])
        started, silent, preds, futs = False, 0, [], []
        t0 = time.monotonic()
        for i, fl in enumerate(flags):
            st.push_audio(rtc.AudioFrame(audio[i * FRAME:(i + 1) * FRAME].tobytes(), RATE, 1, FRAME))
            if fl:
                if not started:
                    started = True
                    st.on_start_of_turn(time.time())
                silent = 0
            elif started:
                silent += 1
                if silent == 10:                      # 200 ms of silence: AudioRecognition asks for a prediction
                    fut = st.predict(chat_ctx=ctx if c.get("agent") else None)
                    futs.append((round(i * FRAME / RATE, 2), fut))
            await asyncio.sleep(max(0, t0 + (i + 1) * FRAME / RATE - time.monotonic()))
        for at, fut in futs:
            try:
                ev = await asyncio.wait_for(fut, 3)
                preds.append({"at": at, "p": round(ev.end_of_turn_probability, 4)})
            except Exception as e:
                preds.append({"at": at, "p": None, "err": type(e).__name__})
        await st.aclose()
        results.append({"id": c["id"], "kind": c["kind"], "preds": preds, "threshold": thr})
        print(la.__version__, c["id"], c["kind"], thr, [p["p"] for p in preds], flush=True)
    json.dump({"sdk": la.__version__, "threshold": thr, "clips": results}, open(out, "w"), indent=1)


async def main(argv: list[str]) -> None:
    from livekit.agents.utils import http_context
    async with http_context.open():
        if argv[0] == "stt":
            await cmd_stt(argv[1], argv[2], argv[3:] or ["nova3", "nova3_kt", "flux"])
        elif argv[0] == "segs":
            await cmd_segs(argv[1], argv[2] if len(argv) > 2 else "nova3")
        elif argv[0] == "eot":
            await cmd_eot(argv[1], argv[2])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
