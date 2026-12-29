"""Strict, redacted candidate evaluation; preserves the original gate module."""
from __future__ import annotations

import concurrent.futures
from collections import Counter
import hashlib
import http.client
import math
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .release_evidence import evaluate_external
from .release_http import request_bytes, run_sample
from .release_policy import (PolicyError, boolean, digest, headers_from_env, identifier, json_load,
                             mapping, number, preflight, read_bytes, text, workload_digest)


def percentile(values, pct):
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[math.ceil(len(ordered) * pct / 100) - 1]


def metrics(samples, *, p99_floor=100):
    n = len(samples)
    if not n:
        raise PolicyError("No execution samples")
    costs = [s["cost_usd"] for s in samples]
    measured = sum(c is not None for c in costs)
    return {"samples": n, "passed": sum(s["passed"] for s in samples),
            "errors": sum(s["error"] for s in samples),
            "pass_rate": sum(s["passed"] for s in samples) / n,
            "error_rate": sum(s["error"] for s in samples) / n,
            # Include failed/timeout attempts; unlike legacy, no success-only tail.
            "p50_ms": percentile([s["latency_ms"] for s in samples], 50),
            "p95_ms": percentile([s["latency_ms"] for s in samples], 95) if n >= 20 else None,
            "p99_ms": percentile([s["latency_ms"] for s in samples], 99) if n >= max(100, p99_floor) else None,
            "cost_samples": measured,
            "cost_sources": dict(Counter(s["cost_source"] for s in samples)),
            "cost_per_1k_usd": 1000 * sum(costs) / n if measured == n else None,
            "attempts": sum(s["attempts"] for s in samples)}


def per_case(samples):
    groups = {}
    for s in samples:
        groups.setdefault(s["case_id"], []).append(s)
    return {k: sum(s["passed"] for s in group) / len(group) for k, group in groups.items()}


def _gate(name, passed, detail):
    return {"name": name, "passed": bool(passed), "detail": detail}


def _limit(name, value, limit, lower=False):
    return _gate(name, value is not None and ((value >= limit if lower else value <= limit)
                            or math.isclose(value, limit, rel_tol=1e-12, abs_tol=1e-12)),
                 "measurement unavailable" if value is None else
                 f"{value:.6g} {'>=' if lower else '<='} {limit:.6g} required")


def policy_metrics(p, samples):
    return metrics(samples, p99_floor=p.get("sampling", {}).get("min_samples_for_p99", 100))


def absolute_gates(p, samples):
    m = policy_metrics(p, samples)
    t = p["thresholds"]
    gates = [_limit("quality", m["pass_rate"], t["min_pass_rate"], lower=True),
             _limit("error_rate", m["error_rate"], t["max_error_rate"])]
    critical = {c["id"] for c in p["cases"] if c["critical"]}
    failed = sorted({s["case_id"] for s in samples if s["case_id"] in critical and not s["passed"]})
    gates.append(_gate("critical_cases", not failed, "All critical samples passed" if not failed else
                       "Failed critical cases: " + ", ".join(failed)))
    if "max_p95_to_p50_ratio" in t:
        ratio = m["p95_ms"] / m["p50_ms"] if m["p95_ms"] is not None and m["p50_ms"] else None
        gates.append(_limit("latency_stability", ratio, t["max_p95_to_p50_ratio"]))
    protected = {c["id"] for c in p["cases"] if "allowed_fields" in c.get("response_contract", {})}
    if protected:
        rows = [s for s in samples if s["case_id"] in protected]
        valid = sum(s.get("response_shape") == "passed" for s in rows)
        gates.append(_gate("response_contract", bool(rows) and valid == len(rows),
                           f"{valid}/{len(rows)} protected responses have allowed fields"))
    for conf, metric, name in [("max_p95_ms", "p95_ms", "p95_latency"),
                                ("max_p99_ms", "p99_ms", "p99_latency"),
                                ("max_cost_per_1k_usd", "cost_per_1k_usd", "inference_cost")]:
        if conf in t:
            gates.append(_limit(name, m[metric], t[conf]))
    for g in gates:
        if g["name"] == "inference_cost" and not g["passed"]:
            g["reason_code"] = ("cost_measurement_missing" if m["cost_per_1k_usd"] is None
                                else "cost_budget_exceeded")
    from .agent_contract import gate as agent_gate
    agent = agent_gate(p, samples)
    if agent is not None:
        gates.append(agent)
    return gates


