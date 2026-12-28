"""One sandboxed task. No model calls, Terraform apply or online provider reads."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from opa_evaluator import opa_evaluate
from provider_normalization import add_static_settings_to_all_aws_providers
import static_offline_plan


def check_versions(selected, lock):
    pinned = dict(re.findall(r'provider "([^"]+)" \{\s*version\s*=\s*"([^"]+)"', lock))
    if not selected or any(pinned.get(name) != version for name, version in selected.items()):
        raise RuntimeError(f"Provider selection outside the evaluation lock: {selected}")


def command(args, cwd, timeout):
    proc = subprocess.run(args, cwd=cwd, timeout=timeout, capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def evaluate(hcl, policy):
    result = dict(validate=False, plan=False, strict=False, stage="validate", step="prepare")
    work = Path.cwd()
    try:
        if not re.search(r'provider\s+"aws"\s*\{', hcl):
            hcl += '\nprovider "aws" {\n region = "us-east-1"\n}\n'
        hcl = add_static_settings_to_all_aws_providers(hcl)
        if "required_providers" not in hcl:
            hcl = Path("/inputs/main.tf").read_text() + "\n" + hcl
        Path("main.tf").write_text(hcl)
        # init prunes unused providers in this job's tmpfs. The master lock is read-only.
        master = Path("/inputs/.terraform.lock.hcl")
        shutil.copyfile(master, ".terraform.lock.hcl")
        for args in (["init", "-input=false", "-backend=false", "-get=false"],
                     ["validate"]):
            result["step"] = args[0]
            rc, out, err = command(["terraform", *args, "-no-color"], work, 100)
            if rc:
                return dict(result, returncode=rc, diagnostic=(err + "\n" + out).strip()[:16000])
            if args[0] == "init":
                info = subprocess.check_output(["terraform", "version", "-json"], timeout=30)
                result["providers"] = json.loads(info)["provider_selections"]
                check_versions(result["providers"], master.read_text())
        result.update(validate=True, stage="plan", step="plan")
        plan = work / "plan.json"
        static_offline_plan.generate(work, plan, dict(os.environ), 100)
        result.update(plan=True, stage="opa", step="opa")
        passed, message = opa_evaluate(plan, policy, command)
        step = "pass" if passed else "opa"
        return dict(result, strict=passed, diagnostic=message[:4000], stage=step, step=step)
    except static_offline_plan.OfflinePlanError as exc:
        return dict(result, step=exc.step, returncode=exc.code,
                    diagnostics=exc.diagnostics, diagnostic=str(exc)[:16000])
    except subprocess.TimeoutExpired as exc:
        step = exc.cmd[1] if exc.cmd[0] == "terraform" else exc.cmd[0]
        return dict(result, step=step, timeout_seconds=exc.timeout, diagnostic=str(exc))
    except ValueError as exc:
        return dict(result, diagnostic=str(exc)[:4000])


if __name__ == "__main__":
    print(json.dumps(evaluate(**json.load(sys.stdin))))
