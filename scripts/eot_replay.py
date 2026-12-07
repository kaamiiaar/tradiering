"""End-of-turn replay on real call recordings (2026-11-26): would Deepgram Flux's own end of turn answer callers faster
than nova-3 + LiveKit's turn detector, without cutting them off mid-sentence?

  .venv/bin/python scripts/eot_replay.py cut <call.json> <call.wav> <segs.txt> <out_dir>      caller turns -> wavs + turns.json
  .venv/bin/python scripts/eot_replay.py run <turns.json> <out.json> <setup> [setup ...]        replay (real time, costs cents)
  .venv/bin/python scripts/eot_replay.py report <turns.json> <out.json>                       tables (markdown)

cut: the call recording is one mono mix (callaudio.py). segs.txt is `stt_bakeoff.py segs <call.wav>` (every energy segment
transcribed by nova-3); a segment is Jessa's when its text matches one of her lines in the call record, else the caller's.
A caller turn is the caller's audio from the end of Jessa's line to the start of her next one, with its own pauses kept,
the trailing silence cut and 0.3 s of lead-in. Pauses (>= 0.2 s under -45 dBFS) inside a turn are listed in turns.json with
a label to fill in by hand: "mid" (mid-sentence: committing here cuts the caller off), "between" (between two complete
sentences of the same turn: committing here talks over them, a softer cut-off). The turn's end is "finished".

run: each call is one real AgentSession (silero VAD, LiveKit Inference STT, the setup's turn detection and endpointing, as
agent.make_session builds it) fed the caller turns in order through a fake mic in real time, each followed by 6 s of
silence; before each turn Jessa "says" her line from the call (silent audio through a fake speaker, so it is in the
chat context for the turn detector and LiveKit's dynamic endpointing sees agent speech between turns, as on a call). No LLM, no TTS: the moment
a turn is committed (Agent.on_user_turn_completed) is recorded and the reply stopped. Setups:
  current           nova-3 en-AU + keyterms, inference.TurnDetector v1, endpointing dynamic max 2.5 s (prod, 2026-11-26)
  fast              the same with max 1.2 s and unlikely_threshold 0.2 (tried live and rolled back, 2026-11-26)
  gate / gate_fast  current / max 1.2 s with EOT_GATE on (eot_gate.py: the detector gets a 0.5 s pre-roll, not the wait)
EOT_MIC_RATE=24000 feeds the session 24 kHz 50 ms frames, as RoomIO does on a call (default 16 kHz 20 ms).
  flux / flux<NN>   deepgram/flux-general-en + keyterms, turn_detection "stt", eot_threshold 0.NN (Deepgram default 0.7),
                    same endpointing (in stt mode LiveKit waits min_delay after Flux's end of turn)
  flux<NN>_t<MS>    the same with eot_timeout_ms MS; _m<MS> sets endpointing min_delay (LiveKit's default 0.5 s)
EOT_PARALLEL (default 2) sessions at once: LiveKit Inference allows 5 STT streams, shared with prod. The turn detector's
scores ("eot" in out.json) are only recorded with EOT_PARALLEL=1 (LiveKit logs them on one shared logger).

report: per setup, the reply delay on finished turns (true end of speech to commit), and every commit inside a pause.
"""
import asyncio, difflib, json, logging, os, re, sys, time, wave

import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import envfile; envfile.load()

RATE = 16000
FRAME = RATE // 50          # 20 ms
TAIL_S = 6.0
GAP_S = float(os.environ.get("EOT_GAP_S", "0.7"))   # silence between the end of Jessa's line and the caller clip
SPEECH_DB = -45.0
MIN_PAUSE_S = 0.2
MIC_RATE = int(os.environ.get("EOT_MIC_RATE", "16000"))     # 24000: the rate RoomIO gives the session on a call
MIC_MS = int(os.environ.get("EOT_MIC_MS", "50" if MIC_RATE != 16000 else "20"))


def read_wav(path: str) -> np.ndarray:
    with wave.open(path) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1, path
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


def write_wav(path: str, pcm: np.ndarray) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm.astype(np.int16).tobytes())