def _sample_keys(p):
    return {(c["id"], i) for c in p["cases"] for i in range(p["sampling"]["runs_per_case"])}


def _check_baseline_samples(samples, p):
    if not isinstance(samples, list) or len(samples) != len(_sample_keys(p)):
        raise PolicyError("Baseline does not have an identical sample set")
    keys = set()
    for s in samples:
        mapping(s, "baseline sample", required={"case_id", "run", "passed", "error", "latency_ms",
                                                "cost_usd", "attempts", "cost_source"})
        key = (identifier(s["case_id"], "baseline case"), number(s["run"], "sample run", 0, 999, True))
        if key in keys:
            raise PolicyError("Duplicate baseline sample")
        keys.add(key)
        boolean(s["passed"], "baseline passed")
        boolean(s["error"], "baseline error")
        if s["passed"] and s["error"]:
            raise PolicyError("Invalid baseline sample: passed and errored")
        number(s["latency_ms"], "sample latency")
        number(s["attempts"], "sample attempts", 1, 4, True)
        if s["cost_usd"] is not None:
            number(s["cost_usd"], "sample cost", high=4e12)
            spec = p["target"].get("cost")
            if spec and spec.get("per_attempt"):
                from .attempt_evidence import verify_total
                verify_total(s, spec)
                continue
            if s["attempts"] != 1 or s["error"]:
                raise PolicyError("Invalid baseline: unknown retry or failed attempt cost")
            if s["cost_source"] not in {"reported", "estimated_from_reported_tokens"}:
                raise PolicyError("Invalid baseline cost source")
    if keys != _sample_keys(p):
        raise PolicyError("Baseline sample identities differ from candidate")
    return samples


def validated_baseline(path, p, revision, expected_sha=None, expected_revision=None, *, advisory=False):
    raw = read_bytes(path)
    actual_sha = hashlib.sha256(raw).hexdigest()
    if expected_sha and expected_sha != actual_sha:
        raise PolicyError("Baseline SHA-256 does not match trusted pin")
    b = json_load(raw)
    mapping(b, "baseline", required={"schema_version", "service", "environment", "revision",
                                     "workload_sha256", "role", "status", "gates", "samples",
                                     "integrity_sha256", "mode", "policy_sha256", "contract_sha256"})
    if type(b["schema_version"]) is not int or b["schema_version"] != 1 or b["mode"] != "live_http":
        raise PolicyError("Baseline schema/mode incompatible")
    if b["integrity_sha256"] != digest({k: v for k, v in b.items() if k != "integrity_sha256"}):
        raise PolicyError("Baseline integrity check failed")
    rejected_capture = (advisory and b["role"] == "baseline" and b["status"] == "BLOCK"
                        and b.get("baseline_status", "rejected") == "rejected")
    if b.get("policy_mode", "strict") != "strict" or (not rejected_capture and
            b.get("baseline_status", "approved") not in ("approved", "not_required")):
        raise PolicyError("Advisory or ineligible evidence cannot serve as a baseline")
    if b["role"] not in ("baseline", "candidate") or (b["status"] != "PASS" and not rejected_capture):
        raise PolicyError("Baseline must be a previously passing live HTTP report")
    if b["workload_sha256"] != workload_digest(p) or b["service"] != p["service"] or b["environment"] != p["environment"]:
        raise PolicyError("Baseline workload/service/environment does not match candidate")
    if b["contract_sha256"] != contract_digest(p):
        raise PolicyError("Baseline release contract differs; capture a new trusted baseline")
    if "qualification" in p:
        q = b.get("qualification")
        if (not isinstance(q, dict) or q.get("status") != "PASS"
                or q.get("suite_sha256") != p["qualification"]["suite_sha256"]
                or q.get("contract_sha256") != contract_digest(p)):
            raise PolicyError("Baseline missing passing qualification for the pinned contract")
    old_revision = identifier(b["revision"], "baseline revision")
    if old_revision == revision or (expected_revision and old_revision != expected_revision):
        raise PolicyError("Baseline revision does not match expected prior candidate")
    if "deployment_manifest" in b:
        from .deployment_manifest import verify_record
        verify_record(b["deployment_manifest"], old_revision)
    gates = b["gates"]
    if rejected_capture:
        # Only calibration can inspect a matching failed capture. No comparison or authority.
        _check_baseline_samples(b["samples"], p)
        if not isinstance(gates, list) or not any(isinstance(g, dict) and g.get("passed") is False for g in gates):
            raise PolicyError("Missing evidence of the rejected baseline")
        return None, actual_sha
    if not isinstance(gates, list) or not gates or any(not isinstance(g, dict) or g.get("passed") is not True for g in gates):
        raise PolicyError("Baseline missing passing gate evidence")
    expected_names = {g["name"] for g in absolute_gates(p, _check_baseline_samples(b["samples"], p))}
    expected_names |= {"external_quality"} if "external_eval" in p else set()
    expected_names |= {"resilience:" + d["id"] for d in p["resilience"]}
    names = [text(g.get("name"), "baseline gate name", 1024) for g in gates]
    if len(set(names)) != len(names) or not expected_names <= set(names):
        raise PolicyError("Baseline required gate evidence is missing")
    if not all(g["passed"] for g in absolute_gates(p, b["samples"])):
        raise PolicyError("Baseline no longer satisfies the absolute thresholds")
    return b, actual_sha


