"""Truncated Gemini replies: salvage complete articles, mark only what was answered,
retry the unanswered articles once in the same run. No network, no real key.
Titles and text are invented; GOOD_FACT/GOOD_SRC come from the shared test fixtures.
Run: python3 -m unittest -v test_truncation_recovery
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

import commands
import generate_rewrites as gr
from parse_response import (TruncatedResponseError, batch_marking, parse_articles_response,
                            salvage_complete_articles)
from test_generate_rewrites import ARTICLE, GOOD_FACT, GOOD_SRC

ALPHA, BETA = "Invented Alpha", "Invented Beta"


def _art(title):
    return {"id": gr.slugify(title), "skipped_reason": None,
            "facts": [{"fact": GOOD_FACT, "source_sentence": GOOD_SRC}]}


FULL_ALPHA = json.dumps({"articles": [_art(ALPHA)]})
# Alpha complete, then Beta cut off inside its facts. No closing brackets.
CUT_AFTER_ALPHA = FULL_ALPHA[:-2] + ', {"id": "invented-beta", "facts": [{"fact": "Invented fact.", '
FULL_BETA = json.dumps({"articles": [_art(BETA)]})


class SalvageAndMarking(unittest.TestCase):
    def test_salvage_returns_only_complete_objects(self):
        got = salvage_complete_articles(CUT_AFTER_ALPHA)
        self.assertEqual([a["id"] for a in got], [gr.slugify(ALPHA)])

    def test_salvage_of_text_that_is_not_json_is_none(self):
        self.assertIsNone(salvage_complete_articles("Sorry, I cannot help with that."))

    def test_truncated_error_carries_articles_and_is_a_value_error(self):
        with self.assertRaises(TruncatedResponseError) as cm:
            parse_articles_response(CUT_AFTER_ALPHA)
        self.assertIsInstance(cm.exception, ValueError)
        self.assertEqual([a["id"] for a in cm.exception.articles], [gr.slugify(ALPHA)])
        self.assertIn("reply looks cut off", str(cm.exception))

    def test_truncated_with_nothing_complete_has_empty_articles(self):
        with self.assertRaises(TruncatedResponseError) as cm:
            parse_articles_response('{"articles": [{"id": "invented", "facts": [')
        self.assertEqual(cm.exception.articles, [])

    def test_garbage_is_still_a_plain_value_error(self):
        with self.assertRaises(ValueError) as cm:
            parse_articles_response("Sorry, I cannot help with that.")
        self.assertNotIsInstance(cm.exception, TruncatedResponseError)

    def test_complete_reply_marks_every_article(self):
        mark, unfinished = batch_marking([ALPHA, BETA], [ALPHA], truncated=False)
        self.assertEqual(mark, [ALPHA, BETA])
        self.assertEqual(unfinished, [])

    def test_truncated_reply_marks_only_answered_articles(self):
        mark, unfinished = batch_marking([ALPHA, BETA], [ALPHA], truncated=True)
        self.assertEqual(mark, [ALPHA])
        self.assertEqual(unfinished, [BETA])


class _LoopBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.titles = self.tmp / "titles.txt"
        self.titles.write_text(f"{ALPHA}\tanimals\n{BETA}\tanimals\n", encoding="utf-8")
        self.review = self.tmp / "candidates.json"
        self.facts = self.tmp / "facts.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _args(self):
        return argparse.Namespace(
            titles=str(self.titles), category=None, pageviews_month=None, list=None,
            fact_category=None, limit=None, contact="you@example.com", delay=0.0,
            raw_dir=str(self.tmp / "raw"), review=str(self.review), facts=str(self.facts),
            refetch=False, dry_run=False, model="m", fallback_model="", batch_size=2,
            batch_chars=100_000, llm_delay=0.0, subcategories=False, depth=None,
            max_categories=100)

    def _bodies(self):
        return {t: {"title": t, "text": ARTICLE, "category": "animals", "requested": [t]}
                for t in (ALPHA, BETA)}

    def _run(self, replies):
        with mock.patch.object(gr, "load_api_key", return_value="test-key"), \
             mock.patch.object(commands, "WikiClient"), \
             mock.patch.object(gr, "fetch_bodies", return_value=(self._bodies(), [])), \
             mock.patch.object(gr, "call_gemini_with_fallback", side_effect=replies) as g:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = commands.cmd_generate(self._args())
        return rc, g

    def _processed(self):
        p = self.tmp / "raw" / "processed.json"
        return set(json.loads(p.read_text())) if p.exists() else set()

    def _candidate_titles(self):
        return {c["title"] for c in json.loads(self.review.read_text())} if self.review.exists() else set()

    def _events(self, name):
        log = self.tmp / "raw" / gr.API_LOG_NAME
        rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
        return [r for r in rows if r.get("event") == name]


class TruncatedBatchLoop(_LoopBase):
    def test_retry_finishes_the_unanswered_article_in_the_same_run(self):
        rc, g = self._run([(CUT_AFTER_ALPHA, "m"), (FULL_BETA, "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)
        self.assertEqual(self._processed(), {ALPHA, BETA})
        self.assertEqual(self._candidate_titles(), {ALPHA, BETA})
        self.assertEqual(len(self._events("batch_requeued")), 1)
        retry_prompt = g.call_args_list[1][0][4]
        self.assertIn(BETA, retry_prompt)
        self.assertNotIn(ALPHA, retry_prompt)  # only the unanswered article is resent

    def test_second_cut_off_leaves_the_article_unprocessed_with_no_further_retry(self):
        rc, g = self._run([(CUT_AFTER_ALPHA, "m"), (CUT_AFTER_ALPHA, "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)  # no third request
        self.assertEqual(self._processed(), {ALPHA})  # Beta is not marked processed
        self.assertEqual(self._candidate_titles(), {ALPHA})
        self.assertEqual(len(self._events("batch_unfinished")), 1)

    def test_complete_reply_that_omits_an_article_still_marks_it_processed(self):
        rc, g = self._run([(FULL_ALPHA, "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 1)  # no retry for a complete reply
        self.assertEqual(self._processed(), {ALPHA, BETA})  # existing behaviour, unchanged

    def test_bad_json_that_is_not_truncation_is_not_marked_and_not_retried(self):
        rc, g = self._run([("Sorry, I cannot help with that.", "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 1)
        self.assertEqual(self._processed(), set())


_notify_patch = None


def setUpModule():
    # Silence the real sound for every test in this module (see test_generate_rewrites.py).
    global _notify_patch
    _notify_patch = mock.patch.object(commands, "notify")
    _notify_patch.start()


def tearDownModule():
    _notify_patch.stop()


if __name__ == "__main__":
    unittest.main()
