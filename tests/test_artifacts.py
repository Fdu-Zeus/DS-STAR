"""Local fixtures only. No dataset, credentials, model calls or chroot required."""

import json
from pathlib import Path
import tempfile
import unittest

from scripts.download_data import prepare_inputs
from scripts.export_answers import export_answers


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "exports/test.jsonl"
        self.ids = ["3", "1"]
        self.rows = {
            "1": {"task_id": "1", "status": "completed", "agent_answer": " "},
            "3": {"task_id": "3", "status": "completed", "agent_answer": "0"},
        }

    def test_export_preserves_order_and_counts_blanks(self):
        report = export_answers(self.output, self.ids, self.rows)
        data = [json.loads(line) for line in self.output.read_text().splitlines()]
        self.assertEqual([row["task_id"] for row in data], self.ids)
        self.assertEqual(report["empty_or_whitespace"], 1)
        self.assertEqual(report["nonempty_answers"], 1)
        self.assertEqual(data[1]["agent_answer"], " ")

    def test_rejects_inconsistent_records(self):
        for ids in (["3", "3"], ["1"], ["1", "3", "5"]):
            with self.assertRaises(ValueError):
                export_answers(self.output, ids, self.rows)
        for change in ({"agent_answer": None}, {"status": "infrastructure_failed"}, {"task_id": "2"}):
            with self.assertRaises(ValueError):
                export_answers(self.output, self.ids, {**self.rows, "1": {**self.rows["1"], **change}})
        self.assertFalse(self.output.exists())

    def test_inputs_exclude_labels_and_extra_fields(self):
        (self.root / "configs").mkdir()
        manifest = {"dev": ["1"], "default": ["1"]}
        (self.root / "configs/task_manifest.json").write_text(json.dumps(manifest))
        tasks = self.root / "data/tasks"
        tasks.mkdir(parents=True)
        row = {"task_id": 1, "question": "example", "guidelines": "string",
               "answer": "sample", "private": "excluded"}
        for source in ("dev", "all"):
            (tasks / f"{source}.jsonl").write_text(json.dumps(row) + "\n")
        prepare_inputs(self.root)
        gold = json.loads((self.root / "evaluation/dev_gold.json").read_text())
        self.assertEqual(gold, {"1": "sample"})
        for stage in ("dev", "default"):
            data = json.loads((self.root / f"data/inputs/{stage}.jsonl").read_text())
            self.assertEqual(set(data), {"task_id", "question", "guidelines", "level"})

    def test_duplicate_inputs_are_rejected(self):
        self.test_inputs_exclude_labels_and_extra_fields()
        dev = self.root / "data/tasks/dev.jsonl"
        dev.write_text(dev.read_text() * 2)
        with self.assertRaises(ValueError):
            prepare_inputs(self.root)


if __name__ == "__main__":
    unittest.main()