def contract_digest(p):
    return digest({"workload_sha256": workload_digest(p), "thresholds": p["thresholds"], "comparison": p["comparison"]})


def relative_gates(p, samples, base):
    old = policy_metrics(p, base["samples"])
    new = policy_metrics(p, samples)
    gates = []
    comparison = p["comparison"]
    for key, metric in (("max_p95_increase_pct", "p95_ms"), ("max_p99_increase_pct", "p99_ms"),
                        ("max_cost_increase_pct", "cost_per_1k_usd"), ("max_attempts_increase_pct", "attempts")):
        if key not in comparison:
            continue
        a, b = old[metric], new[metric]
        name = "baseline:" + metric
        if a is None or b is None:
            gates.append(_gate(name, False, "Comparable measurement unavailable"))
        elif a == 0:
            gates.append(_gate(name, b == 0, "Zero baseline: any positive increase blocks"))
        else:
            gates.append(_limit(name, 100 * (b - a) / a, comparison[key]))
    for g in gates:
        if g["name"] == "baseline:cost_per_1k_usd" and not g["passed"]:
            g["reason_code"] = ("cost_measurement_missing" if None in
                                (old["cost_per_1k_usd"], new["cost_per_1k_usd"]) else "cost_budget_exceeded")
    if "max_pass_rate_drop_pp" in comparison:
        gates.append(_limit("baseline:pass_rate_drop_pp", 100 * (old["pass_rate"] - new["pass_rate"]),
                            comparison["max_pass_rate_drop_pp"]))
    if "max_error_rate_increase_pp" in comparison:
        gates.append(_limit("baseline:error_rate_increase_pp", 100 * (new["error_rate"] - old["error_rate"]),
                            comparison["max_error_rate_increase_pp"]))
    if "max_case_drop_pp" in comparison:
        old_cases, new_cases = per_case(base["samples"]), per_case(samples)
        for k, a in sorted(old_cases.items()):
            gates.append(_limit("baseline:case:" + k, 100 * (a - new_cases[k]), comparison["max_case_drop_pp"]))
    from .agent_contract import COMPARISONS, totals
    if set(comparison) & set(COMPARISONS):
        a, b = totals(p, base["samples"]), totals(p, samples)
        for key, metric in COMPARISONS.items():
            if key not in comparison:
                continue
            x, y = a[metric], b[metric]
            name = "baseline:agent_" + metric
            if x is None or y is None:
                gates.append(_gate(name, False, "Comparable application-reported agent measurement unavailable"))
            elif x == 0:
                gates.append(_gate(name, y == 0, "Zero baseline: any positive increase blocks"))
            else:
                gates.append(_limit(name, 100*(y-x)/x, comparison[key]))
    return gates


