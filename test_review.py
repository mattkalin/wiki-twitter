"""Direct tests for review.py (approve and reject), added in step 6 of the refactor.

The same behaviour is also covered through generate_rewrites (test_characterization.py,
test_generate_rewrites.py). These tests call review.run_approve and review.run_reject
directly, with the article lookup passed in.

No network, no Gemini calls, no real key. Every test uses a temporary folder.
Run: python3 -m unittest -v test_review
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

import categories
import commands
import generate_rewrites as gr
import review
from storage import load_candidates, write_json_atomic
from test_generate_rewrites import ARTICLE, GOOD_FACT, GOOD_SRC

NEW_FACT = "Benjamin Franklin calculated that America's population doubled every 20 years."


def cand(cid, status="pending", category="animals", title=None):
    return {"id": cid, "title": title or "Benjamin Franklin", "category": category,
            "url": f"https://en.wikipedia.org/wiki/{cid}", "fact": GOOD_FACT,
            "source_sentence": GOOD_SRC, "status": status, "model": "test",
            "generated_at": "2026-12-01T00:00:00+00:00"}


class ReviewTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.review = self.tmp / "candidates.json"
        self.facts = self.tmp / "facts.json"
        self.raw = self.tmp / "raw"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def args(self, ids=(), all_=False, fact=None, cap=None, allow_year=False):
        return argparse.Namespace(ids=list(ids), all=all_, review=str(self.review),
                                  facts=str(self.facts), max_per_category=cap, fact=fact,
                                  allow_year=allow_year, raw_dir=str(self.raw))

    def approve(self, args, find_article=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            review.run_approve(args, find_article if find_article is not None else (lambda *a: None))
        return out.getvalue(), err.getvalue()

    def reject(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            review.run_reject(args)
        return out.getvalue(), err.getvalue()

    def statuses(self):
        return {c["id"]: c["status"] for c in load_candidates(self.review)}

    def facts_now(self):
        return json.loads(self.facts.read_text(encoding="utf-8")) if self.facts.exists() else None


class ApproveByIdTests(ReviewTestBase):
    def test_approve_by_id_adds_fact_and_marks_approved(self):
        write_json_atomic(self.review, [cand("a-1")])
        out, _ = self.approve(self.args(["a-1"]))
        self.assertEqual(self.statuses(), {"a-1": "approved"})
        facts = self.facts_now()
        self.assertEqual([f["id"] for f in facts], ["a-1"])
        self.assertEqual(set(facts[0]), {"id", "category", "fact", "source_sentence", "title", "url"})
        self.assertIn("Added 1", out)

    def test_approve_refuses_uncategorized_candidate_by_id(self):
        write_json_atomic(self.review, [cand("a-1", category=None)])
        _, err = self.approve(self.args(["a-1"]))
        self.assertIn("missing category", err)
        self.assertEqual(self.statuses(), {"a-1": "pending"})
        self.assertEqual(self.facts_now(), [])

    def test_approve_refuses_rejected_candidate(self):
        write_json_atomic(self.review, [cand("a-1", status="rejected")])
        _, err = self.approve(self.args(["a-1"]))
        self.assertIn("was rejected; not approving", err)
        self.assertEqual(self.statuses(), {"a-1": "rejected"})

    def test_unknown_id_is_reported_and_nothing_is_added(self):
        write_json_atomic(self.review, [cand("a-1")])
        _, err = self.approve(self.args(["nope-9"]))
        self.assertIn("unknown id: nope-9", err)
        self.assertEqual(self.statuses(), {"a-1": "pending"})

    def test_already_in_facts_is_skipped_but_marked_approved(self):
        write_json_atomic(self.review, [cand("a-1")])
        write_json_atomic(self.facts, [{"id": "a-1", "category": "animals", "fact": "x",
                                        "source_sentence": "x", "title": "t", "url": "u"}])
        out, _ = self.approve(self.args(["a-1"]))
        self.assertIn("skipping duplicate", out)
        self.assertEqual(self.statuses(), {"a-1": "approved"})
        self.assertEqual(len(self.facts_now()), 1)

    def test_max_per_category_refuses_past_the_cap(self):
        write_json_atomic(self.review, [cand("a-1"), cand("a-2")])
        self.approve(self.args(["a-1"], cap=1))
        _, err = self.approve(self.args(["a-2"], cap=1))
        self.assertIn("already at --max-per-category 1", err)
        self.assertEqual(self.statuses(), {"a-1": "approved", "a-2": "pending"})

    def test_refused_ids_still_write_an_empty_facts_file(self):
        write_json_atomic(self.review, [cand("a-1", status="rejected")])
        self.approve(self.args(["a-1"]))
        self.assertEqual(self.facts_now(), [])


class ApproveAllTests(ReviewTestBase):
    def test_all_approves_categorized_pending_and_skips_uncategorized_and_rejected(self):
        write_json_atomic(self.review, [cand("a-1"), cand("b-1", category=None),
                                        cand("c-1", status="rejected")])
        _, err = self.approve(self.args(all_=True))
        self.assertEqual(self.statuses(), {"a-1": "approved", "b-1": "pending", "c-1": "rejected"})
        self.assertIn("missing category", err)
        self.assertEqual([f["id"] for f in self.facts_now()], ["a-1"])

    def test_all_with_no_pending_candidates_prints_a_message_and_writes_nothing(self):
        write_json_atomic(self.review, [cand("a-1", status="approved")])
        out, _ = self.approve(self.args(all_=True))
        self.assertIn("No candidate ids given", out)
        self.assertFalse(self.facts.exists())


class RejectTests(ReviewTestBase):
    def test_reject_by_id_marks_rejected_and_writes_no_facts_file(self):
        write_json_atomic(self.review, [cand("a-1")])
        out, _ = self.reject(self.args(["a-1"]))
        self.assertEqual(self.statuses(), {"a-1": "rejected"})
        self.assertFalse(self.facts.exists())
        self.assertIn("Rejected 1 candidate(s)", out)

    def test_reject_all_changes_only_pending_candidates(self):
        write_json_atomic(self.review, [cand("a-1"), cand("b-1", status="approved"),
                                        cand("c-1", category=None)])
        self.reject(self.args(all_=True))
        self.assertEqual(self.statuses(), {"a-1": "rejected", "b-1": "approved", "c-1": "rejected"})


class FactRewriteTests(ReviewTestBase):
    def test_fact_rewrite_uses_the_injected_article_lookup(self):
        write_json_atomic(self.review, [cand("benjamin-franklin-1")])
        lookup = mock.Mock(return_value=ARTICLE)
        self.approve(self.args(["benjamin-franklin-1"], fact=NEW_FACT), find_article=lookup)
        lookup.assert_called_once_with(self.raw, "Benjamin Franklin")
        c = load_candidates(self.review)[0]
        self.assertEqual(c["status"], "approved")
        self.assertEqual(c["fact"], NEW_FACT)
        self.assertEqual(c["original_fact"], GOOD_FACT)
        self.assertEqual(self.facts_now()[0]["fact"], NEW_FACT)

    def test_fact_rewrite_refused_when_no_article_text_is_found(self):
        write_json_atomic(self.review, [cand("benjamin-franklin-1")])
        _, err = self.approve(self.args(["benjamin-franklin-1"], fact=NEW_FACT),
                              find_article=lambda raw, title: None)
        self.assertIn("no cached article text", err)
        self.assertEqual(self.statuses(), {"benjamin-franklin-1": "pending"})
        self.assertEqual(self.facts_now(), [])  # approve always writes facts.json, even when empty

    def test_fact_rewrite_that_fails_verification_is_refused(self):
        write_json_atomic(self.review, [cand("benjamin-franklin-1")])
        bad = "Benjamin Franklin calculated that America's population doubled every 40 years."
        _, err = self.approve(self.args(["benjamin-franklin-1"], fact=bad),
                              find_article=lambda raw, title: ARTICLE)
        self.assertIn("replacement fact fails checks", err)
        self.assertEqual(self.statuses(), {"benjamin-franklin-1": "pending"})

    def test_fact_needs_exactly_one_candidate_id(self):
        write_json_atomic(self.review, [cand("a-1"), cand("a-2")])
        _, err = self.approve(self.args(["a-1", "a-2"], fact=NEW_FACT))
        self.assertIn("--fact needs exactly one candidate id", err)
        self.assertEqual(self.statuses(), {"a-1": "pending", "a-2": "pending"})

    def test_fact_cannot_change_an_already_approved_candidate(self):
        write_json_atomic(self.review, [cand("a-1", status="approved")])
        _, err = self.approve(self.args(["a-1"], fact=NEW_FACT),
                              find_article=lambda raw, title: ARTICLE)
        self.assertIn("is already approved; --fact cannot change it", err)


class CategoryHelperTests(unittest.TestCase):
    def test_review_uses_the_check_category_from_categories(self):
        self.assertIs(gr.check_category, categories.check_category)

    def test_check_category_rejects_missing_and_unknown(self):
        with self.assertRaisesRegex(ValueError, "missing category"):
            categories.check_category(None)
        with self.assertRaisesRegex(ValueError, "bad category"):
            categories.check_category("Not A Slug")
        # A well-formed new name passes approval; the new-category gate ran at generate time.
        self.assertEqual(categories.check_category("not-a-category"), "not-a-category")
        self.assertEqual(categories.check_category("animals"), "animals")


class WrapperTests(unittest.TestCase):
    def test_generate_rewrites_wrappers_delegate_to_review(self):
        with mock.patch.object(review, "_set_status_and_maybe_publish") as s:
            commands.cmd_reject(argparse.Namespace())
            s.assert_called_once()
            self.assertEqual(s.call_args[1]["approve"], False)


if __name__ == "__main__":
    unittest.main()
