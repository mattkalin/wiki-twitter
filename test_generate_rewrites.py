"""Unit tests for the verification and approve/reject logic. Run: python3 -m unittest -v"""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import requests

import generate_rewrites as gr

ARTICLE = ("Benjamin Franklin was an American polymath. "
           "He calculated that America's population was doubling every 20 years.\n"
           "In 1752 he flew a kite during a thunderstorm.")
GOOD_SRC = "He calculated that America's population was doubling every 20 years."
GOOD_FACT = "Benjamin Franklin calculated that America's population was doubling every 20 years."


class VerifyFactTests(unittest.TestCase):
    def test_good_fact_passes(self):
        self.assertIsNone(gr.verify_fact(GOOD_FACT, GOOD_SRC, ARTICLE))

    def test_fake_source_sentence_rejected(self):
        reason = gr.verify_fact(GOOD_FACT, "Franklin invented the bicycle in 1801.", ARTICLE)
        self.assertIn("verbatim", reason)

    def test_number_not_in_source_rejected(self):
        fact = "Benjamin Franklin calculated that America's population was doubling every 40 years."
        self.assertIn("number 40", gr.verify_fact(fact, GOOD_SRC, ARTICLE))

    def test_leading_pronoun_rejected(self):
        fact = "He calculated that America's population was doubling every 20 years."
        self.assertEqual(gr.verify_fact(fact, GOOD_SRC, ARTICLE), "unresolved pronoun at start")

    def test_too_short_rejected(self):
        self.assertIn("length", gr.verify_fact("Too short.", GOOD_SRC, ARTICLE))

    def test_too_long_rejected(self):
        fact = "Benjamin Franklin " + "very " * 60 + "calculated things."
        self.assertIn("length", gr.verify_fact(fact, GOOD_SRC, ARTICLE))

    def test_whitespace_normalized_in_match(self):
        art = "Franklin flew\na kite in 1752 during a storm."
        src = "Franklin flew a kite in 1752 during a storm."
        self.assertIsNone(gr.verify_fact("Franklin flew a kite in 1752 during a storm.", src, art))


class ApproveRejectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.review = self.tmp / "candidates.json"
        self.facts = self.tmp / "facts.json"
        cand = {"id": "benjamin-franklin-1", "title": "Benjamin Franklin", "category": "animals",
                "url": "https://en.wikipedia.org/wiki/Benjamin_Franklin", "fact": GOOD_FACT,
                "source_sentence": GOOD_SRC, "status": "pending", "model": "test",
                "generated_at": "2026-11-28T00:00:00+00:00"}
        gr.write_json_atomic(self.review, [cand])

    def _args(self, ids):
        class A: pass
        a = A()
        a.ids, a.review, a.facts = ids, str(self.review), str(self.facts)
        return a

    def test_approve_moves_to_facts_and_skips_duplicates(self):
        gr.cmd_approve(self._args(["benjamin-franklin-1"]))
        gr.cmd_approve(self._args(["benjamin-franklin-1"]))
        facts = json.loads(self.facts.read_text())
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["id"], "benjamin-franklin-1")
        self.assertEqual(set(facts[0]),
                         {"id", "category", "fact", "source_sentence", "title", "url"})
        self.assertEqual(facts[0]["category"], "animals")

    def test_reject_sets_status_and_writes_no_facts(self):
        gr.cmd_reject(self._args(["benjamin-franklin-1"]))
        self.assertEqual(json.loads(self.review.read_text())[0]["status"], "rejected")
        self.assertFalse(self.facts.exists())


class LoadApiKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.keyfile = self.tmp / "gemini-api-key.txt"
        self._saved = os.environ.pop("GEMINI_API_KEY", None)

    def tearDown(self):
        os.environ.pop("GEMINI_API_KEY", None)
        if self._saved is not None:
            os.environ["GEMINI_API_KEY"] = self._saved

    def test_env_var_wins_over_file(self):
        self.keyfile.write_text("from-file\n")
        os.environ["GEMINI_API_KEY"] = "from-env"
        self.assertEqual(gr.load_api_key(self.keyfile), "from-env")

    def test_file_used_when_env_unset_and_whitespace_stripped(self):
        self.keyfile.write_text("  from-file \n")
        self.assertEqual(gr.load_api_key(self.keyfile), "from-file")

    def test_none_when_neither_present(self):
        self.assertIsNone(gr.load_api_key(self.keyfile))

    def test_empty_file_returns_none(self):
        self.keyfile.write_text("\n")
        self.assertIsNone(gr.load_api_key(self.keyfile))


