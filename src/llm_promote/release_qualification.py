"""Offline negative-control qualification of the configured release policy.

This does not generate or mutate real application code, call model APIs, or
prove real defects are detectable. A trusted team supplies independent fixture
expectations; the same assertion, cost, SLO, drift, eval and drill verdict
functions used by the live gate decide whether each fixture is rejected.
"""
from __future__ import annotations

import hashlib
import time

from .release_engine import absolute_gates, contract_digest, relative_gates, verify_drill
from .release_evidence import evaluate_external
from .release_http import measure_cost
from .response_contract import evaluate as evaluate_response
from .release_policy import (PolicyError, digest, identifier, json_load, mapping, number,
                             read_bytes, sample_budget, text, workload_digest)

FIXTURE_NONCE = "00000000-0000-4000-8000-000000000000"
FIELDS = {"response", "status_code", "latency_ms", "attempts"}
SCENARIO_FIELDS = {"id", "expect_block", "case_overrides", "drill_overrides",
                   "external_tests", "external_revision", "external_age_s"}


def _sample(policy, case, idx, fixture, *, drill=False):
    mapping(fixture, "fixture", FIELDS, {"status_code", "latency_ms"})
    status = number(fixture["status_code"], "fixture status", 100, 599, True)
    latency = number(fixture["latency_ms"], "fixture latency", 0, 1e12)
    attempts = number(fixture.get("attempts", 1), "fixture attempts", 1,
                      1 if drill else policy["target"]["max_retries"] + 1, True)
    error = not 200 <= status < 300 or "response" not in fixture
    reasons = ["synthetic HTTP or response failure"] if error else evaluate_response(fixture["response"], case)
    spec = policy["target"].get("cost")
    # A single error envelope can carry usage. A final fixture alone never prices retries.
    can_price = not error or (spec and spec.get("per_attempt") and "response" in fixture)
    cost, source = (measure_cost(fixture["response"], spec) if attempts == 1 and can_price
                    else (None, "unavailable"))
    sample = {"case_id": case["id"], "run": idx, "passed": not reasons, "error": error,
            "status_code": status, "attempts": attempts, "latency_ms": latency,
            "cost_usd": cost, "cost_source": source, "reasons": reasons}
    if "allowed_fields" in case.get("response_contract", {}):
        sample["response_shape"] = ("unavailable" if error else
                                    "failed" if "unexpected_response_shape" in reasons else "passed")
    if "agent_contract" in case:
        from .agent_contract import evaluate
        sample["agent_evidence"] = evaluate(fixture.get("response"), case["agent_contract"], unavailable=error or attempts != 1)
    return sample


def _expected_names(policy):
    """Derive required verdicts from the policy, not from returned gate results."""
    all_names = {"quality", "error_rate", "critical_cases"}
    challenge_names = {"quality", "error_rate"}
    if any(c["critical"] for c in policy["cases"]):
        challenge_names.add("critical_cases")
    if any("allowed_fields" in c.get("response_contract", {}) for c in policy["cases"]):
        challenge_names.add("response_contract")
    thresholds = {"max_p95_to_p50_ratio": "latency_stability", "max_p95_ms": "p95_latency", "max_p99_ms": "p99_latency",
                  "max_cost_per_1k_usd": "inference_cost"}
    comparison = {"max_p95_increase_pct": "baseline:p95_ms", "max_p99_increase_pct": "baseline:p99_ms",
                  "max_cost_increase_pct": "baseline:cost_per_1k_usd", "max_attempts_increase_pct": "baseline:attempts",
                  "max_pass_rate_drop_pp": "baseline:pass_rate_drop_pp",
                  "max_error_rate_increase_pp": "baseline:error_rate_increase_pp"}
    challenge_names |= {gate for conf, gate in thresholds.items() if conf in policy["thresholds"]}
    challenge_names |= {gate for conf, gate in comparison.items() if conf in policy["comparison"]}
    if "max_case_drop_pp" in policy["comparison"]:
        challenge_names |= {"baseline:case:" + c["id"] for c in policy["cases"]}
    from .agent_contract import COMPARISONS, configured_cases
    if configured_cases(policy):
        challenge_names.add("agent_contract")
        challenge_names |= {"baseline:agent_"+metric for key,metric in COMPARISONS.items() if key in policy["comparison"]}
    if "external_eval" in policy:
        challenge_names.add("external_quality")
    challenge_names |= {"resilience:" + d["id"] for d in policy["resilience"]}
    return all_names | challenge_names, challenge_names


