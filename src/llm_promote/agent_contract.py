"""Optional checks on bounded, explicitly application-reported agent summaries."""
from __future__ import annotations

from .release_policy import MISSING, PolicyError, identifier, lookup, mapping, number, pointer, text

MAX_TOOLS = 256
MAX_MODELS = 1000
MAX_TOKENS = 2_000_000_000
COUNTERS = ("tool_calls", "max_calls_per_tool", "tool_errors", "model_calls",
            "input_tokens", "output_tokens", "total_tokens")
LIMITS = {"max_tool_calls": "tool_calls", "max_calls_per_tool": "max_calls_per_tool",
          "max_tool_errors": "tool_errors", "max_model_calls": "model_calls",
          "max_total_tokens": "total_tokens"}
COMPARISONS = {"max_agent_tool_calls_increase_pct": "tool_calls",
               "max_agent_model_calls_increase_pct": "model_calls",
               "max_agent_tokens_increase_pct": "total_tokens"}


def validate_contract(spec):
    mapping(spec, "agent_contract", {"evidence_pointer", "required_tools", "allowed_tools", "forbidden_tools", *LIMITS},
            {"evidence_pointer"})
    path = text(spec["evidence_pointer"], "agent evidence pointer", 128)
    pointer(path, "agent evidence pointer")
    if "*" in path:
        raise PolicyError("Agent evidence requires an explicit non-root JSON pointer")
    if not set(spec) - {"evidence_pointer"}:
        raise PolicyError("Agent contract needs at least one rule")
    for key in ("required_tools", "allowed_tools", "forbidden_tools"):
        if key in spec:
            values = spec[key]
            if not isinstance(values, list) or len(values) > MAX_TOOLS or (key != "allowed_tools" and not values):
                raise PolicyError("Agent tool rules require bounded lists of identifiers")
            for value in values:
                identifier(value, "agent tool identifier")
            if len(set(values)) != len(values):
                raise PolicyError("Duplicate agent tool identifier")
    required, forbidden = set(spec.get("required_tools", [])), set(spec.get("forbidden_tools", []))
    if required & forbidden or ("allowed_tools" in spec and not required <= set(spec["allowed_tools"])):
        raise PolicyError("Agent tool requirements contradict restrictions")
    if "allowed_tools" in spec and set(spec["allowed_tools"]) & forbidden:
        raise PolicyError("Allowed and forbidden tools overlap")
    for key, metric in LIMITS.items():
        if key in spec:
            ceiling = MAX_MODELS if metric == "model_calls" else MAX_TOKENS if metric == "total_tokens" else MAX_TOOLS
            number(spec[key], key, 0, ceiling, True)
    if len(required) > spec.get("max_tool_calls", MAX_TOOLS) or (required and spec.get("max_calls_per_tool") == 0):
        raise PolicyError("Agent call limits contradict required tools")


def _unavailable(state):
    return {"source": "application_reported", "state": state, "passed": False, "violations": [state]}


