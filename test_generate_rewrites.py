"""Unit tests for the verification and approve/reject logic. Run: python3 -m unittest -v"""
import json
import os
import tempfile
import unittest
from pathlib import Path

import generate_rewrites as gr

ARTICLE = ("Benjamin Franklin was an American polymath. "
           "He calculated that America's population was doubling every 20 years.\n"
           "In 1752 he flew a kite during a thunderstorm.")
GOOD_SRC = "He calculated that America's population was doubling every 20 years."
GOOD_FACT = "Benjamin Franklin calculated that America's population was doubling every 20 years."


class VerifyFactTests(unittest.TestCase):
    def test_good_fact_passes(self):
        self.assertIsNone(gr.verify_fact(GOOD_FACT, GOOD_SRC, ARTICLE))

    def test_fake_source_sentence_rejected(self):
        reason = gr.verify_fact(GOOD_FACT, "Franklin invented the bicycle in 1801.", ARTICLE)
        self.assertIn("verbatim", reason)

    def test_number_not_in_source_rejected(self):
        fact = "Benjamin Franklin calculated that America's population was doubling every 40 years."
        self.assertIn("number 40", gr.verify_fact(fact, GOOD_SRC, ARTICLE))

    def test_leading_pronoun_rejected(self):
        fact = "He calculated that America's population was doubling every 20 years."
        self.assertEqual(gr.verify_fact(fact, GOOD_SRC, ARTICLE), "unresolved pronoun at start")

    def test_too_short_rejected(self):
        self.assertIn("length", gr.verify_fact("Too short.", GOOD_SRC, ARTICLE))

    def test_too_long_rejected(self):
        fact = "Benjamin Franklin " + "very " * 60 + "calculated things."
        self.assertIn("length", gr.verify_fact(fact, GOOD_SRC, ARTICLE))

    def test_whitespace_normalized_in_match(self):
        art = "Franklin flew\na kite in 1752 during a storm."
        src = "Franklin flew a kite in 1752 during a storm."
        self.assertIsNone(gr.verify_fact("Franklin flew a kite in 1752 during a storm.", src, art))


class ApproveRejectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.review = self.tmp / "candidates.json"
        self.facts = self.tmp / "facts.json"
        cand = {"id": "benjamin-franklin-1", "title": "Benjamin Franklin",
                "url": "https://en.wikipedia.org/wiki/Benjamin_Franklin", "fact": GOOD_FACT,
                "source_sentence": GOOD_SRC, "status": "pending", "model": "test",
                "generated_at": "2026-11-28T00:00:00+00:00"}
        gr.write_json_atomic(self.review, [cand])

    def _args(self, ids):
        class A: pass
        a = A()
        a.ids, a.review, a.facts = ids, str(self.review), str(self.facts)
        return a

    def test_approve_moves_to_facts_and_skips_duplicates(self):
        gr.cmd_approve(self._args(["benjamin-franklin-1"]))
        gr.cmd_approve(self._args(["benjamin-franklin-1"]))
        facts = json.loads(self.facts.read_text())
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["id"], "benjamin-franklin-1")
        self.assertEqual(set(facts[0]), {"id", "fact", "source_sentence", "title", "url"})

    def test_reject_sets_status_and_writes_no_facts(self):
        gr.cmd_reject(self._args(["benjamin-franklin-1"]))
        self.assertEqual(json.loads(self.review.read_text())[0]["status"], "rejected")
        self.assertFalse(self.facts.exists())


class LoadApiKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.keyfile = self.tmp / "gemini-api-key.txt"
        self._saved = os.environ.pop("GEMINI_API_KEY", None)

    def tearDown(self):
        os.environ.pop("GEMINI_API_KEY", None)
        if self._saved is not None:
            os.environ["GEMINI_API_KEY"] = self._saved

    def test_env_var_wins_over_file(self):
        self.keyfile.write_text("from-file\n")
        os.environ["GEMINI_API_KEY"] = "from-env"
        self.assertEqual(gr.load_api_key(self.keyfile), "from-env")

    def test_file_used_when_env_unset_and_whitespace_stripped(self):
        self.keyfile.write_text("  from-file \n")
        self.assertEqual(gr.load_api_key(self.keyfile), "from-file")

    def test_none_when_neither_present(self):
        self.assertIsNone(gr.load_api_key(self.keyfile))

    def test_empty_file_returns_none(self):
        self.keyfile.write_text("\n")
        self.assertIsNone(gr.load_api_key(self.keyfile))


class SkipPolicyTests(unittest.TestCase):
    def test_only_missing_and_disambiguation_are_permanent(self):
        self.assertEqual(gr.PERMANENT_SKIPS, {"page missing", "disambiguation page"})
        self.assertNotIn("no extract", gr.PERMANENT_SKIPS)


if __name__ == "__main__":
    unittest.main()