"""Build an isolated AWS 5.100.0 workspace for the provider transfer experiment."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from knowledge import AWS, ROOT, VERSION, digest

TARGET = "5.100.0"
ARCHIVE = "f71c0b30c90306378d58ab95af4182587459866b4554c842a57bb4b33ebd6759"
PLUGIN = "8cb98768bcea942df561a918d65a8751f787ab348f7498bdfe6667dffcebd528"
SCHEMA = "854edf85a8778a3e3e997760ddd6d820a96334a7f4c63cd8806f59747c92efa4"
LOCK = "h1:edXOJWE4ORX8Fm+dpVpICzMZJat4AX0VRCAy/xkcOc0="


def build(dest, archive, plugin):
    if digest(archive) != ARCHIVE:
        raise ValueError("Unexpected AWS 5.100.0 source archive")
    with plugin.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != PLUGIN:
            raise ValueError("Unexpected Linux AMD64 provider binary")
    for directory in ("data", "tools", "experiments", "benchmark/providers"):
        (dest / directory).mkdir(parents=True)
    for name in ("knowledge.py", "retrieval.py", "ir.py", "run.py", "score.py",
                 "experiments/variants.py", "experiments/report.py", "tools/hcl",
                 "data/prompts.json", "benchmark/tasks.csv",
                 "benchmark/providers/terraform.rc", "LICENSE.txt"):
        shutil.copy2(ROOT / name, dest / name)
    for path in (ROOT / "benchmark").glob("*.py"):
        name = "frozen_worker.py" if path.name == "worker.py" else path.name
        shutil.copy2(path, dest / "benchmark" / name)
    shutil.copy2(Path(__file__).with_name("verified_worker.py"), dest / "benchmark/worker.py")
    shutil.copy2(archive, dest / f"data/aws-{TARGET}.tar.gz")
    shutil.copy2(ROOT / "data/terraform.rc", dest / "data/terraform.rc")
    for name in ("prompts.py", "data/main.tf", "benchmark/providers/main.tf",
                 "data/.terraform.lock.hcl", "benchmark/providers/.terraform.lock.hcl"):
        text = (ROOT / name).read_text().replace(VERSION, TARGET)
        if name.endswith(".hcl"):
            text = text.replace("h1:F7mwxvg2vgUZ3GEMPu5qktswPYoAHic1Gab+veOyvM8=", LOCK)
        (dest / name).write_text(text)
    mirror = dest / "data/mirror"
    aws = mirror / AWS / TARGET / "linux_amd64"
    aws.mkdir(parents=True)
    shutil.copy2(plugin, aws / f"terraform-provider-aws_v{TARGET}_x5")
    shutil.copy2(plugin.with_name("LICENSE.txt"), aws / "LICENSE.txt")
    for name in ("random", "helm", "kubernetes"):
        path = Path(AWS).parent / name
        shutil.copytree(ROOT / "data/mirror" / path, mirror / path)
    subprocess.run([sys.executable, "-B", "-c",
                    f"import knowledge as k; k.VERSION={TARGET!r}; k.build()"],
                   cwd=dest, check=True, timeout=350)
    if digest(dest / "data/schema.json") != SCHEMA:
        raise ValueError("AWS 5.100.0 schema mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory outside the project")
    parser.add_argument("archive", type=Path, help="Official provider source tarball")
    parser.add_argument("plugin", type=Path, help="Unpacked provider binary alongside LICENSE.txt")
    args = parser.parse_args()
    dest = args.output.resolve()
    if dest.exists() or args.output.is_symlink() or dest.is_relative_to(ROOT):
        parser.error("Choose a new directory outside the project")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work = Path(tmp) / "project"
        build(work, args.archive, args.plugin)
        work.rename(dest)
    print("AWS", TARGET, "ready in", dest)


if __name__ == "__main__":
    main()