def _control_fixtures(policy, controls):
    mapping(controls, "controls", {"cases", "drills", "external_tests"}, {"cases"})
    cases = {c["id"]: c for c in policy["cases"]}
    drills = {d["id"]: d for d in policy["resilience"]}
    normal = mapping(controls["cases"], "control cases")
    fault = mapping(controls.get("drills", {}), "control drills")
    if set(normal) != set(cases) or set(fault) != set(drills):
        raise PolicyError("Control fixtures must cover exactly the policy's case and drill IDs")
    if ("external_eval" in policy) != ("external_tests" in controls):
        raise PolicyError("Control external_tests must match policy external_eval")
    for fixture in normal.values():
        mapping(fixture, "control case fixture", FIELDS, {"status_code", "latency_ms"})
    # Same minimum sample floors and total bound as live validation, without
    # loading credentials or contacting any endpoint.
    sample_budget(policy)
    runs = policy["sampling"]["runs_per_case"]
    return cases, drills, normal, fault, runs


def _expanded(policy, cases, fixtures, runs, overrides=()):
    samples = []
    keyed = {}
    if not isinstance(overrides, (tuple, list)) or len(overrides) > 2000:
        raise PolicyError("case_overrides must be a list")
    for override in overrides:
        mapping(override, "case override", FIELDS | {"case_id", "runs"}, {"case_id"})
        cid = identifier(override["case_id"], "override case id")
        if cid not in cases:
            raise PolicyError("Unknown override case")
        requested = override.get("runs", "all")
        if requested == "all":
            indexes = range(runs)
        elif isinstance(requested, list) and requested:
            indexes = [number(x, "override run", 0, runs - 1, True) for x in requested]
        else:
            raise PolicyError("Override runs must be 'all' or explicit indices")
        changes = {k: v for k, v in override.items() if k in FIELDS}
        if not changes:
            raise PolicyError("Override has no changed fields")
        for idx in indexes:
            key = (cid, idx)
            if key in keyed:
                raise PolicyError("Duplicate override for the same sample")
            keyed[key] = changes
    for cid, case in cases.items():
        for i in range(runs):
            fixture = {**fixtures[cid], **keyed.get((cid, i), {})}
            samples.append(_sample(policy, case, i, fixture))
    return samples


def _fault_gates(policy, cases, drills, fixtures, overrides):
    mapping(overrides, "drill_overrides")
    if set(overrides) - set(drills):
        raise PolicyError("Unknown overridden drill")
    result = []
    for did, drill in drills.items():
        f = mapping(fixtures[did], "drill fixture", FIELDS | {"evidence"}, {"evidence"})
        if did in overrides:
            change = mapping(overrides[did], "drill override", FIELDS | {"evidence"})
            if not change:
                raise PolicyError("Empty drill override")
            f = {**f, **change}
        ev = f["evidence"]
        if isinstance(ev, dict) and ev.get("nonce") == "MATCH":
            ev = {**ev, "nonce": FIXTURE_NONCE}
        sample = _sample(policy, cases[drill["case_id"]], 0,
                         {k: v for k, v in f.items() if k in FIELDS}, drill=True)
        # This exact pure verifier is also used after real ledger HTTP fetches.
        result.append(verify_drill(drill, sample, FIXTURE_NONCE, ev))
    return result


def _external_gate(policy, controls, scenario):
    keys = {"external_tests", "external_revision", "external_age_s"}
    if "external_eval" not in policy:
        if set(scenario) & keys:
            raise PolicyError("External override without an external evaluation policy")
        return []
    tests = scenario.get("external_tests", controls["external_tests"])
    age = number(scenario.get("external_age_s", 0), "fixture external age", 0, 1e10)
    revision = scenario.get("external_revision", "qualification-control")
    fixture = {"schema_version": 1, "revision": revision, "workload_sha256": workload_digest(policy),
               "created_epoch": time.time() - age, "source_format": "offline-fixture",
               "source_sha256": digest(tests), "tests": tests}
    try:
        return [evaluate_external(fixture, policy, "qualification-control")]
    except PolicyError:
        # Invalid external evidence rejects a live release before it sends HTTP.
        return [{"name": "external_quality", "passed": False, "detail": "Synthetic evidence rejected"}]


