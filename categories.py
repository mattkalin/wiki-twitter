"""Fact categories the pipeline accepts.

A fact category is any well-formed name: lowercase letters, digits and hyphens. The name
is what a candidate and a fact carry, and nothing writes to this file when a new one is
used. ALLOWED_CATEGORIES is the list of names already in use. It drives the "new category"
label, the near-match hint, and the check in `commands.py`. To make a name "known" so it no
longer needs --new-category, add it to ALLOWED_CATEGORIES here by hand. To set up where its
Wikipedia pages come from, add it to category_sources.py (and/or list pages to list_sources.py).

Policy switches are below. Change them here to change how new names are handled.
"""
import argparse
import difflib
import re

ALLOWED_CATEGORIES = frozenset({
    "animals", "european-capitals", "us-cities", "us-states", "european-monarchs",
    "history", "european-history", "american-history", "popes", "roman-emperors",
    "fruits", "vegetables", "astronomy", "chemistry", "geography", "sports", "languages",
    "actors", "world-history",
    "ancient-egypt", "cold-war", "urban-forests",
})

SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# --- Policy switches -------------------------------------------------------------------
# A name not in ALLOWED_CATEGORIES is "new". A run with a new name needs --new-category.
NEW_CATEGORY_NEEDS_FLAG = True
# A new name close to a known one is refused, even with --new-category, when this is
# "refuse". Set it to "warn" to let a near-match through once --new-category is given.
NEAR_MATCH_POLICY = "refuse"
NEAR_MATCH_CUTOFF = 0.8  # difflib similarity (0 to 1) for a near match


def is_well_formed(name):
    """True when name is a lowercase slug (letters, digits, single hyphens)."""
    return isinstance(name, str) and bool(SLUG_RE.match(name))


def slug_arg(value):
    """argparse type for a fact category: refuse a malformed name at parse time."""
    if not is_well_formed(value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a valid category name: use lowercase letters, digits and "
            "hyphens, e.g. us-states")
    return value


def check_sources_keys(sources, allowed=ALLOWED_CATEGORIES, label="source table"):
    """Raise ValueError naming every key in `sources` that is not in `allowed`."""
    unknown = sorted(set(sources) - set(allowed))
    if unknown:
        raise ValueError(f"{label} uses categories that are not in categories.py: "
                         + ", ".join(unknown))


def check_slug_keys(sources, label="source table"):
    """Raise ValueError naming every key in `sources` that is not a well-formed name."""
    bad = sorted(k for k in sources if not is_well_formed(k))
    if bad:
        raise ValueError(f"{label} uses category names that are not valid (lowercase letters, "
                         "digits and hyphens): " + ", ".join(repr(k) for k in bad))


def check_category(category):
    """Raise ValueError unless category is a well-formed name. Any well-formed name passes;
    whether it is new is decided by check_run_category."""
    if not category:
        raise ValueError("missing category")
    if not is_well_formed(category):
        raise ValueError(f"bad category {category!r}: use lowercase letters, digits and "
                         "hyphens, e.g. us-states")
    return category


def near_matches(category, cutoff=NEAR_MATCH_CUTOFF):
    """Known names similar to category (up to three), closest first."""
    return difflib.get_close_matches(category, sorted(ALLOWED_CATEGORIES), n=3, cutoff=cutoff)


def check_run_category(category, confirmed=False):
    """Return True if category is new (not in ALLOWED_CATEGORIES), False if known.

    Raises ValueError when a run must not start: a new name without --new-category, or a
    new name close to a known one under NEAR_MATCH_POLICY 'refuse'.
    """
    check_category(category)
    if category in ALLOWED_CATEGORIES:
        return False
    close = near_matches(category)
    if close and NEAR_MATCH_POLICY == "refuse":
        raise ValueError(f"{category!r} is close to the existing {', '.join(close)}. Use that "
                         "name, or change NEAR_MATCH_POLICY in categories.py to 'warn' if the "
                         "name is meant to be new.")
    if NEW_CATEGORY_NEEDS_FLAG and not confirmed:
        raise ValueError(f"{category!r} is a new category (not in categories.py). Pass "
                         "--new-category to use it. categories.py is not changed.")
    return True
