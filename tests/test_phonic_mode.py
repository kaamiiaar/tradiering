"""Offline checks for MODE=phonic and the comparison harness (no keys used, no network):
   .venv/bin/python -m unittest discover -s tests -t . -v
"""
import os, unittest
from unittest import mock

import businesses, phonic_mode, compare
from prompt import build_prompt

BIZ = businesses.load_business("ridgeline-plumbing")


class PhonicConfig(unittest.TestCase):
    def test_defaults(self):
        o = phonic_mode.options(BIZ, env={})
        self.assertEqual(o["voice"], "mia")
        self.assertEqual(o["phonic_model"], "phonic_v1")
        self.assertEqual(o["audio_speed"], 1.0)
        self.assertEqual(o["intelligence_level"], "standard")
        self.assertIn("Ridgeline Plumbing", o["boosted_keywords"])
        for suburb in ("Coburg", "Craigieburn", "Moonee Ponds"):
            self.assertIn(suburb, o["boosted_keywords"])
        self.assertEqual(len(o["boosted_keywords"]), len(set(o["boosted_keywords"])))
        self.assertNotIn("pronunciation_dictionary", o)

    def test_env_overrides(self):
        o = phonic_mode.options(BIZ, env={"PHONIC_VOICE": "derek", "PHONIC_AUDIO_SPEED": "1.1", "PHONIC_INTELLIGENCE": "high",
                                          "PHONIC_PRONUNCIATIONS": '[{"word": "Coburg", "pronunciation": "Co-burg"}]'})
        self.assertEqual((o["voice"], o["audio_speed"], o["intelligence_level"]), ("derek", 1.1, "high"))
        self.assertEqual(o["pronunciation_dictionary"][0]["word"], "Coburg")

    def test_bad_values_fail_loudly(self):
        with self.assertRaises(ValueError):
            phonic_mode.options(BIZ, env={"PHONIC_MODEL": "phonic_v9"})
        with self.assertRaises(ValueError):
            phonic_mode.options(BIZ, env={"PHONIC_INTELLIGENCE": "max"})

    def test_instructions_are_the_pipelines_unless_extra_is_set(self):
        base = build_prompt(BIZ)
        self.assertEqual(phonic_mode.instructions(base, env={}), base)
        self.assertTrue(phonic_mode.instructions(base, env={"PHONIC_PROMPT_EXTRA": "Pause between number groups."}).endswith("groups."))

    def test_no_key_is_a_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "PHONIC_API_KEY"):
            phonic_mode.make_model(BIZ, env={})

    def test_model_builds_offline_with_a_fake_key(self):
        m = phonic_mode.make_model(BIZ, env={"PHONIC_API_KEY": "fake-key-not-real"})
        self.assertEqual(m._opts.voice, "mia")
        self.assertEqual(m._opts.phonic_model, "phonic_v1")


class AgentModeSelection(unittest.TestCase):
    def setUp(self):
        import agent
        self.agent = agent

    def test_default_mode_is_still_the_pipeline(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MODE", None)
            import importlib
            importlib.reload(self.agent)
            self.assertEqual(self.agent.MODE, "cascade")
            self.assertEqual(self.agent.Receptionist(BIZ).instructions, build_prompt(BIZ))

    def test_phonic_mode_builds_a_session_with_the_same_tools(self):
        with mock.patch.object(self.agent, "MODE", "phonic"), mock.patch.dict(os.environ, {"PHONIC_API_KEY": "fake-key-not-real"}):
            s = self.agent.make_session(BIZ)
            self.assertEqual(type(s.llm).__module__, "livekit.plugins.phonic.realtime.realtime_model")
            r = self.agent.Receptionist(BIZ)
            self.assertEqual(r.instructions, build_prompt(BIZ))
            names = {t.id for t in r.tools}
            self.assertTrue({"save_job", "transfer_to_owner", "end_call", "get_current_time"} <= names)


class Harness(unittest.TestCase):
    def test_digit_runs_reads_spoken_and_written_numbers(self):
        self.assertIn("0491570111", compare.digit_runs("Is that oh four nine one, five seven oh, one one one?"))
        self.assertIn("0491570111", compare.digit_runs("Got it, 0491 570 111."))
        self.assertIn("0400111222", compare.digit_runs("oh four double oh one one one two two two"))
        self.assertEqual(compare.digit_runs("one sec, call me at three"), ["1", "3"])

    def rec(self, **kw):
        base = {"job": {"name": "Tom", "suburb": "Coburg", "problem": "dripping tap", "urgency": "routine",
                        "callback_number": "0491 570 111", "address": "", "notes": ""},
                "transfer": None,
                "transcript": [{"role": "receptionist", "text": "Oh four nine one, five seven oh, one one one?"}]}
        base.update(kw)
        return base

    def test_all_good(self):
        c = compare.check_call(compare.SCENARIOS["mobile_coburg"]["expect"], self.rec())
        self.assertTrue(all(c.values()), c)

    def test_wrong_number_and_no_readback_fail(self):
        r = self.rec()
        r["job"]["callback_number"] = "0491 570 121"
        r["transcript"] = [{"role": "receptionist", "text": "Thanks Tom."}]
        c = compare.check_call(compare.SCENARIOS["mobile_coburg"]["expect"], r)
        self.assertFalse(c["number saved"]); self.assertFalse(c["number read back"]); self.assertTrue(c["name"])

    def test_no_job_fails_everything_that_needs_one(self):
        c = compare.check_call(compare.SCENARIOS["burst_pipe"]["expect"], {"job": None, "transcript": [], "transfer": None})
        self.assertFalse(c["job saved"]); self.assertFalse(c["urgency"]); self.assertFalse(c["put through"])

    def test_every_scenario_has_a_persona_and_checks(self):
        for k, s in compare.SCENARIOS.items():
            self.assertIn("END", s["persona"], k)
            self.assertTrue(s["expect"], k)
        self.assertEqual({"interrupt_preston"}, {k for k, s in compare.SCENARIOS.items() if s.get("interrupt")})


if __name__ == "__main__":
    unittest.main()
