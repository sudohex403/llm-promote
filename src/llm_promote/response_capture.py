"""Opt-in, bounded diagnostic evidence; never used to evaluate release gates."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .release_policy import MISSING, PolicyError, digest, lookup, pointer, text

MAX_FIELDS = 4
MAX_VALUE_BYTES = 256


def validate_fields(fields):
    if not isinstance(fields, (list, tuple)) or len(fields) > MAX_FIELDS:
        raise PolicyError("Request at most four response-capture fields")
    result = []
    for field in fields:
        text(field, "response-capture field", 128)
        pointer(field, "response-capture field")
        if not field or "*" in field or field in result:
            raise PolicyError("Response-capture fields must be unique, non-root, explicit JSON pointers")
        result.append(field)
    return result


def bounded_value(value):
    if value is MISSING:
        return {"state": "missing"}
    if value is not None and type(value) not in (str, bool, int, float):
        return {"state": "non_scalar"}
    encoded = json.dumps(value, ensure_ascii=True, allow_nan=False)
    if len(encoded.encode("ascii")) > MAX_VALUE_BYTES:
        return {"state": "too_large"}
    return {"state": "value", "value": value}


def capture(response, case, fields, *, unavailable=False):
    exact = case["assertions"].get("equals", {})
    alternatives = case["assertions"].get("equals_any", {})

    def expectation(field):
        if field in exact:
            return bounded_value(exact[field])
        if field in alternatives:
            values = alternatives[field]
            if len(json.dumps(values, ensure_ascii=True, allow_nan=False)) > MAX_VALUE_BYTES:
                return {"state": "too_large"}
            return {"state": "allowed_values", "value": values}
        return {"state": "no_exact_assertion"}

    return [
        {
            "pointer": field,
            "expected": expectation(field),
            "actual": {"state": "unavailable"} if unavailable else bounded_value(lookup(response, field)),
        }
        for field in fields
    ]


def split_evidence(report):
    """Separate sensitive diagnostics from the ordinary, redacted approval report."""
    rows = report.pop("response_evidence", None)
    if rows is None:
        return None
    report["integrity_sha256"] = digest({k: v for k, v in report.items() if k != "integrity_sha256"})
    evidence = {
        "schema_version": 1,
        "scope": "selected normal application response fields; diagnostic only, not approval",
        "service": report["service"],
        "environment": report["environment"],
        "revision": report["revision"],
        "role": report["role"],
        "workload_sha256": report["workload_sha256"],
        "report_integrity_sha256": report["integrity_sha256"],
        "samples": rows,
    }
    evidence["integrity_sha256"] = digest(evidence)
    return evidence


def _cell(value):
    # Render untrusted values as inert text, not markup, links or table separators.
    encoded = json.dumps(value, ensure_ascii=True, allow_nan=False)
    return "".join(c if c.isalnum() or c == " " else f"&#{ord(c)};" for c in encoded)


def _display(item):
    if item["state"] == "allowed_values":
        return "One of " + _cell(item["value"])
    return _cell(item["value"]) if item["state"] == "value" else "&#91;" + item["state"].replace("_", " ") + "&#93;"


def evidence_markdown(evidence):
    lines = [
        "# Private response evidence (diagnostic only)",
        "",
        "This file may contain sensitive application data. Do not publish or upload it to public CI artifacts.",
        f"Revision: {_cell(evidence['revision'])} — {_cell(evidence['role'])}",
        "Expected values are from exact equals or equals_any assertions only. Missing, JSON null and unavailable are distinct.",
        "A run index labels a sample, not a deterministic pairing between independent model invocations.",
        "",
        "| Case | Run | Field | Expected | Actual | Overall sample |",
        "| --- | ---: | --- | --- | --- | --- |",
    ]
    for sample in evidence["samples"]:
        for entry in sample["fields"]:
            lines.append(f"| {_cell(sample['case_id'])} | {sample['run']} | {_cell(entry['pointer'])} | "
                         f"{_display(entry['expected'])} | {_display(entry['actual'])} | "
                         f"{'PASS' if sample['passed'] else 'FAIL'} |")
    return "\n".join(lines) + "\n"


def write_private(path, data):
    """Exclusive create; owner-only mode on POSIX, inherited ACL on Windows."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(data)
