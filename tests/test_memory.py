"""Offline checks for returning-caller memory (memory.py and its hooks in callrecord.py / agent.py). No keys, no network:
   .venv/bin/python -m unittest tests.test_memory -v
"""
import asyncio, datetime, json, os, shutil, tempfile, unittest
from types import SimpleNamespace as NS
from unittest import mock

import businesses, callrecord, memory

BIZ = businesses.load_business("ridgeline-plumbing")
OTHER = dict(BIZ, slug="other-plumbing", name="Other Plumbing")
SARAH = "+61491571266"          # ACMA's fiction range: never a real person's phone
D = datetime.date(2026, 11, 3)


def job(**kw):
    j = {"name": "Sarah", "suburb": "Preston", "problem": "hot water system leaking", "urgency": "urgent",
         "callback_number": "0491 571 266", "callback_time": "after 5", "address": "", "notes": ""}
    j.update(kw)
    return j


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="memory-test-")
        self.env = mock.patch.dict(os.environ, {"CALLER_MEMORY_DB": os.path.join(self.dir, "memory.db"), "CALLER_MEMORY": "1"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)


class Numbers(unittest.TestCase):
    def test_forms_of_the_same_number(self):
        for n in ("+61491571266", "+61 491 571 266", "0491 571 266", "0491571266", "61491571266", "491571266",
                  "tel:+61491571266", "sip:+61491571266@pstn.example", "0011 61 491 571 266"):
            self.assertEqual(memory.e164(n), SARAH, n)
        self.assertEqual(memory.e164("03 9123 4567"), "+61391234567")
        self.assertEqual(memory.e164("+44 20 7946 0000"), "+442079460000")

    def test_withheld_private_and_junk_get_nothing(self):
        for n in ("", None, "anonymous", "Anonymous", "private", "restricted", "unknown", "Withheld", "sip:anonymous@x",
                  "0", "000", "+0000000", "12345", "abc", "+1234567890123456"):
            self.assertEqual(memory.e164(n), "", n)


class Merge(unittest.TestCase):
    def test_first_call_from_the_job(self):
        n = memory.merge(None, job=job(), facts={"preferences": ["only free after 5pm", "has a dog"]}, when=D)
        self.assertEqual((n["name"], n["suburb"], n["calls"], n["last_call"]), ("Sarah", "Preston", 1, "2026-11-03"))
        self.assertEqual(n["jobs"], [{"date": "2026-11-03", "what": "hot water system leaking", "suburb": "Preston"}])
        self.assertEqual(n["preferences"], ["only free after 5pm", "has a dog"])

    def test_second_call_updates_instead_of_appending(self):
        n1 = memory.merge(None, job=job(address="12 Gilbert Rd, Preston"), facts={"preferences": ["has a dog"]}, when=D)
        later = D + datetime.timedelta(days=9)
        n2 = memory.merge(n1, job=job(problem="tap dripping in the laundry", name=""), facts={"preferences": None}, when=later)
        self.assertEqual(n2["name"], "Sarah")                                   # kept, not blanked
        self.assertEqual(n2["address"], "12 Gilbert Rd, Preston")               # same suburb: address kept
        self.assertEqual([j["what"] for j in n2["jobs"]], ["tap dripping in the laundry", "hot water system leaking"])
        self.assertEqual(n2["preferences"], ["has a dog"])                      # no new list from the model: old one kept
        self.assertEqual((n2["calls"], n2["last_call"]), (2, "2026-11-12"))
        n3 = memory.merge(n2, job=job(problem="tap dripping in the laundry"), when=later)   # same job, same day: replaced
        self.assertEqual(len(n3["jobs"]), 2)

    def test_model_list_replaces_preferences_deduped_and_capped(self):
        old = memory.merge(None, job=job(), facts={"preferences": ["only free after 5pm"]}, when=D)
        n = memory.merge(old, facts={"preferences": ["free mornings now", "Has a dog", "has a dog", "a", "b", "c", "d", "e"]}, when=D)
        self.assertEqual(n["preferences"][:2], ["free mornings now", "Has a dog"])
        self.assertEqual(len(n["preferences"]), memory.MAX_PREFS)

    def test_moved_suburb_drops_the_old_address(self):
        old = memory.merge(None, job=job(address="12 Gilbert Rd, Preston"), when=D)
        n = memory.merge(old, job=job(suburb="Reservoir"), when=D)
        self.assertEqual((n["suburb"], n["address"]), ("Reservoir", ""))
        n = memory.merge(old, job=job(suburb="Reservoir", address="4 Broadway, Reservoir"), when=D)
        self.assertEqual(n["address"], "4 Broadway, Reservoir")

    def test_size_is_capped(self):
        note = None
        for i in range(30):
            note = memory.merge(note, job=job(problem=f"job number {i} " + "x" * 120),
                                facts={"preferences": [f"preference {k} " + "y" * 90 for k in range(10)]},
                                when=D + datetime.timedelta(days=i))
        self.assertLessEqual(len(json.dumps(note, ensure_ascii=False)), memory.MAX_NOTE)
        self.assertLessEqual(len(note["jobs"]), memory.MAX_JOBS)
        self.assertTrue(note["jobs"][0]["what"].startswith("job number 29"))      # newest kept
        self.assertEqual(note["calls"], 30)
        self.assertTrue(all(len(j["what"]) <= memory.MAX_LINE for j in note["jobs"]))

    def test_sensitive_lines_are_never_kept(self):
        n = memory.merge(None, job=job(), when=D, facts={"preferences": [
            "card number 4111 1111 1111 1111", "on medication for anxiety", "call 0412 345 678 instead", "prefers Mandarin",
            "BSB is 063-000"]})
        self.assertEqual(n["preferences"], ["prefers Mandarin"])


class Store(Temp):
    def test_lookup_forget_and_per_business(self):
        note = memory.merge(None, job=job(), when=D)
        memory.put(BIZ["slug"], "0491 571 266", note)
        self.assertEqual(memory.get(BIZ["slug"], SARAH)["name"], "Sarah")
        self.assertEqual(memory.get(BIZ["slug"], "+61 491 571 266")["name"], "Sarah")       # any form of the number
        self.assertIsNone(memory.get(OTHER["slug"], SARAH))                                  # another tradie never sees it
        self.assertEqual([c["number"] for c in memory.list_for(BIZ["slug"])], [SARAH])
        self.assertTrue(memory.forget(BIZ["slug"], "0491571266"))
        self.assertIsNone(memory.get(BIZ["slug"], SARAH))
        self.assertFalse(memory.forget(BIZ["slug"], SARAH))

    def test_withheld_number_never_looked_up_or_saved(self):
        for n in ("", "anonymous", "private"):
            memory.put(BIZ["slug"], n, {"name": "X"})
            self.assertIsNone(memory.get(BIZ["slug"], n))
            rec = {"caller_number": n, "transcript": [{"role": "caller", "text": "hi"}], "job": job()}
            self.assertEqual(memory.remember_call(BIZ, rec, {}), "no_number")
        self.assertFalse(os.path.exists(os.environ["CALLER_MEMORY_DB"]) and memory.list_for(BIZ["slug"]))

    def test_switched_off(self):
        memory.put(BIZ["slug"], SARAH, {"name": "Sarah", "jobs": []})
        with mock.patch.dict(os.environ, {"CALLER_MEMORY": "0"}):
            self.assertIsNone(memory.get(BIZ["slug"], SARAH))
            self.assertEqual(memory.remember_call(BIZ, {"caller_number": SARAH}, {}), "off")

    def test_lookup_is_fast(self):
        import time
        memory.put(BIZ["slug"], SARAH, memory.merge(None, job=job(), when=D))
        for i in range(200):
            memory.put(BIZ["slug"], f"+6149157{1000 + i}", {"name": f"C{i}"})
        t = time.perf_counter()
        for _ in range(50):
            memory.get(BIZ["slug"], SARAH)
        self.assertLess((time.perf_counter() - t) / 50, 0.02)              # a few ms at most, cold connection each time

    def test_remember_call_flow(self):
        rec = {"caller_number": SARAH, "started_at": "2026-11-03T06:00:00+00:00", "job": job(),
               "transcript": [{"role": "caller", "text": "hot water's leaking"}]}
        self.assertEqual(memory.remember_call(BIZ, rec, {"preferences": ["has a dog"]}), "saved")
        self.assertEqual(memory.get(BIZ["slug"], SARAH)["preferences"], ["has a dog"])
        self.assertEqual(memory.remember_call(BIZ, dict(rec, transcript=[]), {}), "silent")
        self.assertEqual(memory.get(BIZ["slug"], SARAH)["calls"], 1)                           # a silent call changes nothing
        other = dict(rec, job=job(name="Tom", problem="blocked drain"))
        memory.remember_call(BIZ, other, {"not_them": True})                                    # someone else on that number
        n = memory.get(BIZ["slug"], SARAH)
        self.assertEqual((n["name"], n["calls"], n["preferences"], len(n["jobs"])), ("Tom", 1, [], 1))
        self.assertEqual(memory.remember_call(BIZ, rec, {}, forget_requested=True), "forgotten")
        self.assertIsNone(memory.get(BIZ["slug"], SARAH))
        nothing = dict(rec, job=None)
        self.assertEqual(memory.remember_call(BIZ, nothing, {}), "nothing")                     # no name, no job: nothing kept


class Prompt(unittest.TestCase):
    def test_new_caller_gets_nothing_extra(self):
        self.assertEqual(memory.prompt_block(None, BIZ), "")
        self.assertEqual(memory.prompt_block({"name": "", "jobs": [], "preferences": []}, BIZ), "")

    def test_returning_caller_block(self):
        note = memory.merge(None, job=job(address="12 Gilbert Rd, Preston"), facts={"preferences": ["only free after 5pm"]}, when=D)
        p = memory.prompt_block(note, BIZ, today=D + datetime.timedelta(days=9))
        for s in ("Sarah", "12 Gilbert Rd, Preston", "3 November (9 days ago) hot water system leaking (Preston)", "only free after 5pm",
                  "confirm the address", "forget_caller", "not Sarah", "let them tell you", "never read out"):
            self.assertIn(s, p)
        self.assertNotIn("is this about", p)              # no guessing why they're calling

    def test_internal_notes_are_never_in_the_block(self):
        note = memory.merge(None, job=job(problem="hot water system inspection (same issue)"), when=D)
        p = memory.prompt_block(note, BIZ, today=D)
        self.assertIn("hot water system inspection (Preston)", p)
        self.assertNotIn("same issue", p)

    def test_lean_prompt_gets_facts_only(self):
        import prompt
        from unittest import mock
        note = memory.merge(None, job=job(address="12 Gilbert Rd, Preston"), facts={"preferences": ["only free after 5pm"]}, when=D)
        with mock.patch.dict(os.environ, {"JESSA_PROMPT": "lean", "EXAMPLES": "bank"}):
            p = memory.prompt_block(note, BIZ, today=D + datetime.timedelta(days=9))
            full = memory.instructions(prompt.build_prompt(BIZ), note, BIZ, today=D)
        for s in ("# Returning caller", "Sarah", "12 Gilbert Rd, Preston", "only free after 5pm", "let them tell you"):
            self.assertIn(s, p)
        for s in ("confirm the address", "forget_caller", "Emergencies"):
            self.assertNotIn(s, p)
        self.assertIn('# Opening line\n"Hi Sarah, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?"', full)

    def test_greeting_is_the_usual_one_with_the_name(self):
        """2026-11-26: "it should just know their name that's it and pick up and see what they want"."""
        note = memory.merge(None, job=job(address="12 Gilbert Rd"), when=D)
        g = memory.greeting(note, BIZ)
        self.assertEqual(g, "Hi Sarah, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?")
        self.assertNotIn("hot water", g)
        kav = dict(BIZ, name="Hartwell", receptionist_name="Jessa")
        self.assertEqual(memory.greeting({"name": "Omar"}, kav), "Hi Omar, thanks for calling Hartwell, this is Jessa, how can I help?")
        # the tradie's own Greeting setting, with the name after "Hi" (a G'day or Hello swapped for it)
        self.assertEqual(memory.greeting({"name": "Sarah"}, dict(BIZ, greeting="G'day, Dave's Plumbing!")), "Hi Sarah, Dave's Plumbing!")
        self.assertEqual(memory.greeting({"name": "Sarah"}, dict(BIZ, greeting="Hello, {business}, {name} speaking.")),
                         "Hi Sarah, Ridgeline Plumbing, Jessa speaking.")
        self.assertEqual(memory.greeting({"name": "Sarah"}, dict(BIZ, greeting="Ridgeline, Jo here, what's up?")),
                         "Hi Sarah, Ridgeline, Jo here, what's up?")
        # no name remembered: the plain usual greeting
        nameless = memory.merge(None, job=job(name=""), when=D)
        self.assertEqual(memory.greeting(nameless, BIZ), "Hi, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?")
        import agent
        self.assertEqual(agent.opening_line(BIZ, note), g)
        self.assertEqual(agent.opening_line(BIZ, nameless), "Hi, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?")

    def test_agent_gets_the_block_and_the_tool_only_with_a_number(self):
        import agent
        note = memory.merge(None, job=job(), when=D)
        with_note = agent.Receptionist(BIZ, agent.CallState(caller_number=SARAH, caller_note=note))
        self.assertIn("# Returning caller", with_note.instructions)
        self.assertIn('# Opening line\n"Hi Sarah, thanks for calling Ridgeline Plumbing, this is Jessa, how can I help?"', with_note.instructions)
        self.assertNotIn('# Opening line\n"Hi, Ridgeline Plumbing, this is Jessa, how can I help?"', with_note.instructions)
        self.assertIn("forget_caller", [t.info.name for t in with_note.tools])
        web = agent.Receptionist(BIZ, agent.CallState())
        self.assertNotIn("# Returning caller", web.instructions)
        self.assertNotIn("forget_caller", [t.info.name for t in web.tools])
        withheld = agent.Receptionist(BIZ, agent.CallState(caller_number="anonymous"))
        self.assertNotIn("forget_caller", [t.info.name for t in withheld.tools])

    def test_test_caller_only_when_switched_on(self):
        meta = json.dumps({"business": "ridgeline-plumbing", "caller_number": SARAH})
        with mock.patch.dict(os.environ, {"CALLER_MEMORY_TEST": ""}):
            self.assertEqual(memory.test_caller(meta), "")
        with mock.patch.dict(os.environ, {"CALLER_MEMORY_TEST": "1"}):
            self.assertEqual(memory.test_caller(meta), SARAH)
            self.assertEqual(memory.test_caller("not json"), "")


class FakeOpenAI:
    """Stands in for openai.AsyncOpenAI: returns `reply` and keeps the request."""
    seen: list = []
    reply = ""

    def __init__(self, *a, **k):
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kw):
        FakeOpenAI.seen.append(kw)
        return NS(choices=[NS(message=NS(content=FakeOpenAI.reply))])


