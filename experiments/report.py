"""Check saved row alignment and compare two completed runs on the same tasks."""
import argparse
import json
import math
from pathlib import Path
from statistics import median

from knowledge import digest
from score import STAGES


def cost(rows):
    # Count the original Planner once per attempted task, but not as a new API call.
    usage = {"input": 0, "output": 0}
    times = []
    new_calls = reused = 0
    for item in rows:
        elapsed = 0
        for key in ("planner", "compiler"):
            if key not in item:
                continue
            reply = item[key]
            u = reply["usage"]
            if not u or u["prompt_tokens"] + u["completion_tokens"] != u["total_tokens"]:
                raise ValueError("Missing or inconsistent API usage")
            usage["input"] += u["prompt_tokens"]
            usage["output"] += u["completion_tokens"]
            elapsed += reply["elapsed"]
            if key == "planner" and item.get("planner_reused"):
                reused += 1
            else:
                new_calls += 1
        times.append(elapsed)
    return dict(mean_input=usage["input"]/len(times), mean_output=usage["output"]/len(times),
                mean_total=sum(usage.values())/len(times), median_s=median(times),
                p95_s=sorted(times)[math.ceil(.95 * len(times)) - 1], inference_s=sum(times),
                planner_reused=reused, new_calls=new_calls)


def paired(left, right, n):
    a, b = len(left - right), len(right - left)
    p = min(1., 2 * sum(math.comb(a+b, i) for i in range(min(a, b)+1)) / 2**(a+b))
    return dict(left_only=a, right_only=b, shared=len(left & right), neither=n-len(left | right),
                delta_pp=100*(a-b)/n, exact_two_sided_p=p)


def measure(folder):
    config = json.loads((folder / "run.json").read_text())
    ids = config["rows"]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("Expected distinct task IDs")
    rows = []
    totals = dict.fromkeys(STAGES, 0)
    wins = set()
    for i in ids:
        file = folder / f"{i:03d}.json"
        item = json.loads(file.read_text())
        result = json.loads((folder / "evaluation" / file.name).read_text())
        if result["row"] != i or item["row"] != i or result["source"] != digest(file):
            raise ValueError(f"Misaligned task: {file}")
        rows.append(item)
        for key in STAGES:
            totals[key] += int(result[key])
        if result["strict"]:
            wins.add(i)
    summary = json.loads((folder / "evaluation/summary.json").read_text())
    if summary["pending"] or summary["finished"] != len(rows) or any(
        summary[k] != totals[k] for k in STAGES
    ):
        raise ValueError(f"Run totals do not match the rows: {folder}")
    tasks = {r["row"]: r["requirement"] for r in rows}
    return dict(tasks=len(rows), **totals, **cost(rows)), tasks, wins


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    args = parser.parse_args()
    left, tasks, a = measure(args.left)
    right, other, b = measure(args.right)
    if tasks != other:
        parser.error("Runs must have the same task IDs and requirements")
    print(json.dumps(dict(left=left, right=right, strict=paired(a, b, len(tasks))), indent=2))