def speech_runs(pcm: np.ndarray, min_gap: float = MIN_PAUSE_S) -> list[list[float]]:
    """[start, end] seconds of speech (20 ms windows above SPEECH_DB), joining runs split by less than min_gap."""
    n = len(pcm) // FRAME * FRAME
    db = 20 * np.log10(np.sqrt(np.mean((pcm[:n].astype(np.float32) / 32768).reshape(-1, FRAME) ** 2, axis=1)) + 1e-9)
    runs: list[list[float]] = []
    for i, loud in enumerate(db > SPEECH_DB):
        if not loud:
            continue
        t = i * FRAME / RATE
        if runs and t - runs[-1][1] < min_gap:
            runs[-1][1] = t + FRAME / RATE
        else:
            runs.append([t, t + FRAME / RATE])
    return [[round(a, 2), round(b, 2)] for a, b in runs if b - a >= 0.06]


# ------------------------------------------------------------------ cut
def norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9' ]", " ", s.lower()).split())


def cmd_cut(call_json: str, call_wav: str, segs_txt: str, out_dir: str) -> None:
    call = json.load(open(call_json))
    pcm = read_wav(call_wav)
    jessa = [t["text"] for t in call["transcript"] if t["role"] == "receptionist"]
    segs = []
    for line in open(segs_txt):
        m = re.match(r"\s*([\d.]+)\s+([\d.]+)\s+(.*)", line)
        if m:
            a, b, text = float(m[1]), float(m[2]), m[3].strip()
            score = max((difflib.SequenceMatcher(None, norm(text), norm(j)).ratio() for j in jessa), default=0)
            score = max(score, max((1.0 for j in jessa if len(norm(text)) >= 6 and norm(text) in norm(j)), default=0))
            segs.append({"a": a + 0.2, "b": b - 0.2, "text": text, "who": "jessa" if score >= 0.6 else "caller"})
    os.makedirs(out_dir, exist_ok=True)
    room = call["room"]
    turns, cur, last_jessa = [], [], ""
    jessa_end = 0.0

    def flush(next_jessa_start: float):
        if not cur:
            return
        a = max(jessa_end, cur[0]["a"] - 0.3)
        b = min(next_jessa_start, cur[-1]["b"] + 0.3)
        clip = pcm[int(a * RATE):int(b * RATE)]
        runs = speech_runs(clip)
        if not runs:
            return
        clip = np.concatenate([np.zeros(int(0.3 * RATE), np.int16), clip[int(max(0, runs[0][0] - 0.05) * RATE):int((runs[-1][1] + 0.05) * RATE)]])
        runs = speech_runs(clip)
        k = len(turns)
        wav = f"{room[-12:]}-{k:02d}.wav"
        write_wav(os.path.join(out_dir, wav), clip)
        turns.append({"id": f"{room[-12:]}-{k:02d}", "call": room, "wav": wav, "agent": last_jessa,
                      "text": " ".join(s["text"] for s in cur), "at_call_s": round(a, 2), "speech": runs,
                      "pauses": [{"at": runs[i][1], "gap": round(runs[i + 1][0] - runs[i][1], 2), "label": "?"}
                                 for i in range(len(runs) - 1)],
                      "end": runs[-1][1]})

    for s in segs:
        if s["who"] == "jessa":
            flush(s["a"])
            cur = []
            jessa_end = s["b"]
            best = max(jessa, key=lambda j: difflib.SequenceMatcher(None, norm(s["text"]), norm(j)).ratio())
            last_jessa = best
        else:
            cur.append(s)
    flush(len(pcm) / RATE)
    path = os.path.join(out_dir, f"{room[-12:]}.json")
    json.dump(turns, open(path, "w"), indent=1)
    for t in turns:
        print(t["id"], t["speech"], "|", t["text"])
    print("wrote", path)


# ------------------------------------------------------------------ run
BUSINESS = {"name": "Brightside Flooring", "owner": "Marco", "trade": "flooring", "receptionist_name": "Jessa",
            "services": "general flooring work", "area": "Bundoora, Heidelberg West, Heidelberg Heights"}


