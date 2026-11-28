#!/usr/bin/env python3
"""
Turn Wikipedia article body text into standalone fun facts with the Gemini API.

Candidates go to review/candidates.json with status "pending". Nothing reaches
facts.json until you run `approve` on specific candidate ids.

Setup:
  pip install requests
  export GEMINI_API_KEY=...            # never commit this
  export WIKI_CONTACT=you@example.com  # or pass --contact

Usage:
  python3 generate_rewrites.py generate --titles titles.txt
  python3 generate_rewrites.py generate --category "Category:Lakes of Canada" --limit 10
  python3 generate_rewrites.py generate --pageviews-month 2026-10 --limit 10
  python3 generate_rewrites.py list
  python3 generate_rewrites.py approve wikipedia-franklin-1 wikipedia-franklin-2
  python3 generate_rewrites.py reject  wikipedia-franklin-3

Re-running `generate` is safe: titles already processed are skipped.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

import requests

from generate_facts import (ARTICLE_URL, MEDIAWIKI_URL, WikiClient,
                            fetch_category_titles, fetch_pageviews,
                            select_pageviews_titles)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Model name is a default, not a verified free-tier choice. Check Google's current
# model list and free-tier RPM/RPD limits before a real run, and override with --model.
DEFAULT_MODEL = "gemini-3.8-flash"
GEMINI_TIMEOUT = 300  # seconds per request; a batch of 10 can be slow

ARTICLES_PER_REQUEST = 10
EXTRACT_CHARS = 6000
FACTS_PER_ARTICLE = 3
MIN_FACT_CHARS = 30
MAX_FACT_CHARS = 300
EXTRACT_LIMIT = 20  # TextExtracts max titles per request
# Skip reasons that will not change on a retry. Anything else (e.g. "no extract")
# is left unprocessed so a later run can try it again.
PERMANENT_SKIPS = {"page missing", "disambiguation page"}

PRONOUN_START = re.compile(r"^(He|She|It|They|This|These)\s")
NUMBER = re.compile(r"\d[\d,.]*\d|\d")

PROMPT_RULES = """You write short fun facts from Wikipedia article text.
Return JSON only, with no preamble and no Markdown. Shape:
{"articles": [{"id": "...", "facts": [{"fact": "...", "source_sentence": "..."}], "skipped_reason": null}]}

