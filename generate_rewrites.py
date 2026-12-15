#!/usr/bin/env python3
"""
Turn Wikipedia article body text into standalone fun facts with the Gemini API.

Candidates go to review/candidates.json with status "pending". Nothing reaches
facts.json until you run `approve` on specific candidate ids.

Setup:
  pip install requests
  export GEMINI_API_KEY=...            # never commit this
  export WIKI_CONTACT=you@example.com  # or pass --contact

Every fact gets a category from ALLOWED_CATEGORIES. Titles files are one
'Title<TAB>category' per line; other sources take --fact-category.

Usage:
  python3 generate_rewrites.py generate --titles sample-animals.txt
  python3 generate_rewrites.py generate --category "Category:Popes" --fact-category popes --limit 10
  python3 generate_rewrites.py generate --pageviews-month 2026-10 --fact-category us-cities --limit 10
  python3 generate_rewrites.py generate --list "List of British monarchs" --dry-run
  python3 generate_rewrites.py generate --list "List of British monarchs"
  python3 generate_rewrites.py list
  python3 generate_rewrites.py approve wikipedia-franklin-1 wikipedia-franklin-2
  python3 generate_rewrites.py approve --all --max-per-category 30 --facts review/staging.json
  python3 generate_rewrites.py approve list-of-states-and-territories-of-the-united-states-1 \
      --fact "As of 2026, Washington, D.C. has a larger population than Wyoming and Vermont." --allow-year
  python3 generate_rewrites.py reject  wikipedia-franklin-3

Re-running `generate` is safe: titles already processed are skipped.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import statistics
import sys
import threading
import time
from collections import Counter, deque
from pathlib import Path

import requests

from category_sources import CATEGORY_SOURCES
from categories import ALLOWED_CATEGORIES
from list_sources import (LIST_CELL, LIST_EXCLUDE_TITLES, LIST_MEMBER_OF, LIST_SOURCES,
                          LIST_STRATEGY)
from generate_facts import (ARTICLE_URL, MEDIAWIKI_URL, WikiClient,
                            fetch_category_titles, fetch_pageviews, notify,
                            select_pageviews_titles)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Model name is a default, not a verified free-tier choice. Check Google's current
# model list and free-tier RPM/RPD limits before a real run, and override with --model.
DEFAULT_MODEL = "gemini-3.6-flash"
GEMINI_TIMEOUT = 300  # seconds per request; a batch of 10 can be slow

DEFAULT_BATCH_SIZE = 100  # most articles per Gemini request
DEFAULT_BATCH_CHARS = 100_000  # article text per request; batches fill in order up to this
SIZE_BIN = 25_000  # bin width for batch-report
EXTRACT_CHARS = 6000
FACTS_PER_ARTICLE = 3
MIN_FACT_CHARS = 30
MAX_FACT_CHARS = 300
EXTRACT_LIMIT = 20  # TextExtracts max titles per request
# Skip reasons that will not change on a retry. Anything else (e.g. "no extract")
# is left unprocessed so a later run can try it again.
PERMANENT_SKIPS = {"page missing", "disambiguation page"}

# Every fact belongs to exactly one category. The category comes from the input
# (titles file, --fact-category, or a list's entry in list_sources.py), never from
# Gemini. ALLOWED_CATEGORIES is imported from categories.py.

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

PROMPT_RULES = """You write short fun facts from Wikipedia article text.
Return JSON only, with no preamble and no Markdown. Shape:
{"articles": [{"id": "...", "facts": [{"fact": "...", "source_sentence": "..."}], "skipped_reason": null}]}

