"""Characterization tests: pin current behaviour that the refactor must not change.

These tests describe what the code does today, including behaviour that may be
debatable (for example, approve --all does not check for flagged candidates).
If a test fails after a refactor step, the behaviour changed: stop and ask Matt.

No network, no Gemini calls, no real key. Every test uses a temporary folder.
Run: python3 -m unittest -v test_characterization
"""
import argparse
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import gemini
import commands
import generate_rewrites as gr
from test_generate_rewrites import ARTICLE, GOOD_FACT, GOOD_SRC, _ListWiki, PLAN_WIKITEXT, PLAN_PAGES, PLAN_REDIRECTS

CANDIDATE_KEYS = {"id", "title", "category", "url", "fact", "source_sentence", "status",
                  "model", "generated_at"}
FACT_KEYS = {"id", "category", "fact", "source_sentence", "title", "url"}


def cand(cid, status="pending", category="animals", title=None):
    return {"id": cid, "title": title or cid, "category": category,
            "url": f"https://en.wikipedia.org/wiki/{cid}", "fact": GOOD_FACT,
            "source_sentence": GOOD_SRC, "status": status, "model": "test",
            "generated_at": "2026-12-01T00:00:00+00:00"}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.review = self.tmp / "candidates.json"
        self.facts = self.tmp / "facts.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _review_args(self, ids=(), all_=False, **kw):
        ns = argparse.Namespace(ids=list(ids), all=all_, review=str(self.review),
                                facts=str(self.facts), max_per_category=None, fact=None,
                                allow_year=False, raw_dir=str(self.tmp / "raw"))
        for k, v in kw.items():
            setattr(ns, k, v)
        return ns

    def _quiet(self, fn, *a):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return fn(*a)


class ApproveRejectCharacterization(_Base):
    def test_approve_all_approves_every_pending_candidate_with_a_category(self):
        gr.write_json_atomic(self.review, [cand("a-1"), cand("b-1", category="popes"),
                                           cand("c-1", status="rejected")])
        self._quiet(commands.cmd_approve, self._review_args(all_=True))
        states = {c["id"]: c["status"] for c in json.loads(self.review.read_text())}
        self.assertEqual(states, {"a-1": "approved", "b-1": "approved", "c-1": "rejected"})
        self.assertEqual({f["id"] for f in json.loads(self.facts.read_text())}, {"a-1", "b-1"})

    def test_approve_all_does_not_look_at_flags_or_review_status(self):
        # Pins the current behaviour: no flag check exists in code (see plan section 5).
        gr.write_json_atomic(self.review, [cand("a-1")])
        self._quiet(commands.cmd_approve, self._review_args(all_=True))
        self.assertEqual(json.loads(self.review.read_text())[0]["status"], "approved")

    def test_approve_all_skips_uncategorized_candidates(self):
        gr.write_json_atomic(self.review, [cand("a-1", category=None)])
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            commands.cmd_approve(self._review_args(all_=True))
        self.assertIn("missing category", out.getvalue())
        self.assertEqual(json.loads(self.facts.read_text()), [])  # facts.json is written even when empty
        self.assertEqual(json.loads(self.review.read_text())[0]["status"], "pending")

    def test_approve_refuses_uncategorized_candidate_by_id(self):
        gr.write_json_atomic(self.review, [cand("a-1", category=None)])
        self._quiet(commands.cmd_approve, self._review_args(["a-1"]))
        self.assertEqual(json.loads(self.facts.read_text()), [])

    def test_approve_refuses_a_rejected_candidate(self):
        gr.write_json_atomic(self.review, [cand("a-1", status="rejected")])
        self._quiet(commands.cmd_approve, self._review_args(["a-1"]))
        self.assertEqual(json.loads(self.facts.read_text()), [])
        self.assertEqual(json.loads(self.review.read_text())[0]["status"], "rejected")

    def test_max_per_category_stops_at_the_cap(self):
        gr.write_json_atomic(self.review, [cand("a-1"), cand("a-2"), cand("a-3")])
        self._quiet(commands.cmd_approve, self._review_args(["a-1", "a-2", "a-3"], max_per_category=2))
        self.assertEqual([f["id"] for f in json.loads(self.facts.read_text())], ["a-1", "a-2"])
        self.assertEqual(json.loads(self.review.read_text())[2]["status"], "pending")

    def test_reject_all_rejects_every_pending_and_leaves_approved_alone(self):
        gr.write_json_atomic(self.review, [cand("a-1"), cand("a-2", status="approved")])
        self._quiet(commands.cmd_reject, self._review_args(all_=True))
        states = {c["id"]: c["status"] for c in json.loads(self.review.read_text())}
        self.assertEqual(states, {"a-1": "rejected", "a-2": "approved"})
        self.assertFalse(self.facts.exists())

    def test_approved_entry_has_exact_facts_field_set(self):
        gr.write_json_atomic(self.review, [cand("a-1")])
        self._quiet(commands.cmd_approve, self._review_args(["a-1"]))
        self.assertEqual(set(json.loads(self.facts.read_text())[0]), FACT_KEYS)

    def test_candidate_status_values_are_the_three_known_ones(self):
        gr.write_json_atomic(self.review, [cand("a-1")])
        self._quiet(commands.cmd_reject, self._review_args(["a-1"]))
        self.assertEqual(json.loads(self.review.read_text())[0]["status"], "rejected")
        self.assertEqual(set(cand("x")), CANDIDATE_KEYS)


