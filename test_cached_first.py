"""Cached-first sampling: a sampled category run takes cached, unprocessed articles before
uncached ones. Run: python3 -m unittest -v

No network: the Wikipedia call goes to an injected fake, and Gemini is never reached."""
import json
import unittest

from test_sampling import _members, _PagedCategoryWiki

from test_sampling import _SamplingBase


class CachedFirstTests(_SamplingBase):
    def setUp(self):
        super().setUp()
        self.cat = "Category:A"
        self.wiki = lambda n: _PagedCategoryWiki(self.cat, _members(n), page_size=500)

    def _cache(self, titles):
        import generate_rewrites as gr
        for t in titles:
            gr.save_cached_article(self.raw, t, t, "body text", "history")

    def _log_rows(self):
        path = self.raw / "api-log.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if '"category_sample"' in line]

    def test_cached_titles_fill_the_sample_before_uncached(self):
        cached = [f"P{i:03d}" for i in range(30)]          # first 30 cached
        self._cache(cached)
        selected = self._pick(self.wiki(250), limit=50, seed=7, category=self.cat)
        self.assertEqual(len(selected), 50)
        self.assertTrue(set(cached) <= set(selected))      # every cached title is in the sample
        self.assertEqual(len(set(selected) - set(cached)), 20)  # the rest fill the shortfall

    def test_enough_cached_means_no_uncached_titles(self):
        self._cache([f"P{i:03d}" for i in range(80)])
        selected = self._pick(self.wiki(250), limit=50, seed=7, category=self.cat)
        self.assertEqual(len(selected), 50)
        self.assertTrue(set(selected) <= {f"P{i:03d}" for i in range(80)})

    def test_no_cache_behaves_as_before(self):
        selected = self._pick(self.wiki(250), limit=50, seed=7, category=self.cat)
        self.assertEqual(len(selected), 50)

    def test_same_seed_gives_same_cache_first_sample(self):
        self._cache([f"P{i:03d}" for i in range(30)])
        a = self._pick(self.wiki(250), limit=50, seed=11, category=self.cat)
        b = self._pick(self.wiki(250), limit=50, seed=11, category=self.cat)
        self.assertEqual(a, b)

    def test_dry_run_then_live_selection_match_with_same_seed(self):
        # A dry run caches 75 titles; a later live selection with the same seed picks them.
        dry = self._pick(self.wiki(250), limit=75, seed=3, category=self.cat)
        self._cache(dry.keys())
        live = self._pick(self.wiki(250), limit=75, seed=3, category=self.cat)
        self.assertEqual(set(dry), set(live))

    def test_sample_log_records_cached_and_uncached_counts(self):
        self._cache([f"P{i:03d}" for i in range(30)])
        self._pick(self.wiki(250), limit=50, seed=7, category=self.cat)
        row = self._log_rows()[-1]
        self.assertEqual(row["drawn"], 50)
        self.assertEqual(row["drawn_cached"], 30)
        self.assertEqual(row["drawn_uncached"], 20)
        self.assertEqual(row["cached_pool"], 30)


if __name__ == "__main__":
    unittest.main()
