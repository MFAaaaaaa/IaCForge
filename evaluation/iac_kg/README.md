# Knowledge Graph Retrieval

IaCForge has exactly two KG retrievers.

## Full KG

`provider_contract_retriever.py` loads `data/full_kg/provider_kg`. It matches the visible Prompt against deterministic resource aliases and schema/document phrases, adds matched cloud-concept bundles, ranks the matches deterministically, and performs bounded dependency closure through official/schema relation edges. The initial evidence is projected to a compact Planner view. After Graph IR generation, the raw or GraphIR-refined evidence is supplied directly to the Compiler.

The production path does not compile this evidence into a second typed Provider Contract and does not generate an intermediate HCL draft. Historical compatibility modules may remain in the package, but the evaluation entry point does not import or call them.

## Paper KG

`paper_replication_json_retriever.py` loads `data/paper_kg/source` and `data/paper_kg/chroma`. It performs document-chunk retrieval, argument/block retrieval, example retrieval, and `REFERENCES` traversal. The returned raw graph context enters both Planner and Compiler.

Paper KG contains benchmark-scoped relation edges and is reported separately from Full KG. Full KG is the dataset-independent method KG.

`build_paper_replication_chroma.py` rebuilds the four Paper KG collections from the bundled source.
