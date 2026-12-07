"""Offline checks for the call-safety fixes (2026-11-16 audit): callback numbers, one goodbye then a clean hang-up,
the fixed greeting, call length and silence limits, the neutral business for unknown numbers, and the fallback lines.
No keys, no network:
   .venv/bin/python -m unittest tests.test_callguard -v
"""
import asyncio, json, os, shutil, tempfile, unittest
from types import SimpleNamespace as NS
from unittest import mock

import businesses, callguard, callrecord, notify, prompt

BIZ = businesses.load_business("ridgeline-plumbing")
MOB = "+61491571266"             # ACMA's fiction range
MOB_FMT = "0491 571 266"


def run(coro):
    loop = asyncio.new_event_loop()      # not asyncio.run: it unsets the loop, which AgentSession() in other tests needs
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class Numbers(unittest.TestCase):
    def test_full_au_numbers(self):
        for raw, want in [("0491571266", MOB_FMT), ("+61 491 571 266", MOB_FMT), ("61491571266", MOB_FMT), ("491571266", MOB_FMT),
                          ("0011 61 491 571 266", MOB_FMT), ("(03) 9123 4567", "03 9123 4567"), ("+61 3 9123 4567", "03 9123 4567"),
                          ("0491-571-266", MOB_FMT), ("1300 123 456", "1300 123 456"), ("131 234", "13 12 34"),
                          ("tel:+61491571266", MOB_FMT)]:
            self.assertEqual(callguard.au_number(raw), want, raw)

    def test_partial_and_garbled_numbers_are_refused(self):
        for raw in ("0412", "412", "0412 345", "04123456789", "0412 345 67", "this number", "", None, "oh four one two",
                    "03 0123 4567", "1234567890", "000", "anonymous"):
            self.assertEqual(callguard.au_number(raw), "", raw)

    def test_caller_id(self):
        self.assertEqual(callguard.caller_id(MOB), MOB_FMT)
        self.assertEqual(callguard.caller_id("sip:+61391234567@pstn.example"), "03 9123 4567")
        self.assertEqual(callguard.caller_id("+442079460000"), "+442079460000")
        for withheld in ("", "anonymous", "private", "restricted", "unknown", "sip:anonymous@x", "0"):
            self.assertEqual(callguard.caller_id(withheld), "", withheld)

    def test_resolve_with_caller_id(self):
        for said in ("caller ID", "this number", "the number I'm calling from", "same number", "", "yes", "this one's fine"):
            self.assertEqual(callguard.resolve_callback(said, MOB_FMT), (MOB_FMT, "caller_id"), said)
        self.assertEqual(callguard.resolve_callback("266", MOB_FMT), (MOB_FMT, "caller_id"))        # the last three, read back
        self.assertEqual(callguard.resolve_callback("0491", MOB_FMT), (MOB_FMT, "caller_id"))       # the start of it
        self.assertEqual(callguard.resolve_callback("0412 345 678", MOB_FMT), ("0412 345 678", "said"))   # a different full number wins
        self.assertEqual(callguard.resolve_callback("0412", MOB_FMT), ("", "invalid"))              # a partial that isn't theirs

    def test_resolve_without_caller_id(self):
        self.assertEqual(callguard.resolve_callback("0412 345 678", ""), ("0412 345 678", "said"))
        self.assertEqual(callguard.resolve_callback("0412", ""), ("", "invalid"))      # the audit's bug: never saved
        self.assertEqual(callguard.resolve_callback("this number", ""), ("", "none"))  # nothing to go on: ask
        self.assertEqual(callguard.resolve_callback("", ""), ("", "none"))
        self.assertEqual(callguard.resolve_callback("+44 20 7946 0000", ""), ("+442079460000", "said"))

    def test_spoken_last_three(self):
        self.assertEqual(callguard.spoken(callguard.last3(MOB_FMT)), "two six six")
        self.assertEqual(callguard.spoken("0"), "oh")

    def test_callback_line(self):
        self.assertEqual(callguard.callback_line({"callback_number": MOB_FMT}), MOB_FMT)
        self.assertEqual(callguard.callback_line({"callback_number": ""}), "no number given")
        self.assertEqual(callguard.callback_line({"callback_number": ""}, MOB), f"no number given (called from {MOB_FMT})")


