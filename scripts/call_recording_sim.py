"""A simulated call through a real AgentSession, recorded the way agent.py records a phone call (callaudio.py), with no LiveKit
server and nothing paid: Jessa's side is the committed pre-recorded lines (lines/*.wav, played with session.say(audio=...) like
agent.say_line), the caller's side is free edge-tts, and the room is replaced by a fake input and a fake speaker that plays in
real time (like LiveKit's room output: started, finished, and cut short when Jessa is interrupted).

    .venv/bin/python scripts/call_recording_sim.py out/call-recording/sim.mp3      about 40 s, real time

Prints where each line started (s from the call start) so the recording's timing can be checked against it.
"""
import asyncio, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from livekit import rtc
from livekit.agents import Agent, AgentSession
from livekit.agents.voice import io
import audioutil, callaudio

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINES = {   # callguard.LINES (copied so this doesn't import the call stack)
    "hello": "Hi, thanks for calling. How can I help?",
    "say_again": "Sorry, I didn't catch that. Could you say that again?",
    "still_there": "Are you still there?",
    "max_end": "Sorry, I have to let you go now. You'll get a call back to sort out the rest. Bye for now.",
}


def line_frames(key: str) -> list[rtc.AudioFrame]:
    """The line as agent.line_frames gives it: 20 ms frames of the committed wav (the phone line's v4 voice if recorded)."""
    p = os.path.join(HERE, "lines", "eleven_v4_turbo", key + ".wav")
    pcm, rate = audioutil.read_wav(p if os.path.exists(p) else os.path.join(HERE, "lines", key + ".wav"))
    return list(audioutil.frames(pcm, rate))


async def _aiter(frames):
    for f in frames:
        yield f

RATE = 24000
FRAME = RATE // 50          # 20 ms


def caller_line(text: str) -> bytes:
    import subprocess, tempfile
    with tempfile.TemporaryDirectory(prefix="sim-caller-") as d:
        mp3 = os.path.join(d, "l.mp3")
        for voice in ("en-AU-WilliamMultilingualNeural", "en-NZ-MitchellNeural"):    # William sometimes sends no audio
            r = subprocess.run([audioutil.edge_bin(), "--voice", voice, "--text", text, "--write-media", mp3],
                               capture_output=True, timeout=60)
            if r.returncode == 0:
                break
        r.check_returncode()
        pcm = np.frombuffer(audioutil.decode(mp3, RATE), np.int16)
    return (pcm * 0.5).astype(np.int16).tobytes()           # a phone line is quieter than Jessa


class FakeMic(io.AudioInput):
    """The caller's track: 20 ms frames in real time, silence unless a line was queued with say()."""
    def __init__(self):
        super().__init__(label="fake-mic")
        self.buf = bytearray()
        self.next_t = None

    def say(self, pcm: bytes):
        self.buf += pcm

    async def __anext__(self) -> rtc.AudioFrame:
        now = time.monotonic()
        self.next_t = (self.next_t or now) + 0.02
        await asyncio.sleep(max(0.0, self.next_t - now))
        chunk = bytes(self.buf[:FRAME * 2]); del self.buf[:FRAME * 2]
        chunk += b"\0" * (FRAME * 2 - len(chunk))
        return rtc.AudioFrame(chunk, RATE, 1, FRAME)


class FakeSpeaker(io.AudioOutput):
    """Plays what it's given in real time, as the room output does, and reports it."""
    def __init__(self):
        super().__init__(label="fake-speaker", capabilities=io.AudioOutputCapabilities(pause=False), sample_rate=RATE)
        self.q: asyncio.Queue = asyncio.Queue()
        self.pos = 0.0
        self.started = False
        self.task = asyncio.ensure_future(self._play())
        self.flushed = asyncio.Event()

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


async def main(out: str):
    script_caller = [
        "Hi, yeah, I've got water leaking from under my hot water system. I'm in Preston.",
        "The hot water system. It's leaking. Preston.",
        "Sorry, can he just call me after three?",
        "Yep, I'm here. Thanks, bye.",
    ]
    caller = [caller_line(t) for t in script_caller]
    mic, spk = FakeMic(), FakeSpeaker()
    session = AgentSession()
    session.input.audio, session.output.audio = mic, spk
    await session.start(agent=Agent(instructions="test"))
    rec = callaudio.CallAudio()
    assert rec.attach(session), "attach failed"
    t0 = time.time()
    marks = []

    async def jessa(key, cut_after=None):
        frames = line_frames(key)
        marks.append((round(time.time() - t0, 2), "jessa", LINES[key] + (f" (cut after {cut_after}s)" if cut_after else "")))
        h = session.say(LINES[key], audio=_aiter(frames), allow_interruptions=True)
        if cut_after:
            await asyncio.sleep(cut_after)
            await session.interrupt(force=True)
        await h.wait_for_playout()

    async def says(i, gap=0.6):
        await asyncio.sleep(gap)
        marks.append((round(time.time() - t0, 2), "caller", script_caller[i]))
        mic.say(caller[i])
        await asyncio.sleep(len(caller[i]) / 2 / RATE)

    await asyncio.sleep(0.3)
    await jessa("hello")
    await says(0)
    await asyncio.sleep(0.7)
    await jessa("say_again")
    await says(1)
    await asyncio.sleep(0.7)
    j = asyncio.ensure_future(jessa("max_end", cut_after=2.2))
    await asyncio.sleep(1.8)
    await says(2, gap=0)                   # the caller talks over her; she stops at 2.2 s
    await j
    await asyncio.sleep(0.8)
    await jessa("still_there")
    await says(3)
    await asyncio.sleep(0.8)
    await session.aclose()
    sides = f"caller track {rec.secs[0]:.1f} s, Jessa played {rec.secs[1]:.1f} s"
    info = await asyncio.to_thread(rec.save, out)
    for m in marks:
        print(f"{m[0]:6.2f}s  {m[1]:6s}  {m[2]}")
    print("saved", out, info, sides)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "out/call-recording/sim.mp3"))
