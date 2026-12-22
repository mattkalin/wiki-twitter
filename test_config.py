"""Config checks for categories.py, category_sources.py and list_sources.py.

Run: python3 -m unittest -v test_config

Since step 8 the tables are not checked at import. generate_rewrites.validate_config() runs the
checks, and the CLI calls it before any command. The validation tests call check_lists() and
check_sources_keys() directly, on copies of the tables with one change each.
"""
import ast
import copy
import contextlib
import io
import unittest
from unittest import mock

import categories
import category_sources
import cli
import commands
import generate_rewrites as gr
import list_sources


class CategoriesModuleTests(unittest.TestCase):
    def test_allowed_is_frozenset_so_it_cannot_be_changed_at_runtime(self):
        self.assertIsInstance(categories.ALLOWED_CATEGORIES, frozenset)

    def test_core_categories_present(self):
        for name in ("animals", "popes", "us-states", "european-monarchs", "roman-emperors",
                     "sports", "geography", "history"):
            self.assertIn(name, categories.ALLOWED_CATEGORIES)

    def test_names_are_lowercase_hyphenated_slugs(self):
        for name in categories.ALLOWED_CATEGORIES:
            self.assertRegex(name, r"^[a-z]+(-[a-z]+)*$", name)

    def test_check_sources_keys_accepts_allowed_keys(self):
        categories.check_sources_keys({"popes": [], "sports": []})   # no exception

    def test_check_sources_keys_names_every_unknown_key_sorted(self):
        with self.assertRaises(ValueError) as ctx:
            categories.check_sources_keys({"zoo": [], "monarchs": [], "popes": []})
        self.assertIn("monarchs, zoo", str(ctx.exception))
        self.assertNotIn("popes,", str(ctx.exception))

    def test_check_sources_keys_uses_label_in_message(self):
        with self.assertRaisesRegex(ValueError, "^category_sources table uses categories"):
            categories.check_sources_keys({"nope": []}, label="category_sources table")

    def test_check_sources_keys_accepts_custom_allowed_set(self):
        categories.check_sources_keys({"a": []}, allowed={"a", "b"})
        with self.assertRaises(ValueError):
            categories.check_sources_keys({"c": []}, allowed={"a", "b"})


class ListSourcesRealConfigTests(unittest.TestCase):
    """The shipped configuration is valid, so the module imports (this file imports it above)."""

    def test_every_list_has_an_allowed_category(self):
        for title, cat in list_sources.LIST_SOURCES.items():
            self.assertIn(cat, categories.ALLOWED_CATEGORIES, title)

    def test_strategies_are_known(self):
        for title, strat in list_sources.LIST_STRATEGY.items():
            self.assertIn(strat, list_sources.STRATEGIES, title)

    def test_optional_tables_only_configure_registered_lists(self):
        for table in (list_sources.LIST_MEMBER_OF, list_sources.LIST_STRATEGY,
                      list_sources.LIST_EXCLUDE_TITLES):
            self.assertTrue(set(table) <= set(list_sources.LIST_SOURCES))

    def test_exclude_patterns_compile(self):
        import re
        for title, pattern in list_sources.LIST_EXCLUDE_TITLES.items():
            re.compile(pattern)

    def test_member_of_entries_are_category_titles(self):
        for title, cats in list_sources.LIST_MEMBER_OF.items():
            self.assertTrue(cats, title)
            for c in cats:
                self.assertTrue(c.startswith("Category:"), (title, c))

    def test_season_links_excluded_for_nfl_mvp(self):
        pattern = list_sources.LIST_EXCLUDE_TITLES["NFL Most Valuable Player Award"]
        self.assertRegex("1938 NFL season", pattern)
        self.assertIsNone(__import__("re").search(pattern, "Mel Hein"))

    def test_strategy_defaults_to_all_for_unlisted_lists(self):
        # Lists without an entry in LIST_STRATEGY use 'all' (see generate_rewrites.list_strategy).
        self.assertNotIn("NFL Most Valuable Player Award", list_sources.LIST_STRATEGY)


