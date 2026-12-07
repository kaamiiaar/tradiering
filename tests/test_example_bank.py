"""The example bank (example_bank.py): parsing, checks on every library file, trade routing, the pick, the business layer
(prefs files) and the prompt wiring. Offline: .venv/bin/python -m unittest tests.test_example_bank"""
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from collections import Counter
from unittest import mock

import businesses
import example_bank as eb
import prompt                      # imported before any test points businesses.DIR at a temp folder

# The public repo ships a small sample of the bank (a few calls for a few trades); the tests run on whatever is there.
SAMPLE_TRADES = [t for t in eb.TRADES if os.path.exists(os.path.join(eb.DIR, t + ".md"))]
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "businesses")

SAMPLE = """# Test calls

## Decks

### t-01 · Deck quote
Checked: no
Q: I want a quote on a deck, merbau, about 5 by 4.
A: Sure. Ground level or raised?
Q: Ground level.
A: What's your first name and suburb?
Q: Mark, {suburb}.
A: Deck quote in {suburb}, {owner} will call this arvo on the number ending {caller_id_end}.
→ save_job {"name": "Mark", "suburb": "{suburb}", "problem": "deck quote", "urgency": "routine", "callback_number": "caller ID", "callback_time": "this afternoon"}
← Saved.
A: Thanks Mark, bye.
→ end_call {}

### t-02 · Broken
Checked: yes
Q: hello
A: {price_list} hi
→ book_job {"when": "Friday"}
→ save_job {"name": "x", "urgency": "soon"}
"""


def biz(trade, slug="", **kw):
    b = {"slug": slug, "name": "Test Co", "owner": "Dave", "trade": trade, "area": "Preston, Coburg",
         "prices": {"callout": "Call-out is $99."}}
    b.update(kw)
    return b


class Parsing(unittest.TestCase):
    def test_parse(self):
        convs = eb.parse(SAMPLE, "trade", "sample.md")
        self.assertEqual([c.id for c in convs], ["t-01", "t-02"])
        c = convs[0]
        self.assertEqual((c.title, c.section, c.layer, c.checked), ("Deck quote", "Decks", "trade", "no"))
        self.assertEqual([k for k, _ in c.lines], ["Q", "A", "Q", "A", "Q", "A", "call", "result", "A", "call"])
        self.assertEqual(eb.tool_call(c.lines[6][1])[1]["name"], "Mark")
        self.assertEqual(convs[1].checked, "yes")

    def test_problems(self):
        good, bad = eb.parse(SAMPLE)
        self.assertEqual(eb.problems(good), [])
        p = " | ".join(eb.problems(bad))
        self.assertIn("{price_list}", p)
        self.assertIn("no such tool 'book_job'", p)
        self.assertIn("save_job missing", p)
        self.assertIn("urgency 'soon'", p)

    def test_turn_state(self):
        lib = eb.Library(eb.parse(SAMPLE)[:1], semantic=False)
        self.assertEqual([(t.first, t.saved) for t in lib.turns], [(True, False), (False, False), (False, False)])

    def test_render_fills_placeholders(self):
        v = eb.values(biz("carpentry"), "+61412345678")
        text = eb.render(eb.parse(SAMPLE)[:1], v)
        self.assertIn("Mark, Preston.", text)
        self.assertIn("Dave will call this arvo on the number ending six seven eight", text)
        self.assertIn('"suburb": "Preston"', text)
        self.assertNotRegex(text, r"\{[a-z_]+\}")

    def test_values(self):
        v = eb.values(biz("plumbing", area="Melbourne's northern and eastern suburbs", prices={"callout": "Quotes on the call back."}))
        self.assertEqual(v["suburb"], "Preston")                              # area says no suburb: the defaults
        self.assertEqual(v["callout"], "Dave prices that on the call back.")  # no $ price: never a made-up figure
        self.assertEqual(eb.values(biz("x"))["callout"], "Call-out is $99.")
        self.assertEqual(eb.values(biz("x", outside_area=["Geelong", "Ballarat"]))["outside_suburb"], "Geelong")


