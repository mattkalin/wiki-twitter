"""One-off recovery of a cut-off Gemini reply that was saved to raw/.

No Gemini call and no Wikipedia call. It reads the saved reply, keeps the article objects
that are complete (a partly written object is never used), and checks each fact against the
article text in the local cache with the same verify_fact the normal run uses. Passing facts
go into candidates.json as pending. Only the recovered articles are marked processed; the
rest stay unprocessed for a later run.

Dry run by default. Pass --apply to write. Before writing, the current candidates.json and
processed.json are copied to *.before-recovery.json.

Example (from the repo folder, with the Mac's file names):
  python3 recover_saved_batch.py --response raw/gemini-20261227T203210Z-gemini-3.6-flash-batch0002.txt \\
      --run-id 20261227T203210Z --batch 2 --category "Category:Former monarchies of Europe"
  python3 recover_saved_batch.py ... --apply
"""
import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

import generate_rewrites as gr
from parse_response import salvage_complete_articles
from storage import load_candidates, load_processed, write_json_atomic
from verify import norm, verify_fact


def batch_titles(api_log: Path, run_id: str, batch: int):
    """Titles of the failed batch, from the api-log row written when the reply was rejected."""
    if not api_log.exists():
        return None
    for line in api_log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if (row.get("run_id") == run_id and row.get("batch") == batch
                and row.get("event") == "batch_bad_json"):
            return row.get("titles") or []
    return None


def plan_recovery(complete, titles, raw_dir, fact_category, model, processed, existing_titles, now):
    """Pure-ish planning step: returns (new_candidates, marked_titles, report_lines, counts).
    Reads only the article cache. Writes nothing."""
    by_slug = {gr.slugify(t): t for t in titles}
    new, marked, report = [], [], []
    counts = {"facts_accepted": 0, "facts_rejected": 0}
    for item in complete:
        title = by_slug.get(item.get("id"))
        if title is None:
            report.append(f"skip reply entry {item.get('id')!r}: not in this batch")
            continue
        if title in processed or title in existing_titles:
            report.append(f"skip {title}: already processed or in candidates")
            continue
        text = gr.find_article_text(raw_dir, title)
        if text is None:
            report.append(f"skip {title}: no cached article text in {raw_dir}")
            continue
        accepted, rejected = 0, 0
        for f in (item.get("facts") or [])[:gr.FACTS_PER_ARTICLE]:
            reason = verify_fact(f.get("fact"), f.get("source_sentence"), text)
            if reason:
                rejected += 1
                continue
            accepted += 1
            new.append({
                "id": f"{gr.slugify(title)}-{accepted}",
                "title": title,
                "category": fact_category,
                "url": gr.article_url(title),
                "fact": norm(f["fact"]),
                "source_sentence": norm(f["source_sentence"]),
                "status": "pending",
                "model": model,
                "generated_at": now,
            })
        counts["facts_accepted"] += accepted
        counts["facts_rejected"] += rejected
        marked.append(title)
        report.append(f"{title}: {accepted} fact(s) accepted, {rejected} rejected")
    return new, marked, report, counts


def main(argv=None):
    ap = argparse.ArgumentParser(description="Recover complete articles from a cut-off saved reply. "
                                             "No API calls. Dry run unless --apply.")
    ap.add_argument("--response", required=True, type=Path, help="the saved reply file in raw/")
    ap.add_argument("--run-id", required=True, help="run ID of the run that produced the reply")
    ap.add_argument("--batch", required=True, type=int, help="0-based batch number, as in the log")
    ap.add_argument("--category", required=True, help='Wikipedia category name, e.g. "Category:..."')
    ap.add_argument("--model", default="gemini-3.6-flash", help="model name recorded on candidates")
    ap.add_argument("--raw-dir", default="raw", type=Path)
    ap.add_argument("--review", default="review/candidates.json", type=Path)
    ap.add_argument("--apply", action="store_true", help="write candidates.json and processed.json")
    args = ap.parse_args(argv)

    raw_dir = args.raw_dir
    api_log = raw_dir / gr.API_LOG_NAME
    titles = batch_titles(api_log, args.run_id, args.batch)
    if titles is None:
        print(f"ERROR: no batch_bad_json row for run {args.run_id} batch {args.batch} in {api_log}",
              file=sys.stderr)
        return 1
    if not args.response.exists():
        print(f"ERROR: saved reply not found: {args.response}", file=sys.stderr)
        return 1
    try:
        fact_category = gr.resolve_fact_category(args.category)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    complete = salvage_complete_articles(args.response.read_text(encoding="utf-8"))
    if complete is None:
        print("ERROR: the saved reply does not look like JSON; nothing to recover", file=sys.stderr)
        return 1

    review = load_candidates(args.review)
    processed = load_processed(raw_dir / "processed.json")
    existing_titles = {c.get("title") for c in review}
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    new, marked, report, counts = plan_recovery(complete, titles, raw_dir, fact_category,
                                                args.model, processed, existing_titles, now)

    print(f"Reply holds {len(complete)} complete article(s) out of {len(titles)} in batch {args.batch}.")
    for line in report:
        print(f"  {line}")
    print(f"Would add {len(new)} candidate(s) for {len(marked)} article(s); "
          f"{counts['facts_rejected']} fact(s) rejected by verification.")
    if not args.apply:
        print("Dry run: nothing written. Rerun with --apply to write.")
        return 0

    for path in (args.review, raw_dir / "processed.json"):
        if path.exists():
            shutil.copy2(path, path.with_name(path.stem + ".before-recovery.json"))
    write_json_atomic(args.review, review + new)
    processed.update(marked)
    write_json_atomic(raw_dir / "processed.json", sorted(processed))
    gr.append_jsonl(api_log, {"event": "recovery_applied", "source_run": args.run_id,
                              "batch": args.batch, "titles": marked,
                              "facts_accepted": counts["facts_accepted"],
                              "facts_rejected": counts["facts_rejected"]}, gr.Run.new())
    print(f"Applied: {len(new)} candidate(s) written; {len(marked)} article(s) marked processed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