def make_setup(name: str):
    """(stt, turn_handling) for a setup name, built the way agent.make_session / providers.make_one_stt build them."""
    import providers
    from livekit.agents import inference
    terms = providers.stt_keyterms(BUSINESS)
    ep = {"mode": "dynamic", "max_delay": 2.5}
    if name in ("gate", "gate_fast"):    # EOT_GATE (eot_gate.py): the detector hears the caller's turn, not the wait before it
        import eot_gate
        stt = inference.STT("deepgram/nova-3", language="en-AU", extra_kwargs={"keyterm": terms})
        if name == "gate_fast":
            return stt, {"turn_detection": eot_gate.GatedTurnDetector(version="v1"), "endpointing": {**ep, "max_delay": 1.2}}
        return stt, {"turn_detection": eot_gate.GatedTurnDetector(version="v1"), "endpointing": ep}
    if name in ("current", "fast"):
        stt = inference.STT("deepgram/nova-3", language="en-AU", extra_kwargs={"keyterm": terms})
        if name == "fast":    # the rolled-back 2026-11-26 morning try: max 1.2 s, cut-off 0.2 (it cut the caller off twice)
            return stt, {"turn_detection": inference.TurnDetector(version="v1", unlikely_threshold={
                "en": 0.2, "en-AU": 0.2, "en-US": 0.2, "en-GB": 0.2}), "endpointing": {**ep, "max_delay": 1.2}}
        return stt, {"turn_detection": inference.TurnDetector(version="v1"), "endpointing": ep}
    m = re.fullmatch(r"flux(\d\d)?(?:_t(\d+))?(?:_m(\d+))?", name)
    if not m:
        raise SystemExit(f"unknown setup {name}")
    extra = {"keyterm": terms}
    if m[1]:
        extra["eot_threshold"] = int(m[1]) / 100
    if m[2]:
        extra["eot_timeout_ms"] = int(m[2])
    if m[3]:
        ep = {**ep, "min_delay": int(m[3]) / 1000}
    stt = inference.STT("deepgram/flux-general-en", language="en", extra_kwargs=extra)
    return stt, {"turn_detection": "stt", "endpointing": ep}


