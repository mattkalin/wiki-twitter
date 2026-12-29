"""Category article status report: the 'of which cached' subcount.
Run: python3 -m unittest -v   (no network; invented titles; temp folders only)"""
import json
import tempfile
import unittest
from pathlib import Path

import category_article_status as cas
import generate_rewrites as gr


class CachedSubcountTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.raw = Path(self._tmp.name) / "raw"
        self.raw.mkdir()
        self.cat = "Category:Testland"
        # Members: A processed, B cached only, C neither cached nor run, D with facts + cached.
        self.members = {self.cat: {"Alpha", "Beta", "Gamma", "Delta"}}
        for t in ("Alpha", "Beta", "Delta"):
            gr.save_cached_article(self.raw, t, t, "body text", "history")

    def tearDown(self):
        self._tmp.cleanup()

    def _rows(self, with_facts, processed, cached=None):
        if cached is None:
            cached = cas.cached_titles(self.raw, set().union(*self.members.values()))
        return cas.build_rows(self.members, {self.cat}, with_facts, processed, cached)[0]

    def test_cached_not_run_is_counted_once_and_buckets_still_sum(self):
        r = self._rows(with_facts={"Delta"}, processed={"Alpha"})
        self.assertEqual(r["members"], 4)
        self.assertEqual(r["with_facts"], 1)          # Delta
        self.assertEqual(r["processed_no_facts"], 1)  # Alpha
        self.assertEqual(r["not_yet_run"], 2)         # Beta, Gamma
        self.assertEqual(r["with_facts"] + r["processed_no_facts"] + r["not_yet_run"], r["members"])
        self.assertEqual(r["of_which_cached"], 1)     # Beta only

    def test_processed_article_is_never_counted_as_cached_not_run(self):
        r = self._rows(with_facts=set(), processed={"Alpha"})
        self.assertEqual(r["processed_no_facts"], 1)
        self.assertLessEqual(r["of_which_cached"], r["not_yet_run"])
        self.assertEqual(r["of_which_cached"], 2)     # Beta and Delta are cached and not run

    def test_subcount_never_exceeds_not_yet_run(self):
        r = self._rows(with_facts=set(), processed=set())
        self.assertEqual(r["not_yet_run"], 4)
        self.assertEqual(r["of_which_cached"], 3)     # Alpha, Beta, Delta
        self.assertLessEqual(r["of_which_cached"], r["not_yet_run"])

    def test_no_cache_files_gives_zero(self):
        empty = Path(self._tmp.name) / "empty-raw"
        empty.mkdir()
        cached = cas.cached_titles(empty, {"Alpha", "Beta"})
        self.assertEqual(cached, set())
        r = cas.build_rows(self.members, {self.cat}, set(), set(), cached)[0]
        self.assertEqual(r["of_which_cached"], 0)

    def test_unfetched_category_has_no_subcount(self):
        rows = cas.build_rows(self.members, {"Category:Missing"}, set(), set(), set())
        self.assertFalse(rows[0]["fetched"])
        self.assertIsNone(rows[0]["of_which_cached"])

    def test_cache_file_without_title_header_is_not_counted(self):
        path = gr.article_cache_path(self.raw, "Gamma")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("no header here\n---\nbody", encoding="utf-8")
        self.assertNotIn("Gamma", cas.cached_titles(self.raw, {"Gamma"}))

    def test_report_has_column_and_totals(self):
        r = self._rows(with_facts=set(), processed=set())
        out = Path(self._tmp.name) / "report.md"
        cas.write_report(out, [r], "2026-12-29 00:00")
        text = out.read_text(encoding="utf-8")
        self.assertIn("| Of which cached |", text)
        self.assertIn("- Of which cached: 3", text)
        self.assertIn("| Category:Testland | 4 | 0 | 0 | 4 | 3 | 100.0% |", text)

    def test_table_lines_have_cached_column(self):
        r = self._rows(with_facts=set(), processed=set())
        lines = cas.table_lines([r])
        self.assertIn("of which cached", lines[0])
        self.assertIn("3", lines[2])


    def test_cached_highlights_group_ranks_by_cached_count(self):
        def row(name, cached, fetched=True):
            return {"category": name, "fetched": fetched, "members": 10, "not_yet_run": 5,
                    "of_which_cached": cached, "pct_not_yet_run": 50.0}
        rows = [row("B", 2), row("A", 2), row("C", 7), row("D", 0), row("E", 9, fetched=False)]
        top = cas.cached_rows(rows, 2)
        self.assertEqual([r["category"] for r in top], ["C", "A"])  # unfetched E is excluded

    def test_highlights_prints_third_group(self):
        rows = [{"category": "Category:X", "fetched": True, "members": 4, "with_facts": 0,
                 "processed_no_facts": 0, "not_yet_run": 4, "of_which_cached": 3,
                 "pct_not_yet_run": 100.0}]
        text = "\n".join(cas.highlights(rows, 5, Path("r.md")))
        self.assertIn("by cached articles not yet run", text)
        self.assertIn("3 cached  Category:X", text)


