"""Dry run caches articles. Run: python3 -m unittest -v

The fake Wikipedia serves category listings and article extracts. Gemini is never reached,
and no test touches the network."""
import argparse
import contextlib
import hashlib
import io
import json
import unittest
from unittest import mock

import commands
import generate_rewrites as gr
from test_sampling import _members, _PagedCategoryWiki, _SamplingBase


class ArticleWiki(_PagedCategoryWiki):
    """Category listings as in _PagedCategoryWiki, plus article extracts."""
    def __init__(self, cat, members, missing=(), empty=(), redirects=None):
        super().__init__(cat, members, page_size=500)
        self.missing, self.empty, self.redirects = set(missing), set(empty), redirects or {}
        self.article_requests = []

    def get(self, url, params=None, retries=5):
        if params.get("prop") != "extracts|pageprops":
            return super().get(url, params, retries)
        title = params["titles"]
        self.article_requests.append(title)
        if title in self.empty:
            return {"query": {"pages": []}}
        if title in self.missing:
            return {"query": {"pages": [{"title": title, "missing": True}]}}
        name = self.redirects.get(title, title)
        return {"query": {"pages": [{"title": name, "pageid": 1,
                                     "extract": f"Body of {name}. " * 20}],
                          "redirects": [{"from": title, "to": name}] if title in self.redirects else None}}


def _hash_files(paths):
    out = {}
    for p in paths:
        out[str(p)] = hashlib.sha1(p.read_bytes()).hexdigest() if p.exists() else None
    return out


class DryRunCacheTests(_SamplingBase):
    def setUp(self):
        super().setUp()
        self.cat = "Category:A"
        self.review = self.raw / "candidates.json"
        self.facts = self.raw / "facts.json"
        self.processed = self.raw / "processed.json"
        self.review.write_text("[]", encoding="utf-8")
        self.facts.write_text("[]", encoding="utf-8")
        self.processed.write_text('["Already done"]', encoding="utf-8")

    def _ns(self, **kw):
        ns = argparse.Namespace(
            titles=None, category=self.cat, pageviews_month=None, list=None,
            fact_category=None, limit=75, contact="you@example.com", delay=0.0,
            raw_dir=str(self.raw), review=str(self.review), facts=str(self.facts),
            refetch=False, dry_run=True, subcategories=False, depth=None,
            max_categories=100, seed=5, model="m", fallback_model="", batch_size=10,
            batch_chars=10000, llm_delay=0.0)
        for k, v in kw.items():
            setattr(ns, k, v)
        return ns

    def _run(self, wiki, **kw):
        out = io.StringIO()
        with mock.patch.object(commands, "WikiClient", return_value=wiki), \
             mock.patch.object(gr, "load_api_key", return_value=None), \
             mock.patch.object(gr, "call_gemini", side_effect=AssertionError("Gemini reached")), \
             mock.patch.object(gr, "call_gemini_with_fallback",
                               side_effect=AssertionError("Gemini reached")), \
             contextlib.redirect_stdout(out):
            rc = commands.cmd_generate(self._ns(**kw))
        return rc, out.getvalue()

    def _state_files(self):
        return [self.review, self.facts, self.processed]

    def test_dry_run_downloads_and_caches_exactly_the_limit(self):
        wiki = ArticleWiki(self.cat, _members(250))
        rc, text = self._run(wiki, limit=75)
        self.assertEqual(rc, 0)
        self.assertEqual(len(wiki.article_requests), 75)
        self.assertEqual(len(list((self.raw / "articles").glob("*.txt"))), 75)
        self.assertIn("Dry run: 75 articles selected. 0 already cached, 75 fetched, 0 not cached",
                      text)
        self.assertIn("No Gemini calls", text)

    def test_second_dry_run_is_all_cache_hits(self):
        wiki = ArticleWiki(self.cat, _members(250))
        self._run(wiki, limit=75)
        wiki.article_requests.clear()
        rc, text = self._run(wiki, limit=75, seed=5)
        self.assertEqual(rc, 0)
        self.assertEqual(wiki.article_requests, [])
        self.assertIn("75 already cached, 0 fetched", text)

    def test_live_selection_with_same_seed_reads_only_the_cache(self):
        wiki = ArticleWiki(self.cat, _members(250))
        self._run(wiki, limit=75, seed=9)
        wiki.article_requests.clear()
        args = self._ns(dry_run=False, seed=9, limit=75)
        selected = gr.pick_titles(args, wiki, self.raw, frozenset())
        bodies, skips = gr.fetch_bodies(wiki, list(selected), self.raw, selected,
                                        use_cache=True)
        self.assertEqual(wiki.article_requests, [])
        self.assertEqual(len(bodies), 75)
        self.assertEqual(skips, [])

    def test_state_files_are_untouched_by_a_dry_run(self):
        before = _hash_files(self._state_files())
        self._run(ArticleWiki(self.cat, _members(250)), limit=75)
        self.assertEqual(_hash_files(self._state_files()), before)

    def test_missing_page_is_reported_and_not_cached(self):
        members = _members(20)
        wiki = ArticleWiki(self.cat, members, missing={"P003"})
        rc, text = self._run(wiki, limit=20, seed=1)
        self.assertEqual(rc, 0)
        self.assertIn("1 not cached", text)
        self.assertFalse(gr.article_cache_path(self.raw, "P003").exists())
        wiki.article_requests.clear()
        self._run(wiki, limit=20, seed=1)
        self.assertEqual(wiki.article_requests, ["P003"])   # retried on the next run

    def test_page_with_no_text_is_not_cached_as_empty(self):
        wiki = ArticleWiki(self.cat, _members(10), empty={"P002"})
        self._run(wiki, limit=10, seed=1)
        self.assertFalse(gr.article_cache_path(self.raw, "P002").exists())
        self.assertTrue((self.raw / "skips.jsonl").exists())

    def test_redirect_is_cached_under_the_requested_title(self):
        members = _members(3)
        wiki = ArticleWiki(self.cat, members, redirects={"P001": "Real Target"})
        self._run(wiki, limit=3, seed=1)
        cached = gr.load_cached_article(self.raw, "P001")
        self.assertIsNotNone(cached)
        self.assertEqual(cached[0], "Real Target")
        self.assertIn("Body of Real Target", cached[1])

    def test_run_is_logged_with_counts_and_titles(self):
        self._run(ArticleWiki(self.cat, _members(250)), limit=75, seed=5)
        rows = [json.loads(l) for l in (self.raw / "api-log.jsonl").read_text(encoding="utf-8").splitlines()]
        dry = [r for r in rows if r["event"] == "cache_dry_run"]
        self.assertEqual(len(dry), 1)
        self.assertEqual(dry[0]["selected"], 75)
        self.assertEqual(dry[0]["fetched"], 75)
        self.assertEqual(len(dry[0]["titles"]), 75)
        self.assertTrue(any(r["event"] == "category_sample" and r["seed"] == 5 for r in rows))

    def test_dry_run_log_names_its_root_category(self):
        wiki = ArticleWiki(self.cat, _members(20))
        self._run(wiki, limit=20, seed=1, subcategories=True, depth=1)
        rows = [json.loads(l) for l in (self.raw / "api-log.jsonl").read_text().splitlines()]
        dry = [r for r in rows if r["event"] == "cache_dry_run"][-1]
        self.assertEqual(dry["roots"], [self.cat])
        self.assertTrue(dry["subcategories"])
        self.assertEqual(dry["depth"], 1)
        self.assertEqual(len(dry["titles"]), 20)


if __name__ == "__main__":
    unittest.main()
