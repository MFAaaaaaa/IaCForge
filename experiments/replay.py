"""Rescore a legacy 14B log and an IaCForge run under the same evaluator."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import fcntl
import hashlib
import json
from pathlib import Path
import re

from knowledge import digest
from run import INPUTS, run_path, write_json
from score import BENCH, STAGES, evaluate_record, evaluator_spec


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load_records(csv_path, log_path, current):
    rows = read_csv(csv_path)
    tasks = read_csv(BENCH / "tasks.csv")
    log = log_path.read_text()
    indices = list(range(1, 459))
    logged = re.findall(r"\[PROGRESS\] model=qwen2\.5-coder-14b row=(\d+)/458", log)
    codes = re.findall(r" - Code is: (.*?) \(eval_verigraph\.py:\d+\)", log, re.S)
    config = json.loads((current / "run.json").read_text())
    if (len(rows) != 458 or len(codes) != 458 or len(tasks) != 458 or
            list(map(int, logged)) != indices or config["rows"] != indices or
            config["model"] != "qwen2.5-coder-14b"):
        raise ValueError("Expected two complete, ordered Qwen2.5-Coder-14B runs")
    for path in INPUTS:
        if digest(path) != config["hashes"][path.name]:
            raise ValueError(f"Changed generation input: {path.name}")
    jobs = []
    for i, row, code, task in zip(indices, rows, codes, tasks, strict=True):
        path = current / f"{i:03d}.json"
        item = json.loads(path.read_text())
        original = json.loads((current / "evaluation" / path.name).read_text())
        if (not code.strip() or code.strip() not in row["LLM Output #0"] or
                any(task[k] != row[k] for k in ("Prompt", "Rego intent", "Reference output")) or
                item["row"] != i or item["requirement"] != task["Prompt"] or
                original["row"] != i or original["source"] != digest(path) or "status" not in item):
            raise ValueError(f"Input mismatch for task {i}")
        jobs.append(("old", {"row": i, "hcl": code}, task["Rego intent"]))
        jobs.append(("new", item, task["Rego intent"]))
    return jobs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=run_path)
    parser.add_argument("--old-csv", type=Path, required=True)
    parser.add_argument("--old-log", type=Path, required=True)
    parser.add_argument("--current", type=run_path, required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 33), default=4)
    args = parser.parse_args()
    root = args.output
    if root == args.current or (root / "run.json").exists():
        parser.error("Use a new output ID, not a generation run")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (root / ".lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    hashes = {"replay": digest(Path(__file__)), "old_csv": digest(args.old_csv),
              "old_log": digest(args.old_log), "new_run": digest(args.current / "run.json"),
              "evaluator": evaluator_spec()}
    manifest = root / "manifest.json"
    if manifest.exists() and json.loads(manifest.read_text()) != hashes:
        raise ValueError("Frozen inputs or evaluator changed; use a new output ID")
    jobs = load_records(args.old_csv, args.old_log, args.current)
    write_json(manifest, hashes)
    for side in ("old", "new"):
        (root / side).mkdir(exist_ok=True)

    def replay(side, item, policy):
        hcl = item.get("hcl", "")
        source = hashlib.sha256(hcl.encode()).hexdigest()
        path = root / side / f"{item['row']:03d}.json"
        return side, evaluate_record(item, policy, path, source)

    totals = {side: Counter() for side in ("old", "new")}
    with ThreadPoolExecutor(args.workers) as pool:
        pending = [pool.submit(replay, *job) for job in jobs]
        try:
            for count, future in enumerate(as_completed(pending), 1):
                side, result = future.result()
                totals[side].update({key: int(result[key]) for key in STAGES})
                totals[side]["finished"] += 1
                if count % 20 == 0 or count == len(jobs):
                    print(f"{count}/{len(jobs)}", json.dumps(totals), flush=True)
        except BaseException:
            for job in pending:
                job.cancel()
            raise
    if hashes["evaluator"] != evaluator_spec():
        raise RuntimeError("Evaluator changed during replay")
    write_json(root / "summary.json", totals)


if __name__ == "__main__":
    main()
