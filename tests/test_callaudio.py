"""Call recordings (callaudio.py): both sides on one timeline, MP3 next to the record, nothing left behind on failure, and the
taps on a real AgentSession (a fake room: scripts/call_recording_sim.py's mic and speaker) keeping only what Jessa really said."""
import asyncio, importlib.util, os, tempfile, time, unittest
from unittest import mock
import numpy as np
from livekit import rtc
import callaudio

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tone(secs: float, rate: int, hz: float = 400, amp: int = 8000, ch: int = 1) -> rtc.AudioFrame:
    n = int(secs * rate)
    a = (amp * np.sin(2 * np.pi * hz * np.arange(n) / rate)).astype(np.int16)
    if ch > 1:
        a = np.repeat(a, ch)
    return rtc.AudioFrame(a.tobytes(), rate, ch, n)


def active(pcm: np.ndarray, rate: int = 16000, step: float = 0.05) -> list[tuple[float, float]]:
    """(start, end) seconds where it isn't silent."""
    n = int(rate * step)
    on = [float(np.abs(pcm[i:i + n]).max(initial=0)) > 500 for i in range(0, len(pcm), n)]
    out, s = [], None
    for i, v in enumerate(on + [False]):
        if v and s is None:
            s = i
        if not v and s is not None:
            out.append((round(s * step, 2), round(i * step, 2)))
            s = None
    return out


def decode(path: str) -> np.ndarray:
    import av
    out = []
    with av.open(path) as f:
        rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for fr in f.decode(audio=0):
            out += [r.to_ndarray().reshape(-1) for r in rs.resample(fr)]
    return np.concatenate(out)


class MixTests(unittest.TestCase):
    def rec(self):
        r = callaudio.CallAudio()
        r.on = True
        return r

    def test_both_sides_on_one_timeline(self):
        r, t = self.rec(), 1000.0
        for i in range(100):                                   # the caller: 1 s in 10 ms frames at 24 kHz, from t
            r.add(r.CALLER, t + i * 0.01, tone(0.01, 24000))
        r.add(r.JESSA, t + 2.0, tone(1.5, 22050, hz=600))     # Jessa: 1.5 s at 22.05 kHz, 2 s in
        r.add(r.CALLER, t + 3.0, tone(0.5, 48000, ch=2))       # stereo 48 kHz, overlapping her
        pcm = r.mix()
        self.assertAlmostEqual(len(pcm) / 16000, 3.5, delta=0.02)
        segs = active(pcm)
        self.assertAlmostEqual(segs[0][0], 0.0, delta=0.06)
        self.assertAlmostEqual(segs[0][1], 1.0, delta=0.06)
        self.assertAlmostEqual(segs[1][0], 2.0, delta=0.06)
        self.assertAlmostEqual(segs[1][1], 3.5, delta=0.06)

    def test_jittery_frames_stay_one_run(self):
        r, t = self.rec(), 50.0
        for i in range(200):                                   # arrival jitter of a few ms must not leave gaps or doubles
            r.add(r.CALLER, t + i * 0.02 + (0.004 if i % 3 else -0.003), tone(0.02, 16000))
        pcm = r.mix()
        self.assertAlmostEqual(len(pcm) / 16000, 4.0, delta=0.02)
        self.assertEqual(len(active(pcm)), 1)
        self.assertLess(np.abs(pcm).max(), 8100)                # not summed over itself

    def test_loud_overlap_is_scaled_not_clipped(self):
        r = self.rec()
        r.add(r.CALLER, 0.0, tone(1, 16000, amp=30000))
        r.add(r.JESSA, 0.0, tone(1, 16000, amp=30000))
        self.assertLessEqual(np.abs(r.mix().astype(np.int32)).max(), 32000)

    def test_off_and_cap(self):
        r = callaudio.CallAudio()
        r.add(r.CALLER, 0.0, tone(1, 16000))                   # not attached: nothing kept
        self.assertEqual(r.parts, [])
        r.on = True
        with mock.patch.object(callaudio, "MAX_S", 2.0):
            for i in range(5):
                r.add(r.JESSA, float(i), tone(1, 16000))
        self.assertEqual(len(r.parts), 2)

    def test_modes(self):
        with mock.patch.object(callaudio, "MODE", "phone"):
            self.assertTrue(callaudio.wanted(True)); self.assertFalse(callaudio.wanted(False))
        with mock.patch.object(callaudio, "MODE", "all"):
            self.assertTrue(callaudio.wanted(False))
        with mock.patch.object(callaudio, "MODE", "off"):
            self.assertFalse(callaudio.wanted(True))


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def test_mp3_next_to_the_record(self):
        r = callaudio.CallAudio(); r.on = True
        r.add(r.CALLER, 0.0, tone(30, 24000))
        r.add(r.JESSA, 30.0, tone(30, 24000, hz=700))
        path = os.path.join(self.d, "2026-11-26", "room-1.mp3")
        info = r.save(path)
        self.assertEqual(info["seconds"], 60.0)
        self.assertLess(info["bytes"], 200_000)                # 24 kbps: about 180 KB a minute
        self.assertGreater(info["bytes"], 150_000)
        self.assertAlmostEqual(len(decode(path)) / 16000, 60.0, delta=0.2)
        self.assertFalse(r.on)
        self.assertEqual(os.listdir(os.path.dirname(path)), ["room-1.mp3"])

    def test_nothing_heard_no_file(self):
        r = callaudio.CallAudio(); r.on = True
        self.assertIsNone(r.save(os.path.join(self.d, "x.mp3")))
        self.assertEqual(os.listdir(self.d), [])

    def test_failure_leaves_nothing(self):
        r = callaudio.CallAudio(); r.on = True
        r.add(r.CALLER, 0.0, tone(2, 16000))

        def half(pcm, rate, path, kbps=24):
            open(path, "wb").write(b"half an mp3")
            raise RuntimeError("encoder died")
        with mock.patch.object(callaudio, "encode_mp3", half), self.assertLogs("receptionist", "ERROR"):
            self.assertIsNone(r.save(os.path.join(self.d, "x.mp3")))
        self.assertEqual(os.listdir(self.d), [])



