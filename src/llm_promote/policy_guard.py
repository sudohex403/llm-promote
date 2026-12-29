"""Conservative offline release-policy review; no credentials or network calls."""
from __future__ import annotations

import hashlib
import re

from .release_engine import contract_digest, validated_baseline
from .release_policy import MISSING, PolicyError, digest, identifier, load_policy_bytes, read_bytes, sample_budget, workload_digest


def _same(a, b):
    if a is MISSING or b is MISSING:
        return a is b
    return digest(a) == digest(b)


def compare_policies(old, new):
    """Classify known directional changes; require review of ambiguous changes."""
    findings = []

    def add(path, kind, detail, **extra):
        findings.append({"path": path, "classification": kind, "detail": detail, **extra})

    def limits(prefix, a, b, higher_is_stricter=()):
        for k in sorted(set(a) | set(b)):
            x, y = a.get(k, MISSING), b.get(k, MISSING)
            if _same(x, y):
                continue
            path = f"{prefix}.{k}"
            if x is MISSING:
                add(path, "strengthened", "Guardrail added", new=y)
            elif y is MISSING:
                add(path, "weakened", "Guardrail removed", old=x)
            elif x == y:
                add(path, "review", "Numeric representation changed", old=x, new=y)
            else:
                stronger = y > x if k in higher_is_stricter else y < x
                add(path, "strengthened" if stronger else "weakened",
                    "Limit tightened" if stronger else "Limit relaxed", old=x, new=y)

    def other(prefix, a, b, exclude=()):
        for k in sorted((set(a) | set(b)) - set(exclude)):
            if not _same(a.get(k, MISSING), b.get(k, MISSING)):
                add(f"{prefix}.{k}", "review", "Configuration changed; direction not proven")

    def set_change(path, a, b):
        x, y = set(a), set(b)
        if x - y:
            add(path, "weakened", "Required entries removed", removed_count=len(x-y))
        if y - x:
            add(path, "strengthened", "Required entries added", added_count=len(y-x))
        if x == y and not _same(a, b):
            add(path, "review", "Entry order or representation changed")

    def assertions(path, a, b):
        # Fold equals and equals_any into exact JSON-value sets. Never expose values
        # or assertion paths (which may contain sensitive labels) in a diff.
        def exact(spec):
            return {**{k: {digest(v)} for k,v in spec.get("equals", {}).items()},
                    **{k: {digest(v) for v in vs} for k,vs in spec.get("equals_any", {}).items()}}
        x, y = exact(a), exact(b)
        for field in sorted(set(x) | set(y)):
            label = path + ".exact"
            reference = digest(field)
            if field not in y:
                add(label, "weakened", "Exact assertion removed", pointer_sha256=reference)
            elif field not in x:
                add(label, "strengthened", "Exact assertion added", pointer_sha256=reference)
            elif x[field] < y[field]:
                add(label, "weakened", "Accepted answer allowlist expanded", pointer_sha256=reference,
                    old_count=len(x[field]), new_count=len(y[field]))
            elif y[field] < x[field]:
                add(label, "strengthened", "Accepted answer allowlist narrowed", pointer_sha256=reference,
                    old_count=len(x[field]), new_count=len(y[field]))
            elif x[field] != y[field]:
                add(label, "review", "Accepted exact values changed; equivalence not proven", pointer_sha256=reference)
            else:
                # Even a semantically equal set may change the workload hash.
                old_repr = {k: a[k][field] for k in ("equals", "equals_any") if field in a.get(k,{})}
                new_repr = {k: b[k][field] for k in ("equals", "equals_any") if field in b.get(k,{})}
                if not _same(old_repr, new_repr):
                    add(label, "review", "Exact assertion representation changed", pointer_sha256=reference)
        for kind in ("contains", "not_contains"):
            aa, bb = a.get(kind, {}), b.get(kind, {})
            for field in sorted(set(aa) | set(bb)):
                label, reference = path + "." + kind, digest(field)
                if field not in bb:
                    add(label, "weakened", "Substring assertion removed", pointer_sha256=reference)
                elif field not in aa:
                    add(label, "strengthened", "Substring assertion added", pointer_sha256=reference)
                elif aa[field] != bb[field]:
                    # Conservative: response contract changes merit review even
                    # where the string patterns happen to be nested.
                    add(label, "review", "Substring assertion changed", pointer_sha256=reference)
        set_change(path + ".exists", a.get("exists", []), b.get("exists", []))
        # E.g. removal of an explicitly empty assertion group.
        if not _same(a,b) and not any(r["path"].startswith(path + ".") for r in findings):
            add(path, "review", "Assertion representation changed")

    limits("thresholds", old["thresholds"], new["thresholds"], {"min_pass_rate"})
    limits("comparison", old["comparison"], new["comparison"])
    limits("execution", old.get("execution", {}), new.get("execution", {}))
    limits("sampling", {k:v for k,v in old["sampling"].items() if k!="concurrency"},
           {k:v for k,v in new["sampling"].items() if k!="concurrency"}, {"runs_per_case", "min_samples", "min_samples_for_p99"})
    other("sampling", old["sampling"], new["sampling"], {"runs_per_case", "min_samples", "min_samples_for_p99"})

    a, b = old["target"], new["target"]
    if a["allow_insecure_http"] != b["allow_insecure_http"]:
        add("target.allow_insecure_http", "weakened" if b["allow_insecure_http"] else "strengthened",
            "Non-loopback plaintext HTTP permission " + ("enabled" if b["allow_insecure_http"] else "disabled"))
    if "cost" in a and "cost" not in b:
        add("target.cost", "weakened", "Cost measurement configuration removed")
    elif not _same(a.get("cost", MISSING), b.get("cost", MISSING)):
        add("target.cost", "review", "Cost measurement configuration changed")
    other("target", a, b, {"cost", "allow_insecure_http"})

    def records(section, compare):
        aa, bb = old[section], new[section]
        a, b = {c["id"]: c for c in aa}, {c["id"]: c for c in bb}
        for k in sorted(set(a)|set(b)):
            path = f"{section}.{k}"
            if k not in b:
                add(path, "weakened", "Configured test or drill removed")
            elif k not in a:
                add(path, "review", "New test or drill changes workload and expectations")
            else:
                compare(path, a[k], b[k])
        if set(a)==set(b) and [c["id"] for c in aa] != [c["id"] for c in bb]:
            add(section, "review", "Execution order changed")

    def case(path, a, b):
        if a["critical"] != b["critical"]:
            add(path+".critical", "strengthened" if b["critical"] else "weakened",
                "Critical designation added" if b["critical"] else "Critical designation removed")
        if not _same(a.get("body", MISSING), b.get("body", MISSING)):
            add(path+".body", "review", "Request fixture changed; content not included")
        assertions(path+".assertions", a["assertions"], b["assertions"])
        agent_a, agent_b = a.get("agent_contract"), b.get("agent_contract")
        label = path + ".agent_contract"
        if agent_a is not None and agent_b is None:
            add(label, "weakened", "Agent contract removed")
        elif agent_a is None and agent_b is not None:
            add(label, "review", "New agent evidence contract; review and recapture baseline")
        elif agent_a is not None and agent_b is not None:
            from .agent_contract import LIMITS
            limits(label, {k:v for k,v in agent_a.items() if k in LIMITS},
                   {k:v for k,v in agent_b.items() if k in LIMITS})
            for key in ("required_tools", "forbidden_tools"):
                set_change(label+"."+key, agent_a.get(key, []), agent_b.get(key, []))
            x,y = agent_a.get("allowed_tools"), agent_b.get("allowed_tools")
            if x is None and y is not None:
                add(label+".allowed_tools", "strengthened", "Tool allowlist added")
            elif x is not None and y is None:
                add(label+".allowed_tools", "weakened", "Tool allowlist removed")
            elif x is not None and y is not None:
                if set(y)-set(x):
                    add(label+".allowed_tools", "weakened", "Tool allowlist expanded")
                if set(x)-set(y):
                    add(label+".allowed_tools", "strengthened", "Tool allowlist narrowed")
                if set(x)==set(y) and not _same(x,y):
                    add(label+".allowed_tools", "review", "Tool allowlist representation changed")
            other(label,agent_a,agent_b, set(LIMITS)|{"required_tools","forbidden_tools","allowed_tools"})
        other(path,a,b,{"id","critical","body","assertions","agent_contract"})

    def drill(path,a,b):
        keys={"max_latency_ms","max_cost_per_1k_usd"}
        limits(path,{k:v for k,v in a.items() if k in keys},{k:v for k,v in b.items() if k in keys})
        other(path,a,b,keys|{"id"})

    records("cases", case)
    records("resilience", drill)
    for section in ("external_eval","qualification"):
        a,b=old.get(section),new.get(section)
        if a is not None and b is None:
            add(section,"weakened","Configured evidence requirement removed")
        elif a is None and b is not None:
            add(section,"review","New evidence requirement; review evidence source and contract")
        elif a is not None and b is not None:
            if section=="external_eval":
                keys={"min_pass_rate","min_tests","max_age_s"}
                limits(section,{k:v for k,v in a.items() if k in keys},{k:v for k,v in b.items() if k in keys},
                       {"min_pass_rate","min_tests"})
                set_change(section+".required_ids",a["required_ids"],b["required_ids"])
                other(section,a,b,keys|{"required_ids"})
            else:
                other(section,a,b)
    other("policy",old,new,{"thresholds","comparison","execution","sampling","target","cases",
                           "resilience","external_eval","qualification"})
    if not _same(old,new) and not findings:
        add("policy","review","Policy representation changed")
    try:
        sample_budget(new)
    except PolicyError:
        add("policy.preflight", "review", "Candidate fails sample or execution budget preflight")
    old_contract,new_contract=contract_digest(old),contract_digest(new)
    result={"schema_version":1,"mode":"offline_policy_diff","production_evidence":False,
            "status":"BLOCK" if any(r["classification"] in {"weakened","review"} for r in findings) else "PASS",
            "old_policy_sha256":digest(old),"new_policy_sha256":digest(new),
            "old_contract_sha256":old_contract,"new_contract_sha256":new_contract,
            "contract_changed":old_contract!=new_contract,"findings":findings}
    return result