class TradeRouting(unittest.TestCase):
    def test_trade_of(self):
        cases = {"plumbing": "plumber", "Plumber": "plumber", "electrical": "electrician", "sparky": "electrician",
                 "carpentry": "carpenter", "Carpenter": "carpenter", "builder": "builder", "Painter": "painter",
                 "tiling": "tiler", "Flooring": "flooring", "landscaping": "landscaper", "Roofer": "roofer",
                 "roof plumbing": "plumber", "handyman": "handyman"}
        for trade, key in cases.items():
            self.assertEqual(eb.trade_of({"trade": trade}), key, trade)
        self.assertEqual(eb.trade_of({"trade": "trades", "services": "decks and pergolas"}), "carpenter")
        self.assertEqual(eb.trade_of({"trade": "", "name": "Dave's Painting"}), "painter")
        self.assertEqual(eb.trade_of({"trade": "pest control", "services": "termites", "name": "Bugs Co"}), "")

    def test_every_trade_routes_to_a_known_key(self):
        for name in ("plumbing", "Electrical", "carpentry and decks", "painting", "tiling", "floor sanding", "landscaping",
                     "roofing", "handyman", "building"):
            self.assertIn(eb.trade_of({"trade": name}), eb.TRADES, name)
        self.assertGreaterEqual(len(SAMPLE_TRADES), 2)


class LibraryFiles(unittest.TestCase):
    """Every file in example_bank/: well formed, known placeholders and tools only, unique ids, unchecked marked."""

    @classmethod
    def setUpClass(cls):
        cls.files = {name: eb._read(name) for name in ["shared"] + SAMPLE_TRADES}

    def test_counts(self):
        self.assertGreaterEqual(len(self.files["shared"]), 3)
        for t in SAMPLE_TRADES:
            self.assertGreaterEqual(len(self.files[t]), 3, t)

    def test_well_formed(self):
        probs = [p for convs in self.files.values() for c in convs for p in eb.problems(c)]
        self.assertEqual(probs, [], "\n".join(probs[:40]))

    def test_ids_unique_and_prefixed(self):
        ids = Counter(c.id for convs in self.files.values() for c in convs)
        self.assertEqual([i for i, n in ids.items() if n > 1], [])
        for name, convs in self.files.items():
            self.assertEqual(len({c.id.split("-")[0] for c in convs}), 1, name)

    def test_every_call_has_a_checked_line(self):
        for name in self.files:
            text = open(os.path.join(eb.DIR, name + ".md"), encoding="utf-8").read()
            blocks = text.split("\n### ")[1:]
            for blk in blocks:
                self.assertRegex(blk.split("\n")[1], r"^Checked: ", f"{name}: {blk.splitlines()[0]}")

    def test_no_dollar_figures_from_jessa(self):
        for convs in self.files.values():
            for c in convs:
                for k, t in c.lines:
                    if k == "A":
                        self.assertNotRegex(t, r"\$\s?\d", f"{c.id}: Jessa must not say a price: {t}")

    def test_no_narration(self):
        bad = re.compile(r"\b(let me|I'll just check|I'll (just )?note|noting (that|it) down|one moment while)\b", re.I)
        for convs in self.files.values():
            for c in convs:
                for k, t in c.lines:
                    if k == "A":
                        self.assertNotRegex(t, bad, f"{c.id}: Jessa never narrates: {t}")

    def test_tools_in_examples_exist_in_the_agent(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "agent.py")).read() + open(
            os.path.join(os.path.dirname(__file__), "..", "memory.py")).read()
        for tool in eb.TOOLS:
            self.assertRegex(src, rf"def {tool}\(", tool)


