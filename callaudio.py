"""Call recordings (2026-11-26: why isn't the recording in the app yet?). Both sides of a real phone call, mixed into one
mono file next to the call record, calls/<day>/<room>.mp3, so the app's Calls page plays it (appdata._rec_url finds it).

    During the call   nothing but appending: the caller's frames as they arrive and Jessa's audio as it actually played (her
                      replies and the pre-recorded lines alike; an interrupted reply only up to where she was cut off). Both taps are
                      LiveKit's own RecorderAudioInput/RecorderAudioOutput (the classes its built-in recorder uses, so the timing
                      matches what the caller heard), pointed at this class instead of LiveKit's encoder, which would encode every
                      2.5 s during the call and upload to LiveKit Cloud. No Egress, no paid service, no work on the audio path.
    After the call    save() mixes both sides on one timeline (16 kHz mono) and encodes MP3, 24 kbps (about 180 KB a minute), in a
                      thread while the call record and summary are written. MP3, not Ogg Opus: a phone opens the recording in the
                      system browser, and Safari on iPhones has long not played Ogg Opus (newer iOS versions may); MP3 plays everywhere.
    If it fails       a log line and no file; the call and its record never depend on it.

CALL_RECORDING: phone (default: real SIP calls only), all (web and test calls too), off.
"""
import logging, os, time

log = logging.getLogger("receptionist")

MODE = os.environ.get("CALL_RECORDING", "phone").strip().lower()
RATE = 16000                                              # saved rate: phone audio is 8 kHz, Jessa's voice keeps some air
KBPS = int(os.environ.get("CALL_REC_KBPS", "24"))
MAX_S = float(os.environ.get("CALL_REC_MAX_S", "1800"))   # per side; the call cap is 15 minutes, this only bounds memory
RESYNC_S = 0.1                                            # frames closer than this to where the last ended continue its run
EXT = ".mp3"


def wanted(is_phone: bool) -> bool:
    return MODE in ("1", "on", "all") or (MODE == "phone" and is_phone)


