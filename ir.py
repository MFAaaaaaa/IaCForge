"""A required, typed lookup set and an optional, nonbinding role graph."""
import json
import re
from graphlib import TopologicalSorter


def unfence(text, language):
    text = text.strip()
    match = re.fullmatch(r"```(?:" + language + r")?\s*\n(.*?)\n\s*```", text, re.S | re.I)
    return match[1].strip() if match else text


def check_graph(graph, types):
    roles = graph["roles"]
    edges = graph["edges"]
    if not isinstance(roles, dict) or not roles or not isinstance(edges, list):
        raise ValueError("Expected a role map and an edge list")
    if any(not re.fullmatch("[a-z][a-z0-9_]*", key) or kind not in types
           for key, kind in roles.items()):
        raise ValueError("Role has an invalid ID or a type outside TypeIR")
    order = TopologicalSorter()
    unique = []
    for edge in edges:
        if not isinstance(edge, list) or len(edge) != 2:
            raise ValueError("Edge must have two endpoints")
        a, b = edge
        if a not in roles or b not in roles or a == b:
            raise ValueError("Unknown endpoint or self-edge")
        if edge not in unique:
            unique.append(edge)
            order.add(a, b)
    order.prepare()
    return {"roles": roles, "edges": unique}


DUPLICATE = object()


def unique_keys(pairs):
    # Mark just the ambiguous value. A bad graph must not invalidate valid types.
    obj = {}
    for key, value in pairs:
        obj[key] = DUPLICATE if key in obj else value
    return obj


def parse(text):
    plan = json.loads(unfence(text, "json"), object_pairs_hook=unique_keys)
    if not isinstance(plan, dict):
        raise ValueError("Expected one JSON object")
    types = plan.get("types")
    if not isinstance(types, list) or not types or any(
        not isinstance(t, str) or not re.fullmatch(r"(?:data\.)?aws_[a-z0-9_]+", t)
        for t in types
    ):
        raise ValueError("Expected a nonempty TypeIR list of exact AWS identifiers")
    types = list(dict.fromkeys(types))
    graph = plan.get("graph")
    if graph is None:
        return types, None, "absent"
    if graph is DUPLICATE:
        return types, None, "ignored: duplicate graph"
    try:
        return types, check_graph(graph, types), "accepted"
    except (KeyError, TypeError, ValueError) as exc:
        return types, None, f"ignored: {exc}"
