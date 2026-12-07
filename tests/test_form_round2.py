"""Form prompt round 2: read-back and "answer doesn't fit" rules, trade starter examples (editable, not
deletable, 20 at most), the emergency line only when there are emergencies, the Deepgram word list and the after-call suburb check.
    .venv/bin/python -m unittest tests.test_form_round2 -v"""
import json, os, shutil, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import businesses, example_bank, form_prompt, jobextract, providers, services, starter_examples, suburbs  # noqa: E402

METRO = ("All of Melbourne: northern, western, eastern and southern suburbs and the inner city "
         "(CBD, East Melbourne, Carlton, Richmond and nearby)")


def biz(**over) -> dict:
    b = {"slug": "", "name": "Brightside Flooring", "owner": "Marco", "trade": "flooring", "area": METRO, "urgent": [], "faqs": []}
    b.update(over)
    return b


def brightside(**over) -> dict:
    b = biz(**over)
    services.set_list(b, services.starters("flooring"))
    return b


class TempBusinesses(unittest.TestCase):
    def setUp(self):
        self._dir = businesses.DIR
        self.tmp = tempfile.mkdtemp(prefix="round2-")
        businesses.DIR = self.tmp

    def tearDown(self):
        businesses.DIR = self._dir
        shutil.rmtree(self.tmp, ignore_errors=True)


class StarterData(unittest.TestCase):
    def test_unknown_trade_is_generic(self):
        self.assertEqual(starter_examples.load("")["trade"], "generic")
        self.assertEqual(starter_examples.for_business(biz(trade="pool fencing", name="Acme"))["trade"], "generic")

    def test_emergency_trades_swap_it_for_a_correction_without_urgent_jobs(self):
        st = starter_examples.starters(biz(trade="plumber", urgent=[]))
        self.assertEqual([x["kind"] for x in st], ["job", "ask", "correction"])
        self.assertEqual(starter_examples.starters(biz(trade="plumber", urgent=None))[2]["kind"], "emergency")   # None: not set
        b = biz(trade="plumbing", name="Ridgeline Plumbing")
        b.pop("urgent")
        self.assertEqual(starter_examples.starters(b)[2]["kind"], "emergency")       # the trade's usual emergencies


class Keyterms(unittest.TestCase):
    def test_deepgram_budget_and_order(self):
        b = brightside()
        k = providers.stt_keyterms(b, "deepgram")
        self.assertLessEqual(sum(map(providers.deepgram_tokens, k)), providers.DEEPGRAM_TOKENS)
        self.assertLess(providers.DEEPGRAM_TOKENS, 500)
        self.assertEqual(k[:4], ["Brightside Flooring", "Marco", "Jessa", "flooring"])
        i = {t: n for n, t in enumerate(k)}
        self.assertLess(i["Window furnishings"], i["underlay"])                    # their services, then the trade's words
        self.assertLess(i["underlay"], i["East Melbourne"])                        # then the suburbs
        for w in ("subfloor", "engineered timber", "skirting", "Carlton", "Fitzroy", "Collingwood", "Werribee"):
            self.assertIn(w, k)
        self.assertGreaterEqual(len([t for t in k if t in providers.MELBOURNE_SUBURBS]), 40)

    def test_scribe_keeps_its_limit(self):
        k = providers.stt_keyterms(brightside())
        self.assertLessEqual(len(k), providers.KEYTERM_MAX)
        self.assertLessEqual(sum(map(len, k)), providers.KEYTERM_MAX_CHARS)
        self.assertNotIn("Werribee", k)                                            # no extra suburbs for Scribe
        self.assertIn("Carlton", k)                                                # the ones the business lists

    def test_most_important_survive_a_long_list(self):
        b = brightside()
        services.set_list(b, [{"name": f"Special service number {i}"} for i in range(40)])
        k = providers.stt_keyterms(b, "deepgram")
        self.assertLessEqual(sum(map(providers.deepgram_tokens, k)), providers.DEEPGRAM_TOKENS)
        self.assertEqual(k[:6], ["Brightside Flooring", "Marco", "Jessa", "flooring", "arvo", "Special service number 0"])

    def test_narrow_area_gets_nearby_suburbs(self):
        k = providers.stt_keyterms(brightside(area="Bundoora, Heidelberg West, Heidelberg Heights"), "deepgram")
        for s in ("Bundoora", "Heidelberg West", "Macleod", "Rosanna", "Watsonia"):
            self.assertIn(s, k)

    def test_make_stt_picks_the_budget_by_provider(self):
        from unittest import mock
        b = brightside()
        with mock.patch.object(providers, "make_one_stt", side_effect=lambda p, t: (p, t)):
            self.assertEqual(providers.make_stt(b, "elevenlabs")[1], providers.stt_keyterms(b, "scribe"))
            self.assertEqual(providers.make_stt(b, "livekit")[1], providers.stt_keyterms(b, "deepgram"))
            self.assertEqual(providers.make_stt(b, "deepgram")[1], providers.stt_keyterms(b, "deepgram"))


class SuburbFix(unittest.TestCase):
    CALL = [{"role": "receptionist", "text": "Carpet for two bedrooms in East Melbourne, lovely, and what's your first name?"},
            {"role": "caller", "text": "It's actually Carson, not East Melbourne."},
            {"role": "receptionist", "text": "Carson, got it. And what's your first name?"},
            {"role": "caller", "text": "Ben."}]

    def test_near_miss_said_as_a_place_is_fixed(self):
        self.assertEqual(suburbs.fix("Carson", "Ben", self.CALL), ("Carlton", "Carson"))
        self.assertEqual(suburbs.fix("Glen Waverly"), ("Glen Waverley", "Glen Waverly"))
        self.assertEqual(suburbs.fix("st kilda"), ("St Kilda", ""))

    def test_names_and_unknowns_are_left_alone(self):
        self.assertEqual(suburbs.fix("Carson", "Carson", self.CALL), ("Carson", ""))      # it's the caller's name
        name_only = [{"role": "receptionist", "text": "What's your first name?"}, {"role": "caller", "text": "Carson."}]
        self.assertEqual(suburbs.fix("Carson", "", name_only), ("Carson", ""))           # never said as a place
        self.assertEqual(suburbs.fix("Bondi"), ("Bondi", ""))                             # not in Victoria, nothing close
        self.assertEqual(suburbs.fix("Carlton"), ("Carlton", ""))
        self.assertEqual(suburbs.fix(""), ("", ""))

    def test_jobextract_records_the_original(self):
        job = {"name": "Ben", "suburb": "Carson", "notes": "two bedrooms"}
        out = jobextract.fix_suburb(dict(job), self.CALL)
        self.assertEqual((out["suburb"], out["notes"]), ("Carlton", "two bedrooms; suburb heard as Carson"))
        same = jobextract.fix_suburb({"name": "Ben", "suburb": "Preston", "notes": ""}, self.CALL)
        self.assertEqual((same["suburb"], same["notes"]), ("Preston", ""))
        self.assertIsNone(jobextract.fix_suburb(None, self.CALL))

    def test_the_list_is_complete_enough(self):
        self.assertGreater(len(suburbs.rows()), 3000)
        for s in ("Carlton", "East Melbourne", "Werribee", "Frankston", "Ballarat", "Bendigo", "Hoppers Crossing"):
            self.assertEqual(suburbs.canonical(s), s)


if __name__ == "__main__":
    unittest.main()