class AtomicWriteCharacterization(_Base):
    def test_failed_write_leaves_existing_facts_file_intact(self):
        gr.write_json_atomic(self.review, [cand("a-1")])
        original = [{"id": "old-1", "category": "popes", "fact": "old", "source_sentence": "old",
                     "title": "Old", "url": "u"}]
        gr.write_json_atomic(self.facts, original)
        before = self.facts.read_text()
        with mock.patch.object(Path, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self._quiet(commands.cmd_approve, self._review_args(["a-1"]))
        self.assertEqual(self.facts.read_text(), before)

    def test_write_json_atomic_writes_through_a_tmp_file(self):
        target = self.tmp / "x.json"
        gr.write_json_atomic(target, {"k": 1})
        self.assertEqual(json.loads(target.read_text()), {"k": 1})
        self.assertFalse(target.with_suffix(".json.tmp").exists())


class DryRunCharacterization(_Base):
    def test_list_dry_run_caches_articles_but_makes_no_gemini_calls_and_writes_no_state(self):
        wiki = _ListWiki(PLAN_WIKITEXT, pages=PLAN_PAGES, redirects=PLAN_REDIRECTS)
        args = argparse.Namespace(
            titles=None, category=None, pageviews_month=None, list="List of Fake",
            fact_category="animals", limit=None, contact="you@example.com", delay=0.0,
            raw_dir=str(self.tmp / "raw"), review=str(self.review), facts=str(self.facts),
            refetch=False, dry_run=True, model="m", fallback_model="", batch_size=10,
            batch_chars=1000, llm_delay=0.0)
        with mock.patch.object(commands, "WikiClient", return_value=wiki), \
             mock.patch.object(gr, "fetch_bodies", return_value=({}, [])) as bodies, \
             mock.patch.object(gr, "call_gemini_with_fallback", side_effect=AssertionError("gemini")):
            rc = self._quiet(commands.cmd_generate, args)
        self.assertEqual(rc, 0)
        bodies.assert_called_once()
        self.assertFalse(self.review.exists())
        self.assertFalse(self.facts.exists())
        self.assertTrue(set(wiki.actions) <= {"parse", "query"})


class GenerateCharacterization(_Base):
    """A titles-file run with article fetching and Gemini replaced by stubs."""

    def _args(self, titles_text):
        tf = self.tmp / "titles.txt"
        tf.write_text(titles_text, encoding="utf-8")
        return argparse.Namespace(
            titles=str(tf), category=None, pageviews_month=None, list=None,
            fact_category=None, limit=None, contact="you@example.com", delay=0.0,
            raw_dir=str(self.tmp / "raw"), review=str(self.review), facts=str(self.facts),
            refetch=False, dry_run=False, model="m", fallback_model="", batch_size=10,
            batch_chars=100_000, llm_delay=0.0, subcategories=False, depth=None,
            max_categories=100)

    def _bodies(self):
        return {"Benjamin Franklin": {"title": "Benjamin Franklin", "text": ARTICLE,
                                      "category": "animals", "requested": ["Benjamin Franklin"]}}

    def _run(self, gemini_result):
        args = self._args("Benjamin Franklin\tanimals\n")
        with mock.patch.object(gr, "load_api_key", return_value="test-key"), \
             mock.patch.object(commands, "WikiClient"), \
             mock.patch.object(gr, "fetch_bodies", return_value=(self._bodies(), [])), \
             mock.patch.object(gr, "call_gemini_with_fallback", side_effect=gemini_result) as g:
            rc = self._quiet(commands.cmd_generate, args)
        return rc, g

    def _good(self, *_a, **_k):
        payload = {"articles": [{"id": gr.slugify("Benjamin Franklin"), "skipped_reason": None,
                                 "facts": [{"fact": GOOD_FACT, "source_sentence": GOOD_SRC}]}]}
        return json.dumps(payload), "gemini-test"

    def test_successful_response_adds_pending_candidate_and_marks_processed(self):
        rc, _ = self._run(self._good)
        self.assertEqual(rc, 0)
        c = json.loads(self.review.read_text())
        self.assertEqual(len(c), 1)
        self.assertEqual(set(c[0]), CANDIDATE_KEYS)
        self.assertEqual(c[0]["status"], "pending")
        self.assertIn("Benjamin Franklin", json.loads((self.tmp / "raw" / "processed.json").read_text()))

    def test_bad_json_adds_nothing_and_is_not_marked_processed(self):
        rc, _ = self._run(lambda *a, **k: ("not json", "gemini-test"))
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.review.read_text()) if self.review.exists() else [], [])
        processed = self.tmp / "raw" / "processed.json"
        self.assertNotIn("Benjamin Franklin", processed.read_text() if processed.exists() else "")

    def test_gemini_giving_up_returns_2_and_marks_nothing(self):
        def give_up(*a, **k):
            raise gemini.GeminiGaveUp("gave up for test")
        rc, _ = self._run(give_up)
        self.assertEqual(rc, 2)
        processed = self.tmp / "raw" / "processed.json"
        self.assertNotIn("Benjamin Franklin", processed.read_text() if processed.exists() else "")

    def test_rerun_skips_processed_titles_and_makes_no_gemini_call(self):
        self._run(self._good)
        rc, g = self._run(self._good)
        self.assertEqual(rc, 0)
        g.assert_not_called()
        self.assertEqual(len(json.loads(self.review.read_text())), 1)


_notify_patch = None


def setUpModule():
    # Silence the real sound for every test in this module (see NotifyInjectionTests).
    global _notify_patch
    _notify_patch = mock.patch.object(commands, "notify")
    _notify_patch.start()


def tearDownModule():
    _notify_patch.stop()


if __name__ == "__main__":
    unittest.main()