def verify_drill(drill, s, nonce, evidence):
    detail = []
    if not s["passed"]:
        detail.append("application response or assertions failed")
    if "agent_evidence" in s and not s["agent_evidence"]["passed"]:
        detail.append("application-reported agent contract failed")
    if s["latency_ms"] > drill["max_latency_ms"]:
        detail.append("drill latency exceeded limit")
    if "max_cost_per_1k_usd" in drill:
        if s["cost_usd"] is None:
            detail.append("drill cost measurement unavailable")
        elif not _limit("drill_cost", s["cost_usd"] * 1000, drill["max_cost_per_1k_usd"])["passed"]:
            detail.append("drill cost limit exceeded")
    try:
        obj = evidence
        if not isinstance(obj, dict) or type(obj.get("schema_version")) is not int or obj["schema_version"] != 1 or obj.get("nonce") != nonce or obj.get("fault") != drill["fault"]:
            raise PolicyError("correlation or scenario mismatch")
        events = obj.get("events")
        if (not isinstance(events, list) or len(events) > 128 or
                any(e not in ("primary_fault", "fallback_attempt", "fallback_success") for e in events)):
            raise PolicyError("invalid evidence events")
        # There must be an observed fallback initiation AND a success after a
        # fault. Application self-reported recovery never substitutes for this.
        if "primary_fault" not in events:
            detail.append("independent primary fault not observed")
        else:
            after = events[events.index("primary_fault") + 1:]
            if "fallback_attempt" not in after or "fallback_success" not in after[after.index("fallback_attempt") + 1:]:
                detail.append("successful fallback after fault not observed")
    except (PolicyError, ValueError):
        detail.append("independent evidence missing or invalid")
    gate = _gate("resilience:" + drill["id"], not detail,
                 "; ".join(detail) if detail else "correlated primary fault and subsequent fallback success observed")
    if "drill cost measurement unavailable" in detail:
        gate["reason_code"] = "cost_measurement_missing"
    elif "drill cost limit exceeded" in detail:
        gate["reason_code"] = "cost_budget_exceeded"
    return gate


def run_drill(p, drill):
    case = next(c for c in p["cases"] if c["id"] == drill["case_id"])
    nonce = str(uuid.uuid4())
    s = run_sample(p["target"], case, 0, nonce=nonce, override_url=drill.get("url"), no_retries=True)
    try:
        u = urlsplit(drill["evidence_url"])
        if any(k == "nonce" for k, _ in parse_qsl(u.query)):
            raise PolicyError("Evidence URL must not predefine nonce")
        query = urlencode(parse_qsl(u.query, keep_blank_values=True) + [("nonce", nonce)])
        address = urlunsplit((u.scheme, u.netloc, u.path, query, ""))
        status, data, _ = request_bytes(address, "GET", headers=headers_from_env(drill["headers_env"]), timeout=5)
        if status != 200:
            raise PolicyError("evidence unavailable")
        obj = json_load(data)
    except (OSError, PolicyError, ValueError, http.client.HTTPException):
        obj = None
    gate = verify_drill(drill, s, nonce, obj)
    return gate, {**s, "drill_id": drill["id"], "nonce": nonce}


def check_release(p, revision, *, baseline_path=None, baseline_sha=None, baseline_revision=None,
                  capture_baseline=False, external=None, challenge_suite=None, capture_response_fields=(), deployment_manifest=None):
    from .response_capture import validate_fields
    capture_response_fields = validate_fields(capture_response_fields)
    kwargs = dict(baseline_path=baseline_path, baseline_sha=baseline_sha,
                  baseline_revision=baseline_revision, capture_baseline=capture_baseline,
                  external=external, challenge_suite=challenge_suite, capture_response_fields=capture_response_fields,
                  deployment_manifest=deployment_manifest)
    if "max_duration_s" in p.get("execution", {}):
        # Validate the conservative request plan before creating a child process.
        from .release_budget import bounded_check
        preflight(p)
        return bounded_check(p, revision, kwargs)
    return _check_release_impl(p, revision, **kwargs)


