"""Opt-in, local checks of a JSON response. No inference and no raw values in diagnostics."""
import re

from .release_policy import PolicyError, boolean, json_load, mapping, pointer, text

_FENCE = re.compile(r"```json[ \t]*\r?\n(.+?)\r?\n```", re.DOTALL)


def validate_contract(spec, assertions):
    mapping(spec, "response_contract", {"allowed_fields", "reject_unexpected_fields",
                                         "allow_fenced_json", "normalize"})
    if not spec:
        raise PolicyError("Empty response_contract")
    if "allow_fenced_json" in spec:
        boolean(spec["allow_fenced_json"], "allow_fenced_json")
    if "reject_unexpected_fields" in spec:
        if not boolean(spec["reject_unexpected_fields"], "reject_unexpected_fields") or "allowed_fields" not in spec:
            raise PolicyError("Use allowed_fields for strict field validation")
    if "allowed_fields" in spec:
        fields = spec["allowed_fields"]
        if not isinstance(fields, list) or not 1 <= len(fields) <= 128:
            raise PolicyError("allowed_fields requires 1 to 128 explicit leaf pointers")
        for path in fields:
            pointer(text(path, "allowed field", 512), "allowed field")
            if "*" in path or path.count("/") > 32:
                raise PolicyError("Use explicit leaf pointers up to 32 levels")
        if len(set(fields)) != len(fields) or any(
                b.startswith(a + "/") for a in fields for b in fields):
            raise PolicyError("Duplicate or overlapping allowed fields")
        for checks in assertions.values():
            for path in checks:
                if not any(p == path or p.startswith(path + "/") for p in fields):
                    raise PolicyError("Assertion outside the response allowlist")
    if "normalize" in spec:
        rules = mapping(spec["normalize"], "normalize")
        if not 1 <= len(rules) <= 128:
            raise PolicyError("Configure 1 to 128 normalization paths")
        for path, ops in rules.items():
            pointer(text(path, "normalize path", 512), "normalize path")
            values = assertions.get("equals_any", {}).get(path, [assertions.get("equals", {}).get(path)])
            if ("*" in path or not all(isinstance(v, str) for v in values)
                    or ops not in (["trim"], ["lowercase"], ["trim", "lowercase"])):
                raise PolicyError("Normalize only explicit string equality paths with trim and/or lowercase")
            canonical = [normalize(v, ops) for v in values]
            if not all(canonical) or len(set(canonical)) != len(values):
                raise PolicyError("Normalization creates empty or duplicate expectations")


def normalize(value, ops):
    if isinstance(value, str):
        for op in ops:
            value = value.strip() if op == "trim" else value.lower()
    return value


def decode(data):
    """Identify one complete fenced JSON object without relaxing the release rule."""
    try:
        return "raw_json", json_load(data)
    except PolicyError:
        if not isinstance(data, (bytes, str)):
            raise
        raw = data.decode("utf-8") if isinstance(data, bytes) else data
        match = _FENCE.fullmatch(raw.strip(" \t\r\n"))
        if not match:
            raise
        value = json_load(match[1])
        if not isinstance(value, dict):
            raise PolicyError("Fenced reply must contain one JSON object")
        return "fenced_json", value


def allowed_shape(value, paths):
    """A parent never permits arbitrary descendants. Arrays require explicit indices."""
    if not isinstance(value, dict):
        return False
    tree = {}
    for path in paths:
        branch = tree
        for part in path[1:].split("/"):
            branch = branch.setdefault(part.replace("~1", "/").replace("~0", "~"), {})

    def walk(obj, node):
        if not node:
            return not isinstance(obj, (dict, list))
        if not isinstance(obj, (dict, list)) or not obj or len(obj) > len(node):
            return False
        pairs = obj.items() if isinstance(obj, dict) else enumerate(obj)
        return all(str(k) in node and walk(v, node[str(k)]) for k, v in pairs)

    return walk(value, tree)


def evaluate(response, case):
    from .release_http import check_assertions
    spec = case.get("response_contract", {})
    reasons = check_assertions(response, case["assertions"], spec.get("normalize"))
    if "allowed_fields" in spec and not allowed_shape(response, spec["allowed_fields"]):
        reasons.append("unexpected_response_shape")
    return reasons
