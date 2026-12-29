"""Command implementations for generate_rewrites.py.

Each cmd_* function is the body of one subcommand. cli.py parses arguments and dispatches
to these. Functions here call generate_rewrites helpers through the `gr` module at call
time, so tests that patch gr.<name> still intercept those calls.
"""
import datetime as dt
import json
import math
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import requests

from categories import check_run_category, check_slug_keys
from gemini import GeminiGaveUp, batch_chars_of, make_batches
from list_sources import LISTS, check_lists
from notify import notify
from parse_response import (TruncatedResponseError, batch_marking,
                            parse_articles_response)
from review import run_approve, run_reject
from storage import known_titles, load_candidates, load_processed
from verify import verify_fact
from wiki_client import WikiClient

import generate_rewrites as gr

def cache_dry_run(args, client, raw_dir, selected, run):
    """Dry run for --list and category runs: download and cache the selected articles.
    No Gemini calls. Writes only to raw/ (articles, categories, lists, skips, api-log).
    processed.json, candidates.json, facts.json and review/ are never touched."""
    titles = list(selected)
    before = {t for t in titles if gr.load_cached_article(raw_dir, t) is not None}
    print(f"Dry run: caching {len(titles)} articles ({len(before)} already cached).", flush=True)
    t0 = time.perf_counter()
    gr.fetch_bodies(client, titles, raw_dir, selected,
                    use_cache=not getattr(args, "refetch", False), run=run)
    elapsed = time.perf_counter() - t0
    after = {t for t in titles if gr.load_cached_article(raw_dir, t) is not None}
    fetched = len(after - before)
    not_cached = len(titles) - len(after)
    # Provenance: which root category this dry run was for, so the report can say
    # "N cached under Germany". Only --category runs carry a root; a --list run has none.
    roots = [args.category] if getattr(args, "category", None) and not getattr(args, "titles", None) else []
    gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
        "event": "cache_dry_run", "selected": len(titles), "already_cached": len(before),
        "fetched": fetched, "not_cached": not_cached, "seconds": round(elapsed, 1),
        "titles": titles, "roots": roots,
        "subcategories": bool(getattr(args, "subcategories", False)),
        "depth": getattr(args, "depth", None),
        "fact_category": getattr(args, "fact_category", None)}, run)
    print(f"Dry run: {len(titles)} articles selected. {len(before)} already cached, "
          f"{fetched} fetched, {not_cached} not cached (missing, disambiguation or no text). "
          f"{elapsed:.1f} s.")
    print("No Gemini calls. processed.json, candidates.json, facts.json and review/ untouched.")
    return 0


RETRY_MIN_ARTICLES = 12  # unanswered articles left over before a standalone Gemini retry is sent
SMALL_BATCH_MAX = 5     # a last planned batch of this many articles or fewer is not sent


def _last_unsent_planned(queue, next_idx):
    """Index of the last planned batch (not a standalone retry) not sent yet, or None."""
    for k in range(len(queue) - 1, next_idx - 1, -1):
        if queue[k][1] is None:
            return k
    return None


def _merge_into_last_batch(queue, next_idx, left, max_articles, max_chars):
    """Add unanswered articles, in order, to the last unsent planned batch while they fit under the
    same limits make_batches uses. Stops at the first article that does not fit.
    Returns (target index or None, merged articles, rest)."""
    k = _last_unsent_planned(queue, next_idx)
    if k is None:
        return None, [], list(left)
    batch, origin, has_retry = queue[k]
    total = sum(batch_chars_of(a) for a in batch)
    merged = []
    for art in left:
        size = batch_chars_of(art)
        if len(batch) >= max_articles or total + size > max_chars:
            break
        batch.append(art)
        total += size
        merged.append(art)
    if merged:
        queue[k] = (batch, origin, True)  # now holds retried articles: a cut-off defers, never requeues
        return k, merged, list(left[len(merged):])
    return None, [], list(left)


