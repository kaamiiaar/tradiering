"""The job saved after the call from the transcript (JOB_SAVE=after, jobextract.py), with the model mocked. No keys, no network:
   .venv/bin/python -m unittest tests.test_jobextract -v
"""
import asyncio, json, os, shutil, tempfile, unittest
from types import SimpleNamespace as NS
from unittest import mock

import businesses, callguard, callrecord, example_bank, jobextract, notify, prompt, providers

BIZ = businesses.load_business("ridgeline-plumbing")
MOB = "+61491571266"             # ACMA's fiction range
CID = callguard.caller_id(MOB)
CALL = [{"role": "receptionist", "text": "Hi, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?"},
        {"role": "caller", "text": "Shower drain's blocked. Declan, Craigieburn."},
        {"role": "receptionist", "text": "What's the best number for Dave to call you on?"},
        {"role": "caller", "text": "Oh four nine one, five seven oh, one one four."},
        {"role": "receptionist", "text": "So that's oh four nine one, five seven oh, one one four?"},
        {"role": "caller", "text": "Yes."}]
JOB = {"name": "Declan", "suburb": "Craigieburn", "problem": "blocked shower drain", "urgency": "routine",
       "callback_number": "0491570114", "callback_time": "this arvo", "address": "", "notes": ""}


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class FakeClient:
    """openai.AsyncOpenAI's chat.completions.create: answers (or exceptions, or delays) in turn; records the requests."""
    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []
        self.chat = NS(completions=NS(create=self.create))

    async def create(self, **kw):
        self.sent.append(kw)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        if isinstance(a, float):
            await asyncio.sleep(a)
            a = {"job": None}
        return NS(choices=[NS(message=NS(content=json.dumps(a) if not isinstance(a, str) else a))],
                  usage=NS(prompt_tokens=700, completion_tokens=70, cost=0.0003, model_extra={}), provider="Parasail")


class ToJob(unittest.TestCase):
    def test_fields_and_number(self):
        j = jobextract.to_job({"job": JOB})
        self.assertEqual(j["callback_number"], "0491 570 114")
        self.assertEqual(j["callback_source"], "said")
        self.assertEqual([k for k in j if k != "saved_at"], ["name", "suburb", "problem", "urgency", "callback_number",
                                                             "callback_source", "callback_time", "address", "notes"])

    def test_partial_number_is_dropped_never_guessed(self):
        j = jobextract.to_job({"job": dict(JOB, callback_number="0491 570")})
        self.assertEqual((j["callback_number"], j["callback_source"]), ("", "none"))

    def test_caller_id_only_when_it_shows(self):
        self.assertEqual(jobextract.to_job({"job": dict(JOB, callback_number="caller ID")}, CID)["callback_number"], CID)
        self.assertEqual(jobextract.to_job({"job": dict(JOB, callback_number="caller ID")}, "")["callback_number"], "")

    def test_no_job(self):
        self.assertIsNone(jobextract.to_job({"job": None}))
        self.assertIsNone(jobextract.to_job({"job": {k: "" for k in jobextract.FIELDS}}))
        self.assertIsNone(jobextract.to_job("not a dict"))

    def test_bad_urgency_is_routine(self):
        self.assertEqual(jobextract.to_job({"job": dict(JOB, urgency="ASAP")})["urgency"], "routine")
        self.assertEqual(jobextract.to_job({"job": dict(JOB, urgency="Emergency")})["urgency"], "emergency")