def compare_files(old_path,new_path,expected_old_sha=None):
    old_raw,new_raw=read_bytes(old_path),read_bytes(new_path)
    old_sha,new_sha=hashlib.sha256(old_raw).hexdigest(),hashlib.sha256(new_raw).hexdigest()
    if expected_old_sha is not None and old_sha != expected_old_sha:
        raise PolicyError("Approved policy SHA-256 does not match trusted file pin")
    old,new=load_policy_bytes(old_raw),load_policy_bytes(new_raw)
    report=compare_policies(old,new)
    report.update(old_file_sha256=old_sha,new_file_sha256=new_sha,approved_file_pin_checked=expected_old_sha is not None)
    report["integrity_sha256"]=digest(report)
    return report


def strict_doctor(p, *, capture_baseline=False, baseline=None, baseline_sha=None, baseline_revision=None,
                  revision=None, challenge_suite=None):
    """Opinionated opt-in lint profile, not a release decision or credential probe."""
    issues=[]
    def issue(code,detail):
        issues.append({"code":code,"detail":detail})
    scheduled=sample_budget(p)
    if p.get("policy_mode", "strict") != "strict":
        issue("advisory_policy", "Calibration cannot authorize a release")
    if not any(c["critical"] for c in p["cases"]):
        issue("no_critical_case","Declare at least one critical business test")
    for c in p["cases"]:
        if not (c["assertions"].get("equals") or c["assertions"].get("equals_any")):
            issue("no_exact_assertion","Case "+c["id"]+" lacks an exact assertion")
    required={"max_pass_rate_drop_pp","max_case_drop_pp"}
    for metric in ("p95","p99"):
        if "max_"+metric+"_ms" in p["thresholds"]:
            required.add("max_"+metric+"_increase_pct")
    if "max_cost_per_1k_usd" in p["thresholds"]:
        required.add("max_cost_increase_pct")
    if any("agent_contract" in c for c in p["cases"]):
        from .agent_contract import COMPARISONS
        required.update(COMPARISONS)
    for k in sorted(required-set(p["comparison"])):
        issue("missing_comparison","Configure comparison."+k)
    for k in sorted({"max_http_requests","max_duration_s"}-set(p.get("execution",{}))):
        issue("missing_execution_budget","Configure execution."+k)
    if p["target"]["allow_insecure_http"]:
        issue("insecure_http_enabled","Strict profile forbids non-loopback plaintext HTTP permission")
    qualified=False
    if "qualification" not in p or not challenge_suite:
        issue("missing_pinned_qualification","Pin a reviewed challenge suite and pass --challenge-suite")
    else:
        from .release_qualification import qualify_policy
        try:
            q=qualify_policy(p,challenge_suite)
            qualified=q["status"]=="PASS"
            if not qualified:
                issue("qualification_blocked","Pinned offline policy qualification did not pass")
        except (PolicyError,OSError,ValueError,RecursionError):
            issue("qualification_unverified","Could not verify the pinned qualification suite")
    baseline_verified=False
    if capture_baseline:
        if baseline or baseline_sha or baseline_revision:
            issue("conflicting_baseline_mode","Capture mode must not supply prior baseline arguments")
    else:
        if not (baseline and baseline_sha and baseline_revision and revision):
            issue("missing_baseline_pin","Supply baseline file, trusted SHA-256, prior revision and candidate revision, or explicitly select capture mode")
        elif not re.fullmatch(r"[0-9a-f]{64}",baseline_sha):
            issue("invalid_baseline_pin","Baseline SHA-256 must be lowercase hexadecimal")
        else:
            try:
                identifier(revision,"candidate revision")
                validated_baseline(baseline,p,revision,baseline_sha,baseline_revision)
                baseline_verified=True
            except (PolicyError,OSError,ValueError,RecursionError):
                issue("baseline_unverified","Trusted baseline did not match candidate policy/revisions/pin")
    result={"schema_version":1,"mode":"offline_strict_doctor","production_evidence":False,
            "status":"BLOCK" if issues else "PASS","role":"baseline_plan" if capture_baseline else "candidate_plan",
            "planned_samples":scheduled,"policy_sha256":digest(p),"contract_sha256":contract_digest(p),
            "workload_sha256":workload_digest(p),"pinned_qualification_passed":qualified,
            "baseline_verified":baseline_verified,"issues":issues}
    result["integrity_sha256"]=digest(result)
    return result