def _place_unfinished(queue, next_idx, batch_no, left, args, stats, raw_dir, run):
    """Unanswered articles from a first cut-off. Add them to the last unsent planned batch if they
    fit; send what is left as one standalone retry only if there are enough of them; otherwise
    defer them to the next run. Deferred articles are never marked processed."""
    target, merged, rest = _merge_into_last_batch(
        queue, next_idx, left, args.batch_size, args.batch_chars)
    if merged:
        stats["articles_merged"] += len(merged)
        gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
            "event": "batch_merged", "batch": batch_no, "into_batch": target,
            "titles": [a["title"] for a in merged]}, run)
        print(f"  {len(merged)} unfinished article(s) added to planned batch {target + 1}", flush=True)
    if not rest:
        return
    if len(rest) >= RETRY_MIN_ARTICLES:
        queue.append((rest, batch_no, True))
        stats["articles_requeued"] += len(rest)
        gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
            "event": "batch_requeued", "batch": batch_no,
            "titles": [a["title"] for a in rest]}, run)
        print(f"  {len(rest)} unfinished article(s) queued for one retry at the end of this run",
              flush=True)
    else:
        reason = ("no later batch" if _last_unsent_planned(queue, next_idx) is None
                  else f"below retry minimum of {RETRY_MIN_ARTICLES}")
        stats["articles_left_unprocessed"] += len(rest)
        gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
            "event": "batch_deferred", "batch": batch_no, "reason": reason,
            "titles": [a["title"] for a in rest]}, run)
        print(f"  {len(rest)} unfinished article(s) deferred to next run ({reason})", flush=True)


