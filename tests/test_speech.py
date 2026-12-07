import unittest

import speech


class TripleZeroTest(unittest.TestCase):
    def test_digits_become_triple_zero(self):
        self.assertEqual(speech.transform_text("Get out and call 000 now."), "Get out and call triple zero now.")
        self.assertEqual(speech.transform_text("call 000."), "call triple zero.")

    def test_one_word_is_split(self):
        self.assertEqual(speech.transform_text("Please call triplezero, okay?"), "Please call triple zero, okay?")
        self.assertEqual(speech.transform_text("(Triplezero)"), "(triple zero)")

    def test_spoken_triple_zero_left_alone(self):
        self.assertEqual(speech.transform_text("call triple zero now"), "call triple zero now")

    def test_phone_numbers_still_slowed(self):
        self.assertIn("<break", speech.transform_text("ring 0412 345 678 back"))
        self.assertEqual(speech.transform_text("it cost 1000 dollars"), "it cost 1000 dollars")

    def test_plain_pauses_for_v4(self):
        """Eleven v4 (text-to-dialogue) takes no SSML: the groups are split by an ellipsis instead."""
        out = speech.transform_text("ring 0412 345 678 back", speech.PLAIN_BREAK)
        self.assertEqual(out, "ring oh, four, one, two... three, four, five... six, seven, eight back")
        self.assertNotIn("<", out)


if __name__ == "__main__":
    unittest.main()
