"""Versioned, JSON-compatible release policy. Independent of the legacy gate."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml


class PolicyError(ValueError):
    pass


class _UniqueLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader, node):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str) or key in result:
            raise PolicyError("Policy mapping keys must be unique strings")
        result[key] = loader.construct_object(value_node, deep=True)
    return result


_UniqueLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
)
MAX_FILE = 8 * 1024 * 1024
MISSING = object()


def digest(obj):
    try:
        raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError) as exc:
        raise PolicyError("Expected finite, JSON-compatible data") from exc
    return hashlib.sha256(raw).hexdigest()


def read_bytes(path):
    with Path(path).open("rb") as f:
        data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise PolicyError("Input file exceeds 8 MiB")
    return data


def json_load(data):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise PolicyError("Duplicate JSON key")
            out[key] = value
        return out

    def bad_constant(_):
        raise PolicyError("Non-finite JSON number")

    try:
        obj = json.loads(data, object_pairs_hook=unique, parse_constant=bad_constant)
        digest(obj)  # also rejects numeric overflow
        return obj
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise PolicyError("Invalid JSON") from exc


def read_json(path):
    return json_load(read_bytes(path))


def mapping(value, name, allowed=None, required=()):
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise PolicyError(f"{name} must be an object")
    if allowed is not None and set(value) - set(allowed):
        raise PolicyError(f"{name}: unknown keys {sorted(set(value) - set(allowed))}")
    if set(required) - set(value):
        raise PolicyError(f"{name}: missing keys {sorted(set(required) - set(value))}")
    return value


def text(value, name, max_length=256):
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise PolicyError(f"{name} must be a nonempty string (max {max_length})")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise PolicyError(f"{name} contains control characters")
    return value


def identifier(value, name):
    value = text(value, name)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,255}", value):
        raise PolicyError(f"{name} contains unsupported characters")
    return value


def number(value, name, low=0, high=1e12, integer=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not low <= value <= high or not math.isfinite(value)
            or (integer and not isinstance(value, int))):
        raise PolicyError(f"{name} must be {'an integer' if integer else 'a number'} in [{low}, {high}]")
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise PolicyError(f"{name} must be a boolean")
    return value


def url(value, name, allow_http=False):
    value = text(value, name, 2048)
    try:
        p = urlsplit(value)
        if (p.scheme not in {"http", "https"} or not p.hostname or p.username is not None
                or p.password is not None or p.fragment or p.port == 0 or any(c.isspace() for c in value)):
            raise ValueError()
    except ValueError as exc:
        raise PolicyError(f"{name} must be an HTTP(S) URL without userinfo or fragment") from exc
    if p.scheme == "http" and p.hostname not in {"localhost", "127.0.0.1", "::1"} and not allow_http:
        raise PolicyError(f"{name}: plaintext HTTP is restricted to loopback unless explicitly enabled")
    return value


def pointer(value, name):
    if not isinstance(value, str) or len(value) > 1024 or (value and not value.startswith("/")):
        raise PolicyError(f"{name} must be a JSON pointer (empty means root)")
    if re.search(r"~(?![01])", value):
        raise PolicyError(f"{name}: invalid JSON pointer escape")
    return value


def lookup(obj, path):
    if path == "":
        return obj
    for part in path[1:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(obj, dict) and key in obj:
            obj = obj[key]
        elif isinstance(obj, list) and re.fullmatch(r"0|[1-9][0-9]{0,8}", key) and int(key) < len(obj):
            obj = obj[int(key)]
        else:
            return MISSING
    return obj


def headers_from_env(spec):
    headers = {}
    for header, env in spec.items():
        value = os.environ.get(env)
        if not value or any(ord(c) < 32 or ord(c) == 127 or ord(c) > 255 for c in value):
            raise PolicyError(f"Missing or invalid credential/header environment variable: {env}")
        headers[header] = value
    return headers


def _headers(spec, name):
    mapping(spec, name)
    seen = set()
    for k, v in spec.items():
        lower = k.lower()
        if (not re.fullmatch(r"[A-Za-z0-9-]+", k) or lower in seen
                or lower in {"host", "content-length", "transfer-encoding", "connection", "content-type",
                             "proxy-authorization", "x-llm-promote-drill-nonce"}):
            raise PolicyError(f"{name}: unsupported or duplicate header")
        if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v):
            raise PolicyError(f"{name}: headers must reference environment variable names")
        seen.add(lower)
    return spec


def _assertions(spec, name):
    mapping(spec, name, {"equals", "equals_any", "contains", "not_contains", "exists"})
    count = 0
    for kind, checks in spec.items():
        if kind == "exists":
            if not isinstance(checks, list):
                raise PolicyError(f"{name}.exists must be a list")
            for p in checks:
                pointer(p, name)
            count += len(checks)
        else:
            mapping(checks, name)
            for p, expected in checks.items():
                pointer(p, name)
                if kind == "equals_any":
                    if not isinstance(expected, list) or not 1 <= len(expected) <= 16:
                        raise PolicyError(f"{name}.equals_any alternatives must be a list of 1–16 scalars")
                    encodings = set()
                    for value in expected:
                        if value is not None and type(value) not in (str, int, float, bool):
                            raise PolicyError(f"{name}.equals_any accepts JSON scalar alternatives only")
                        encoded = json.dumps(value, ensure_ascii=True, allow_nan=False)
                        if len(encoded) > 4096 or encoded in encodings:
                            raise PolicyError(f"{name}.equals_any alternatives must be bounded and unique")
                        encodings.add(encoded)
                    if isinstance(spec.get("equals"), dict) and p in spec["equals"]:
                        raise PolicyError(f"{name}: use equals or equals_any for a field, not both")
                elif kind != "equals":
                    text(expected, "substring", 4096)
                count += 1
    if not count:
        raise PolicyError(f"{name} must declare at least one assertion")
    return spec


def load_policy(path):
    return load_policy_bytes(read_bytes(path))


def load_policy_bytes(raw):
    try:
        data = yaml.load(raw, Loader=_UniqueLoader)
    except (yaml.YAMLError, UnicodeError, RecursionError) as exc:
        raise PolicyError("Invalid YAML policy") from exc
    return validate_policy(data)


def validate_policy(raw):
    # Round-trip to enforce JSON data types and avoid shared mutable inputs.
    digest(raw)
    p = json.loads(json.dumps(raw, allow_nan=False))
    mapping(p, "policy", {"schema_version", "service", "environment", "target", "sampling",
                          "cases", "thresholds", "comparison", "external_eval", "resilience", "qualification", "execution", "policy_mode"},
            {"schema_version", "service", "environment", "target", "cases", "thresholds"})
    if type(p["schema_version"]) is not int or p["schema_version"] != 1:
        raise PolicyError("Unsupported release policy schema_version")
    if p.get("policy_mode", "strict") not in ("strict", "advisory-calibration"):
        raise PolicyError("Unsupported policy_mode")
    identifier(p["service"], "service")
    identifier(p["environment"], "environment")
    t = mapping(p["target"], "target", {"url", "method", "headers_env", "timeout_s",
                                        "allow_insecure_http", "max_retries", "cost", "error_diagnostics"},
                {"url"})
    insecure = boolean(t.setdefault("allow_insecure_http", False), "allow_insecure_http")
    url(t["url"], "target.url", insecure)
    if t.setdefault("method", "POST") not in ("POST", "GET", "PUT", "PATCH"):
        raise PolicyError("target.method must be POST, GET, PUT or PATCH")
    _headers(t.setdefault("headers_env", {}), "target.headers_env")
    number(t.setdefault("timeout_s", 15), "timeout_s", .01, 120)
    number(t.setdefault("max_retries", 0), "max_retries", 0, 3, True)
    if "error_diagnostics" in t:
        from .failure_diagnostics import validate_diagnostics
        validate_diagnostics(t["error_diagnostics"])
    if "cost" in t:
        cost = mapping(t["cost"], "target.cost", {"usd_pointer", "input_tokens_pointer",
                     "output_tokens_pointer", "input_usd_per_1k", "output_usd_per_1k", "per_attempt"})
        if "per_attempt" in cost:
            boolean(cost["per_attempt"], "per_attempt")
        fields = set(cost) - {"per_attempt"}
        if fields == {"usd_pointer"}:
            pointer(cost["usd_pointer"], "usd_pointer")
        elif fields == {"input_tokens_pointer", "output_tokens_pointer", "input_usd_per_1k", "output_usd_per_1k"}:
            for key in ("input_tokens_pointer", "output_tokens_pointer"):
                pointer(cost[key], key)
            for key in ("input_usd_per_1k", "output_usd_per_1k"):
                number(cost[key], key)
        else:
            raise PolicyError("cost requires a USD pointer OR two token pointers and both prices")
    sampling = mapping(p.setdefault("sampling", {}), "sampling",
                       {"runs_per_case", "concurrency", "min_samples", "min_samples_for_p99"})
    if "min_samples_for_p99" in sampling:
        number(sampling["min_samples_for_p99"], "min_samples_for_p99", 100, 2000, True)
    number(sampling.setdefault("runs_per_case", 1), "runs_per_case", 1, 1000, True)
    number(sampling.setdefault("concurrency", 1), "concurrency", 1, 32, True)
    number(sampling.setdefault("min_samples", 20), "min_samples", 1, 2000, True)
    cases = p["cases"]
    if not isinstance(cases, list) or not cases or len(cases) > 500:
        raise PolicyError("cases must be a nonempty list, max 500")
    ids = set()
    for case in cases:
        mapping(case, "case", {"id", "body", "assertions", "critical", "agent_contract", "response_contract"}, {"id", "assertions"})
        k = identifier(case["id"], "case.id")
        if k in ids:
            raise PolicyError("Duplicate case id")
        ids.add(k)
        boolean(case.setdefault("critical", False), "case.critical")
        if t["method"] == "GET" and "body" in case:
            raise PolicyError("GET cases cannot contain a body")
        if t["method"] != "GET" and "body" not in case:
            raise PolicyError("Non-GET case requires body (may be null)")
        if len(json.dumps(case.get("body")).encode()) > 1024 * 1024:
            raise PolicyError("Case body exceeds 1 MiB")
        _assertions(case["assertions"], k)
        if "response_contract" in case:
            from .response_contract import validate_contract as validate_response
            validate_response(case["response_contract"], case["assertions"])
        if "agent_contract" in case:
            from .agent_contract import validate_contract
            validate_contract(case["agent_contract"])
    sample_count = len(cases) * sampling["runs_per_case"]
    if sample_count > 2000:
        raise PolicyError("Maximum sample budget is 2000 per release check")
    thresholds = mapping(p["thresholds"], "thresholds",
                         {"min_pass_rate", "max_error_rate", "max_p95_ms", "max_p99_ms",
                          "max_cost_per_1k_usd", "max_p95_to_p50_ratio"}, {"min_pass_rate", "max_error_rate"})
    number(thresholds["min_pass_rate"], "min_pass_rate", .000001, 1)
    number(thresholds["max_error_rate"], "max_error_rate", 0, .999999)
    for k in ("max_p95_ms", "max_p99_ms", "max_cost_per_1k_usd"):
        if k in thresholds:
            number(thresholds[k], k, 0 if "cost" in k else .001)
    if "max_p95_to_p50_ratio" in thresholds:
        number(thresholds["max_p95_to_p50_ratio"], "max_p95_to_p50_ratio", 1, 10000)
    if not ({"max_p95_ms", "max_p99_ms"} & set(thresholds)):
        raise PolicyError("Declare at least one tail latency limit")
    if "max_cost_per_1k_usd" in thresholds and "cost" not in t:
        raise PolicyError("Cost limit requires a target.cost measurement configuration")
    cmp = mapping(p.setdefault("comparison", {}), "comparison", {"max_p95_increase_pct", "max_p99_increase_pct",
                  "max_cost_increase_pct", "max_pass_rate_drop_pp", "max_case_drop_pp",
                  "max_error_rate_increase_pp", "max_attempts_increase_pct",
                  "max_agent_tool_calls_increase_pct", "max_agent_model_calls_increase_pct", "max_agent_tokens_increase_pct"})
    for k, v in cmp.items():
        number(v, k, 0, 100 if k.endswith("_pp") else 10000)
    from .agent_contract import COMPARISONS
    if set(cmp) & set(COMPARISONS) and not any("agent_contract" in c for c in cases):
        raise PolicyError("Agent comparisons require at least one agent_contract case")
    if "max_cost_increase_pct" in cmp and "cost" not in t:
        raise PolicyError("Cost comparison requires a measurement configuration")
    if "external_eval" in p:
        e = mapping(p["external_eval"], "external_eval", {"min_pass_rate", "max_age_s",
                     "min_tests", "required_ids"}, {"min_pass_rate", "min_tests"})
        number(e["min_pass_rate"], "external_eval.min_pass_rate", .000001, 1)
        number(e["min_tests"], "external_eval.min_tests", 1, 10000, True)
        number(e.setdefault("max_age_s", 86400), "external_eval.max_age_s", 1, 604800, True)
        req = e.setdefault("required_ids", [])
        if not isinstance(req, list) or len(req) > 10000:
            raise PolicyError("required_ids must be a list")
        for item in req:
            text(item, "required external id", 512)
        if len(set(req)) != len(req):
            raise PolicyError("Duplicate required external id")
    drills = p.setdefault("resilience", [])
    if not isinstance(drills, list) or len(drills) > 20:
        raise PolicyError("resilience must be a list of at most 20 drills")
    drill_ids = set()
    for drill in drills:
        mapping(drill, "drill", {"id", "case_id", "evidence_url", "headers_env",
                                 "fault", "max_latency_ms", "max_cost_per_1k_usd", "url"},
                {"id", "case_id", "evidence_url", "fault", "max_latency_ms"})
        k = identifier(drill["id"], "drill.id")
        if k in drill_ids or identifier(drill["case_id"], "drill.case_id") not in ids:
            raise PolicyError("Duplicate drill or unknown case id")
        drill_ids.add(k)
        if drill["fault"] not in ("rate_limit", "unavailable", "delay", "timeout"):
            raise PolicyError("Unsupported drill fault")
        url(drill["evidence_url"], "drill.evidence_url", insecure)
        if "url" in drill:
            url(drill["url"], "drill.url", insecure)
        _headers(drill.setdefault("headers_env", {}), "drill.headers_env")
        number(drill["max_latency_ms"], "drill.max_latency_ms", .001)
        if "max_cost_per_1k_usd" not in drill and "max_cost_per_1k_usd" in thresholds:
            drill["max_cost_per_1k_usd"] = thresholds["max_cost_per_1k_usd"]
        if "max_cost_per_1k_usd" in drill:
            number(drill["max_cost_per_1k_usd"], "drill.max_cost_per_1k_usd")
            if "cost" not in t:
                raise PolicyError("Drill cost limit requires configured cost measurement")
    if "execution" in p:
        e = mapping(p["execution"], "execution", {"max_http_requests", "max_duration_s"})
        if not e:
            raise PolicyError("execution requires at least one limit")
        if "max_http_requests" in e:
            number(e["max_http_requests"], "execution.max_http_requests", 1, 8040, True)
        if "max_duration_s" in e:
            number(e["max_duration_s"], "execution.max_duration_s", .1, 3600)
    if "qualification" in p:
        q = mapping(p["qualification"], "qualification", {"suite_sha256"}, {"suite_sha256"})
        sha = q["suite_sha256"]
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise PolicyError("qualification.suite_sha256 must be a lowercase SHA-256 file pin")
    return p


def workload_digest(p):
    # Endpoint location and credentials can change with a candidate, but the
    # workload, measurement contract, sampling and drill definition cannot.
    t = p["target"]
    workload = {"schema_version": p["schema_version"], "service": p["service"],
                   "environment": p["environment"], "method": t["method"],
                   "timeout_s": t["timeout_s"], "max_retries": t["max_retries"],
                   "cost": t.get("cost"), "sampling": p["sampling"], "cases": p["cases"],
                   "external_eval": p.get("external_eval"),
                   "resilience": [{k: d.get(k) for k in ("id", "case_id", "fault", "max_latency_ms", "max_cost_per_1k_usd")}
                                  for d in p["resilience"]]}
    if "qualification" in p:
        workload["qualification"] = p["qualification"]
    if "execution" in p:
        workload["execution"] = p["execution"]
    return digest(workload)


def planned_http_requests(p):
    # Normal calls can retry. Each fault drill uses one app call (no retries)
    # and one independent evidence GET. This bounds gate-originated requests,
    # not upstream calls or billable tokens inside the tested application.
    return (len(p["cases"]) * p["sampling"]["runs_per_case"] *
            (1 + p["target"]["max_retries"]) + 2 * len(p["resilience"]))


def sample_budget(p):
    scheduled = len(p["cases"]) * p["sampling"]["runs_per_case"]
    required = max(p["sampling"]["min_samples"],
                   p["sampling"].get("min_samples_for_p99", 100) if ("max_p99_ms" in p["thresholds"] or "max_p99_increase_pct" in p["comparison"]) else 20,
                   20 if "max_p95_increase_pct" in p["comparison"] else 1)
    if scheduled < required:
        raise PolicyError(f"Insufficient scheduled samples: {scheduled}; need at least {required} for configured gates")
    limit = p.get("execution", {}).get("max_http_requests")
    planned = planned_http_requests(p)
    if limit is not None and planned > limit:
        raise PolicyError(f"Execution HTTP budget exceeded before network: planned maximum {planned} > configured {limit}")
    return scheduled


def preflight(p):
    headers_from_env(p["target"]["headers_env"])
    for drill in p["resilience"]:
        headers_from_env(drill["headers_env"])
    return sample_budget(p)