def cmd_generate(args, notifier=None):
    if notifier is None:
        notifier = notify  # real sound unless a caller (a test) passes its own
    run = gr.Run.new()
    list_title = getattr(args, "list", None)
    dry_run = getattr(args, "dry_run", False)
    # --dry-run works for --list runs and category runs (it prints the sample). Not for --titles
    # or --pageviews-month.
    if dry_run and not (list_title or args.category or not (args.titles or args.pageviews_month)):
        sys.exit("--dry-run applies to --list and --category runs only.")
    # Resolve the category before the Gemini key check, so a bad --category fails fast.
    if args.category and not args.titles:
        try:
            args.category = gr.normalize_category_input(args.category)
            args.fact_category = gr.resolve_fact_category(args.category, args.fact_category)
        except ValueError as exc:
            sys.exit(f"--category: {exc}")
    if list_title:
        try:
            args.fact_category = gr.resolve_list_category(list_title, args.fact_category)
        except ValueError as exc:
            sys.exit(f"--list: {exc}")
    api_key = gr.load_api_key()
    if not api_key and not dry_run:
        sys.exit("No Gemini key found. Set GEMINI_API_KEY or create "
                 f"{gr.DEFAULT_KEY_FILE} (see README).")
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
            gr.check_category(args.fact_category)
        except ValueError as exc:
            sys.exit(f"--fact-category: {exc}")
    # New-category gate: every fact category this run will use must be known or confirmed.
    run_cats = set()
    if args.fact_category:
        run_cats.add(args.fact_category)
    if args.titles:
        try:
            run_cats |= {c for _t, c in gr.parse_titles_file(
                Path(args.titles).read_text(encoding="utf-8"), args.fact_category)}
        except (ValueError, OSError) as exc:
            sys.exit(f"--titles: {exc}")
    new_cats = []
    for cat in sorted(run_cats):
        try:
            if check_run_category(cat, confirmed=getattr(args, "new_category", False)):
                new_cats.append(cat)
        except ValueError as exc:
            sys.exit(f"fact category: {exc}")
    for cat in new_cats:
        print(f"NEW category {cat!r}: not in categories.py. Candidates and facts will carry it; "
              "categories.py is not changed.")

    client = WikiClient(args.contact, args.delay)
    known = known_titles(raw_dir, review, facts_path)
    try:
        selected = gr.pick_titles(args, client, raw_dir, known, run=run)
    except ValueError as exc:
        sys.exit(f"Could not select titles: {exc}")
    if list_title:
        gr.print_list_report(args.list_report)
        if dry_run:
            return cache_dry_run(args, client, raw_dir, selected, run)
    if dry_run:
        return cache_dry_run(args, client, raw_dir, selected, run)
    gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
        "event": "run_start", "argv": sys.argv[1:], "selected": len(selected),
        "model": args.model, "fallback_model": args.fallback_model or None,
        "batch_size": args.batch_size, "batch_chars": args.batch_chars, "delay": args.delay,
        "llm_delay": args.llm_delay}, run)

    candidates = load_candidates(review)
    processed = load_processed(processed_path)
    done = processed | {c["title"] for c in candidates}
    todo = [t for t in selected if t not in done]
    print(f"Selected {len(selected)} titles, {len(todo)} not yet processed.")
    if not todo:
        notifier("Nothing new to generate")
        return 0

    print(f"Fetching article text: {len(todo)} Wikipedia requests (one per title)...", flush=True)
    bodies, skips = gr.fetch_bodies(client, todo, raw_dir, selected,
                                 use_cache=not getattr(args, "refetch", False), run=run)
    print(f"Fetched: {len(bodies)} articles with text, {len(skips)} skipped.", flush=True)
    stats = Counter()
    for title, reason in skips:
        stats[f"skip:{reason}"] += 1
        gr.append_jsonl(skips_path, {"title": title, "reason": reason}, run)
        if reason in gr.PERMANENT_SKIPS:
            processed.add(title)
    gr.write_json_atomic(processed_path, sorted(processed))

    articles = list(bodies.values())
    session = requests.Session()
    run_t0 = time.perf_counter()
    batches = make_batches(articles, args.batch_size, args.batch_chars)
    n_batches = len(batches)
    try:
        # Queue of (articles, origin, has_retry). origin is None for a planned batch, or the planned
        # batch number for a standalone retry of unfinished articles. has_retry is True for any item
        # that holds retried articles (a standalone retry, or a planned batch with merged articles):
        # if it is cut off, its unanswered articles are deferred, never queued again.
        queue = [(b, None, False) for b in batches]
        idx = 0
        while idx < len(queue):
            batch, origin, has_retry = queue[idx]
            batch_no = idx
            idx += 1
            if (origin is None and batch_no == n_batches - 1 and batch_no > 0
                    and len(batch) <= SMALL_BATCH_MAX):
                # The last planned batch is too small to be worth a Gemini request. Checked when it
                # comes due, so articles merged into it count. Left unprocessed for a later run.
                stats["articles_skipped_small"] += len(batch)
                gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
                    "event": "batch_skipped_small", "batch": batch_no,
                    "titles": [a["title"] for a in batch]}, run)
                print(f"  last batch has {len(batch)} article(s), at most {SMALL_BATCH_MAX}: "
                      f"skipped, left unprocessed", flush=True)
                continue
            prompt = gr.build_prompt(batch)
            if batch_no:
                print(f"  pausing {args.llm_delay:g}s to stay under the Gemini rate limit", flush=True)
                time.sleep(args.llm_delay)  # stay under free-tier RPM
            label = (f"Gemini retry of batch {origin + 1} (unfinished articles)" if origin is not None
                     else f"Gemini batch {batch_no + 1}/{n_batches}")
            print(f"{label}: {len(batch)} articles "
                  f"({len(prompt):,} prompt chars)", flush=True)
            t0 = time.perf_counter()
            text, model_used = gr.call_gemini_with_fallback(
                session, args.model, args.fallback_model, api_key, prompt,
                raw_dir, batch_no, run=run)
            if model_used != args.model:
                print(f"  (batch {batch_no + 1} used fallback model {model_used})", flush=True)
            elapsed = time.perf_counter() - t0
            print(f"  batch {batch_no + 1} took {elapsed:.1f}s", flush=True)
            truncated = False
            try:
                results, shape_note = parse_articles_response(text)
            except TruncatedResponseError as exc:
                truncated = True
                results, shape_note = exc.articles, ""
                print(f"  reply cut off: {len(results)} of {len(batch)} articles recovered", flush=True)
                gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
                    "event": "batch_truncated", "batch": batch_no,
                    "batch_articles": len(batch), "recovered": len(results),
                    "titles": [a["title"] for a in batch], "error": str(exc),
                    "output_chars": len(text)}, run)
                stats["batches_truncated"] += 1
            except ValueError as exc:
                print(f"  bad JSON from model ({exc}); batch skipped, not marked processed",
                      file=sys.stderr)
                gr.append_jsonl(rejects_path, {"batch": batch_no, "reason": f"bad JSON: {exc}"}, run)
                gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
                    "event": "batch_bad_json", "batch": batch_no,
                    "titles": [a["title"] for a in batch], "error": str(exc),
                    "output_head": text[:300]}, run)
                stats["batches_failed"] += 1
                continue

            if shape_note:
                print(f"  note: model response {shape_note}; parsed anyway", flush=True)
                gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {"event": "batch_shape_note",
                    "batch": batch_no, "note": shape_note}, run)

            by_id = {gr.slugify(a["title"]): a for a in batch}
            for item in results:
                art = by_id.get(item.get("id"))
                if art is None:
                    continue
                facts = (item.get("facts") or [])[:gr.FACTS_PER_ARTICLE]
                if not facts:
                    gr.append_jsonl(skips_path, {"title": art["title"],
                                              "reason": f"model: {item.get('skipped_reason')}"}, run)
                    stats["articles_no_facts"] += 1
                accepted = 0
                for f in facts:
                    reason = verify_fact(f.get("fact"), f.get("source_sentence"), art["text"])
                    if reason:
                        stats["facts_rejected"] += 1
                        gr.append_jsonl(rejects_path, {"title": art["title"], "fact": f.get("fact"),
                                                    "reason": reason}, run)
                        continue
                    accepted += 1
                    candidates.append({
                        "id": f"{gr.slugify(art['title'])}-{accepted}",
                        "title": art["title"],
                        "category": art["category"],
                        "url": gr.article_url(art["title"]),
                        "fact": gr.norm(f["fact"]),
                        "source_sentence": gr.norm(f["source_sentence"]),
                        "status": "pending",
                        "model": model_used,
                        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    })
                    stats["facts_accepted"] += 1

            responded = {by_id[r["id"]]["title"] for r in results if r.get("id") in by_id}
            gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
                "event": "batch_done", "batch": batch_no, "elapsed_s": round(elapsed, 2),
                "titles": [a["title"] for a in batch],
                "titles_with_response": sorted(responded),
                "facts_accepted_so_far": stats["facts_accepted"],
                "facts_rejected_so_far": stats["facts_rejected"]}, run)
            mark, unfinished = batch_marking([a["title"] for a in batch], responded, truncated)
            marked = set(mark)
            unfinished_set = set(unfinished)
            for art in batch:
                if art["title"] not in marked:
                    continue  # unfinished: left unprocessed on purpose
                if art["title"] not in responded:
                    gr.append_jsonl(skips_path, {"title": art["title"],
                                              "reason": "no entry in model response"}, run)
                processed.add(art["title"])
                processed.update(art.get("requested", []))
            stats["articles_processed"] += len(mark)
            if unfinished_set:
                left = [a for a in batch if a["title"] in unfinished_set]
                if has_retry:
                    # This batch already holds retried articles: no further retries. Leave them
                    # unprocessed for a later run.
                    stats["articles_left_unprocessed"] += len(left)
                    gr.append_jsonl(raw_dir / gr.API_LOG_NAME, {
                        "event": "batch_unfinished", "batch": batch_no, "origin": origin,
                        "titles": [a["title"] for a in left]}, run)
                    print(f"  {len(left)} article(s) still unfinished after retry; left unprocessed",
                          flush=True)
                else:
                    _place_unfinished(queue, idx, batch_no, left, args, stats, raw_dir, run)
            gr.write_json_atomic(review, candidates)
            gr.write_json_atomic(processed_path, sorted(processed))
    except GeminiGaveUp as exc:
        gr.write_json_atomic(review, candidates)
        gr.write_json_atomic(processed_path, sorted(processed))
        print(f"\nStopped: {exc}\nProgress saved. Rerun later to resume.", file=sys.stderr)
        _print_stats(stats, time.perf_counter() - run_t0)
        notifier(f"Generate stopped: {stats.get('facts_accepted', 0)} facts so far. Rerun to resume")
        return 2

    _print_stats(stats, time.perf_counter() - run_t0)
    pending = sum(c['status'] == 'pending' for c in candidates)
    print(f"Review file: {review} ({pending} pending)")
    notifier(f"Generate finished: {stats.get('facts_accepted', 0)} facts, {pending} pending review")
    return 0