class SkipPolicyTests(unittest.TestCase):
    def test_only_missing_and_disambiguation_are_permanent(self):
        self.assertEqual(gr.PERMANENT_SKIPS, {"page missing", "disambiguation page"})
        self.assertNotIn("no extract", gr.PERMANENT_SKIPS)


class BannedWordTests(unittest.TestCase):
    ART = "Franklin was a printer. Shakespeare died on his birthday in 1616.\nThe executive board met."

    def _check(self, fact, src):
        return gr.verify_fact(fact, src, self.ART)

    def test_death_fact_allowed(self):
        src = "Shakespeare died on his birthday in 1616."
        self.assertIsNone(self._check("William Shakespeare died on his birthday in 1616.", src))

    def test_executive_allowed(self):
        src = "The executive board met."
        self.assertIsNone(self._check("The executive board met for the first time.", src))

    def test_banned_words_rejected_case_insensitive(self):
        src = "Franklin was a printer."
        for fact in ("Franklin was a Printer who was executed for theft.",
                     "Franklin was a printer who was MURDERED in 1790.",
                     "Franklin was a printer who was beheaded at dawn.",
                     "Franklin was a printer who took a drug every day."):
            self.assertIn("banned word", self._check(fact, src), fact)

    def test_sex_word_rejected(self):
        src = "Franklin was a printer."
        self.assertIn("banned word", self._check("Franklin wrote about sexual habits.", src))


class TitlesFileTests(unittest.TestCase):
    def test_tab_separated_lines_parsed(self):
        text = "Lion\tanimals\nRome\teuropean-capitals\n"
        self.assertEqual(gr.parse_titles_file(text),
                         [("Lion", "animals"), ("Rome", "european-capitals")])

    def test_line_without_tab_uses_default_category(self):
        self.assertEqual(gr.parse_titles_file("Apple\n", "fruits"), [("Apple", "fruits")])

    def test_comments_and_blank_lines_skipped(self):
        self.assertEqual(gr.parse_titles_file("# note\n\nApple\tfruits\n"),
                         [("Apple", "fruits")])

    def test_missing_category_rejected_with_line_number(self):
        with self.assertRaisesRegex(ValueError, "line 2.*missing category"):
            gr.parse_titles_file("Lion\tanimals\nApple\n")

    def test_unknown_category_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown category 'monarchs'"):
            gr.parse_titles_file("Henry VIII\tmonarchs\n")

    def test_monarch_categories_allowed(self):
        text = "Pope Leo I\tpopes\nAugustus\troman-emperors\nHenry VIII\teuropean-monarchs\n"
        self.assertEqual(len(gr.parse_titles_file(text)), 3)


class ApproveCategoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.review = self.tmp / "candidates.json"
        self.facts = self.tmp / "facts.json"

    def _cand(self, cid, category):
        c = {"id": cid, "title": cid, "url": "u", "fact": GOOD_FACT,
             "source_sentence": GOOD_SRC, "status": "pending", "model": "test",
             "generated_at": "x"}
        if category is not None:
            c["category"] = category
        return c

    def _args(self, ids, cap=None):
        class A: pass
        a = A()
        a.ids, a.review, a.facts, a.max_per_category = ids, str(self.review), str(self.facts), cap
        return a

    def test_candidate_without_category_not_approved(self):
        gr.write_json_atomic(self.review, [self._cand("old-1", None)])
        gr.cmd_approve(self._args(["old-1"]))
        self.assertEqual(json.loads(self.facts.read_text()), [])
        self.assertEqual(json.loads(self.review.read_text())[0]["status"], "pending")

    def test_per_category_cap_blocks_extra_approvals(self):
        gr.write_json_atomic(self.review, [self._cand("a-1", "animals"),
                                           self._cand("a-2", "animals"),
                                           self._cand("c-1", "chemistry")])
        gr.cmd_approve(self._args(["a-1", "a-2"], cap=1))
        gr.cmd_approve(self._args(["c-1"], cap=1))
        facts = json.loads(self.facts.read_text())
        self.assertEqual(sorted(f["id"] for f in facts), ["a-1", "c-1"])
        statuses = {c["id"]: c["status"] for c in json.loads(self.review.read_text())}
        self.assertEqual(statuses["a-2"], "pending")

    def test_no_cap_by_default(self):
        gr.write_json_atomic(self.review, [self._cand("a-1", "animals"),
                                           self._cand("a-2", "animals")])
        gr.cmd_approve(self._args(["a-1", "a-2"]))
        self.assertEqual(len(json.loads(self.facts.read_text())), 2)


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.raw = Path(tempfile.mkdtemp())
        self._orig = gr.call_gemini
        self.calls = []

    def tearDown(self):
        gr.call_gemini = self._orig

    def _fake(self, outcomes):
        def fake(session, model, key, prompt, raw_dir, batch_no, retries=None):
            self.calls.append((model, retries))
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out
        gr.call_gemini = fake

    def test_primary_success_no_fallback(self):
        self._fake(["ok"])
        text, model = gr.call_gemini_with_fallback(None, "A", "B", "k", "p", self.raw, 0)
        self.assertEqual((text, model), ("ok", "A"))
        self.assertEqual(self.calls, [("A", gr.GEMINI_PRIMARY_ATTEMPTS)])

    def test_quota_on_primary_falls_back(self):
        self._fake([gr.QuotaExhausted("quota"), "from-B"])
        text, model = gr.call_gemini_with_fallback(None, "A", "B", "k", "p", self.raw, 0)
        self.assertEqual((text, model), ("from-B", "B"))
        self.assertEqual(self.calls[1], ("B", gr.GEMINI_FALLBACK_ATTEMPTS))

    def test_fallback_failure_stops_run(self):
        self._fake([gr.QuotaExhausted("a"), gr.QuotaExhausted("b")])
        with self.assertRaises(gr.QuotaExhausted):
            gr.call_gemini_with_fallback(None, "A", "B", "k", "p", self.raw, 0)

    def test_no_fallback_configured_reraises(self):
        self._fake([gr.QuotaExhausted("a")])
        with self.assertRaises(gr.QuotaExhausted):
            gr.call_gemini_with_fallback(None, "A", "", "k", "p", self.raw, 0)
        self.assertEqual(len(self.calls), 1)

    def test_at_most_three_requests_per_batch(self):
        self.assertEqual(gr.GEMINI_PRIMARY_ATTEMPTS + gr.GEMINI_FALLBACK_ATTEMPTS, 3)


class AssignCategoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._orig = gr.fetch_direct_categories

    def tearDown(self):
        gr.fetch_direct_categories = self._orig

    def test_allowed_categories_match_table(self):
        self.assertEqual(gr.ALLOWED_CATEGORIES, set(gr.CATEGORY_SOURCES))
        self.assertIn("us-states", gr.ALLOWED_CATEGORIES)

    def test_match_single_multiple_none(self):
        self.assertEqual(gr.match_categories({"Category:States of the United States"}),
                         ["us-states"])
        self.assertEqual(gr.match_categories({"Category:Popes", "Category:Roman emperors"}),
                         ["popes", "roman-emperors"])
        self.assertEqual(gr.match_categories({"Category:Living people"}), [])

    def test_empty_source_list_never_matches(self):
        self.assertEqual(gr.match_categories({"Category:Cities in Italy"}), [])

    def _cand(self, cid, title, fact, category=None):
        c = {"id": cid, "title": title, "fact": fact, "source_sentence": fact,
             "status": "pending", "url": "u"}
        if category:
            c["category"] = category
        return c

    def _args(self, path, write):
        class A: pass
        a = A()
        a.file, a.contact, a.delay, a.write = [str(path)], "x@y.z", 0.0, write
        return a

    def test_dry_run_writes_nothing(self):
        path = self.tmp / "candidates.json"
        gr.write_json_atomic(path, [self._cand("w-1", "Wisconsin", "Wisconsin has lakes.")])
        gr.fetch_direct_categories = lambda c, titles: {"Wisconsin": {"Category:States of the United States"}}
        gr.cmd_assign_categories(self._args(path, write=False))
        self.assertNotIn("category", json.loads(path.read_text())[0])

    def test_write_assigns_only_unambiguous_matches(self):
        path = self.tmp / "candidates.json"
        gr.write_json_atomic(path, [
            self._cand("w-1", "Wisconsin", "Wisconsin has lakes."),
            self._cand("q-1", "Qatar", "Qatar is a country."),
            self._cand("p-1", "Pope X", "Pope X lived long.", category="popes"),
        ])
        gr.fetch_direct_categories = lambda c, titles: {
            "Wisconsin": {"Category:States of the United States"},
            "Qatar": {"Category:Countries in Asia"},
        }
        gr.cmd_assign_categories(self._args(path, write=True))
        items = {c["id"]: c for c in json.loads(path.read_text())}
        self.assertEqual(items["w-1"]["category"], "us-states")
        self.assertNotIn("category", items["q-1"])
        self.assertEqual(items["p-1"]["category"], "popes")
        self.assertEqual(items["w-1"]["status"], "pending")

    def test_banned_fact_not_assigned(self):
        path = self.tmp / "candidates.json"
        gr.write_json_atomic(path, [self._cand("w-2", "Wisconsin", "Wisconsin had a drug trade.")])
        gr.fetch_direct_categories = lambda c, titles: {"Wisconsin": {"Category:States of the United States"}}
        gr.cmd_assign_categories(self._args(path, write=True))
        self.assertNotIn("category", json.loads(path.read_text())[0])