Rules:
1. For each article, return up to %d facts. If no interesting, self-contained facts exist, return "facts": [] and a short skipped_reason.
2. Each fact is one sentence that makes sense on its own. Start the fact with the subject's name, and use the name only once. After that, refer to the subject with pronouns (he, she, it, they, his, her, its, their) instead of repeating the name. Do not start the fact with a pronoun. Replace vague references (the company, the city) with a pronoun or a short description when that is clearer. Write "Ace Parker was the first American League player to hit a home run as a pinch-hitter in his first at bat," not "... in Ace Parker's first at bat." If the sentence has more than one subject, name each subject once and use pronouns only where the reference stays clear.
3. Use only information stated in the article text. Do not add outside knowledge, context, dates, or numbers. Keep a qualifier the article uses when it marks a claim as uncertain, disputed, alleged, or attributed to a named source (for example \"believed to,\" \"thought to,\" \"reportedly,\" \"according to X,\" or \"claimed\"). Do not add qualifiers to claims the article states as settled.
4. source_sentence is the source text for the fact, copied exactly from the article with no changes. It must include the sentence the fact comes from, plus any other sentence needed to check the fact (for example, one that names the subject's role, such as founder or owner). Use the fewest sentences needed. If the sentences are not next to each other, join them with " ... ". Every detail in the fact (names, places, roles, numbers, and claims) must appear in source_sentence or in a sentence it includes. Do not add a detail to the fact that the source sentence does not state.
5. Skip trivia that is only a name or a date with no story. Prefer facts that are surprising or interesting.
6. Content must be suitable for children of any age. Leave out graphic violence, sexual content, drug use, illness or injury detail, and frightening material. Stating wars and deaths factually is fine (for example, "died on his birthday").
""" % FACTS_PER_ARTICLE


class GeminiGaveUp(Exception):
    pass


DEFAULT_KEY_FILE = Path.home() / ".config" / "wiki-twitter" / "gemini-api-key.txt"


def load_api_key(key_file: Path = DEFAULT_KEY_FILE):
    """GEMINI_API_KEY wins; otherwise read the key file, stripping whitespace."""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip() or None
    return None


# ---------- Helpers ----------

def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def article_url(title: str) -> str:
    return ARTICLE_URL.format(title.replace(" ", "_"))


def write_json_atomic(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


RUN_ID = "unset"  # set at the start of each `generate` run
API_LOG_NAME = "api-log.jsonl"


def append_jsonl(path: Path, row: dict):
    """Append one JSON line. Every row gets a UTC timestamp and the run id."""
    row = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(), "run_id": RUN_ID, **row}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_candidates(path: Path) -> list:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def load_processed(path: Path) -> set:
    return set(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else set()


def check_category(category):
    """Raise ValueError unless category is one of ALLOWED_CATEGORIES."""
    if not category:
        raise ValueError("missing category")
    if category not in ALLOWED_CATEGORIES:
        raise ValueError(f"unknown category {category!r}; allowed: "
                         + ", ".join(sorted(ALLOWED_CATEGORIES)))
    return category


def resolve_fact_category(category: str, override=None) -> str:
    """Fact category for a Wikipedia category name, from CATEGORY_SOURCES.

    The name must appear in exactly one CATEGORY_SOURCES list. Raises ValueError
    (the run stops before any network request) when the name is not listed, when
    it is listed under more than one fact category, or when an explicit override
    names a different fact category than the listing gives. An override is accepted
    only when the category is listed, so it can confirm the lookup but never move
    a category into another bucket.
    """
    name = category if category.startswith("Category:") else "Category:" + category
    matches = sorted(slug for slug, names in CATEGORY_SOURCES.items() if name in names)
    if not matches:
        raise ValueError(f"{name!r} is not in any CATEGORY_SOURCES list in category_sources.py. "
                         "Add it there before running it.")
    if len(matches) > 1:
        raise ValueError(f"{name!r} is listed under several fact categories "
                         f"({', '.join(matches)}); fix category_sources.py.")
    found = matches[0]
    if override is not None and override != found:
        raise ValueError(f"--fact-category {override!r} does not match {name!r}, "
                         f"which category_sources.py lists under {found!r}.")
    return found


# ---------- Wikipedia list pages (--list) ----------

# Sections whose links are not list entries.
LIST_SKIP_SECTIONS = {"see also", "references", "external links", "further reading",
                      "notes", "bibliography", "sources", "footnotes", "citations",
                      "works cited", "notes and references", "gallery", "navigation"}
LIST_HEADING = re.compile(r"^==+\s*(.*?)\s*==+\s*$", re.M)
WIKILINK = re.compile(r"\[\[([^\[\]|#]+?)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]")
REF_TAG = re.compile(r"<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref>", re.S | re.I)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
# Outside tables, a line is an entry only when it starts with one of these.
LIST_BULLETS = ("*", "#", ";")
# Table lines that carry no entry links: table open/close, captions, row markers, headers.
TABLE_STRUCTURE = ("{|", "|}", "|+", "|-", "!")
# A table row whose first cell is a row header (scope="row") marks an entry row.
ROW_HEADER = re.compile(r'^[!|].*scope="row"', re.I)
# 'all': every data link in a table is an entry. 'row_subject': only the first article
# link of each entry row is an entry (use for ranking tables, and tables where other
# columns link to events, houses, or spouses). 'first_cell': the subject of each row is
# read from its first data cell, as a link or a {{sortname|First|Last}} template (use
# when the first column names each item, and the name is not always a link). 'cell': the
# subject is the first article link in one fixed data cell of each row, counted from 1
# (use for tables with a thumbnail and a rank column before the name, such as lake tables).
LIST_STRATEGIES = ("all", "row_subject", "first_cell", "cell")
NON_ARTICLE_LINK = ("file:", "image:", "category:", "wikipedia:", "wp:", "help:", "portal:",
                    "template:", "special:", "draft:", "talk:", "user:", "module:", "media:")


# {{sortname|First|Last}} gives the name shown as "First Last" (Wikipedia's sortname template).
SORTNAME = re.compile(r"\{\{\s*sortname\s*\|\s*([^{}|]+?)\s*\|\s*([^{}|]+?)\s*(?:\||\}\})", re.I)
FILE_LINK_START = re.compile(r"\[\[\s*(?:file|image)\s*:", re.I)


def strip_file_links(text: str) -> str:
    """Remove [[File:...]] and [[Image:...]] links, including the links nested in their
    captions (a thumbnail caption can link to people or awards, which are not entries)."""
    out, pos = [], 0
    while True:
        m = FILE_LINK_START.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        out.append(text[pos:m.start()])
        depth, i = 0, m.start()
        while i < len(text):
            if text.startswith("[[", i):
                depth, i = depth + 1, i + 2
            elif text.startswith("]]", i):
                depth, i = depth - 1, i + 2
                if depth == 0:
                    break
            else:
                i += 1
        pos = i


def first_cell_subject(row):
    """The subject named in a table row's first data cell, or None. Accepts a wiki link or a
    {{sortname|First|Last}} template. Cell attributes ('style="..." |') are ignored. Other
    cells in the row are never read."""
    line = next((l for l in row if _data_line(l)), None)
    if line is None:
        return None
    cell = line.lstrip()[1:].split("||", 1)[0]
    head, sep, rest = cell.partition("|")
    if sep and "=" in head and "{{" not in head and "[[" not in head:
        cell = rest  # attribute syntax: | style="..." | content
    m = SORTNAME.search(cell)
    if m:
        return f"{m.group(1)} {m.group(2)}"
    link = WIKILINK.search(cell)
    if link and not norm(link.group(1)).lower().startswith(NON_ARTICLE_LINK):
        return link.group(1)
    return None


def resolve_list_category(list_title: str, override=None) -> str:
    """Fact category for a list page: from LIST_SOURCES when the list is registered.
    An unregistered list needs --fact-category, which must be an allowed category.
    An override that disagrees with a registered list is refused."""
    name = norm(list_title.replace("_", " "))
    registered = LIST_SOURCES.get(name)
    if registered is None:
        if override is None:
            raise ValueError(f"{name!r} is not in LIST_SOURCES in list_sources.py. "
                             "Add it there, or pass --fact-category.")
        check_category(override)
        return override
    if override is not None and override != registered:
        raise ValueError(f"--fact-category {override!r} does not match {name!r}, "
                         f"which list_sources.py gives {registered!r}.")
    return registered


def list_strategy(list_title: str):
    """Table strategy for a list (LIST_STRATEGY), default 'all'."""
    return LIST_STRATEGY.get(norm(list_title.replace("_", " ")), "all")


def list_cell(list_title: str):
    """Data cell number that holds the entry for a list (LIST_CELL), or None."""
    return LIST_CELL.get(norm(list_title.replace("_", " ")))


def list_exclude_pattern(list_title: str):
    """Compiled regex of titles to drop for a list (LIST_EXCLUDE_TITLES), or None."""
    pattern = LIST_EXCLUDE_TITLES.get(norm(list_title.replace("_", " ")))
    return re.compile(pattern) if pattern else None


def list_member_of(list_title: str):
    """Categories a list's entries must belong to (LIST_MEMBER_OF), or [] for no filter."""
    return list(LIST_MEMBER_OF.get(norm(list_title.replace("_", " ")), []))


def known_titles(raw_dir: Path, review: Path, facts: Path) -> set:
    """Every title already handled: published in facts.json, a candidate in any status
    (pending, approved, rejected), or processed by an earlier run, including titles
    that produced no facts."""
    known = load_processed(raw_dir / "processed.json")
    known |= {c["title"] for c in load_candidates(review)}
    if facts.exists():
        known |= {f["title"] for f in json.loads(facts.read_text(encoding="utf-8"))
                  if "title" in f}
    return known


def fetch_list_wikitext(client, title, raw_dir: Path, use_cache=True):
    """Wikitext of a list page via action=parse, cached in raw/lists/ under the title asked
    for. Returns (page title, revision id, wikitext). Raises ValueError if the page cannot
    be read."""
    path = raw_dir / "lists" / (slugify(title) + ".json")
    if use_cache and path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        append_jsonl(raw_dir / API_LOG_NAME, {"event": "list_cache_hit", "title": title,
                                              "revid": saved["revid"]})
        return saved["title"], saved["revid"], saved["wikitext"]
    data = client.get(MEDIAWIKI_URL, {"action": "parse", "page": title, "prop": "wikitext|revid",
                                      "redirects": 1, "maxlag": 5, "format": "json",
                                      "formatversion": 2})
    if "error" in data:
        info = data["error"].get("info") or data["error"].get("code", "unknown error")
        raise ValueError(f"could not read list {title!r}: {info}")
    parsed = data["parse"]
    wikitext = parsed["wikitext"]
    if isinstance(wikitext, dict):  # formatversion 1 shape
        wikitext = wikitext.get("*", "")
    saved = {"title": parsed["title"], "revid": parsed["revid"], "wikitext": wikitext}
    write_json_atomic(path, saved)
    append_jsonl(raw_dir / API_LOG_NAME, {"event": "list_request", "title": title,
                                          "revid": parsed["revid"]})
    return saved["title"], saved["revid"], saved["wikitext"]


def _table_blocks(lines):
    """Split a section's lines into ('text', lines) and ('table', lines) blocks.

    A table nested inside another table (for example a colour key) is dropped from the
    outer table, along with its rows and cells. Its links are not list entries."""
    blocks, current, depth = [], [], 0
    for line in lines:
        s = line.lstrip()
        if depth == 0:
            if s.startswith("{|"):
                if current:
                    blocks.append(("text", current))
                current, depth = [line], 1
            else:
                current.append(line)
            continue
        if s.startswith("{|"):
            depth += 1  # nested table opens: its lines are not kept
            continue
        if depth == 1:
            current.append(line)
        if s.startswith("|}"):
            depth -= 1
            if depth == 0:
                blocks.append(("table", current))
                current = []
    if current:
        blocks.append(("table" if depth else "text", current))
    return blocks


def _table_rows(table_lines):
    """Rows of one table. Each '|-' line starts a new row."""
    rows, current = [], []
    for line in table_lines:
        if line.lstrip().startswith("|-"):
            rows.append(current)
            current = []
        else:
            current.append(line)
    rows.append(current)
    return rows


def _row_cells(row):
    """The data cells of one table row, as their text after the leading '|'.
    A line that does not start with '|' continues the cell above it."""
    cells = []
    for line in row:
        if not _data_line(line):
            continue
        s = line.lstrip()
        if s.startswith("|"):
            cells.append(s[1:])
        elif cells:
            cells[-1] += "\n" + s
    return cells


def _cell_content(cell_text):
    """Cell text without attribute syntax: ' align="left" |[[X]]' gives '[[X]]'."""
    head, sep, rest = cell_text.partition("|")
    if sep and "=" in head and "{{" not in head and "[[" not in head:
        return rest
    return cell_text


def _data_line(line):
    """True for table lines that can hold entry links (not structure or header cells)."""
    return not line.lstrip().startswith(TABLE_STRUCTURE)


def parse_list_wikitext(wikitext: str, strategy: str = "all", cell=None):
    """Entries of a list page as (titles in order, skip counts).

    Counted as entries:
      * bullet, numbered and definition lines outside tables;
      * in tables, the data links of each row (strategy 'all'), the first article link
        of each row that has a row header (strategy 'row_subject'), or the subject of the
        first cell of each row (strategy 'first_cell').
    Links inside [[File:]] and [[Image:]] captions are never counted.
    Never counted: prose, template parameter lines, table header cells, captions,
    references, comments, and sections such as 'See also'. Links to other 'List of'
    pages are not followed.
    """
    if strategy not in LIST_STRATEGIES:
        raise ValueError(f"unknown list strategy {strategy!r}; use one of {', '.join(LIST_STRATEGIES)}")
    if strategy == "cell" and (not isinstance(cell, int) or cell < 1):
        raise ValueError("strategy 'cell' needs a cell number of 1 or more (counted from the first data cell)")
    text = strip_file_links(HTML_COMMENT.sub("", REF_TAG.sub("", wikitext)))
    sections, heading, last = [], "(lead)", 0
    for m in LIST_HEADING.finditer(text):
        sections.append((heading, text[last:m.start()]))
        heading, last = m.group(1), m.end()
    sections.append((heading, text[last:]))

    titles, seen, skips = [], set(), Counter()

    def consider(raw_target):
        target = norm(raw_target).replace("_", " ").lstrip(":").strip()
        if not target:
            return
        # MediaWiki capitalises the first letter of a link target, so [[bay]] and [[Bay]]
        # are the same article. Do it here so title filters see the same text Wikipedia does.
        target = target[:1].upper() + target[1:]
        low = target.lower()
        if low.startswith(NON_ARTICLE_LINK):
            skips["file, category or other non-article link"] += 1
        elif low.startswith("list of"):
            skips["linked list (nested, not followed)"] += 1
        elif target in seen:
            skips["repeated link"] += 1
        else:
            seen.add(target)
            titles.append(target)

    for heading, body in sections:
        if heading.strip().lower() in LIST_SKIP_SECTIONS:
            skips["link in a skipped section"] += len(WIKILINK.findall(body))
            continue
        for kind, lines in _table_blocks(body.splitlines()):
            if kind == "text":
                for line in lines:
                    found = [m.group(1) for m in WIKILINK.finditer(line)]
                    if not found:
                        continue
                    if line.lstrip().startswith(LIST_BULLETS):
                        for target in found:
                            consider(target)
                    else:
                        skips["link in prose, not a list entry"] += len(found)
            elif strategy == "all":
                for row in _table_rows(lines):
                    for line in row:
                        if _data_line(line):
                            for m in WIKILINK.finditer(line):
                                consider(m.group(1))
            elif strategy == "first_cell":
                for row in _table_rows(lines):
                    if not any(_data_line(line) for line in row):
                        continue  # header or caption rows: nothing to read
                    subject = first_cell_subject(row)
                    if subject is None:
                        skips["table row without a subject in its first cell"] += 1
                        continue
                    consider(subject)
            elif strategy == "cell":
                for row in _table_rows(lines):
                    cells = _row_cells(row)
                    if not cells:
                        continue  # header or caption rows: nothing to read
                    if len(cells) < cell:
                        skips[f"table row with fewer than {cell} data cells"] += 1
                        continue
                    found = [m.group(1) for m in WIKILINK.finditer(_cell_content(cells[cell - 1]))]
                    subject = next((t for t in found
                                    if not norm(t).lower().startswith(NON_ARTICLE_LINK)), None)
                    if subject is None:
                        skips[f"table row without an article link in cell {cell}"] += 1
                        continue
                    consider(subject)
            else:  # row_subject
                for row in _table_rows(lines):
                    data = [line for line in row if _data_line(line)]
                    found = [m.group(1) for line in data for m in WIKILINK.finditer(line)]
                    if not found:
                        continue
                    if not any(ROW_HEADER.match(line.lstrip()) for line in row):
                        skips["table row without a row header"] += len(found)
                        continue
                    subject = next((t for t in found
                                    if not norm(t).lower().startswith(NON_ARTICLE_LINK)), None)
                    if subject is None:
                        skips["table row without an article link"] += len(found)
                        continue
                    consider(subject)
                    skips["other links in an entry row"] += len(found) - 1
    return titles, skips


def resolve_list_titles(client, titles, raw_dir: Path):
    """Check each linked title on the live wiki: follow redirects, find red links and
    disambiguation pages. No article text is fetched and no Gemini request is made.
    Returns (resolved, problems): resolved maps each usable title to its article title,
    problems maps each unusable title to a reason."""
    resolved, problems = {}, {}
    for i in range(0, len(titles), EXTRACT_LIMIT):
        batch = titles[i:i + EXTRACT_LIMIT]
        data = client.get(MEDIAWIKI_URL, {
            "action": "query", "prop": "pageprops", "ppprop": "disambiguation",
            "redirects": 1, "maxlag": 5, "format": "json", "formatversion": 2,
            "titles": "|".join(batch)})
        query = data.get("query", {})
        normalized = {n["from"]: n["to"] for n in query.get("normalized", [])}
        redirected = {r["from"]: r["to"] for r in query.get("redirects", [])}
        pages = {p["title"]: p for p in query.get("pages", [])}
        for t in batch:
            key = redirected.get(normalized.get(t, t), normalized.get(t, t))
            page = pages.get(key)
            if page is None:
                problems[t] = "no page returned"
            elif page.get("missing"):
                problems[t] = "red link (page missing)"
            elif "disambiguation" in page.get("pageprops", {}):
                problems[t] = "disambiguation page"
            elif page["title"].lower().startswith("list of"):
                problems[t] = "redirects to a list (nested, not followed)"
            else:
                resolved[t] = page["title"]
    append_jsonl(raw_dir / API_LOG_NAME, {"event": "list_links_checked",
                                          "links": len(titles), "usable": len(resolved)})
    return resolved, problems


def plan_list(client, list_title, category, raw_dir: Path, exclude=frozenset(), use_cache=True,
              member_of=(), strategy="all", exclude_pattern=None, cell=None):
    """Plan a --list run without fetching article text. Returns ([(article, category)] for
    the new entries, report). The report is what the dry run prints. If member_of is given,
    an entry must also belong to one of those Wikipedia categories to be kept."""
    page_title, revid, wikitext = fetch_list_wikitext(client, list_title, raw_dir, use_cache)
    links, parse_skips = parse_list_wikitext(wikitext, strategy, cell)
    excluded = []
    if exclude_pattern is not None:
        excluded = [t for t in links if exclude_pattern.search(t)]
        links = [t for t in links if not exclude_pattern.search(t)]
    resolved, problems = resolve_list_titles(client, links, raw_dir)
    members = set()
    for cat in member_of:
        members |= set(fetch_category_titles(client, cat, raw_dir))
    pairs, known, seen, redirect_dups, outside = [], [], set(), 0, []
    for t in links:
        if t not in resolved:
            continue
        article = resolved[t]
        if article in seen:
            redirect_dups += 1
            continue
        seen.add(article)
        # The title filter also checks the article a link resolves to, so a redirect into an
        # excluded title (for example [[Bays]] -> Bay) is excluded too.
        if exclude_pattern is not None and exclude_pattern.search(article):
            excluded.append(article)
            continue
        if article in exclude:
            known.append(article)
        elif member_of and article not in members:
            outside.append(article)
        else:
            pairs.append((article, category))
    new = [article for article, _ in pairs]
    flags = [(a, p.pattern) for a in new for p in BANNED_PATTERNS if p.search(a)]
    report = {"list": page_title, "revid": revid, "category": category,
              "links": len(links), "parse_skips": dict(parse_skips),
              "problems": problems, "already_known": known,
              "redirect_duplicates": redirect_dups, "outside_filter": outside,
              "excluded_by_pattern": excluded,
              "member_of": list(member_of), "new": new, "content_flags": flags}
    return pairs, report


def print_list_report(report):
    """Print the plan for a --list run: what the list gave, what was skipped and why."""
    print(f"List: {report['list']} (revision {report['revid']})")
    print(f"Category for its entries: {report['category']}")
    print(f"Links read from the list body: {report['links']}")
    print(f"Skipped while reading the list: {report['parse_skips'] or 'none'}")
    print(f"Not usable (red link, disambiguation, or redirect to a list): {len(report['problems'])}")
    for t, why in sorted(report["problems"].items()):
        print(f"    {t}: {why}")
    print(f"Already in the database (skipped): {len(report['already_known'])}")
    for t in report["already_known"]:
        print(f"    {t}")
    print(f"Redirects to an entry already counted (skipped): {report['redirect_duplicates']}")
    if report["excluded_by_pattern"]:
        print(f"Excluded by title pattern (skipped): {len(report['excluded_by_pattern'])}")
        for t in report["excluded_by_pattern"][:10]:
            print(f"    {t}")
        if len(report["excluded_by_pattern"]) > 10:
            print(f"    ... and {len(report['excluded_by_pattern']) - 10} more")
    if report["member_of"]:
        print(f"Entries must also be in: {', '.join(report['member_of'])}")
        print(f"Not in those categories (skipped): {len(report['outside_filter'])}")
        for t in report["outside_filter"]:
            print(f"    {t}")
    print(f"New, to generate: {len(report['new'])}")
    for t in report["new"]:
        print(f"    {t}")
    if report["content_flags"]:
        print("Content flags (not blocked; check before generating):")
        for t, pattern in report["content_flags"]:
            print(f"    {t}  [matches {pattern}]")
    print()


def parse_titles_file(text: str, default_category=None):
    """Lines are 'Title<TAB>category'. A line without a tab uses default_category
    (from --fact-category). Returns [(title, category), ...]. Raises ValueError
    with the line number on any bad line, before anything is fetched."""
    pairs = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in raw:
            title, _, cat = raw.partition("\t")
            title, cat = title.strip(), cat.strip()
        else:
            title, cat = line, default_category
        try:
            check_category(cat)
        except ValueError as exc:
            raise ValueError(f"line {lineno} ({title!r}): {exc}") from None
        pairs.append((title, cat))
    return pairs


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


def article_cache_path(raw_dir: Path, title: str) -> Path:
    """One .txt per requested title. The hash keeps titles that slugify the same apart."""
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]
    return raw_dir / "articles" / f"{slugify(title)}-{digest}.txt"


def category_cache_path(raw_dir: Path, category: str) -> Path:
    """One .json per category: its direct pages and subcategories."""
    digest = hashlib.sha1(category.encode("utf-8")).hexdigest()[:8]
    return raw_dir / "categories" / f"{slugify(category)}-{digest}.json"


def parse_categories(value: str):
    """'a, b' -> ['a', 'b']. Empty and the legacy 'unknown' marker are dropped."""
    return [c.strip() for c in value.split(",") if c.strip() and c.strip() != "unknown"]


def _split_header(text: str):
    head, sep, body = text.partition("\n---\n")
    return head.splitlines(), sep, body


def _header_categories(lines):
    for line in lines:
        if line.startswith("CATEGORY: "):
            return parse_categories(line[len("CATEGORY: "):])
    return []


def _write_cache_file(path: Path, title, name, categories, fetched, body):
    cat_line = [f"CATEGORY: {', '.join(categories)}"] if categories else []
    text = "\n".join([f"TITLE: {name}", f"REQUESTED: {title}", *cat_line,
                      f"FETCHED: {fetched}"]) + "\n---\n" + body
    tmp = path.with_suffix(".txt.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def save_cached_article(raw_dir: Path, title: str, name: str, text: str, category=None):
    """Header lines, a '---' separator, then the plain article text. If the file already
    exists (a --refetch), its categories are kept and the new one is added."""
    path = article_cache_path(raw_dir, title)
    path.parent.mkdir(parents=True, exist_ok=True)
    fetched = dt.datetime.now(dt.timezone.utc).isoformat()
    cats = []
    if path.exists():
        cats = _header_categories(_split_header(path.read_text(encoding="utf-8"))[0])
    if category and category not in cats:
        cats.append(category)
    _write_cache_file(path, title, name, cats, fetched, text)


def add_cache_category(raw_dir: Path, title: str, category: str):
    """Record that a cached article is also wanted by this category. The article body and
    the fetch time are left alone; only the CATEGORY line changes."""
    path = article_cache_path(raw_dir, title)
    if not path.exists() or not category:
        return
    lines, sep, body = _split_header(path.read_text(encoding="utf-8"))
    fields = {ln.partition(": ")[0]: ln.partition(": ")[2] for ln in lines if ": " in ln}
    cats = _header_categories(lines)
    if category in cats:
        return
    cats.append(category)
    _write_cache_file(path, fields.get("REQUESTED", title), fields.get("TITLE", title),
                      cats, fields.get("FETCHED", ""), body)


def read_cache_entries(raw_dir: Path):
    """One dict per cached article file. Files saved before CATEGORY was recorded
    report their category as 'unknown'."""
    entries = []
    for path in sorted((raw_dir / "articles").glob("*.txt")):
        head = path.read_text(encoding="utf-8").partition("\n---\n")[0]
        fields = {}
        for line in head.splitlines():
            key, sep, value = line.partition(": ")
            if sep:
                fields[key] = value
        if "TITLE" not in fields:
            continue
        entries.append({"title": fields["TITLE"],
                        "requested": fields.get("REQUESTED", fields["TITLE"]),
                        "categories": parse_categories(fields.get("CATEGORY", "")) or ["unknown"],
                        "fetched": fields.get("FETCHED", "")})
    return entries


def load_cached_article(raw_dir: Path, title: str):
    """Returns (name, text) or None if there is no usable cache file."""
    path = article_cache_path(raw_dir, title)
    if not path.exists():
        return None
    head, sep, text = path.read_text(encoding="utf-8").partition("\n---\n")
    name = next((ln[len("TITLE: "):] for ln in head.splitlines() if ln.startswith("TITLE: ")), None)
    if not sep or not name:
        return None
    return name, text


def find_article_text(raw_dir: Path, title: str):
    """Cached article text for a candidate's title, or None. Candidate titles are page
    titles, while cache files are named for the requested title, so a redirect needs a
    lookup through the TITLE header."""
    cached = load_cached_article(raw_dir, title)
    if cached:
        return cached[1]
    for entry in read_cache_entries(raw_dir):
        if entry["title"] == title:
            found = load_cached_article(raw_dir, entry["requested"])
            if found:
                return found[1]
    return None


# ---------- Wikipedia body text ----------

def store_body(bodies, name, text, category, requested):
    """Keyed by the page's real title. Several requested titles can redirect to one page
    (e.g. 'French Baroque' -> '17th-century French art'); all of them are kept in
    'requested' so every one gets marked processed, not just the page name."""
    entry = bodies.setdefault(name, {"title": name, "text": text, "category": category,
                                     "requested": []})
    if requested not in entry["requested"]:
        entry["requested"].append(requested)


def fetch_bodies(client, titles, raw_dir: Path, categories: dict, use_cache: bool = True):
    """One title per request. Full-article extracts (no exintro) return only one
    extract per request; with several titles the rest come back empty.
    Every request and every skip is logged with enough detail to diagnose it.
    categories maps each requested title to its category; redirects can change
    the returned page title, so the lookup uses the requested title.
    Successful extracts are cached in raw/articles/; with use_cache, a cached title
    makes no request at all. Missing and disambiguation pages are not cached."""
    bodies, skips, raw = {}, [], []
    api_log = raw_dir / API_LOG_NAME
    for i, title in enumerate(titles, 1):
        print(f"  [{i}/{len(titles)}] Wikipedia: {title}", flush=True)
        cached = load_cached_article(raw_dir, title) if use_cache else None
        if cached:
            name, text = cached
            print(f"      cached: {len(text):,} chars (no request)", flush=True)
            append_jsonl(api_log, {"event": "wiki_cache_hit", "title": title, "chars": len(text)})
            add_cache_category(raw_dir, title, categories[title])
            store_body(bodies, name, text, categories[title], title)
            continue
        params = {
            "action": "query",
            "prop": "extracts|pageprops",
            "explaintext": 1,          # full body, no exintro
            "exlimit": 1,
            "redirects": 1,
            "ppprop": "disambiguation",
            "maxlag": 5,
            "format": "json",
            "formatversion": 2,
            "titles": title,
        }
        t0 = time.perf_counter()
        data = client.get(MEDIAWIKI_URL, params)
        elapsed = time.perf_counter() - t0
        raw.append(data)
        query = data.get("query", {})
        pages = query.get("pages", [])
        append_jsonl(api_log, {
            "event": "wiki_request", "title": title, "elapsed_s": round(elapsed, 2),
            "pages_returned": len(pages),
            "redirects": query.get("redirects"), "normalized": query.get("normalized"),
            "api_warnings": data.get("warnings"), "api_error": data.get("error"),
        })
        if not pages:
            print("      skipped: no page returned", flush=True)
            skips.append((title, "no page returned"))
            append_jsonl(skips_path_for(raw_dir), {
                "title": title, "reason": "no page returned",
                "diagnostic": {"response_keys": sorted(data.keys())}})
        for page in pages:
            name = page.get("title", title)
            extract = page.get("extract", "")
            if page.get("missing"):
                reason = "page missing"
            elif "disambiguation" in page.get("pageprops", {}):
                reason = "disambiguation page"
            elif not extract.strip():
                reason = "no extract"
            else:
                print(f"      ok in {elapsed:.1f}s: {len(extract):,} chars", flush=True)
                store_body(bodies, name, extract, categories[title], title)
                save_cached_article(raw_dir, title, name, extract, categories[title])
                continue
            print(f"      skipped: {reason}", flush=True)
            skips.append((name, reason))
            append_jsonl(skips_path_for(raw_dir), {
                "title": name, "requested_title": title, "reason": reason,
                "diagnostic": {
                    "page_keys": sorted(page.keys()),
                    "pageid": page.get("pageid"), "ns": page.get("ns"),
                    "has_extract_key": "extract" in page,
                    "extract_length": len(extract),
                    "extract_start": extract[:120],
                    "pageprops": page.get("pageprops"),
                },
            })
    tag = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (raw_dir / f"extracts-full-{tag}.json").write_text(
        json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
    return bodies, skips


def skips_path_for(raw_dir: Path) -> Path:
    return raw_dir / "skips.jsonl"


# ---------- Gemini ----------

def batch_chars_of(art):
    """Article text as build_prompt sends it (capped at EXTRACT_CHARS)."""
    return len(art["text"][:EXTRACT_CHARS])


def make_batches(articles, max_articles, max_chars):
    """Group articles in order. A batch takes articles until the next one would push its
    text total over max_chars, or it reaches max_articles. That article starts the next batch.
    An article larger than max_chars on its own still gets a batch, so none are dropped."""
    batches, current, total = [], [], 0
    for art in articles:
        size = batch_chars_of(art)
        if current and (len(current) >= max_articles or total + size > max_chars):
            batches.append(current)
            current, total = [], 0
        current.append(art)
        total += size
    if current:
        batches.append(current)
    return batches


def build_prompt(batch):
    parts = [PROMPT_RULES, "\nARTICLES:\n"]
    for art in batch:
        parts.append(f'<article id="{slugify(art["title"])}">\n'
                     f'Title: {art["title"]}\n'
                     f'Text:\n{art["text"][:EXTRACT_CHARS]}\n</article>\n')
    return "".join(parts)


GEMINI_MAX_ATTEMPTS = 3       # per batch; each attempt may count against the daily quota
GEMINI_RETRY_BASE_S = 60     # first wait after a 429/500/503; doubles on each retry
# gemini-3.7-flash is routed to 3.8, so it is not a separate fallback.
# 3.6 was the faster model in the logs, so it is the main model; 3.8 is the fallback.
DEFAULT_FALLBACK_MODEL = "gemini-3.8-flash"  # used once per batch if the main model fails
GEMINI_PRIMARY_ATTEMPTS = 2   # main model: first try + one retry
GEMINI_FALLBACK_ATTEMPTS = 1  # fallback model: one try. Max 3 requests per batch.


# What each failure kind means. Used in the final error so the message says the actual cause.
GEMINI_CAUSES = {
    "503": "503 means the Gemini server was overloaded or temporarily unavailable. "
           "This is not a quota problem.",
    "429": "429 means a rate or quota limit was hit (see ai.dev/usage).",
    "500": "500 means an internal error on Google's side.",
    "ReadTimeout": "ReadTimeout means no response within the client timeout; "
                   "the request may have stalled, or the prompt may be too large to finish in time.",
}

GEMINI_HEARTBEAT_S = 30  # progress line this often while a request or a retry wait is open


def _post_with_heartbeat(session, url, body, api_key, label):
    """POST in a worker thread so the main thread can print progress while the
    request is open. Exceptions from the request are re-raised in the caller."""
    box = {}

    def run():
        try:
            box["r"] = session.post(url, json=body, headers={"x-goog-api-key": api_key},
                                    timeout=GEMINI_TIMEOUT)
        except BaseException as exc:
            box["exc"] = exc

    worker = threading.Thread(target=run, daemon=True)
    t0 = time.perf_counter()
    worker.start()
    while True:
        worker.join(GEMINI_HEARTBEAT_S)
        if not worker.is_alive():
            break
        print(f"  [{label}] still waiting for Gemini: {time.perf_counter() - t0:.0f}s elapsed "
              f"(client timeout {GEMINI_TIMEOUT}s)", flush=True)
    if "exc" in box:
        raise box["exc"]
    return box["r"]


def _sleep_with_countdown(seconds, label):
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, GEMINI_HEARTBEAT_S))
        left = end - time.monotonic()
        if left > 0:
            print(f"  [{label}] backoff: {left:.0f}s left", flush=True)


def _retry_after_seconds(r, default):
    """Retry-After may be seconds or an HTTP date. Use default if it is not an integer."""
    try:
        return int(r.headers.get("Retry-After"))
    except (TypeError, ValueError):
        return default


def parse_gemini_error(text: str) -> dict:
    """Pull code, status, message and detail reasons out of a Gemini error body.
    Falls back to the trimmed raw text when the body is not the usual JSON shape."""
    try:
        err = json.loads(text)["error"]
        if not isinstance(err, dict):
            raise TypeError("error is not an object")
    except (ValueError, KeyError, TypeError):
        return {"message": " ".join(text.split())[:300]}
    out = {"code": err.get("code"), "status": err.get("status"),
           "message": " ".join(str(err.get("message", "")).split())[:300]}
    reasons = [d["reason"] for d in (err.get("details") or [])
               if isinstance(d, dict) and "reason" in d]
    if reasons:
        out["reasons"] = reasons
    return out


def call_gemini(session, model, api_key, prompt, raw_dir: Path, batch_no,
                retries=GEMINI_MAX_ATTEMPTS):
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},  # no temperature: deprecated on Gemini 3.5+
    }
    url = GEMINI_URL.format(model=model)
    api_log = raw_dir / API_LOG_NAME
    history = []  # one entry per attempt, included in the final error message
    kinds = set()  # failure kinds seen, e.g. "503", "ReadTimeout"; picks the cause text
    for attempt in range(retries):
        n = attempt + 1
        last = n == retries
        print(f"  [{model}] attempt {n}/{retries}: sending {len(prompt):,} chars", flush=True)
        t0 = time.perf_counter()
        try:
            r = _post_with_heartbeat(session, url, body, api_key, model)
        except requests.RequestException as exc:  # timeouts, dropped connections
            elapsed = time.perf_counter() - t0
            kind = type(exc).__name__
            wait = GEMINI_RETRY_BASE_S * 2 ** attempt
            history.append(f"attempt {n}: {kind} after {elapsed:.0f}s")
            kinds.add(kind)
            append_jsonl(api_log, {"event": "gemini_attempt", "batch": batch_no,
                                   "attempt": n, "model": model,
                                   "prompt_chars": len(prompt),
                                   "elapsed_s": round(elapsed, 2),
                                   "error": f"{kind}: {exc}"[:300],
                                   "retry_wait_s": wait})
            if last:
                print(f"  [{model}] attempt {n} failed: {kind} after {elapsed:.0f}s; "
                      f"no retries left", flush=True)
            else:
                print(f"  [{model}] attempt {n} failed: {kind} after {elapsed:.0f}s; "
                      f"retrying in {wait}s", flush=True)
                _sleep_with_countdown(wait, model)
            continue
        elapsed = time.perf_counter() - t0
        if r.status_code == 200:
            data = r.json()
            cand = data["candidates"][0]
            text = cand["content"]["parts"][0]["text"]
            (raw_dir / f"gemini-{model}-batch{batch_no:04d}.txt").write_text(text, encoding="utf-8")
            append_jsonl(api_log, {"event": "gemini_ok", "batch": batch_no,
                                   "attempt": n, "model": model,
                                   "http_status": 200, "elapsed_s": round(elapsed, 2),
                                   "prompt_chars": len(prompt), "output_chars": len(text),
                                   "finish_reason": cand.get("finishReason"),
                                   "usage": data.get("usageMetadata")})
            print(f"  [{model}] attempt {n} OK in {elapsed:.1f}s: {len(text):,} chars, "
                  f"finish={cand.get('finishReason')}", flush=True)
            return text
        err = parse_gemini_error(r.text)
        msg = err["message"]
        history.append(f"attempt {n}: HTTP {r.status_code} after {elapsed:.0f}s")
        kinds.add(str(r.status_code))
        append_jsonl(api_log, {"event": "gemini_attempt", "batch": batch_no,
                               "attempt": n, "model": model,
                               "prompt_chars": len(prompt),
                               "http_status": r.status_code,
                               "gemini_status": err.get("status"),
                               "gemini_message": msg,
                               "gemini_reasons": err.get("reasons"),
                               "elapsed_s": round(elapsed, 2)})
        daily_text = r.text + " " + " ".join(err.get("reasons", []))
        if r.status_code == 429 and re.search(r"PerDay|per.?day|daily", daily_text, re.I):
            raise GeminiGaveUp(f"daily quota hit: {msg}")
        if r.status_code in (429, 500, 503):
            wait = _retry_after_seconds(r, GEMINI_RETRY_BASE_S * 2 ** attempt)
            if last:
                print(f"  [{model}] HTTP {r.status_code} after {elapsed:.0f}s; no retries left",
                      flush=True)
            else:
                print(f"  [{model}] HTTP {r.status_code} after {elapsed:.0f}s; retrying in {wait}s",
                      flush=True)
                _sleep_with_countdown(wait, model)
            continue
        raise RuntimeError(f"Gemini HTTP {r.status_code}: {msg}")
    causes = " ".join(GEMINI_CAUSES.get(k, f"{k} is a request failure.") for k in sorted(kinds))
    raise GeminiGaveUp(f"gave up after {retries} attempt{'s' if retries != 1 else ''} on {model} "
                       f"({'; '.join(history)}). {causes}".rstrip())


