"""The complete generation instructions live here. No service-specific examples."""
from knowledge import compact

PLANNER = "Plan AWS infrastructure. Return exactly one valid JSON object. No HCL or Markdown."
COMPILER = "Write Terraform 1.9.8 for hashicorp/aws 5.90.0. Return one hcl code block only."
COMPILER_RULES = """Generate a self-contained configuration that can plan offline without prompts, variable files or external files.
Use every required type. Preserve the requested roles, names and values. Decide instance names, counts and references from the requirement; the graph is optional.
Prefer literal values and direct Terraform references. Declare every referenced resource, data source and variable. If a variable is necessary, give it a valid literal default. Use synthetic test values, never real credentials.
Use only configurable arguments and nested blocks supported at the corresponding schema level. Never assign computed-only fields.
Configure the AWS region. Avoid unnecessary dependencies and unrequested public access."""


def planner(requirement, evidence):
    return f"""Select the distinct AWS types needed for the requirement, including necessary supporting types. The evidence is not a whitelist.
Use aws_TYPE for managed resources and data.aws_TYPE for data sources.
Return {{"types":["aws_TYPE"]}}. When distinct roles or references matter, add an optional "graph":
{{"types":["aws_A","aws_B"],"graph":{{"roles":{{"consumer":"aws_A","source":"aws_B"}},"edges":[["consumer","source"]]}}}}
Replace placeholders with provider identifiers. Each edge goes from the dependent role to the role it references. Roles are not Terraform names or counts.

Evidence:
{compact(evidence)}
Requirement:
{requirement}"""


def compiler(requirement, types, graph, schema, evidence):
    if not types or list(schema) != types:
        raise ValueError("Compiler requires a schema entry for every selected type")
    hint = "" if graph is None else "\nOptional role graph (dependent to dependency):\n" + compact(graph)
    return f"""Requirement:
{requirement}
Required types:
{compact(types)}{hint}
Provider schema:
{compact(schema)}
Evidence:
{compact(evidence)}

{COMPILER_RULES}"""
