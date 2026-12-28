"""Offline regressions for retrieval, planning and compilation."""
import json
from pathlib import Path
import tempfile
import unittest

import ir
from knowledge import compact, parse_hcl
import prompts
import retrieval
from run import generate, request, tasks, RUNS
from unittest.mock import MagicMock

BUCKET = "aws_s3_bucket"
INVENTORY = "aws_s3_bucket_inventory"
TYPES = [BUCKET, INVENTORY]
GRAPH = {"roles": {"src": BUCKET, "dst": BUCKET, "report": INVENTORY},
         "edges": [["report", "src"], ["report", "dst"]]}
PLAN = compact({"types": TYPES, "graph": GRAPH})


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        RUNS.mkdir(exist_ok=True)
        cls.db = retrieval.connect()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def test_exact_lookup_and_role_graph(self):
        doc = retrieval.lookup(self.db, [BUCKET, "data." + BUCKET, INVENTORY])
        self.assertNotEqual(doc[BUCKET], doc["data." + BUCKET])
        self.assertIn("bucket_arn", doc[INVENTORY]["blocks"]["destination"]["blocks"]["bucket"]["required"])
        types, graph, state = ir.parse(PLAN)
        self.assertEqual((types, graph, state), (TYPES, GRAPH, "accepted"))
        with self.assertRaises(ValueError):
            prompts.compiler("example", types, graph, {}, {})
        self.assertEqual(ir.parse(compact({"types": TYPES + TYPES})), (TYPES, None, "absent"))

    def test_no_type_guessing(self):
        for text in ('resource "aws_s3_bucket" "b" {}', '{}', '{"types":[]}', '["aws_s3_bucket"]',
                     '{"types":["aws_s3_bucket",false]}', 'Here is JSON: ' + PLAN):
            with self.assertRaises(ValueError):
                ir.parse(text)
        with self.assertRaises(ValueError):
            retrieval.lookup(self.db, [BUCKET, "aws_invalid_type"])

    def test_optional_graph(self):
        for edges in [[["src","src"]], [["src","missing"]], [["src","dst"],["dst","src"]], [3]]:
            t, g, status = ir.parse(compact(dict(types=TYPES, graph=dict(GRAPH, edges=edges))))
            self.assertEqual((t, g), (TYPES, None))
            self.assertIn("ignored", status)
        invalid = {"roles":{"extra":"aws_iam_role"},"edges":[]}
        self.assertIsNone(ir.parse(compact(dict(types=TYPES, graph=invalid)))[1])

    def test_ambiguous_keys_do_not_cross_ir_boundaries(self):
        for text in [PLAN.replace('"roles":', '"roles":{},"roles":'),
                     PLAN.replace('"src":', '"src":"aws_s3_bucket","src":'),
                     PLAN.replace('"graph":', '"graph":{},"graph":')]:
            types, graph, status = ir.parse(text)
            self.assertEqual((types, graph), (TYPES, None))
            self.assertTrue(status.startswith("ignored:"))
        with self.assertRaises(ValueError):
            ir.parse(PLAN.replace('"types":', '"types":[],"types":'))

    def test_example_evidence(self):
        pack = retrieval.retrieve(self.db, INVENTORY)
        self.assertEqual(pack["candidates"][0], INVENTORY)
        self.assertTrue(any(a == INVENTORY and b == "destination.bucket.bucket_arn" and c == BUCKET
                            and d == "arn" and "website/docs/r/" in origin
                            for a, b, c, d, origin in pack["references"]["rows"]))
        self.assertIn("data.aws_s3_bucket", retrieval.retrieve(self.db, "data.aws_s3_bucket")["candidates"])
        self.assertNotIn("aws_fake", retrieval.retrieve(self.db, "aws_fake")["candidates"])

    def test_parser(self):
        item, = parse_hcl(['# resource "aws_iam_user" "fake" {}\n'
                           'data "aws_s3_bucket" "src" {}\n'
                           'resource "aws_s3_bucket" "b" { bucket = data.aws_s3_bucket.src.id }'])
        self.assertEqual(item["types"], ["data." + BUCKET, BUCKET])
        self.assertEqual(item["references"][0]["to"], "data." + BUCKET)
        self.assertTrue(parse_hcl(["resource {"])[0]["error"])

    def test_skip_compiler_on_bad_plan(self):
        with tempfile.TemporaryDirectory(dir=RUNS) as work:
            for j, plan in enumerate(["{}", '{"types":["aws_unknown"]}']):
                calls = []
                def reply(stage, messages):
                    calls.append(messages)
                    return dict(text=plan)
                r = generate(j, "example", self.db, reply, Path(work) / str(j))
                self.assertEqual((r["status"], len(calls)), ("invalid_plan", 1))

    def test_recover_partial_call_and_missing_type(self):
        saved = []
        def call(stage, messages):
            saved.append(messages)
            if len(saved) == 1:
                return dict(text=PLAN)
            if len(saved) == 2:
                raise TimeoutError("test")
            return dict(text='```hcl\nresource "aws_s3_bucket" "independent_name" {}\n```')
        with tempfile.TemporaryDirectory(dir=RUNS) as work:
            path = Path(work) / "275.json"
            args = (275, tasks()[274], self.db, call, path)
            with self.assertRaises(TimeoutError):
                generate(*args)
            r = generate(*args)
            self.assertEqual(saved[1], saved[2])
            self.assertEqual(generate(*args), r)
            self.assertEqual(len(saved), 3)
            self.assertEqual((r["status"], r["missing"]), ("missing_types", [INVENTORY]))
            self.assertNotEqual(saved[0][0], saved[1][0])
            self.assertIn(compact(TYPES), saved[1][1]["content"])

    def test_planner_only_uses_json(self):
        client = MagicMock()
        config = dict(model="fixture", temperature=0.2, top_p=0.95, seed=42, max_tokens=4096,
                      planner_format="json_object")
        for stage in ("planner", "compiler"):
            request(client, config, stage, [])
        planner, compiler = client.chat.completions.create.call_args_list
        self.assertEqual(planner.kwargs["response_format"], {"type":"json_object"})
        self.assertNotIn("response_format", compiler.kwargs)

    def test_mistral_omits_only_template_kwargs(self):
        client = MagicMock()
        config = dict(temperature=0.2, top_p=0.95, seed=42, max_tokens=4096,
                      planner_format="json_object")
        for stage in ("planner", "compiler"):
            for model in ("qwen3-8b", "mistral-7b-instruct"):
                request(client, dict(config, model=model), stage, [])
            qwen, mistral = client.chat.completions.create.call_args_list[-2:]
            expected = dict(qwen.kwargs, model="mistral-7b-instruct")
            self.assertEqual(expected.pop("extra_body"), {"chat_template_kwargs": {"enable_thinking": False}})
            self.assertEqual(mistral.kwargs, expected)

    def test_compiler_only(self):
        schema = retrieval.lookup(self.db, TYPES)
        ev = {"candidates": TYPES}
        user = prompts.compiler("test", TYPES, GRAPH, schema, ev)
        previous = user.removesuffix(prompts.COMPILER_RULES) + "Use every required type. Prior rules."
        frozen = dict(row=1, requirement="test", evidence=ev, types=TYPES, graph=GRAPH,
                      graph_status="accepted", partial_schema=[], status="missing_types",
                      planner={"text": PLAN}, hcl="old code", missing=TYPES,
                      compiler={"messages": [{"role":"system","content":prompts.COMPILER},
                                              {"role":"user","content":previous}]})
        reply = MagicMock(return_value={"text": 'resource "aws_s3_bucket" "test" {}'})
        with tempfile.TemporaryDirectory(dir=RUNS) as work:
            target = Path(work) / "001.json"
            for _ in range(2):
                r = generate(1, "test", None, reply, target, frozen)
                self.assertEqual(r["missing"], [INVENTORY])
                self.assertNotIn("planner", r)
                self.assertEqual(r["compiler"]["messages"][1]["content"], user)
            failed = dict(row=2, requirement="test", evidence=ev, status="invalid_plan",
                          diagnostic="unknown type")
            target = Path(work) / "002.json"
            generate(2, "test", None, reply, target, failed)
            self.assertEqual(json.loads(target.read_text()), failed)
            self.assertEqual(reply.call_count, 1)
            self.assertEqual(reply.call_args.args[0], "compiler")

    def test_schema_budget(self):
        data = retrieval.lookup(self.db, ["aws_quicksight_dashboard", INVENTORY])
        self.assertTrue(data["aws_quicksight_dashboard"]["partial"])
        self.assertLessEqual(len(compact(data)), retrieval.SCHEMA_CHARS)
        self.assertIn("blocks", data[INVENTORY])

    def test_every_provider_type_fits(self):
        keys = [k for k, in self.db.execute("SELECT key FROM nodes ORDER BY key")]
        self.assertTrue(keys)
        for key in keys:
            with self.subTest(key=key):
                data = retrieval.lookup(self.db, [key])
                self.assertEqual(list(data), [key])
                self.assertLessEqual(len(compact(data)), retrieval.SCHEMA_CHARS)


if __name__ == "__main__":
    unittest.main()
