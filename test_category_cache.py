"""Category cache: one cache file per category, shared by walks, --category and list
filters. No network: a fake client counts category requests.

Run: python3 -m unittest -v test_category_cache
"""
import argparse
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import generate_rewrites as gr
from test_generate_rewrites import PLAN_PAGES, PLAN_REDIRECTS, PLAN_WIKITEXT, _ListWiki

MEMBERS = {"Category:Members": ["Alpha", "Target"], "Category:Popes": ["Pius XII", "John Paul II"]}


class CountingWiki(_ListWiki):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.category_requests = []

    def get(self, url, params=None, retries=5):
        if params and params.get("list") == "categorymembers":
            self.category_requests.append(params["cmtitle"])
        return super().get(url, params, retries)


class CategoryCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.raw = self.tmp / "raw"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _plan(self, wiki, use_cache=True):
        with contextlib.redirect_stdout(io.StringIO()):
            return gr.plan_list(wiki, "List of Fake", "animals", self.raw, use_cache=use_cache,
                                member_of=["Category:Members"], strategy="all")

    def _pick(self, wiki, **kw):
        ns = dict(titles=None, category="Category:Popes", pageviews_month=None, list=None,
                  fact_category="popes", limit=None, subcategories=False, depth=None,
                  max_categories=100, refetch=False)
        ns.update(kw)
        with contextlib.redirect_stdout(io.StringIO()):
            return gr.pick_titles(argparse.Namespace(**ns), wiki, self.raw)

    def test_member_of_filter_reads_the_category_from_cache_on_second_run(self):
        wiki = CountingWiki(PLAN_WIKITEXT, pages=PLAN_PAGES, redirects=PLAN_REDIRECTS, members=MEMBERS)
        first = self._plan(wiki)
        wiki.category_requests.clear()
        second = self._plan(wiki)
        self.assertEqual(wiki.category_requests, [])
        self.assertEqual(first[1]["new"], second[1]["new"])

    def test_refetch_bypasses_the_category_cache(self):
        wiki = CountingWiki(PLAN_WIKITEXT, pages=PLAN_PAGES, redirects=PLAN_REDIRECTS, members=MEMBERS)
        self._plan(wiki)
        wiki.category_requests.clear()
        self._plan(wiki, use_cache=False)
        self.assertEqual(wiki.category_requests, ["Category:Members"])

    def test_category_flag_reads_from_cache_on_second_run(self):
        wiki = CountingWiki(PLAN_WIKITEXT, members=MEMBERS)
        first = self._pick(wiki)
        wiki.category_requests.clear()
        second = self._pick(wiki)
        self.assertEqual(wiki.category_requests, [])
        self.assertEqual(first, second)
        self.assertEqual(set(first), {"Pius XII", "John Paul II"})

    def test_category_flag_with_refetch_asks_wikipedia_again(self):
        wiki = CountingWiki(PLAN_WIKITEXT, members=MEMBERS)
        self._pick(wiki)
        wiki.category_requests.clear()
        self._pick(wiki, refetch=True)
        self.assertEqual(wiki.category_requests, ["Category:Popes"])

    def test_one_cache_file_per_category_shared_by_both_paths(self):
        wiki = CountingWiki(PLAN_WIKITEXT, pages=PLAN_PAGES, redirects=PLAN_REDIRECTS, members=MEMBERS)
        self._plan(wiki)                  # caches Category:Members
        self._pick(wiki, category="Category:Members", fact_category="animals")  # same category
        files = sorted(p.name for p in (self.raw / "categories").glob("*.json"))
        self.assertEqual(len(files), 1, files)
        self.assertEqual(wiki.category_requests, ["Category:Members"])

    def test_old_category_raw_dump_is_no_longer_written(self):
        wiki = CountingWiki(PLAN_WIKITEXT, members=MEMBERS)
        self._pick(wiki)
        self.assertEqual(list(self.raw.glob("category-*.json")), [])


if __name__ == "__main__":
    unittest.main()