def _print_stats(stats, run_seconds=None):
    print("Summary:")
    for k in sorted(k for k in stats if k.startswith("skip:")):
        print(f"  {k}: {stats[k]}")
    if run_seconds is not None:
        print(f"  total_gemini_and_processing_seconds: {run_seconds:.1f}")
    for k in ("articles_processed", "articles_no_facts", "facts_accepted",
              "facts_rejected", "batches_failed", "batches_truncated",
              "articles_merged", "articles_requeued", "articles_left_unprocessed",
              "articles_skipped_small"):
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
    cats = gr.fetch_direct_categories(client, needing)
    matches = {t: gr.match_categories(cats.get(t, set())) for t in needing}

    counts, ambiguous, unmatched = Counter(), [], []
    for t, slugs in matches.items():
        if len(slugs) == 1:
            counts[slugs[0]] += 1
        elif len(slugs) > 1:
            ambiguous.append((t, slugs))
        else:
            unmatched.append(t)

    def banned(text):
        return any(pat.search(text or "") for pat in gr.BANNED_PATTERNS)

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
        gr.write_json_atomic(p, items)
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


def cmd_approve(args):
    return run_approve(args, gr.find_article_text)


def cmd_cache_status(args):
    """Cached article bodies that have never been through a successful Gemini batch,
    counted by fact category."""
    raw_dir = Path(args.raw_dir)
    processed = load_processed(raw_dir / "processed.json")
    entries = gr.read_cache_entries(raw_dir)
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


