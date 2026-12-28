# IaCForge

IaCForge generates Terraform for AWS from a natural-language requirement. It
retrieves provider evidence, asks a planner for the required types and an
optional role graph, and compiles the plan against the corresponding provider
schemas. Evaluation runs separately and does not feed back into generation.

## Pipeline

1. [Build](knowledge.py) a SQLite catalog from the AWS schema and official
   examples at the same provider version. The catalog has separate entries for
   managed resources and data sources. Building it requires no benchmark tasks.
2. [Retrieve](retrieval.py) up to 12 candidates using explicit names and FTS5
   BM25. Include up to four distinct outgoing references per candidate and two
   complete examples of at most 1,200 characters each.
3. [Plan](prompts.py) a deduplicated list of types. The optional graph uses
   logical roles, not Terraform labels. An edge points from a dependent to its
   dependency. The [parser](ir.py) can omit an invalid graph without discarding
   valid types. An unknown type fails the plan rather than triggering a guess.
4. Look up each selected type exactly and divide a 20,000-character projection
   budget across types. The compiler receives the original requirement, the
   selected types, any valid graph, the schema projection and the same evidence.
5. [Score](score.py) the resulting HCL with Terraform and OPA in a network-isolated
   sandbox. No resources are deployed.

Example plan for an S3 inventory report:

```json
{
  "types": ["aws_s3_bucket", "aws_s3_bucket_inventory"],
  "graph": {
    "roles": {"src": "aws_s3_bucket", "dst": "aws_s3_bucket", "report": "aws_s3_bucket_inventory"},
    "edges": [["report", "src"], ["report", "dst"]]
  }
}
```

## Setup

Run the commands from the repository root on Linux x86-64.

### Inference server

**Already running vLLM on localhost?** Skip this step. For a new GPU server,
install [requirements.txt](requirements.txt) in a separate environment. The
reference server used Python 3.10.20 and an NVIDIA H100. The file pins the
inference engine, model loaders, tokenizers, kernels and structured decoding
libraries. Pip resolves the remaining dependencies.

```bash
python3.10 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip check
```

Start the server with the [model launch command](experiments/README.md#models).
Use a second terminal for the client and evaluator.

### Client and offline evaluation

The Python client and evaluator use only the standard library. Use Python
3.11+ with SQLite FTS5, Go 1.23+ with [HCL v2](tools/go.mod), Terraform 1.9.8,
OPA 0.61.0 and bubblewrap with user namespaces enabled. The sandbox uses
`/usr/bin/python3`, `/usr/local/bin/terraform` and `/usr/local/bin/opa`.

```bash
go -C tools build -trimpath -mod=readonly -o hcl .
python benchmark/prepare.py
```

On a fresh checkout only, download the tagged AWS documentation archive and
populate the provider mirror. With an existing mirror and archive, skip the
download commands. The [provider lock](benchmark/providers/.terraform.lock.hcl)
pins AWS 5.90.0, Random 3.9.0, Helm 2.17.0 and Kubernetes 2.38.0.

```bash
curl -fL https://github.com/hashicorp/terraform-provider-aws/archive/refs/tags/v5.90.0.tar.gz -o data/aws-5.90.0.tar.gz
terraform -chdir=benchmark/providers providers mirror -platform=linux_amd64 ../../data/mirror
python knowledge.py
```

The default build has 1,494 resources, 599 data sources, 3,080 examples and
4,723 reference records. Rebuild the index after changing the parser, schema
or builder. Do not rebuild during a run.

## Generate and score

The experiments used vLLM 0.23.0 with a 32,768-token context. For a running
local server, pass the exact served model name. Only the loopback endpoint is
used. Set `VLLM_API_KEY` in the environment if the endpoint requires it.

```bash
python run.py sample --model qwen2.5-coder-14b --port 8000 --rows 274 275
python score.py sample
```

Omit `--rows` and choose a new run ID to use all 458 tasks. Row IDs start at 1.
Run an interrupted command again unchanged to resume. Inputs, decoding settings
and code fingerprints are checked before reusing a run. Defaults are seed 42,
temperature 0.2, top-p 0.95 and at most 4,096 output tokens per call.

Each `runs/<id>/` contains a manifest and numbered JSON records with the
messages, responses, usage and diagnostics. Only parseable, type-complete
configurations are additionally exported as `hcl/<row>/main.tf`. Scoring uses
the extracted candidate, **not** this export filter. One complete HCL,
Terraform or unlabelled fence is accepted, as is plain code. Ambiguous or
incomplete fences are rejected.

Read `evaluation/summary.json` after `pending` reaches zero. Validate, Plan and
Strict use all selected tasks, including invalid plans and missing output.
Strict requires validation, an offline plan and passing the task's Rego policy.
Type coverage is reported separately. The [offline evaluator](benchmark/static_offline_plan.py)
uses deterministic overrides for remote data sources; it does not contact AWS.

## Tests and experiments

```bash
# No benchmark assets or GPU needed
python -m unittest discover -s tests -p test_experiments.py
# After setup: includes real offline Terraform and OPA checks, no GPU
python -m unittest discover -s tests -v
```

See [Experiments](experiments/README.md) for the matched Direct baseline,
fixed-plan and component comparisons, model revisions and AWS 5.100.0 transfer.

## Data and attribution

[The IaC-Eval dataset](https://huggingface.co/datasets/autoiac-project/iac-eval/tree/4a4e68a48d1d2bf3cb553a0afbcd173e1b519ff8)
is stored unchanged at `benchmark/tasks.csv`. Preparation exports only the
`Prompt` column for generation. Policies are read during evaluation, not retrieval
or planning. The upstream MIT notice is preserved in [LICENSE.txt](LICENSE.txt).
Provider archives, binaries, weights, run logs and generated databases are not
part of the source distribution. The [previous code and result bundle](https://github.com/MFAaaaaaa/IaCForge/tree/a301ec3fba00fea3ed4a90cca4c9760971553134)
is available in the repository history.
