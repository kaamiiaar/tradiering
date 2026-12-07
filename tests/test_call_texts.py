"""Call texts on the shared mobile: the summary to the tradie and the text-back to an early hang-up both name the business, the text-back
goes once per caller per day and only to mobiles, and SEND_SMS off sends nothing. Offline: a fake sender, no network.
    .venv/bin/python -m unittest tests.test_call_texts -v"""
import datetime, os, shutil, tempfile, unittest
from unittest import mock

import notify

BIZ = {"slug": "dt-carpentry", "name": "DT Carpentry", "owner": "Dave", "hours": {"timezone": "Australia/Melbourne", "mon": "7:00-17:00"},
       "notify": {"sms": "0412 345 678"}, "textback_enabled": True, "missed_call_textback": "Hi, it's {owner} from {name}. Sorry I missed your call. I'll call you back {when}."}


class Sender:
    dev = False

    def __init__(self):
        self.sent = []

    def send(self, to, text):
        self.sent.append((to, text))


class CallTexts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="call-texts-")
        self.sender = Sender()
        self.p = [mock.patch.object(notify, "OUTBOX", os.path.join(self.dir, "outbox")), mock.patch.object(notify, "SEND_SMS", True),
                  mock.patch.object(notify, "TEXTBACK_ON", True),            # the text-back code, as it would run once switched back on
                  mock.patch.object(notify, "_sms_sender", lambda to, text: self.sender.send(to, text)),
                  mock.patch("notify.businesses.open_status", lambda b, now=None: {"callback": "today"})]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_with_business_adds_the_name_only_when_missing(self):
        self.assertEqual(notify.with_business(BIZ, "Sorry we missed your call."), "DT Carpentry: Sorry we missed your call.")
        self.assertEqual(notify.with_business(BIZ, "Hi, it's Dave from DT Carpentry."), "Hi, it's Dave from DT Carpentry.")

    def test_text_back_names_the_business_and_goes_once_a_day(self):
        now = datetime.datetime(2026, 11, 24, 10, 0, tzinfo=datetime.timezone.utc)
        self.assertTrue(notify.send_missed_call_textback(BIZ, "+61491571266", now))
        self.assertEqual(notify.send_missed_call_textback(BIZ, "+61491571266", now), "")
        self.assertEqual(len(self.sender.sent), 1)
        to, text = self.sender.sent[0]
        self.assertEqual(to, "+61491571266")
        self.assertIn("Dave from DT Carpentry", text)

    def test_template_without_the_name_gets_it(self):
        b = dict(BIZ, missed_call_textback="Sorry we missed your call. We'll call you back {when}.")
        notify.send_missed_call_textback(b, "0491571267")
        self.assertTrue(self.sender.sent[0][1].startswith("DT Carpentry: "))

    def test_who_gets_a_text_back(self):
        hung_up = {"ended_by": "caller", "caller_number": "+61491571266", "transcript": [{"role": "caller", "text": "hello?"}]}
        self.assertTrue(notify.should_text_back(BIZ, hung_up))
        self.assertFalse(notify.should_text_back(BIZ, dict(hung_up, job={"name": "x"})))
        self.assertFalse(notify.should_text_back(BIZ, dict(hung_up, caller_number="+61390001234")))      # a landline can't get a text
        self.assertFalse(notify.should_text_back(BIZ, dict(hung_up, caller_number="anonymous")))
        self.assertFalse(notify.should_text_back(BIZ, dict(hung_up, ended_by="receptionist")))
        self.assertFalse(notify.should_text_back(BIZ, dict(hung_up, transcript=[{"role": "caller", "text": "a"}, {"role": "caller", "text": "b"}])))
        self.assertFalse(notify.should_text_back(dict(BIZ, textback_enabled=False), hung_up))
        self.assertFalse(notify.should_text_back(dict(BIZ, unmatched=True), hung_up))

    def test_summary_goes_to_the_tradie_with_the_business_name(self):
        notify.send_summary(BIZ, {"room": "call-x", "summary": "Kim rang about a door."})
        (to, text), = self.sender.sent
        self.assertEqual(to, "0412 345 678")
        self.assertEqual(text, "New call\n\nKim rang about a door.\n\n\u2013 DT Carpentry")   # names the business last

    def test_summary_reads_like_the_push(self):
        rec = {"room": "call-y", "caller_number": "+61491570157", "summary": "Sam has a leak under the sink.",
               "job": {"name": "Sam Lee", "suburb": "Reservoir", "problem": "Leak under the kitchen sink", "urgency": "routine",
                       "callback_number": "0491 570 157", "callback_time": "today", "address": "4 Main St"}}
        self.assertEqual(notify.summary_text(BIZ, rec).split("\n"), [
            "Sam called about a leak", "Under the kitchen sink in Reservoir. Wants a call today.", "Call back: 0491 570 157", "",
            "Sam has a leak under the sink.", "Problem: Leak under the kitchen sink", "Address: 4 Main St", "", "\u2013 DT Carpentry"])
        hung = {"room": "call-z", "caller_number": "+61491570158", "transcript": [{"role": "receptionist", "text": "G'day"}]}
        self.assertEqual(notify.summary_text(BIZ, hung), "Missed call from 0491 570 158\nCall back: 0491 570 158\n\n\u2013 DT Carpentry")

    def test_textback_is_off_for_everyone(self):
        """2026-11-25: no text from the shared number. Off unless MISSED_CALL_TEXTBACK=on AND textback_enabled is True."""
        hung_up = {"ended_by": "caller", "caller_number": "+61491571270", "transcript": [{"role": "caller", "text": "hello?"}]}
        with mock.patch.object(notify, "TEXTBACK_ON", False):
            self.assertFalse(notify.should_text_back(BIZ, hung_up))
            self.assertEqual(notify.send_missed_call_textback(BIZ, "0491571270"), "")
        no_flag = {k: v for k, v in BIZ.items() if k != "textback_enabled"}
        self.assertFalse(notify.should_text_back(no_flag, hung_up))                     # an older business with no flag: off
        self.assertEqual(notify.send_missed_call_textback(no_flag, "0491571270"), "")
        self.assertEqual(self.sender.sent, [])
        self.assertFalse(os.path.isdir(os.path.join(self.dir, "outbox")) and os.listdir(os.path.join(self.dir, "outbox")))
        import subprocess, sys
        env = {k: v for k, v in os.environ.items() if k != "MISSED_CALL_TEXTBACK"}
        out = subprocess.run([sys.executable, "-c", "import notify; print(notify.TEXTBACK_ON)"], env=env, capture_output=True, text=True,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(out.stdout.strip(), "False")                                    # the default

    def test_the_tradies_summary_still_goes(self):
        with mock.patch.object(notify, "TEXTBACK_ON", False):
            notify.send_summary(BIZ, {"room": "call-s", "caller_number": "+61491570158", "transcript": []})
        self.assertEqual([to for to, _ in self.sender.sent], ["0412 345 678"])          # the tradie's own summary text, as before

    def test_send_sms_off_sends_nothing(self):
        with mock.patch.object(notify, "SEND_SMS", False):
            notify.send_missed_call_textback(BIZ, "0491571268")
        self.assertEqual(self.sender.sent, [])

    def test_a_failed_text_never_raises(self):
        def boom(to, text):
            raise RuntimeError("down")
        self.sender.send = boom
        self.assertFalse(notify.send_sms("0491571269", "x"))


if __name__ == "__main__":
    unittest.main()