def evaluate(response, spec, *, unavailable=False):
    """Never retain raw tool names, call IDs, arguments, results, or prompts."""
    if unavailable:
        return _unavailable("unavailable")
    evidence = lookup(response, spec["evidence_pointer"])
    if evidence is MISSING:
        return _unavailable("missing")
    try:
        keys = {"schema_version", "model_calls", "input_tokens", "output_tokens", "tool_calls"}
        mapping(evidence, "agent evidence", keys, keys)
        if type(evidence["schema_version"]) is not int or evidence["schema_version"] != 1:
            raise PolicyError("Unsupported agent evidence schema")
        models = number(evidence["model_calls"], "model calls", 0, MAX_MODELS, True)
        inp = number(evidence["input_tokens"], "input tokens", 0, MAX_TOKENS // 2, True)
        out = number(evidence["output_tokens"], "output tokens", 0, MAX_TOKENS // 2, True)
        if models == 0 and inp + out:
            raise PolicyError("Token totals contradict zero model calls")
        events = evidence["tool_calls"]
        if not isinstance(events, list) or len(events) > MAX_TOOLS:
            raise PolicyError("Agent tool-call list exceeds bounds")
        seen, successful, counts, errors = set(), set(), {}, 0
        for event in events:
            mapping(event, "tool event", {"id", "name", "status"}, {"id", "name", "status"})
            call_id = identifier(event["id"], "tool call ID")
            name = identifier(event["name"], "tool name")
            if call_id in seen or event["status"] not in ("success", "error"):
                raise PolicyError("Invalid or duplicate tool-call evidence")
            seen.add(call_id)
            counts[name] = counts.get(name, 0) + 1
            if event["status"] == "success":
                successful.add(name)
            else:
                errors += 1
        metrics = {"tool_calls": len(events), "max_calls_per_tool": max(counts.values(), default=0),
                   "tool_errors": errors, "model_calls": models, "input_tokens": inp,
                   "output_tokens": out, "total_tokens": inp + out}
        violations = []
        if set(spec.get("required_tools", [])) - successful:
            violations.append("required_successful_tool_missing")
        if set(spec.get("forbidden_tools", [])) & set(counts):
            violations.append("forbidden_tool_observed")
        if "allowed_tools" in spec and set(counts) - set(spec["allowed_tools"]):
            violations.append("unapproved_tool_observed")
        for rule, metric in LIMITS.items():
            if rule in spec and metrics[metric] > spec[rule]:
                violations.append(rule + "_exceeded")
        return {"source": "application_reported", "state": "measured", "passed": not violations,
                "violations": violations, **metrics}
    except (PolicyError, ValueError, TypeError, RecursionError):
        return _unavailable("invalid")


def measurement_valid(row):
    """Validate redacted measurements before trusting them for gate arithmetic."""
    if not isinstance(row, dict) or row.get("source") != "application_reported" or row.get("state") != "measured":
        return False
    try:
        for key in COUNTERS:
            ceiling = MAX_MODELS if key == "model_calls" else MAX_TOKENS if "tokens" in key else MAX_TOOLS
            number(row.get(key), "agent metric", 0, ceiling, True)
        if row["input_tokens"] > MAX_TOKENS//2 or row["output_tokens"] > MAX_TOKENS//2:
            return False
        return (row["total_tokens"] == row["input_tokens"] + row["output_tokens"]
                and (row["model_calls"] > 0 or row["total_tokens"] == 0)
                and row["tool_errors"] <= row["tool_calls"]
                and (0 < row["max_calls_per_tool"] <= row["tool_calls"] if row["tool_calls"] else row["max_calls_per_tool"] == 0)
                and type(row.get("passed")) is bool and isinstance(row.get("violations"), list)
                and all(isinstance(v,str) for v in row["violations"])
                and row["passed"] == (not row["violations"]))
    except (PolicyError, TypeError, ValueError):
        return False


def passes(row, spec):
    return (measurement_valid(row) and row["passed"] is True
            and all(row[metric] <= spec[rule] for rule,metric in LIMITS.items() if rule in spec))


def configured_cases(policy):
    return {c["id"]: c["agent_contract"] for c in policy["cases"] if "agent_contract" in c}


def totals(policy, samples):
    configured = configured_cases(policy)
    rows = [s.get("agent_evidence") if s.get("error") is False and s.get("attempts") == 1 else None
            for s in samples if s["case_id"] in configured]
    measured = [r for r in rows if measurement_valid(r)]
    valid = bool(rows) and len(measured) == len(rows)
    return {"source": "application_reported", "samples": len(rows), "measured_samples": len(measured),
            "tool_calls": sum(r["tool_calls"] for r in measured) if valid else None,
            "model_calls": sum(r["model_calls"] for r in measured) if valid else None,
            "total_tokens": sum(r["total_tokens"] for r in measured) if valid else None}


def gate(policy, samples):
    configured = configured_cases(policy)
    if not configured:
        return None
    relevant = [s for s in samples if s["case_id"] in configured]
    bad = [s for s in relevant if s.get("error") is not False or s.get("attempts") != 1
           or not passes(s.get("agent_evidence"),configured[s["case_id"]])]
    expected = len(configured)*policy["sampling"]["runs_per_case"]
    passed = len(relevant) == expected and not bad
    return {"name":"agent_contract","passed":passed,
            "detail":f"{len(relevant)-len(bad)}/{expected} configured samples meet application-reported agent contract"}