class DryRunProvenanceTests(unittest.TestCase):
    """Dry-run provenance (titles a dry run selected for a root) and subtree membership."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.raw = self.base / "raw"
        (self.raw / "categories").mkdir(parents=True)
        self._cat("Category:Root", ["A", "B"], ["Category:Sub1"])
        self._cat("Category:Sub1", ["C", "D"], ["Category:Sub2"])
        self._cat("Category:Sub2", ["E"], [])
        # Cached: A, C, E (and one dry-run title X that is cached but in no walked file).
        for t in ("A", "C", "E", "X"):
            gr.save_cached_article(self.raw, t, t, "body", "history")
        (self.raw / "processed.json").write_text('["C"]', encoding="utf-8")
        self.review = self.base / "candidates.json"
        self.facts = self.base / "facts.json"
        self.review.write_text("[]", encoding="utf-8")
        self.facts.write_text("[]", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _cat(self, name, pages, subs):
        slug = name.split(":", 1)[1].lower()
        (self.raw / "categories" / f"{slug}.json").write_text(
            json.dumps({"category": name, "pages": pages, "subcategories": subs}), encoding="utf-8")

    def _log(self, *rows):
        with (self.raw / "api-log.jsonl").open("a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def test_subtree_follows_walked_links(self):
        kids = cas.load_subcategory_links(self.raw)
        self.assertEqual(cas.subtree("Category:Root", kids),
                         {"Category:Root", "Category:Sub1", "Category:Sub2"})

    def test_older_dry_runs_without_roots_are_counted_not_attributed(self):
        self._log({"event": "cache_dry_run", "run_id": "old", "titles": ["A"], "selected": 1})
        runs, unattributed = cas.load_dry_runs(self.raw / "api-log.jsonl")
        self.assertEqual(runs, [])
        self.assertEqual(unattributed, 1)

    def test_root_is_inferred_from_sample_event_with_same_run_id(self):
        self._log({"event": "cache_dry_run", "run_id": "old1", "ts": "t", "titles": ["A", "X"], "selected": 2},
                  {"event": "category_sample", "run_id": "old1", "category": "Category:Root", "drawn": 2},
                  {"event": "wiki_request", "run_id": "old1", "title": "A"})
        runs, unattributed = cas.load_dry_runs(self.raw / "api-log.jsonl")
        self.assertEqual(unattributed, 0)
        self.assertEqual(runs[0]["roots"], ["Category:Root"])
        self.assertTrue(runs[0]["inferred"])

    def test_recorded_root_is_not_marked_inferred(self):
        self._log({"event": "cache_dry_run", "run_id": "new1", "roots": ["Category:Root"], "titles": ["A"]})
        runs, _ = cas.load_dry_runs(self.raw / "api-log.jsonl")
        self.assertFalse(runs[0]["inferred"])

    def test_ambiguous_inference_stays_unattributed(self):
        self._log({"event": "cache_dry_run", "run_id": "amb", "titles": ["A"]},
                  {"event": "category_sample", "run_id": "amb", "category": "Category:One"},
                  {"event": "category_sample", "run_id": "amb", "category": "Category:Two"})
        runs, unattributed = cas.load_dry_runs(self.raw / "api-log.jsonl")
        self.assertEqual(runs, [])
        self.assertEqual(unattributed, 1)

    def test_inferred_row_is_labelled_in_the_report(self):
        self._log({"event": "cache_dry_run", "run_id": "old2", "titles": ["A"]},
                  {"event": "category_sample", "run_id": "old2", "category": "Category:Root"})
        runs, _ = cas.load_dry_runs(self.raw / "api-log.jsonl")
        rows = cas.dry_run_rows(runs, cas.load_members(self.raw, set()), cas.load_subcategory_links(self.raw),
                                {"A"}, set(), set())
        self.assertEqual(rows[0]["basis"], "dry run (provenance, inferred)")
        self.assertIn("inferred", "\n".join(cas.dry_run_lines(rows, 0)))

    def test_provenance_and_membership_rows(self):
        self._log({"event": "cache_dry_run", "run_id": "r1", "ts": "t", "roots": ["Category:Root"],
                   "titles": ["A", "X"], "selected": 2})
        runs, _ = cas.load_dry_runs(self.raw / "api-log.jsonl")
        members = cas.load_members(self.raw, set())
        kids = cas.load_subcategory_links(self.raw)
        cached = cas.cached_titles(self.raw, {t for ts in members.values() for t in ts} | {"X"})
        rows = cas.dry_run_rows(runs, members, kids, cached, set(), {"C"})
        prov, memb = rows
        self.assertEqual(prov["basis"], "dry run (provenance)")
        self.assertEqual((prov["articles"], prov["cached"], prov["cached_not_run"]), (2, 2, 2))
        self.assertEqual(memb["basis"], "subtree (membership)")
        # Members A,B,C,D,E; cached A,C,E; processed C is not 'not yet run'.
        self.assertEqual((memb["articles"], memb["cached"], memb["cached_not_run"]), (5, 3, 2))
        self.assertEqual((memb["categories_walked"], memb["categories_in_subtree"]), (3, 3))

    def test_end_to_end_report_has_dry_run_section(self):
        self._log({"event": "cache_dry_run", "run_id": "r1", "ts": "t", "roots": ["Category:Root"],
                   "titles": ["A", "X"], "selected": 2})
        out = self.base / "report.md"
        argv = ["category_article_status.py", "--raw-dir", str(self.raw), "--review", str(self.review),
                "--facts", str(self.facts), "--out", str(out), "--all", "--category", "Category:Root"]
        import sys, io, contextlib
        from unittest import mock
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(buf):
            cas.main()
        text = out.read_text(encoding="utf-8")
        self.assertIn("## Dry runs by root category", text)
        self.assertIn("| Category:Root | dry run (provenance) |", text)
        self.assertIn("| Category:Root | subtree (membership) |", text)
        self.assertIn("dry run(s) r1", buf.getvalue())
        self.assertIn("subtree (walked 3 of 3 categories)", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
