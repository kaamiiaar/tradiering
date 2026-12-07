"""The sound-alike suburb matcher (soundalike.py): real misses from live calls, made-up but realistic mishearings of common
Melbourne suburbs, answers that must never trigger a hint, the hint text in llm_node, the after-call fix, and speed."""
import os, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import soundalike, suburbs, jobextract  # noqa: E402

REAL = {"Highville Bridge": "Heidelberg", "Carson": "Carlton"}      # Deepgram nova-3 on real test calls 2026-11-26

# what phone speech-to-text plausibly writes for a suburb it doesn't expect: split words, real words, near spellings
MADE_UP = {
    "Brunsik": "Brunswick", "Brunch Wick": "Brunswick", "Fits Roy": "Fitzroy", "Coburn": "Coburg", "North Coat": "Northcote",
    "Thorn Berry": "Thornbury", "Bun Dora": "Bundoora", "Ivan Hoe": "Ivanhoe", "Don Caster": "Doncaster",
    "Temple Stow": "Templestowe", "Bald Win": "Balwyn", "Camber Well": "Camberwell", "Foot Scray": "Footscray",
    "Yarra Ville": "Yarraville", "Williams Town": "Williamstown", "Werribe": "Werribee", "Hoppers Crossin": "Hoppers Crossing",
    "Tar Neat": "Tarneit", "Craig Eburn": "Craigieburn", "Greens Borough": "Greensborough", "Essen Don": "Essendon",
    "Mooney Ponds": "Moonee Ponds", "Pasco Vale": "Pascoe Vale", "Glen Roy": "Glenroy", "Broad Meadows": "Broadmeadows",
    "Prarran": "Prahran", "Coffield": "Caulfield", "Bentley": "Bentleigh", "Glen Waverly": "Glen Waverley",
    "Oakley": "Oakleigh", "Ring Wood": "Ringwood", "Dandy Nong": "Dandenong", "Franks Town": "Frankston",
    "Cranborne": "Cranbourne", "Burwick": "Berwick", "Packenham": "Pakenham", "Mel Park": "Mill Park",
    "South Moran": "South Morang", "Clayten": "Clayton", "Sunberry": "Sunbury", "Bucks Hill": "Box Hill",
    "Hawthorne": "Hawthorn", "Mentoney": "Mentone", "Rich Mond": "Richmond", "Collings Wood": "Collingwood",
    "Moorabin": "Moorabbin", "Chelton Ham": "Cheltenham", "Mordy Allock": "Mordialloc", "Heidelberg Vest": "Heidelberg West",
    "Watson Ear": "Watsonia", "McCloud": "Macleod", "Bullion": "Bulleen", "Diamond Greek": "Diamond Creek",
    "Want Tina": "Wantirna", "Baronia": "Boronia", "Mitchum": "Mitcham", "Nuna Wading": "Nunawading",
    "Black Bun": "Blackburn", "Moorabark": "Mooroolbark", "Lily Dale": "Lilydale", "Mont Morency": "Montmorency",
    "Brian Hill": "Briar Hill", "Kings Berry": "Kingsbury", "Thomas Town": "Thomastown", "Falconer": "Fawkner",
    "Elton": "Eltham",
}
MISHEARD = {**REAL, **MADE_UP}

# answers that must never get a hint, even straight after "which suburb?"
NEVER = [
    "Yep", "Yeah, that's right.", "This arvo.", "Sam", "Ben", "Melbourne", "The city", "In the city.", "Sydney", "Albury",
    "Bondi", "88 Edwardes Street", "Gilbert Road", "High Street, near the shops", "No worries.", "After three.",
    "Tomorrow morning.", "My hot water's broken.", "It's a gas one, a Rinnai.", "Oh four one two, five five five.", "Dave",
    "Jessa", "The CBD", "Near the station.", "I'm not sure.", "Same as last time.", "Wagga", "Canberra", "Gold Coast",
    "The eastern suburbs", "North", "Melbourne, east.", "Omar", "Priya", "Leila", "Jordan", "Declan", "Shannon", "Hayden",
    "Anytime today is fine.", "It's Sam, I'm in Melbourne, east.", "Brisbane", "Perth", "Up north.", "Out west.",
    "Can you hear me?", "Hello?", "Sorry, what?", "Mate I'm at work", "Smith Street", "Sydney Road", "Bell Street",
    "Plenty Road", "Chapel Street", "Westfield", "the airport", "Bunnings",
    # real suburbs: nothing to check
    "Reservoir", "Heidelberg", "Heidelberg West", "Carlton", "St Kilda", "Box Hill", "Glen Waverley", "I'm in Preston.",
    "Jordan. I'm in Reservoir, eighty-eight Edwardes Street.", "Declan, Craigieburn.", "Geelong", "Ballarat",
]

# job talk with "in"/"from" when she didn't ask for the suburb: never a hint
NEVER_UNASKED = [
    "The water's leaking in the ceiling.", "There's a crack in the carpet near the window.", "It's coming from the oven.",
    "I live in a granny flat out the back.", "It's in my backyard, near the shed.", "Can he come around lunchtime?",
    "The tap in the laundry won't stop.", "I'm in a bit of a rush.", "He came out in March.", "I'm calling from work.",
    "I'm in Jordan's house.", "We're near Westfield.", "Calling from Bunnings.", "I'm in Sydney for work.",
    "We've been in Australia two years.", "It's Sam, I'm in Melbourne, east.",
]


