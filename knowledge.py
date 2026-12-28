"""Build only from the installed provider and its official Markdown files."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import tarfile

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DB = DATA / "provider.sqlite"
AWS = "registry.terraform.io/hashicorp/aws"
VERSION = "5.90.0"
HCL = ROOT / "tools/hcl"


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_hcl(snippets):
    payload = "".join(json.dumps(code) + "\n" for code in snippets)
    parsed = subprocess.run([HCL], input=payload, text=True, check=True,
                            stdout=subprocess.PIPE, timeout=120)
    return [json.loads(line) for line in parsed.stdout.splitlines()]


def export_schema():
    env = dict(PATH=os.environ["PATH"], CHECKPOINT_DISABLE="1",
               TF_CLI_CONFIG_FILE=str(DATA / "terraform.rc"), TF_IN_AUTOMATION="1")
    def tf(*args):
        return subprocess.check_output(["terraform", *args], cwd=DATA, env=env, timeout=120)

    tf("init", "-backend=false", "-input=false", "-no-color")
    info = json.loads(tf("version", "-json"))
    if info["provider_selections"].get(AWS) != VERSION:
        raise ValueError("Terraform selected a different AWS provider")
    return tf("providers", "schema", "-json")


def catalog(schema):
    return {prefix + name: spec["block"]
            for group, prefix in [("resource_schemas", ""), ("data_source_schemas", "data.")]
            for name, spec in schema[group].items()}


def project(block):
    """Group fields by schema flags. Keep nested structure and cardinalities."""
    out = {}
    for name, spec in sorted(block.get("attributes", {}).items()):
        flags = [k for k in ("required", "optional", "computed", "sensitive", "deprecated")
                 if spec.get(k)]
        out.setdefault("+".join(flags), {})[name] = spec.get("type", spec.get("nested_type"))
    for name, spec in sorted(block.get("block_types", {}).items()):
        item = {k: spec[k] for k in ("nesting_mode", "min_items", "max_items") if k in spec}
        out.setdefault("blocks", {})[name] = dict(item, **project(spec["block"]))
    return out


def docs_for(types):
    archive = DATA / f"aws-{VERSION}.tar.gz"
    pattern = rf"terraform-provider-aws-{re.escape(VERSION)}/website/docs/(r|d)/(\w+)\.html\.markdown"
    with tarfile.open(archive, "r|gz") as package:
        for member in package:
            match = re.fullmatch(pattern, member.name)
            if not match or not member.isfile():
                continue
            name = ("data." if match[1] == "d" else "") + "aws_" + match[2]
            if name not in types:
                continue
            text = package.extractfile(member).read().decode()
            desc = re.search(r"^description:\s*(?:\|[-+]?)?\s*([^\n]+)", text, re.M)
            yield name, member.name, text, desc[1].strip(" '") if desc else ""


FENCES = re.compile(r"^\x60\x60\x60(?:hcl|terraform)?[ \t]*\n(.*?)^\x60\x60\x60[ \t]*$", re.I | re.M | re.S)


def populate(db, provider):
    types = catalog(provider)
    docs = {}
    snippets = []
    source_hash = hashlib.sha256()
    for name, path, text, summary in docs_for(types):
        docs[name] = summary
        source_hash.update(path.encode() + b"\0" + text.encode())
        for m in FENCES.finditer(text):
            snippets.append((name, text.count("\n", 0, m.start()) + 1, m[1].strip()))
    if not snippets:
        raise ValueError("Missing official examples")
    db.executescript("""
      CREATE TABLE nodes(key TEXT PRIMARY KEY, doc TEXT, schema TEXT NOT NULL);
      CREATE VIRTUAL TABLE search USING fts5(key UNINDEXED, words, tokenize='porter unicode61');
      CREATE TABLE examples(doc TEXT, line INTEGER, code TEXT, PRIMARY KEY(doc, line));
      CREATE TABLE edges(src TEXT, field TEXT, dst TEXT, attr TEXT, doc TEXT, line INTEGER,
                         PRIMARY KEY(src,field,dst,attr,doc,line));
    """)
    for name, block in sorted(types.items()):
        doc = docs.get(name, "")
        db.execute("INSERT INTO nodes VALUES(?,?,?)", (name, doc, compact(project(block))))
        words = name.removeprefix("data.").removeprefix("aws_").replace("_", " ")
        db.execute("INSERT INTO search VALUES(?,?)", (name, words + " " + doc))
    errors = 0
    parsed = parse_hcl(code for _, _, code in snippets)
    for (owner, line, code), result in zip(snippets, parsed, strict=True):
        if result.get("error"):
            errors += 1
            continue
        if owner not in result["types"]:
            continue
        db.execute("INSERT INTO examples VALUES(?,?,?)", (owner, line, code))
        for edge in result["references"]:
            src, dst = edge["from"], edge["to"]
            if src in types and dst in types:
                db.execute("INSERT OR IGNORE INTO edges VALUES(?,?,?,?,?,?)",
                           (src, edge["field"], dst, edge["attribute"], owner, line))
    return dict(provider=VERSION, resources=len(provider["resource_schemas"]),
                data_sources=len(provider["data_source_schemas"]), documents=len(docs),
                docs_sha256=source_hash.hexdigest(), snippets=len(snippets), parse_errors=errors,
                examples=db.execute("SELECT count(*) FROM examples").fetchone()[0],
                edges=db.execute("SELECT count(*) FROM edges").fetchone()[0])

def build():
    raw = export_schema()
    with tempfile.TemporaryDirectory(dir=DATA) as tmp:
        path = Path(tmp) / DB.name
        schema = Path(tmp) / "schema.json"
        schema.write_bytes(raw)
        db = sqlite3.connect(path)
        try:
            with db:
                info = populate(db, json.loads(raw)["provider_schemas"][AWS])
                if not info["edges"]:
                    raise ValueError("Empty reference graph")
                info.update(schema_sha256=digest(schema), builder_sha256=digest(Path(__file__)),
                            parser_sha256=digest(HCL))
                db.execute("CREATE TABLE manifest(info TEXT)")
                db.execute("INSERT INTO manifest VALUES(?)", (compact(info),))
        finally:
            db.close()
        schema.replace(DATA / "schema.json")
        path.replace(DB)
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    build()
