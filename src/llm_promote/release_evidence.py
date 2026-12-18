"""Import standard JUnit results without executing external tools."""
from __future__ import annotations

import hashlib
import time
import xml.etree.ElementTree as ET

from .release_policy import PolicyError, boolean, digest, identifier, mapping, number, read_bytes, text, workload_digest


def import_junit(path, policy, revision):
    """Bind a caller-provided result to this release; not an attestation of origin."""
    identifier(revision, "revision")
    raw = read_bytes(path)
    # Refuse DTD and entity declarations; accept UTF-8 exports only so lexical
    # checks cannot be bypassed by another encoding.
    try:
        xml = raw.decode("utf-8-sig")
        if "\x00" in xml or "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
            raise PolicyError("JUnit DTD/entities are not supported")
        root = ET.fromstring(xml)
    except (UnicodeError, ET.ParseError) as exc:
        raise PolicyError("Invalid UTF-8 JUnit XML") from exc
    if root.tag not in ("testsuite", "testsuites"):
        raise PolicyError("Expected a JUnit testsuite/testsuites root")
    items = []
    for case in root.iter("testcase"):
        # Standard classname + name keeps exact test identities stable.
        name = case.get("name")
        if not name:
            raise PolicyError("JUnit testcase missing name")
        case_id = ".".join(x for x in [case.get("classname"), name] if x)
        failed = any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))
        items.append({"id": case_id, "passed": not failed})
    if not items or len(items) > 10000:
        raise PolicyError("JUnit needs 1–10000 explicit testcase entries")
    obj = {"schema_version": 1, "revision": revision, "workload_sha256": workload_digest(policy),
           "created_epoch": time.time(), "source_format": "junit",
           "source_sha256": hashlib.sha256(raw).hexdigest(), "tests": items}
    _validate_tests(items)
    return obj


def _validate_tests(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 10000:
        raise PolicyError("External evaluation requires 1–10000 test results")
    result = {}
    for item in items:
        mapping(item, "external test", {"id", "passed"}, {"id", "passed"})
        k = text(item["id"], "external test id", 512)
        if k in result:
            raise PolicyError("Duplicate external test id")
        result[k] = boolean(item["passed"], "external test passed")
    return result


def evaluate_external(obj, policy, revision):
    mapping(obj, "external result", {"schema_version", "revision", "workload_sha256", "created_epoch",
                                     "source_format", "source_sha256", "tests"},
            {"schema_version", "revision", "workload_sha256", "created_epoch", "source_format",
             "source_sha256", "tests"})
    if type(obj["schema_version"]) is not int or obj["schema_version"] != 1:
        raise PolicyError("Unsupported external result schema")
    if obj["revision"] != revision or obj["workload_sha256"] != workload_digest(policy):
        raise PolicyError("External evidence revision or workload does not match")
    stamp = number(obj["created_epoch"], "created_epoch", 0)
    age = time.time() - stamp
    spec = policy["external_eval"]
    if age < -60 or age > spec["max_age_s"]:
        raise PolicyError("External evidence is stale or future-dated")
    text(obj["source_format"], "source_format", 64)
    sha = obj["source_sha256"]
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise PolicyError("External source_sha256 invalid")
    tests = _validate_tests(obj["tests"])
    total = len(tests)
    passed = sum(tests.values())
    required = all(tests.get(i) is True for i in spec["required_ids"])
    good = total >= spec["min_tests"] and passed / total >= spec["min_pass_rate"] and required
    return {"name": "external_quality", "passed": good,
            "detail": f"{passed}/{total} external tests passed; required tests {'passed' if required else 'missing or failed'}",
            "source_sha256": sha, "evidence_sha256": digest(obj)}