def hit(heard: str, want: str) -> bool:
    return want in soundalike.check(heard, True)[1]


class Matcher(unittest.TestCase):
    def test_the_real_misses_from_live_calls(self):
        self.assertEqual(soundalike.similar("Highville Bridge")[0][0], "Heidelberg")
        self.assertEqual(soundalike.check("Highville Bridge.", True), ("Highville Bridge", ["Heidelberg"]))
        heard, likely = soundalike.check("It's Carson.", True)
        self.assertEqual((heard, likely[0]), ("Carson", "Carlton"))

    def test_hit_rate_on_mishearings(self):
        missed = [h for h, w in MISHEARD.items() if not hit(h, w)]
        rate = 1 - len(missed) / len(MISHEARD)
        self.assertGreaterEqual(rate, 0.9, f"missed {missed}")

    def test_no_false_alarms(self):
        alarms = [(t, soundalike.check(t, True)) for t in NEVER if soundalike.check(t, True)[1]]
        self.assertEqual(alarms, [])

    def test_no_false_alarms_in_job_talk(self):
        self.assertEqual([(t, soundalike.check(t, False)) for t in NEVER_UNASKED if soundalike.check(t, False)[1]], [])

    def test_real_suburbs_are_real(self):
        for s in ("Heidelberg", "Carlton", "Glen Waverley", "Craigieburn"):
            self.assertEqual(soundalike.check(f"I'm in {s}.", True), ("", []))

    def test_in_a_longer_turn(self):
        self.assertEqual(soundalike.check("Yeah it's Jordan, I'm in Highville Bridge.", False)[1][:1], ["Heidelberg"])
        self.assertEqual(soundalike.check("Highville Bridge", False), ("", []))       # not asked and no "in": nothing
        self.assertEqual(soundalike.check("I'm out in Bun Dora.", False)[1][:1], ["Bundoora"])

    def test_speed(self):
        soundalike.pool()
        times = []
        for t in list(MISHEARD) * 3 + NEVER * 3:
            t0 = time.perf_counter()
            soundalike.check(t, True)
            times.append(time.perf_counter() - t0)
        times.sort()
        p99 = times[int(len(times) * 0.99) - 1]
        self.assertLess(p99, 0.010, f"p99 {p99 * 1000:.1f} ms")


class Hint(unittest.TestCase):
    def ctx(self, ask, said):
        from livekit.agents import llm
        c = llm.ChatContext.empty()
        c.add_message(role="system", content="prompt")
        c.add_message(role="assistant", content=ask)
        c.add_message(role="user", content=said)
        return c

    def test_hint_text(self):
        h = soundalike.hint_for(self.ctx("Thanks Omar, and which suburb is the job in?", "Highville Bridge."), None)
        self.assertEqual(h, '(Heard "Highville Bridge": not a Victorian suburb. Most likely Heidelberg. '
                            'Check with them: "Heidelberg, is that right?")')
        self.assertEqual(soundalike.hint_text("Carson", ["Carlton", "Croydon"]),
                         '(Heard "Carson": not a Victorian suburb. Most likely Carlton or Croydon. '
                         'Check with them: "Carlton, is that right?")')

    def test_no_hint(self):
        self.assertEqual(soundalike.hint_for(self.ctx("Which suburb is the job in?", "Heidelberg."), None), "")
        self.assertEqual(soundalike.hint_for(self.ctx("And your first name?", "Jordan."), None), "")
        self.assertEqual(soundalike.hint_for(self.ctx("Can I grab your name and suburb?", "Carson."), None), "")

    def test_llm_node_adds_it_only_when_switched_on(self):
        import agent, example_bank
        c = self.ctx("Which suburb is the job in?", "Highville Bridge.")
        with mock.patch.dict(os.environ, {"SUBURB_HINT": "0"}):
            self.assertEqual(agent.suburb_tail({}, c), "")
        with mock.patch.dict(os.environ, {"SUBURB_HINT": "1"}):
            self.assertIn("Heidelberg, is that right?", agent.suburb_tail({}, c))


class AfterCall(unittest.TestCase):
    CALL = [{"role": "receptionist", "text": "And which suburb is the job in?"},
            {"role": "caller", "text": "Highville Bridge."},
            {"role": "receptionist", "text": "Lovely, and what's the best number?"}]

    @mock.patch.dict(os.environ, {"SUBURB_HINT": "1"})
    def test_the_job_gets_the_sound_alike(self):
        out = jobextract.fix_suburb({"name": "Omar", "suburb": "Highville Bridge", "notes": ""}, self.CALL)
        self.assertEqual((out["suburb"], out["notes"]), ("Heidelberg", "suburb heard as Highville Bridge"))

    def test_guards_kept(self):
        self.assertEqual(suburbs.fix("Carson", "Carson", [{"role": "caller", "text": "I'm in Carson."}]), ("Carson", ""))
        self.assertEqual(suburbs.fix("Jordan", "", [{"role": "receptionist", "text": "Which suburb?"},
                                                     {"role": "caller", "text": "Jordan."}]), ("Jordan", ""))
        self.assertEqual(suburbs.fix("Sydney"), ("Sydney", ""))
        self.assertEqual(suburbs.fix("Melbourne"), ("Melbourne", ""))


if __name__ == "__main__":
    unittest.main()