async def replay_call(setup: str, turns: list[dict], base: str) -> list[dict]:
    from livekit import rtc
    from livekit.agents import Agent, AgentSession, StopResponse, llm
    from livekit.agents.voice import io
    from livekit.plugins import silero

    class Mic(io.AudioInput):
        def __init__(self):
            super().__init__(label="replay-mic")
            self.buf = np.zeros(0, np.int16)
            self.next_t = None
            self.fed = 0          # samples pushed so far (the replay clock)
            self.rs = None

        async def __anext__(self) -> rtc.AudioFrame:
            now = time.monotonic()
            self.next_t = (self.next_t or now) + MIC_MS / 1000
            await asyncio.sleep(max(0.0, self.next_t - now))
            n = RATE * MIC_MS // 1000
            chunk, self.buf = self.buf[:n], self.buf[n:]
            if len(chunk) < n:
                chunk = np.pad(chunk, (0, n - len(chunk)))
            self.fed += n
            if MIC_RATE == RATE:
                return rtc.AudioFrame(chunk.tobytes(), RATE, 1, n)
            # as RoomIO gives a call's audio (24 kHz, 50 ms frames): resampled with a proper resampler, so the turn
            # detector's own QUICK resampler takes it back to 16 kHz as it does live
            if self.rs is None:
                self.rs = rtc.AudioResampler(input_rate=RATE, output_rate=MIC_RATE, num_channels=1,
                                             quality=rtc.AudioResamplerQuality.HIGH)
                self.out = np.zeros(0, np.int16)
            for f in self.rs.push(rtc.AudioFrame(chunk.tobytes(), RATE, 1, n)):
                self.out = np.concatenate([self.out, np.frombuffer(bytes(f.data), np.int16)])
            m = MIC_RATE * MIC_MS // 1000
            o, self.out = self.out[:m], self.out[m:]
            if len(o) < m:
                o = np.pad(o, (0, m - len(o)))
            return rtc.AudioFrame(o.tobytes(), MIC_RATE, 1, m)

    class Speaker(io.AudioOutput):
        """Jessa's side: plays what it is given in real time and reports start and finish, as the room output does, so
        LiveKit sees agent speech between caller turns (dynamic endpointing learns from it). Nothing is heard."""
        def __init__(self):
            super().__init__(label="replay-speaker", capabilities=io.AudioOutputCapabilities(pause=False), sample_rate=RATE)
            self.q: asyncio.Queue = asyncio.Queue()
            self.pos, self.started = 0.0, False
            self.task = asyncio.ensure_future(self._play())

        async def capture_frame(self, frame):
            await super().capture_frame(frame)
            await self.q.put(frame)

        def flush(self):
            super().flush()
            self.q.put_nowait(None)

        def clear_buffer(self):
            while not self.q.empty():
                self.q.get_nowait()
            if self.started:
                self._done(True)

        def _done(self, interrupted):
            self.on_playback_finished(playback_position=self.pos, interrupted=interrupted)
            self.pos, self.started = 0.0, False

        async def _play(self):
            while True:
                f = await self.q.get()
                if f is None:
                    if self.started:
                        self._done(False)
                    continue
                if not self.started:
                    self.started = True
                    self.on_playback_started(created_at=time.time())
                d = f.samples_per_channel / f.sample_rate
                await asyncio.sleep(d)
                if self.started:
                    self.pos += d

    async def silence(secs: float):
        for _ in range(int(secs * 50)):
            yield rtc.AudioFrame(bytes(FRAME * 2), RATE, 1, FRAME)

    commits: list[dict] = []
    finals: list[dict] = []
    clip_t0 = [0]       # mic sample count where the current clip starts

    class Rec(Agent):
        async def on_user_turn_completed(self, turn_ctx, new_message):
            commits.append({"t": round((mic.fed - clip_t0[0]) / RATE, 3), "text": new_message.text_content or ""})
            raise StopResponse()

    preds: list[dict] = []

    class EotLog(logging.Handler):
        """LiveKit's debug "eot prediction" line (the turn detector's score and the wait it chose), as agent.log_eot_scores."""
        def emit(self, r):     # the logger is shared by every session in the process: only kept when EOT_PARALLEL=1
            if r.getMessage() == "eot prediction" and os.environ.get("EOT_PARALLEL") == "1":
                preds.append({"t": round((mic.fed - clip_t0[0]) / RATE, 3), "p": round(getattr(r, "probability", None) if getattr(r, "probability", None) is not None else -1, 4),
                              "delay": round(getattr(r, "endpointing_delay", -1), 2), "trigger": getattr(r, "trigger", "")})

    lk = logging.getLogger("livekit.agents")
    lk.setLevel(logging.DEBUG)
    eot_log = EotLog(logging.DEBUG)
    lk.addHandler(eot_log)
    if os.environ.get("EOT_DEBUG_LOG"):      # every LiveKit debug line, for chasing one turn
        fh = logging.FileHandler(os.environ["EOT_DEBUG_LOG"])
        fh.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s %(extra_)s"))
        class X(logging.Filter):
            def filter(self, r):
                r.extra_ = {k: v for k, v in r.__dict__.items() if k not in logging.LogRecord("", 0, "", 0, "", (), None).__dict__ and k != "extra_"}
                return True
        fh.addFilter(X())
        lk.addHandler(fh)
        logging.getLogger("receptionist.eot_gate").setLevel(logging.DEBUG)
        logging.getLogger("receptionist.eot_gate").addHandler(fh)
    stt, th = make_setup(setup)
    mic = Mic()
    session = AgentSession(vad=silero.VAD.load(), stt=stt, turn_handling=th)

    @session.on("user_input_transcribed")
    def _tr(ev):
        if ev.is_final and ev.transcript.strip():
            finals.append({"t": round((mic.fed - clip_t0[0]) / RATE, 3), "text": ev.transcript.strip()})

    session.input.audio, session.output.audio = mic, Speaker()
    agent = Rec(instructions="replay")
    await session.start(agent=agent)
    await asyncio.sleep(1.0)
    out = []
    for t in turns:
        # Jessa's line before this turn, "spoken" as silence about as long as she took (2.5 words a second), so it is in
        # the chat context (the turn detector reads it) and LiveKit sees agent speech between the caller's turns
        line = t.get("agent") or "How can I help?"
        h = session.say(line, audio=silence(min(6.0, max(1.0, len(line.split()) / 2.5))), allow_interruptions=True)
        await h.wait_for_playout()
        await asyncio.sleep(GAP_S)
        commits.clear(); finals.clear(); preds.clear()
        pcm = read_wav(os.path.join(base, t["wav"]))
        clip_t0[0] = mic.fed + len(mic.buf)
        mic.buf = np.concatenate([mic.buf, pcm, np.zeros(int(TAIL_S * RATE), np.int16)])
        while len(mic.buf):
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)
        out.append({"id": t["id"], "setup": setup, "commits": list(commits), "finals": list(finals), "eot": list(preds)})
        print(f"{setup:10} {t['id']:16} end {t['end']:5.2f}  commits {[c['t'] for c in commits]}  "
              f"{' / '.join(c['text'] for c in commits)[:100]}  eot {[(p['t'], p['p']) for p in preds]}", flush=True)
    await session.aclose()
    lk.removeHandler(eot_log)
    return out


