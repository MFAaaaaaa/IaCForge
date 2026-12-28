"""Offline scoring only. Run after generation, never feedback into the prompts."""
import argparse
import csv
import json
from pathlib import Path
from collections import Counter
import subprocess

from knowledge import ROOT, DATA, compact, digest
from run import INPUTS, run_path, write_json

BENCH = ROOT / "benchmark"
PROVIDERS = BENCH / "providers"
STAGES = ("validate", "plan", "strict")


def sandbox(hcl, policy):
    cmd = ["bwrap", "--die-with-parent", "--unshare-all", "--new-session",
           "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
           "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin",
           "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
           "--tmpfs", "/job", "--chdir", "/job", "--ro-bind", str(DATA / "mirror"), "/mirror"]
    for path in (DATA / "main.tf", DATA / "schema.json", PROVIDERS / "terraform.rc",
                 PROVIDERS / ".terraform.lock.hcl"):
        cmd.extend(["--ro-bind", str(path), "/inputs/" + path.name])
    for file in BENCH.glob("*.py"):
        cmd.extend(["--ro-bind", str(file), "/bench/" + file.name])
    cmd.extend(["/usr/bin/python3", "-B", "/bench/worker.py"])
    env = dict(PATH="/usr/local/bin:/usr/bin:/bin", HOME="/tmp", CHECKPOINT_DISABLE="1",
               TF_CLI_CONFIG_FILE="/inputs/terraform.rc", TF_IN_AUTOMATION="1", TF_INPUT="0", GOMAXPROCS="2",
               AWS_ACCESS_KEY_ID="offline", AWS_SECRET_ACCESS_KEY="offline", AWS_SESSION_TOKEN="offline",
               AWS_REGION="us-east-1", AWS_DEFAULT_REGION="us-east-1", AWS_EC2_METADATA_DISABLED="true")
    p = subprocess.run(cmd, input=compact({"hcl": hcl, "policy": policy}), capture_output=True,
                       text=True, timeout=620, env=env)
    if p.returncode:
        raise RuntimeError(f"Offline worker unavailable: {p.stderr[-1000:]}")
    return json.loads(p.stdout)


def evaluator_spec():
    files = [Path(__file__), *BENCH.glob("*.py"), BENCH / "tasks.csv", DATA / "main.tf",
             DATA / "schema.json", PROVIDERS / "main.tf", PROVIDERS / "terraform.rc",
             PROVIDERS / ".terraform.lock.hcl"]
    hashes = {str(f.relative_to(ROOT)): digest(f) for f in files}
    for binary in ("terraform", "opa"):
        hashes[binary] = digest(Path("/usr/local/bin") / binary)
    return hashes


def evaluate_record(item, policy, destination, source):
    if destination.exists():
        result = json.loads(destination.read_text())
        if result["source"] != source or result["row"] != item["row"]:
            raise ValueError(f"Generated record changed: {item['row']}")
        return result
    if item.get("hcl"):
        result = sandbox(item["hcl"], policy)
    else:
        result = dict(validate=False, plan=False, strict=False, stage=item["status"],
                      step="generation", diagnostic=item.get("diagnostic", item["status"]))
    result.update(source=source, row=item["row"])
    write_json(destination, result)
    return result


def score(root):
    manifest = json.loads((root / "run.json").read_text())
    for p in INPUTS:
        if digest(p) != manifest["hashes"][p.name]:
            raise ValueError(f"Run input changed: {p.name}")
    with (BENCH / "tasks.csv").open(newline="", encoding="utf-8-sig") as stream:
        tasks = list(csv.DictReader(stream))
    indices = manifest["rows"]
    output = root / "evaluation"
    output.mkdir(exist_ok=True)
    spec = evaluator_spec()
    current = output / "evaluator.json"
    if current.exists() and json.loads(current.read_text()) != spec:
        raise ValueError("Evaluator changed; do not mix evaluator versions")
    write_json(current, spec)
    planned = manifest.get("mode") not in ("direct", "single_stage_kg", "retrieval_schema")
    extras = ("typed", "graph", "type_covered", "strict_with_types") if planned else ()
    totals = dict.fromkeys((*STAGES, *extras), 0)
    statuses = Counter()
    tokens = Counter()
    done = 0
    for i in indices:
        path = root / f"{i:03d}.json"
        if not path.exists():
            continue
        item = json.loads(path.read_text())
        if "status" not in item:
            continue
        if item["row"] != i or item["requirement"] != tasks[i-1]["Prompt"]:
            raise ValueError(f"Mismatched row {i}")
        result = evaluate_record(item, tasks[i-1]["Rego intent"], output / path.name, digest(path))
        done += 1
        statuses[item["status"]] += 1
        for stage in ("planner", "compiler"):
            if stage in item:
                usage = item[stage].get("usage")
                if usage:
                    tokens["input"] += usage["prompt_tokens"]
                    tokens["output"] += usage["completion_tokens"]
                else:
                    tokens["calls_missing_usage"] += 1
        for key in STAGES:
            totals[key] += int(result[key])
        if planned:
            totals["typed"] += int("compiler" in item)
            totals["graph"] += int(item.get("graph_status") == "accepted" and "compiler" in item)
            totals["type_covered"] += int(item["status"] == "ok")
            totals["strict_with_types"] += int(item["status"] == "ok" and result["strict"])
    summary = dict(tasks=len(indices), finished=done, pending=len(indices)-done,
                   generation_status=statuses, tokens=tokens, **totals)
    if done == len(indices):
        summary["percent"] = {k: round(100*v/done, 2) for k, v in totals.items()}
    write_json(output / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    name = parser.parse_args().run_id
    print(json.dumps(score(run_path(name)), indent=2))