class _Resp:
    def __init__(self, code, text="", headers=None, payload=None):
        self.status_code, self.text = code, text
        self.headers, self._payload = headers or {}, payload

    def json(self):
        return self._payload


class _ScriptedSession:
    """Returns or raises the scripted outcomes, one per POST, and counts them."""
    def __init__(self, script, delay=0.0):
        self.script, self.sent, self.delay = list(script), 0, delay

    def post(self, url, json=None, headers=None, timeout=None):
        self.sent += 1
        item = self.script.pop(0)
        if self.delay:
            time.sleep(self.delay)
        if isinstance(item, Exception):
            raise item
        return item


def _ok_payload(text='{"articles": []}', finish="STOP"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 10}}


class CallGeminiLoggingTests(unittest.TestCase):
    """Covers the attempt-by-attempt output and the error text the run stops with."""

    def setUp(self):
        self.raw = Path(tempfile.mkdtemp())
        self._saved = (gr.GEMINI_RETRY_BASE_S, gr.GEMINI_HEARTBEAT_S)
        gr.GEMINI_RETRY_BASE_S = 0      # no real 60s waits in tests
        gr.GEMINI_HEARTBEAT_S = 0.05
        gr.RUN_ID = "test"

    def tearDown(self):
        gr.GEMINI_RETRY_BASE_S, gr.GEMINI_HEARTBEAT_S = self._saved

    def _run(self, session, primary="A", fallback="B", prompt="p" * 40):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                result = gr.call_gemini_with_fallback(session, primary, fallback, "SECRET-KEY",
                                                      prompt, self.raw, 0)
                exc = None
            except gr.QuotaExhausted as e:
                result, exc = None, e
        return result, exc, out.getvalue(), err.getvalue()

    def test_success_prints_attempt_line_and_returns_text(self):
        sess = _ScriptedSession([_Resp(200, payload=_ok_payload("hello"))])
        result, exc, out, _ = self._run(sess)
        self.assertEqual(result, ("hello", "A"))
        self.assertIsNone(exc)
        self.assertIn("[A] attempt 1/2: sending 40 chars", out)
        self.assertIn("[A] attempt 1 OK", out)
        self.assertIn("finish=STOP", out)

    def test_retry_then_success_says_retrying(self):
        sess = _ScriptedSession([_Resp(503, "busy"), _Resp(200, payload=_ok_payload("ok"))])
        result, _, out, _ = self._run(sess)
        self.assertEqual(result, ("ok", "A"))
        self.assertIn("HTTP 503 after 0s; retrying in 0s", out)
        self.assertIn("[A] attempt 2/2", out)

    def test_last_attempt_says_no_retries_left_not_retrying(self):
        sess = _ScriptedSession([_Resp(503), _Resp(503), _Resp(503)])
        _, _, out, _ = self._run(sess)
        self.assertEqual(out.count("retrying in"), 1)   # only the wait between A1 and A2
        self.assertIn("[A] HTTP 503 after 0s; no retries left", out)
        self.assertIn("[B] HTTP 503 after 0s; no retries left", out)

    def test_timeout_is_printed_and_counted_as_attempt(self):
        timeout = requests.exceptions.ReadTimeout("read timed out")
        sess = _ScriptedSession([_Resp(503), timeout, _Resp(503)], delay=0.2)
        _, exc, out, _ = self._run(sess)
        self.assertEqual(sess.sent, 3)                  # two on A, one on B
        self.assertIn("attempt 2 failed: ReadTimeout", out)
        self.assertIn("still waiting for Gemini", out)  # heartbeat during the slow call

    def test_final_error_lists_every_attempt_on_both_models(self):
        timeout = requests.exceptions.ReadTimeout("read timed out")
        sess = _ScriptedSession([_Resp(503), timeout, _Resp(503)])
        _, exc, _, _ = self._run(sess)
        msg = str(exc)
        self.assertIn("fallback B also failed", msg)
        self.assertIn("gave up after 1 attempt on B (attempt 1: HTTP 503", msg)
        self.assertIn("primary A: gave up after 2 attempts on A", msg)
        self.assertIn("attempt 1: HTTP 503", msg)
        self.assertIn("attempt 2: ReadTimeout", msg)

    def test_fallback_runtime_error_keeps_primary_context(self):
        sess = _ScriptedSession([_Resp(429, "quota PerDay"),
                                 _Resp(404, "model retired")])
        _, exc, _, _ = self._run(sess)
        self.assertIsInstance(exc, gr.QuotaExhausted)
        self.assertIn("fallback B failed: Gemini HTTP 404", str(exc))
        self.assertIn("primary A:", str(exc))

    def test_daily_quota_skips_retries(self):
        sess = _ScriptedSession([_Resp(429, "PerDayQuotaExceeded")])
        with self.assertRaisesRegex(gr.QuotaExhausted, "daily quota hit"):
            gr.call_gemini(sess, "A", "k", "p", self.raw, 0, retries=2)
        self.assertEqual(sess.sent, 1)  # no retry, no wait on a per-day limit

    def test_api_key_never_printed(self):
        sess = _ScriptedSession([_Resp(503), requests.exceptions.ReadTimeout("x"), _Resp(503)])
        _, exc, out, err = self._run(sess)
        self.assertNotIn("SECRET-KEY", out + err + str(exc))

    def test_non_retryable_status_raises_runtime_error(self):
        sess = _ScriptedSession([_Resp(400, "bad request")])
        with self.assertRaises(RuntimeError):
            gr.call_gemini(sess, "A", "k", "p", self.raw, 0, retries=2)

    def test_retry_after_http_date_uses_default(self):
        self.assertEqual(gr._retry_after_seconds(_Resp(503, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}), 60), 60)
        self.assertEqual(gr._retry_after_seconds(_Resp(503, headers={"Retry-After": "7"}), 60), 7)
        self.assertEqual(gr._retry_after_seconds(_Resp(503), 60), 60)


