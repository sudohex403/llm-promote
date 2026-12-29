"""Bounded supplemental offline mutations of independently supplied good fixtures."""
from __future__ import annotations

import copy
import hashlib
import math

from .release_engine import contract_digest, metrics
from .release_policy import MISSING, PolicyError, digest, json_load, lookup, read_bytes
from .release_qualification import _collect, _control_fixtures, _expanded, _expected_names, qualify_policy

MAX_MUTATIONS = 64
MAX_FIXTURE_BYTES = 256 * 1024


def _mutate(response, path, replacement=MISSING):
    """Replace or remove an existing exact JSON-pointer field on a copy."""
    if lookup(response,path) is MISSING:
        raise PolicyError("Positive fixture is missing a field required for mutation")
    if not path:
        return None if replacement is MISSING else replacement
    result=copy.deepcopy(response)
    parent=result
    keys=[p.replace("~1","/").replace("~0","~") for p in path[1:].split("/")]
    for key in keys[:-1]:
        parent=parent[int(key)] if isinstance(parent,list) else parent[key]
    key=int(keys[-1]) if isinstance(parent,list) else keys[-1]
    if replacement is MISSING:
        del parent[key]
    else:
        parent[key]=replacement
    return result


def _wrong(values):
    allowed={digest(v) for v in values}
    for i in range(17):
        value=f"__LLMPROMOTE_NEGATIVE_CONTROL_{i}__"
        if digest(value) not in allowed:
            return value
    raise PolicyError("Could not construct bounded wrong-value mutation")


def _above(value,limit):
    return value>limit and not math.isclose(value,limit,rel_tol=1e-12,abs_tol=1e-12)