def _collect(policy, samples, base_samples, cases, drills, controls, fault, scenario):
    gates = absolute_gates(policy, samples)
    if policy["comparison"]:
        gates.extend(relative_gates(policy, samples, {"samples": base_samples}))
    gates.extend(_fault_gates(policy, cases, drills, fault, scenario.get("drill_overrides", {})))
    gates.extend(_external_gate(policy, controls, scenario))
    results = {g["name"]: g["passed"] for g in gates}
    expected, _ = _expected_names(policy)
    if set(results) != expected or len(results) != len(gates) or not all(type(x) is bool for x in results.values()):
        raise PolicyError("Actual gate set does not match the configured gate set")
    return results


def qualify_policy(policy, suite_path):
    raw = read_bytes(suite_path)
    sha = hashlib.sha256(raw).hexdigest()
    if "qualification" in policy and sha != policy["qualification"]["suite_sha256"]:
        raise PolicyError("Qualification suite SHA-256 does not match the protected release policy pin")
    suite = json_load(raw)
    mapping(suite, "qualification suite", {"schema_version", "controls", "challenges"},
            {"schema_version", "controls", "challenges"})
    if type(suite["schema_version"]) is not int or suite["schema_version"] != 1:
        raise PolicyError("Unsupported qualification suite version")
    cases, drills, good, fault, runs = _control_fixtures(policy, suite["controls"])
    base_samples = _expanded(policy, cases, good, runs)
    good_results = _collect(policy, base_samples, base_samples, cases, drills, suite["controls"], fault, {})
    _, required = _expected_names(policy)
    critical = {c["id"] for c in policy["cases"] if c["critical"]}
    covered = set()
    covered_critical = set()
    challenges = suite["challenges"]
    if not isinstance(challenges, list) or not 1 <= len(challenges) <= 200:
        raise PolicyError("Declare 1–200 explicit negative controls")
    ids = set()
    rows = []
    for scenario in challenges:
        mapping(scenario, "challenge", SCENARIO_FIELDS, {"id", "expect_block"})
        sid = identifier(scenario["id"], "challenge id")
        if sid in ids:
            raise PolicyError("Duplicate challenge ID")
        ids.add(sid)
        targets = scenario["expect_block"]
        if not isinstance(targets, list) or not targets:
            raise PolicyError("Each challenge must target at least one configured gate")
        names = set()
        for g in targets:
            g = text(g, "expected gate", 1024)
            if g in names or g not in required:
                raise PolicyError("Duplicate, unknown or inapplicable expected gate")
            names.add(g)
        samples = _expanded(policy, cases, good, runs, scenario.get("case_overrides", []))
        outcomes = _collect(policy, samples, base_samples, cases, drills, suite["controls"], fault, scenario)
        blocked = {k for k,v in outcomes.items() if not v}
        # An unrelated gate's rejection cannot satisfy a targeted expectation.
        caught = names <= blocked
        if "response_contract" in names:
            # A failed connection cannot prove that an extra response field is rejected.
            caught = caught and any(s.get("response_shape") == "failed" for s in samples)
        if caught:
            covered.update(names)
            if "critical_cases" in names:
                failed_critical = {s["case_id"] for s in samples if s["case_id"] in critical and not s["passed"]}
                # A failing group does not prove each member is independently
                # enforced. Only isolated critical-case failures certify coverage.
                if len(failed_critical) == 1:
                    covered_critical.update(failed_critical)
        rows.append({"id": sid, "expected_block": sorted(names), "observed_block": sorted(blocked),
                     "missed": sorted(names - blocked), "caught": caught})
    # Positive control must pass; require every applicable gate and every
    # critical case to have at least one explicitly targeted, rejected control.
    missing = required - covered
    missing_cases = critical - covered_critical
    positive = all(good_results.values())
    passed = positive and not missing and not missing_cases and all(r["caught"] for r in rows)
    result = {"schema_version": 1, "mode": "offline_policy_qualification", "production_evidence": False,
              "suite_sha256": sha, "contract_sha256": contract_digest(policy), "positive_control_passed": positive,
              "positive_control_failed_gates": sorted(k for k,v in good_results.items() if not v),
              "required_gates": sorted(required), "covered_gates": sorted(covered),
              "unqualified_gates": sorted(missing), "unqualified_critical_cases": sorted(missing_cases),
              "challenges": rows, "status": "PASS" if passed else "BLOCK"}
    result["integrity_sha256"] = digest(result)
    return result
