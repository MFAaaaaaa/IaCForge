"""Experiment controls that do not require the model, mirror or benchmark."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import prompts
import run
from experiments import variants
from experiments.lookup_audit import resolve_key
from experiments.report import cost, paired


class Variants(unittest.TestCase):
    def test_single_complete_fence(self):
        for lang in ("", "hcl", "TERRAFORM"):
            block = f"```{lang}\r\nfoo\r\n```"
            self.assertEqual(run.extract("note\n" + block + "\nend"), ("foo", "single_block"))
            self.assertFalse(run.extract(block + "\n" + block)[0])
        self.assertEqual(run.extract("  foo\n"), ("foo", "plain"))
        self.assertFalse(run.extract("```hcl\nx")[0])
        self.assertFalse(run.extract("```json\n{}\n```")[0])

    def test_no_evidence_for_direct_or_without_kg(self):
        self.assertNotIn("Evidence:", variants.no_kg_planner("request"))
        self.assertNotIn("Evidence:", variants.no_kg_compiler("request", ["a"], None, {"a": {}}))
        with tempfile.TemporaryDirectory() as tmp:
            call = Mock(return_value={"text": ""})
            result = run.generate(1, "request", None, call, Path(tmp) / "001.json", mode="direct")
            self.assertNotIn("evidence", result)
            self.assertEqual(call.call_count, 1)
            stage, msgs = call.call_args.args
            self.assertEqual(stage, "compiler")
            self.assertEqual(msgs[1]["content"], "Requirement:\nrequest\n\n" + variants.RULES)
            self.assertNotIn("graph", variants.RULES)
            self.assertNotIn("required type", variants.RULES)

    def test_replay_uses_saved_input(self):
        graph = {"roles": {"a": "aws_a", "b": "aws_b"}, "edges": [["a", "b"]]}
        schema = {"aws_a": {"blocks": {"child": {"blocks": {"leaf": {}}}}}, "aws_b": {}}
        evidence = {"candidates": ["aws_a"]}
        types = list(schema)
        full = prompts.compiler("request", types, graph, schema, evidence)
        source = dict(requirement="request", types=types, graph=graph, evidence=evidence,
                      compiler={"messages": [{}, {"content": full}]})
        self.assertEqual(variants.replay(source, "roles_edges"), (graph, full))
        self.assertEqual(variants.replay(source, "roles")[0], {"roles": graph["roles"]})
        self.assertNotIn("Optional role graph", variants.replay(source, "type_only")[1])
        self.assertNotIn("Provider schema:", variants.replay(source, "without_schema")[1])
        shallow = variants.replay(source, "schema_1level")[1]
        self.assertIn('"child"', shallow)
        self.assertNotIn('"leaf"', shallow)
        self.assertIn('"leaf"', full)
        source["types"] = ["aws_a"]
        with self.assertRaises(ValueError):
            variants.replay(source, "type_only")

    def test_invalid_plan_does_not_call_compiler(self):
        bad = dict(row=2, requirement="p", status="invalid_plan", diagnostic="no types",
                   planner={"text": "{}"})
        with tempfile.TemporaryDirectory() as tmp:
            call = Mock()
            row = run.generate(2, "p", None, call, Path(tmp) / "002.json", bad, mode="roles")
            call.assert_not_called()
            self.assertEqual(row["status"], "invalid_plan")
            self.assertTrue(row["planner_reused"])

    def test_audit_preserves_exact_namespaces(self):
        keys = {"aws_a", "data.aws_a", "data.aws_b"}
        self.assertEqual(resolve_key("aws_a", keys), "aws_a")
        self.assertEqual(resolve_key("data.aws_a", keys), "data.aws_a")
        self.assertEqual(resolve_key("aws_b", keys), "data.aws_b")
        self.assertIsNone(resolve_key("aws_missing", keys))

    def test_cost_and_paired_outcomes(self):
        reply = dict(elapsed=1.0, usage=dict(prompt_tokens=2, completion_tokens=3, total_tokens=5))
        totals = cost([dict(planner=reply, compiler=reply, planner_reused=True), dict(planner=reply)])
        self.assertEqual((totals["mean_total"], totals["new_calls"], totals["p95_s"]), (7.5, 2, 2))
        pair = paired({1, 2, 3}, {1}, 4)
        self.assertEqual((pair["shared"], pair["neither"], pair["exact_two_sided_p"]), (1, 1, .5))