def call_gemini_with_fallback(session, primary, fallback, api_key, prompt, raw_dir: Path,
                              batch_no):
    """Returns (text, model_used). Tries the primary model, then the fallback once.
    Quota is per model, so a quota error on the primary can be bypassed. An overloaded
    (503) primary falls through the same way. Other errors still stop the run."""
    try:
        return (call_gemini(session, primary, api_key, prompt, raw_dir, batch_no,
                            retries=GEMINI_PRIMARY_ATTEMPTS), primary)
    except GeminiGaveUp as exc:
        if not fallback or fallback == primary:
            raise
        primary_err = exc
        print(f"  {primary} unavailable: {exc}", file=sys.stderr, flush=True)
        print(f"  trying fallback {fallback} (1 attempt)", flush=True)
    try:
        text = call_gemini(session, fallback, api_key, prompt, raw_dir, batch_no,
                           retries=GEMINI_FALLBACK_ATTEMPTS)
    except RuntimeError as exc:  # e.g. HTTP 404: model retired or not available to this key
        raise GeminiGaveUp(f"fallback {fallback} failed: {exc}; "
                             f"primary {primary}: {primary_err}") from None
    except GeminiGaveUp as exc:
        raise GeminiGaveUp(f"fallback {fallback} also failed: {exc}; "
                             f"primary {primary}: {primary_err}") from None
    return text, fallback