def _check_release_impl(p, revision, *, baseline_path=None, baseline_sha=None, baseline_revision=None,
                        capture_baseline=False, external=None, challenge_suite=None, capture_response_fields=(), deployment_manifest=None):
    identifier(revision, "revision")
    from .deployment_manifest import record as manifest_record, changes as manifest_changes
    manifest = manifest_record(deployment_manifest, revision) if deployment_manifest is not None else None
    qualification = None
    if "qualification" in p:
        if not challenge_suite:
            raise PolicyError("Pinned policy qualification requires --challenge-suite")
        from .release_qualification import qualify_policy
        qualification = qualify_policy(p, challenge_suite)
        if qualification["status"] != "PASS":
            raise PolicyError("Policy qualification BLOCKED before live HTTP; run qualify for the diagnostic report")
    elif challenge_suite:
        raise PolicyError("Pin qualification.suite_sha256 in policy before using --challenge-suite")
    advisory = p.get("policy_mode") == "advisory-calibration"
    if advisory and capture_baseline:
        raise PolicyError("Advisory mode cannot capture a trusted baseline")
    scheduled = preflight(p)
    if capture_baseline and (baseline_path or baseline_sha or baseline_revision):
        raise PolicyError("Baseline capture cannot compare an earlier baseline")
    if not advisory and not capture_baseline and p["comparison"] and not baseline_path:
        raise PolicyError("Comparison thresholds require --baseline (or explicit --capture-baseline)")
    if baseline_path and not p["comparison"]:
        raise PolicyError("Baseline supplied, but no comparison thresholds configured")
    if not baseline_path and (baseline_sha or baseline_revision):
        raise PolicyError("Baseline pins require --baseline")
    external_gate = None
    if "external_eval" in p:
        if external is None:
            raise PolicyError("Policy requires external evaluation evidence")
        external_gate = evaluate_external(external, p, revision)
    elif external is not None:
        raise PolicyError("External evidence supplied but not configured in policy")
    base, base_sha = (validated_baseline(baseline_path, p, revision, baseline_sha, baseline_revision, advisory=advisory)
                      if baseline_path else (None, None))
    tasks = [(c, i) for c in p["cases"] for i in range(p["sampling"]["runs_per_case"])]
    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=p["sampling"]["concurrency"]) as pool:
        options = {"capture_response_fields": capture_response_fields} if capture_response_fields else {}
        futures = [pool.submit(run_sample, p["target"], c, i, **options) for c, i in tasks]
        samples = [f.result() for f in futures]
    evidence = None
    if capture_response_fields:
        evidence = [{"case_id": sample["case_id"], "run": sample["run"], "passed": sample["passed"],
                     "fields": sample.pop("captured_fields")} for sample in samples]
    gates = absolute_gates(p, samples)
    if external_gate is not None:
        gates.append(external_gate)
    if base is not None:
        gates.extend(relative_gates(p, samples, base))
    drill_results = []
    for d in p["resilience"]:
        g, trace = run_drill(p, d)
        gates.append(g)
        drill_results.append(trace)
    result = {"schema_version": 1, "mode": "live_http", "service": p["service"],
              "environment": p["environment"], "revision": revision, "role": "baseline" if capture_baseline else "candidate",
              "workload_sha256": workload_digest(p), "policy_sha256": digest(p), "contract_sha256": contract_digest(p),
              "created_epoch": started, "duration_s": time.time() - started,
              "planned_samples": scheduled, "metrics": policy_metrics(p, samples),
              "case_pass_rates": per_case(samples), "samples": samples, "gates": gates,
              "drills": drill_results, "baseline_revision": base["revision"] if base else None,
              "baseline_file_sha256": base_sha,
              "status": "PASS" if all(g["passed"] for g in gates) else "BLOCK"}
    from .attempt_evidence import summary as summarize_attempts
    result["policy_mode"] = p.get("policy_mode", "strict")
    if capture_baseline:
        baseline_status = "approved" if result["status"] == "PASS" else "rejected"
    elif base is not None:
        baseline_status = "approved"
    elif baseline_path:
        baseline_status = "rejected"
    else:
        baseline_status = "missing" if p["comparison"] else "not_required"
    result["baseline_status"] = baseline_status
    result["comparison_mode"] = ("capture" if capture_baseline else
                                 "full_relative" if base is not None else "absolute_only")
    result["diagnostics"] = summarize_attempts(samples)
    if drill_results:
        result["drill_diagnostics"] = summarize_attempts(drill_results)
    if baseline_status in ("rejected", "missing"):
        result["diagnostics"]["ineligible_reason"] = "baseline_" + baseline_status
    if "max_p95_to_p50_ratio" in p["thresholds"]:
        result["diagnostics"]["latency_stability"] = next(
            g["detail"] for g in gates if g["name"] == "latency_stability")
    if advisory:
        result["evaluated_gates_status"] = result["status"]
        result["status"] = "ADVISORY"
    if manifest is not None:
        result["deployment_manifest"] = manifest
    if base is not None and (manifest is not None or "deployment_manifest" in base):
        result["deployment_changes"] = manifest_changes(base.get("deployment_manifest"), manifest)
    from .agent_contract import configured_cases, totals
    if configured_cases(p):
        result["agent_metrics"] = totals(p, samples)
    if qualification is not None:
        result["qualification"] = qualification
    if "execution" in p:
        from .release_policy import planned_http_requests
        result["execution_budget"] = {
            "limits": p["execution"],
            "planned_max_http_requests": planned_http_requests(p),
            "scope": "gate-originated HTTP attempts including drill evidence; not upstream billing",
        }
    from .failure_diagnostics import summary
    failures = summary(samples, drill_results)
    if failures:
        result["failure_diagnostics_summary"] = failures
    if evidence is not None:
        result["response_evidence"] = evidence
    result["integrity_sha256"] = digest(result)
    return result
