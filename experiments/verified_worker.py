"""Verify both the installed provider and the per-task AWS lock after init."""
import json
from pathlib import Path
import re
import sys
import frozen_worker as base

AWS = "registry.terraform.io/hashicorp/aws"
VERSION = "5.100.0"
check_master = base.check_versions
observed = {}


def verify_init(selected, master):
    actual = Path(".terraform.lock.hcl").read_text()
    found = re.findall(r'provider "registry\.terraform\.io/hashicorp/aws" \{\s*version\s*=\s*"([^"]+)"', actual)
    if found != [VERSION] or selected.get(AWS) != VERSION:
        raise RuntimeError(f"Wrong AWS after init: lock={found!r}, selected={selected.get(AWS)!r}")
    check_master(selected, master)
    check_master(selected, actual)
    observed["aws_lock_after_init"] = found[0]


if __name__ == "__main__":
    base.check_versions = verify_init
    result = base.evaluate(**json.load(sys.stdin))
    print(json.dumps(dict(result, **observed)))
