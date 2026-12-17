"""Direct tests of storage.py (file access only; no network). Run: python3 -m unittest -v test_storage"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import storage


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class WriteJsonAtomicTests(_TmpCase):
    def test_writes_json_with_trailing_newline_and_unicode_kept(self):
        p = self.tmp / "x.json"
        storage.write_json_atomic(p, [{"fact": "café"}])
        self.assertEqual(p.read_text(encoding="utf-8"), json.dumps([{"fact": "café"}], ensure_ascii=False, indent=2) + "\n")

    def test_creates_missing_parent_folders(self):
        p = self.tmp / "deep" / "er" / "x.json"
        storage.write_json_atomic(p, {"k": 1})
        self.assertEqual(json.loads(p.read_text()), {"k": 1})

    def test_leaves_no_tmp_file_behind(self):
        p = self.tmp / "x.json"
        storage.write_json_atomic(p, [1])
        self.assertEqual([q.name for q in self.tmp.iterdir()], ["x.json"])

    def test_failed_rename_keeps_the_old_file(self):
        p = self.tmp / "x.json"
        storage.write_json_atomic(p, ["old"])
        with mock.patch.object(Path, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                storage.write_json_atomic(p, ["new"])
        self.assertEqual(json.loads(p.read_text()), ["old"])


class LoadTests(_TmpCase):
    def test_missing_candidates_file_is_an_empty_list(self):
        self.assertEqual(storage.load_candidates(self.tmp / "none.json"), [])

    def test_missing_processed_file_is_an_empty_set(self):
        self.assertEqual(storage.load_processed(self.tmp / "none.json"), set())

    def test_processed_file_is_read_as_a_set(self):
        p = self.tmp / "processed.json"
        p.write_text(json.dumps(["A", "B", "A"]))
        self.assertEqual(storage.load_processed(p), {"A", "B"})


class KnownTitlesTests(_TmpCase):
    def setUp(self):
        super().setUp()
        self.raw = self.tmp / "raw"
        self.raw.mkdir()
        self.review = self.tmp / "candidates.json"
        self.facts = self.tmp / "facts.json"

    def test_empty_when_nothing_exists(self):
        self.assertEqual(storage.known_titles(self.raw, self.review, self.facts), set())

    def test_unions_processed_candidates_in_any_status_and_facts(self):
        (self.raw / "processed.json").write_text(json.dumps(["Processed Only"]))
        self.review.write_text(json.dumps([
            {"title": "Pending One", "status": "pending"},
            {"title": "Rejected One", "status": "rejected"},
        ]))
        self.facts.write_text(json.dumps([{"title": "Published", "id": "x"}, {"id": "no-title"}]))
        self.assertEqual(storage.known_titles(self.raw, self.review, self.facts),
                         {"Processed Only", "Pending One", "Rejected One", "Published"})


class ReExportTests(unittest.TestCase):
    def test_generate_rewrites_uses_the_same_functions(self):
        import generate_rewrites as gr
        self.assertIs(gr.write_json_atomic, storage.write_json_atomic)
        self.assertIs(gr.known_titles, storage.known_titles)


if __name__ == "__main__":
    unittest.main()
