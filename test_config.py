"""Config checks for categories.py and list_sources.py. Run: python3 -m unittest -v test_config

The validation in list_sources.py runs when the module is imported. The failure tests below load
a copy of its source with one line changed, so each bad entry is checked without editing the file.
"""
import unittest
from pathlib import Path

import categories
import list_sources

SOURCE = Path(list_sources.__file__).read_text(encoding="utf-8")


def load_with(old, new):
    """Run list_sources.py source with one substring replaced. Returns the namespace or raises."""
    assert SOURCE.count(old) == 1, f"fixture text not unique in list_sources.py: {old!r}"
    ns = {"__name__": "list_sources_variant"}
    exec(compile(SOURCE.replace(old, new), "list_sources_variant.py", "exec"), ns)
    return ns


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
    """Each bad entry stops the module from loading, with a message naming the problem."""

    def test_unknown_category_in_list_sources_rejected(self):
        with self.assertRaisesRegex(ValueError, "'emperors'"):
            load_with('"category": "roman-emperors"', '"category": "emperors"')

    def test_entry_without_category_rejected(self):
        # Replacing the category line leaves the entry with no 'category' setting.
        with self.assertRaisesRegex(ValueError, "has no 'category'"):
            load_with('"category": "roman-emperors",  # not yet checked against a fixture',
                      '"strategy": "all"')

    def test_misspelled_setting_name_rejected(self):
        # A typo such as 'catgory' must fail at import, not be silently ignored.
        with self.assertRaisesRegex(ValueError, "unknown settings.*catgory"):
            load_with('"category": "european-monarchs",',
                      '"catgory": "european-monarchs",')

    def test_unknown_strategy_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown strategies.*'rows'"):
            load_with('"category": "european-monarchs",\n        "strategy": "row_subject",',
                      '"category": "european-monarchs",\n        "strategy": "rows",')

    def test_invalid_exclude_pattern_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid exclude_titles"):
            load_with('r" NFL season$"', 'r"NFL season[" ')

    def test_valid_variant_loads(self):
        ns = load_with('"category": "roman-emperors"', '"category": "popes"')
        self.assertEqual(ns["LIST_SOURCES"]["List of Roman emperors"], "popes")


if __name__ == "__main__":
    unittest.main()
