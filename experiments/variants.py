"""Compiler inputs for the fixed-plan and component comparisons."""
import json

from knowledge import compact
import prompts

RULES = prompts.COMPILER_RULES.replace("Use every required type. ", "").replace(
    "; the graph is optional.", ".")

SINGLE = ("direct", "single_stage_kg", "retrieval_schema")
REPLAY = ("type_only", "roles", "roles_edges", "without_schema", "schema_1level")
MODES = ("unified", *SINGLE, *REPLAY, "without_kg")


def single(prompt, evidence=None, schema=None):
    body = f"Requirement:\n{prompt}"
    if evidence is not None:
        body += "\nEvidence:\n" + compact(evidence)
    if schema is not None:
        body += "\nProvider schema:\n" + compact(schema)
    return body + "\n\n" + RULES


def omit(body, section):
    if body.count(section) != 1:
        raise ValueError("Frozen template changed: " + section[:28])
    return body.replace(section, "", 1)


def no_kg_planner(prompt):
    body = omit(prompts.planner(prompt, {}), " The evidence is not a whitelist.")
    return omit(body, "\nEvidence:\n{}")


def no_kg_compiler(prompt, types, graph, schema):
    body = prompts.compiler(prompt, types, graph, schema, {})
    return omit(body, "\nEvidence:\n{}")


def one_level(schema):
    # Prune the rendered S_U, not the catalog. Do not redistribute unused budget.
    result = {}
    for key, spec in schema.items():
        item = result[key] = spec.copy()
        if "blocks" in spec:
            item["blocks"] = {block: {k: v for k, v in child.items() if k != "blocks"}
                              for block, child in spec["blocks"].items()}
    return result


def replay(source, mode):
    prompt, types, graph = (source[k] for k in ("requirement", "types", "graph"))
    user = source["compiler"]["messages"][1]["content"]
    evidence = source["evidence"]
    prefix = "\nProvider schema:\n"
    original = user.rsplit(prefix, 1)[-1].split("\nEvidence:\n", 1)[0]
    schema = json.loads(original)
    if prompts.compiler(prompt, types, graph, schema, evidence) != user:
        raise ValueError("Compiler input does not match the saved plan")
    if mode == "without_schema":
        return graph, omit(user, prefix + original)
    if mode == "schema_1level":
        schema = one_level(schema)
    elif mode == "type_only":
        graph = None
    elif mode == "roles" and graph:
        graph = {"roles": graph["roles"]}
    return graph, prompts.compiler(prompt, types, graph, schema, evidence)
