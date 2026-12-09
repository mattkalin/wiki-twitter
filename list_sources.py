"""Wikipedia list pages that feed fact categories, for `generate --list "<title>"`.

Every list is defined once in LISTS, keyed by the exact list title. To add a list,
add one entry there. Settings:
  category       required: the fact category its entries get (must be in categories.py)
  strategy       optional: how table rows are read: 'all', 'row_subject' or 'first_cell' (default 'all')
  member_of      optional: list of Wikipedia categories an entry must directly belong to
  exclude_titles optional: a regex; matching link titles are dropped (for example season links)

The four tables the pipeline reads (LIST_SOURCES, LIST_STRATEGY, LIST_MEMBER_OF,
LIST_EXCLUDE_TITLES) are derived from LISTS below. Do not edit them by hand.

Lists not registered here still run with --fact-category. Per-list guidance and case
notes are in LIST_PARSING.md. Always check the --dry-run output before generating.
"""
import re

from categories import ALLOWED_CATEGORIES

STRATEGIES = ("all", "row_subject", "first_cell")
SETTINGS = ("category", "strategy", "member_of", "exclude_titles")

LISTS = {
    "List of British monarchs": {
        "category": "european-monarchs",
        "strategy": "row_subject",
        # Entries must also be in one of these categories, to drop events, royal houses,
        # and publishers that share the page's tables.
        "member_of": [
            "Category:Monarchs of Great Britain",
            "Category:Monarchs of the United Kingdom",
        ],
    },
    "NFL Most Valuable Player Award": {
        "category": "sports",
        # Drops season links (for example "1938 NFL season"); they are never items.
        "exclude_titles": r" NFL season$",
    },
    "List of rivers by length": {
        "category": "geography",
        "strategy": "row_subject",  # verify the page title on the dry run
    },
    "List of actors with two or more Academy Awards in acting categories": {
        "category": "actors",
        "strategy": "first_cell",
    },
    "List of Roman emperors": {
        "category": "roman-emperors",  # not yet checked against a fixture
    },
    "List of United States cities by population": {
        "category": "us-cities",  # not yet checked against a fixture
    },
}

# --- Checks: each runs at import, so a bad entry fails before any Gemini call. ---

for _title, _settings in LISTS.items():
    _unknown = sorted(set(_settings) - set(SETTINGS))
    if _unknown:
        raise ValueError(f"list_sources.py entry {_title!r} has unknown settings: "
                         + ", ".join(_unknown) + " (allowed: " + ", ".join(SETTINGS) + ")")
    if "category" not in _settings:
        raise ValueError(f"list_sources.py entry {_title!r} has no 'category'")

_bad_cats = {t: s["category"] for t, s in LISTS.items() if s["category"] not in ALLOWED_CATEGORIES}
if _bad_cats:
    raise ValueError("list_sources.py uses categories that are not in categories.py: "
                     + ", ".join(f"{t!r} -> {c!r}" for t, c in _bad_cats.items()))

_bad_strategy = {t: s["strategy"] for t, s in LISTS.items()
                 if "strategy" in s and s["strategy"] not in STRATEGIES}
if _bad_strategy:
    raise ValueError("list_sources.py has unknown strategies: "
                     + ", ".join(f"{t!r} -> {s!r}" for t, s in _bad_strategy.items()))

_bad_patterns = {}
for _title, _s in LISTS.items():
    if "exclude_titles" in _s:
        try:
            re.compile(_s["exclude_titles"])
        except re.error as exc:
            _bad_patterns[_title] = str(exc)
if _bad_patterns:
    raise ValueError("list_sources.py has invalid exclude_titles patterns: " + repr(_bad_patterns))

# --- Derived tables read by generate_rewrites.py (names unchanged). ---

LIST_SOURCES = {t: s["category"] for t, s in LISTS.items()}
LIST_STRATEGY = {t: s["strategy"] for t, s in LISTS.items() if "strategy" in s}
LIST_MEMBER_OF = {t: list(s["member_of"]) for t, s in LISTS.items() if "member_of" in s}
LIST_EXCLUDE_TITLES = {t: s["exclude_titles"] for t, s in LISTS.items() if "exclude_titles" in s}
