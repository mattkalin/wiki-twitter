#!/usr/bin/env python3
"""Cache coverage by Wikipedia category.

One row per Wikipedia category listed in CATEGORY_SOURCES: how many cached articles
belong to it, how many of those have facts (a candidate or an entry in facts.json),
and how many do not. Wikipedia subcategories not listed there are left out.

Category membership comes from raw/categories/ (direct members of each category that
was read). Each article counts toward every listed category it belongs to, so rows
overlap. Listed categories never read show '-'.

Reads raw/, review/candidates.json and facts.json only. No network, no writes."""
import argparse
import json
from pathlib import Path

from category_sources import CATEGORY_SOURCES
from commands import validate_config
from generate_rewrites import read_cache_entries


def category_slug(name: str) -> str:
    # Same slug as the old raw/category-<slug>.json name (read as a fallback for older runs).
    return name.split(":", 1)[-1].replace(" ", "_")


def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def main():
    try:
        validate_config()
    except ValueError as exc:
        raise SystemExit(f"Config error: {exc}")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--raw-dir", default="raw")
    p.add_argument("--review", default="review/candidates.json")
    p.add_argument("--facts", default="facts.json")
    args = p.parse_args()
    raw = Path(args.raw_dir)

    cached = {e["title"] for e in read_cache_entries(raw)}
    candidates = load_json(Path(args.review), [])
    facts = load_json(Path(args.facts), [])
    has_facts = {c["title"] for c in candidates} | {f["title"] for f in facts if f.get("title")}

    # Rows: only the Wikipedia categories listed in CATEGORY_SOURCES.
    names = {n for listed in CATEGORY_SOURCES.values() for n in listed}

    # Wikipedia category name -> direct page titles, from the two places membership is saved:
    #   raw/categories/*.json   written by every category fetch (walks, --category, list filters)
    #   raw/category-<slug>.json older --category runs (list of raw API responses); read as a fallback
    members = {}
    for path in sorted((raw / "categories").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        members.setdefault(data["category"], set()).update(data["pages"])
    for name in names:
        path = raw / f"category-{category_slug(name)}.json"
        if path.exists():
            titles = {m["title"] for page in load_json(path, [])
                      for m in page.get("query", {}).get("categorymembers", [])}
            members.setdefault(name, set()).update(titles)
    rows = []
    for name in sorted(names):
        if name not in members:
            rows.append((name, None, None, None))
            continue
        pages = members[name] & cached
        yes = len(pages & has_facts)
        rows.append((name, len(pages), yes, len(pages) - yes))

    width = max(len(name) for name, *_ in rows)
    print(f"{'category':<{width}}  {'cached':>6}  {'with facts':>10}  {'without':>7}")
    for name, n, yes, no in rows:
        if n is None:
            print(f"{name:<{width}}  {'-':>6}  {'-':>10}  {'-':>7}  (not read)")
        else:
            print(f"{name:<{width}}  {n:>6}  {yes:>10}  {no:>7}")


if __name__ == "__main__":
    main()