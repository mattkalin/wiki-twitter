"""Tests for random sampling in --category and fact-category runs. Run: python3 -m unittest -v

No network: every Wikipedia call goes to an injected fake, and Gemini is never reached."""
import argparse
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import commands
import generate_rewrites as gr
from test_generate_rewrites import _CategoryWiki, _restore_history, TREE


def _members(n, ns=0, prefix="P"):
    return [{"ns": ns, "title": f"{prefix}{i:03d}"} for i in range(n)]


class _PagedCategoryWiki:
    """Fake MediaWiki that serves one category's members in pages of `page_size` and
    returns a continue token, like the real API when a category has more than one page."""
    def __init__(self, cat, members, page_size=200):
        self.cat, self.members, self.page_size = cat, members, page_size
        self.requests = 0

    def get(self, url, params=None, retries=5):
        self.requests += 1
        if params.get("cmtitle") != self.cat:
            return {"query": {"categorymembers": []}}
        start = int(params.get("cmcontinue", "0") or 0)
        page = self.members[start:start + self.page_size]
        data = {"query": {"categorymembers": page}}
        if start + self.page_size < len(self.members):
            data["continue"] = {"cmcontinue": str(start + self.page_size), "continue": "-||"}
        return data


class _SamplingBase(unittest.TestCase):
    def setUp(self):
        self.raw = Path(tempfile.mkdtemp())
        self._saved = gr.CATEGORY_SOURCES.get("history")
        gr.CATEGORY_SOURCES["history"] = ["Category:A"]

    def tearDown(self):
        _restore_history(self._saved)

    def _args(self, **kw):
        a = argparse.Namespace(
            titles=None, category=None, pageviews_month=None, list=None,
            fact_category="history", depth=None, limit=None, subcategories=False,
            max_categories=100, raw_dir=str(self.raw), refetch=False, seed=None)
        for k, v in kw.items():
            setattr(a, k, v)
        return a

    def _pick(self, wiki, out=None, exclude=frozenset(), **kw):
        buf = out if out is not None else io.StringIO()
        with contextlib.redirect_stdout(buf):
            return gr.pick_titles(self._args(**kw), wiki, self.raw, exclude=exclude)


class CategorySampleTests(_SamplingBase):
    def setUp(self):
        super().setUp()
        self.cat = "Category:A"
        self.wiki = lambda n: _PagedCategoryWiki(self.cat, _members(n), page_size=500)

    def test_sample_has_limit_titles_no_repeats_all_from_category(self):
        selected = self._pick(self.wiki(250), limit=100, seed=7, subcategories=False,
                              category=self.cat)
        self.assertEqual(len(selected), 100)
        self.assertEqual(len(set(selected)), 100)
        self.assertTrue(set(selected) <= {f"P{i:03d}" for i in range(250)})

    def test_category_smaller_than_limit_takes_all_and_does_not_sample(self):
        out = io.StringIO()
        selected = self._pick(self.wiki(30), out=out, limit=100, category=self.cat)
        self.assertEqual(len(selected), 30)
        self.assertNotIn("Random sample", out.getvalue())

    def test_category_equal_to_limit_takes_all(self):
        out = io.StringIO()
        selected = self._pick(self.wiki(50), out=out, limit=50, category=self.cat)
        self.assertEqual(len(selected), 50)
        self.assertNotIn("Random sample", out.getvalue())

    def test_same_seed_gives_same_sample(self):
        first = self._pick(self.wiki(300), limit=40, seed=123, category=self.cat)
        second = self._pick(self.wiki(300), limit=40, seed=123, category=self.cat)
        self.assertEqual(first, second)

    def test_different_seeds_usually_give_different_samples(self):
        a = self._pick(self.wiki(300), limit=40, seed=1, category=self.cat)
        b = self._pick(self.wiki(300), limit=40, seed=2, category=self.cat)
        self.assertNotEqual(a, b)

    def test_unseeded_run_still_right_size_and_logs_a_seed(self):
        out = io.StringIO()
        selected = self._pick(self.wiki(300), out=out, limit=25, category=self.cat)
        self.assertEqual(len(selected), 25)
        self.assertEqual(len(set(selected)), 25)
        text = out.getvalue()
        self.assertIn("Random sample: 25 of 300", text)
        self.assertIn("chosen at random", text)
        log = (self.raw / gr.API_LOG_NAME).read_text(encoding="utf-8")
        self.assertIn('"event": "category_sample"', log)
        self.assertIn('"seed_given": false', log)

    def test_printed_seed_reproduces_the_unseeded_run(self):
        out = io.StringIO()
        first = self._pick(self.wiki(300), out=out, limit=25, category=self.cat)
        seed = int(out.getvalue().split("(seed ")[1].split(",")[0].split(")")[0])
        again = self._pick(self.wiki(300), limit=25, seed=seed, category=self.cat)
        self.assertEqual(first, again)

    def test_seeded_run_logs_the_given_seed(self):
        self._pick(self.wiki(300), limit=25, seed=99, category=self.cat)
        log = (self.raw / gr.API_LOG_NAME).read_text(encoding="utf-8")
        self.assertIn('"seed": 99', log)
        self.assertIn('"seed_given": true', log)

    def test_sample_spans_both_continuation_pages(self):
        # 400 members across two pages (200 each by default). A sample of 100 drawn from
        # all of them must reach past the first page, which an alphabetical first-N
        # rule or a first-page-only fetch would never do.
        wiki = _PagedCategoryWiki(self.cat, _members(400), page_size=200)
        selected = self._pick(wiki, limit=100, seed=5, category=self.cat)
        self.assertGreaterEqual(wiki.requests, 2)
        self.assertTrue(any(int(t[1:]) >= 200 for t in selected),
                        "sample came only from the first page")

    def test_non_article_members_are_excluded_before_sampling(self):
        members = _members(60) + [{"ns": 6, "title": f"File:F{i}.jpg"} for i in range(60)]
        wiki = _PagedCategoryWiki(self.cat, members, page_size=500)
        selected = self._pick(wiki, limit=20, seed=3, category=self.cat)
        self.assertEqual(len(selected), 20)
        self.assertTrue(all(t.startswith("P") for t in selected))

    def test_processed_titles_are_not_in_sample(self):
        excluded = {f"P{i:03d}" for i in range(0, 100)}
        out = io.StringIO()
        selected = self._pick(self.wiki(150), out=out, exclude=excluded, limit=30,
                              seed=11, category=self.cat)
        self.assertEqual(len(selected), 30)
        self.assertTrue(set(selected).isdisjoint(excluded))
        self.assertIn("Random sample: 30 of 50 unprocessed", out.getvalue())

    def test_pool_smaller_than_limit_after_exclusion_takes_all_unprocessed(self):
        excluded = {f"P{i:03d}" for i in range(0, 45)}
        selected = self._pick(self.wiki(50), exclude=excluded, limit=20, category=self.cat)
        self.assertEqual(sorted(selected), [f"P{i:03d}" for i in range(45, 50)])

    def test_fact_category_walk_is_sampled_too(self):
        selected = self._pick(_CategoryWiki(TREE), limit=2, seed=4, subcategories=True)
        self.assertEqual(len(selected), 2)
        self.assertTrue(set(selected) <= {"P1", "P2", "P3", "P4"})

    def test_titles_source_keeps_first_n_order(self):
        # --titles is not a category source: its order is kept, nothing is sampled.
        titles_file = self.raw / "t.txt"
        titles_file.write_text("\n".join(f"Title {i}\thistory" for i in range(10)), encoding="utf-8")
        out = io.StringIO()
        selected = self._pick(_PagedCategoryWiki(self.cat, []), out=out,
                              titles=str(titles_file), limit=3)
        self.assertEqual(list(selected), ["Title 0", "Title 1", "Title 2"])
        self.assertNotIn("Random sample", out.getvalue())

    def test_no_real_network_when_fake_client_injected(self):
        wiki = _PagedCategoryWiki(self.cat, _members(300), page_size=500)
        with mock.patch("requests.get", side_effect=AssertionError("network used")):
            self._pick(wiki, limit=10, seed=8, category=self.cat)