def match_categories(article_cats):
    """article_cats: the Wikipedia categories an article sits directly in.
    Returns the sorted allowed slugs it matches (empty, one, or several)."""
    return sorted(slug for slug, names in CATEGORY_SOURCES.items()
                  if article_cats & set(names))


def fetch_direct_categories(client, titles):
    """{title: set of Wikipedia categories} via prop=categories, 50 titles per request.
    Redirects are followed, so a redirected title gets its target's categories."""
    out = {}
    for i in range(0, len(titles), 50):
        batch = titles[i:i + 50]
        cont = {}
        while True:
            params = {"action": "query", "prop": "categories", "titles": "|".join(batch),
                      "cllimit": "max", "clshow": "!hidden", "redirects": 1,
                      "maxlag": 5, "format": "json", "formatversion": 2, **cont}
            data = client.get(MEDIAWIKI_URL, params)
            query = data.get("query", {})
            for page in query.get("pages", []):
                out.setdefault(page["title"], set()).update(
                    c["title"] for c in page.get("categories", []))
            for red in query.get("redirects", []) + query.get("normalized", []):
                if red["to"] in out:
                    out[red["from"]] = out[red["to"]]
            if "continue" not in data:
                break
            cont = data["continue"]
    return out


def fetch_category_members(client, category, raw_dir: Path = None, use_cache=False):
    """(page titles, subcategory titles) directly inside one category.
    With use_cache, a saved listing in raw/categories/ is used and no request is made;
    otherwise the listing is fetched and saved there."""
    path = category_cache_path(raw_dir, category) if raw_dir is not None else None
    if use_cache and path is not None and path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        append_jsonl(raw_dir / API_LOG_NAME, {"event": "category_cache_hit", "category": category,
                                              "pages": len(saved["pages"]),
                                              "subcategories": len(saved["subcategories"])})
        return saved["pages"], saved["subcategories"]
    pages, subcats, cont = [], [], {}
    while True:
        params = {"action": "query", "list": "categorymembers", "cmtitle": category,
                  "cmtype": "page|subcat", "cmlimit": 500, "maxlag": 5,
                  "format": "json", "formatversion": 2, **cont}
        data = client.get(MEDIAWIKI_URL, params)
        for m in data.get("query", {}).get("categorymembers", []):
            if m.get("ns") == 14:      # Category namespace
                subcats.append(m["title"])
            elif m.get("ns") == 0:     # article namespace
                pages.append(m["title"])
        if "continue" not in data:
            break
        cont = data["continue"]
    if path is not None:
        write_json_atomic(path, {"category": category, "pages": pages, "subcategories": subcats})
    return pages, subcats


