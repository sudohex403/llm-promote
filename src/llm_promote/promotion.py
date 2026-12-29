"""Short-lived, HMAC-authenticated promotion receipts for protected CI.

No remote attestation, deployment, key service, or replay database is provided.
A trusted issuer must establish the report and actual staging artifact identity.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path

from .deployment_manifest import record, verify_record
from .release_policy import PolicyError, digest, identifier, json_load, mapping, number, read_bytes

MAX_METADATA = 64 * 1024
MAX_TTL_SECONDS = 3600
MAX_REPORT_AGE_SECONDS = 3600
CLOCK_SKEW_SECONDS = 30
DOMAIN = b"llm-promote/promotion-receipt/v1\x00"
INTENT_KEYS = {"schema_version", "service", "environment", "destination", "revision",
               "deployment_id", "artifact_sha256", "manifest_sha256", "policy_sha256",
               "baseline_file_sha256"}
PAYLOAD_KEYS = {"schema_version", "issued_at", "expires_at", "report_completed_at",
                "report_sha256", "contract_sha256", "workload_sha256", "staged_artifact_sha256", "intent"}


class PromotionBlocked(PolicyError):
    """Valid input did not satisfy a required promotion check."""


def _sha(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise PolicyError(f"{label} must be lowercase SHA-256 hex")
    return value


def artifact_sha(file=None, declared_digest=None):
    if (file is None) == (declared_digest is None):
        raise PolicyError("Specify exactly one artifact file or immutable artifact digest")
    if declared_digest is not None:
        return _sha(declared_digest.removeprefix("sha256:"), "artifact digest")
    path = Path(file)
    if not path.is_file():
        raise PolicyError("Artifact must be a regular file")
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read_metadata(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_METADATA + 1)
    if len(raw) > MAX_METADATA:
        raise PolicyError("Promotion metadata exceeds 64 KiB")
    return json_load(raw)


def secret_from_env(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise PolicyError("Invalid promotion key environment variable name")
    value = os.environ.get(name, "")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise PolicyError("Promotion key must be 32 random bytes encoded as 64 hex characters in the named environment variable")
    return bytes.fromhex(value)


def _key(key):
    if not isinstance(key, bytes) or len(key) != 32:
        raise PolicyError("Promotion HMAC key must be exactly 32 bytes")
    return key


def _v1(obj, name):
    if type(obj.get("schema_version")) is not int or obj["schema_version"] != 1:
        raise PolicyError(f"Unsupported {name} schema")


def validate_intent(intent):
    mapping(intent, "promotion intent", INTENT_KEYS, INTENT_KEYS)
    _v1(intent, "promotion intent")
    for key in ("service", "environment", "destination", "revision", "deployment_id"):
        identifier(intent[key], key)
    for key in ("artifact_sha256", "manifest_sha256", "policy_sha256", "baseline_file_sha256"):
        _sha(intent[key], key)
    return intent


def make_intent(policy, manifest, *, destination, deployment_id, baseline_sha):
    if policy.get("policy_mode", "strict") != "strict":
        raise PolicyError("Advisory policy cannot authorize promotion")
    # Mandatory baseline comparison and immutable artifact declaration.
    if not policy["comparison"]:
        raise PolicyError("Promotion intent requires baseline comparison thresholds")
    mapping(manifest, "deployment manifest", required={"revision"})
    rev = identifier(manifest["revision"], "revision")
    rec = record(manifest, rev)
    artifact = rec["components"].get("artifact")
    if artifact is None:
        raise PolicyError("Promotion manifest must declare the immutable artifact digest")
    return validate_intent({"schema_version": 1, "service": policy["service"],
                            "environment": policy["environment"], "destination": destination,
                            "revision": rev, "deployment_id": deployment_id,
                            "artifact_sha256": artifact, "manifest_sha256": rec["manifest_sha256"],
                            "policy_sha256": digest(policy), "baseline_file_sha256": baseline_sha})


def _sign(payload, key):
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False,
                     separators=(",", ":")).encode("utf-8")
    return hmac.new(_key(key), DOMAIN + raw, hashlib.sha256).hexdigest()


def _time(now):
    return int(number(time.time() if now is None else now, "clock time", 0, 1e12))


def _validate_report(report, intent, now):
    required = {"schema_version", "mode", "role", "status", "service", "environment", "revision",
                "policy_sha256", "contract_sha256", "workload_sha256", "baseline_revision",
                "baseline_file_sha256", "created_epoch", "duration_s", "gates", "samples",
                "planned_samples", "metrics", "deployment_manifest", "integrity_sha256"}
    mapping(report, "candidate report", required=required)
    _v1(report, "candidate report")
    if (report.get("policy_mode", "strict") != "strict" or
            report.get("comparison_mode", "full_relative") != "full_relative" or
            report.get("baseline_status", "approved") != "approved"):
        raise PromotionBlocked("Promotion requires strict relative comparison with an approved baseline")
    if report["mode"] != "live_http" or report["role"] != "candidate" or report["status"] != "PASS":
        raise PromotionBlocked("Only a passing candidate live-HTTP report can authorize promotion")
    integrity = _sha(report["integrity_sha256"], "report integrity")
    if not hmac.compare_digest(integrity, digest({k: v for k, v in report.items() if k != "integrity_sha256"})):
        raise PromotionBlocked("Candidate report integrity mismatch")
    for key in ("service", "environment", "revision", "policy_sha256", "baseline_file_sha256"):
        if report[key] != intent[key]:
            raise PromotionBlocked(f"Candidate report does not match intended {key}")
    old_revision = identifier(report["baseline_revision"], "baseline revision")
    if old_revision == intent["revision"]:
        raise PromotionBlocked("Candidate must use a distinct prior baseline")
    for key in ("contract_sha256", "workload_sha256"):
        _sha(report[key], key)
    gates = report["gates"]
    if not isinstance(gates, list) or not gates:
        raise PromotionBlocked("Candidate has no release gate evidence")
    names = set()
    for gate in gates:
        mapping(gate, "gate evidence", required={"name", "passed"})
        # Gate names include case identifiers; do not expose them on error.
        name = gate["name"]
        if not isinstance(name, str) or not name or len(name) > 1024 or name in names:
            raise PromotionBlocked("Missing or duplicate candidate gate name")
        names.add(name)
        if gate["passed"] is not True:
            raise PromotionBlocked("One or more candidate gates did not pass")
    if not {"quality", "error_rate", "critical_cases"} <= names or not ({"p95_latency", "p99_latency"} & names):
        raise PromotionBlocked("Candidate missing required absolute gate evidence")
    if not any(name.startswith("baseline:") for name in names):
        raise PromotionBlocked("Candidate missing relative baseline gate evidence")
    planned = number(report["planned_samples"], "planned samples", 1, 2000, True)
    mapping(report["metrics"], "candidate metrics", required={"samples"})
    if not isinstance(report["samples"], list) or len(report["samples"]) != planned or report["metrics"]["samples"] != planned:
        raise PromotionBlocked("Candidate sample count incomplete")
    manifest = report["deployment_manifest"]
    verify_record(manifest, intent["revision"])
    if manifest["manifest_sha256"] != intent["manifest_sha256"] or manifest["components"].get("artifact") != intent["artifact_sha256"]:
        raise PromotionBlocked("Candidate report artifact or manifest differs from promotion intent")
    # Report freshness is distinct from receipt TTL. Never renew old evidence indefinitely.
    start = number(report["created_epoch"], "report creation time", 0, 1e12)
    duration = number(report["duration_s"], "report duration", 0, 1e12)
    completed = int(start + duration)
    if completed > now + CLOCK_SKEW_SECONDS or completed + MAX_REPORT_AGE_SECONDS <= now:
        raise PromotionBlocked("Candidate report is stale or has a future completion time")
    return completed


def issue_receipt(report_path, report_sha, intent, key, *, staged_artifact_sha, ttl=900, now=None):
    validate_intent(intent)
    epoch = _time(now)
    number(ttl, "receipt TTL seconds", 1, MAX_TTL_SECONDS, True)
    expected = _sha(report_sha, "trusted report pin")
    raw = read_bytes(report_path)
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected):
        raise PromotionBlocked("Candidate report SHA-256 differs from trusted pin")
    report = json_load(raw)
    completed = _validate_report(report, intent, epoch)
    staged = _sha(staged_artifact_sha, "observed staged artifact digest")
    if not hmac.compare_digest(staged, intent["artifact_sha256"]):
        raise PromotionBlocked("Observed staging artifact differs from the declared tested artifact")
    expiry = min(epoch + ttl, completed + MAX_REPORT_AGE_SECONDS)
    payload = {"schema_version": 1, "issued_at": epoch, "expires_at": expiry,
               "report_completed_at": completed, "report_sha256": expected,
               "contract_sha256": report["contract_sha256"], "workload_sha256": report["workload_sha256"],
               "staged_artifact_sha256": staged,
               "intent": intent.copy()}
    return {"payload": payload, "hmac_sha256": _sign(payload, key)}


def verify_receipt(receipt, intent, deployment_manifest, observed_artifact_sha, key, *, now=None):
    validate_intent(intent)
    epoch = _time(now)
    mapping(receipt, "promotion receipt", {"payload", "hmac_sha256"}, {"payload", "hmac_sha256"})
    payload = mapping(receipt["payload"], "receipt payload", PAYLOAD_KEYS, PAYLOAD_KEYS)
    signature = _sha(receipt["hmac_sha256"], "receipt authentication code")
    if not hmac.compare_digest(signature, _sign(payload, key)):
        raise PromotionBlocked("Receipt authentication failed")
    _v1(payload, "receipt")
    validate_intent(payload["intent"])
    for field in ("report_sha256", "contract_sha256", "workload_sha256"):
        _sha(payload[field], field)
    issued = number(payload["issued_at"], "receipt issue time", 0, 1e12, True)
    expires = number(payload["expires_at"], "receipt expiry time", 0, 1e12, True)
    completed = number(payload["report_completed_at"], "report completion time", 0, 1e12, True)
    if (issued > epoch + CLOCK_SKEW_SECONDS or completed > issued + CLOCK_SKEW_SECONDS
            or expires <= issued or expires - issued > MAX_TTL_SECONDS
            or expires > completed + MAX_REPORT_AGE_SECONDS or epoch >= expires):
        raise PromotionBlocked("Receipt expired or has an invalid time window")
    if _sha(payload["staged_artifact_sha256"], "authenticated staging artifact digest") != payload["intent"]["artifact_sha256"]:
        raise PromotionBlocked("Receipt staging artifact does not match its intent")
    if payload["intent"] != intent:
        raise PromotionBlocked("Receipt does not match trusted deployment intent")
    actual = _sha(observed_artifact_sha, "observed artifact digest")
    if not hmac.compare_digest(actual, intent["artifact_sha256"]):
        raise PromotionBlocked("Artifact differs from approved artifact")
    observed = record(deployment_manifest, intent["revision"])
    if observed["manifest_sha256"] != intent["manifest_sha256"] or observed["components"].get("artifact") != actual:
        raise PromotionBlocked("Deployment component manifest differs from approved manifest")
    return {"status": "PASS", "revision": intent["revision"], "destination": intent["destination"],
            "deployment_id": intent["deployment_id"], "artifact_sha256": actual,
            "report_sha256": payload["report_sha256"], "expires_at": expires,
            "scope": "receipt authentication and declared deployment intent matched; no deployment performed"}
