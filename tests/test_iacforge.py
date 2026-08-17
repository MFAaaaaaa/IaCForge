import sys
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))

import eval_verigraph
import prompt_templates_verigraph


def model_output(text):
    return mock.Mock(
        text=text,
        model="test-model",
        stage="ir",
        input_tokens=1,
        output_tokens=1,
        latency_ms=1,
        request_parameters={},
    )


def schema_result():
    result = mock.Mock()
    result.context = "SCHEMA_CONTEXT"
    result.projection = {"resources": [], "negative_constraints": []}
    result.as_dict.return_value = {"retrieved_types": ["aws_vpc"]}
    return result


class GenerationRoutingTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {"candidate_resources": [{"type": "aws_vpc"}]}
        self.ir = model_output(
            '{"resources":[{"type":"aws_vpc","name":"main","depends_on":[]}],'
            '"dependencies":[],"notes":[]}'
        )

    def test_full_kg_uses_separate_raw_evidence_views_without_contract(self):
        full_evidence = {
            "candidate_resources": [
                {
                    "type": "aws_vpc",
                    "score": 10,
                    "required_attrs": ["cidr_block"],
                }
            ],
            "dependency_hints": [],
            "provider_contract": {"resource_contracts": {"aws_vpc": {}}},
        }
        with (
            mock.patch.object(
                eval_verigraph,
                "_kg_evidence_for_prompt",
                return_value=(full_evidence, {}),
            ) as retrieve,
            mock.patch.object(
                eval_verigraph.models, "generate_with_metadata", return_value=self.ir
            ),
            mock.patch.object(
                eval_verigraph.schema_rag,
                "retrieve_schema_for_graph",
                return_value=schema_result(),
            ),
            mock.patch.object(
                eval_verigraph,
                "_refine_full_kg_evidence_for_graph",
                return_value={"candidate_resources": [{"type": "aws_vpc"}], "hcl_fact": "RAW_HCL_KG"},
            ) as refine,
        ):
            prompt, notes = eval_verigraph.build_generation_prompt(
                "full_kg", "Create a VPC."
            )
        retrieve.assert_called_once_with("Create a VPC.", "full")
        refine.assert_called_once()
        self.assertEqual(notes["retrieval"]["stages"], ["ir", "hcl"])
        self.assertEqual(notes["hcl_kg_input"], "raw_or_graph_refined_kg_evidence")
        self.assertEqual(len(notes["generation_inputs"]), 4)
        self.assertIn("RAW_HCL_KG", prompt)
        self.assertNotIn("Typed Provider Contract", prompt)
        self.assertFalse(notes["retrieval"]["provider_contract_enabled"])

    def test_full_kg_planner_projection_omits_hcl_detail(self):
        projected = eval_verigraph._full_kg_ir_evidence(
            {
                "candidate_resources": [
                    {
                        "type": "aws_vpc",
                        "score": 10,
                        "required_attrs": ["cidr_block"],
                        "computed_only_attrs": ["arn"],
                    }
                ],
                "provider_contract": {"hcl_only": True},
            }
        )
        self.assertEqual(projected["candidate_resources"][0]["type"], "aws_vpc")
        self.assertNotIn("required_attrs", projected["candidate_resources"][0])
        self.assertNotIn("provider_contract", projected)

    def test_paper_kg_uses_raw_evidence_at_compiler(self):
        with (
            mock.patch.object(
                eval_verigraph,
                "_kg_evidence_for_prompt",
                return_value=(self.evidence, {}),
            ) as retrieve,
            mock.patch.object(
                eval_verigraph.models, "generate_with_metadata", return_value=self.ir
            ),
            mock.patch.object(
                eval_verigraph.schema_rag,
                "retrieve_schema_for_graph",
                return_value=schema_result(),
            ),
        ):
            prompt, notes = eval_verigraph.build_generation_prompt(
                "paper_kg", "Create a VPC."
            )
        retrieve.assert_called_once_with("Create a VPC.", "paper")
        self.assertEqual(notes["retrieval"]["stages"], ["ir", "hcl"])
        self.assertEqual(notes["hcl_kg_input"], "raw_or_graph_refined_kg_evidence")
        self.assertEqual(len(notes["generation_inputs"]), 4)
        self.assertIn("aws_vpc", prompt)

    def test_only_four_modes_are_accepted(self):
        with self.assertRaises(ValueError):
            eval_verigraph.build_generation_prompt("paper_ir", "Create a VPC.")

    def test_prompt_templates_match_stage_inputs(self):
        planner = prompt_templates_verigraph.resource_graph_ir_kg_prompt(
            "Create a VPC.", "KG"
        )
        compiler = prompt_templates_verigraph.resource_graph_ir_schema_kg_generation_prompt(
            "Create a VPC.", "IR", "SCHEMA", "KG"
        )
        self.assertIn("Planner-stage KG evidence view", planner)
        for value in ("Create a VPC.", "IR", "SCHEMA", "KG"):
            self.assertIn(value, compiler)


if __name__ == "__main__":
    unittest.main()