class Prompt(unittest.TestCase):
    def test_caller_id_rule(self):
        p = prompt.build_prompt(BIZ, MOB_FMT)
        self.assertIn("ending in two six six", p)
        self.assertIn('callback_number "caller ID"', p)
        self.assertNotIn("0491", p)                               # only the last three digits are in the prompt

    def test_no_caller_id_asks_for_the_number(self):
        p = prompt.build_prompt(BIZ)
        self.assertIn("their number doesn't show on this call", p)
        self.assertIn("Never ask whether", p)
        self.assertNotIn("Ask if the number they're calling from is best", p)

    def test_agent_uses_the_caller_id(self):
        import agent
        self.assertIn("ending in two six six", agent.Receptionist(BIZ, agent.CallState(caller_number=MOB)).instructions)
        self.assertIn("doesn't show", agent.Receptionist(BIZ, agent.CallState(caller_number="anonymous")).instructions)


class Unmatched(unittest.TestCase):
    def test_phone_call_to_an_unknown_number_is_never_the_demo(self):
        with self.assertLogs("receptionist", "ERROR") as logs:
            b = businesses.pick_business("", "+61399999999", is_phone=True)
        self.assertTrue(b.get("unmatched"))
        self.assertEqual(b["slug"], businesses.UNMATCHED_SLUG)
        self.assertIn("UNMATCHED DIALLED NUMBER", logs.output[0])
        with self.assertLogs("receptionist", "ERROR"):
            self.assertTrue(businesses.pick_business("", "", is_phone=True).get("unmatched"))   # a phone call with no dialled number

    def test_web_test_calls_keep_the_demo(self):
        self.assertEqual(businesses.pick_business("", "")["slug"], "ridgeline-plumbing")
        self.assertEqual(businesses.pick_business('{"business": "ridgeline-plumbing"}', "+61399999999", is_phone=True)["slug"],
                         "ridgeline-plumbing")

    def test_neutral_prompt(self):
        p = prompt.build_prompt(businesses.unmatched_business())
        for demo in ("Ridgeline", "Dave", "Jessa", "$"):
            self.assertNotIn(demo, p, demo)
        self.assertIn("This line isn't set up yet", p)
        self.assertIn("I can take a message", p)

    def test_neutral_time_tool(self):
        import agent
        r = agent.Receptionist(businesses.unmatched_business(), agent.CallState())
        self.assertIn("don't know this business's hours", run(r.get_current_time()))


class FakeSpeech:
    def __init__(self, said: str = ""):
        self.chat_items = [NS(type="message", role="assistant", text_content=said)] if said else []


class FakeCtx:
    def __init__(self, said: str = ""):
        self.speech_handle = FakeSpeech(said)

    async def wait_for_playout(self):
        return None


class Tools(unittest.TestCase):
    def setUp(self):
        import agent
        self.agent = agent
        self.deleted = []

        async def delete_room():
            self.deleted.append(1)
        self.job = mock.patch("livekit.agents.get_job_context", lambda: NS(delete_room=delete_room))
        self.job.start()

    def tearDown(self):
        self.job.stop()

    def r(self, number=""):
        return self.agent.Receptionist(BIZ, self.agent.CallState(caller_number=number))

    def save(self, r, number):
        return run(r.save_job(name="Mark", suburb="Preston", problem="leak under the sink", urgency="routine",
                              callback_number=number, callback_time="this afternoon"))

    def test_this_number_uses_the_real_caller_id(self):
        r = self.r(MOB)
        out = self.save(r, "caller ID")
        self.assertEqual(r.state.job["callback_number"], MOB_FMT)
        self.assertEqual(r.state.job["callback_source"], "caller_id")
        self.assertIn("number ending two six six", out)

    def test_partial_number_is_refused_once_then_saved_without_one(self):
        r = self.r()
        out = self.save(r, "0412")
        self.assertIsNone(r.state.job)
        self.assertIn("Not saved yet", out)
        out = self.save(r, "0412")
        self.assertEqual(r.state.job["callback_number"], "")          # never "0412"
        self.assertEqual(r.state.job["callback_source"], "none")
        self.assertIn("without a callback number", out)

    def test_full_number_after_a_retry(self):
        r = self.r()
        self.save(r, "0412")
        self.save(r, "0412 345 678")
        self.assertEqual(r.state.job["callback_number"], "0412 345 678")

    def test_end_call_with_a_refused_save_does_not_hang_up(self):
        r = self.r()
        self.save(r, "")                                              # refused: no number yet
        out = run(r.end_call(FakeCtx("Can I grab your number?")))      # same step: must not hang up on the question
        self.assertIn("Not hanging up yet", out)
        self.assertEqual(self.deleted, [])
        self.save(r, "0412 345 678")
        run(r.end_call(FakeCtx("Thanks, Dave will call you. Bye.")))
        self.assertEqual(self.deleted, [1])

    def test_end_call_after_the_goodbye_hangs_up_at_once(self):
        r = self.r()
        self.save(r, "0412 345 678")
        out = run(r.end_call(FakeCtx("Leak in Preston, Dave will call this afternoon. Thanks for calling, Mark.")))
        self.assertIsNone(out)                    # no refusal, so no second goodbye
        self.assertEqual(self.deleted, [1])
        self.assertEqual((r.state.agent_hung_up, r.state.ended_reason), (True, "goodbye"))
        self.assertIsNone(run(r.end_call(FakeCtx("again"))))   # a second end_call does nothing
        self.assertEqual(self.deleted, [1])

    def test_end_call_after_a_question_does_not_hang_up(self):
        r = self.r()
        self.assertIsNone(run(r.end_call(FakeCtx("So that's oh four one two, five five five, one nine three?"))))
        self.assertFalse(r.state.agent_hung_up)
        self.assertEqual(self.deleted, [])

    def test_end_call_with_nothing_said_asks_for_one_goodbye(self):
        r = self.r()
        out = run(r.end_call(FakeCtx("")))
        self.assertIn("short goodbye", out)
        self.assertIn("never twice", out)
        self.assertTrue(r.state.hangup_pending)
        self.assertEqual(self.deleted, [])
        run(r.end_call(FakeCtx("")))              # asked again without speaking: hang up anyway, no loop
        self.assertEqual(self.deleted, [1])