class Extract(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"OPENROUTER_ORDER": "parasail,together,nebius", "OPENROUTER_FALLBACKS": "off"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_one_request_json_pinned_no_thinking(self):
        c = FakeClient({"job": JOB})
        job, info = run(jobextract.extract(BIZ, CALL, "", client=c))
        self.assertEqual(job["name"], "Declan")
        self.assertEqual(info["status"], "ok")
        self.assertEqual(info["cost"], 0.0003)
        kw = c.sent[0]
        self.assertEqual(len(c.sent), 1)
        self.assertEqual(kw["response_format"], {"type": "json_object"})
        self.assertEqual(kw["temperature"], 0)
        self.assertEqual(kw["extra_body"]["reasoning"], {"enabled": False})
        self.assertEqual(kw["extra_body"]["provider"]["order"], ["parasail", "together", "nebius"])
        self.assertIs(kw["extra_body"]["provider"]["allow_fallbacks"], False)
        self.assertTrue(kw["extra_body"]["provider"]["zdr"])
        self.assertIn("Caller: Oh four nine one", kw["messages"][1]["content"])

    def test_caller_id_rule_in_the_prompt(self):
        sys_cid = jobextract.messages(BIZ, CALL, CID)[0]["content"]
        sys_none = jobextract.messages(BIZ, CALL, "")[0]["content"]
        self.assertIn("ends in two six six", sys_cid)
        self.assertIn('Write "caller ID"', sys_cid)
        self.assertIn('never write "caller ID"', sys_none)
        self.assertIn("Never invent", sys_none)

    def test_no_caller_words_no_request(self):
        c = FakeClient()
        job, info = run(jobextract.extract(BIZ, CALL[:1], "", client=c))
        self.assertIsNone(job)
        self.assertEqual(info["status"], "no_words")
        self.assertEqual(c.sent, [])

    def test_wrong_number_is_no_job(self):
        job, info = run(jobextract.extract(BIZ, CALL, "", client=FakeClient({"job": None})))
        self.assertIsNone(job)
        self.assertEqual(info["status"], "no_job")

    def test_retry_without_the_pin_then_give_up(self):
        c = FakeClient(RuntimeError("host down"), {"job": JOB})
        job, info = run(jobextract.extract(BIZ, CALL, "", client=c))
        self.assertEqual(job["suburb"], "Craigieburn")
        self.assertFalse(info["pinned"])
        self.assertNotIn("order", c.sent[1]["extra_body"]["provider"])
        self.assertTrue(c.sent[1]["extra_body"]["provider"]["zdr"])
        job, info = run(jobextract.extract(BIZ, CALL, "", client=FakeClient("not json", RuntimeError("x"))))
        self.assertIsNone(job)
        self.assertTrue(info["status"].startswith("failed"))

    def test_timeout(self):
        job, info = run(jobextract.extract(BIZ, CALL, "", client=FakeClient(5.0, 5.0), timeout=0.8))
        self.assertIsNone(job)
        self.assertTrue(info["status"].startswith("failed"))
        self.assertLess(info["s"], 1.5)


class Toggle(unittest.TestCase):
    def test_job_save_defaults(self):
        with mock.patch.dict(os.environ, {"JESSA_BRAIN": "new", "JOB_SAVE": "", "OPENROUTER_API_KEY": "k"}):
            self.assertEqual(providers.job_save(), "after")
        with mock.patch.dict(os.environ, {"JESSA_BRAIN": "new", "JOB_SAVE": "tool", "OPENROUTER_API_KEY": "k"}):
            self.assertEqual(providers.job_save(), "tool")
        with mock.patch.dict(os.environ, {"JESSA_BRAIN": "legacy", "JOB_SAVE": "", "OPENROUTER_API_KEY": "k"}):
            self.assertEqual(providers.job_save(), "tool")
        with mock.patch.dict(os.environ, {"JESSA_BRAIN": "new", "JOB_SAVE": "after", "OPENROUTER_API_KEY": ""}):
            self.assertEqual(providers.job_save(), "tool")       # no key for the extraction: keep the tool

    def test_no_save_job_tool_prompt_or_example_lines(self):
        import agent
        with mock.patch.dict(os.environ, {"JOB_SAVE": "after", "OPENROUTER_API_KEY": "k", "EXAMPLES": "bank"}):
            r = agent.Receptionist(BIZ, agent.CallState(caller_number=MOB))
            names = {getattr(t, "id", "") for t in r.tools}
            self.assertNotIn("save_job", names)
            self.assertTrue({"end_call", "transfer_to_owner"} <= names, names)
            self.assertNotIn("save_job", prompt.full_prompt(BIZ, CID))
            self.assertNotIn("save_job", prompt.full_prompt(dict(BIZ, unmatched=True), ""))
            lib = example_bank.library_for(BIZ)
            text = example_bank.render(lib.convs, example_bank.values(BIZ, CID))
            self.assertNotIn("save_job", text)
            self.assertNotIn("← Saved", text)
        with mock.patch.dict(os.environ, {"JOB_SAVE": "tool", "OPENROUTER_API_KEY": "k"}):
            r = agent.Receptionist(BIZ, agent.CallState(caller_number=MOB))
            self.assertIn("save_job", {getattr(t, "id", "") for t in r.tools})
            self.assertIn("save_job", prompt.full_prompt(BIZ, CID))

    def test_no_save_tool_gives_the_caller_a_turn_before_bye(self):
        lines = [("Q", "Yes."), ("A", "Leak in Preston, Dave will call after 3."), ("call", 'save_job {"name": "Sam"}'),
                 ("result", "Saved. If you haven't yet..."), ("A", "Bye Sam."), ("call", "end_call {}")]
        out = example_bank.no_save_tool(lines)
        self.assertEqual([k for k, _ in out], ["Q", "A", "Q", "A", "call"])     # summary, the caller answers, then bye
        self.assertEqual(out[1][1], "Thanks Sam, leak in Preston, Dave will call after 3. Anything else I can help you with?")
        self.assertIn(out[2][1], example_bank.NOTHING_ELSE)
        self.assertEqual(out[3], ("A", "Bye Sam."))
        out = example_bank.no_save_tool([("A", "Thanks Jo, tap in {suburb}."), ("call", 'save_job {"name": "Jo"}'), ("result", "Saved."),
                                         ("A", "Thanks Jo, bye.")])
        self.assertEqual(out[0][1], "Thanks Jo, tap in {suburb}. Anything else I can help you with?")
        self.assertEqual(out[2][1], "No worries Jo, bye.")
        self.assertEqual(example_bank.no_save_tool([("result", "Saved."), ("Q", "Thanks.")]), [("Q", "Thanks.")])
        self.assertEqual(example_bank.no_save_tool([("call", "transfer_to_owner {}"), ("result", "Noted.")]),
                         [("call", "transfer_to_owner {}"), ("result", "Noted.")])


class Goodbye(unittest.TestCase):
    def test_goodbye_with_no_end_call(self):
        for t in ("Thanks Declan, bye.", "No worries Jordan, bye for now.", "Thanks Sam, bye now", "Have a good night.",
                  "No worries, thanks for calling.", "No worries Mel, thank you for calling", "Thanks for the call."):
            self.assertTrue(callguard.is_goodbye(t), t)
        for t in ("Bye?", "Is the number you're calling from best?", "What's the problem, bye the way", "", "Dave will call you today.",
                  "Hi, thanks for calling Brightside Flooring, this is Jessa. How can I help?", "Thanks for calling, what's the job?"):
            self.assertFalse(callguard.is_goodbye(t), t)


class NowNote(unittest.TestCase):
    def test_after_hours_note_states_the_opening_time_and_no_promise(self):
        import agent, datetime
        night = datetime.datetime(2026, 11, 25, 2, 54, tzinfo=datetime.timezone(datetime.timedelta(hours=11)))
        note = agent.now_line(BIZ, night, note=True)
        self.assertIn("2:54 am", note)
        self.assertIn("after hours; the business opens Wednesday 07:00", note)
        self.assertNotIn("first thing", note)
        self.assertIn("first thing this morning", agent.now_line(BIZ, night))      # the tool's answer (legacy) is unchanged


class Record(unittest.TestCase):
    """write_record: the job is extracted first, so the summary, memory and push see it; failure keeps the call, with no job."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old_calls, callrecord.CALLS = callrecord.CALLS, os.path.join(self.dir, "calls")
        self.old_outbox, notify.OUTBOX = notify.OUTBOX, os.path.join(self.dir, "calls", "outbox")
        self.env = mock.patch.dict(os.environ, {"CALLER_MEMORY_DB": os.path.join(self.dir, "m.db"), "JOB_SAVE": "after",
                                                "OPENROUTER_API_KEY": "k"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        callrecord.CALLS, notify.OUTBOX = self.old_calls, self.old_outbox
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, extract):
        import agent
        st = agent.CallState(caller_number=MOB)
        hist = NS(items=[NS(type="message", role="user", text_content="Leak under the sink, this number's fine", created_at=1_700_000_000)])
        seen = {}

        async def summarise(business, record, *a, **kw):
            seen["job_at_summary"] = record.get("job")
            return "summary", None
        with mock.patch.object(jobextract, "extract", extract), mock.patch.object(callrecord, "summarise", summarise):
            rec = run(callrecord.write_record(BIZ, st, hist, "room-x"))
        return rec, seen

    def test_job_from_the_transcript_before_the_summary(self):
        async def extract(business, transcript, caller_id, **kw):
            self.assertEqual(caller_id, CID)
            self.assertEqual(transcript[0]["role"], "caller")
            return jobextract.to_job({"job": dict(JOB, callback_number="caller ID")}, caller_id), {"status": "ok", "s": 0.7, "cost": 0.0003}
        rec, seen = self.write(extract)
        self.assertEqual(rec["outcome"], "job_taken")
        self.assertEqual(rec["job"]["callback_number"], CID)
        self.assertEqual(seen["job_at_summary"]["name"], "Declan")
        self.assertEqual(rec["job_extract"]["status"], "ok")
        self.assertEqual(rec["errors"], [])

    def test_failure_keeps_the_transcript_with_no_job(self):
        async def extract(*a, **kw):
            return None, {"status": "failed: TimeoutError: ", "s": 10.0}
        rec, seen = self.write(extract)
        self.assertIsNone(rec["job"])
        self.assertEqual(rec["outcome"], "no_job_taken")
        self.assertTrue(rec["transcript"])
        self.assertEqual(rec["errors"][0]["kind"], "job_extract")

    def test_a_job_saved_by_the_tool_is_kept(self):
        import agent
        called = []

        async def extract(*a, **kw):
            called.append(1)
            return None, {"status": "no_job"}
        st = agent.CallState()
        st.job = dict(JOB, callback_source="said")
        with mock.patch.object(jobextract, "extract", extract), \
                mock.patch.object(callrecord, "summarise", lambda *a, **kw: asyncio.sleep(0, ("s", None))):
            rec = run(callrecord.write_record(BIZ, st, NS(items=[]), "room-y"))
        self.assertEqual(called, [])
        self.assertEqual(rec["job"]["name"], "Declan")


if __name__ == "__main__":
    unittest.main()
