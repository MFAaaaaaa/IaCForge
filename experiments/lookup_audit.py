"""Opt-in analysis of Planner rejections; not part of the default pipeline."""
import json

import ir
import retrieval


def resolve_key(k, catalog):
    if not isinstance(k, str):
        return None
    if k in catalog:
        return k
    if k.startswith("data.aws_"):
        alt = k[5:]
    elif k.startswith("aws_"):
        alt = "data." + k
    else:
        return None
    return alt if alt in catalog else None


def resolve_graph(raw, types, catalog):
    # Keep the frozen duplicate-key semantics and validate the original role map again.
    obj = json.loads(ir.unfence(raw, "json"), object_pairs_hook=ir.unique_keys)
    graph = obj.get("graph")
    if graph is None:
        return None, "absent"
    if graph is ir.DUPLICATE:
        return None, "ignored: duplicate graph"
    if isinstance(graph, dict) and isinstance(graph.get("roles"), dict):
        graph["roles"] = {r: resolve_key(k, catalog) for r, k in graph["roles"].items()}
    try:
        return ir.check_graph(graph, types), "accepted"
    except (KeyError, TypeError, ValueError) as exc:
        return None, f"ignored: {exc}"


def prep(src, db, catalog):
    raw = src["planner"]["text"]
    try:
        old, graph, state = ir.parse(raw)
    except (ValueError, RecursionError):
        assert "compiler" not in src and "types" not in src and src["status"] == "invalid_plan"
        return {"gate": "parse_rejected", "detail": src["diagnostic"]}, None
    assert (old, graph, state) == (src["types"], src["graph"], src["graph_status"])
    mapping = {k: resolve_key(k, catalog) for k in old}
    flipped = {k: v for k, v in mapping.items() if v and v != k}
    dropped = [k for k, v in mapping.items() if v is None]
    types = list(dict.fromkeys(v for v in mapping.values() if v))
    if "compiler" in src:
        assert types == old and not flipped and not dropped
        return {"gate": "original"}, None
    assert src["status"] == "invalid_plan"
    if not src["diagnostic"].startswith("Unknown provider type: "):
        return {"gate": "other_rejection", "detail": src["diagnostic"]}, None
    assert flipped or dropped
    info = dict(old=old, types=types, flipped=flipped, dropped=dropped, original_graph=state,
                reason="mixed" if flipped and dropped else "flip" if flipped else "drop")
    if not types:
        return dict(info, gate="empty"), None
    hint, status = resolve_graph(raw, types, catalog)
    try:
        schema = retrieval.lookup(db, types)
    except ValueError as exc:
        return dict(info, gate="projection_failed", detail=str(exc)), None
    info.update(gate="admitted", graph=hint, graph_status=status,
                partial_schema=[k for k, item in schema.items() if item.get("partial")])
    return info, schema


if __name__ == "__main__":
    import argparse
    from collections import Counter
    from contextlib import closing
    from run import run_path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=run_path)
    folder = parser.parse_args().run_id
    manifest = json.loads((folder / "run.json").read_text())
    if manifest.get("mode", "unified") != "unified" or manifest.get("compiler_from"):
        parser.error("Select a run with original Unified plans")
    with closing(retrieval.connect()) as db:
        catalog = {key for key, in db.execute("SELECT key FROM nodes")}
        counts = Counter()
        for row in manifest["rows"]:
            source = json.loads((folder / f"{row:03d}.json").read_text())
            if source["row"] != row or "status" not in source:
                raise ValueError(f"Incomplete or misaligned row: {row}")
            info, _ = prep(source, db, catalog)
            counts[info["gate"]] += 1
        print(json.dumps(counts, indent=2))
