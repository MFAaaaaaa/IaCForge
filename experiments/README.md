# Experiments

Run commands from the [repository root](../README.md) after setup. Keep the
same served model and ordered task IDs for every comparison. Each command
writes a new run ID; repeat a command unchanged to resume it.

## Models

| Served name | Model | Snapshot | dtype | GPU fraction |
| --- | --- | --- | --- | ---: |
| `qwen2.5-coder-3b` | Qwen/Qwen2.5-Coder-3B-Instruct | `488639f1ff808d1d3d0ba301aef8c11461451ec5` | bfloat16 | 0.55 |
| `qwen3-8b` | Qwen/Qwen3-8B | `b968826d9c46dd6066d109eabc6255188de91218` | bfloat16 | 0.55 |
| `mistral-7b-instruct` | mistralai/Mistral-7B-Instruct-v0.3 | `c170c708c41dac9275d15a8fff4eca08d52bab71` | bfloat16 | 0.55 |
| `qwen2.5-coder-14b` | Qwen/Qwen2.5-Coder-14B-Instruct | `aedcc2d42b622764e023cf882b6652e646b95671` | bfloat16 | 0.55 |
| `qwen3-14b` | Qwen/Qwen3-14B | `40c069824f4251a91eefaf281ebe4c544efd3e18` | bfloat16 | 0.55 |
| `qwen2.5-coder-32b-awq` | Qwen/Qwen2.5-Coder-32B-Instruct-AWQ | `1ed0a6145da0ce550c628e8e8b678f51e695995d` | float16 | 0.55 |
| `codellama-13b-instruct` | codellama/CodeLlama-13b-Instruct-hf | `745795438019e47e4dad1347a0093e11deee4c68` | bfloat16 | 0.74 |
| `llama-3.3-70b-instruct-awq` | casperhansen/llama-3.3-70b-instruct-awq | `64d255621f40b42adaf6d1f32a47e1d4534c0f14` | float16 | 0.74 |

Example server command for the 14B model, with the model snapshot already cached:

```bash
VLLM_USE_FLASHINFER_SAMPLER=0 vllm serve Qwen/Qwen2.5-Coder-14B-Instruct \
  --revision aedcc2d42b622764e023cf882b6652e646b95671 \
  --served-model-name qwen2.5-coder-14b --host 127.0.0.1 --port 8000 \
  --dtype bfloat16 --max-model-len 32768 --max-num-seqs 1 \
  --gpu-memory-utilization 0.55 --generation-config vllm
```

Code Llama used these additional arguments: `--hf-overrides '{"max_position_embeddings":32768,"rope_scaling":{"rope_type":"linear","factor":2.0}}' --max-num-batched-tokens 8192 --enable-chunked-prefill`.
The client requests `enable_thinking=false`, except for Mistral where the native
tokenizer rejects chat template arguments. Use the listed served names.

## Direct and IaCForge

```bash
model=qwen2.5-coder-14b
python run.py "$model-direct" --model "$model" --mode direct
python run.py "$model-full" --model "$model"
python score.py "$model-direct"
python score.py "$model-full"
python -m experiments.report "runs/$model-full" "runs/$model-direct"
```

Direct uses the same system message and generic HCL constraints, with no
plan, retrieval evidence or schema in the request. The report checks task
alignment and source fingerprints. The exact two-sided test is for one pair
of runs on the same tasks, not pooled seeds.

## Fixed plans and components

[Variant definitions](variants.py) share the same generation and evaluation code.
The fixed-plan runs hold the original evidence, types and rendered schema
constant. Only the compiler is called. Plans rejected before compilation
remain failures. These commands reproduce the conditions, not the original
machine-specific scheduling order.

```bash
for mode in type_only roles roles_edges; do
  for seed in 42 43 44; do
    id="$model-$mode-$seed"
    python run.py "$id" --model "$model" --mode "$mode" --seed "$seed" --compiler-from "$model-full"
    python score.py "$id"
  done
done
```

| Mode | Input change | Saved plan |
| --- | --- | --- |
| `type_only` | Omit the optional graph | Yes |
| `roles` | Keep only the role map, if present | Yes |
| `roles_edges` | Restore the full original compiler input | Yes |
| `single_stage_kg` | Direct with retrieved evidence | No |
| `retrieval_schema` | Single stage with evidence and schemas for up to 12 seeds | No |
| `without_kg` | Run both stages without evidence | No |
| `without_schema` | Remove the schema projection | Yes |
| `schema_1level` | Drop nested blocks below level one after projection | Yes |

```bash
for mode in single_stage_kg retrieval_schema without_kg; do
  python run.py "$model-$mode" --model "$model" --mode "$mode"
  python score.py "$model-$mode"
done
for mode in without_schema schema_1level; do
  python run.py "$model-$mode" --model "$model" --mode "$mode" --compiler-from "$model-full"
  python score.py "$model-$mode"
done
```

The report adds any saved planner usage once per task for end-to-end cost.
It also distinguishes reused plans from new calls. For rejection counts only,
run `python -m experiments.lookup_audit "$model-full"`. This does not alter plans
or generate replacements. Legacy log comparisons use `python -m experiments.replay --help`.

## AWS provider transfer

Start with the 5.90.0 project prepared as above. Supply the official
[5.100.0 source archive](https://github.com/hashicorp/terraform-provider-aws/archive/refs/tags/v5.100.0.tar.gz)
and the unpacked Linux AMD64 provider binary with its adjacent `LICENSE.txt`.
The builder verifies their digests and creates an independent directory;
the baseline files and runs are never edited.

```bash
python -m experiments.transfer ../IaCForge-5.100.0 \
  /path/to/aws-5.100.0.tar.gz /path/to/terraform-provider-aws_v5.100.0_x5
```

In the new directory, repeat Direct, the full method and `type_only` with
seed 42 and the 14B model. Use **that directory's** full run as the source for
`type_only`. The evaluator checks the provider selection and the actual
post-init lock. Neither run uses a schema or plan from the other version.
