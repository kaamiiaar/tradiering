"""Live test call: a simulated caller joins a LiveKit room, the real agent (agent.py dev, running) answers,
and both sides are recorded on one timeline, so you hear the real turn-taking and latency.

  .venv/bin/python tools/live_test.py "<what the caller wants>" <name>     -> out/live/<name>.wav + .txt

`run_call()` is also what tools/compare.py uses: it takes a caller persona (fixed facts), can make the caller talk over the
agent mid-sentence, and returns the transcript, the reply gaps and how fast the agent stopped talking.
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import asyncio, os, sys, time, json, wave, urllib.request
import numpy as np
import audioutil
from livekit import rtc, api
from google import genai
from google.genai import types

RATE = 24000
CALLER_VOICE = "aGkVQvWUZi16EH8aZJvT"  # ElevenLabs "Steve - Australian Male"
CALLER_MODELS = ["gemini-3.5-flash", "gemini-3.8-flash"]

import envfile; envfile.load()


# The AI caller's voice, kept free so testing stays cheap: edge-tts en-AU by
# default; CALLER_TTS=eleven for ElevenLabs "Steve" (costs credits; only when testing how the caller sounds matters).
CALLER_TTS = os.environ.get("CALLER_TTS", "edge").strip().lower()
CALLER_EDGE_VOICE = os.environ.get("CALLER_EDGE_VOICE", "en-AU-WilliamMultilingualNeural")
EDGE_TTS = os.environ.get("EDGE_TTS_BIN") or audioutil.edge_bin() or "edge-tts"


def _edge_tts(text: str) -> np.ndarray:
    """Microsoft Edge's free read-aloud voice through the edge-tts CLI (mp3), decoded to 24 kHz mono int16 with PyAV."""
    import subprocess, tempfile, av
    with tempfile.TemporaryDirectory(prefix="caller-tts-") as d:
        mp3 = os.path.join(d, "line.mp3")
        subprocess.run([EDGE_TTS, "--voice", CALLER_EDGE_VOICE, "--text", text, "--write-media", mp3],
                       check=True, capture_output=True, timeout=60)
        out = []
        with av.open(mp3) as f:
            rs = av.AudioResampler(format="s16", layout="mono", rate=RATE)
            for frame in f.decode(audio=0):
                for r in rs.resample(frame):
                    out.append(r.to_ndarray().reshape(-1))
            for r in rs.resample(None):
                out.append(r.to_ndarray().reshape(-1))
    pcm = np.concatenate(out).astype(np.int16) if out else np.zeros(0, np.int16)
    return (pcm * 0.8).astype(np.int16)


def caller_tts(text: str) -> np.ndarray:
    if CALLER_TTS != "eleven":
        return _edge_tts(text)
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{CALLER_VOICE}?output_format=pcm_24000",
        data=json.dumps({"text": text, "model_id": "eleven_flash_v2_5"}).encode(),
        headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"], "content-type": "application/json"})
    return (np.frombuffer(urllib.request.urlopen(req).read(), np.int16) * 0.6).astype(np.int16)   # TTS comes in near full scale