def fetch_category_tree(client, roots, raw_dir: Path, max_depth=None, max_categories=None,
                        use_cache=False):
    """Pages in each root category and in all of its subcategories, breadth-first.
    max_depth=None walks every level; 0 means only the roots themselves.
    max_categories=None has no cap; otherwise stop after reading that many categories.
    Each category is read once, even if it sits under several parents.
    Returns ({title: first category it was found in}, categories read, truncated?)."""
    found, seen = {}, set()
    queue = deque((c, 0) for c in roots)
    truncated = False
    while queue:
        cat, depth = queue.popleft()
        if cat in seen:
            continue
        if max_categories is not None and len(seen) >= max_categories:
            truncated = True
            break
        seen.add(cat)
        pages, subcats = fetch_category_members(client, cat, raw_dir, use_cache)
        print(f"  category {len(seen)}: {cat} ({len(pages)} pages, {len(subcats)} subcategories)",
              flush=True)
        append_jsonl(raw_dir / API_LOG_NAME, {"event": "category_walk", "category": cat,
                                              "depth": depth, "pages": len(pages),
                                              "subcategories": len(subcats)})
        for title in pages:
            found.setdefault(title, cat)
        if max_depth is None or depth < max_depth:
            queue.extend((s, depth + 1) for s in subcats if s not in seen)
    return found, len(seen), truncated