Rules:
1. For each article, return up to %d facts. If no interesting, self-contained facts exist, return "facts": [] and a short skipped_reason.
2. Each fact is one sentence that makes sense on its own. Replace pronouns and vague references (he, she, it, they, the company, the city) with the subject's name.
3. Use only information stated in the article text. Do not add outside knowledge, context, dates, or numbers.
4. source_sentence must be an exact sentence copied from the article text, with no changes.
5. Skip trivia that is only a name or a date with no story. Prefer facts that are surprising or interesting.
""" % FACTS_PER_ARTICLE


class QuotaExhausted(Exception):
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


# ---------- Verification (never trust the model) ----------

def verify_fact(fact, source_sentence, article_text):
    """Return None if the fact passes, otherwise a short rejection reason."""
    fact = norm(fact)
    src = norm(source_sentence)
    if not src or src not in norm(article_text):
        return "source_sentence not found verbatim in article"
    if not (MIN_FACT_CHARS <= len(fact) <= MAX_FACT_CHARS):
        return f"fact length {len(fact)} outside {MIN_FACT_CHARS}-{MAX_FACT_CHARS}"
    if PRONOUN_START.match(fact):
        return "unresolved pronoun at start"
    if len(fact) > 2 * len(src):
        return "fact more than 2x source sentence length"
    src_numbers = set(NUMBER.findall(src))
    for num in NUMBER.findall(fact):
        if num not in src_numbers:
            return f"number {num} not in source sentence"
    return None


# ---------- Wikipedia body text ----------

def fetch_bodies(client, titles, raw_dir: Path):
    """One title per request. Full-article extracts (no exintro) return only one
    extract per request; with several titles the rest come back empty.
    Every request and every skip is logged with enough detail to diagnose it."""
    bodies, skips, raw = {}, [], []
    api_log = raw_dir / API_LOG_NAME
    for title in titles:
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
                bodies[name] = {"title": name, "text": extract}
                continue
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

def build_prompt(batch):
    parts = [PROMPT_RULES, "\nARTICLES:\n"]
    for art in batch:
        parts.append(f'<article id="{slugify(art["title"])}">\n'
                     f'Title: {art["title"]}\n'
                     f'Text:\n{art["text"][:EXTRACT_CHARS]}\n</article>\n')
    return "".join(parts)


def call_gemini(session, model, api_key, prompt, raw_dir: Path, batch_no, retries=5):
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }
    url = GEMINI_URL.format(model=model)
    api_log = raw_dir / API_LOG_NAME
    for attempt in range(retries):
        t0 = time.perf_counter()
        try:
            r = session.post(url, json=body, headers={"x-goog-api-key": api_key},
                             timeout=GEMINI_TIMEOUT)
        except requests.RequestException as exc:  # timeouts, dropped connections
            elapsed = time.perf_counter() - t0
            wait = 5 * 2 ** attempt
            append_jsonl(api_log, {"event": "gemini_attempt", "batch": batch_no,
                                   "attempt": attempt + 1, "model": model,
                                   "elapsed_s": round(elapsed, 2),
                                   "error": f"{type(exc).__name__}: {exc}"[:300],
                                   "retry_wait_s": wait})
            print(f"  Gemini request failed ({type(exc).__name__}), retrying in {wait}s...",
                  file=sys.stderr)
            time.sleep(wait)
            continue
        elapsed = time.perf_counter() - t0
        if r.status_code == 200:
            data = r.json()
            cand = data["candidates"][0]
            text = cand["content"]["parts"][0]["text"]
            (raw_dir / f"gemini-{model}-batch{batch_no:04d}.txt").write_text(text, encoding="utf-8")
            append_jsonl(api_log, {"event": "gemini_ok", "batch": batch_no,
                                   "attempt": attempt + 1, "model": model,
                                   "http_status": 200, "elapsed_s": round(elapsed, 2),
                                   "prompt_chars": len(prompt), "output_chars": len(text),
                                   "finish_reason": cand.get("finishReason"),
                                   "usage": data.get("usageMetadata")})
            return text
        msg = r.text[:500]
        append_jsonl(api_log, {"event": "gemini_attempt", "batch": batch_no,
                               "attempt": attempt + 1, "model": model,
                               "http_status": r.status_code, "elapsed_s": round(elapsed, 2),
                               "error": msg[:300]})
        if r.status_code == 429 and re.search(r"PerDay|per.?day|daily", msg, re.I):
            raise QuotaExhausted(f"daily quota hit: {msg}")
        if r.status_code in (429, 500, 503):
            wait = int(r.headers.get("Retry-After", 5 * 2 ** attempt))
            print(f"  Gemini HTTP {r.status_code}, waiting {wait}s...", file=sys.stderr)
            time.sleep(wait)
            continue
        raise RuntimeError(f"Gemini HTTP {r.status_code}: {msg}")
    raise QuotaExhausted(f"gave up after {retries} attempts")


# ---------- Commands ----------

def pick_titles(args, client, raw_dir: Path):
    if args.titles:
        lines = Path(args.titles).read_text(encoding="utf-8").splitlines()
        titles = [l.strip() for l in lines if l.strip() and not l.startswith("#")]
    elif args.category:
        cat = args.category if args.category.startswith("Category:") else "Category:" + args.category
        titles = fetch_category_titles(client, cat, raw_dir)
    else:
        year, month = map(int, args.pageviews_month.split("-"))
        articles = fetch_pageviews(client, year, month, raw_dir)
        titles, _ = select_pageviews_titles(articles, args.limit)
    return dict.fromkeys(titles[:args.limit]).keys()  # de-dupe, keep order, apply limit


def cmd_generate(args):
    global RUN_ID
    RUN_ID = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    api_key = load_api_key()
    if not api_key:
        sys.exit("No Gemini key found. Set GEMINI_API_KEY or create "
                 f"{DEFAULT_KEY_FILE} (see README).")
    if not args.contact:
        sys.exit("Provide --contact you@example.com (or set WIKI_CONTACT).")

    raw_dir = Path(args.raw_dir)
    review = Path(args.review)
    processed_path = raw_dir / "processed.json"
    skips_path = raw_dir / "skips.jsonl"
    rejects_path = raw_dir / "rejections.jsonl"

    client = WikiClient(args.contact, args.delay)
    selected = pick_titles(args, client, raw_dir)
    append_jsonl(raw_dir / API_LOG_NAME, {
        "event": "run_start", "argv": sys.argv[1:], "selected": len(selected),
        "model": args.model, "batch_size": args.batch_size, "delay": args.delay,
        "llm_delay": args.llm_delay})

    candidates = load_candidates(review)
    processed = load_processed(processed_path)
    done = processed | {c["title"] for c in candidates}
    todo = [t for t in selected if t not in done]
    print(f"Selected {len(selected)} titles, {len(todo)} not yet processed.")
    if not todo:
        return 0

    bodies, skips = fetch_bodies(client, todo, raw_dir)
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
    try:
        for batch_no, start in enumerate(range(0, len(articles), args.batch_size)):
            batch = articles[start:start + args.batch_size]
            if batch_no:
                time.sleep(args.llm_delay)  # stay under free-tier RPM
            print(f"Gemini batch {batch_no + 1}: {len(batch)} articles ...", flush=True)
            t0 = time.perf_counter()
            text = call_gemini(session, args.model, api_key, build_prompt(batch),
                               raw_dir, batch_no)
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
                        "url": article_url(art["title"]),
                        "fact": norm(f["fact"]),
                        "source_sentence": norm(f["source_sentence"]),
                        "status": "pending",
                        "model": args.model,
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
            stats["articles_processed"] += len(batch)
            write_json_atomic(review, candidates)
            write_json_atomic(processed_path, sorted(processed))
    except QuotaExhausted as exc:
        write_json_atomic(review, candidates)
        write_json_atomic(processed_path, sorted(processed))
        print(f"\nStopped: {exc}\nProgress saved. Rerun later to resume.", file=sys.stderr)
        _print_stats(stats, time.perf_counter() - run_t0)
        return 2

    _print_stats(stats, time.perf_counter() - run_t0)
    print(f"Review file: {review} ({sum(c['status'] == 'pending' for c in candidates)} pending)")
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


def cmd_list(args):
    for c in load_candidates(Path(args.review)):
        if args.status and c["status"] != args.status:
            continue
        print(f'[{c["status"]}] {c["id"]}\n  {c["fact"]}\n  source: {c["source_sentence"]}\n')


def _set_status_and_maybe_publish(args, approve: bool):
    review = Path(args.review)
    candidates = load_candidates(review)
    by_id = {c["id"]: c for c in candidates}
    ids = [c["id"] for c in candidates if c["status"] == "pending"] if args.all else args.ids
    if not ids:
        print("No candidate ids given (use ids, or --all for every pending candidate).")
        return
    facts_path = Path(args.facts)
    facts = json.loads(facts_path.read_text(encoding="utf-8")) if facts_path.exists() else []
    seen = {f["id"] for f in facts}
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
        if cid in seen:
            print(f"{cid} already in {facts_path}; skipping duplicate")
        else:
            facts.append({"id": c["id"], "fact": c["fact"], "source_sentence": c["source_sentence"],
                          "title": c["title"], "url": c["url"]})
            seen.add(cid)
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
    src = g.add_mutually_exclusive_group(required=True)
    src.add_argument("--titles", help="file with one article title per line")
    src.add_argument("--category", help="e.g. 'Category:Lakes of Canada'")
    src.add_argument("--pageviews-month", help="completed month, YYYY-MM")
    g.add_argument("--limit", type=int, default=10, help="max articles to process (default 10)")
    g.add_argument("--model", default=DEFAULT_MODEL)
    g.add_argument("--batch-size", type=int, default=ARTICLES_PER_REQUEST,
                   help="articles per Gemini request (default 10; smaller is faster per request)")
    g.add_argument("--delay", type=float, default=1.0, help="seconds between Wikipedia requests")
    g.add_argument("--llm-delay", type=float, default=4.0, help="seconds between Gemini requests")
    g.add_argument("--raw-dir", default="raw")
    g.set_defaults(func=cmd_generate)

    l = sub.add_parser("list", parents=[common])
    l.add_argument("--status", choices=["pending", "approved", "rejected"], default="pending")
    l.set_defaults(func=cmd_list)

    a = sub.add_parser("approve", parents=[common])
    a.add_argument("ids", nargs="*")
    a.add_argument("--all", action="store_true", help="approve every pending candidate")
    a.set_defaults(func=cmd_approve)

    r = sub.add_parser("reject", parents=[common])
    r.add_argument("ids", nargs="*")
    r.add_argument("--all", action="store_true", help="reject every pending candidate")
    r.set_defaults(func=cmd_reject)

    args = p.parse_args()
    rc = args.func(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()