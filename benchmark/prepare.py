"""Prepare one-to-one benchmark inputs; generation sees only the public requirement."""
import csv
import json
from pathlib import Path

SOURCE = Path(__file__).with_name("tasks.csv")
OUTPUT = SOURCE.parent.parent / "data/prompts.json"


def requirements():
    with SOURCE.open(encoding="utf-8-sig", newline="") as stream:
        prompts = [row["Prompt"] for row in csv.DictReader(stream)]
    if len(prompts) != 458 or not all(p.strip() for p in prompts):
        raise ValueError("Expected all 458 nonempty requirements")
    return prompts


if __name__ == "__main__":
    text = json.dumps(requirements(), ensure_ascii=False, indent=2) + "\n"
    if OUTPUT.exists() and OUTPUT.read_text() != text:
        raise ValueError("Existing prompts differ from the dataset")
    if not OUTPUT.exists():
        OUTPUT.write_text(text)