class CategoryDryRunTests(_SamplingBase):
    def setUp(self):
        super().setUp()
        self.cat = "Category:A"

    def _ns(self, **kw):
        ns = argparse.Namespace(
            titles=None, category=self.cat, pageviews_month=None, list=None,
            fact_category=None, limit=10, contact="you@example.com", delay=0.0,
            raw_dir=str(self.raw), review=str(self.raw / "candidates.json"),
            facts=str(self.raw / "facts.json"), refetch=False, dry_run=True,
            subcategories=False, depth=None, max_categories=100, seed=21,
            model="m", fallback_model="", batch_size=10, batch_chars=10000,
            llm_delay=0.0)
        for k, v in kw.items():
            setattr(ns, k, v)
        return ns

    def test_dry_run_prints_sample_and_makes_no_gemini_or_article_calls(self):
        wiki = _PagedCategoryWiki(self.cat, _members(80), page_size=500)
        out = io.StringIO()
        with mock.patch.object(commands, "WikiClient", return_value=wiki), \
             mock.patch.object(gr, "load_api_key", return_value=None), \
             mock.patch.object(gr, "call_gemini_with_fallback",
                               side_effect=AssertionError("Gemini reached in dry run")) as gemini, \
             mock.patch.object(gr, "fetch_bodies",
                               side_effect=AssertionError("article text fetched")) as bodies, \
             contextlib.redirect_stdout(out):
            rc = commands.cmd_generate(self._ns())
        self.assertEqual(rc, 0)
        gemini.assert_not_called()
        bodies.assert_not_called()
        text = out.getvalue()
        self.assertIn("Dry run: 10 articles would be processed", text)
        printed = [line.split()[0] for line in text.splitlines() if line.startswith("  P")]
        self.assertEqual(len(printed), 10)
        self.assertIn("seed 21", text)
        self.assertFalse((self.raw / "facts.json").exists())

    def test_dry_run_still_refused_for_titles(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stdout(io.StringIO()):
                commands.cmd_generate(self._ns(category=None,
                                               titles=str(self.raw / "t.txt")))


class HelpTests(unittest.TestCase):
    def test_seed_flag_is_in_generate_help(self):
        import cli
        import sys
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["generate_rewrites.py", "generate", "--help"]), \
             contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                cli.main()
        self.assertIn("--seed SEED", out.getvalue())
        self.assertNotIn("--sample", out.getvalue())


if __name__ == "__main__":
    unittest.main()
