import tempfile
import unittest
from pathlib import Path

import gemini


class RawResponseNames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raw = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_name_includes_run_id(self):
        p = gemini.raw_response_path(self.raw, "gemini-3.6-flash", 1, "20261227T195122Z")
        self.assertEqual(p.name, "gemini-20261227T195122Z-gemini-3.6-flash-batch0001.txt")

    def test_name_without_run_id_keeps_old_pattern(self):
        p = gemini.raw_response_path(self.raw, "gemini-3.6-flash", 1)
        self.assertEqual(p.name, "gemini-gemini-3.6-flash-batch0001.txt")

    def test_write_creates_file_with_text(self):
        path = gemini.write_raw_response(self.raw, "m", 0, "first", "R1")
        self.assertEqual(path.read_text(encoding="utf-8"), "first")
        self.assertEqual(path.name, "gemini-R1-m-batch0000.txt")

    def test_same_name_is_never_overwritten(self):
        first = gemini.write_raw_response(self.raw, "m", 0, "first", "R1")
        second = gemini.write_raw_response(self.raw, "m", 0, "second", "R1")
        third = gemini.write_raw_response(self.raw, "m", 0, "third", "R1")
        self.assertEqual(first.read_text(encoding="utf-8"), "first")
        self.assertEqual(second.name, "gemini-R1-m-batch0000-2.txt")
        self.assertEqual(third.name, "gemini-R1-m-batch0000-3.txt")
        self.assertEqual(third.read_text(encoding="utf-8"), "third")

    def test_different_runs_do_not_collide(self):
        a = gemini.write_raw_response(self.raw, "m", 1, "run A", "RUN_A")
        b = gemini.write_raw_response(self.raw, "m", 1, "run B", "RUN_B")
        self.assertNotEqual(a, b)
        self.assertEqual(a.read_text(encoding="utf-8"), "run A")
        self.assertEqual(b.read_text(encoding="utf-8"), "run B")


if __name__ == "__main__":
    unittest.main()