# ---------- Commands ----------

def walks_subcategories(args) -> bool:
    """Subcategories are read only when --subcategories is set, or --depth asks for levels."""
    return bool(args.subcategories) or args.depth is not None


def walk_pairs(client, roots, raw_dir: Path, args):
    """(title, fact category) for every page under roots, respecting --subcategories,
    --depth and --max-categories. With the flag off, only the roots themselves are read."""
    if args.depth is not None:
        depth = args.depth
    else:
        depth = None if args.subcategories else 0
    found, n_cats, truncated = fetch_category_tree(
        client, roots, raw_dir, max_depth=depth, max_categories=args.max_categories or None,
        use_cache=not getattr(args, "refetch", False))
    print(f"Read {n_cats} categories under {args.fact_category}: {len(found)} pages found.",
          flush=True)
    if truncated:
        print(f"  stopped at --max-categories {args.max_categories}; more categories exist "
              f"under {args.fact_category}. Rerun to continue, use --depth, or raise "
              f"--max-categories (0 = no cap).", flush=True)
    return [(t, args.fact_category) for t in found]


def pick_titles(args, client, raw_dir: Path, exclude=frozenset()):
    """Return {title: category} in order, de-duplicated, at most args.limit items.
    Titles in `exclude` (already in the database) are dropped before the limit is applied,
    so they do not use up the --limit slots."""
    if args.titles:
        pairs = parse_titles_file(Path(args.titles).read_text(encoding="utf-8"),
                                  args.fact_category)
    elif args.category:
        cat = args.category if args.category.startswith("Category:") else "Category:" + args.category
        if walks_subcategories(args):
            pairs = walk_pairs(client, [cat], raw_dir, args)
        else:
            titles = fetch_category_titles(client, cat, raw_dir)
            pairs = [(t, args.fact_category) for t in titles]
    elif args.pageviews_month:
        year, month = map(int, args.pageviews_month.split("-"))
        articles = fetch_pageviews(client, year, month, raw_dir)
        titles, _ = select_pageviews_titles(articles, args.limit)
        pairs = [(t, args.fact_category) for t in titles]
    elif getattr(args, "list", None):
        pairs, args.list_report = plan_list(
            client, args.list, args.fact_category, raw_dir, exclude,
            use_cache=not getattr(args, "refetch", False),
            member_of=list_member_of(args.list), strategy=list_strategy(args.list),
            cell=list_cell(args.list),
            exclude_pattern=list_exclude_pattern(args.list))
    else:
        # No source flag: the fact category's Wikipedia categories from CATEGORY_SOURCES.
        pairs = walk_pairs(client, CATEGORY_SOURCES[args.fact_category], raw_dir, args)

    selected = {}
    for title, cat in pairs:
        if title in selected or title in exclude:
            continue
        selected[title] = cat
        if len(selected) == args.limit:
            break
    return selected


def cmd_generate(args):
    global RUN_ID
    RUN_ID = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    list_title = getattr(args, "list", None)
    dry_run = getattr(args, "dry_run", False)
    if dry_run and not list_title:
        sys.exit("--dry-run applies to --list runs only.")
    # Resolve the category before the Gemini key check, so a bad --category fails fast.
    if args.category and not args.titles:
        try:
            args.fact_category = resolve_fact_category(args.category, args.fact_category)
        except ValueError as exc:
            sys.exit(f"--category: {exc}")
    if list_title:
        try:
            args.fact_category = resolve_list_category(list_title, args.fact_category)
        except ValueError as exc:
            sys.exit(f"--list: {exc}")
    api_key = load_api_key()
    if not api_key and not dry_run:
        sys.exit("No Gemini key found. Set GEMINI_API_KEY or create "
                 f"{DEFAULT_KEY_FILE} (see README).")
    if not args.contact:
        sys.exit("Provide --contact you@example.com (or set WIKI_CONTACT).")

    raw_dir = Path(args.raw_dir)
    review = Path(args.review)
    facts_path = Path(getattr(args, "facts", "facts.json"))
    processed_path = raw_dir / "processed.json"
    skips_path = raw_dir / "skips.jsonl"
    rejects_path = raw_dir / "rejections.jsonl"

    has_source = args.titles or args.category or args.pageviews_month or list_title
    if not has_source and not args.fact_category:
        sys.exit("Give --fact-category (it selects the Wikipedia categories), or one of "
                 "--titles, --category, --pageviews-month, --list.")
    if args.limit is None:
        # Fact-category runs take every page unless --limit says otherwise; a list takes
        # all its entries; other sources keep 100.
        args.limit = None if list_title else (100 if has_source else None)
    if not args.titles and args.fact_category:
        try:
            check_category(args.fact_category)
        except ValueError as exc:
            sys.exit(f"--fact-category: {exc}")

    client = WikiClient(args.contact, args.delay)
    known = known_titles(raw_dir, review, facts_path)
    try:
        selected = pick_titles(args, client, raw_dir, known)
    except ValueError as exc:
        sys.exit(f"Could not select titles: {exc}")
    if list_title:
        print_list_report(args.list_report)
        if dry_run:
            print("Dry run: no article text fetched, no Gemini calls, "
                  "facts.json and candidates untouched.")
            return 0
    append_jsonl(raw_dir / API_LOG_NAME, {
        "event": "run_start", "argv": sys.argv[1:], "selected": len(selected),
        "model": args.model, "fallback_model": args.fallback_model or None,
        "batch_size": args.batch_size, "batch_chars": args.batch_chars, "delay": args.delay,
        "llm_delay": args.llm_delay})

    candidates = load_candidates(review)
    processed = load_processed(processed_path)
    done = processed | {c["title"] for c in candidates}
    todo = [t for t in selected if t not in done]
    print(f"Selected {len(selected)} titles, {len(todo)} not yet processed.")
    if not todo:
        notify("Nothing new to generate")
        return 0

    print(f"Fetching article text: {len(todo)} Wikipedia requests (one per title)...", flush=True)
    bodies, skips = fetch_bodies(client, todo, raw_dir, selected,
                                 use_cache=not getattr(args, "refetch", False))
    print(f"Fetched: {len(bodies)} articles with text, {len(skips)} skipped.", flush=True)
    stats = Counter()
    for title, reason in skips:
        stats[f"skip:{reason}"] += 1
        append_jsonl(skips_path, {"title": title, "reason": reason})
        if reason in PERMANENT_SKIPS:
            processed.add(title)
    write_json_atomic(processed_path, sorted(processed))

    articles = list(bodies.values())
    session = requests.Session()
    run_t0 = time.perf_counter()
    batches = make_batches(articles, args.batch_size, args.batch_chars)
    n_batches = len(batches)
    try:
        for batch_no, batch in enumerate(batches):
            prompt = build_prompt(batch)
            if batch_no:
                print(f"  pausing {args.llm_delay:g}s to stay under the Gemini rate limit", flush=True)
                time.sleep(args.llm_delay)  # stay under free-tier RPM
            print(f"Gemini batch {batch_no + 1}/{n_batches}: {len(batch)} articles "
                  f"({len(prompt):,} prompt chars)", flush=True)
            t0 = time.perf_counter()
            text, model_used = call_gemini_with_fallback(
                session, args.model, args.fallback_model, api_key, prompt,
                raw_dir, batch_no)
            if model_used != args.model:
                print(f"  (batch {batch_no + 1} used fallback model {model_used})", flush=True)
            elapsed = time.perf_counter() - t0
            print(f"  batch {batch_no + 1} took {elapsed:.1f}s", flush=True)
            try:
                results = json.loads(text).get("articles", [])
            except (json.JSONDecodeError, AttributeError) as exc:
                print(f"  bad JSON from model ({exc}); batch skipped, not marked processed",
                      file=sys.stderr)
                append_jsonl(rejects_path, {"batch": batch_no, "reason": f"bad JSON: {exc}"})
                append_jsonl(raw_dir / API_LOG_NAME, {
                    "event": "batch_bad_json", "batch": batch_no,
                    "titles": [a["title"] for a in batch], "error": str(exc),
                    "output_head": text[:300]})
                stats["batches_failed"] += 1
                continue

            by_id = {slugify(a["title"]): a for a in batch}
            for item in results:
                art = by_id.get(item.get("id"))
                if art is None:
                    continue
                facts = (item.get("facts") or [])[:FACTS_PER_ARTICLE]
                if not facts:
                    append_jsonl(skips_path, {"title": art["title"],
                                              "reason": f"model: {item.get('skipped_reason')}"})
                    stats["articles_no_facts"] += 1
                accepted = 0
                for f in facts:
                    reason = verify_fact(f.get("fact"), f.get("source_sentence"), art["text"])
                    if reason:
                        stats["facts_rejected"] += 1
                        append_jsonl(rejects_path, {"title": art["title"], "fact": f.get("fact"),
                                                    "reason": reason})
                        continue
                    accepted += 1
                    candidates.append({
                        "id": f"{slugify(art['title'])}-{accepted}",
                        "title": art["title"],
                        "category": art["category"],
                        "url": article_url(art["title"]),
                        "fact": norm(f["fact"]),
                        "source_sentence": norm(f["source_sentence"]),
                        "status": "pending",
                        "model": model_used,
                        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    })
                    stats["facts_accepted"] += 1

            responded = {by_id[r["id"]]["title"] for r in results if r.get("id") in by_id}
            append_jsonl(raw_dir / API_LOG_NAME, {
                "event": "batch_done", "batch": batch_no, "elapsed_s": round(elapsed, 2),
                "titles": [a["title"] for a in batch],
                "titles_with_response": sorted(responded),
                "facts_accepted_so_far": stats["facts_accepted"],
                "facts_rejected_so_far": stats["facts_rejected"]})
            for art in batch:
                if art["title"] not in responded:
                    append_jsonl(skips_path, {"title": art["title"],
                                              "reason": "no entry in model response"})
                processed.add(art["title"])
                processed.update(art.get("requested", []))
            stats["articles_processed"] += len(batch)
            write_json_atomic(review, candidates)
            write_json_atomic(processed_path, sorted(processed))
    except GeminiGaveUp as exc:
        write_json_atomic(review, candidates)
        write_json_atomic(processed_path, sorted(processed))
        print(f"\nStopped: {exc}\nProgress saved. Rerun later to resume.", file=sys.stderr)
        _print_stats(stats, time.perf_counter() - run_t0)
        notify(f"Generate stopped: {stats.get('facts_accepted', 0)} facts so far. Rerun to resume")
        return 2

    _print_stats(stats, time.perf_counter() - run_t0)
    pending = sum(c['status'] == 'pending' for c in candidates)
    print(f"Review file: {review} ({pending} pending)")
    notify(f"Generate finished: {stats.get('facts_accepted', 0)} facts, {pending} pending review")
    return 0