class _FakeWiki:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, params=None, retries=5):
        # Like the real API: unknown titles return no page at all.
        return {"query": {"pages": [self.pages[t] for t in params["titles"].split("|")
                                    if t in self.pages]}}


class FetchBodiesProgressTests(unittest.TestCase):
    def setUp(self):
        self.raw = Path(tempfile.mkdtemp())

    def _fetch(self, pages, titles):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            bodies, skips = gr.fetch_bodies(_FakeWiki(pages), titles, self.raw,
                                            {t: "animals" for t in titles})
        return bodies, skips, out.getvalue()

    def test_progress_line_per_title_with_result(self):
        pages = {"Alpha": {"title": "Alpha", "pageid": 1, "ns": 0, "extract": "x" * 50},
                 "Gone": {"title": "Gone", "missing": True, "ns": 0}}
        bodies, skips, out = self._fetch(pages, ["Alpha", "Gone"])
        self.assertIn("[1/2] Wikipedia: Alpha", out)
        self.assertIn("ok in", out)
        self.assertIn("[2/2] Wikipedia: Gone", out)
        self.assertIn("skipped: page missing", out)
        self.assertEqual(list(bodies), ["Alpha"])
        self.assertEqual(skips, [("Gone", "page missing")])

    def test_no_page_returned_is_reported(self):
        bodies, skips, out = self._fetch({}, ["Nowhere"])
        self.assertIn("skipped: no page returned", out)
        self.assertEqual(skips, [("Nowhere", "no page returned")])

    def test_skip_written_to_skips_log_with_reason(self):
        pages = {"Gone": {"title": "Gone", "missing": True, "ns": 0}}
        self._fetch(pages, ["Gone"])
        rows = [json.loads(l) for l in (self.raw / "skips.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-1]["reason"], "page missing")
        self.assertEqual(rows[-1]["requested_title"], "Gone")


if __name__ == "__main__":
    unittest.main()