class Picking(unittest.TestCase):
    def test_carpenter_decking_never_gets_plumbing(self):
        b = biz("carpentry", slug="no-such-business")
        picks = eb.library_for(b).pick("hi, after a quote for a new deck out the back, thinking merbau or maybe composite", first=True)
        ids = [c.id for c in picks]
        self.assertEqual(len(ids), min(eb.PICK, len(eb.library_for(b).convs)))
        self.assertTrue(ids[0].startswith("ca-"), ids)
        self.assertFalse([i for i in ids if i.split("-")[0] not in ("ca", "sh")], ids)

    def test_only_shared_and_own_trade_in_the_library(self):
        for t in SAMPLE_TRADES:
            prefixes = {c.id.split("-")[0] for c in eb.library_for(biz(t, slug="none")).convs}
            self.assertEqual(len(prefixes), 2, (t, prefixes))
            self.assertIn("sh", prefixes)
        self.assertEqual({c.id.split("-")[0] for c in eb.library_for(biz("pest control", slug="none")).convs}, {"sh"})

    def test_electrician_emergency(self):
        picks = eb.library_for(biz("electrical", slug="none")).pick(
            "there's a burning smell coming from the power point in the kitchen and it's gone black", first=True)
        self.assertTrue(picks[0].id.startswith("el-"), [c.id for c in picks])
        self.assertTrue(any(k == "call" and t.startswith("transfer_to_owner") for c in picks[:3] for k, t in c.lines))

    def test_sales_call_goes_to_shared(self):
        picks = eb.library_for(biz("plumbing", slug="none")).pick(
            "hi I'm calling from a digital marketing agency about getting your business more leads on Google", first=True)
        self.assertTrue(picks[0].id.startswith("sh-"), [c.id for c in picks])

    def test_fast(self):
        for t in eb.TRADES:
            eb.library_for(biz(t, slug="none"))           # built once per business, at the first call
        lib = eb.library_for(biz("electrical", slug="none"))
        said = ["power's gone off in half the house and the switch won't go back up", "yeah this number's fine",
                "how much do you charge to put in an EV charger", "my name's Tran, I'm in Sunshine"]
        t0 = time.perf_counter()
        for i in range(200):
            lib.pick(said[i % 4], first=i % 4 == 0)
        ms = (time.perf_counter() - t0) / 200 * 1000
        self.assertLess(ms, 5.0, f"{ms:.2f} ms per pick")

    def test_fast_p99_every_trade(self):
        """Median and p99 of one pick, every trade, long and short caller lines (the whole per-turn path incl. the cache
        lookup and prefs-file stat): p99 well under 5 ms on the 2-vCPU server."""
        said = ["hi, after a quote for a new deck out the back, thinking merbau", "yep this number's fine",
                "how much do you charge, roughly, per square metre, I'm getting a few quotes and just want a ballpark "
                "before I waste anyone's time, it's about thirty square metres", "water's pouring through the ceiling",
                "it's Mei in Coburg", "are you a real person?"]
        times = []
        for t in eb.TRADES:
            b = biz(t, slug="none")
            eb.library_for(b)
            for i in range(60):
                t0 = time.perf_counter()
                eb.library_for(b).pick(said[i % len(said)], first=i % 3 == 0, saved=i % 5 == 0)
                times.append((time.perf_counter() - t0) * 1000)
        times.sort()
        med, p99 = times[len(times) // 2], times[int(len(times) * 0.99)]
        self.assertLess(med, 2.0, f"median {med:.2f} ms")
        self.assertLess(p99, 5.0, f"p99 {p99:.2f} ms")

    def test_each_trade_picks_its_own_calls_first(self):
        said = {"plumber": "the hot water system's leaking everywhere", "electrician": "the switchboard is sparking",
                "carpenter": "quote for a merbau deck", "builder": "I want a quote for a rear extension",
                "painter": "quote to repaint the inside of a three bedroom house",
                "tiler": "the shower's leaking into the next room and the grout's cracked",
                "flooring": "want hybrid flooring put through the living area",
                "landscaper": "want the whole backyard redone with new turf and a sleeper retaining wall",
                "roofer": "roof's leaking through the ceiling when it rains",
                "handyman": "need a few odd jobs done, hang some shelves and fix a door"}
        for t in SAMPLE_TRADES:
            picks = eb.library_for(biz(t, slug="none")).pick(said[t], first=True)
            self.assertTrue(picks[0].id.startswith(eb._read(t)[0].id.split("-")[0] + "-"), (t, [c.id for c in picks]))


class BusinessLayer(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        for f in os.listdir(FIXTURES):
            shutil.copy(os.path.join(FIXTURES, f), self.dir)
        self.p = mock.patch.object(businesses, "DIR", self.dir)
        self.p.start()
        self.b = businesses.load_business("test-carpentry")

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.dir)

    def test_load_prefs(self):
        rules, own = eb.load_prefs("test-carpentry")
        self.assertEqual(len(rules), 4)
        self.assertIn("Never offer Fridays", rules[1])
        self.assertEqual([c.id for c in own], ["own-01"])
        self.assertEqual(own[0].layer, "business")
        self.assertEqual(eb.problems(own[0]), [])
        self.assertEqual(eb.load_prefs("no-such-business"), ([], []))

    def test_own_example_ranks_first_when_it_matches(self):
        picks = eb.library_for(self.b).pick("hi, I'd like a quote for a composite deck out the back", first=True)
        self.assertEqual(picks[0].id, "own-01")
        self.assertEqual(eb.library_for(self.b).starters()[0].id, "own-01")

    def test_own_example_doesnt_crowd_out_a_better_match(self):
        picks = eb.library_for(self.b).pick("the back door got kicked in last night and it won't lock", first=True)
        self.assertNotEqual(picks[0].id, "own-01")
        self.assertTrue(picks[0].id.startswith("ca-"), [c.id for c in picks])

    def test_trade_ranks_ahead_of_shared_on_a_tie(self):
        convs = eb.parse("### a-01 · x\nQ: hello there\nA: hi", "shared") + eb.parse("### b-01 · x\nQ: hello there\nA: hi", "trade")
        self.assertEqual(eb.Library(convs, semantic=False).pick("hello there", first=True)[0].id, "b-01")
        convs.append(eb.parse("### c-01 · x\nQ: hello there\nA: hi", "business")[0])
        self.assertEqual(eb.Library(convs, semantic=False).pick("hello there", first=True)[0].id, "c-01")

    def test_rules_always_in_prompt_and_win(self):
        import prompt
        head = "# PRIORITY RULES FROM Dave. Always follow these, even when an example or anything else here clashes with them."
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on"}):
            text = prompt.build_prompt(self.b)
        self.assertIn(head, text)
        self.assertIn("- Never offer Fridays: Dave doesn't work Fridays.", text)
        self.assertIn("The PRIORITY RULES FROM Dave above always win: where an example clashes with one of them, follow the rule", text)
        self.assertLess(text.index("PRIORITY RULES FROM"), text.index("# Example calls"))
        with mock.patch.dict(os.environ, {"EXAMPLES": "md", "TEACH_RULES": "on"}):
            self.assertIn("- Never offer Fridays", prompt.build_prompt(self.b))       # rules go in with the old examples too
        with mock.patch.dict(os.environ, {"EXAMPLES": "md", "TEACH_RULES": "", "JESSA_BRAIN": "legacy"}):
            os.environ.pop("TEACH_RULES")
            self.assertNotIn("PRIORITY RULES", prompt.build_prompt(self.b))          # legacy: exactly the live version
        with mock.patch.dict(os.environ, {"JESSA_BRAIN": "new", "TEACH_RULES": ""}):
            os.environ.pop("TEACH_RULES")
            self.assertIn(head, prompt.build_prompt(self.b))                         # new: on by default
        with mock.patch.dict(os.environ, {"TEACH_RULES": "on"}):
            self.assertNotIn("PRIORITY RULES", prompt.build_prompt(businesses.unmatched_business()))
            self.assertIn("# PRIORITY RULES FROM the owner.", eb.prefs_block({**self.b, "owner": " "}))

    def test_rules_are_word_for_word(self):
        with mock.patch.dict(os.environ, {"TEACH_RULES": "on"}):
            block = eb.prefs_block(self.b)
        for r in eb.load_prefs(self.b["slug"])[0]:
            self.assertIn(f"- {r}\n", block)

    def test_rule_beats_the_trade_default_on_a_clash(self):
        """The trade examples say "{owner} prices it on the call"; this tradie's rule says quote the $120 call-out. The rule
        is in the prompt above every example and said to win there, and every per-turn pick repeats that the rules win."""
        import prompt
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on"}):
            text = prompt.build_prompt(self.b)
            turn = eb.turn_examples(self.b, "how much do you charge to hang a door?", first=True, saved=False)
        rules_at, ex_at = text.index("PRIORITY RULES FROM Dave"), text.index("# Example calls")
        self.assertLess(rules_at, ex_at)
        self.assertIn("- Always quote the $120 call-out when someone asks about price.", text[rules_at:ex_at])
        self.assertIn("The PRIORITY RULES FROM Dave in your instructions win over every example here", turn)
        self.assertIn("# PRIORITY RULES FROM Dave.", turn)                                   # repeated next to every pick
        self.assertIn("- Always quote the $120 call-out when someone asks about price.", turn)
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on", "RULES_PER_TURN": "off"}):
            self.assertNotIn("# PRIORITY RULES", eb.turn_examples(self.b, "how much to hang a door?", first=True, saved=False))
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on", "RULES_PLACE": "examples"}):
            text = prompt.build_prompt(self.b)
            self.assertEqual(text.count("# PRIORITY RULES"), 1)
            self.assertLess(text.index("# Rules"), text.index("# PRIORITY RULES"))
            self.assertLess(text.index("# PRIORITY RULES"), text.index("# Example calls"))
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "off"}):   # no rules in the prompt: no line about them
            self.assertNotIn("RULES", eb.turn_examples(self.b, "how much do you charge to hang a door?", first=True, saved=False))
            self.assertNotIn("PRIORITY RULES", prompt.build_prompt(self.b))

    def test_lean_prompt(self):
        """JESSA_PROMPT=lean: PRIORITY RULES on top, one line, facts as data, the opening line, the examples;
        none of the full prompt's guidance. Default full, unchanged."""
        import prompt
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on", "JESSA_PROMPT": "lean",
                                         "EXAMPLES_PICK_AT": "windows"}):   # lean's ask_number rewrite only covers the starter set
            text = prompt.build_prompt(self.b)
            self.assertTrue(text.startswith("# PRIORITY RULES FROM Dave."), text[:80])
            for h in ("You answer the phone for", "# Business facts", "# Opening line", "# Example calls"):
                self.assertIn(h, text)
            order = [text.index(h) for h in ("# PRIORITY RULES", "You answer the phone for", "# Business facts", "# Opening line", "# Example calls")]
            self.assertEqual(order, sorted(order))
            for gone in ("# Personality", "# What to collect", "# Rules", "# Emergencies", "# Tools", "Callback number:"):
                self.assertNotIn(gone, text)
            self.assertIn("- Caller's number: doesn't show on this call", text)
            self.assertNotIn("number you're calling from", text)                 # the examples ask for the number instead
            self.assertIn("ending six seven eight", prompt.build_prompt(self.b, "+61412345678"))
            self.assertIn("This line isn't set up yet", prompt.build_prompt(businesses.unmatched_business()))
            with mock.patch.dict(os.environ, {"TEACH_RULES": "off"}):
                self.assertTrue(prompt.build_prompt(self.b).startswith("You answer the phone for"))
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on"}):
            os.environ.pop("JESSA_PROMPT", None)
            self.assertIn("# Personality and tone", prompt.build_prompt(self.b))     # full by default
        with mock.patch.dict(os.environ, {"EXAMPLES": "md", "JESSA_PROMPT": "lean"}):
            self.assertIn("# Personality and tone", prompt.build_prompt(self.b))     # lean needs the bank

    def test_ask_number_rewrites_caller_id_examples(self):
        lines = [("Q", "Doug, {suburb_2}."), ("A", "Is the number you're calling from best, Doug?"), ("Q", "Yep, any time."),
                 ("A", "Boards in {suburb_2}, {owner} will call on the number ending {caller_id_end}."),
                 ("call", 'save_job {"name": "Doug", "callback_number": "caller ID"}'), ("result", "Saved, with the number they're calling from."),
                 ("A", "Is this number best?"), ("Q", "No, my mobile, oh four one five, nine zero eight, two seven one.")]
        out = eb.ask_number(lines)
        self.assertEqual(out[1], ("A", "What's the best number for {owner} to call you on, Doug?"))
        self.assertEqual(out[2:5], [("Q", "Oh four one two, three four five, six seven eight."),
                                    ("A", "So that's oh four one two, three four five, six seven eight?"), ("Q", "Yep, any time.")])
        self.assertIn("on oh four one two, three four five, six seven eight.", out[5][1])
        self.assertIn('"callback_number": "0412345678"', out[6][1])
        self.assertEqual(out[7], ("result", "Saved."))
        self.assertEqual(out[9], ("Q", "My mobile, oh four one five, nine zero eight, two seven one."))

    def test_layer_bonus_order(self):
        self.assertLess(eb.LAYER_BONUS["shared"], eb.LAYER_BONUS["trade"])
        self.assertLess(eb.LAYER_BONUS["trade"], eb.LAYER_BONUS["business"])

    def test_own_example_beats_same_trade_example(self):
        """The same situation in the shared, trade and tradie's own files, worded alike: own, then trade, then shared."""
        trade = eb.parse("### ca-90 · Gate\nQ: the side gate is sagging and won't latch\nA: trade way", "trade")
        own = eb.parse("### own-90 · Gate\nQ: the side gate is sagging and won't latch\nA: Dave's way", "business")
        shared = eb.parse("### sh-90 · Gate\nQ: the side gate is sagging and won't latch\nA: shared way", "shared")
        lib = eb.Library(shared + trade + own, semantic=False)
        self.assertEqual([c.id for c in lib.pick("my side gate's sagging, won't latch", first=True, k=3)],
                         ["own-90", "ca-90", "sh-90"])

    def test_rules_written_by_teach_jessa_are_read(self):
        """Teach Jessa writes live rules into the template like this; the same lines come out here."""
        with open(eb.prefs_path("test-carpentry"), "w", encoding="utf-8") as f:
            f.write("# Preferences\n- From now on: say Dave is booked out until February for new decks.\n"
                    "- From now on: never offer Fridays.\n\n## Examples\n")
        rules, own = eb.load_prefs("test-carpentry")
        self.assertEqual(rules, ["From now on: say Dave is booked out until February for new decks.",
                                 "From now on: never offer Fridays."])
        self.assertEqual(own, [])
        with mock.patch.dict(os.environ, {"TEACH_RULES": "on"}):
            self.assertIn("- From now on: never offer Fridays.", eb.prefs_block(self.b))
        self.assertTrue(eb.library_for(self.b).pick("quote for a deck", first=True)[0].id.startswith("ca-"))

    def test_append_pref(self):
        eb.append_pref("test-carpentry", "  Say we don't do\nbathrooms. ")
        rules, own = eb.load_prefs("test-carpentry")
        self.assertEqual(rules[-1], "Say we don't do bathrooms.")
        self.assertEqual(len(rules), 5)
        self.assertEqual([c.id for c in own], ["own-01"])                    # examples untouched
        self.assertRaises(ValueError, eb.append_pref, "test-carpentry", "   ")
        eb.append_pref("brand-new", "Call me Sam.")                          # no file yet: made from the template
        self.assertEqual(eb.load_prefs("brand-new")[0], ["Call me Sam."])

    def test_append_example(self):
        cid = eb.append_example("test-carpentry", "Fence down after a storm", [
            ("Q", "The fence blew over last night."), ("A", "Is anything blocking a driveway or a path?"), ("Q", "No."),
            ("call", 'save_job {"name": "Al", "suburb": "Ivanhoe", "problem": "fence down", "urgency": "routine", '
                     '"callback_number": "caller ID", "callback_time": "today"}'), ("result", "Saved.")])
        self.assertEqual(cid, "own-02")
        rules, own = eb.load_prefs("test-carpentry")
        self.assertEqual(len(rules), 4)
        self.assertEqual([c.id for c in own], ["own-01", "own-02"])
        self.assertEqual(own[1].checked, "no")
        self.assertEqual(eb.problems(own[1]), [])
        self.assertEqual(eb.append_example("fresh", "First", [("Q", "hi"), ("A", "hello")]), "own-01")
        self.assertRaises(ValueError, eb.append_example, "fresh", "Bad", [("A", "starts with Jessa")])
        self.assertEqual(eb.library_for(businesses.load_business("test-carpentry")).pick(
            "the fence blew over last night", first=True)[0].id, "own-02")    # the cache sees the new example