def _pearson(xs, ys):
    """Pearson r for two equal-length series, or None when either has no variation.

    Written by hand so it runs on Python 3.7+ (the stdlib correlation function needs 3.10).
    """
    if len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy)


def cmd_batch_report(args):
    """Gemini batch outcomes by prompt size, from raw/api-log.jsonl. Reads the log only."""
    log_path = Path(args.raw_dir) / gr.API_LOG_NAME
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
        lo = (prompt_chars // gr.SIZE_BIN) * gr.SIZE_BIN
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
        label = f"{lo // 1000}k-{(lo + gr.SIZE_BIN) // 1000}k"
        fail = f"{100 * r['failed'] / r['attempts']:.0f}%" if r["attempts"] else "-"
        resp = f"{100 * statistics.mean(r['rates']):.0f}%" if r["rates"] else "-"
        print(f"{label:<13}{r['batches']:>8}{r['done']:>6}{r['bad_json']:>10}{r['no_result']:>11}"
              f"{r['attempts']:>10}{r['failed']:>8}{fail:>8}{resp:>10}")
    print("response = share of a batch's articles that got an entry back, averaged over done batches.")

    def corr(xs, ys, label):
        if len(xs) < 30:
            print(f"{label}: n={len(xs)}, too few for a useful estimate (aim for 30+)")
            return
        r = _pearson(xs, ys)
        if r is None:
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
    return run_reject(args)


def validate_config():
    """Check the list and category tables. Raises ValueError naming the bad entry.

    These checks used to run when list_sources.py and category_sources.py were imported.
    main() calls this before any command runs, so a bad table still fails before any
    network or Gemini call."""
    check_lists(LISTS)
    check_slug_keys(gr.CATEGORY_SOURCES, "CATEGORY_SOURCES")
