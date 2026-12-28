"""Build Terraform plan JSON without reading live AWS data sources.

The backend keeps Terraform's provider/schema validation. It obtains the
configuration view from a targeted local plan, then obtains managed resource
changes from ``terraform test`` with deterministic data-source overrides.
No values are derived from benchmark policies, prompts, or reference HCL.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
from pathlib import Path

import provider_schema


PROBE_ADDRESS = "terraform_data.iac_eval_offline_config_probe"
PROBE_FILE = "iac_eval_offline_config_probe.tf"
TEST_FILE = "tests/iac_eval_offline.tftest.hcl"
LOCAL_AWS_DATA_SOURCES = {
    "aws_iam_policy_document",
    "aws_partition",
    "aws_region",
}


class OfflinePlanError(RuntimeError):
    def __init__(self, message, *, step="plan_decode", code=None, diagnostics=None):
        super().__init__(message)
        self.step = step
        self.code = code
        self.diagnostics = diagnostics or []


def _run(command, cwd, env, timeout, stdout=None):
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=stdout is None,
        timeout=timeout,
    )


def _command_error(label, result, events=None):
    stdout = result.stdout.decode(errors="replace") if isinstance(result.stdout, bytes) else result.stdout
    stderr = result.stderr.decode(errors="replace") if isinstance(result.stderr, bytes) else result.stderr
    step = result.args[1]
    diagnostics = []
    details = []
    if events is not None:
        # 'terraform test -json' writes diagnostics to the redirected file, not stderr.
        # Do not copy test_plan payloads, resource values or source snippets to logs.
        with events.open(errors="replace") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                d = event.get("diagnostic") or {}
                if d.get("severity") == "error":
                    entry = {k: d[k] for k in ("summary", "detail", "address", "range") if k in d}
                    diagnostics.append(entry)
                    details.append(f"{d.get('summary', 'Error')}: {d.get('detail', '')}")
                elif event.get("@level") == "error" and event.get("@message"):
                    details.append(str(event["@message"]))
    details.extend(x.strip() for x in (stderr, stdout) if x and x.strip())
    detail = "\n".join(details) or f"exit {result.returncode}; no diagnostic emitted"
    return OfflinePlanError(f"{label} failed: {detail}", step=step,
                            code=result.returncode, diagnostics=diagnostics)


def _configuration_resources(configuration):
    resources = []

    def visit(module, prefix=""):
        for resource in module.get("resources", []) or []:
            item = copy.copy(resource)
            item["address"] = prefix + resource.get("address", "")
            resources.append(item)
        for name, call in (module.get("module_calls", {}) or {}).items():
            child = call.get("module")
            if isinstance(child, dict):
                visit(child, prefix + f"module.{name}.")

    visit(configuration.get("root_module", {}) or {})
    return resources


def aws_data_sources(configuration):
    return [
        resource
        for resource in _configuration_resources(configuration)
        if resource.get("mode") == "data"
        and str(resource.get("type", "")).startswith("aws_")
    ]


def _service_for_type(type_name):
    service = type_name.removeprefix("aws_").split("_", 1)[0]
    return {
        "elastic": "elasticbeanstalk",
        "caller": "sts",
        "iam": "iam",
        "route53": "route53",
    }.get(service, service)


def _string_default(type_name, attribute):
    lower = attribute.lower()
    if lower in {"account_id", "aws_account_id", "owner_id", "registry_id"}:
        return "123456789012"
    if lower == "partition":
        return "aws"
    if lower == "region":
        return "us-east-1"
    if lower in {"availability_zone", "zone_name"}:
        return "us-east-1a"
    if "availability_zone_id" in lower or lower == "zone_id":
        return "use1-az1"
    if lower in {"cidr_block", "service_ipv4_cidr"}:
        return "10.0.0.0/16"
    if "ipv6_cidr" in lower:
        return "2001:db8::/56"
    if "ami" in lower or type_name in {"aws_ami", "aws_ami_ids"} and lower == "id":
        return "ami-0123456789abcdef0"
    if "subnet" in lower:
        return "subnet-0123456789abcdef0"
    if lower in {"vpc_id", "id"} and type_name == "aws_vpc":
        return "vpc-0123456789abcdef0"
    if "security_group" in lower:
        return "sg-0123456789abcdef0"
    if "route_table" in lower:
        return "rtb-0123456789abcdef0"
    if "key_pair" in lower or lower == "key_name":
        return "iac-eval-offline-key"
    if "hosted_zone" in lower or type_name == "aws_route53_zone" and lower in {"id", "zone_id"}:
        return "Z0123456789ABCDEF"
    if lower in {"key_id", "kms_key_id"} or type_name == "aws_kms_key" and lower == "id":
        return "12345678-1234-1234-1234-123456789012"
    if lower == "image_digest":
        return "sha256:" + "0" * 64
    if lower in {"creation_date", "created_at", "last_updated_at"} or lower.endswith("_time"):
        return "2026-01-01T00:00:00Z"
    if lower in {"certificate_authority_data", "data"} and "certificate" in type_name:
        return "YVhSa1pYSmphVzVwYzNScVlYUnBiMjQ9"
    if lower == "token":
        return "k8s-aws-v1.offline"
    if lower in {"endpoint", "url", "user_access_url"} or lower.endswith("_endpoint"):
        return "https://offline.example.invalid"
    if lower in {"dns_name", "domain_name", "name_servers", "primary_name_server"}:
        return "offline.example.invalid"
    if lower in {"policy", "policy_document", "json"} or lower.endswith("_policy"):
        return "{}"
    if lower == "arn" or lower.endswith("_arn"):
        service = _service_for_type(type_name)
        region = "" if service in {"iam", "route53"} else "us-east-1"
        return f"arn:aws:{service}:{region}:123456789012:iac-eval/offline"
    if lower == "id":
        return "iac-eval-offline-id"
    if lower in {"state", "status"}:
        return "available"
    if lower in {"architecture"}:
        return "x86_64"
    if lower in {"image_id"}:
        return "ami-0123456789abcdef0"
    if lower in {"name", "image_tag"} or lower.endswith("_name"):
        return "iac-eval-offline"
    return "iac-eval-offline"


def _default_for_type(type_spec, type_name, attribute):
    if type_spec == "string":
        return _string_default(type_name, attribute)
    if type_spec == "bool":
        return False
    if type_spec == "number":
        return 1
    if type_spec == "dynamic" or type_spec is None:
        return None
    if not isinstance(type_spec, list) or not type_spec:
        return None

    kind = type_spec[0]
    element = type_spec[1] if len(type_spec) > 1 else None
    if kind in {"list", "set", "tuple"}:
        if kind == "tuple" and isinstance(element, list):
            return [
                _default_for_type(item, type_name, attribute)
                for item in element
            ]
        return [_default_for_type(element, type_name, attribute)]
    if kind == "map":
        return {"iac-eval": _default_for_type(element, type_name, attribute)}
    if kind == "object" and isinstance(element, dict):
        return {
            name: _default_for_type(spec, type_name, name)
            for name, spec in element.items()
        }
    return None


SPECIAL_DATA_VALUES = {
    "aws_availability_zones": {
        "group_names": ["us-east-1"],
        "id": "us-east-1",
        "names": ["us-east-1a", "us-east-1b", "us-east-1c"],
        "zone_ids": ["use1-az1", "use1-az2", "use1-az3"],
    },
    "aws_caller_identity": {
        "account_id": "123456789012",
        "arn": "arn:aws:iam::123456789012:user/iac-eval-offline",
        "id": "123456789012",
        "user_id": "AIDAOFFLINE0000000000",
    },
    "aws_ami": {
        "architecture": "x86_64",
        "id": "ami-0123456789abcdef0",
        "image_id": "ami-0123456789abcdef0",
        "name": "amzn2-ami-hvm-offline-x86_64-gp2",
        "root_device_name": "/dev/xvda",
        "state": "available",
        "virtualization_type": "hvm",
    },
    "aws_elastic_beanstalk_solution_stack": {
        "id": "64bit Amazon Linux 2023 v6.0.0 running Python 3.11",
        "name": "64bit Amazon Linux 2023 v6.0.0 running Python 3.11",
    },
    "aws_subnets": {
        "id": "us-east-1",
        "ids": ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"],
    },
    "aws_ssm_parameter": {
        "arn": "arn:aws:ssm:us-east-1:123456789012:parameter/iac-eval/offline",
        "id": "/iac-eval/offline",
        "insecure_value": "ami-0123456789abcdef0",
        "type": "String",
        "value": "ami-0123456789abcdef0",
        "version": 1,
    },
}


def deterministic_data_values(type_name):
    schema = provider_schema.load_aws_schema().get("data_source_schemas", {}).get(type_name)
    if schema is None:
        raise OfflinePlanError(f"AWS data source is absent from provider schema: {type_name}")

    values = {}
    for name, spec in schema.get("block", {}).get("attributes", {}).items():
        if spec.get("computed"):
            values[name] = _default_for_type(spec.get("type"), type_name, name)
    values.update(SPECIAL_DATA_VALUES.get(type_name, {}))
    return values


def build_test_config(configuration):
    blocks = []
    for resource in aws_data_sources(configuration):
        type_name = resource["type"]
        if type_name in LOCAL_AWS_DATA_SOURCES:
            continue
        values = deterministic_data_values(type_name)
        blocks.append(
            "override_data {\n"
            f"  target = {resource['address']}\n"
            "  values = " + json.dumps(values, sort_keys=True) + "\n"
            "}"
        )
    blocks.append('run "iac_eval_offline_plan" {\n  command = plan\n}')
    return "\n\n".join(blocks) + "\n"


def _read_test_plan(path):
    with path.open() as stream:
        for line in stream:
            event = json.loads(line)
            if event.get("type") == "test_plan":
                return event["test_plan"]
    raise OfflinePlanError("terraform test did not emit a test_plan event")


def _base_configuration_address(address):
    return re.sub(r"\[[^]]+\]", "", address)


def _remove_probe_resources(resources):
    return [item for item in resources or [] if item.get("address") != PROBE_ADDRESS]


def _configuration_index(configuration):
    indexed = {}

    def visit(module, prefix=""):
        for item in module.get("resources", []) or []:
            address = item.get("address")
            if address:
                indexed[prefix + address] = item
        for name, call in (module.get("module_calls", {}) or {}).items():
            child = call.get("module")
            if isinstance(child, dict):
                visit(child, prefix + f"module.{name}.")

    visit(configuration.get("root_module", {}) or {})
    return indexed


def _module_path(address):
    parts = address.split(".")
    path = []
    index = 0
    while index + 1 < len(parts) and parts[index] == "module":
        path.append("module." + parts[index + 1])
        index += 2
    return path


def _planned_values_tree(planned_resources):
    root = {"resources": []}
    module_nodes = {}
    for resource in planned_resources:
        path = _module_path(resource.get("address", ""))
        parent = root
        cumulative = []
        for segment in path:
            cumulative.append(segment)
            module_address = ".".join(cumulative)
            node = module_nodes.get(module_address)
            if node is None:
                node = {"address": module_address, "resources": []}
                parent.setdefault("child_modules", []).append(node)
                module_nodes[module_address] = node
            parent = node
        parent.setdefault("resources", []).append(resource)
    return root


def merge_plan_views(configuration_plan, test_plan):
    merged = copy.deepcopy(configuration_plan)
    root_configuration = merged.setdefault("configuration", {}).setdefault("root_module", {})
    root_configuration["resources"] = _remove_probe_resources(root_configuration.get("resources"))

    config_by_address = _configuration_index(merged["configuration"])
    resource_changes = _remove_probe_resources(test_plan.get("resource_changes"))
    merged["resource_changes"] = resource_changes

    planned_resources = []
    for change in resource_changes:
        address = change.get("address", "")
        config = config_by_address.get(_base_configuration_address(address), {})
        planned = {
            key: change[key]
            for key in ("address", "mode", "type", "name", "index", "provider_name")
            if key in change
        }
        planned["schema_version"] = config.get("schema_version", 0)
        planned["values"] = change.get("change", {}).get("after") or {}
        planned["sensitive_values"] = change.get("change", {}).get("after_sensitive") or {}
        planned_resources.append(planned)
    merged["planned_values"] = {
        "root_module": _planned_values_tree(planned_resources)
    }
    merged["applyable"] = True
    merged["complete"] = True
    merged["errored"] = False
    return merged


def generate(terraform_directory, output_json_file, env, timeout_seconds=100):
    terraform_dir = Path(terraform_directory).resolve()
    probe_path = terraform_dir / PROBE_FILE
    test_path = terraform_dir / TEST_FILE
    config_plan_path = terraform_dir / "iac_eval_offline_config.plan"
    config_json_path = terraform_dir / "iac_eval_offline_config.json"
    test_jsonl_path = terraform_dir / "iac_eval_offline_test.jsonl"

    probe_path.write_text(
        'resource "terraform_data" "iac_eval_offline_config_probe" {}\n'
    )
    try:
        target = _run(
            [
                "terraform", "plan", "-refresh=false", f"-target={PROBE_ADDRESS}",
                "-out", config_plan_path.name, "-no-color",
            ],
            terraform_dir,
            env,
            timeout_seconds,
        )
        if target.returncode != 0:
            raise _command_error("targeted configuration plan", target)

        with config_json_path.open("wb") as output:
            shown = _run(
                ["terraform", "show", "-json", config_plan_path.name],
                terraform_dir,
                env,
                timeout_seconds,
                stdout=output,
            )
        if shown.returncode != 0:
            raise _command_error("terraform show", shown)
        configuration_plan = json.loads(config_json_path.read_text())

        test_path.parent.mkdir(parents=True, exist_ok=True)
        test_path.write_text(build_test_config(configuration_plan.get("configuration", {})))
        with test_jsonl_path.open("wb") as output:
            tested = _run(
                ["terraform", "test", "-json", "-verbose", f"-filter={TEST_FILE}"],
                terraform_dir,
                env,
                timeout_seconds,
                stdout=output,
            )
        if tested.returncode != 0:
            raise _command_error("offline terraform test plan", tested, test_jsonl_path)

        test_plan = _read_test_plan(test_jsonl_path)
        merged = merge_plan_views(configuration_plan, test_plan)
        Path(output_json_file).write_text(json.dumps(merged, separators=(",", ":")))
        return {
            "data_sources": len(aws_data_sources(configuration_plan.get("configuration", {}))),
            "overridden_data_sources": len(
                [
                    item
                    for item in aws_data_sources(configuration_plan.get("configuration", {}))
                    if item.get("type") not in LOCAL_AWS_DATA_SOURCES
                ]
            ),
            "resource_changes": len(merged.get("resource_changes", [])),
        }
    finally:
        for path in (probe_path, test_path, config_plan_path, config_json_path, test_jsonl_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        try:
            test_path.parent.rmdir()
        except OSError:
            pass
