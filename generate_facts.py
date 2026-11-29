#!/usr/bin/env python3
"""
Fetch first sentences from English Wikipedia and APPEND them to facts.json.
Facts whose id already exists are skipped.

Sources:
  --source pageviews   Top viewed articles for a completed month (default)
  --source countries   Members of a Wikipedia category (default: UN member states)

Setup:   pip install requests
Usage:
  python3 generate_facts.py --contact you@example.com
  python3 generate_facts.py --contact you@example.com --month 2026-10
  python3 generate_facts.py --contact you@example.com --source countries
  python3 generate_facts.py --contact you@example.com --source countries --replace
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import requests

PAGEVIEWS_URL = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
                 "en.wikipedia/all-access/{y}/{m:02d}/all-days")
MEDIAWIKI_URL = "https://en.wikipedia.org/w/api.php"
ARTICLE_URL = "https://en.wikipedia.org/wiki/{}"
DEFAULT_COUNTRY_CATEGORY = "Category:Member states of the United Nations"

EXCLUDED_TITLES = {"Main_Page", "-"}
NON_ARTICLE_PREFIXES = (
    "Special:", "Wikipedia:", "WP:", "Project:", "Talk:", "User:", "User_talk:",
    "File:", "Image:", "Help:", "Category:", "Portal:", "Template:", "Draft:",
    "Module:", "MediaWiki:", "Book:", "TimedText:",
)
MIN_FACT_CHARS = 30
EXTRACT_BATCH_SIZE = 20  # TextExtracts returns at most 20 extracts per request
PRESETS = {
    "countries": "Category:Member states of the United Nations",
    "us-states": "Category:States of the United States",
    "us-presidents": "Category:Presidents of the United States",
    "english-monarchs": "Category:English monarchs",
    "french-monarchs": "Category:Monarchs of France",
    "spanish-monarchs": "Category:Monarchs of Spain",
    "popes": "Category:Popes",
    "roman-emperors": "Category:Roman emperors",
}


def notify(message: str):
    """On macOS, show a notification and play a sound when a run finishes or stops.
    Does nothing on other systems, and never fails the run."""
    if sys.platform != "darwin":
        return
    safe = message.replace('"', "'")
    try:
        subprocess.run(["osascript", "-e",
                        f'display notification "{safe}" with title "wiki-twitter"'],
                       timeout=5, check=False)
        subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"],
                       timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


class WikiClient:
    def __init__(self, contact: str, delay: float):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = f"FunFactsApp/0.1 ({contact})"
        self.delay = delay
        self._last = 0.0

    def get(self, url, params=None, retries=5):
        for attempt in range(retries):
            wait = self.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            try:
                r = self.session.get(url, params=params, timeout=30)
            except requests.RequestException as exc:
                print(f"  network error ({exc}), retrying...", file=sys.stderr)
                time.sleep(2 ** attempt)
                continue

            if r.status_code == 429 or r.status_code >= 500:
                wait_s = int(r.headers.get("Retry-After", 2 ** attempt))
                print(f"  HTTP {r.status_code}, waiting {wait_s}s...", file=sys.stderr)
                time.sleep(wait_s)
                continue
            r.raise_for_status()

            data = r.json()
            if isinstance(data, dict) and data.get("error", {}).get("code") == "maxlag":
                wait_s = int(r.headers.get("Retry-After", 5))
                print(f"  maxlag, waiting {wait_s}s...", file=sys.stderr)
                time.sleep(wait_s)
                continue
            return data
        raise RuntimeError(f"Giving up on {url} after {retries} attempts")


# ---------- Selection (swap these to change what gets selected) ----------

def fetch_pageviews(client, year, month, raw_dir: Path):
    data = client.get(PAGEVIEWS_URL.format(y=year, m=month))
    (raw_dir / f"pageviews-{year}-{month:02d}.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data["items"][0]["articles"]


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


def fetch_category_titles(client, category, raw_dir: Path):
    """All article titles in a category, following continuation tokens."""
    titles, raw_pages, cont = [], [], {}
    while True:
        params = {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": category,
            "cmtype": "page",
            "cmlimit": 500,
            "maxlag": 5,
            "format": "json",
            "formatversion": 2,
            **cont,
        }
        data = client.get(MEDIAWIKI_URL, params)
        raw_pages.append(data)
        titles += [m["title"] for m in data.get("query", {}).get("categorymembers", [])]
        if "continue" not in data:
            break
        cont = data["continue"]

    slug = category.split(":", 1)[-1].replace(" ", "_")
    (raw_dir / f"category-{slug}.json").write_text(
        json.dumps(raw_pages, indent=2, ensure_ascii=False), encoding="utf-8")
    return list(dict.fromkeys(titles))  # de-duplicate, keep order


# ---------- Fetch and build (shared by all sources) ----------

def fetch_intros(client, titles, raw_dir: Path, tag: str):
    pages = {}
    raw_batches = []
    for i in range(0, len(titles), EXTRACT_BATCH_SIZE):
        batch = titles[i:i + EXTRACT_BATCH_SIZE]
        params = {
            "action": "query",
            "prop": "extracts|pageprops",
            "exintro": 1,
            "explaintext": 1,
            "exsentences": 1,
            "redirects": 1,
            "ppprop": "disambiguation",
            "maxlag": 5,
            "format": "json",
            "formatversion": 2,
            "titles": "|".join(batch),
        }
        data = client.get(MEDIAWIKI_URL, params)
        raw_batches.append(data)
        for page in data.get("query", {}).get("pages", []):
            pages[page["title"]] = page
    (raw_dir / f"extracts-{tag}.json").write_text(
        json.dumps(raw_batches, indent=2, ensure_ascii=False), encoding="utf-8")
    missing_extract = [t for t, p in pages.items()
                if "extract" not in p and not p.get("missing")
                and "disambiguation" not in p.get("pageprops", {})]
    if missing_extract:
        print(f"  warning: {len(missing_extract)} pages returned no extract, "
              f"e.g. {missing_extract[:3]}", file=sys.stderr)
    return pages


def build_entries(pages):
    reasons = Counter()
    entries = []
    for page in pages.values():
        title = page["title"]
        if page.get("missing"):
            reasons["page missing"] += 1
            continue
        if "disambiguation" in page.get("pageprops", {}):
            reasons["disambiguation page"] += 1
            continue
        fact = page.get("extract", "").strip()
        if not fact:
            reasons["no extractable sentence"] += 1
            continue
        if len(fact) < MIN_FACT_CHARS:
            reasons["too short"] += 1
            continue
        slug = title.replace(" ", "_")
        entries.append({
            "id": slug,
            "fact": fact,
            "source_sentence": fact,
            "title": title,
            "url": ARTICLE_URL.format(slug),
        })
    return entries, reasons


def append_facts(path: Path, new_entries, replace: bool):
    existing = []
    if path.exists() and not replace:
        existing = json.loads(path.read_text(encoding="utf-8"))
    seen = {e["id"] for e in existing}
    added = [e for e in new_entries if e["id"] not in seen]
    combined = existing + added

    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(combined, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(path)
    return len(added), len(new_entries) - len(added), len(combined)


def previous_month(today: dt.date):
    first = today.replace(day=1)
    last_prev = first - dt.timedelta(days=1)
    return last_prev.year, last_prev.month


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--contact", default=os.environ.get("WIKI_CONTACT"),
                   help="Contact email for the User-Agent (or set WIKI_CONTACT)")
    p.add_argument("--source", default="pageviews",
                   choices=["pageviews", "category", *PRESETS],
                   help="Where to pull titles from (default: pageviews)")
    p.add_argument("--category", help="With --source category: e.g. 'Category:Lakes of Canada'. "
                                      "Also overrides a preset's category.")
    p.add_argument("--month", help="pageviews only: completed month, YYYY-MM (default: last month)")
    p.add_argument("--count", type=int, default=None,
                   help="pageviews only: articles to take after filtering (default: 100)")
    p.add_argument("--out", default="facts.json", help="Output file (default: facts.json)")
    p.add_argument("--raw-dir", default="raw", help="Where raw API JSON is saved")
    p.add_argument("--delay", type=float, default=1.0,
                   help="Seconds between requests (default: 1.0)")
    p.add_argument("--replace", action="store_true",
                   help="Overwrite facts.json instead of appending")
    args = p.parse_args()

    if not args.contact:
        sys.exit("Provide --contact you@example.com (or set WIKI_CONTACT).")

    is_pageviews = args.source == "pageviews"
    if not is_pageviews and (args.month or args.count):
        sys.exit("--month and --count only apply to --source pageviews.")

    raw_dir = Path(args.raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out)
    client = WikiClient(args.contact, args.delay)
    run = {"source": args.source}

    if is_pageviews:
        today = dt.date.today()
        if args.month:
            year, month = map(int, args.month.split("-"))
        else:
            year, month = previous_month(today)
        if (year, month) >= (today.year, today.month):
            sys.exit(f"{year}-{month:02d} is not a completed month yet.")
        tag = f"{year}-{month:02d}"
        count = args.count or 100
        run["pageviews_month"] = tag

        print(f"[1/4] Fetching pageviews for {tag}...")
        articles = fetch_pageviews(client, year, month, raw_dir)
        print(f"[2/4] Filtering and selecting top {count}...")
        titles, filtered = select_pageviews_titles(articles, count)
        label = f"pageviews {tag}"
    else:
        category = args.category or PRESETS.get(args.source)
        if not category:
            sys.exit("--source category needs --category 'Category:Name'.")
        if not category.startswith("Category:"):
            category = "Category:" + category
        tag = category.split(":", 1)[1].replace(" ", "_")
        run["category"] = category

        print(f"[1/4] Reading {category}...")
        titles = fetch_category_titles(client, category, raw_dir)
        filtered = Counter()
        print(f"[2/4] Found {len(titles)} titles.")
        label = category

    print(f"[3/4] Fetching first sentences for {len(titles)} articles...")
    pages = fetch_intros(client, titles, raw_dir, tag)
    entries, dropped = build_entries(pages)

    print(f"[4/4] Appending to {out_path}")
    added, skipped, total = append_facts(out_path, entries, args.replace)

    run.update({
        "run_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "selected": len(titles),
        "filtered_before_selection": dict(filtered),
        "dropped_after_fetch": dict(dropped),
        "added": added,
        "already_present": skipped,
        "total_in_file": total,
        "mode": "replace" if args.replace else "append",
    })
    with open(raw_dir / "runs.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(run, ensure_ascii=False) + "\n")

    print("\n=== Run summary ===")
    print(f"Source:                 {label}")
    print(f"Articles selected:      {len(titles)}")
    print(f"Filtered out:           {dict(filtered) or 'none'}")
    print(f"Dropped after fetch:    {dict(dropped) or 'none'}")
    print(f"Added:                  {added}")
    print(f"Already in file (skip): {skipped}")
    print(f"Total in {out_path}:    {total}")
    notify(f"Facts run finished: {added} added")


if __name__ == "__main__":
    main()