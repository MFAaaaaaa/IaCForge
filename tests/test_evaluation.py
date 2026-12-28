"""Provider locks, offline plans and diagnostic integrity."""
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from score import BENCH, evaluate_record, sandbox

sys.path.insert(0, str(BENCH))
from static_offline_plan import _command_error
from worker import check_versions


class Evaluation(unittest.TestCase):
    def test_provider_lock(self):
        lock = (BENCH / "providers/.terraform.lock.hcl").read_text()
        key = "registry.terraform.io/hashicorp/"
        check_versions({key + "aws": "5.90.0", key + "random": "3.9.0"}, lock)
        for selection in ({}, {key + "aws": "5.100.0"}, {key + "external": "2.3.0"}):
            with self.assertRaises(RuntimeError):
                check_versions(selection, lock)

    def test_failed_test_reads_file_not_plan_values(self):
        diagnostic = dict(severity="error", summary="Conflict", detail="a conflicts with b",
                          address="aws_example.a", range={"start": {"line": 7}},
                          snippet={"code": "private"})
        events = [{"type": "test_plan", "test_plan": {"value": "private"}},
                  {"diagnostic": diagnostic}, {"diagnostic": dict(diagnostic, summary="Second")}]
        proc = subprocess.CompletedProcess(["terraform", "test"], 1, None, b"")
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "events.jsonl"
            file.write_text("\n".join(map(json.dumps, events)) + "\n{")
            err = _command_error("offline terraform test plan", proc, file)
        self.assertEqual((err.step, err.code, len(err.diagnostics)), ("test", 1, 2))
        self.assertEqual(err.diagnostics[0]["range"]["start"]["line"], 7)
        self.assertIn("a conflicts with b", str(err))
        self.assertNotIn("private", str(err) + json.dumps(err.diagnostics))

    def test_no_hcl_stays_in_denominator_and_checks_source(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "001.json"
            item = dict(row=1, status="invalid_plan", diagnostic="unknown type")
            result = evaluate_record(item, "", file, "first")
            self.assertEqual(result["step"], "generation")
            self.assertEqual(result["diagnostic"], "unknown type")
            self.assertFalse(result["validate"] or result["plan"] or result["strict"])
            with self.assertRaises(ValueError):
                evaluate_record(item, "", file, "changed")

    def test_real_random_and_aws(self):
        with (BENCH / "tasks.csv").open(encoding="utf-8-sig", newline="") as f:
            policy = next(csv.DictReader(f))["Rego intent"]
        result = sandbox('resource "random_string" "suffix" { length = 8 }\n'
                         'resource "aws_s3_bucket" "test" { bucket = "test-${random_string.suffix.result}" }',
                         policy)
        self.assertTrue(result["plan"], result)
        self.assertEqual(result["providers"]["registry.terraform.io/hashicorp/random"], "3.9.0")
        self.assertEqual(result["providers"]["registry.terraform.io/hashicorp/aws"], "5.90.0")


if __name__ == "__main__":
    unittest.main()