def _sim():
    spec = importlib.util.spec_from_file_location("call_recording_sim", os.path.join(HERE, "scripts", "call_recording_sim.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class SessionTapTests(unittest.TestCase):
    """A real AgentSession with a fake room: the taps go on after start() (as in agent.py), Jessa's line is cut off by an
    interruption, and only what played is in the recording, at the time it played."""

    def test_interrupted_reply_is_cut_where_she_stopped(self):
        from livekit.agents import Agent, AgentSession
        sim = _sim()

        async def run():
            mic, spk = sim.FakeMic(), sim.FakeSpeaker()
            s = AgentSession()
            s.input.audio, s.output.audio = mic, spk
            await s.start(agent=Agent(instructions="test"))
            r = callaudio.CallAudio()
            self.assertTrue(r.attach(s))
            t0 = time.time()
            frames = list(sim.audioutil.frames(bytes(tone(3.0, 24000, hz=500).data), 24000))
            h = s.say("a long line", audio=sim._aiter(frames), allow_interruptions=True)
            await asyncio.sleep(1.0)
            await s.interrupt(force=True)
            await h.wait_for_playout()
            await asyncio.sleep(0.5)
            mic.say(bytes(tone(0.6, 24000, hz=300).data))      # then the caller talks
            await asyncio.sleep(1.2)
            await s.aclose()
            return r, t0

        r, t0 = asyncio.run(run())
        asyncio.set_event_loop(asyncio.new_event_loop())       # asyncio.run leaves none; later tests make sessions outside a loop
        self.assertAlmostEqual(r.secs[r.JESSA], 1.0, delta=0.2)   # not the whole 3 s
        self.assertGreater(r.secs[r.CALLER], 1.5)               # the caller's track ran the whole time
        pcm = r.mix()
        segs = active(pcm)
        self.assertEqual(len(segs), 2, segs)
        self.assertAlmostEqual(segs[0][1] - segs[0][0], 1.0, delta=0.2)
        self.assertAlmostEqual(segs[1][1] - segs[1][0], 0.6, delta=0.1)
        self.assertGreater(segs[1][0], segs[0][1])


if __name__ == "__main__":
    unittest.main()


class DuckEchoTest(unittest.TestCase):
    """The caller's side is turned down while Jessa talks (the leak of her voice back up the line), not when they talk over her."""

    def setUp(self):
        import numpy as np
        self.np = np
        r = 16000
        t = np.arange(r * 2) / r
        self.jessa = (8000 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        self.jessa[r:] = 0                                            # she talks for the first second

    def test_leak_turned_down(self):
        np = self.np
        leak = np.roll(self.jessa, 3200) * 0.25                         # 200 ms late, quieter
        out = callaudio.duck_echo(leak, self.jessa, 16000)
        self.assertLess(np.abs(out[4000:15000]).max(), np.abs(leak[4000:15000]).max() * 0.2)

    def test_talking_over_her_kept(self):
        np = self.np
        t = np.arange(len(self.jessa)) / 16000
        voice = (9000 * np.sin(2 * np.pi * 150 * t)).astype(np.float32)
        out = callaudio.duck_echo(voice, self.jessa, 16000)
        self.assertGreater(np.abs(out[4000:15000]).min(initial=0) + np.abs(out[4000:15000]).mean(), 0.5 * np.abs(voice[4000:15000]).mean())

    def test_caller_alone_untouched(self):
        np = self.np
        t = np.arange(len(self.jessa)) / 16000
        voice = (3000 * np.sin(2 * np.pi * 150 * t)).astype(np.float32)
        out = callaudio.duck_echo(voice, self.jessa, 16000)
        self.assertTrue(np.allclose(out[16000 + 6000:], voice[16000 + 6000:]))
