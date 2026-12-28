"""The offline evaluator reads exactly the same provider as the generation catalog."""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def load_aws_schema():
    path = Path("/inputs/schema.json")
    return json.loads(path.read_text())["provider_schemas"]["registry.terraform.io/hashicorp/aws"]
