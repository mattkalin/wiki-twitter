"""Fact categories the pipeline accepts.

This list changes rarely. To add a category: add its name here first, then give
it Wikipedia sources in category_sources.py (and/or list pages in list_sources.py).
Nothing else needs to know the category names.
"""

ALLOWED_CATEGORIES = frozenset({
    "animals", "european-capitals", "us-cities", "us-states", "european-monarchs",
    "history", "european-history", "american-history", "popes", "roman-emperors",
    "fruits", "vegetables", "astronomy", "chemistry", "geography", "sports", "languages",
    "actors", "world-history",
    "ancient-egypt", "cold-war", "urban-forests",
})


def check_sources_keys(sources, allowed=ALLOWED_CATEGORIES, label="source table"):
    """Raise ValueError naming every key in `sources` that is not an allowed category."""
    unknown = sorted(set(sources) - set(allowed))
    if unknown:
        raise ValueError(f"{label} uses categories that are not in categories.py: "
                         + ", ".join(unknown))


def check_category(category):
    """Raise ValueError unless category is one of ALLOWED_CATEGORIES."""
    if not category:
        raise ValueError("missing category")
    if category not in ALLOWED_CATEGORIES:
        raise ValueError(f"unknown category {category!r}; allowed: "
                         + ", ".join(sorted(ALLOWED_CATEGORIES)))
    return category