async def run_call(scenario: str, name: str, *, persona: str | None = None, interrupt: dict | None = None,
                   out_dir: str = "out/live", room_prefix: str = "test", max_turns: int = 12,
                   agent_name: str | None = None, metadata: str | None = None,
                   url: str | None = None, join_token: str | None = None, opening: str | None = None) -> dict:
    """One simulated call. persona: the caller's full instructions (overrides the default plumber caller).
    interrupt: {"reply": 2, "after_s": 1.2, "line": "..."}: during the agent's 2nd utterance, 1.2 s after it starts, the
    caller starts this line over it. Returns room, transcript, gaps, interrupt result, wav path and the call length."""
    room_name = f"{room_prefix}-{name}-{int(time.time())}"
    token = api.AccessToken().with_identity("caller").with_name("Caller").with_grants(api.VideoGrants(room_join=True, room=room_name))
    agent_name = agent_name or os.environ.get("AGENT_NAME")   # passed in when several calls run at once (tools/compare.py --parallel)
    if agent_name:   # test against my own worker: explicit dispatch in the token (also stops the unnamed worker auto-joining)
        token = token.with_room_config(api.RoomConfiguration(agents=[api.RoomAgentDispatch(
            agent_name=agent_name, metadata=metadata if metadata is not None else os.environ.get("BUSINESS_META", ""))]))
    token = join_token or token.to_jwt()     # join_token/url: someone else's LiveKit room (a competitor's public test call)
    room = rtc.Room()
    gone = asyncio.Event()                          # set when the agent hangs up (room deleted / disconnected)
    room.on("disconnected", lambda *a: gone.set())
    t0 = time.monotonic()
    rec = np.zeros(RATE * 360, np.int32)          # 6 minutes max, both sides mixed
    paused = [0.0, None]                            # total paused seconds, pause start
    pos = lambda: int((time.monotonic() - t0 - paused[0]) * RATE)
    cursor = {"agent": 0, "caller": 0}

    def write(who: str, x: np.ndarray):
        # keep each side's audio contiguous (no clicks from network jitter); jump ahead only after a real gap
        i = pos()
        c = cursor[who] if abs(i - cursor[who]) < RATE // 5 else i
        if c + len(x) > len(rec):
            return
        rec[c:c + len(x)] += x
        cursor[who] = c + len(x)
    agent_last_voice = [0.0]                       # monotonic time of last loud agent audio
    first_voice = [0.0]                            # ... and when the current utterance started
    first_word = [0.0]                             # the agent's very first loud audio of the call (time to first word)
    loud_times: list[float] = []                   # every loud agent frame, to see when it stopped talking
    agent_spoke = asyncio.Event()
    waiting_since = [None]; gaps: list[float] = []; gap_kinds: list[str] = []
    kind = ['normal']
    agent_text: list[str] = []

    async def record_agent(track):
        async for ev in rtc.AudioStream(track, sample_rate=RATE, num_channels=1):
            x = np.frombuffer(ev.frame.data, np.int16)
            write("agent", x)
            if np.abs(x).mean() > 300:
                now = time.monotonic()
                if not agent_spoke.is_set():
                    first_voice[0] = now
                if not first_word[0]:
                    first_word[0] = now
                agent_last_voice[0] = now; agent_spoke.set(); loud_times.append(now)
                if waiting_since[0] is not None:
                    gaps.append(time.monotonic() - waiting_since[0]); gap_kinds.append(kind[0]); waiting_since[0] = None

    @room.on("track_subscribed")
    def _on_track(track, pub, participant):
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            asyncio.ensure_future(record_agent(track))

    def _on_text(reader, identity):
        async def read():
            try:
                txt = await reader.read_all()
            except Exception:       # the call ended mid-stream
                return
            if identity != "caller" and txt.strip() and reader.info.attributes.get("lk.transcription_final") == "true":
                agent_text.append(txt.strip())
        asyncio.ensure_future(read())
    room.register_text_stream_handler("lk.transcription", _on_text)

    t_join = time.monotonic()
    await room.connect(url or os.environ["LIVEKIT_URL"], token)
    print("room:", room_name, flush=True)
    source = rtc.AudioSource(RATE, 1, queue_size_ms=100)  # small queue so timings are real
    await room.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("mic", source),
                                               rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

    queue: asyncio.Queue = asyncio.Queue()

    async def sender():
        """One task owns the mic: caller speech when queued, otherwise silence, in real time."""
        silence = np.zeros(240, np.int16)
        while True:
            try:
                chunk, done = queue.get_nowait()
            except asyncio.QueueEmpty:
                chunk, done = silence, None
            if done is None and chunk is not silence:
                pass
            if chunk is not silence: write("caller", (chunk // 2))   # caller at half volume so the mix never clips
            await source.capture_frame(rtc.AudioFrame(chunk.tobytes(), RATE, 1, 240))
            if done is not None:
                done.set()

    async def say(samples: np.ndarray):
        last = None
        for k in range(0, len(samples), 240):
            chunk = samples[k:k + 240]
            if len(chunk) < 240: chunk = np.pad(chunk, (0, 240 - len(chunk)))
            last = asyncio.Event() if k + 240 >= len(samples) else None
            queue.put_nowait((chunk, last))
        if last: await last.wait()

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    caller_sys = persona or (f"You are a man ringing a plumber. Situation: {scenario}. Reply with ONLY your next spoken line, short, "
                  "natural Australian speech. Make up a male first name (never Dave), a Melbourne suburb, mobile 0412 345 678. "
                  "When the receptionist has wrapped up or said goodbye, reply with exactly END.")
    transcript, turn_ends = [], []
    int_result: dict | None = None
    n_reply = 0
    hung_up = False
    filler = asyncio.ensure_future(sender())
    try:
        if opening:                     # agents that wait for the caller to speak first
            await asyncio.sleep(2.0)
            print("C:", opening, flush=True)
            transcript.append(("Caller", opening))
            await say(await asyncio.to_thread(caller_tts, opening))
            turn_ends.append(time.monotonic()); waiting_since[0] = time.monotonic()
        for turn in range(max_turns):
            n_reply += 1
            cut_in = interrupt if interrupt and interrupt["reply"] == n_reply else None
            cut_audio = await asyncio.to_thread(caller_tts, cut_in["line"]) if cut_in else None
            # wait for the agent to speak and then go quiet for 1.2 s
            ws = [asyncio.ensure_future(agent_spoke.wait()), asyncio.ensure_future(gone.wait())]
            await asyncio.wait(ws, timeout=30, return_when=asyncio.FIRST_COMPLETED)
            for w in ws: w.cancel()
            if not agent_spoke.is_set():
                break
            if cut_in:
                # the caller talks over the agent, mid-sentence
                await asyncio.sleep(max(0.0, first_voice[0] + cut_in["after_s"] - time.monotonic()))
                said = " ".join(agent_text); agent_text.clear()
                print("R (cut off):", said, flush=True)
                transcript.append(("Receptionist (talked over)", said))
                print("C (interrupting):", cut_in["line"], flush=True)
                transcript.append(("Caller", cut_in["line"]))
                t_int = time.monotonic()
                await say(cut_audio)
                dur = len(cut_audio) / RATE
                # the agent's talking after the cut-in, as [start, end] seconds from the cut-in (pauses under 0.4 s merged)
                segs: list[list[float]] = []
                for t in (t for t in loud_times if t >= t_int):
                    if segs and t - segs[-1][1] < 0.4:
                        segs[-1][1] = t
                    else:
                        segs.append([t, t])
                segs = [[round(a - t_int, 2), round(b - t_int, 2)] for a, b in segs]
                # it yielded if its first stretch of talking ended before the caller's line did
                stopped = bool(segs) and segs[0][1] < dur - 0.2
                int_result = {"yielded": stopped, "yield_s": segs[0][1] if stopped else None,
                              "caller_line_s": round(dur, 2), "agent_segments": segs[:4]}
                agent_spoke.clear(); kind[0] = "after_interrupt"
                turn_ends.append(time.monotonic()); waiting_since[0] = time.monotonic()
                continue
            while time.monotonic() - agent_last_voice[0] < 1.2:
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.3)
            said = " ".join(agent_text); agent_text.clear(); agent_spoke.clear()
            paused[1] = time.monotonic()   # caller 'thinking' time is not part of the call
            transcript.append(("Receptionist", said))
            print("R:", said, flush=True)
            if gone.is_set():
                print("(agent hung up)", flush=True); hung_up = True; break
            hist = "\n".join(f"{w}: {t}" for w, t in transcript)
            line = "END"
            for m in CALLER_MODELS:
                try:
                    r = await client.aio.models.generate_content(model=m, contents=hist,
                        config=types.GenerateContentConfig(system_instruction=caller_sys))
                    line = (r.text or "END").strip(); break
                except Exception:
                    await asyncio.sleep(1)
            if line.startswith("END"):
                break
            print("C:", line, flush=True)
            transcript.append(("Caller", line))
            audio = await asyncio.to_thread(caller_tts, line)
            paused[0] += max(0.0, time.monotonic() - paused[1] - 0.5); paused[1] = None  # leave a natural 0.5 s
            await say(audio)
            kind[0] = "normal"
            turn_ends.append(time.monotonic()); waiting_since[0] = time.monotonic()
        await asyncio.sleep(1.5)
        hung_up = hung_up or gone.is_set()
    finally:
        filler.cancel()
        await room.disconnect()
    end = max(cursor.values())
    first = int(np.argmax(np.abs(rec[:end]) > 300))
    start = max(0, first - RATE // 2)                # trim the dead air while the call connects
    os.makedirs(out_dir, exist_ok=True)
    wav = os.path.join(out_dir, f"{name}.wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(np.clip(rec[start:end], -32768, 32767).astype(np.int16).tobytes())
    secs = (end - start) / RATE
    open(os.path.join(out_dir, f"{name}.txt"), "w").write("\n".join(f"{w}: {t}" for w, t in transcript) + "\n")
    fw = round(first_word[0] - t_join, 2) if first_word[0] else None
    print("saved", wav, f"{secs:.0f}s", "first word (s):", fw, "reply gaps (s):", [round(g, 2) for g in gaps])
    open(os.path.join(out_dir, f"{name}.txt"), "a").write(f"\nFirst word after joining (seconds): {fw}\n"
                                                         f"Reply gaps after the caller stops (seconds): {[round(g, 2) for g in gaps]}\n")
    return {"room": room_name, "wav": wav, "seconds": round(secs, 1), "transcript": transcript, "gaps": [round(g, 2) for g in gaps],
            "gap_kinds": gap_kinds, "interrupt": int_result, "agent_hung_up": hung_up,
            "first_word_s": round(first_word[0] - t_join, 2) if first_word[0] else None}


async def main(scenario: str, name: str):
    await run_call(scenario, name)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
