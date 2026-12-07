"""The structured services list (services.py), its back-compat with the old string, Jessa's form prompt and the STT keyterms.
    .venv/bin/python -m unittest tests.test_services -v"""
import copy, json, os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import form_prompt, providers, services  # noqa: E402

METRO = ("All of Melbourne: northern, western, eastern and southern suburbs and the inner city "
         "(CBD, East Melbourne, Carlton, Richmond and nearby)")


def brightside(**over) -> dict:
    b = json.load(open(os.path.join(ROOT, "businesses", "ridgeline-plumbing.json")))
    b.update(slug="brightside-test", name="Brightside Flooring", owner="Marco", trade="flooring",
             area="Bundoora, Heidelberg West, Heidelberg Heights", services="general flooring work", faqs=[])
    b.pop("service_list", None)
    b.update(over)
    return b


class ShapeTests(unittest.TestCase):
    def test_clean_fills_defaults_and_drops_blanks_and_duplicates(self):
        out = services.clean([{"name": " Carpet ", "note": "supply and install"}, {"name": ""}, "laminate",
                              {"name": "carpet"}, {"name": "Rugs", "on": False}])
        self.assertEqual(out, [{"name": "Carpet", "note": "supply and install", "on": True},
                               {"name": "laminate", "note": "", "on": True},
                               {"name": "Rugs", "note": "", "on": False}])

    def test_clean_refuses_bad_input(self):
        with self.assertRaises(services.ServicesError):
            services.clean("carpet")
        with self.assertRaises(services.ServicesError):
            services.clean([{"name": "x" * 61}])
        with self.assertRaises(services.ServicesError):
            services.clean([{"name": f"s{i}"} for i in range(services.MAX_ITEMS + 1)])

    def test_starter_list_is_per_trade(self):
        self.assertTrue(services.starters("flooring"))
        self.assertEqual(services.starters("no-such-trade"), [])
        for trade, lst in services.STARTERS.items():
            self.assertEqual(services.clean(lst), [{**x, "on": True} for x in lst], trade)

    def test_suggestions_skip_what_the_business_has(self):
        b = brightside()
        services.set_list(b, [{"name": "carpet"}])
        names = [x["name"] for x in services.suggestions(b)]
        self.assertNotIn("Carpet", names)
        self.assertIn("Laminate", names)


class BackCompatTests(unittest.TestCase):
    def test_old_string_reads_as_a_list(self):
        b = brightside(services="Carpet (supply and install), laminate; rugs")
        self.assertEqual(services.items(b), [{"name": "Carpet", "note": "supply and install", "on": True},
                                             {"name": "laminate", "note": "", "on": True}, {"name": "rugs", "note": "", "on": True}])

    def test_placeholder_string_is_no_list(self):
        self.assertEqual(services.items(brightside()), [])
        self.assertEqual(services.items(brightside(services="nothing listed yet")), [])

    def test_set_list_keeps_the_old_string_in_step(self):
        b = brightside()
        services.set_list(b, [{"name": "Carpet", "note": "supply and install"}, {"name": "Rugs", "on": False}, {"name": "Laminate"}])
        self.assertEqual(b["services"], "Carpet (supply and install), Laminate")
        services.set_list(b, [])
        self.assertEqual(b["services"], "general flooring work")

    def test_setting_the_string_merges_into_the_list(self):
        b = brightside()
        services.set_list(b, [{"name": "Carpet", "note": "supply and install"}, {"name": "Rugs"}])
        services.merge_text(b, "carpet, timber")
        self.assertEqual(b["service_list"], [{"name": "Carpet", "note": "supply and install", "on": True},
                                             {"name": "Rugs", "note": "", "on": False}, {"name": "timber", "note": "", "on": True}])


class SettingsTests(unittest.TestCase):
    def setUp(self):
        import tempfile, businesses
        self.saved, self.tmp = businesses.DIR, tempfile.mkdtemp(prefix="services-test-")
        businesses.DIR = self.tmp
        json.dump(brightside(), open(os.path.join(self.tmp, "brightside-test.json"), "w"))

    def tearDown(self):
        import shutil, businesses
        businesses.DIR = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

class PromptTests(unittest.TestCase):
    def test_structured_services_in_the_prompt(self):
        b = brightside()
        services.set_list(b, services.starters("flooring") + [{"name": "Tiling", "on": False}])
        p = form_prompt.prompt(b, "0412345678")
        self.assertIn("SERVICES (what Brightside Flooring does", p)
        self.assertIn("Carpet (supply and install)", p)
        self.assertIn("Luxury vinyl plank", p)
        self.assertNotIn("Tiling", p)                                      # off: treated as not on the list
        self.assertIn("Marco will let them know on the call back", p)
        self.assertIn("never read out the whole list", p)
        self.assertNotIn("general flooring work", p)

    def test_old_string_prompt_unchanged(self):
        p = form_prompt.prompt(brightside(), "0412345678")
        self.assertIn("ABOUT BRIGHTSIDE FLOORING (only if they ask): general flooring work.", p)
        self.assertNotIn("SERVICES (", p)

    def test_all_of_melbourne_never_says_outside(self):
        self.assertTrue(form_prompt.covers_all_melbourne(METRO))
        for a in ("Greater Melbourne", "metropolitan Melbourne", "Melbourne-wide", "anywhere in Melbourne"):
            self.assertTrue(form_prompt.covers_all_melbourne(a), a)
        self.assertFalse(form_prompt.covers_all_melbourne("Bundoora, Heidelberg West, Heidelberg Heights"))
        self.assertFalse(form_prompt.covers_all_melbourne("Melbourne's northern suburbs"))
        p = form_prompt.prompt(brightside(area=METRO), "0412345678")
        self.assertIn("every Melbourne suburb (the CBD and inner city too) is in the area", p)
        self.assertNotIn("A suburb outside the usual area", p)
        self.assertNotIn("Werribee", p)                                  # the example's outside town is outside metro Melbourne too
        narrow = form_prompt.prompt(brightside(), "0412345678")
        self.assertIn("A suburb outside the usual area: never turn the job away", narrow)


class KeytermTests(unittest.TestCase):
    def test_service_names_not_notes(self):
        b = brightside()
        services.set_list(b, services.starters("flooring") + [{"name": "Tiling", "on": False}])
        k = providers.stt_keyterms(b)
        for n in ("Carpet", "Luxury vinyl plank", "Hybrid flooring", "Window furnishings"):
            self.assertIn(n, k)
        self.assertNotIn("Tiling", k)
        self.assertFalse(any("supply and install" in t for t in k))

    def test_old_string_still_feeds_keyterms(self):
        k = providers.stt_keyterms(brightside(services="Carpet, floor sanding"))
        self.assertIn("Carpet", k)
        self.assertIn("floor sanding", k)

    def test_metro_area_gives_only_real_suburbs(self):
        k = providers.stt_keyterms(brightside(area=METRO))
        for junk in ("western", "eastern", "nearby", "nearby)", "CBD", "the inner city"):
            self.assertNotIn(junk, k)
        for s in ("East Melbourne", "Carlton", "Richmond"):
            self.assertIn(s, k)


if __name__ == "__main__":
    unittest.main()