async def cmd_run(turns_path: str, out: str, setups: list[str]) -> None:
    from livekit.agents.utils import http_context
    turns = json.load(open(turns_path))
    base = os.path.dirname(os.path.abspath(turns_path))
    results = json.load(open(out)) if os.path.exists(out) else {}
    calls: dict[str, list] = {}
    for t in turns:
        calls.setdefault(t["call"], []).append(t)
    sem = asyncio.Semaphore(int(os.environ.get("EOT_PARALLEL", "2")))

    async def one(setup, call, ts):
        key = f"{setup}|{call}"
        if key in results:
            return
        async with sem:
            try:
                r = await replay_call(setup, ts, base)
            except Exception as e:
                print("FAILED", key, type(e).__name__, e, flush=True)
                return
            results[key] = r
            json.dump(results, open(out, "w"), indent=1)

    async with http_context.open():
        await asyncio.gather(*(one(s, c, ts) for s in setups for c, ts in calls.items()))


# ------------------------------------------------------------------ report
def analyse(turn: dict, r: dict) -> dict:
    """Commits measured against the turn's own speech: one inside a labelled pause is a cut-off ("mid" or "between"),
    the first one after the turn's end gives the reply delay."""
    cuts, delay = [], None
    for c in r["commits"]:
        if c["t"] < turn["end"] - 0.05:
            p = max((p for p in turn["pauses"] if p["at"] <= c["t"] + 0.05), key=lambda p: p["at"], default=None)
            cuts.append({"t": c["t"], "label": p["label"] if p else "in speech", "after": round(c["t"] - p["at"], 2) if p else None,
                         "text": c["text"]})
        elif delay is None:
            delay = round(c["t"] - turn["end"], 2)
    return {"cuts": cuts, "delay": delay}


def cmd_report(turns_path: str, out: str) -> None:
    turns = {t["id"]: t for t in json.load(open(turns_path))}
    results = json.load(open(out))
    by_setup: dict[str, list] = {}
    for key, rs in results.items():
        for r in rs:
            by_setup.setdefault(r["setup"], []).append(r)
    print("| Setup | Finished turns answered | Median reply delay | Worst | Mid-sentence cut-offs | Between-sentence cut-offs | Never answered |")
    print("|---|---|---|---|---|---|---|")
    detail = []
    for setup, rs in by_setup.items():
        delays, mid, between, none = [], 0, 0, 0
        for r in rs:
            a = analyse(turns[r["id"]], r)
            detail.append((setup, r["id"], a))
            mid += sum(1 for c in a["cuts"] if c["label"] in ("mid", "in speech"))
            between += sum(1 for c in a["cuts"] if c["label"] == "between")
            if turns[r["id"]].get("end_label", "finished") != "finished":
                continue          # an unfinished turn's end is no reply point: its cut-offs count, its delay doesn't
            if a["delay"] is None:
                none += 1
            else:
                delays.append(a["delay"])
        d = sorted(delays)
        med = f"{np.median(d):.2f} s" if d else "-"
        n_fin = sum(1 for r in rs if turns[r["id"]].get("end_label", "finished") == "finished")
        print(f"| {setup} | {len(d)}/{n_fin} | {med} | {max(d):.2f} s | {mid} | {between} | {none} |" if d else f"| {setup} | 0 | - | - | {mid} | {between} | {none} |")
    print()
    for setup, tid, a in detail:
        cuts = "; ".join(f"cut at {c['t']} s ({c['label']}, {c['after']} s into the pause): \"{c['text']}\"" for c in a["cuts"])
        print(f"{setup:10} {tid:16} delay {a['delay']}  {cuts}")


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "cut":
        cmd_cut(*args)
    elif cmd == "run":
        asyncio.run(cmd_run(args[0], args[1], args[2:] or ["current", "flux60", "flux70", "flux80"]))
    elif cmd == "report":
        cmd_report(*args)
