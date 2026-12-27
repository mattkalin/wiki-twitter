"""Gemini calls for generate_rewrites: HTTP, retries, backoff, fallback and batching.

Moved out of generate_rewrites.py in step 7 of the refactor. Behaviour is unchanged.

Injected, so callers and tests control them:
  session  requests-style object with .post(); the caller creates it
  clock    object with perf_counter() and monotonic(); defaults to the time module
  sleep    function for retry waits; defaults to time.sleep
  log      callable that receives one API-log row dict; None records nothing

Still in generate_rewrites.py: build_prompt (needs PROMPT_RULES and slugify), the key
loader, and the wrappers that bind log to raw_dir.
"""
import json
import re
import sys
import threading
import time
from pathlib import Path

import requests


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Model name is a default, not a verified free-tier choice. Check Google's current
# model list and free-tier RPM/RPD limits before a real run, and override with --model.
DEFAULT_MODEL = "gemini-3.6-flash"
GEMINI_TIMEOUT = 300  # seconds per request; a batch of 10 can be slow

EXTRACT_CHARS = 6000


class GeminiGaveUp(Exception):
    pass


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


def _emit(log, row):
    """Hand one API-log row to the caller's sink. With no sink, nothing is recorded."""
    if log is not None:
        log(row)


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


def _post_with_heartbeat(session, url, body, api_key, label, clock):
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
    t0 = clock.perf_counter()
    worker.start()
    while True:
        worker.join(GEMINI_HEARTBEAT_S)
        if not worker.is_alive():
            break
        print(f"  [{label}] still waiting for Gemini: {clock.perf_counter() - t0:.0f}s elapsed "
              f"(client timeout {GEMINI_TIMEOUT}s)", flush=True)
    if "exc" in box:
        raise box["exc"]
    return box["r"]


def _sleep_with_countdown(seconds, label, clock, sleep):
    end = clock.monotonic() + seconds
    while True:
        left = end - clock.monotonic()
        if left <= 0:
            return
        sleep(min(left, GEMINI_HEARTBEAT_S))
        left = end - clock.monotonic()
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


def raw_response_path(raw_dir: Path, model: str, batch_no: int, run_id=None) -> Path:
    """Name for a saved model response. The run ID is part of the name, because batch
    numbers start again at 0 in every run and a name without it collides across runs."""
    stem = f"gemini-{run_id}-{model}" if run_id else f"gemini-{model}"
    return raw_dir / f"{stem}-batch{batch_no:04d}.txt"


def write_raw_response(raw_dir: Path, model: str, batch_no: int, text: str, run_id=None) -> Path:
    """Save a model response under a new name. An existing file is never replaced: if the
    name is taken, -2, -3, ... is added before .txt. Returns the path written."""
    base = raw_response_path(raw_dir, model, batch_no, run_id)
    raw_dir.mkdir(parents=True, exist_ok=True)
    path, n = base, 1
    while True:
        try:
            with path.open("x", encoding="utf-8") as f:
                f.write(text)
            return path
        except FileExistsError:
            n += 1
            path = base.with_name(f"{base.stem}-{n}{base.suffix}")


def call_gemini(session, model, api_key, prompt, raw_dir: Path, batch_no,
                retries=GEMINI_MAX_ATTEMPTS, *, log=None, sleep=time.sleep, clock=time,
                run_id=None):
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},  # no temperature: deprecated on Gemini 3.5+
    }
    url = GEMINI_URL.format(model=model)
    history = []  # one entry per attempt, included in the final error message
    kinds = set()  # failure kinds seen, e.g. "503", "ReadTimeout"; picks the cause text
    for attempt in range(retries):
        n = attempt + 1
        last = n == retries
        print(f"  [{model}] attempt {n}/{retries}: sending {len(prompt):,} chars", flush=True)
        t0 = clock.perf_counter()
        try:
            r = _post_with_heartbeat(session, url, body, api_key, model, clock)
        except requests.RequestException as exc:  # timeouts, dropped connections
            elapsed = clock.perf_counter() - t0
            kind = type(exc).__name__
            wait = GEMINI_RETRY_BASE_S * 2 ** attempt
            history.append(f"attempt {n}: {kind} after {elapsed:.0f}s")
            kinds.add(kind)
            _emit(log, {"event": "gemini_attempt", "batch": batch_no,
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
                _sleep_with_countdown(wait, model, clock, sleep)
            continue
        elapsed = clock.perf_counter() - t0
        if r.status_code == 200:
            data = r.json()
            cand = data["candidates"][0]
            text = cand["content"]["parts"][0]["text"]
            write_raw_response(raw_dir, model, batch_no, text, run_id)
            _emit(log, {"event": "gemini_ok", "batch": batch_no,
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
        _emit(log, {"event": "gemini_attempt", "batch": batch_no,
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
                _sleep_with_countdown(wait, model, clock, sleep)
            continue
        raise RuntimeError(f"Gemini HTTP {r.status_code}: {msg}")
    causes = " ".join(GEMINI_CAUSES.get(k, f"{k} is a request failure.") for k in sorted(kinds))
    raise GeminiGaveUp(f"gave up after {retries} attempt{'s' if retries != 1 else ''} on {model} "
                       f"({'; '.join(history)}). {causes}".rstrip())


def call_gemini_with_fallback(session, primary, fallback, api_key, prompt, raw_dir: Path,
                              batch_no, *, log=None, sleep=time.sleep, clock=time, run_id=None):
    """Returns (text, model_used). Tries the primary model, then the fallback once.
    Quota is per model, so a quota error on the primary can be bypassed. An overloaded
    (503) primary falls through the same way. Other errors still stop the run."""
    try:
        return (call_gemini(session, primary, api_key, prompt, raw_dir, batch_no,
                            retries=GEMINI_PRIMARY_ATTEMPTS,
                            log=log, sleep=sleep, clock=clock, run_id=run_id), primary)
    except GeminiGaveUp as exc:
        if not fallback or fallback == primary:
            raise
        primary_err = exc
        print(f"  {primary} unavailable: {exc}", file=sys.stderr, flush=True)
        print(f"  trying fallback {fallback} (1 attempt)", flush=True)
    try:
        text = call_gemini(session, fallback, api_key, prompt, raw_dir, batch_no,
                           retries=GEMINI_FALLBACK_ATTEMPTS,
                           log=log, sleep=sleep, clock=clock, run_id=run_id)
    except RuntimeError as exc:  # e.g. HTTP 404: model retired or not available to this key
        raise GeminiGaveUp(f"fallback {fallback} failed: {exc}; "
                             f"primary {primary}: {primary_err}") from None
    except GeminiGaveUp as exc:
        raise GeminiGaveUp(f"fallback {fallback} also failed: {exc}; "
                             f"primary {primary}: {primary_err}") from None
    return text, fallback
