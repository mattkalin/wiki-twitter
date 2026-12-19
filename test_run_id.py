"""Run ids: each run writes its own id, and the global that used to hold it is gone."""
import json
import tempfile
import unittest
from pathlib import Path

import generate_rewrites as gr


class RunIdTests(unittest.TestCase):
    def setUp(self):
        self.raw = Path(tempfile.mkdtemp())
        self.log = self.raw / gr.API_LOG_NAME

    def _rows(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_two_runs_in_one_process_write_different_ids(self):
        gr.append_jsonl(self.log, {"event": "first"}, gr.Run("RUN-ONE"))
        gr.append_jsonl(self.log, {"event": "second"}, gr.Run("RUN-TWO"))
        self.assertEqual([r["run_id"] for r in self._rows()], ["RUN-ONE", "RUN-TWO"])

    def test_commands_without_a_run_keep_the_unset_id(self):
        gr.append_jsonl(self.log, {"event": "x"}, gr.NO_RUN)
        self.assertEqual(self._rows()[0]["run_id"], "unset")

    def test_row_fields_keep_ts_then_run_id_then_event(self):
        gr.append_jsonl(self.log, {"event": "x"}, gr.Run("R"))
        self.assertEqual(list(self._rows()[0]), ["ts", "run_id", "event"])

    def test_new_run_id_uses_the_timestamp_format(self):
        self.assertRegex(gr.Run.new().run_id, r"^\d{8}T\d{6}Z$")

    def test_run_is_immutable(self):
        run = gr.Run("R")
        with self.assertRaises(Exception):
            run.run_id = "other"

    def test_module_has_no_run_id_global(self):
        self.assertFalse(hasattr(gr, "RUN_ID"))

    def test_logging_function_writes_the_run_it_is_given(self):
        path = gr.category_cache_path(self.raw, "Category:A")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pages": ["P1"], "subcategories": []}), encoding="utf-8")
        gr.fetch_category_members(None, "Category:A", self.raw, use_cache=True,
                                  run=gr.Run("RUN-X"))
        self.assertEqual(self._rows()[-1]["run_id"], "RUN-X")


if __name__ == "__main__":
    unittest.main()