class Timers(unittest.TestCase):
    def t(self, **kw):
        kw = {"max_s": 900, "wrap_before_s": 60, "check_s": 15, "hangup_s": 30, "stall_s": 8, "think_stall_s": 10} | kw
        return callguard.CallTimers(0.0, **kw)

    def ticks(self, t, start, end):
        return [(s, a) for s in range(start, end) if (a := t.tick(float(s)))]

    def test_silence_asks_once_then_hangs_up(self):
        t = self.t()
        t.agent("speaking", 0.5); t.agent("listening", 3.0)          # the greeting ends at 3 s
        self.assertEqual(self.ticks(t, 4, 30), [(18, "still_there")])
        t.agent("speaking", 18.1); t.agent("listening", 19.0)         # "are you still there?"
        self.assertEqual(self.ticks(t, 19, 60), [(34, "silence_end")])  # 15 s after asking, ~31 s after the caller last spoke
        self.assertIsNone(t.tick(200.0))                              # once

    def test_caller_answering_resets_the_silence(self):
        t = self.t()
        t.agent("listening", 3.0)
        self.assertEqual([a for _, a in self.ticks(t, 4, 19)], ["still_there"])
        t.user("speaking", 19.0); t.user("listening", 20.0)
        t.agent("thinking", 20.2); t.agent("speaking", 20.8); t.agent("listening", 23.0)
        self.assertEqual([a for _, a in self.ticks(t, 24, 37)], [])   # quiet again, but less than 15 s
        self.assertEqual([a for _, a in self.ticks(t, 37, 40)], ["still_there"])

    def test_long_talk_is_never_silence(self):
        t = self.t()
        t.user("speaking", 1.0)
        self.assertEqual([a for _, a in self.ticks(t, 2, 100)], [])

    def test_max_length_wraps_up_then_ends(self):
        t = self.t()
        t.user("speaking", 1.0)                   # a robocall talking the whole time
        acts = self.ticks(t, 2, 1000)
        self.assertEqual(acts, [(840, "wrap_up"), (900, "max_end")])

    def test_stall_after_the_caller_spoke(self):
        t = self.t()
        t.user("speaking", 1.0); t.user("listening", 3.0)
        self.assertEqual(self.ticks(t, 4, 12), [(11, "stall")])
        self.assertEqual(self.ticks(t, 12, 15), [])                    # once per turn

    def test_noise_at_the_start_is_not_a_stall(self):
        """2026-11-26: noise or the line's echo of the greeting tripped the voice detector with no words, and 8 s later
        she said "Sorry, I didn't catch that" before the caller had spoken. With need_words, only heard words count."""
        def start(t):
            t.agent("speaking", 0.5); t.user("speaking", 2.0); t.user("listening", 2.6); t.agent("listening", 5.0)
            return t
        self.assertEqual(self.ticks(start(self.t()), 3, 19), [(11, "stall")])        # the old behaviour: the bug
        self.assertEqual(self.ticks(start(self.t(need_words=True)), 3, 19), [])
        self.assertEqual(self.ticks(start(self.t(need_words=True)), 3, 25), [(20, "still_there")])   # the silence check still works

    def test_words_with_no_reply_are_still_a_stall(self):
        t = self.t(need_words=True)
        t.agent("speaking", 0.5); t.agent("listening", 3.0)
        t.user("speaking", 4.0); t.heard(4.5); t.user("listening", 6.0)
        self.assertEqual(self.ticks(t, 7, 15), [(14, "stall")])
        t.agent("thinking", 15.0); t.agent("speaking", 15.5); t.agent("listening", 17.0)   # she answered
        t.user("speaking", 18.0); t.user("listening", 18.5)                               # then only noise
        self.assertEqual([a for _, a in self.ticks(t, 19, 30)], [])

    def test_stuck_thinking_is_a_stall(self):
        t = self.t()
        t.user("speaking", 1.0); t.user("listening", 2.0); t.agent("thinking", 2.1)
        self.assertEqual(self.ticks(t, 3, 14), [(13, "stall")])

    def test_a_normal_reply_is_not_a_stall(self):
        t = self.t()
        t.user("speaking", 1.0); t.user("listening", 2.0); t.agent("thinking", 2.1); t.agent("speaking", 3.5); t.agent("listening", 6.0)
        self.assertEqual(self.ticks(t, 3, 20), [])


