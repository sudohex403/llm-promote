"""Bounded numeric usage evidence for application HTTP attempts."""
from collections import Counter, defaultdict
import math

from .release_policy import PolicyError, lookup, number


def usage(response, spec):
    from .release_http import measure_cost
    amount, source = measure_cost(response, spec)
    row = {"cost_usd": amount, "cost_source": source}
    if spec and "input_tokens_pointer" in spec:
        for name in ("input_tokens", "output_tokens"):
            try:
                row[name] = number(lookup(response, spec[name + "_pointer"]), name, integer=True)
            except PolicyError:
                row[name] = None
    return row


def combine(rows, spec, error):
    if not spec or not spec.get("per_attempt"):
        if error or len(rows) != 1:
            return None, "unavailable"
        return rows[0]["cost_usd"], rows[0]["cost_source"]
    if any(r["cost_usd"] is None for r in rows):
        return None, "unavailable"
    return math.fsum(r["cost_usd"] for r in rows), "per_attempt"


def verify_total(sample, spec):
    rows = sample.get("attempt_usage")
    if not spec or not spec.get("per_attempt") or not isinstance(rows, list) or len(rows) != sample["attempts"]:
        raise PolicyError("Baseline missing configured per-attempt cost evidence")
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or type(row.get("attempt")) is not int or row["attempt"] != i:
            raise PolicyError("Invalid baseline attempt order")
        value = number(row.get("cost_usd"), "attempt cost")
        if "usd_pointer" in spec:
            if row.get("cost_source") != "reported":
                raise PolicyError("Invalid baseline dollar source")
        else:
            inp = number(row.get("input_tokens"), "input_tokens", integer=True)
            out = number(row.get("output_tokens"), "output_tokens", integer=True)
            expected = inp * spec["input_usd_per_1k"] / 1000 + out * spec["output_usd_per_1k"] / 1000
            if row.get("cost_source") != "estimated_from_reported_tokens" or value != expected:
                raise PolicyError("Invalid baseline token cost")
    if combine(rows, spec, sample["error"]) != (sample["cost_usd"], sample["cost_source"]):
        raise PolicyError("Inconsistent baseline attempt sum")


def _coverage(samples):
    rows = [r for s in samples for r in s.get("attempt_usage", [])]
    return {"assertion_counts": dict(Counter(s.get("assertion_status", "unknown") for s in samples)),
            "parse_counts": dict(Counter(row["parse_status"] for row in rows)),
            "usage_coverage": {"measured_attempts": sum(r["cost_usd"] is not None for r in rows),
                               "http_attempts": len(rows)},
            "unmeasured_spend_usd": None,
            "scope": "Application HTTP attempts. Upstream paid call count and missing spend are unknown."}


def summary(samples):
    groups = defaultdict(list)
    for sample in samples:
        groups[sample["case_id"]].append(sample)
    return {**_coverage(samples), "cases": {k: _coverage(rows) for k, rows in groups.items()}}
