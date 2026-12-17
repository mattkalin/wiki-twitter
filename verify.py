"""Fact checks that never trust the model. Pure functions: no network, no files.
Moved out of generate_rewrites.py in step 3 of the refactor. The rules are unchanged.
"""
import re


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


MIN_FACT_CHARS = 30
MAX_FACT_CHARS = 300

# Case-insensitive patterns checked against the fact text. Edit this list here only.
# Open question for Matt: "\bkill" also rejects "killed in battle" (many war facts).
BANNED_PATTERNS = [re.compile(p, re.I) for p in (
    r"\bkill",
    r"\bexecut(e|ed|es|ing|ion|ions)\b",   # "executive" is allowed
    r"\bbeheaded\b",
    r"\bmurder",
    r"\bsex(ual|ually|ism)?\b",
    r"\bdrugs?\b",
)]

PRONOUN_START = re.compile(r"^(He|She|It|They|This|These)\s")
NUMBER = re.compile(r"\d[\d,.]*\d|\d")
# The only number a reviewer may add to a fact: one "as of YEAR" qualifier, and only with --allow-year.
AS_OF_YEAR = re.compile(r"\bas of (1[5-9]\d\d|20\d\d)\b", re.I)

# ---------- Verification (never trust the model) ----------

YEAR = re.compile(r"^(1[5-9]\d\d|20\d\d)$")


def context_years_for(fact, source_sentence, article_text):
    """Four-digit years in the fact that the source sentence lacks but the cached article
    contains as a whole word. Sorted, without repeats. Only four-digit years qualify."""
    src_numbers = set(NUMBER.findall(norm(source_sentence)))
    article = norm(article_text)
    found = []
    for num in NUMBER.findall(norm(fact)):
        if YEAR.match(num) and num not in src_numbers and num not in found:
            if re.search(r"(?<![\d.,])" + num + r"(?![\d.,]*\d)", article):
                found.append(num)
    return sorted(found)


def verify_fact(fact, source_sentence, article_text, allow_year=False, context_years=()):
    """Return None if the fact passes, otherwise a short rejection reason.

    allow_year: a reviewer-written fact may add one 'as of YEAR' qualifier that the
    source sentence does not contain.
    context_years: four-digit years the cached article supports (see context_years_for).
    Those are the only exceptions to the number rule.
    """
    fact = norm(fact)
    src = norm(source_sentence)
    article = norm(article_text)
    # Several non-adjacent sentences are joined with " ... "; each part must appear verbatim.
    parts = [norm(part) for part in src.split(" ... ")] if src else []
    if not parts or any(not part or part not in article for part in parts):
        return "source_sentence not found verbatim in article"
    if not (MIN_FACT_CHARS <= len(fact) <= MAX_FACT_CHARS):
        return f"fact length {len(fact)} outside {MIN_FACT_CHARS}-{MAX_FACT_CHARS}"
    if PRONOUN_START.match(fact):
        return "unresolved pronoun at start"
    for pat in BANNED_PATTERNS:
        m = pat.search(fact)
        if m:
            return f"banned word: {m.group(0)}"
    if len(fact) > 2 * len(src):
        return "fact more than 2x source sentence length"
    src_numbers = set(NUMBER.findall(src))
    checked = AS_OF_YEAR.sub("", fact, count=1) if allow_year else fact
    for num in NUMBER.findall(checked):
        if num not in src_numbers and num not in context_years:
            return f"number {num} not in source sentence"
    return None
