"""Offline task checks. Records are application claims, never deployment receipts."""
import json

from .agent_contract import LIMITS, evaluate, validate_contract
from .release_policy import PolicyError, mapping, read_json, text


def snapshot(files):
    # Treat names as opaque keys. Never open paths supplied by a record.
    return (isinstance(files, dict) and 0 < len(files) <= 256
            and all(isinstance(k, str) and k.strip() and isinstance(v, str)
                    for k, v in files.items()))


def assess(policy, record):
    required = {"files", "reply", "agent_contract"}
    mapping(policy, "policy", required | {"provider_reply"}, required)
    if not snapshot(policy["files"]):
        raise PolicyError("Expected a nonempty text snapshot")
    for key in ("reply", "provider_reply"):
        if key in policy:
            text(policy[key], key, 4096)
    spec = policy["agent_contract"]
    validate_contract(spec)
    if spec["evidence_pointer"] != "/agent" or not set(spec).intersection(LIMITS):
        raise PolicyError("Use /agent and configure at least one limit")
    mapping(record, "record", {"files", "reply", "provider_reply", "agent"})
    files = record.get("files")
    evidence = evaluate(record, spec)
    measured = evidence["state"] == "measured"
    failures = evidence["violations"]
    efficiency = {name + "_exceeded" for name in LIMITS if name != "max_tool_errors"}
    checks = {
        "file_integrity": snapshot(files) and files == policy["files"],
        "application_reply": record.get("reply") == policy["reply"],
        "tool_contract": measured and not set(failures).difference(efficiency),
        "efficiency": measured and not efficiency.intersection(failures),
    }
    if "provider_reply" in policy:
        checks["provider_format"] = record.get("provider_reply") == policy["provider_reply"]
    checks["task_correctness"] = checks["file_integrity"] and checks["application_reply"]
    return {"verdict": "PASS" if all(checks.values()) else "BLOCK",
            "checks": checks, "agent_evidence": evidence}


def run(policy_path, record_path):
    try:
        result = assess(read_json(policy_path), read_json(record_path))
    except (ValueError, OSError, RecursionError, PolicyError):
        print(json.dumps({"verdict": "ERROR", "reason": "Invalid policy or record input"}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "PASS" else 1
