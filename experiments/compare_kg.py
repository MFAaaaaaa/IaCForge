"""Read-only catalog comparison for IaCForge and the published GR-Ref artifact.
Run after building IaCForge's AWS 5.90.0 index and HCL helper (see its README).
From the repository root, with the ZIP from https://zenodo.org/records/20272829:
    python -m experiments.compare_kg --repo . --artifact ../iac-research-code-replication-package.zip --out ../kg-audit-replay
Only Python stdlib, the user's IaCForge modules and its compiled HCL helper are used.
The Zenodo archive is read as ZIP/JSON/text only. No notebook code is executed.
No LLM, Terraform plan/apply, AWS account, or network request is used by this audit.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
import sys
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

ROOT = "iac-research-without-agent/"
NB = ROOT + "notebooks_kg_construction/"
ARTIFACT_MD5 = "0a0568f4c9906dc8c46a1f8241a5af61"
TARGET = "5.90.0"
ORDER = ["restricted", "all_managed", "restricted_plus_data", "full"]


def digest(path, name="sha256"):
    h = hashlib.new(name)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def load_artifact(path):
    if digest(path, 'md5') != ARTIFACT_MD5:
        raise ValueError("Use the ZIP of Zenodo record 20272829 (v1); MD5 differs.")
    with zipfile.ZipFile(path) as z:
        def jsonfile(name):
            return json.loads(z.read(name))

        def logs(name, i):
            cell = jsonfile(NB + name + ".ipynb")["cells"][i]
            return "".join("".join(o.get("text", [])) for o in cell["outputs"])

        def keys(folder):
            return {PurePosixPath(n).stem for n in z.namelist()
                    if n.startswith(NB + folder + "/") and n.endswith(".json")}

        rows = list(csv.DictReader(io.StringIO(z.read(ROOT + "data/iac_eval.csv").decode("utf-8-sig"))))
        raw = set(jsonfile(ROOT + 'data/tf_docs/unique_terraform_resources.json')["resources"])
        assert raw == {s.strip() for row in rows for s in row["Resource"].split(",") if s.strip()}
        files = keys("output_schemas")
        assert files == keys("terraform_json_docs_with_summaries") and files <= raw
        log_import = logs("build_knowledge_graph", 2)
        graph = set(re.findall(r"Created resource: (\S+)", log_import))
        assert graph == {s for s in files if s.startswith("aws_")}
        raw_relations = keys("reference_relations")
        attempts = [(s, r["argument_path"], r["target_resource_type"], r["references_output"].split(".")[-1])
                    for s in sorted(raw_relations)
                    for r in jsonfile(NB + "reference_relations/" + s + ".json")]
        log = logs("relations_reference", 9)
        failed = [tuple(x.strip() for x in row) for row in re.findall(
            r"  src\.resource=(.+?), id/name=(.+?)\s*\n  tgt\.resource=(.+?), name=(.+?)\s*\n", log)]
        assert len(attempts) == len(set(attempts)) == 793
        assert len(failed) == len(set(failed)) == 238 and set(failed) <= set(attempts)
        assert log.count("Created or confirmed REFERENCES") == 555
        assert len(graph) == 198 and files - graph == {"null_resource"}
        return rows, raw, files, graph, raw_relations, set(attempts), set(failed)


def restrict(frozen, keep):
    # Rebuild BM25 statistics in each arm. Retain an edge only when both endpoints
    # and the example's owner page exist in this arm. Examples are not rewritten.
    db = sqlite3.connect(":memory:")
    for table in ["nodes", "search", "examples", "edges"]:
        ddl = frozen.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
        db.execute(ddl)
        rows = frozen.execute("SELECT * FROM " + table + " ORDER BY rowid")
        fields = ",".join("?" for _ in rows.description)
        def allowed(row):
            return row[0] in keep and (table != 'edges' or (row[2] in keep and row[4] in keep))
        db.executemany("INSERT INTO " + table + " VALUES (" + fields + ")", (r for r in rows if allowed(r)))
    db.commit()
    return db


def summarize(rows):
    n = len(rows)
    pairs = sum(len(r["ref"]) for r in rows)
    result = {"tasks": n, "reference_pairs": pairs}
    for stage in ["seeds", "expanded"]:
        hits = sum(len(r[stage] & r["ref"]) for r in rows)
        returned = sum(len(r[stage]) for r in rows)
        result[stage] = {
            "hits": hits, "entries": returned,
            "reference_coverage_pct": round(100 * hits / pairs, 4) if pairs else None,
            "reference_hit_fraction_pct": round(100 * hits / returned, 4) if returned else None,
            "complete_tasks": sum(r["ref"] <= r[stage] for r in rows),
            "zero_hit_tasks": sum(not (r["ref"] & r[stage]) for r in rows),
            "managed_hits": sum(sum(not x.startswith('data.') for x in (r[stage] & r["ref"])) for r in rows),
            "data_hits": sum(sum(x.startswith('data.') for x in (r[stage] & r["ref"])) for r in rows)
        }
    return result


def compare(a, b, stage="expanded"):
    changes = Counter()
    for x, y in zip(a, b, strict=True):
        assert x["ref"] == y["ref"] and x['task'] == y['task']
        ax, by = (x[stage] & x["ref"]), (y[stage] & y["ref"])
        changes["added_hits"] += len(by - ax)
        changes["lost_hits"] += len(ax - by)
        changes["gained_tasks" if len(by) > len(ax) else "lost_tasks" if len(by) < len(ax) else "tied_tasks"] += 1
        changes["newly_complete"] += int(y["ref"] <= by and not x["ref"] <= ax)
        changes["no_longer_complete"] += int(x["ref"] <= ax and not y["ref"] <= by)
    return dict(changes)


def edge_str(edge):
    return f"{edge[0]}.{edge[1]} -> {edge[2]}.{edge[3]}"


def writejson(path, value):
    def convert(v):
        if isinstance(v, set):
            return sorted(v)
        raise TypeError(type(v))
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=convert)+"\n", encoding='utf-8')


def edge_matches(edges, rows):
    stats = Counter()
    found = {}
    for r in rows:
        witnessed = r['ref_edges'] & edges
        returned = r['surfaced'] & edges
        matched = witnessed & returned
        for label, subset in [('in_reference', witnessed), ('surfaced', returned),
                              ('both_same_task', matched)]:
            stats[label + '_pairs'] += len(subset)
            stats[label + '_tasks'] += int(bool(subset))
        if matched:
            found[str(r["task"])] = list(map(edge_str, sorted(matched)))
    return dict(stats), found


def overlap(a, b):
    return {"gr_ref":len(a), "iacforge":len(b), "intersection":len(a & b),
            "only_gr_ref":len(a - b), "only_iacforge":len(b - a)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo', type=Path, required=True)
    p.add_argument('--artifact', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--parser', type=Path)
    p.add_argument('--db', type=Path)
    args = p.parse_args()
    repo = args.repo.resolve()
    dbpath = (args.db or repo/'data/provider.sqlite').resolve()
    helper = (args.parser or repo/'tools/hcl').resolve()
    sys.path.insert(0, str(repo))
    import knowledge as k
    import retrieval as rt
    k.HCL = helper
    assert rt.CANDIDATES == 12
    args.out.mkdir(exist_ok=True, parents=True)
    original, raw, files, graph, proposals, attempts, failed = load_artifact(args.artifact)
    dataset = repo/'benchmark/tasks.csv'
    with dataset.open('r', encoding='utf-8-sig', newline='') as f:
        items = list(csv.DictReader(f))
    assert len(items) == len(original) == 458
    agreement = {field: sum(x[field] == y[field] for x, y in zip(items, original))
                 for field in ['Resource', 'Reference output', 'Rego intent', 'Prompt']}
    assert agreement['Resource'] == agreement['Reference output'] == 458
    parsed = k.parse_hcl(item['Reference output'] for item in items)
    assert len(parsed) == len(items) and not any(r.get('error') for r in parsed)
    frozen = sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True)
    meta = json.loads(frozen.execute('SELECT info FROM manifest').fetchone()[0])
    assert meta["provider"] == k.VERSION == TARGET
    for key, path in [('builder', repo/'knowledge.py'), ('parser', helper), ('schema', dbpath.parent/'schema.json')]:
        if key + '_sha256' in meta:
            assert digest(path) == meta[key + '_sha256']
    keys = {s for s, in frozen.execute("SELECT key FROM nodes")}
    managed = {s for s in keys if s.startswith("aws_")}
    data = {s for s in keys if s.startswith("data.aws_")}
    assert managed | data == keys and graph <= managed
    no_summary = {s for s, in frozen.execute("SELECT key FROM nodes WHERE doc=''")}
    records = list(frozen.execute("SELECT src,field,dst,attr,doc,line FROM edges ORDER BY 1,2,3,4,5,6"))
    E = {edge[:4] for edge in records}
    assert len(records) == meta["edges"] and len(keys) == meta['resources'] + meta['data_sources']
    refs = [{s for s in x['types'] if s.startswith(('aws_', 'data.aws_'))} for x in parsed]
    ref_edges = [{(e['from'], e['field'], e['to'], e['attribute']) for e in x["references"]
                  if e['from'] in keys and e['to'] in keys} for x in parsed]
    union = set.union(*refs)
    assert sum(map(len, refs)) == 2036
    def measure(subset):
        return {"unique_types": len(union & subset),
                "pairs": sum(len(r & subset) for r in refs),
                "tasks": sum(bool(r & subset) for r in refs)}
    missing = {e for e in failed if e[2] not in graph}
    supported = {e for e in missing if e[2] in keys}
    beyond_raw = {e for e in supported if e[2].removeprefix('data.') not in raw}
    subsets = {"proposed": attempts, "confirmed_by_log": attempts-failed, "failed": failed,
               "failed_target_absent": missing, "failed_target_absent_valid_type": supported,
               "failed_target_absent_valid_beyond_raw": beyond_raw}
    assert all(e[0] in graph and e[2] in graph for e in attempts-failed)
    original_edges = attempts - failed
    restricted_edges = {e[:4] for e in records if {e[0], e[2], e[4]} <= graph}
    common_endpoints = {e for e in E if {e[0], e[2]} <= graph}
    common = {
        "same_nodes_and_owner_pages": overlap(original_edges, restricted_edges),
        "require_named_target_attribute": overlap({e for e in original_edges if e[3]},
                                                  {e for e in restricted_edges if e[3]}),
        "same_nodes_all_owner_pages": overlap(original_edges, common_endpoints),
        "type_pairs_same_nodes_and_pages": overlap({(e[0],e[2]) for e in original_edges},
                                                  {(e[0],e[2]) for e in restricted_edges}),
        "all_pages_and_nodes": overlap(original_edges, E),
    }
    with (args.out/'same_scope_edges.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['source','field','target','attribute','gr_ref_log','iacforge_198','iacforge_full'])
        for e in sorted(original_edges | restricted_edges):
            writer.writerow([*e,int(e in original_edges),int(e in restricted_edges),int(e in E)])
    prov = {"provider": meta, "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
            "artifact_md5": ARTIFACT_MD5, "artifact_record": "https://zenodo.org/records/20272829",
            "sha256": {path.name: digest(path) for path in [repo/'knowledge.py', repo/'retrieval.py',
                      repo/'tools/main.go', dataset, helper, dbpath, dbpath.parent/'schema.json']}}
    result = {"sources": prov, "identical_cells_by_row": agreement,
              "published_artifact": {"raw_labels": len(raw), "schema_files": len(files),
                    "imported": len(graph), "excluded": files - graph, "relation_files": len(proposals),
                    "only_schema_files": files - proposals, "only_relation_files": proposals - files},
              "reference_types": {"managed": measure(managed), "data": measure(data),
                  "missing_managed": measure(managed - graph), "missing_typed": measure(union - graph),
                  "missing_managed_names": (union & managed) - graph, "data_names": union & data,
                  "missing_even_in_full": union - keys},
              "index": {"types": len(keys), "without_summary": no_summary,
                    "bare_name_collisions": len(managed & {t[5:] for t in data}),
                    "unique_edge_tuples": len(E), "edges_with_empty_attribute": sum(e[3]=='' for e in E),
                    "source_types": len({e[0] for e in E}), "incident_types": len({e[i] for e in E for i in (0,2)})},
              "common_scope_overlap":common, "relations": {}, "scope": {}, "changes": {}, "edge_examples": {}}
    print('Data, schema and artifact verified', flush=True)
    arms = {"restricted":graph, "all_managed":managed, "restricted_plus_data":graph | data, "full":keys}
    runs = {}
    for arm in ORDER:
        scope = arms[arm]
        db = frozen if arm == 'full' else restrict(frozen, scope)
        current = []
        for i, (row, truth, correct_edges) in enumerate(zip(items, refs, ref_edges, strict=True), 1):
            # The only query input is the prompt. All reference comparisons are post hoc.
            view = rt.retrieve(db, row["Prompt"])
            assert set(view['types']) <= scope
            current.append({"task":i, "ref":truth, "ref_edges":correct_edges,
                            "seeds":set(view["candidates"]), "expanded":set(view["types"]),
                            "surfaced":{tuple(e[:4]) for e in view["references"]["rows"]}})
        runs[arm] = current
        stats = summarize(current)
        stats.update({"catalog_size": len(scope),
                      "reference_pairs_in_catalog":sum(len(t & scope) for t in refs),
                      "edge_records":db.execute("SELECT count(*) FROM edges").fetchone()[0],
                      "distinct_edges":db.execute("SELECT count(*) FROM (SELECT DISTINCT src,field,dst,attr FROM edges)").fetchone()[0],
                      "all_ref_types_in_catalog_tasks":sum(t<=scope for t in refs)})
        for group, sub in [('shared',graph),('other_managed',managed-graph),('data',data)]:
            stats['expanded'][group+'_hits'] = sum(len(r['expanded'] & r['ref'] & sub) for r in current)
        result["scope"][arm] = stats
        print(arm, stats['seeds']['hits'], stats['expanded']['hits'], stats['expanded']['entries'], flush=True)
        if db is not frozen:
            db.close()
    # Same number of type entries per query, extending the lexical list instead of taking graph neighbors.
    flat = []
    try:
        for r, row in zip(runs['full'],items,strict=True):
            rt.CANDIDATES = len(r['expanded'])
            ranked = rt.retrieve(frozen, row['Prompt'])['candidates']
            flat.append({**r, 'expanded':set(ranked), 'surfaced':set()})
    finally:
        rt.CANDIDATES = 12
    result['full_lexical_at_matched_limit'] = summarize(flat)['expanded']
    result['full_lexical_at_matched_limit']['underfilled_tasks'] = sum(len(a['expanded'])<len(b['expanded']) for a,b in zip(flat,runs['full']))
    result['full_lexical_at_matched_limit']['delta_pp'] = round(100 * (
        result['scope']['full']['expanded']['hits']-result['full_lexical_at_matched_limit']['hits']) /
        result['scope']['full']['reference_pairs'],4)
    assert all(r['seeds'] <= q['expanded'] for r, q in zip(runs['full'], flat, strict=True))
    assert len(restricted_edges)==result['scope']['restricted']['distinct_edges']
    assert result['scope']['full']['expanded']['hits']==1148 and result['scope']['full']['seeds']['hits']==631
    assert result['scope']['full']['expanded']['entries']==9360
    result['changes']['full_lexical_at_matched_limit_to_full'] = compare(flat,runs['full'])
    for a,b in [('restricted','all_managed'),('restricted','restricted_plus_data'),('restricted','full'),
                ('all_managed','full'),('restricted_plus_data','full')]:
        result['changes'][a+'_to_'+b] = compare(runs[a],runs[b])
    for label, group in subsets.items():
        matches = group & E
        diag, found = edge_matches(matches, runs['full'])
        result["relations"][label] = {"tuples":len(group), "distinct_targets":len({e[2] for e in group}),
            "target_in_schema":sum(e[2] in keys for e in group),
            "target_with_summary":sum(e[2] in keys-no_summary for e in group),
            "typed_four_tuple_matches":len(matches),
            "matched_distinct_targets":len({e[2] for e in matches}),
            "matched_tuples_in_any_reference":len(matches & set.union(*ref_edges)),
            "matched_tuples_ever_surfaced":len(matches & set.union(*(r['surfaced'] for r in runs['full']))),
            **diag}
        if label in ['failed_target_absent','failed_target_absent_valid_beyond_raw']:
            result["edge_examples"][label] = found
    crosswalk = []
    for e in sorted(missing & E):
        crosswalk.append({"edge":e, "target_outside_raw_ignoring_kind":e[2].removeprefix('data.') not in raw,
                    "example_fence_locations":[rt.source(x[4],x[5]) for x in records if x[:4]==e],
                    "reference_task_ids":[r["task"] for r in runs['full'] if e in r['ref_edges']],
                    "surfaced_task_ids":[r["task"] for r in runs['full'] if e in r['surfaced']]})
    writejson(args.out / "example_matches.json", crosswalk)
    task_data = []
    for j, ref in enumerate(refs):
        detail = {"task": j+1, "reference_types":ref, "outside_imported_types": ref-graph}
        for arm in ORDER:
            r = runs[arm][j]
            detail[arm] = {"seed_hits":len(r["seeds"] & ref), "entries":len(r["expanded"]),
                           "expanded_hits":ref & r["expanded"]}
        detail['lexical_matched_limit_hits'] = flat[j]['expanded'] & ref
        task_data.append(detail)
    writejson(args.out / "by_task.json", task_data)
    writejson(args.out / "summary.json",result)
    frozen.close()
    print('Done', flush=True)


if __name__ == "__main__":
    main()
