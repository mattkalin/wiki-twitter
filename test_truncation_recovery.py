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


def _titles(n):
    return [f"Invented Title {i:02d}" for i in range(1, n + 1)]


def _full(titles):
    return json.dumps({"articles": [_art(t) for t in titles]})


def _cut_after(titles):
    """A reply with complete articles for titles, then cut off inside one more article."""
    return _full(titles)[:-2] + ', {"id": "invented-cut", "facts": [{"fact": "Invented fact.", '


class TitlesLoop(_LoopBase):
    """Loop tests on a chosen list of invented titles, one planned batch per batch_size slice."""
    names = (ALPHA, BETA)
    batch_size = 2

    def setUp(self):
        super().setUp()
        self.titles.write_text("".join(f"{t}\tanimals\n" for t in self.names), encoding="utf-8")

    def _args(self):
        args = super()._args()
        args.batch_size = self.batch_size
        return args

    def _bodies(self):
        return {t: {"title": t, "text": ARTICLE, "category": "animals", "requested": [t]}
                for t in self.names}



class TruncatedBatchLoop(TitlesLoop):
    names = tuple(_titles(8))
    batch_size = 6  # planned batches: [T1..T6] and [T7 T8]
    T = names

    def test_unanswered_articles_fill_room_in_the_last_batch_and_the_rest_are_deferred(self):
        # Batch 1 is cut off after T1, so T2..T6 are unanswered. The last batch has room for
        # four more: T2..T5 are added, T6 does not fit and is deferred (one article, below 12).
        # The merged batch has six articles, so it is sent.
        rc, g = self._run([(_cut_after([self.T[0]]), "m"),
                           (_full([self.T[6], self.T[7], self.T[1], self.T[2], self.T[3], self.T[4]]), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)  # no separate retry request
        second_prompt = g.call_args_list[1][0][4]
        self.assertIn(self.T[1], second_prompt)
        self.assertNotIn(self.T[5], second_prompt)
        self.assertEqual(self._processed(), {self.T[0]} | set(self.T[1:5]) | {self.T[6], self.T[7]})
        self.assertEqual(len(self._events("batch_merged")), 1)
        self.assertEqual(self._events("batch_deferred")[0]["titles"], [self.T[5]])
        self.assertEqual(len(self._events("batch_requeued")), 0)

    def test_cut_off_merged_batch_defers_its_unanswered_articles_with_no_further_retry(self):
        # Batch 1 is cut off after T1; four articles are merged into the last batch, which is
        # sent (six articles) and cut off after T7. T8 and T2..T5 are unanswered and deferred.
        rc, g = self._run([(_cut_after([self.T[0]]), "m"), (_cut_after([self.T[6]]), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)  # no third request
        self.assertEqual(self._processed(), {self.T[0], self.T[6]})
        self.assertEqual(len(self._events("batch_unfinished")), 1)
        self.assertEqual(set(self._events("batch_unfinished")[0]["titles"]),
                         {self.T[7], self.T[1], self.T[2], self.T[3], self.T[4]})
        self.assertEqual(len(self._events("batch_requeued")), 0)


class LastBatchCutOff(TitlesLoop):
    names = tuple(_titles(12))
    batch_size = 6  # planned batches: [T1..T6] and [T7..T12]
    T = names

    def test_cut_off_in_the_last_batch_defers_when_too_few_are_left(self):
        # Cut off after T7 in the last batch: T8..T12 are unanswered, five is below the minimum of 12.
        rc, g = self._run([(_full(list(self.T[:6])), "m"), (_cut_after([self.T[6]]), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)
        self.assertEqual(self._processed(), set(self.T[:7]))
        ev = self._events("batch_deferred")
        self.assertEqual(len(ev), 1)
        self.assertEqual(set(ev[0]["titles"]), set(self.T[7:]))
        self.assertEqual(ev[0]["reason"], "no later batch")


class SmallLastBatch(TitlesLoop):
    def test_last_batch_of_five_or_fewer_is_skipped_and_left_unprocessed(self):
        self.names = tuple(_titles(11))  # [T1..T6] and [T7..T11]: last batch has five
        self.batch_size = 6
        self.setUp()
        rc, g = self._run([(_full(list(self.names[:6])), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 1)  # the small last batch is never sent
        self.assertEqual(self._processed(), set(self.names[:6]))
        ev = self._events("batch_skipped_small")
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["titles"], list(self.names[6:]))

    def test_last_batch_of_six_is_sent(self):
        self.names = tuple(_titles(12))  # two full batches of six
        self.batch_size = 6
        self.setUp()
        rc, g = self._run([(_full(list(self.names[:6])), "m"), (_full(list(self.names[6:])), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)
        self.assertEqual(self._events("batch_skipped_small"), [])

    def test_a_single_batch_run_is_never_skipped(self):
        self.names = tuple(_titles(3))  # one batch of three: the first batch is not skipped
        self.batch_size = 3
        self.setUp()
        rc, g = self._run([(_full(list(self.names)), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 1)
        self.assertEqual(self._processed(), set(self.names))


class StandaloneRetryThreshold(TitlesLoop):
    names = tuple(_titles(13))
    batch_size = 13  # one planned batch of 13

    def test_twelve_or_more_leftover_with_no_later_batch_get_one_standalone_retry(self):
        rc, g = self._run([(_cut_after([self.names[0]]), "m"),
                           (_full(list(self.names[1:])), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)
        self.assertEqual(self._processed(), set(self.names))
        self.assertEqual(len(self._events("batch_requeued")), 1)
        self.assertEqual(len(self._events("batch_deferred")), 0)

    def test_standalone_retry_cut_off_again_is_deferred_with_no_third_request(self):
        rc, g = self._run([(_cut_after([self.names[0]]), "m"),
                           (_cut_after([self.names[1]]), "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 2)
        self.assertEqual(self._processed(), {self.names[0], self.names[1]})
        self.assertEqual(len(self._events("batch_unfinished")), 1)


class BelowThresholdDefers(TitlesLoop):
    names = (ALPHA, BETA)
    batch_size = 2

    def test_single_leftover_article_below_the_minimum_is_deferred_not_sent(self):
        rc, g = self._run([(CUT_AFTER_ALPHA, "m")])
        self.assertEqual(rc, 0)
        self.assertEqual(g.call_count, 1)  # no Gemini request for one article
        self.assertEqual(self._processed(), {ALPHA})
        self.assertEqual(self._candidate_titles(), {ALPHA})
        ev = self._events("batch_deferred")
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["titles"], [BETA])
        self.assertEqual(ev[0]["reason"], "no later batch")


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
