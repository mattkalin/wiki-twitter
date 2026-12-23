"""Tests for the approve/reject log (review/status-log.jsonl).

Run: python3 -m unittest -v test_status_log
No network, no Gemini. Every test uses a temporary folder.
"""
import argparse
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import review
from test_review import cand
from storage import write_json_atomic


class StatusLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.review = self.tmp / "review" / "candidates.json"
        self.facts = self.tmp / "facts.json"
        self.log = self.tmp / "review" / review.STATUS_LOG_NAME
        self.review.parent.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def args(self, ids, **extra):
        base = dict(review=str(self.review), facts=str(self.facts), ids=ids,
                    all=False, fact=None, max_per_category=None,
                    raw_dir=str(self.tmp / "raw"), allow_year=False)
        base.update(extra)
        return argparse.Namespace(**base)

    def rows(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_reject_logs_pending_to_rejected(self):
        write_json_atomic(self.review, [cand("a-1"), cand("b-1")])
        review.run_reject(self.args(["a-1"]))
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "a-1")
        self.assertEqual((rows[0]["from"], rows[0]["to"]), ("pending", "rejected"))
        self.assertEqual(rows[0]["command"], "reject")

    def test_approve_logs_status_change_and_fact_added(self):
        write_json_atomic(self.review, [cand("a-1")])
        review.run_approve(self.args(["a-1"]), find_article=lambda *a: None)
        kinds = [(r["id"], r.get("to"), r.get("event")) for r in self.rows()]
        self.assertIn(("a-1", "approved", None), kinds)
        self.assertIn(("a-1", None, "added_to_facts"), kinds)

    def test_already_live_skip_logs_status_change_only(self):
        write_json_atomic(self.review, [cand("a-1")])
        write_json_atomic(self.facts, [{"id": "a-1", "category": "animals", "fact": "x",
                                        "source_sentence": "x", "title": "t", "url": "u"}])
        review.run_approve(self.args(["a-1"]), find_article=lambda *a: None)
        rows = self.rows()
        self.assertEqual([(r["from"], r["to"]) for r in rows], [("pending", "approved")])
        self.assertFalse(any(r.get("event") == "added_to_facts" for r in rows))

    def test_no_change_writes_no_log(self):
        write_json_atomic(self.review, [cand("a-1", status="rejected")])
        review.run_approve(self.args(["a-1"]), find_article=lambda *a: None)
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.log.exists())

    def test_log_appends_across_runs(self):
        write_json_atomic(self.review, [cand("a-1"), cand("b-1")])
        review.run_reject(self.args(["a-1"]))
        review.run_reject(self.args(["b-1"]))
        self.assertEqual([r["id"] for r in self.rows()], ["a-1", "b-1"])


if __name__ == "__main__":
    unittest.main()
