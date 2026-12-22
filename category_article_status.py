#!/usr/bin/env python3
"""Per Wikipedia category: how many member articles have not been run yet.

Buckets for each category. They are disjoint, checked in this order, and sum to the
member total:
  with facts     a title that is a candidate (any status) or is in facts.json
  processed      in raw/processed.json, but not with facts
  not yet run    neither of the above. This is the headline number, sorted by default.

Membership comes from raw/categories/*.json, falling back to raw/category-<slug>.json
for older runs. A category with no membership file is 'not fetched' and gets no counts.
By default only the categories listed in CATEGORY_SOURCES are reported; --all includes
every category that was fetched.

Output: the full report is written to --out (Markdown, every category). The terminal
gets a short highlights section: totals and the top categories by not-yet-run.
--json prints the full data to stdout instead of the highlights.

A failed Gemini batch leaves no titles in the log, so its articles show as 'not yet
run'. Titles are never printed.

Reads raw/, review/candidates.json and facts.json. Writes only the --out report file.
Stdlib only, Python 3.7 compatible.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from category_sources import CATEGORY_SOURCES
from storage import load_candidates, load_processed


def category_slug(name: str) -> str:
    # Same slug as the old raw/category-<slug>.json name.
    return name.split(":", 1)[-1].replace(" ", "_")


def load_members(raw: Path, wanted: set) -> dict:
    """Wikipedia category name -> set of direct member titles."""
    members = {}
    for path in sorted((raw / "categories").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        members.setdefault(data["category"], set()).update(data["pages"])
    # Older --category runs saved raw API responses instead; read them as a fallback.
    for name in wanted:
        path = raw / f"category-{category_slug(name)}.json"
        if not path.exists():
            continue
        pages = json.loads(path.read_text(encoding="utf-8"))
        titles = {m["title"] for page in pages
                  for m in page.get("query", {}).get("categorymembers", [])}
        members.setdefault(name, set()).update(titles)
    return members


def load_facts_titles(path: Path) -> set:
    if not path.exists():
        return set()
    return {f["title"] for f in json.loads(path.read_text(encoding="utf-8")) if f.get("title")}


def bucket(members: set, with_facts: set, processed: set):
    """Return (total, with_facts, processed_no_facts, not_yet_run). The parts sum to total."""
    yes = members & with_facts
    done = (members & processed) - yes
    rest = members - yes - done
    return len(members), len(yes), len(done), len(rest)


def build_rows(members: dict, targets: set, with_facts: set, processed: set) -> list:
    rows = []
    for name in sorted(targets):
        if name not in members:
            rows.append({"category": name, "fetched": False, "members": None,
                         "with_facts": None, "processed_no_facts": None,
                         "not_yet_run": None, "pct_not_yet_run": None})
            continue
        total, yes, done, rest = bucket(members[name], with_facts, processed)
        rows.append({"category": name, "fetched": True, "members": total,
                     "with_facts": yes, "processed_no_facts": done,
                     "not_yet_run": rest,
                     "pct_not_yet_run": round(100.0 * rest / total, 1) if total else 0.0})
    # Most unprocessed first; ties by name. Unfetched categories go last.
    rows.sort(key=lambda r: (not r["fetched"], -(r["not_yet_run"] or 0), r["category"]))
    return rows


def table_lines(rows: list) -> list:
    width = max(len(r["category"]) for r in rows) if rows else 8
    header = f"{'category':<{width}}  {'members':>7}  {'with facts':>10}  {'processed':>9}  {'not yet run':>11}  {'% not run':>9}"
    lines = [header, "-" * len(header)]
    for r in rows:
        if not r["fetched"]:
            lines.append(f"{r['category']:<{width}}  {'-':>7}  {'-':>10}  {'-':>9}  {'-':>11}  {'-':>9}  (not fetched)")
        else:
            lines.append(f"{r['category']:<{width}}  {r['members']:>7}  {r['with_facts']:>10}  "
                         f"{r['processed_no_facts']:>9}  {r['not_yet_run']:>11}  {r['pct_not_yet_run']:>8.1f}%")
    return lines


def write_report(path: Path, rows: list, generated: str):
    fetched = [r for r in rows if r["fetched"]]
    unfetched = [r["category"] for r in rows if not r["fetched"]]
    lines = [
        "# Category article status",
        "",
        f"Generated {generated} (UTC).",
        "",
        "Buckets per category, disjoint and summing to members:",
        "",
        "- **with facts**: a candidate (any status) or an entry in facts.json",
        "- **processed**: in processed.json with no facts",
        "- **not yet run**: neither. Includes articles from failed Gemini batches, which the log cannot identify.",
        "",
        "## Totals",
        "",
        f"- Categories reported: {len(rows)} ({len(fetched)} fetched, {len(unfetched)} not fetched)",
        f"- Members: {sum(r['members'] for r in fetched)}",
        f"- Not yet run: {sum(r['not_yet_run'] for r in fetched)}",
        "",
        "## All categories, most not-yet-run first",
        "",
        "| Category | Members | With facts | Processed | Not yet run | % not run |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in fetched:
        lines.append(f"| {r['category']} | {r['members']} | {r['with_facts']} | "
                     f"{r['processed_no_facts']} | {r['not_yet_run']} | {r['pct_not_yet_run']:.1f}% |")
    if unfetched:
        lines += ["", "## Not fetched", ""] + [f"- {name}" for name in unfetched]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def highlights_rows(rows: list, top: int) -> list:
    """Top N fetched categories by not-yet-run count, top N by percentage, deduplicated
    and sorted by percentage, highest first (ties: count, then name)."""
    fetched = [r for r in rows if r["fetched"]]
    by_count = sorted(fetched, key=lambda r: (-r["not_yet_run"], r["category"]))[:top]
    by_pct = sorted(fetched, key=lambda r: (-r["pct_not_yet_run"], -r["not_yet_run"], r["category"]))[:top]
    picked = {r["category"]: r for r in by_count + by_pct}
    return sorted(picked.values(),
                  key=lambda r: (-r["pct_not_yet_run"], -r["not_yet_run"], r["category"]))


def highlights(rows: list, top: int, report_path: Path) -> list:
    fetched = [r for r in rows if r["fetched"]]
    members = sum(r["members"] for r in fetched)
    not_run = sum(r["not_yet_run"] for r in fetched)
    complete = sum(1 for r in fetched if r["not_yet_run"] == 0)
    unfetched = len(rows) - len(fetched)
    picked = highlights_rows(rows, top)
    out = [
        "Category article status",
        f"  {len(fetched)} categories fetched ({unfetched} not fetched)",
        f"  {not_run} of {members} member articles not yet run ({(100.0 * not_run / members) if members else 0:.1f}%)",
        f"  {complete} {'category' if complete == 1 else 'categories'} fully processed",
        "",
        f"Highlights: top {top} by not-yet-run count and top {top} by percentage, "
        f"{len(picked)} unique, highest percentage first:",
    ]
    for r in picked:
        out.append(f"  {r['pct_not_yet_run']:>5.1f}%  {r['not_yet_run']:>6} not run  {r['category']}")
    out += ["", f"Full report: {report_path}"]
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--raw-dir", default="raw")
    p.add_argument("--review", default="review/candidates.json")
    p.add_argument("--facts", default="facts.json")
    p.add_argument("--out", default="reports/category_article_status.md",
                   help="where to write the full Markdown report (default: %(default)s)")
    p.add_argument("--top", type=int, default=5, help="per list in the highlights: top N by not-yet-run count and top N by percentage (default: %(default)s)")
    p.add_argument("--category", help="only categories whose name contains this text (case-insensitive)")
    p.add_argument("--all", action="store_true", help="include every fetched category, not only the listed ones")
    p.add_argument("--json", action="store_true", help="print the full data as JSON to stdout instead of the highlights")
    args = p.parse_args()

    raw = Path(args.raw_dir)
    listed = {n for group in CATEGORY_SOURCES.values() for n in group}
    members = load_members(raw, listed)
    targets = set(members) if args.all else listed
    if args.category:
        needle = args.category.lower()
        targets = {n for n in targets if needle in n.lower()}

    with_facts = {c["title"] for c in load_candidates(Path(args.review))} | load_facts_titles(Path(args.facts))
    processed = load_processed(raw / "processed.json")
    rows = build_rows(members, targets, with_facts, processed)

    if not rows:
        print("No categories matched.")
        return
    out_path = Path(args.out)
    write_report(out_path, rows, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        print("\n".join(highlights(rows, args.top, out_path)))


if __name__ == "__main__":
    main()
