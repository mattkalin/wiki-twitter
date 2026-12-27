"""Tests for recover_saved_batch.py. Invented titles and text; temp folders only; no network.
Run: python3 -m unittest -v test_recover_saved_batch
"""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import generate_rewrites as gr
import recover_saved_batch as rsb

CATEGORY = "Category:Former monarchies of Europe"  # a listed category, so it resolves
RUN = "20990101T000000Z"
BATCH = 2
REALM, DUCHY, FIEF = "Invented Realm", "Invented Duchy", "Invented Fief"
REALM_TEXT = "The Invented Realm was a kingdom in an imaginary valley. Its council met twice a year in the old hall."
REALM_SRC = "Its council met twice a year in the old hall."
REALM_FACT = "The Invented Realm's council met twice a year in the old hall."


def _reply():
    good = {"id": gr.slugify(REALM), "skipped_reason": None,
            "facts": [{"fact": REALM_FACT, "source_sentence": REALM_SRC}]}
    bad = {"id": gr.slugify(DUCHY), "skipped_reason": None,
           "facts": [{"fact": "Invented claim.", "source_sentence": "A sentence that is not in the text."}]}
    full = json.dumps({"articles": [good, bad]})
    # Third article cut off mid-object, as in the live failure.
    return full[:-2] + ', {"id": "%s", "facts": [{"fact": "Invented' % gr.slugify(FIEF)


class RecoverSavedBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.raw = self.tmp / "raw"
        self.review = self.tmp / "review" / "candidates.json"
        self.response = self.raw / ("gemini-%s-gemini-3.6-flash-batch0002.txt" % RUN)
        self.raw.mkdir(parents=True)
        self.response.write_text(_reply(), encoding="utf-8")
        log = {"event": "batch_bad_json", "run_id": RUN, "batch": BATCH,
               "titles": [REALM, DUCHY, FIEF]}
        (self.raw / gr.API_LOG_NAME).write_text(json.dumps(log) + "\n", encoding="utf-8")
        gr.save_cached_article(self.raw, REALM, REALM, REALM_TEXT, CATEGORY)
        gr.save_cached_article(self.raw, DUCHY, DUCHY, "The Invented Duchy was a small state.", CATEGORY)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _main(self, *extra, batch=BATCH, response=None):
        argv = ["--response", str(response or self.response), "--run-id", RUN, "--batch", str(batch),
                "--category", CATEGORY, "--raw-dir", str(self.raw), "--review", str(self.review)]
        argv += list(extra)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return rsb.main(argv)

    def _processed(self):
        p = self.raw / "processed.json"
        return set(json.loads(p.read_text())) if p.exists() else set()

    def _candidates(self):
        return json.loads(self.review.read_text()) if self.review.exists() else []

    def test_dry_run_writes_nothing(self):
        self.assertEqual(self._main(), 0)
        self.assertFalse(self.review.exists())
        self.assertFalse((self.raw / "processed.json").exists())

    def test_apply_recovers_complete_articles_only(self):
        self.assertEqual(self._main("--apply"), 0)
        cands = self._candidates()
        self.assertEqual([c["title"] for c in cands], [REALM])
        self.assertEqual(cands[0]["status"], "pending")
        self.assertEqual(cands[0]["category"], gr.resolve_fact_category(CATEGORY))
        # Duchy was answered (its fact was rejected), so it is marked; Fief was cut off, so not.
        self.assertEqual(self._processed(), {REALM, DUCHY})
        self.assertNotIn(FIEF, self._processed())

    def test_apply_logs_the_recovery(self):
        self._main("--apply")
        rows = [json.loads(x) for x in (self.raw / gr.API_LOG_NAME).read_text().splitlines()]
        applied = [r for r in rows if r.get("event") == "recovery_applied"]
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0]["source_run"], RUN)

    def test_rerun_is_idempotent(self):
        self._main("--apply")
        before = self._candidates()
        self.assertEqual(self._main("--apply"), 0)
        self.assertEqual(self._candidates(), before)

    def test_existing_files_are_backed_up_before_writing(self):
        self.review.parent.mkdir(parents=True)
        self.review.write_text(json.dumps([{"id": "old", "title": "Old Article", "status": "pending"}]))
        self._main("--apply")
        backup = self.review.with_name("candidates.before-recovery.json")
        self.assertTrue(backup.exists())
        self.assertEqual(json.loads(backup.read_text())[0]["title"], "Old Article")
        self.assertEqual(len(self._candidates()), 2)

    def test_article_without_cached_text_is_skipped_and_not_marked(self):
        shutil.rmtree(self.raw / "articles")
        gr.save_cached_article(self.raw, DUCHY, DUCHY, "The Invented Duchy was a small state.", CATEGORY)
        self._main("--apply")
        self.assertEqual(self._candidates(), [])
        self.assertNotIn(REALM, self._processed())

    def test_wrong_batch_number_is_refused(self):
        self.assertEqual(self._main("--apply", batch=7), 1)
        self.assertFalse(self.review.exists())

    def test_reply_that_is_not_json_is_refused(self):
        bad = self.raw / "not-json.txt"
        bad.write_text("Sorry, I cannot help with that.", encoding="utf-8")
        self.assertEqual(self._main("--apply", response=bad), 1)


if __name__ == "__main__":
    unittest.main()
