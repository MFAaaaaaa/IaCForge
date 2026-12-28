"""Generate Terraform with IaCForge or replay an experiment against a saved plan."""
import argparse
import fcntl
from functools import cache
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import time

import ir
from experiments import variants
from knowledge import ROOT, DATA, DB, digest, parse_hcl, compact
import prompts
import retrieval

TASKS = DATA / "prompts.json"
INPUTS = (TASKS, DB, DATA / "schema.json", DATA / ".terraform.lock.hcl")
RUNS = ROOT / "runs"


def write_json(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(compact(obj) + "\n")
    temp.replace(path)


def tasks():
    prompts = json.loads(TASKS.read_text())
    if len(prompts) != 458 or not all(isinstance(p, str) and p.strip() for p in prompts):
        raise ValueError("Expected 458 prompt strings")
    return prompts


def local_api(port, path, payload=None):
    headers = {"Content-Type": "application/json"}
    if key := os.getenv("VLLM_API_KEY"):
        headers["Authorization"] = "Bearer " + key
    body = compact(payload).encode("utf-8") if payload is not None else None
    conn = HTTPConnection("127.0.0.1", port, timeout=600)
    try:
        conn.request("POST" if body is not None else "GET", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"vLLM {path}: HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def request(port, config, stage, messages):
    options = {k: config[k] for k in ("model", "temperature", "top_p", "seed", "max_tokens")}
    if stage == "planner":
        options["response_format"] = {"type": config["planner_format"]}
    # vLLM's native Mistral tokenizer rejects even empty chat_template_kwargs.
    if config["model"] != "mistral-7b-instruct":
        options["chat_template_kwargs"] = {"enable_thinking": False}
    response = local_api(port, "/v1/chat/completions", dict(messages=messages, **options))
    choice = response["choices"][0]
    return {"text": choice["message"]["content"] or "", "finish": choice["finish_reason"],
            "usage": response.get("usage"), "model": response["model"]}


FENCE = re.compile(r"(?ims)^[ \t]*\x60{3}(hcl|terraform)?[ \t]*\r?\n(.*?)(?:\r?\n)[ \t]*\x60{3}[ \t]*\r?$")


def extract(text):
    text = text.strip()
    count = text.count("\x60" * 3)
    if not count:
        return text, "plain"
    match = FENCE.search(text) if count == 2 else None
    if match:
        return match[2].strip(), "single_block"
    return "", "unclosed_fence" if count == 1 else "multiple_or_invalid_fences"


def classify(item, text):
    hcl, kind = extract(text)
    item.update(hcl=hcl, extraction=kind)
    if not hcl:
        item.update(status="format_failure", diagnostic=kind)
        return
    parsed, = parse_hcl([hcl])
    if parsed.get("error"):
        item.update(status="hcl_parse_error", diagnostic=parsed["error"])
        return
    item.update(status="ok", declared=parsed["types"])
    if "types" in item:
        missing = [k for k in item["types"] if k not in item["declared"]]
        item.update(missing=missing, status="missing_types" if missing else "ok")


def frozen_input(source, mode="unified"):
    """Keep the exact rendered input, not the old completion or evaluation."""
    record = {k: source[k] for k in ("row", "requirement", "evidence", "types", "graph",
                                      "graph_status", "partial_schema") if k in source}
    if mode in variants.REPLAY:
        record.update(planner=source["planner"], planner_reused=True)
    if source["status"] == "invalid_plan" and "compiler" not in source:
        record.update(status="invalid_plan", diagnostic=source["diagnostic"])
        return record, None
    system, user = source["compiler"]["messages"]
    if mode in variants.REPLAY:
        if system != {"role": "system", "content": prompts.COMPILER} or user["role"] != "user":
            raise ValueError("Unexpected saved messages")
        graph, text = variants.replay(source, mode)
        record["graph"] = graph
        if mode == "type_only" or (mode == "roles" and not graph):
            record["graph_status"] = "absent"
        elif mode == "roles":
            record["graph_status"] = "roles_only"
        if mode == "without_schema":
            record.pop("partial_schema")
        return record, text
    body, sep, rules = user["content"].rpartition("\n\n")
    if (system != {"role": "system", "content": prompts.COMPILER} or user["role"] != "user"
            or not sep or not (rules == prompts.COMPILER_RULES or rules.startswith("Use every required type."))
            or not body.endswith("\nEvidence:\n" + compact(record["evidence"]))
            or "\nProvider schema:\n" not in body):
        raise ValueError("Unexpected source Compiler template")
    return record, body + sep + prompts.COMPILER_RULES


def generate(index, requirement, db, call, path, frozen=None, mode="unified", seed=42):
    if frozen is not None:
        record, user = frozen_input(frozen, mode)
        if path.exists():
            record = json.loads(path.read_text())
    elif path.exists():
        record = json.loads(path.read_text())
    else:
        record = {"row": index, "requirement": requirement}
        if mode not in ("direct", "without_kg"):
            record["evidence"] = retrieval.retrieve(db, requirement)
    if (record["row"], record["requirement"]) != (index, requirement):
        raise ValueError("Checkpoint does not match the requirement")
    if "status" in record:
        if not path.exists():
            write_json(path, record)
        return record
    record.pop("transport_error", None)
    record.update(arm=mode, seed=seed)

    def stage(name, system, user):
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        if name in record:
            if record[name]["messages"] != messages:
                raise ValueError("Checkpoint messages changed")
            return record[name]["text"]
        start = time.monotonic()
        try:
            reply = call(name, messages)
        except Exception as exc:
            record["transport_error"] = {"stage": name, "error": str(exc)[:700]}
            write_json(path, record)
            raise
        record[name] = dict(reply, messages=messages, elapsed=time.monotonic() - start)
        write_json(path, record)
        return reply["text"]

    if mode in variants.SINGLE:
        schema = None
        if mode == "retrieval_schema":
            keys = record["evidence"]["candidates"]
            schema = retrieval.lookup(db, keys)
            record["schema_keys"] = keys
            record["partial_schema"] = [k for k, obj in schema.items() if obj.get("partial")]
        user = variants.single(requirement, record.get("evidence"), schema)
    elif frozen is None:
        no_kg = mode == "without_kg"
        plan = (variants.no_kg_planner(requirement) if no_kg
                else prompts.planner(requirement, record["evidence"]))
        raw = stage("planner", prompts.PLANNER, plan)
        try:
            types, graph, state = ir.parse(raw)
            record.update(types=types, graph=graph, graph_status=state)
            schema = retrieval.lookup(db, types)
        except (ValueError, RecursionError) as exc:
            record.update(status="invalid_plan", diagnostic=str(exc))
            write_json(path, record)
            return record
        record["partial_schema"] = [key for key, obj in schema.items() if obj.get("partial")]
        user = (variants.no_kg_compiler(requirement, types, graph, schema) if no_kg
                else prompts.compiler(requirement, types, graph, schema, record["evidence"]))
    classify(record, stage("compiler", prompts.COMPILER, user))
    if record["status"] == "ok":
        dest = path.parent / "hcl" / path.stem
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "main.tf").write_text(record["hcl"] + "\n")
    write_json(path, record)
    return record


def run_path(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) or (RUNS / name).is_symlink():
        raise ValueError("Invalid run ID")
    return RUNS / name


def frozen_rows(name, config, dataset):
    source = run_path(name)
    previous = json.loads((source / "run.json").read_text())
    if previous.get("mode", "unified") != "unified":
        raise ValueError("Expected a Unified source run")
    if config["mode"] in variants.REPLAY and previous.get("compiler_from"):
        raise ValueError("Select an original run with saved Planner responses")
    for key in ("model", "rows", "temperature", "top_p", "max_tokens", "enable_thinking"):
        if previous[key] != config[key]:
            raise ValueError(f"Frozen experiment setting changed: {key}")
    if config["mode"] not in ("type_only", "roles", "roles_edges") and previous["seed"] != config["seed"]:
        raise ValueError("Frozen experiment setting changed: seed")
    for f in INPUTS:
        if previous["hashes"][f.name] != config["hashes"][f.name]:
            raise ValueError(f"Frozen input changed: {f.name}")
    fingerprint = hashlib.sha256((source / "run.json").read_bytes())
    records = {}
    for i in config["rows"]:
        raw = (source / f"{i:03d}.json").read_bytes()
        fingerprint.update(hashlib.sha256(raw).digest())
        item = json.loads(raw)
        if item["row"] != i or item["requirement"] != dataset[i-1]:
            raise ValueError(f"Frozen row mismatch: {i}")
        frozen_input(item, config["mode"])
        records[i] = item
    config["frozen_sha256"] = fingerprint.hexdigest()
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=str)
    parser.add_argument("--model", required=True, help="Served name on the local vLLM endpoint")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--rows", type=int, nargs="+", help="1-based; default: all tasks")
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--mode", choices=variants.MODES, default="unified")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--compiler-from", help="Replay a completed Unified run from runs/")
    args = parser.parse_args()
    if args.mode in variants.REPLAY and not args.compiler_from:
        parser.error(f"{args.mode} requires --compiler-from")
    if args.compiler_from is not None and not args.compiler_from:
        parser.error("Empty source run ID")
    if args.compiler_from and args.mode not in (*variants.REPLAY, "unified"):
        parser.error(f"{args.mode} cannot replay a saved plan")
    root = run_path(args.run_id)
    if not 1 <= args.port <= 65535 or args.max_tokens < 1:
        parser.error("Invalid port or output budget")
    dataset = tasks()
    rows = args.rows or list(range(1, len(dataset) + 1))
    if len(set(rows)) != len(rows) or not all(1 <= i <= len(dataset) for i in rows):
        parser.error("Invalid row selection")
    if args.compiler_from == args.run_id:
        parser.error("A frozen run needs a new run ID")
    db = None if args.compiler_from or args.mode == "direct" else retrieval.connect()
    files = [Path(__file__), ROOT / "ir.py", ROOT / "retrieval.py", ROOT / "prompts.py",
             Path(variants.__file__), *INPUTS]
    config = dict(vars(args), rows=rows, temperature=0.2, top_p=0.95,
                  planner_format="json_object",
                  enable_thinking=False, hashes={p.name: digest(p) for p in files})
    frozen = frozen_rows(args.compiler_from, config, dataset) if args.compiler_from else {}
    root.mkdir(parents=True, exist_ok=True)
    lock = (root / ".lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    manifest = root / "run.json"
    if manifest.exists() and json.loads(manifest.read_text()) != config:
        raise ValueError("Run inputs changed. Choose a different run_id.")
    write_json(manifest, config)

    @cache
    def endpoint():
        models = local_api(args.port, "/v1/models")
        if not any(m["id"] == args.model for m in models["data"]):
            raise ValueError("Requested model is not served")
        return args.port

    for i in rows:
        item = generate(i, dataset[i-1], db, lambda stage, msgs: request(endpoint(), config, stage, msgs),
                        root / f"{i:03d}.json", frozen=frozen.get(i), mode=args.mode, seed=args.seed)
        print(i, item["status"], item.get("graph_status", "-"), flush=True)


if __name__ == "__main__":
    main()