def _print_stats(stats, run_seconds=None):
    print("Summary:")
    for k in sorted(k for k in stats if k.startswith("skip:")):
        print(f"  {k}: {stats[k]}")
    if run_seconds is not None:
        print(f"  total_gemini_and_processing_seconds: {run_seconds:.1f}")
    for k in ("articles_processed", "articles_no_facts", "facts_accepted",
              "facts_rejected", "batches_failed"):
        print(f"  {k}: {stats.get(k, 0)}")


def cmd_assign_categories(args):
    """Give a category to items that lack one, using Wikipedia category membership.
    No Gemini requests. Dry run unless --write. Items that match zero or several
    categories are left alone, and so are items whose fact text hits a banned word."""
    paths = [Path(f) for f in args.file]
    files = {p: json.loads(p.read_text(encoding="utf-8")) for p in paths}
    needing = sorted({it["title"] for items in files.values() for it in items
                      if not it.get("category")})
    if not needing:
        print("Nothing lacks a category.")
        return 0

    client = WikiClient(args.contact, args.delay)
    cats = fetch_direct_categories(client, needing)
    matches = {t: match_categories(cats.get(t, set())) for t in needing}

    counts, ambiguous, unmatched = Counter(), [], []
    for t, slugs in matches.items():
        if len(slugs) == 1:
            counts[slugs[0]] += 1
        elif len(slugs) > 1:
            ambiguous.append((t, slugs))
        else:
            unmatched.append(t)

    def banned(text):
        return any(pat.search(text or "") for pat in BANNED_PATTERNS)

    print("Titles needing a category:", len(needing))
    for slug in sorted(counts):
        print(f"  {slug}: {counts[slug]}")
    print(f"  ambiguous (left alone): {len(ambiguous)}")
    for t, slugs in ambiguous[:20]:
        print(f"    {t}: {slugs}")
    print(f"  no match (left alone): {len(unmatched)}")
    for t in unmatched[:20]:
        print(f"    {t}")

    if not args.write:
        print("\nDry run. Nothing written. Check the lists above, then rerun with --write.")
        return 0

    for p, items in files.items():
        assigned = skipped_banned = 0
        for it in items:
            if it.get("category"):
                continue
            slugs = matches.get(it["title"], [])
            if len(slugs) != 1:
                continue
            if banned(it.get("fact")):
                skipped_banned += 1
                continue
            it["category"] = slugs[0]
            assigned += 1
        write_json_atomic(p, items)
        print(f"{p}: assigned {assigned}, skipped for banned words {skipped_banned}")
    return 0


def cmd_list(args):
    count_only = bool(args.count)
    count = 0
    for c in load_candidates(Path(args.review)):
        if args.status and c["status"] != args.status:
            continue
        count += 1
        if not count_only:
            cat = c.get("category", "NO CATEGORY")
            print(f'[{c["status"]}] {c["id"]} ({cat})\n  {c["fact"]}\n  source: {c["source_sentence"]}\n')
    print(f"Total facts with status '{args.status}': {count}")