class WriteRecord(Temp):
    """The real write_record path: one summary call returns the text and the caller facts; the note is saved."""
    def setUp(self):
        super().setUp()
        self.old_calls, callrecord.CALLS = callrecord.CALLS, os.path.join(self.dir, "calls")
        self.notify = mock.patch("notify.send_summary", lambda b, r: "")
        self.notify.start()
        FakeOpenAI.seen = []

    def tearDown(self):
        self.notify.stop()
        callrecord.CALLS = self.old_calls
        super().tearDown()

    def _call(self, number, reply):
        import agent
        FakeOpenAI.reply = reply
        st = agent.CallState(caller_number=number)
        st.job = job()
        hist = NS(items=[NS(type="message", role="user", text_content="Hot water's leaking again", created_at=1_700_000_000)])
        with mock.patch("openai.AsyncOpenAI", FakeOpenAI):
            loop = asyncio.new_event_loop()          # not asyncio.run: it unsets the loop, which AgentSession() in other tests needs
            try:
                return loop.run_until_complete(callrecord.write_record(BIZ, st, hist, "room-1"))
            finally:
                loop.close()

    def test_one_call_gives_summary_and_memory(self):
        rec = self._call(SARAH, json.dumps({"summary": "Sarah in Preston: hot water leaking.", "caller": {"preferences": ["has a dog"]}}))
        self.assertEqual(len(FakeOpenAI.seen), 1)                                   # no second model call
        self.assertEqual(FakeOpenAI.seen[0]["response_format"], {"type": "json_object"})
        self.assertEqual(rec["summary"], "Sarah in Preston: hot water leaking.")
        self.assertEqual(rec["memory"], "saved")
        self.assertEqual(memory.get(BIZ["slug"], SARAH)["preferences"], ["has a dog"])
        # the second call's summary request carries what's already remembered
        self._call(SARAH, json.dumps({"summary": "Sarah again.", "caller": {"preferences": ["has a dog", "only free after 5pm"]}}))
        self.assertIn('"has a dog"', FakeOpenAI.seen[1]["messages"][0]["content"])
        self.assertEqual(memory.get(BIZ["slug"], SARAH)["calls"], 2)

    def test_withheld_number_keeps_the_old_summary_call(self):
        rec = self._call("anonymous", "Sarah in Preston: hot water leaking.")
        self.assertNotIn("response_format", FakeOpenAI.seen[0])
        self.assertEqual(rec["summary"], "Sarah in Preston: hot water leaking.")
        self.assertNotIn("memory", rec)
        self.assertEqual(memory.list_for(BIZ["slug"]), [])

    def test_bad_json_still_gives_a_summary_and_the_job_is_remembered(self):
        rec = self._call(SARAH, "{not json")
        self.assertIn("Sarah in Preston", rec["summary"])                            # the fallback summary from the job
        self.assertEqual(memory.get(BIZ["slug"], SARAH)["name"], "Sarah")


if __name__ == "__main__":
    unittest.main()


class SkipListTests(unittest.TestCase):
    def test_skipped_number_reads_as_new_caller(self):
        import memory
        with mock.patch.dict(os.environ, {"CALLER_MEMORY_SKIP": "0491 570 006, 0412000000"}):
            self.assertTrue(memory.skipped("+61491570006"))
            self.assertTrue(memory.skipped("0491570006"))
            self.assertFalse(memory.skipped("+61411111111"))
            self.assertIsNone(memory.get("hartwell", "+61491570006"))
        with mock.patch.dict(os.environ, {"CALLER_MEMORY_SKIP": ""}):
            self.assertFalse(memory.skipped("+61491570006"))
