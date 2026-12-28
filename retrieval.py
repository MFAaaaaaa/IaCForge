"""Deterministic lookup over the provider catalog; no benchmark inputs."""
import re
import sqlite3
import json
from knowledge import DB, DATA, HCL, compact, digest

CANDIDATES = 12
SCHEMA_CHARS = 20000


def connect():
    db = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
    meta = json.loads(db.execute("SELECT info FROM manifest").fetchone()[0])
    for key, path in [("schema", DATA / "schema.json"), ("parser", HCL),
                      ("builder", DATA.parent / "knowledge.py")]:
        if meta[key + "_sha256"] != digest(path):
            raise ValueError(f"Stale index: {key} changed; rebuild knowledge.py")
    return db


def source(key, line):
    kind = "d" if key.startswith("data.") else "r"
    return f"website/docs/{kind}/{key.removeprefix('data.').removeprefix('aws_')}.html.markdown:{line}"


def retrieve(db, prompt):
    exact = list(dict.fromkeys(re.findall(r"\b(?:data\.)?aws_[a-z0-9_]+\b", prompt.lower())))
    seeds = [k for k in exact if db.execute("SELECT 1 FROM nodes WHERE key=?", (k,)).fetchone()]
    terms = list(dict.fromkeys(re.findall("[a-z0-9]+", prompt.lower())))
    if terms:
        query = " OR ".join(f'"{t}"' for t in terms)
        hits = db.execute("SELECT key FROM search WHERE search MATCH ? ORDER BY rank,key LIMIT ?",
                          (query, CANDIDATES))
        seeds += [name for (name,) in hits if name not in seeds]
    seeds = seeds[:CANDIDATES]
    nodes = list(seeds)
    refs = []
    for key in seeds:
        rows = db.execute("""SELECT field,dst,attr,doc,line FROM edges WHERE src=?
            ORDER BY (doc=src) DESC,field,dst,attr,doc,line""", (key,))
        seen = set()
        for field, dst, attr, doc, line in rows:
            if (field, dst, attr) in seen:
                continue
            seen.add((field, dst, attr))
            refs.append([key, field, dst, attr, source(doc, line)])
            if dst not in nodes:
                nodes.append(dst)
            if len(seen) == 4:
                break
    descriptions = {k: db.execute("SELECT doc FROM nodes WHERE key=?", (k,)).fetchone()[0]
                    for k in nodes}
    examples = {}
    for name in seeds:
        item = db.execute("""SELECT line,code FROM examples
            WHERE doc=? AND length(code)<=1200 ORDER BY length(code),line LIMIT 1""",
                          (name,)).fetchone()
        if item:
            examples[source(name, item[0])] = item[1]
        if len(examples) == 2:
            break
    return {"candidates": seeds, "types": descriptions,
            "references": {"fields": ["source", "argument", "target", "attribute", "example"],
                           "rows": refs}, "examples": examples}


def summarize(block, limit):
    if len(compact(block)) <= limit:
        return block
    result = {"partial": True}
    remaining = limit - len(compact(result))

    def add(target, key, value):
        nonlocal remaining
        cost = len(compact({key: value})) - 2 + bool(target)
        if cost > remaining:
            return False
        target[key] = value
        remaining -= cost
        return True

    # Traverse breadth first, retaining required fields before optional details.
    pending = [(result, block)]
    for target, spec in pending:
        for group in sorted(spec, key=lambda k: not k.startswith("required")):
            if group == "blocks" or not isinstance(spec[group], dict):
                continue
            add(target, group, list(spec[group]))
        children = spec.get("blocks", {})
        for name in sorted(children, key=lambda k: not children[k].get("min_items")):
            child = children[name]
            item = {k: child[k] for k in ("nesting_mode", "min_items", "max_items") if k in child}
            if "blocks" not in target:
                if not add(target, "blocks", {name: item}):
                    continue
            elif not add(target["blocks"], name, item):
                continue
            pending.append((item, child))
    return result


def lookup(db, types):
    out = {}
    for key in types:
        row = db.execute("SELECT schema FROM nodes WHERE key=?", (key,)).fetchone()
        if row is None:
            raise ValueError("Unknown provider type: " + key)
        out[key] = json.loads(row[0])
    if not out:
        raise ValueError("Missing TypeIR")
    budget = SCHEMA_CHARS - len(compact(dict.fromkeys(out, {})))
    if budget < 80 * len(out):
        raise ValueError("TypeIR exceeds the schema budget")
    rendered = {k: summarize(v, budget // len(out)) for k, v in out.items()}
    if len(compact(rendered)) > SCHEMA_CHARS:
        raise ValueError("Schema exceeds the context budget")
    return rendered
