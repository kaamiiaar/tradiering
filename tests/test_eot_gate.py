"""EOT_GATE (eot_gate.py): the turn detector hears the caller's turn with a short pre-roll, not the whole wait before it."""
import asyncio, os, unittest
from unittest import mock
import numpy as np
from livekit import rtc
import eot_gate


def frame(ms: int = 50, rate: int = 24000, val: int = 0) -> rtc.AudioFrame:
    n = rate * ms // 1000
    return rtc.AudioFrame(np.full(n, val, np.int16).tobytes(), rate, 1, n)


class FakeStream:
    """Records what the gate passes on, in order."""
    def __init__(self):
        self.log = []
        self.model, self.provider, self.is_fallback, self.prediction_timeout = "turn-detector-v1", "livekit", False, 1.0

    def push_audio(self, f):
        self.log.append(("audio", f.samples_per_channel / f.sample_rate, int(np.frombuffer(bytes(f.data), np.int16)[0])))

    def on_start_of_turn(self, t):
        self.log.append(("start", t))

    def predict(self, chat_ctx=None):
        self.log.append(("predict",))
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(0.5)
        return fut

    def flush(self, reason=None):
        self.log.append(("flush", reason))

    def cancel_inference(self, *, timed_out=False):
        self.log.append(("cancel", timed_out))

    def end_input(self):
        self.log.append(("end",))

    async def aclose(self):
        self.log.append(("close",))

    async def unlikely_threshold(self, lang):
        return 0.36

    async def backchannel_threshold(self, lang):
        return None

    async def supports_language(self, lang):
        return True


def audio_secs(log):
    return round(sum(e[1] for e in log if e[0] == "audio"), 3)


class GateTest(unittest.TestCase):
    def setUp(self):
        self.inner = FakeStream()
        self.g = eot_gate.GatedStream(self.inner, preroll=0.5)

    def test_wait_before_the_turn_is_held_back(self):
        for _ in range(140):                      # 7 s of Jessa talking and the caller waiting
            self.g.push_audio(frame())
        self.assertEqual(audio_secs(self.inner.log), 0)
        self.g.on_start_of_turn(123.0)
        self.assertEqual(audio_secs(self.inner.log), 0.5)          # only the pre-roll
        self.assertEqual(self.inner.log[-1], ("start", 123.0))       # sent before the turn start, so it is counted
        self.g.push_audio(frame(val=7))
        self.assertEqual(self.inner.log[-1][0:3:2], ("audio", 7))    # open: straight through

    def test_preroll_is_the_latest_audio(self):
        for i in range(20):
            self.g.push_audio(frame(val=i))
        self.g.on_start_of_turn(1.0)
        vals = [e[2] for e in self.inner.log if e[0] == "audio"]
        self.assertEqual(vals, list(range(10, 20)))

    def test_flush_closes_the_gate_again(self):
        self.g.on_start_of_turn(1.0)
        self.g.push_audio(frame())
        self.g.flush("turn committed")
        self.assertIn(("flush", "turn committed"), self.inner.log)
        n = len(self.inner.log)
        for _ in range(40):
            self.g.push_audio(frame())
        self.assertEqual(len(self.inner.log), n)                     # held again after the commit

    def test_predict_without_a_turn_start_still_gets_the_audio(self):
        for _ in range(5):
            self.g.push_audio(frame())
        asyncio.run(self._predict())
        kinds = [e[0] for e in self.inner.log]
        self.assertEqual(kinds, ["audio"] * 5 + ["predict"])

    async def _predict(self):
        self.assertEqual(await self.g.predict(None), 0.5)

    def test_everything_else_passes_through(self):
        from livekit.agents.voice.turn import _StreamingTurnDetectorStream
        self.assertIsInstance(self.g, _StreamingTurnDetectorStream)  # LiveKit checks the protocol with isinstance
        self.g.cancel_inference(timed_out=True)
        self.assertIn(("cancel", True), self.inner.log)
        self.assertEqual(self.g.model, "turn-detector-v1")
        self.assertEqual(asyncio.run(self.g.unlikely_threshold("en-AU")), 0.36)
        asyncio.run(self.g.aclose())
        self.assertIn(("close",), self.inner.log)


class SwitchTest(unittest.TestCase):
    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EOT_GATE", None)
            self.assertFalse(eot_gate.on())
        with mock.patch.dict(os.environ, {"EOT_GATE": "1", "EOT_GATE_PREROLL_S": "0.8"}):
            self.assertTrue(eot_gate.on())
            self.assertEqual(eot_gate.preroll_s(), 0.8)
        with mock.patch.dict(os.environ, {"EOT_GATE_PREROLL_S": "x"}):
            self.assertEqual(eot_gate.preroll_s(), 0.5)

    def test_agent_builds_the_gated_detector_only_when_on(self):
        env = {"LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s", "LIVEKIT_INFERENCE_URL": "https://example.invalid"}
        import agent
        with mock.patch.dict(os.environ, env):
            os.environ.pop("EOT_GATE", None)
            self.assertNotIsInstance(agent.make_turn_detection(), eot_gate.GatedTurnDetector)
            os.environ["EOT_GATE"] = "1"
            self.assertIsInstance(agent.make_turn_detection(), eot_gate.GatedTurnDetector)
            os.environ["TURN_DETECTION"] = "v1-mini"
            self.assertNotIsInstance(agent.make_turn_detection(), eot_gate.GatedTurnDetector)
            os.environ.pop("TURN_DETECTION")
            os.environ.pop("EOT_GATE")


if __name__ == "__main__":
    unittest.main()
