"""Pure selection helpers for Wikipedia titles. No network, no file access.
Moved out of generate_facts.py in step 2 of the refactor.
"""
from collections import Counter

EXCLUDED_TITLES = {"Main_Page", "-"}
NON_ARTICLE_PREFIXES = (
    "Special:", "Wikipedia:", "WP:", "Project:", "Talk:", "User:", "User_talk:",
    "File:", "Image:", "Help:", "Category:", "Portal:", "Template:", "Draft:",
    "Module:", "MediaWiki:", "Book:", "TimedText:",
)


def select_pageviews_titles(articles, count):
    """Drop non-articles from the ranked list, then keep the first `count`."""
    reasons = Counter()
    titles = []
    for entry in articles:
        title = entry["article"]
        if title in EXCLUDED_TITLES:
            reasons["Main Page or placeholder"] += 1
            continue
        if title.startswith(NON_ARTICLE_PREFIXES):
            reasons["non-article namespace"] += 1
            continue
        titles.append(title)
        if len(titles) == count:
            break
    return titles, reasons
