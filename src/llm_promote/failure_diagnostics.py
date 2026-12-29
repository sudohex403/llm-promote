"""Bounded, non-authoritative failure diagnostics; no raw provider error bodies."""
from __future__ import annotations

import hashlib
import re
import urllib.error
from collections import Counter

from .release_policy import PolicyError, json_load, lookup, mapping, pointer, text

# Only these normalized categories can be emitted from application-reported codes.
CATEGORIES = frozenset({"authentication", "authorization", "throttling", "timeout",
                        "unavailable", "invalid_request", "invalid_response",
                        "model_error", "quota_exceeded", "dependency_error", "schema",
                        "adapter_fenced_json", "adapter_decode_error", "bridge_502", "injected_503"})
MAX_ERROR_BODY = 16 * 1024


def validate_diagnostics(spec):
    mapping(spec, "target.error_diagnostics", {"code_pointer", "code_map", "correlation_id_pointer"})
    if not spec:
        raise PolicyError("error_diagnostics requires at least one explicitly configured field")
    if ("code_pointer" in spec) != ("code_map" in spec):
        raise PolicyError("error_diagnostics requires both code_pointer and code_map")
    for key in ("code_pointer", "correlation_id_pointer"):
        if key in spec:
            path = text(spec[key], key, 128)
            pointer(path, key)
            if "*" in path:
                raise PolicyError("error_diagnostics requires explicit non-root JSON pointers")
    if "code_map" in spec:
        codes = mapping(spec["code_map"], "error_diagnostics.code_map")
        if not 1 <= len(codes) <= 64:
            raise PolicyError("error_diagnostics.code_map requires 1–64 mappings")
        for code, category in codes.items():
            text(code, "error code", 128)
            if not isinstance(category, str) or category not in CATEGORIES:
                raise PolicyError("Unsupported normalized error category")


def http_category(status):
    # These categories describe the application-facing HTTP response only.
    special = {401: "authentication_required", 403: "forbidden",
               408: "request_timeout", 429: "rate_limited",
               502: "bad_gateway", 503: "service_unavailable", 504: "gateway_timeout"}
    if status in special:
        return special[status]
    if 300 <= status < 400:
        return "redirect_not_followed"
    if 400 <= status < 500:
        return "client_error"
    if 500 <= status < 600:
        return "server_error"
    return "unexpected_http_status"


def transport_category(exc):
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return "transport_timeout" if isinstance(reason, TimeoutError) else "transport_error"


def enrich_from_body(row, data, spec):
    # Parse only explicitly configured, small JSON error responses. A malformed
    # or unknown error body cannot change the error rate, retries or gate verdict.
    if not spec or not data or len(data) > MAX_ERROR_BODY:
        return
    try:
        body = json_load(data)
    except (PolicyError, ValueError, RecursionError, OverflowError):
        return
    if "code_pointer" in spec:
        code = lookup(body, spec["code_pointer"])
        if isinstance(code, str) and len(code) <= 128 and code in spec["code_map"]:
            row["application_reported_category"] = spec["code_map"][code]
    if "correlation_id_pointer" in spec:
        value = lookup(body, spec["correlation_id_pointer"])
        # Hash a bounded identifier, never retain the original value. This is
        # a correlation aid, not anonymization, authenticity or provider proof.
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{16,128}", value):
            row["correlation_id_sha256"] = hashlib.sha256(value.encode("ascii")).hexdigest()


def summary(samples, drills):
    counts = Counter()
    for scope, rows in (("normal", samples), ("drill_application", drills)):
        for sample in rows:
            for row in sample.get("failure_diagnostics", []):
                counts[(scope, row["observed_category"], row.get("application_reported_category", "not_reported"))] += 1
    return [{"scope": scope, "observed_category": observed, "application_reported_category": reported,
             "failed_attempts": count} for (scope, observed, reported), count in sorted(counts.items())]