class Lines(unittest.TestCase):
    def test_every_fallback_line_is_recorded(self):
        lines = callguard.load_lines()
        self.assertEqual(sorted(lines), sorted(callguard.LINES))
        for k, (pcm, rate) in lines.items():
            self.assertEqual(rate, 24000, k)
            self.assertGreater(len(pcm) / 2 / rate, 0.6, k)
        for k, text in callguard.LINES.items():                     # shared by every business: no names
            self.assertNotIn("Ridgeline", text); self.assertNotIn("Dave", text); self.assertNotIn("Jessa", text)

    def test_frames_cover_the_audio(self):
        import agent
        pcm, rate = callguard.load_line("still_there")
        frames = agent._frames(pcm, rate)
        self.assertEqual(frames[0].samples_per_channel, rate // 50)
        self.assertGreaterEqual(sum(f.samples_per_channel for f in frames) * 2, len(pcm))


class Greeting(unittest.TestCase):
    def test_fixed_opening(self):
        import agent, memory
        self.assertEqual(agent.opening_line(BIZ, None), "Hi, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?")
        note = memory.merge(None, job={"name": "Sarah", "suburb": "Preston", "problem": "hot water leaking", "address": ""})
        self.assertIn("Hi Sarah", agent.opening_line(BIZ, note))
        self.assertIn("I can take a message", agent.opening_line(businesses.unmatched_business(), None))

    def test_greeting_follows_a_rename(self):
        """The default greeting is a template: renaming the receptionist or the business changes what callers hear."""
        import agent
        b = dict(BIZ, receptionist_name="Sam")
        self.assertEqual(agent.opening_line(b, None), "Hi, thanks for calling Ridgeline Plumbing, this is Sam, how can I help?")
        b["name"] = "Dave's Plumbing"
        self.assertEqual(agent.opening_line(b, None), "Hi, thanks for calling Dave's Plumbing, this is Sam, how can I help?")
        # an old default saved filled in moves to the new default; a custom greeting with placeholders is filled in
        old = dict(BIZ, receptionist_name="Sam", greeting="Hi, Ridgeline Plumbing, this is Sam, how can I help?")
        self.assertEqual(agent.opening_line(old, None), "Hi, thanks for calling Ridgeline Plumbing, this is Sam, how can I help?")
        own = dict(BIZ, receptionist_name="Mia", greeting="Hello, {business}, {name} speaking.")
        self.assertEqual(agent.opening_line(own, None), "Hello, Ridgeline Plumbing, Mia speaking.")
        self.assertEqual(agent.opening_line(dict(BIZ, greeting="Ridgeline, Jo here, what's up?"), None), "Ridgeline, Jo here, what's up?")

    def test_old_default_with_other_names_is_the_default(self):
        """a test call, 2026-11-25: the old card had saved its default filled in with the names of the day, and today's names
        differed, so callers heard 'Hi, Hartwell, this is TradieRing, how can I help?' word for word. Any filled-in old default is
        the new default with today's names; the tradie's own words are kept exactly."""
        import agent
        kav = dict(BIZ, name="Hartwell", receptionist_name="TradieRing")
        want = "Hi, thanks for calling Hartwell, this is TradieRing, how can I help?"
        for saved in ("Hi, Hartwell, this is TradieRing, how can I help?",       # today's names
                      "Hi, Hartwell, this is Jessa, how can I help?",            # renamed since
                      "Hi, Hartwell Pty, this is TradieRing, how can I help?",   # business renamed since
                      "hi, hartwell. This is TradieRing. How can I help?",       # the chat's wording of it
                      "Hi, {business}, this is TradieRing, how can I help?",
                      "Hi, {business}, this is {name}, how can I help?"):
            self.assertEqual(agent.opening_line(dict(kav, greeting=saved), None), want, saved)
        for own in ("Hi, Hartwell, this is TradieRing, how can I help? We're closed Mondays.",
                    "Hartwell, TradieRing here. How can I help?", "G'day mate, Hartwell here"):
            self.assertEqual(agent.opening_line(dict(kav, greeting=own), None), own)
        self.assertNotIn("G'day", agent.opening_line(kav, None))

    def test_greeting_audio_cache(self):
        import agent
        d = tempfile.mkdtemp()
        try:
            with mock.patch.object(agent, "TTS_CACHE", d):
                self.assertIsNone(agent.cached_audio("Hi there"))

                class FakeStream:
                    async def __aenter__(self): return self
                    async def __aexit__(self, *a): return False
                    def __aiter__(self):
                        async def gen():
                            for f in agent._frames(b"\x01\x00" * 24000, 24000):
                                yield NS(frame=f)
                        return gen()
                run(agent.cache_audio(NS(synthesize=lambda text: FakeStream()), "Hi there"))
                frames = agent.cached_audio("Hi there")
                self.assertEqual(sum(f.samples_per_channel for f in frames), 24000)
                self.assertIsNone(agent.cached_audio("Something else"))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Record(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old_calls, callrecord.CALLS = callrecord.CALLS, os.path.join(self.dir, "calls")
        self.old_outbox, notify.OUTBOX = notify.OUTBOX, os.path.join(self.dir, "calls", "outbox")
        self.env = mock.patch.dict(os.environ, {"CALLER_MEMORY_DB": os.path.join(self.dir, "m.db")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        callrecord.CALLS, notify.OUTBOX = self.old_calls, self.old_outbox
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, b, st):
        hist = NS(items=[NS(type="message", role="user", text_content="Leak under the sink, this number's fine", created_at=1_700_000_000)])
        with mock.patch("openai.AsyncOpenAI", side_effect=RuntimeError("offline")):
            return run(callrecord.write_record(b, st, hist, "room-x"))

    def test_no_number_is_said_plainly(self):
        import agent
        st = agent.CallState()
        st.job = {"name": "Mark", "suburb": "Preston", "problem": "leak", "urgency": "routine", "callback_number": "",
                  "callback_time": "afternoon", "address": "", "notes": ""}
        rec = self.write(BIZ, st)
        self.assertIn("Call back: no number given", rec["summary"])
        self.assertIn("Call back: no number given", open(rec["outbox"]).read())
        self.assertNotIn("0412", open(rec["outbox"]).read())

    def test_summary_rules_forbid_numbers_from_the_transcript(self):
        self.assertIn("ONLY the saved job record's callback_number", callrecord.SUMMARY_RULES)
        self.assertIn("No callback number given", callrecord.SUMMARY_RULES)

    def test_unmatched_call_is_recorded_with_an_alert_and_no_memory(self):
        import agent
        st = agent.CallState(caller_number=MOB, dialled_number="+61399999999")
        rec = self.write(businesses.unmatched_business(), st)
        self.assertTrue(rec["unmatched"])
        self.assertNotIn("memory", rec)
        self.assertIn("UNMATCHED NUMBER", open(rec["alert"]).read())

    def test_provider_failure_is_recorded(self):
        import agent
        st = agent.CallState()
        st.agent_hung_up, st.ended_reason = True, "provider_failure"
        st.errors = [{"kind": "llm_error", "detail": "timeout", "at": "x"}, {"kind": "llm_error", "detail": "timeout", "at": "y"}]
        rec = self.write(BIZ, st)
        self.assertEqual((rec["outcome"], rec["ended_reason"], len(rec["errors"])), ("provider_failure", "provider_failure", 2))
        self.assertIn("llm_error", open(rec["alert_errors"]).read())
        day = businesses.now_local(BIZ, st.started).strftime("%Y-%m-%d")
        self.assertEqual(json.load(open(os.path.join(callrecord.CALLS, day, "room-x.json")))["ended_reason"], "provider_failure")


if __name__ == "__main__":
    unittest.main()
