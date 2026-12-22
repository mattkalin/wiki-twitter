"""Tests for new fact categories: the --new-category gate, near-match policy, and Wikipedia
URL input for --category. Run: python3 -m unittest -v test_category_registration"""
import contextlib
import io
import unittest
from unittest import mock

import categories
import cli
import generate_rewrites as gr


class NewCategoryGateTests(unittest.TestCase):
    def test_known_name_passes_without_flag(self):
        self.assertFalse(categories.check_run_category("popes"))

    def test_new_name_needs_the_flag(self):
        with self.assertRaisesRegex(ValueError, "--new-category"):
            categories.check_run_category("monarchs-of-mars")

    def test_new_name_passes_with_the_flag(self):
        self.assertTrue(categories.check_run_category("monarchs-of-mars", confirmed=True))

    def test_near_match_refused_even_with_flag(self):
        self.assertEqual(categories.near_matches("popess"), ["popes"])
        with self.assertRaisesRegex(ValueError, "close to the existing popes"):
            categories.check_run_category("popess", confirmed=True)

    def test_near_match_allowed_when_policy_is_warn(self):
        with mock.patch.object(categories, "NEAR_MATCH_POLICY", "warn"):
            self.assertTrue(categories.check_run_category("popess", confirmed=True))

    def test_malformed_name_refused_before_anything_else(self):
        with self.assertRaisesRegex(ValueError, "bad category"):
            categories.check_run_category("Not A Slug", confirmed=True)

    def test_new_run_does_not_change_the_registry(self):
        before = set(categories.ALLOWED_CATEGORIES)
        categories.check_run_category("monarchs-of-mars", confirmed=True)
        self.assertEqual(set(categories.ALLOWED_CATEGORIES), before)

    def test_world_history_is_known(self):
        self.assertIn("world-history", categories.ALLOWED_CATEGORIES)

    def test_approval_format_check_accepts_new_well_formed_name(self):
        self.assertEqual(categories.check_category("monarchs-of-mars"), "monarchs-of-mars")


class FactCategoryArgumentTests(unittest.TestCase):
    def test_parser_refuses_malformed_fact_category(self):
        err = io.StringIO()
        with mock.patch("sys.argv", ["generate_rewrites.py", "generate",
                                     "--fact-category", "Not A Slug"]), \
             contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                cli.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("not a valid category name", err.getvalue())

    def test_parser_accepts_new_well_formed_fact_category(self):
        captured = {}
        with mock.patch("sys.argv", ["generate_rewrites.py", "generate",
                                     "--fact-category", "monarchs-of-mars", "--new-category"]), \
             mock.patch("cli.cmd_generate", side_effect=lambda a: captured.update(vars(a))):
            with self.assertRaises(SystemExit) as ctx:  # cli.main exits 0 after dispatch
                cli.main()
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(captured["fact_category"], "monarchs-of-mars")
        self.assertTrue(captured["new_category"])


class WikipediaUrlInputTests(unittest.TestCase):
    CASES = {
        "Category:Popes": "Category:Popes",
        "Popes": "Category:Popes",
        "https://en.wikipedia.org/wiki/Category:Popes": "Category:Popes",
        "https://en.m.wikipedia.org/wiki/Category:Popes": "Category:Popes",
        "https://en.wikipedia.org/wiki/Category:Popes#Section": "Category:Popes",
        "https://en.wikipedia.org/wiki/Category:Popes?oldid=1": "Category:Popes",
        "https://en.wikipedia.org/wiki/Category:Wars_involving_the_Kingdom_of_France_(987–1792)":
            "Category:Wars involving the Kingdom of France (987–1792)",
        "https://en.wikipedia.org/wiki/Category:Wars_involving_the_Kingdom_of_France_(987%E2%80%931792)":
            "Category:Wars involving the Kingdom of France (987–1792)",
    }

    def test_accepted_forms_normalize(self):
        for given, expected in self.CASES.items():
            with self.subTest(given=given):
                self.assertEqual(gr.normalize_category_input(given), expected)

    def test_other_wikis_refused(self):
        with self.assertRaisesRegex(ValueError, "not an English Wikipedia"):
            gr.normalize_category_input("https://fr.wikipedia.org/wiki/Catégorie:Papes")

    def test_article_url_refused_for_category(self):
        with self.assertRaisesRegex(ValueError, "not a category"):
            gr.normalize_category_input("https://en.wikipedia.org/wiki/Pope_Leo_I")

    def test_url_with_new_fact_category_resolves_without_registration(self):
        name = gr.normalize_category_input(
            "https://en.wikipedia.org/wiki/Category:Wars_involving_the_Kingdom_of_France_(987%E2%80%931792)")
        self.assertEqual(gr.resolve_fact_category(name, "french-wars"), "french-wars")


if __name__ == "__main__":
    unittest.main()