def qualify_mutations(p,suite_path):
    # Never generate a new trusted pin or substitute auto-generated fixtures for
    # the independently reviewed positive/negative controls.
    raw=read_bytes(suite_path)
    sha=hashlib.sha256(raw).hexdigest()
    if p.get("qualification",{}).get("suite_sha256")!=sha:
        raise PolicyError("Generated mutations require an existing reviewed and pinned qualification suite")
    if len(raw)>MAX_FIXTURE_BYTES:
        raise PolicyError("Generated mutations require a suite of at most 256 KiB")
    suite=json_load(raw)
    manual=qualify_policy(p,suite_path)
    controls=suite["controls"]
    cases,drills,good,fault,runs=_control_fixtures(p,controls)
    baseline=_expanded(p,cases,good,runs)
    _,required=_expected_names(p)
    rows=[];skipped=[]
    positive=manual["positive_control_passed"] and all(s["passed"] and not s["error"] for s in baseline)

    def run(kind, scenario, expected, *, changed_case=None, changed_runs=(), check_sample=False, pointer=None, assertion_kind=None):
        if len(rows)>=MAX_MUTATIONS:
            raise PolicyError("Generated mutation budget exceeded (64); split the workload or retain manual qualification")
        samples=_expanded(p,cases,good,runs,scenario.get("case_overrides",[]))
        outcomes=_collect(p,samples,baseline,cases,drills,controls,fault,scenario)
        observed={k for k,v in outcomes.items() if not v}
        sample_failed=None
        if check_sample:
            selected=[s for s in samples if s["case_id"]==changed_case and s["run"] in changed_runs]
            expected_reason=f"{assertion_kind} failed at {pointer or '[root]'}"
            sample_failed=len(selected)==len(changed_runs) and all(
                not s["passed"] and not s["error"] and expected_reason in s["reasons"] for s in selected)
        row={"id":f"generated-{len(rows)+1:03d}","mutation":kind,"expected_block":sorted(expected),
             "observed_block":sorted(observed),"missed":sorted(set(expected)-observed),
             "caught":set(expected)<=observed and (sample_failed is not False)}
        if changed_case is not None:
            row["case_id"]=changed_case
        if check_sample:
            row["mutated_samples_failed_quality_without_http_error"]=sample_failed
        if pointer is not None:
            row["pointer_sha256"]=digest(pointer)
        rows.append(row)

    if positive:
        # All normal requests fail, independently forcing both absolute gates.
        run("all_http_503",{"case_overrides":[{"case_id":cid,"runs":"all","status_code":503} for cid in cases]},
            {"quality","error_rate"})
        # Mutate each exact response field, one critical sample at a time so
        # isolated critical-case protection is tested even if aggregate quality passes.
        total=len(baseline)
        for cid,case in cases.items():
            fields = case.get("response_contract", {}).get("allowed_fields")
            if fields:
                extra = copy.deepcopy(good[cid]["response"])
                if not isinstance(extra, dict):
                    raise PolicyError("Shape mutation requires a positive object response")
                roots = {field.split("/")[1] for field in fields}
                key = next("unexpected_" + str(i) for i in range(len(roots) + 1)
                           if "unexpected_" + str(i) not in roots)
                extra[key] = "synthetic"
                run("unexpected_response_field", {"case_overrides": [
                    {"case_id": cid, "runs": [0], "response": extra}]}, {"response_contract"}, changed_case=cid)
            exact={**{k:[v] for k,v in case["assertions"].get("equals",{}).items()},
                   **case["assertions"].get("equals_any",{})}
            if not exact:
                skipped.append({"kind":"exact_field_mutation","case_id":cid,"reason":"No exact assertion; use manual semantic controls"})
            for field,values in sorted(exact.items()):
                n=1 if case["critical"] else runs
                indices=list(range(n))
                expected=set()
                if case["critical"]:
                    expected.add("critical_cases")
                rate=(total-n)/total
                if _above(p["thresholds"]["min_pass_rate"],rate):
                    expected.add("quality")
                cmp=p["comparison"]
                if "max_pass_rate_drop_pp" in cmp and _above(100*n/total,cmp["max_pass_rate_drop_pp"]):
                    expected.add("baseline:pass_rate_drop_pp")
                if "max_case_drop_pp" in cmp and _above(100*n/runs,cmp["max_case_drop_pp"]):
                    expected.add("baseline:case:"+cid)
                for kind,replacement in [("wrong_exact_value",_wrong(values))]+([("missing_exact_field",MISSING)] if field else []):
                    response=_mutate(good[cid]["response"],field,replacement)
                    run(kind,{"case_overrides":[{"case_id":cid,"runs":indices,"response":response}]},
                        expected,changed_case=cid,changed_runs=indices,check_sample=True,pointer=field,
                        assertion_kind="equals_any" if field in case["assertions"].get("equals_any",{}) else "equals")
        if "max_p95_to_p50_ratio" in p["thresholds"]:
            # A minority of slow requests must affect p95 without moving the median.
            changes = []
            remaining = len(baseline) // 20 + 1
            for cid in cases:
                slow = min(remaining, runs)
                if slow:
                    changes.append({"case_id": cid, "runs": list(range(slow)), "latency_ms": 1e12})
                    remaining -= slow
            run("tail_spread", {"case_overrides": changes}, {"latency_stability"})
        # A bounded universal high latency tests reachable absolute/relative limits.
        expected=set()
        bm=metrics(baseline)
        for metric in ("p95","p99"):
            absolute="max_"+metric+"_ms";relative="max_"+metric+"_increase_pct"
            if absolute in p["thresholds"] and _above(1e12,p["thresholds"][absolute]):
                expected.add(metric+"_latency")
            if relative in p["comparison"]:
                old=bm[metric+"_ms"]
                if old==0 or (old is not None and _above(100*(1e12-old)/old,p["comparison"][relative])):
                    expected.add("baseline:"+metric+"_ms")
        if expected:
            run("high_latency",{"case_overrides":[{"case_id":cid,"runs":"all","latency_ms":1e12} for cid in cases]},expected)
        else:
            skipped.append({"kind":"high_latency","reason":"No reachable configured latency limit within fixture bounds"})
        for name in sorted(({"p95_latency","p99_latency","baseline:p95_ms","baseline:p99_ms"} & required)-expected):
            skipped.append({"kind":"high_latency","gate":name,"reason":"Limit cannot be exceeded within this generated fixture bound"})
        # Missing measurement is expected to block configured cost gates.
        expected={"inference_cost","baseline:cost_per_1k_usd"} & required
        if expected:
            cost=p["target"]["cost"]
            pointer=cost.get("usd_pointer",cost.get("input_tokens_pointer"))
            cid=next(iter(cases))
            response=_mutate(good[cid]["response"],pointer)
            run("missing_cost",{"case_overrides":[{"case_id":cid,"runs":[0],"response":response}]},expected,
                changed_case=cid,pointer=pointer)
        from .agent_contract import configured_cases, COMPARISONS
        for cid,contract in configured_cases(p).items():
            response=_mutate(good[cid]["response"],contract["evidence_pointer"])
            targets={"agent_contract"}|{"baseline:agent_"+metric for key,metric in COMPARISONS.items() if key in p["comparison"]}
            run("missing_agent_evidence",{"case_overrides":[{"case_id":cid,"runs":[0],"response":response}]},targets,
                changed_case=cid,pointer=contract["evidence_pointer"])
        for did,drill in drills.items():
            ev={"schema_version":1,"fault":drill["fault"],"nonce":"MATCH","events":["primary_fault"]}
            run("missing_fallback_success",{"drill_overrides":{did:{"evidence":ev}}},{"resilience:"+did})
        if "external_eval" in p:
            run("wrong_external_revision",{"external_revision":"generated-wrong-revision"},{"external_quality"})
    covered={name for r in rows if r["caught"] for name in r["expected_block"]}
    status="PASS" if positive and manual["status"]=="PASS" and rows and all(r["caught"] for r in rows) else "BLOCK"
    result={"schema_version":1,"mode":"offline_generated_mutations","production_evidence":False,
            "scope":"Supplemental deterministic fixture mutations; not independent qualification or live fault tests",
            "status":status,"suite_sha256":sha,"contract_sha256":contract_digest(p),
            "manual_qualification_status":manual["status"],"all_positive_samples_passed":positive,
            "generated_count":len(rows),"caught_count":sum(r["caught"] for r in rows),
            "generated_gate_coverage":sorted(covered),"required_gates_not_targeted_by_generated_controls":sorted(required-covered),
            "skipped":skipped,"mutations":rows}
    result["integrity_sha256"]=digest(result)
    return result
