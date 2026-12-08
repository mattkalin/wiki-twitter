"""Wikipedia list pages that feed fact categories, for `generate --list "<title>"`.

Each list is configured by up to three entries, keyed by the exact list title:
  LIST_SOURCES     the fact category its entries get (must be in categories.py)
  LIST_MEMBER_OF   optional: entries must also be in these Wikipedia categories
  LIST_STRATEGY    optional: how table rows are read, 'all' or 'row_subject' (default 'all')
  LIST_EXCLUDE_TITLES  optional: a regex; matching link titles are dropped (for example season links)

Lists not registered here still run with --fact-category. Per-list guidance and case
notes are in LIST_PARSING.md. Always check the --dry-run output before generating.
"""
import re

from categories import ALLOWED_CATEGORIES

STRATEGIES = ("all", "row_subject")

LIST_SOURCES = {
    "List of British monarchs": "european-monarchs",
    "NFL Most Valuable Player Award": "sports",
    "List of rivers by length": "geography",
    "List of Roman emperors": "roman-emperors",                  # not yet checked against a fixture
    "List of United States cities by population": "us-cities",   # not yet checked against a fixture
}

# Entries must also be in one of these categories. Use it when the list page also links to
# things that are not the items wanted (events, royal houses, seasons, teams, publishers).
LIST_MEMBER_OF = {
    "List of British monarchs": [
        "Category:Monarchs of Great Britain",
        "Category:Monarchs of the United Kingdom",
    ],
}

# Entries whose title matches the regular expression are dropped before any lookup.
# Use it for link types that are never items, such as season or team links.
LIST_EXCLUDE_TITLES = {
    "NFL Most Valuable Player Award": r" NFL season$",
}

# How table rows are read. See LIST_PARSING.md for when to use each.
LIST_STRATEGY = {
    "List of British monarchs": "row_subject",
    "List of rivers by length": "row_subject",                    # verify the page title on the dry run
}

_stray = sorted((set(LIST_MEMBER_OF) | set(LIST_STRATEGY) | set(LIST_EXCLUDE_TITLES))
                - set(LIST_SOURCES))
if _stray:
    raise ValueError("list_sources.py configures lists that are not in LIST_SOURCES: " + ", ".join(_stray))

_bad_cats = {t: c for t, c in LIST_SOURCES.items() if c not in ALLOWED_CATEGORIES}
if _bad_cats:
    raise ValueError("list_sources.py uses categories that are not in categories.py: "
                     + ", ".join(f"{t!r} -> {c!r}" for t, c in _bad_cats.items()))

_bad_strategy = {t: s for t, s in LIST_STRATEGY.items() if s not in STRATEGIES}
if _bad_strategy:
    raise ValueError("list_sources.py has unknown strategies: "
                     + ", ".join(f"{t!r} -> {s!r}" for t, s in _bad_strategy.items()))

_bad_patterns = {}
for _title, _pattern in LIST_EXCLUDE_TITLES.items():
    try:
        re.compile(_pattern)
    except re.error as exc:
        _bad_patterns[_title] = str(exc)
if _bad_patterns:
    raise ValueError("list_sources.py has invalid LIST_EXCLUDE_TITLES patterns: " + repr(_bad_patterns))