class PromptWiring(unittest.TestCase):
    def test_default_is_examples_md(self):
        import prompt
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EXAMPLES", None)
            text = prompt.build_prompt(prompt.DEMO_BUSINESS)
        self.assertIn("## 1. Simple job, caller gives a lot up front", text)
        self.assertNotIn("Example calls. Q: is the caller", text)

    def test_bank(self):
        import prompt
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on"}):
            text = prompt.build_prompt(prompt.DEMO_BUSINESS, "+61412345678")
        self.assertIn("Example calls. Q: is the caller", text)
        self.assertNotIn("## 1. Simple job", text)
        ex = text.split("# Example calls", 1)[1]
        self.assertGreaterEqual(ex.count("\nQ: "), eb.PICK)
        self.assertNotRegex(ex, r"\{(owner|suburb|business|callout|caller_id_end)\}")
        self.assertNotIn("ca-", ex)

    def test_per_turn_pick_on_a_livekit_chat(self):
        from livekit.agents import llm
        ctx = llm.ChatContext()
        ctx.add_message(role="system", content="instructions")
        ctx.add_message(role="assistant", content="Hi, Test Co, this is Jessa, how can I help?")
        ctx.add_message(role="user", content="the power point in the lounge is sparking and there's a burning smell")
        b = biz("electrical", slug="none")
        self.assertEqual(eb.call_state(ctx), ("the power point in the lounge is sparking and there's a burning smell", True, False, ""))
        out = eb.with_turn_examples(ctx, b)
        self.assertEqual(len(out.items), 4)
        self.assertEqual(len(ctx.items), 3)                                   # the call's own history is untouched
        last = out.items[-1]
        self.assertEqual(last.role, "system")
        self.assertIn("Example calls like this one", last.text_content)
        self.assertIn("transfer_to_owner", last.text_content)
        empty = llm.ChatContext()
        self.assertIs(eb.with_turn_examples(empty, b), empty)

    def test_settings(self):
        with mock.patch.dict(os.environ, {"EXAMPLES": "md"}):
            self.assertFalse(eb.enabled())
            self.assertFalse(eb.per_turn())
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "EXAMPLES_PER_TURN": "off"}):
            self.assertTrue(eb.enabled())
            self.assertFalse(eb.per_turn())
        with mock.patch.dict(os.environ, {"EXAMPLES": "bank", "TEACH_RULES": "on"}):
            os.environ.pop("EXAMPLES_PER_TURN", None)
            self.assertTrue(eb.per_turn())


if __name__ == "__main__":
    unittest.main()
