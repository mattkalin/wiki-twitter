#!/usr/bin/env python3
"""
Build titles-us-cities.txt: the top N US cities by population, resolved to
English Wikipedia article titles. MediaWiki only; no Gemini requests.

Input CSV (you export this from the Census Bureau Vintage 2025 city estimates):
  columns: city,state,population     state = full English name, e.g. Wisconsin
Optional overrides TSV, for names the resolver can't match (you decide them):
  City, State<TAB>Exact Wikipedia title

Usage:
  python3 build_us_cities.py --contact you@example.com --input census-cities.csv
  python3 build_us_cities.py --contact you@example.com --input census-cities.csv --write
"""
import argparse
import csv
import os
import re
import sys
from pathlib import Path

from generate_facts import MEDIAWIKI_URL, WikiClient

BATCH = 50
SUFFIX = re.compile(r"\s+(city|town|village|borough|municipality)$", re.I)


def load_cities(path, top_n):
    """Return [(city, state, population)] for the top_n rows, largest first."""
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            city = SUFFIX.sub("", r["city"].strip())
            rows.append((city, r["state"].strip(), int(r["population"])))
    rows.sort(key=lambda r: -r[2])
    return rows[:top_n]


def load_overrides(path):
    out = {}
    for lineno, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.startswith("#"):
            continue
        key, sep, title = raw.partition("\t")
        if not sep or not title.strip():
            raise ValueError(f"overrides line {lineno}: expected 'City, State<TAB>Title'")
        out[key.strip()] = title.strip()
    return out


def fetch_pages(client, titles):
    """Return (pages by title, redirect map). Redirects and normalizations are followed."""
    pages, redirects = {}, {}
    for i in range(0, len(titles), BATCH):
        params = {
            "action": "query", "titles": "|".join(titles[i:i + BATCH]),
            "prop": "pageprops|categories", "clshow": "!hidden", "cllimit": "max",
            "redirects": 1, "maxlag": 5, "format": "json", "formatversion": 2,
        }
        q = client.get(MEDIAWIKI_URL, params).get("query", {})
        for r in q.get("redirects", []) + q.get("normalized", []):
            redirects[r["from"]] = r["to"]
        for p in q.get("pages", []):
            pages[p["title"]] = p
    return pages, redirects


def _page(requested, pages, redirects):
    """The page a requested title lands on, or None."""
    p = pages.get(redirects.get(requested, requested))
    return None if p is None or p.get("missing") else p


def pick_title(city, state, pages, redirects):
    """Return (title, None) on success or (None, reason). Never guesses."""
    p = _page(f"{city}, {state}", pages, redirects)
    if p and "disambiguation" not in p.get("pageprops", {}):
        return p["title"], None

    p = _page(city, pages, redirects)
    if p is None:
        return None, "no article"
    if "disambiguation" in p.get("pageprops", {}):
        return None, "bare name is a disambiguation page"
    cats = {c["title"] for c in p.get("categories", [])}
    if f"Category:Cities in {state}" in cats:
        return p["title"], None
    return None, f"bare name is not in Category:Cities in {state}"


def pick_override(title, pages, redirects):
    p = _page(title, pages, redirects)
    if p is None:
        return None, f"override title {title!r} does not exist"
    return p["title"], None


def resolve_all(client, cities, overrides):
    """Return (resolved, unresolved). resolved rows: (rank, city, state, pop, title)."""
    wanted = set()
    for city, state, _ in cities:
        wanted.add(f"{city}, {state}")
        wanted.add(city)
        if f"{city}, {state}" in overrides:
            wanted.add(overrides[f"{city}, {state}"])
    pages, redirects = fetch_pages(client, sorted(wanted))

    resolved, unresolved, seen = [], [], {}
    for rank, (city, state, pop) in enumerate(cities, 1):
        key = f"{city}, {state}"
        if key in overrides:
            title, reason = pick_override(overrides[key], pages, redirects)
        else:
            title, reason = pick_title(city, state, pages, redirects)
        if title and title in seen:
            title, reason = None, f"same article as rank {seen[title]}"
        if title:
            seen[title] = rank
            resolved.append((rank, city, state, pop, title))
        else:
            unresolved.append((rank, key, reason))
    return resolved, unresolved


def format_lines(resolved):
    return "".join(f"{title}\tus-cities\n" for *_, title in resolved)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--contact", default=os.environ.get("WIKI_CONTACT"))
    p.add_argument("--input", required=True, help="Census-derived CSV: city,state,population")
    p.add_argument("--overrides", help="optional TSV of hand-chosen titles")
    p.add_argument("--top", type=int, default=150)
    p.add_argument("--out", default="titles-us-cities.txt")
    p.add_argument("--delay", type=float, default=1.0)
    p.add_argument("--write", action="store_true", help="write the file (default: dry run)")
    args = p.parse_args()

    if not args.contact:
        sys.exit("Provide --contact you@example.com (or set WIKI_CONTACT).")

    cities = load_cities(args.input, args.top)
    overrides = load_overrides(args.overrides) if args.overrides else {}
    client = WikiClient(args.contact, args.delay)
    resolved, unresolved = resolve_all(client, cities, overrides)

    for rank, city, state, pop, title in resolved:
        print(f"{rank:>3}  {title}  ({pop:,})")
    if unresolved:
        print("\nUNRESOLVED (nothing written):", file=sys.stderr)
        for rank, key, reason in unresolved:
            print(f"  {rank:>3}  {key}: {reason}", file=sys.stderr)
        sys.exit(1)

    if not args.write:
        print(f"\nDry run: {len(resolved)} titles resolved. Re-run with --write to save {args.out}.")
        return
    Path(args.out).write_text(format_lines(resolved), encoding="utf-8")
    print(f"\nWrote {len(resolved)} titles to {args.out}.")


if __name__ == "__main__":
    main()