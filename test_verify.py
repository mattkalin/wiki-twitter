"""Direct tests of verify.py (no generate_rewrites import needed). Run: python3 -m unittest -v test_verify"""
import unittest

import verify

ARTICLE = ("Benjamin Franklin was an American polymath. "
           "He calculated that America's population was doubling every 20 years. "
           "In 1752 he flew a kite during a thunderstorm.")
SRC = "He calculated that America's population was doubling every 20 years."
FACT = "Benjamin Franklin calculated that America's population was doubling every 20 years."


class VerifyFactDirectTests(unittest.TestCase):
    def test_good_fact_passes(self):
        self.assertIsNone(verify.verify_fact(FACT, SRC, ARTICLE))

    def test_source_must_be_verbatim_in_article(self):
        self.assertEqual(verify.verify_fact(FACT, "He calculated something else.", ARTICLE),
                         "source_sentence not found verbatim in article")

    def test_multi_part_source_joined_with_ellipsis_is_checked_per_part(self):
        src = "Benjamin Franklin was an American polymath. ... In 1752 he flew a kite during a thunderstorm."
        fact = "Benjamin Franklin was an American polymath who flew a kite in 1752."
        self.assertIsNone(verify.verify_fact(fact, src, ARTICLE, context_years=("1752",)))

    def test_length_bounds(self):
        self.assertIn("length", verify.verify_fact("Too short.", SRC, ARTICLE))

    def test_pronoun_at_start_rejected(self):
        self.assertEqual(verify.verify_fact("He calculated that America's population was doubling.",
                                            SRC, ARTICLE), "unresolved pronoun at start")

    def test_banned_word_rejected_case_insensitively(self):
        article = "Benjamin Franklin was an American polymath. The suspect committed Murder in 1752."
        src = "The suspect committed Murder in 1752."
        fact = "Benjamin Franklin's rival committed murder in 1752."
        reason = verify.verify_fact(fact, src, article)
        self.assertTrue(reason and reason.startswith("banned word"), reason)

    def test_number_not_in_source_rejected(self):
        fact = "Benjamin Franklin calculated that America's population doubled every 30 years."
        self.assertEqual(verify.verify_fact(fact, SRC, ARTICLE), "number 30 not in source sentence")

    def test_as_of_year_needs_allow_flag(self):
        fact = "As of 2026, " + FACT[0].lower() + FACT[1:]
        self.assertIn("number 2026", verify.verify_fact(fact, SRC, ARTICLE))
        self.assertIsNone(verify.verify_fact(fact, SRC, ARTICLE, allow_year=True))

    def test_year_in_article_but_not_sentence_is_context_year(self):
        fact = "Benjamin Franklin calculated that America's population was doubling every 20 years in 1752."
        self.assertEqual(verify.context_years_for(fact, SRC, ARTICLE), ["1752"])
        self.assertIsNone(verify.verify_fact(fact, SRC, ARTICLE, context_years=["1752"]))

    def test_year_absent_from_article_is_not_context_year(self):
        fact = "Benjamin Franklin calculated that America's population was doubling every 20 years in 1999."
        self.assertEqual(verify.context_years_for(fact, SRC, ARTICLE), [])


class ReExportTests(unittest.TestCase):
    def test_generate_rewrites_uses_the_same_functions(self):
        import generate_rewrites as gr
        self.assertIs(gr.verify_fact, verify.verify_fact)
        self.assertIs(gr.context_years_for, verify.context_years_for)
        self.assertIs(gr.BANNED_PATTERNS, verify.BANNED_PATTERNS)


if __name__ == "__main__":
    unittest.main()