def _set_status_and_maybe_publish(args, approve: bool):
    review = Path(args.review)
    candidates = load_candidates(review)
    by_id = {c["id"]: c for c in candidates}
    use_all = getattr(args, "all", False)
    ids = [c["id"] for c in candidates if c["status"] == "pending"] if use_all else args.ids
    if not ids:
        print("No candidate ids given (use ids, or --all for every pending candidate).")
        return
    new_fact = getattr(args, "fact", None)
    if approve and new_fact is not None and len(ids) != 1:
        print("--fact needs exactly one candidate id.", file=sys.stderr)
        return
    cap = getattr(args, "max_per_category", None)
    facts_path = Path(args.facts)
    facts = json.loads(facts_path.read_text(encoding="utf-8")) if facts_path.exists() else []
    seen = {f["id"] for f in facts}
    per_category = Counter(f.get("category") for f in facts)
    added = 0
    for cid in ids:
        c = by_id.get(cid)
        if c is None:
            print(f"unknown id: {cid}", file=sys.stderr)
            continue
        if not approve:
            c["status"] = "rejected"
            continue
        if c["status"] == "rejected":
            print(f"{cid} was rejected; not approving", file=sys.stderr)
            continue
        if new_fact is not None:
            if c["status"] == "approved":
                print(f"{cid} is already approved; --fact cannot change it. Edit facts.json by hand.",
                      file=sys.stderr)
                continue
            article = find_article_text(Path(getattr(args, "raw_dir", "raw")), c["title"])
            if article is None:
                print(f"{cid} not approved: no cached article text for {c['title']!r} under raw/articles; "
                      "the new fact cannot be checked against it.", file=sys.stderr)
                continue
            ctx_years = context_years_for(new_fact, c["source_sentence"], article)
            reason = verify_fact(new_fact, c["source_sentence"], article,
                                 allow_year=getattr(args, "allow_year", False),
                                 context_years=ctx_years)
            if reason:
                hint = (" (if this is an 'as of YEAR' qualifier, pass --allow-year)"
                        if reason.startswith("number ") and not getattr(args, "allow_year", False) else "")
                print(f"{cid} not approved: replacement fact fails checks: {reason}{hint}", file=sys.stderr)
                continue
            c.setdefault("original_fact", c["fact"])
            c["fact"] = norm(new_fact)
            c["reworded_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            if ctx_years:
                c["context_years"] = ctx_years
            else:
                c.pop("context_years", None)
        if cid in seen:
            print(f"{cid} already in {facts_path}; skipping duplicate")
            c["status"] = "approved"
            continue
        cat = c.get("category")
        try:
            check_category(cat)
        except ValueError as exc:
            print(f"{cid} not approved: {exc} (regenerate it)", file=sys.stderr)
            continue
        if cap is not None and per_category[cat] >= cap:
            print(f"{cid} not approved: {cat} already at --max-per-category {cap}",
                  file=sys.stderr)
            continue
        entry = {"id": c["id"], "category": cat, "fact": c["fact"],
                 "source_sentence": c["source_sentence"],
                 "title": c["title"], "url": c["url"]}
        if c.get("context_years"):
            entry["context_years"] = c["context_years"]
        facts.append(entry)
        seen.add(cid)
        per_category[cat] += 1
        added += 1
        c["status"] = "approved"
    write_json_atomic(review, candidates)
    if approve:
        write_json_atomic(facts_path, facts)
        print(f"Added {added} to {facts_path}")
    else:
        print(f"Rejected {len(ids)} candidate(s)")


def cmd_approve(args):
    _set_status_and_maybe_publish(args, approve=True)


def cmd_cache_status(args):
    """Cached article bodies that have never been through a successful Gemini batch,
    counted by fact category."""
    raw_dir = Path(args.raw_dir)
    processed = load_processed(raw_dir / "processed.json")
    entries = read_cache_entries(raw_dir)
    waiting = Counter()
    unwaiting = 0
    for e in entries:
        if e["title"] in processed or e["requested"] in processed:
            continue
        unwaiting += 1
        for category in e["categories"]:
            waiting[category] += 1
    print(f"{len(entries)} cached articles, {unwaiting} with no successful Gemini run.")
    if not waiting:
        return
    width = max(len(c) for c in waiting)
    for category, count in waiting.most_common():
        print(f"  {category:<{width}}  {count}")
    if "unknown" in waiting:
        print("  'unknown': cached before categories were recorded. Rerun a fact-category "
              "generate that includes these pages to label them.")


def cmd_batch_report(args):
    """Gemini batch outcomes by prompt size, from raw/api-log.jsonl. Reads the log only."""
    log_path = Path(args.raw_dir) / API_LOG_NAME
    if not log_path.exists():
        sys.exit(f"No log at {log_path}")
    attempts = []  # (prompt_chars, succeeded) for each Gemini attempt
    batches = {}   # (run number, batch number) -> outcome
    run_no = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        kind = ev.get("event")
        if kind == "run_start":
            run_no += 1
            continue
        if "batch" not in ev:
            continue
        b = batches.setdefault((run_no, ev["batch"]),
                               {"prompt_chars": None, "outcome": None, "response_rate": None})
        if kind in ("gemini_attempt", "gemini_ok"):
            attempts.append((ev.get("prompt_chars"), kind == "gemini_ok"))
            if b["prompt_chars"] is None:
                b["prompt_chars"] = ev.get("prompt_chars")
        elif kind == "batch_done":
            b["outcome"] = "done"
            titles = ev.get("titles") or []
            if titles:
                b["response_rate"] = len(ev.get("titles_with_response") or []) / len(titles)
        elif kind == "batch_bad_json":
            b["outcome"] = "bad JSON"

    usable = [b for b in batches.values() if b["prompt_chars"] is not None]
    print(f"Runs in log: {run_no}. Batches: {len(usable)}. Gemini attempts: {len(attempts)}.")
    if not usable:
        print("No Gemini batches in the log yet.")
        return

    rows = {}
    def row(prompt_chars):
        lo = (prompt_chars // SIZE_BIN) * SIZE_BIN
        return rows.setdefault(lo, {"batches": 0, "done": 0, "bad_json": 0, "no_result": 0,
                                    "attempts": 0, "failed": 0, "rates": []})
    for b in usable:
        r = row(b["prompt_chars"])
        r["batches"] += 1
        if b["outcome"] == "done":
            r["done"] += 1
            if b["response_rate"] is not None:
                r["rates"].append(b["response_rate"])
        elif b["outcome"] == "bad JSON":
            r["bad_json"] += 1
        else:
            r["no_result"] += 1
    for chars, ok in attempts:
        if chars is None:
            continue
        r = row(chars)
        r["attempts"] += 1
        if not ok:
            r["failed"] += 1

    print()
    print(f"{'prompt size':<13}{'batches':>8}{'done':>6}{'bad JSON':>10}{'no result':>11}"
          f"{'attempts':>10}{'failed':>8}{'fail %':>8}{'response':>10}")
    for lo in sorted(rows):
        r = rows[lo]
        label = f"{lo // 1000}k-{(lo + SIZE_BIN) // 1000}k"
        fail = f"{100 * r['failed'] / r['attempts']:.0f}%" if r["attempts"] else "-"
        resp = f"{100 * statistics.mean(r['rates']):.0f}%" if r["rates"] else "-"
        print(f"{label:<13}{r['batches']:>8}{r['done']:>6}{r['bad_json']:>10}{r['no_result']:>11}"
              f"{r['attempts']:>10}{r['failed']:>8}{fail:>8}{resp:>10}")
    print("response = share of a batch's articles that got an entry back, averaged over done batches.")

    def corr(xs, ys, label):
        if len(xs) < 30:
            print(f"{label}: n={len(xs)}, too few for a useful estimate (aim for 30+)")
            return
        try:
            r = statistics.correlation(xs, ys)
        except statistics.StatisticsError:
            print(f"{label}: no variation to correlate")
            return
        print(f"{label}: r = {r:+.2f} (n={len(xs)})")

    print()
    a_pts = [(c, 0 if ok else 1) for c, ok in attempts if c is not None]
    corr([c for c, _ in a_pts], [f for _, f in a_pts],
         "prompt size vs failed attempt (Pearson r; 0 = none, +1 = strong)")
    corr([b["prompt_chars"] for b in usable],
         [0 if b["outcome"] == "done" else 1 for b in usable],
         "prompt size vs batch with no usable result")
    done = [b for b in usable if b["outcome"] == "done" and b["response_rate"] is not None]
    corr([b["prompt_chars"] for b in done], [b["response_rate"] for b in done],
         "prompt size vs response rate (done batches)")
    print()
    print("Read with care: a fixed --batch-chars makes nearly every batch the same size, so the")
    print("correlations have little to work with. Vary --batch-chars across runs (for example")
    print("25k, 50k, 100k) to get a real range. 503s also come in bursts, so a run that hit an")
    print("overloaded period can look like a size effect. Compare runs made at similar times.")


def cmd_reject(args):
    _set_status_and_maybe_publish(args, approve=False)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--review", default="review/candidates.json")
    common.add_argument("--facts", default="facts.json")

    g = sub.add_parser("generate", parents=[common])
    g.add_argument("--contact", default=os.environ.get("WIKI_CONTACT"))
    src = g.add_mutually_exclusive_group(required=False)
    src.add_argument("--titles", help="file with 'Title<TAB>category' per line "
                                      "(a line with no tab uses --fact-category)")
    src.add_argument("--category", help="Wikipedia category, e.g. 'Category:Popes'; "
                                        "fact category comes from CATEGORY_SOURCES; --fact-category only confirms it")
    src.add_argument("--pageviews-month", help="completed month, YYYY-MM; needs --fact-category")
    src.add_argument("--list", help="Wikipedia list page title, e.g. 'List of British monarchs'. "
                                    "The category comes from LIST_SOURCES; --fact-category is "
                                    "needed for a list that is not registered there")
    g.add_argument("--fact-category", choices=sorted(ALLOWED_CATEGORIES),
                   help="category for every title from --category, --pageviews-month, "
                        "or a --titles line with no tab. On its own (no source flag) it selects "
                        "every page in that fact category's CATEGORY_SOURCES (add --subcategories for subcategories too)")
    g.add_argument("--subcategories", action="store_true",
                   help="fact-category runs and --category: also read subcategories, "
                        "down to --depth if given (default: off, read only the listed categories)")
    g.add_argument("--depth", type=int, default=None,
                   help="subcategory levels to walk, for fact-category runs and --category "
                        "(default: all levels with --subcategories, otherwise 0; giving --depth "
                        "turns the walk on)")
    g.add_argument("--max-categories", type=int, default=100,
                   help="fact-category runs only: stop the category walk after this many "
                        "categories (default 100; 0 = no cap). Breadth-first, so the cap keeps "
                        "the top levels first.")
    g.add_argument("--limit", type=int, default=None,
                   help="max articles to process (default: 100 for --titles, --category, "
                        "--pageviews-month; no limit for a fact-category run)")
    g.add_argument("--dry-run", action="store_true",
                   help="--list only: read the list and check its links, then print the plan. "
                        "No article text, no Gemini calls, facts.json and candidates untouched")
    g.add_argument("--model", default=DEFAULT_MODEL)
    g.add_argument("--fallback-model", default=DEFAULT_FALLBACK_MODEL,
                   help="tried once per batch if --model fails (quota or 503). "
                        "Pass '' to disable.")
    g.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                   help=f"most articles per Gemini request (default {DEFAULT_BATCH_SIZE})")
    g.add_argument("--batch-chars", type=int, default=DEFAULT_BATCH_CHARS,
                   help=f"article text per Gemini request; articles are added in order until "
                        f"the next would exceed this (default {DEFAULT_BATCH_CHARS:,})")
    g.add_argument("--delay", type=float, default=1.0, help="seconds between Wikipedia requests")
    g.add_argument("--llm-delay", type=float, default=13.0,
                   help="seconds between Gemini requests (default 13: free tier allows 5 RPM)")
    g.add_argument("--raw-dir", default="raw")
    g.add_argument("--refetch", action="store_true",
                   help="ignore raw/articles/ and raw/categories/ caches and fetch from Wikipedia again")
    g.set_defaults(func=cmd_generate)

    l = sub.add_parser("list", parents=[common])
    l.add_argument("--status", choices=["pending", "approved", "rejected"], default="pending")
    l.add_argument("--count", action="store_true")
    l.set_defaults(func=cmd_list)

    a = sub.add_parser("approve", parents=[common])
    a.add_argument("ids", nargs="*")
    a.add_argument("--all", action="store_true", help="approve every pending candidate")
    a.add_argument("--max-per-category", type=int, default=None,
                   help="stop approving a category once facts.json has this many of it")
    a.add_argument("--fact", default=None,
                   help="approve ONE pending candidate with this replacement fact text. The text is "
                        "checked against the candidate's source sentence and cached article. The "
                        "original text is kept in original_fact.")
    a.add_argument("--allow-year", action="store_true",
                   help="with --fact: allow one 'as of YEAR' qualifier the source sentence lacks")
    a.add_argument("--raw-dir", default="raw", help="where the article cache lives (for --fact checks)")
    a.set_defaults(func=cmd_approve)

    ac = sub.add_parser("assign-categories", parents=[common],
                        help="fill in missing categories from Wikipedia (no Gemini calls)")
    ac.add_argument("--file", action="append", required=True,
                    help="candidates or facts file to update (repeat for several)")
    ac.add_argument("--contact", default=os.environ.get("WIKI_CONTACT"))
    ac.add_argument("--delay", type=float, default=1.0)
    ac.add_argument("--write", action="store_true", help="save changes (default: dry run)")
    ac.set_defaults(func=cmd_assign_categories)

    r = sub.add_parser("reject", parents=[common])
    r.add_argument("ids", nargs="*")
    r.add_argument("--all", action="store_true", help="reject every pending candidate")
    r.set_defaults(func=cmd_reject)

    cs = sub.add_parser("cache-status", parents=[common],
                        help="count cached articles with no successful Gemini run, by category")
    cs.add_argument("--raw-dir", default="raw")
    cs.set_defaults(func=cmd_cache_status)

    br = sub.add_parser("batch-report", parents=[common],
                        help="Gemini success rate by batch prompt size, from raw/api-log.jsonl")
    br.add_argument("--raw-dir", default="raw")
    br.set_defaults(func=cmd_batch_report)

    args = p.parse_args()
    rc = args.func(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()