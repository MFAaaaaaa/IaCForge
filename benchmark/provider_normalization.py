import re

STATIC_AWS_PROVIDER_SETTINGS = {
    "skip_credentials_validation": "true",
    "skip_requesting_account_id": "true",
    "skip_metadata_api_check": "true",
    "skip_region_validation": "true",
}


def add_static_provider_settings(match):
    block = match.group(0) if hasattr(match, "group") else str(match)
    insertions = []
    for key, value in STATIC_AWS_PROVIDER_SETTINGS.items():
        if not re.search(rf"^\s*{key}\s*=", block, flags=re.MULTILINE):
            insertions.append(f"  {key:<27} = {value}")

    if not insertions:
        return block

    return block[:-1].rstrip() + "\n" + "\n".join(insertions) + "\n}"


def _matching_hcl_block_end(config, opening_brace):
    """Return the end offset for an HCL block, ignoring braces in strings/comments."""
    depth = 0
    index = opening_brace
    in_string = False
    escaped = False
    line_comment = False
    block_comment = False
    while index < len(config):
        char = config[index]
        next_char = config[index + 1] if index + 1 < len(config) else ""
        if line_comment:
            if char == "\n":
                line_comment = False
        elif block_comment:
            if char == "*" and next_char == "/":
                block_comment = False
                index += 1
        elif in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "#" or (char == "/" and next_char == "/"):
            line_comment = True
            if char == "/":
                index += 1
        elif char == "/" and next_char == "*":
            block_comment = True
            index += 1
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise ValueError("Unclosed AWS provider block")


def add_static_settings_to_all_aws_providers(config):
    matches = list(re.finditer(r'provider\s+"aws"\s*\{', config))
    replacements = []
    for match in matches:
        opening_brace = config.find("{", match.start(), match.end())
        end = _matching_hcl_block_end(config, opening_brace)
        block = config[match.start():end]
        replacements.append((match.start(), end, add_static_provider_settings(block)))
    for start, end, replacement in reversed(replacements):
        config = config[:start] + replacement + config[end:]
    return config