class CallAudio:
    """Collects both sides of one call. attach(session) after session.start(); save(path) once the call is over."""
    CALLER, JESSA = 0, 1

    def __init__(self):
        self.parts: list[tuple[int, float, bytes, int, int]] = []   # (side, wall time it started, int16 pcm, rate, channels)
        self.secs = [0.0, 0.0]
        self.on = False

    # what LiveKit's RecorderAudioInput/Output ask of their recorder
    @property
    def recording(self) -> bool:
        return self.on

    @property
    def _encoding(self) -> bool:
        return self.on

    def _end_run(self, *, channel: int) -> None:
        pass

    # ---- during the call: append only ----
    def add(self, side: int, started_at: float, frame) -> None:
        try:
            d = frame.samples_per_channel / frame.sample_rate
            if not self.on or self.secs[side] + d > MAX_S:
                return
            self.secs[side] += d
            self.parts.append((side, started_at, bytes(frame.data), frame.sample_rate, frame.num_channels))
        except Exception:                                   # never let the tap break the audio
            pass

    def add_frames(self, side: int, frames, started_at: float | None = None) -> None:
        """Audio played outside the session (agent.play_direct, the fallback line), placed from when it started."""
        t = time.time() if started_at is None else started_at
        for f in frames or []:
            self.add(side, t, f)
            t += f.samples_per_channel / f.sample_rate

    def attach(self, session) -> bool:
        """Tap the session's audio in and out. False (and no recording) if this LiveKit version doesn't have the taps."""
        try:
            from livekit.agents.voice.recorder_io.recorder_io import RecorderAudioInput, RecorderAudioOutput
            if session.input.audio is None or session.output.audio is None:
                return False
            self.on = True
            session.input.audio = RecorderAudioInput(recording_io=self, source=session.input.audio,
                                                     on_frame=lambda t, f: self.add(self.CALLER, t, f))
            session.output.audio = RecorderAudioOutput(recording_io=self, audio_output=session.output.audio,
                                                       on_played=lambda t, f: self.add(self.JESSA, t, f))
            return True
        except Exception:
            self.on = False
            log.exception("call recording: couldn't tap the session's audio, this call isn't recorded")
            return False

    # ---- after the call ----
    def mix(self, rate: int = RATE):
        """Both sides on one timeline, mono int16 at rate (numpy array), from the first audio either side had."""
        import numpy as np
        parts = list(self.parts)
        if not parts:
            return np.zeros(0, np.int16)
        t0 = min(p[1] for p in parts)
        runs: list[list] = []          # [side, start, rate, channels, [pcm...], end]
        open_run: dict[int, list] = {}
        for side, start, pcm, r, ch in sorted(parts, key=lambda p: (p[0], p[1])):
            dur = len(pcm) / 2 / ch / r
            run = open_run.get(side)
            if run and run[2] == r and run[3] == ch and abs(start - run[5]) <= RESYNC_S:
                run[4].append(pcm)
                run[5] += dur
            else:
                run = [side, start, r, ch, [pcm], start + dur]
                runs.append(run)
                open_run[side] = run
        placed = []
        for side, start, r, ch, pcms, _ in runs:
            a = np.frombuffer(b"".join(pcms), np.int16)
            if ch > 1:
                a = a[: len(a) // ch * ch].reshape(-1, ch).mean(axis=1).astype(np.int16)
            a = _resample(a, r, rate)
            placed.append((max(0, round((start - t0) * rate)), a, side))
        n = max(p + len(a) for p, a, _ in placed)
        sides = [np.zeros(n, np.float32), np.zeros(n, np.float32)]
        for p, a, side in placed:
            sides[side][p:p + len(a)] += a
        out = duck_echo(sides[self.CALLER], sides[self.JESSA], rate) + sides[self.JESSA]
        peak = float(np.max(np.abs(out))) if out.size else 0.0
        if peak > 32000:
            out *= 32000 / peak
        return out.astype(np.int16)

    def save(self, path: str) -> dict | None:
        """Mix and write path (MP3). {seconds, bytes} or None (nothing heard, or it failed: logged, nothing left behind)."""
        self.on = False                                       # no more frames while we mix
        tmp = path + ".part"
        try:
            pcm = self.mix()
            if pcm.size < RATE // 2:
                return None
            os.makedirs(os.path.dirname(path), exist_ok=True)
            encode_mp3(pcm, RATE, tmp)
            os.replace(tmp, path)
            info = {"seconds": round(pcm.size / RATE, 1), "bytes": os.path.getsize(path)}
            log.info("call recording saved: %s (%.0f s, %d KB)", path, info["seconds"], info["bytes"] // 1024)
            return info
        except Exception:
            log.exception("CALL RECORDING FAILED for %s (the call record is unaffected)", path)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        finally:
            self.parts = []


DUCK = float(os.environ.get("CALL_REC_DUCK", "0.12"))   # caller-side gain while Jessa talks and the caller isn't (1 = off)


def duck_echo(caller, jessa, rate: int):
    """The caller's side, turned down while Jessa is talking and the caller isn't talking over her (2026-11-27:
    the greeting echoed in recordings). The caller's phone sends a little of Jessa's voice back up the line, most at the
    start of a call before its echo cancelling settles; the live call never plays it to anyone, but the mix put that
    late copy on top of her clean voice. A real interruption is louder than the leak, so it stays at full level."""
    import numpy as np
    if DUCK >= 1 or not caller.size:
        return caller
    w = max(1, rate // 50)                                        # 20 ms windows
    m = len(caller) // w
    if not m:
        return caller
    def env(x):
        return np.sqrt((x[: m * w].reshape(m, w) ** 2).mean(axis=1)) + 1.0
    ej, ec = env(jessa), env(caller)
    hold = 15                                                     # 300 ms: the leak trails her voice
    talking = np.convolve((ej > 300).astype(np.float32), np.ones(hold), "full")[:m] > 0
    ej_held = np.maximum.accumulate(np.lib.stride_tricks.sliding_window_view(np.pad(ej, (hold - 1, 0)), hold), axis=1)[:, -1]
    over = ec > 0.6 * ej_held                                     # caller as loud as her: they're talking, keep it
    g = np.where(talking & ~over, DUCK, 1.0).astype(np.float32)
    g = np.convolve(np.pad(g, 1, mode="edge"), np.ones(3) / 3, "valid")   # no clicks at the edges
    gain = np.ones(len(caller), np.float32)
    gain[: m * w] = np.repeat(g, w)
    return caller * gain


def _resample(a, src: int, dst: int):
    import numpy as np
    if src == dst or not a.size:
        return a
    import av
    frame = av.AudioFrame.from_ndarray(a.reshape(1, -1), format="s16", layout="mono")
    frame.sample_rate = src
    rs = av.AudioResampler(format="s16", layout="mono", rate=dst)
    out = [r.to_ndarray().reshape(-1) for r in rs.resample(frame)] + [r.to_ndarray().reshape(-1) for r in rs.resample(None)]
    return np.concatenate(out) if out else np.zeros(0, np.int16)


def encode_mp3(pcm, rate: int, path: str, kbps: int = KBPS) -> None:
    import av
    with av.open(path, "w", format="mp3") as f:
        st = f.add_stream("libmp3lame", rate=rate, layout="mono")
        st.bit_rate = kbps * 1000
        step = rate                                           # one second a frame; PyAV splits it for the encoder
        for i in range(0, len(pcm), step):
            fr = av.AudioFrame.from_ndarray(pcm[i:i + step].reshape(1, -1), format="s16", layout="mono")
            fr.sample_rate = rate
            for pkt in st.encode(fr):
                f.mux(pkt)
        for pkt in st.encode(None):
            f.mux(pkt)
