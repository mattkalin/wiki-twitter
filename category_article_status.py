#!/usr/bin/env python3
"""Per Wikipedia category: how many member articles have not been run yet.

Buckets for each category. They are disjoint, checked in this order, and sum to the
member total:
  with facts     a title that is a candidate (any status) or is in facts.json
  processed      in raw/processed.json, but not with facts
  not yet run    neither of the above. This is the headline number, sorted by default.

'of which cached' is a subcount of 'not yet run': members in that bucket that have a
cached article file in raw/articles/ (written by a --dry-run or an earlier fetch). A
cached article is still not run, so it is never counted in 'processed' or 'with facts'.
It is a subcount only, so the three buckets above still sum to the member total.

Membership comes from raw/categories/*.json, falling back to raw/category-<slug>.json
for older runs. A category with no membership file is 'not fetched' and gets no counts.
By default only the categories listed in CATEGORY_SOURCES are reported; --all includes
every category that was fetched.

Output: the full report is written to --out (Markdown, every category). The terminal
gets a short highlights section: totals and the top categories by not-yet-run.
--json prints the full data to stdout instead of the highlights.

A failed Gemini batch leaves no titles in the log, so its articles show as 'not yet
run'. Titles are never printed.

Reads raw/ (categories, processed.json, articles/ for the cached count),
review/candidates.json and facts.json. Writes only the --out report file.
Stdlib only, Python 3.7 compatible.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import generate_rewrites as gr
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


def cached_titles(raw: Path, titles: set) -> set:
    """Titles that have a usable cached article file in raw/articles/. Same test the
    dry run uses (gr.load_cached_article), so the report and the dry run agree."""
    return {t for t in titles if gr.load_cached_article(raw, t) is not None}


def load_subcategory_links(raw: Path) -> dict:
    """Category name -> set of its subcategory names, from raw/categories/*.json.
    A subcategory can have several parents; each file only lists its own children."""
    kids = {}
    for path in sorted((raw / "categories").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        kids.setdefault(data["category"], set()).update(data.get("subcategories", []))
    return kids


def subtree(root: str, kids: dict) -> set:
    """The root and every category below it, through the walked subcategory links."""
    seen, todo = {root}, [root]
    while todo:
        for child in kids.get(todo.pop(), ()):
            if child not in seen:
                seen.add(child)
                todo.append(child)
    return seen


def infer_root(events: list) -> list:
    """Root category of a run, inferred from its other log events (same run_id).
    The sampled category (category_sample) is the root of a --category run. If there is
    none, the single depth-0 category_walk is. Anything ambiguous returns []."""
    names = {e["category"] for e in events if e.get("event") == "category_sample" and e.get("category")}
    if not names:
        names = {e["category"] for e in events
                 if e.get("event") == "category_walk" and e.get("depth") == 0 and e.get("category")}
    return sorted(names) if len(names) == 1 else []


def load_dry_runs(log: Path) -> tuple:
    """(dry runs with a root category, count of dry runs with no root even after inference).
    Each dry run is a dict: run_id, ts, roots, titles, selected, inferred (bool).
    Recorded roots (newer logs) are used as they are. Older dry runs get a root inferred from
    the other events with the same run_id, and are marked inferred."""
    runs, unattributed = [], 0
    if not log.exists():
        return runs, unattributed
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_run = {}
    for e in events:
        by_run.setdefault(e.get("run_id"), []).append(e)
    for e in events:
        if e.get("event") != "cache_dry_run":
            continue
        inferred = not e.get("roots")
        roots = e.get("roots") or infer_root(by_run.get(e.get("run_id"), []))
        if not roots:
            unattributed += 1
            continue
        runs.append({"run_id": e.get("run_id"), "ts": e.get("ts"), "roots": roots,
                     "titles": set(e.get("titles", [])), "selected": e.get("selected", 0),
                     "inferred": inferred})
    return runs, unattributed


def dry_run_rows(runs: list, members: dict, kids: dict, cached: set, with_facts: set,
                 processed: set) -> list:
    """One provenance row and one membership row per root named by a dry run.
    Provenance: titles the dry runs for this root selected. Membership: every member in the
    root's walked subtree. Both count 'cached' as a usable article file in raw/articles/."""
    by_root = {}
    for run in runs:
        for root in run["roots"]:
            by_root.setdefault(root, []).append(run)
    rows = []
    for root in sorted(by_root):
        group = by_root[root]
        inferred = any(r["inferred"] for r in group)
        basis = "dry run (provenance, inferred)" if inferred else "dry run (provenance)"
        prov = set().union(*(r["titles"] for r in group))
        prov_cached = prov & cached
        prov_not_run = prov_cached - with_facts - processed
        sub = subtree(root, kids)
        walked = sum(1 for c in sub if c in members)
        mem = set().union(*(members[c] for c in sub if c in members))
        mem_cached = mem & cached
        mem_not_run = mem_cached - with_facts - processed
        rows.append({"root": root, "basis": basis, "runs": len(group),
                     "run_ids": [r["run_id"] for r in group], "articles": len(prov),
                     "cached": len(prov_cached), "cached_not_run": len(prov_not_run),
                     "categories_walked": None, "categories_in_subtree": None})
        rows.append({"root": root, "basis": "subtree (membership)", "runs": None,
                     "run_ids": [], "articles": len(mem), "cached": len(mem_cached),
                     "cached_not_run": len(mem_not_run),
                     "categories_walked": walked, "categories_in_subtree": len(sub)})
    return rows


def build_rows(members: dict, targets: set, with_facts: set, processed: set,
               cached: set = frozenset()) -> list:
    rows = []
    for name in sorted(targets):
        if name not in members:
            rows.append({"category": name, "fetched": False, "members": None,
                         "with_facts": None, "processed_no_facts": None,
                         "not_yet_run": None, "of_which_cached": None,
                         "pct_not_yet_run": None})
            continue
        total, yes, done, rest = bucket(members[name], with_facts, processed)
        not_run = members[name] - with_facts - processed  # same set as the 'not yet run' bucket
        of_cached = len(not_run & cached)
        rows.append({"category": name, "fetched": True, "members": total,
                     "with_facts": yes, "processed_no_facts": done,
                     "not_yet_run": rest, "of_which_cached": of_cached,
                     "pct_not_yet_run": round(100.0 * rest / total, 1) if total else 0.0})
    # Most unprocessed first; ties by name. Unfetched categories go last.
    rows.sort(key=lambda r: (not r["fetched"], -(r["not_yet_run"] or 0), r["category"]))
    return rows


def table_lines(rows: list) -> list:
    width = max(len(r["category"]) for r in rows) if rows else 8
    header = (f"{'category':<{width}}  {'members':>7}  {'with facts':>10}  {'processed':>9}  "
              f"{'not yet run':>11}  {'of which cached':>15}  {'% not run':>9}")
    lines = [header, "-" * len(header)]
    for r in rows:
        if not r["fetched"]:
            lines.append(f"{r['category']:<{width}}  {'-':>7}  {'-':>10}  {'-':>9}  {'-':>11}  {'-':>15}  {'-':>9}  (not fetched)")
        else:
            lines.append(f"{r['category']:<{width}}  {r['members']:>7}  {r['with_facts']:>10}  "
                         f"{r['processed_no_facts']:>9}  {r['not_yet_run']:>11}  {r['of_which_cached']:>15}  "
                         f"{r['pct_not_yet_run']:>8.1f}%")
    return lines


def write_report(path: Path, rows: list, generated: str, dry: list = (), unattributed: int = 0):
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
        "- **of which cached**: subcount of not yet run. Has a downloaded article file in raw/articles/ (from a dry run or a fetch), but has not been run. Not an extra bucket.",
        "",
        "## Totals",
        "",
        f"- Categories reported: {len(rows)} ({len(fetched)} fetched, {len(unfetched)} not fetched)",
        f"- Members: {sum(r['members'] for r in fetched)}",
        f"- Not yet run: {sum(r['not_yet_run'] for r in fetched)}",
        f"- Of which cached: {sum(r['of_which_cached'] for r in fetched)}",
        "",
        "## All categories, most not-yet-run first",
        "",
        "| Category | Members | With facts | Processed | Not yet run | Of which cached | % not run |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in fetched:
        lines.append(f"| {r['category']} | {r['members']} | {r['with_facts']} | "
                     f"{r['processed_no_facts']} | {r['not_yet_run']} | {r['of_which_cached']} | "
                     f"{r['pct_not_yet_run']:.1f}% |")
    lines += dry_run_lines(list(dry), unattributed)
    if unfetched:
        lines += ["", "## Not fetched", ""] + [f"- {name}" for name in unfetched]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def dry_run_lines(dry: list, unattributed: int) -> list:
    """Markdown section: provenance and membership per root named by a dry run."""
    if not dry and not unattributed:
        return []
    out = ["", "## Dry runs by root category", "",
           "Provenance counts the articles the dry runs for that root selected. Membership counts "
           "every member of the root's walked subcategory tree. 'Cached' means a usable article "
           "file in raw/articles/. 'Cached, not yet run' excludes processed and fact articles.", ""]
    if dry:
        out += ["| Root | Basis | Articles | Cached | Cached, not yet run | Categories walked |",
                "|---|---|---:|---:|---:|---:|"]
        for r in dry:
            walked = ("" if r["categories_walked"] is None
                      else f"{r['categories_walked']} of {r['categories_in_subtree']}")
            out.append(f"| {r['root']} | {r['basis']} | {r['articles']} | {r['cached']} | "
                       f"{r['cached_not_run']} | {walked} |")
    out += ["", "'inferred' rows: the dry run recorded no root, so its root was taken from the sampled "
            "category (or the depth-0 walk) logged under the same run_id."]
    if unattributed:
        out += [f"{unattributed} dry run(s) have no root, even after inference, and are not attributed."]
    return out


def highlights_rows(rows: list, top: int) -> list:
    """Top N fetched categories by not-yet-run count, top N by percentage, deduplicated
    and sorted by percentage, highest first (ties: count, then name)."""
    fetched = [r for r in rows if r["fetched"]]
    by_count = sorted(fetched, key=lambda r: (-r["not_yet_run"], r["category"]))[:top]
    by_pct = sorted(fetched, key=lambda r: (-r["pct_not_yet_run"], -r["not_yet_run"], r["category"]))[:top]
    picked = {r["category"]: r for r in by_count + by_pct}
    return sorted(picked.values(),
                  key=lambda r: (-r["pct_not_yet_run"], -r["not_yet_run"], r["category"]))


def cached_rows(rows: list, top: int) -> list:
    """Top N fetched categories by cached articles not yet run (most first; ties: name)."""
    fetched = [r for r in rows if r["fetched"]]
    return sorted(fetched, key=lambda r: (-r["of_which_cached"], r["category"]))[:top]


def dry_highlights(dry: list, unattributed: int) -> list:
    out = []
    if dry:
        out += ["", "Dry runs by root category:"]
        for r in dry:
            if r["basis"].startswith("dry run"):
                tag = " (root inferred from log)" if "inferred" in r["basis"] else ""
                out.append(f"  {r['root']}: dry run(s){tag} {', '.join(r['run_ids'])}: "
                           f"{r['articles']} selected, {r['cached']} cached, "
                           f"{r['cached_not_run']} cached not yet run")
            else:
                out.append(f"    subtree (walked {r['categories_walked']} of "
                           f"{r['categories_in_subtree']} categories): {r['articles']} members, "
                           f"{r['cached']} cached, {r['cached_not_run']} cached not yet run")
    if unattributed:
        out.append(f"  {unattributed} dry run(s) with no root, even after inference, not attributed")
    return out


def highlights(rows: list, top: int, report_path: Path, dry: list = (), unattributed: int = 0) -> list:
    fetched = [r for r in rows if r["fetched"]]
    members = sum(r["members"] for r in fetched)
    not_run = sum(r["not_yet_run"] for r in fetched)
    complete = sum(1 for r in fetched if r["not_yet_run"] == 0)
    unfetched = len(rows) - len(fetched)
    picked = highlights_rows(rows, top)
    out = [
        "Category article status",
        f"  {len(fetched)} categories fetched ({unfetched} not fetched)",
        f"  {not_run} of {members} member articles not yet run ({(100.0 * not_run / members) if members else 0:.1f}%), "
        f"{sum(r['of_which_cached'] for r in fetched)} of those cached",
        f"  {complete} {'category' if complete == 1 else 'categories'} fully processed",
        "",
        f"Highlights: top {top} by not-yet-run count and top {top} by percentage, "
        f"{len(picked)} unique, highest percentage first:",
    ]
    for r in picked:
        out.append(f"  {r['pct_not_yet_run']:>5.1f}%  {r['not_yet_run']:>6} not run  "
                   f"{r['of_which_cached']:>6} cached  {r['category']}")
    out += ["", f"Top {top} by cached articles not yet run (cached, but not successfully run through Gemini):"]
    for r in cached_rows(rows, top):
        out.append(f"  {r['of_which_cached']:>6} cached  {r['not_yet_run']:>6} not run  "
                   f"{r['pct_not_yet_run']:>5.1f}%  {r['category']}")
    out += dry_highlights(list(dry), unattributed)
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
    runs, unattributed = load_dry_runs(raw / "api-log.jsonl")
    # Cached check covers every member of every fetched category (the dry-run section can name
    # roots that are not in the listed targets) plus every dry-run title.
    all_titles = {t for names in members.values() for t in names} | {t for r in runs for t in r["titles"]}
    cached = cached_titles(raw, all_titles)
    rows = build_rows(members, targets, with_facts, processed, cached)
    kids = load_subcategory_links(raw)
    dry = dry_run_rows(runs, members, kids, cached, with_facts, processed)

    if not rows:
        print("No categories matched.")
        return
    out_path = Path(args.out)
    write_report(out_path, rows, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), dry, unattributed)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        print("\n".join(highlights(rows, args.top, out_path, dry, unattributed)))


if __name__ == "__main__":
    main()
