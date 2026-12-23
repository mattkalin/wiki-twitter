"""Approve and reject candidates: the review step between generate and facts.json.

Moved out of generate_rewrites.py in step 6 of the refactor. Behaviour is unchanged.
Reads and writes candidates.json and facts.json through storage.py, and checks new
fact text with verify.py. No network, no Gemini.

The article text lookup is passed in as find_article, because the article cache
still lives in generate_rewrites.py. Importing it here would create an import cycle.
"""
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path

from categories import check_category
from storage import load_candidates, write_json_atomic
from verify import context_years_for, norm, verify_fact


STATUS_LOG_NAME = "status-log.jsonl"


def _log_changes(review: Path, candidates, before, appended, command: str):
    """Append one JSON line per status change and per fact added to facts.json.

    Written after candidates.json (and facts.json) are saved, so the log only
    records changes that reached disk. Lives next to candidates.json.
    """
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    rows = []
    for c, old in zip(candidates, before):   # index-based, so duplicate ids are still logged
        if c.get("status") != old:
            rows.append({"at": now, "command": command, "id": c["id"],
                         "from": old, "to": c.get("status")})
    for cid in appended:
        rows.append({"at": now, "command": command, "id": cid, "event": "added_to_facts"})
    if not rows:
        return
    path = review.parent / STATUS_LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _set_status_and_maybe_publish(args, approve: bool, find_article):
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
    before = [c.get("status") for c in candidates]
    appended = []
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
            article = find_article(Path(getattr(args, "raw_dir", "raw")), c["title"])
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
        appended.append(cid)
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
    _log_changes(review, candidates, before, appended,
                 "approve" if approve else "reject")


def run_approve(args, find_article):
    _set_status_and_maybe_publish(args, approve=True, find_article=find_article)


def run_reject(args):
    _set_status_and_maybe_publish(args, approve=False, find_article=None)