class ListSourcesValidationTests(unittest.TestCase):
    """Each bad entry is rejected by check_lists(), with a message naming the problem."""

    def _variant(self):
        return copy.deepcopy(list_sources.LISTS)

    def test_malformed_category_in_list_sources_rejected(self):
        lists = self._variant()
        lists["List of Roman emperors"]["category"] = "Roman Emperors"
        with self.assertRaisesRegex(ValueError, "'Roman Emperors'"):
            list_sources.check_lists(lists)

    def test_entry_without_category_rejected(self):
        lists = self._variant()
        del lists["List of Roman emperors"]["category"]
        with self.assertRaisesRegex(ValueError, "has no 'category'"):
            list_sources.check_lists(lists)

    def test_misspelled_setting_name_rejected(self):
        # A typo such as 'catgory' must fail, not be silently ignored.
        lists = self._variant()
        entry = lists["List of British monarchs"]
        entry["catgory"] = entry.pop("category")
        with self.assertRaisesRegex(ValueError, "unknown settings.*catgory"):
            list_sources.check_lists(lists)

    def test_unknown_strategy_rejected(self):
        lists = self._variant()
        lists["List of British monarchs"]["strategy"] = "rows"
        with self.assertRaisesRegex(ValueError, "unknown strategies.*'rows'"):
            list_sources.check_lists(lists)

    def test_invalid_exclude_pattern_rejected(self):
        lists = self._variant()
        lists["NFL Most Valuable Player Award"]["exclude_titles"] = "NFL season["
        with self.assertRaisesRegex(ValueError, "invalid exclude_titles"):
            list_sources.check_lists(lists)

    def test_valid_variant_passes(self):
        lists = self._variant()
        lists["List of Roman emperors"]["category"] = "popes"
        list_sources.check_lists(lists)  # no exception
        self.assertEqual(lists["List of Roman emperors"]["category"], "popes")


class ValidateConfigTests(unittest.TestCase):
    """validate_config() runs the checks, and the CLI runs it before any command."""

    def test_shipped_config_passes(self):
        commands.validate_config()  # no exception

    def test_bad_category_source_key_is_named(self):
        with mock.patch.dict(gr.CATEGORY_SOURCES, {"Nope Key": []}, clear=False):
            with self.assertRaisesRegex(ValueError, "CATEGORY_SOURCES uses category names.*Nope Key"):
                commands.validate_config()

    def test_bad_list_entry_is_named(self):
        bad = {"Bad List": {"category": "Roman Emperors"}}
        with mock.patch.dict(list_sources.LISTS, bad):
            with self.assertRaisesRegex(ValueError, "'Bad List' -> 'Roman Emperors'"):
                commands.validate_config()

    def test_importing_the_tables_runs_no_checks(self):
        # Structural check: no module-level call to a check function in the two table modules.
        for module in (list_sources, category_sources):
            with open(module.__file__, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in tree.body:
                if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                    name = getattr(node.value.func, "id", "")
                    self.assertNotIn(name, ("check_lists", "check_sources_keys"),
                                     f"{module.__name__} runs {name}() at import")

    def test_cli_refuses_bad_config_before_any_network_or_gemini_call(self):
        bad = {"Bad List": {"category": "Roman Emperors"}}
        err = io.StringIO()
        with mock.patch.dict(list_sources.LISTS, bad), \
             mock.patch.object(commands, "WikiClient") as wiki, \
             mock.patch.object(gr, "call_gemini_with_fallback",
                               side_effect=AssertionError("Gemini reached")) as gemini_call, \
             mock.patch("sys.argv", ["generate_rewrites.py", "list"]), \
             contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                cli.main()
        message = str(ctx.exception.code)  # sys.exit(message) carries the text as its code
        self.assertTrue(message.startswith("Config error:"), message)
        self.assertIn("'Bad List' -> 'Roman Emperors'", message)
        wiki.assert_not_called()
        gemini_call.assert_not_called()



if __name__ == "__main__":
    unittest.main()
