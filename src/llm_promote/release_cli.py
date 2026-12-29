"""CLI extensions. All legacy commands continue using the existing parser/engine."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .release_engine import check_release
from .release_evidence import import_junit
from .release_policy import PolicyError, load_policy, preflight, read_json, workload_digest

STARTER = """schema_version: 1
service: my-ai-service
environment: staging
target:
  url: http://127.0.0.1:8080/v1/chat/completions
  method: POST
  # Uncomment and set the environment variable to the full header value.
  # headers_env:
  #   Authorization: AI_AUTHORIZATION
  timeout_s: 15
  max_retries: 0
sampling:
  runs_per_case: 20
  concurrency: 4
  min_samples: 20
cases:
  - id: return-policy
    body:
      model: your-model
      messages:
        - role: user
          content: What is the return policy?
    critical: true
    assertions:
      contains:
        /choices/0/message/content: '30'
thresholds:
  min_pass_rate: 0.95
  max_error_rate: 0.05
  max_p95_ms: 2500
comparison:
  max_p95_increase_pct: 20
  max_pass_rate_drop_pp: 5
  max_case_drop_pp: 5
"""


def add_commands(sub):
    x = sub.add_parser("release-init", help="Write a new versioned release policy")
    x.add_argument("--config", default="release-slo.yaml")
    x = sub.add_parser("doctor", help="Validate the release policy, sample budget and credential environment (no HTTP unless --probe)")
    x.add_argument("--config", default="release-slo.yaml")
    x.add_argument("--probe", action="store_true", help="Explicitly send the first test request (may incur cost or side effects)")
    x.add_argument("--strict", action="store_true", help="Offline strict policy lint, pinned qualification and baseline verification")
    x.add_argument("--challenge-suite", help="Reviewed, pinned offline challenge suite for strict mode")
    x.add_argument("--baseline")
    x.add_argument("--baseline-sha256")
    x.add_argument("--baseline-revision")
    x.add_argument("--revision", help="Actual candidate revision for strict baseline validation")
    x.add_argument("--capture-baseline", action="store_true", help="Strict initial baseline plan, not candidate approval")
    x.add_argument("--out", help="Optional strict doctor JSON report")
    x = sub.add_parser("policy-diff", help="Compare approved and candidate policies offline; block weakened or ambiguous changes")
    x.add_argument("--old", required=True, help="Trusted approved policy file")
    x.add_argument("--new", required=True, help="Candidate policy file")
    x.add_argument("--old-sha256", help="Trusted SHA-256 pin of the approved policy file bytes")
    x.add_argument("--out", help="Optional JSON report")
    x = sub.add_parser("qualify-mutations", help="Supplement pinned manual qualification with bounded offline generated mutations")
    x.add_argument("--config", default="release-slo.yaml")
    x.add_argument("--suite", required=True)
    x.add_argument("--out", required=True)
    x = sub.add_parser("deployment-manifest", help="Fingerprint declared release components locally (not an attestation)")
    x.add_argument("--revision", required=True)
    x.add_argument("--component", action="append", default=[], metavar="COMPONENT=FILE")
    x.add_argument("--component-digest", action="append", default=[], metavar="COMPONENT=SHA256")
    x.add_argument("--out", required=True)
    x = sub.add_parser("promotion-intent", help="Create protected deployment intent from approved policy, baseline pin and manifest")
    x.add_argument("--config", required=True)
    x.add_argument("--deployment-manifest", required=True)
    x.add_argument("--baseline-sha256", required=True)
    x.add_argument("--destination", required=True)
    x.add_argument("--deployment-id", required=True)
    x.add_argument("--out", required=True)
    x = sub.add_parser("promotion-issue", help="Authenticate a fresh passing candidate report against trusted deployment intent")
    x.add_argument("--report", required=True)
    x.add_argument("--report-sha256", required=True, help="Trusted report SHA-256 supplied by a protected release runner")
    x.add_argument("--intent", required=True)
    x.add_argument("--key-env", default="LLM_PROMOTE_RECEIPT_KEY")
    staged = x.add_mutually_exclusive_group(required=True)
    staged.add_argument("--staged-artifact-file", help="Hash the actual tested staging artifact file")
    staged.add_argument("--staged-artifact-digest", help="Trusted immutable digest observed on the tested staging deployment")
    x.add_argument("--ttl-seconds", type=int, default=900)
    x.add_argument("--out", required=True)
    x = sub.add_parser("promotion-verify", help="Verify a short-lived receipt immediately before deployment (no deployment action)")
    x.add_argument("--receipt", required=True)
    x.add_argument("--intent", required=True)
    x.add_argument("--deployment-manifest", required=True)
    group = x.add_mutually_exclusive_group(required=True)
    group.add_argument("--artifact-file", help="Hash actual deployment file locally")
    group.add_argument("--artifact-digest", help="Immutable digest of the artifact to be deployed, obtained from trusted deployment tooling")
    x.add_argument("--key-env", default="LLM_PROMOTE_RECEIPT_KEY")
    x = sub.add_parser("release-check", help="Evaluate a candidate using the new strict release contract")
    x.add_argument("--config", default="release-slo.yaml")
    x.add_argument("--revision", default=os.environ.get("GITHUB_SHA", ""))
    x.add_argument("--baseline")
    x.add_argument("--baseline-sha256")
    x.add_argument("--baseline-revision")
    x.add_argument("--capture-baseline", action="store_true")
    x.add_argument("--advisory", action="store_true", help="Calibration only, always exits nonzero")
    x.add_argument("--eval-report")
    x.add_argument("--deployment-manifest", help="Optional caller-declared component fingerprints for this revision")
    x.add_argument("--challenge-suite", help="Pinned offline negative-control suite; qualification precedes live requests")
    x.add_argument("--capture-response-field", action="append", default=[], metavar="POINTER",
                   help="Opt in to private diagnostic evidence for up to four explicit scalar JSON fields; repeat flag for each. Not for sensitive workloads.")
    x.add_argument("--out", default="release-report")
    x = sub.add_parser("qualify", help="Test your release policy against explicit good/bad fixtures without network access")
    x.add_argument("--config", default="release-slo.yaml")
    x.add_argument("--suite", required=True)
    x.add_argument("--out", default="qualification-report.json")
    x = sub.add_parser("release-evidence", help="Bind an existing JUnit XML result to this revision and workload")
    x.add_argument("--config", default="release-slo.yaml")
    x.add_argument("--revision", default=os.environ.get("GITHUB_SHA", ""))
    x.add_argument("--junit", required=True)
    x.add_argument("--out", required=True)
    x = sub.add_parser("fault-proxy", help="Start an opt-in local staging fault proxy and drill ledger")
    x.add_argument("--primary-url", required=True)
    x.add_argument("--fallback-url", required=True)
    x.add_argument("--fault", choices=["rate_limit", "unavailable", "delay", "timeout"], default="rate_limit")
    x.add_argument("--delay-ms", type=int, default=1000)
    x.add_argument("--port", type=int, default=8089)
    x.add_argument("--primary-key-env")
    x.add_argument("--fallback-key-env")
    x.add_argument("--evidence-token-env")
    x.add_argument("--allow-insecure-http", action="store_true")
    x = sub.add_parser("release-benchmark", help="Exercise healthy and deliberately broken local HTTP fixtures")
    x.add_argument("--out", default="synthetic-benchmark.json")


NEW_COMMANDS = {"release-init", "doctor", "release-check", "release-evidence", "fault-proxy", "release-benchmark", "qualify", "qualify-mutations", "policy-diff", "deployment-manifest", "promotion-intent", "promotion-issue", "promotion-verify"}


def write_new(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        f.write(data)


def to_markdown(report):
    m = report["metrics"]
    lines = [f"# Release check: {report['service']} / {report['environment']}",
             f"Revision: {report['revision']}",
             f"Verdict: **{report['status']}** — {report['role']} (live HTTP)",
             "", "Baseline capture is not candidate approval." if report["role"] == "baseline" else "",
             f"Samples: {m['samples']}; quality passing: {m['passed']}; errors: {m['errors']}; cost coverage: {m['cost_samples']}/{m['samples']}",
             "", "| Gate | Verdict | Detail |", "| --- | --- | --- |"]
    if "qualification" in report:
        q = report["qualification"]
        lines.insert(4, f"Offline policy qualification: {q['status']} ({len(q['covered_gates'])}/{len(q['required_gates'])} required gates covered)")
    if "execution_budget" in report:
        e = report["execution_budget"]
        lines.insert(4, f"Execution budget: at most {e['planned_max_http_requests']} gate-originated HTTP requests; limits: {e['limits']}")
    if "diagnostics" in report:
        diag = report["diagnostics"]
        usage = diag["usage_coverage"]
        lines.insert(4, f"Baseline {report['baseline_status']} / {report['comparison_mode']}. "
                     f"HTTP attempts with costs {usage['measured_attempts']}/{usage['http_attempts']}. "
                     f"Response formats {diag['parse_counts']}")
        if report["status"] == "ADVISORY":
            lines.insert(4, f"Calibration only. Evaluated gates {report['evaluated_gates_status']}. No promotion.")
        if (report["baseline_status"] in ("missing", "rejected") or
                usage["measured_attempts"] < usage["http_attempts"]):
            lines.insert(4, "Check baseline eligibility and cost coverage. Missing cost is unknown.")
    # Report only safe identifiers and generated details, not server response bodies.
    for g in report["gates"]:
        detail = g["detail"].replace("|", "\\|").replace("\n", " ")
        if "reason_code" in g:
            detail += " (" + g["reason_code"] + ")"
        lines.append(f"| {g['name']} | {'PASS' if g['passed'] else 'BLOCK'} | {detail} |")
    if "diagnostics" in report:
        lines.extend(["", "## Case diagnostics", "",
                      "| Case | Assertions passed | Formats by HTTP attempt | Attempts with cost |",
                      "| --- | ---: | --- | ---: |"])
        for case, data in sorted(report["diagnostics"]["cases"].items()):
            cov = data["usage_coverage"]
            formats = ", ".join(f"{name} {n}" for name, n in sorted(data["parse_counts"].items()))
            lines.append(f"| {case} | {data['assertion_counts'].get('passed', 0)} | {formats} | "
                         f"{cov['measured_attempts']}/{cov['http_attempts']} |")
    if report.get("failure_diagnostics_summary"):
        lines.extend(["", "## Failed application HTTP attempts (diagnostic only)",
                      "Includes failed retries, even when the final sample succeeded. Reported categories are application claims, not verified root causes.",
                      "", "| Scope | Observed | Application-reported | Attempts |", "| --- | --- | --- | ---: |"])
        for row in report["failure_diagnostics_summary"]:
            lines.append(f"| {row['scope']} | {row['observed_category']} | "
                         f"{row['application_reported_category']} | {row['failed_attempts']} |")
    if "agent_metrics" in report:
        a = report["agent_metrics"]
        lines.extend(["", "## Agent contract evidence (application-reported)",
                      "Not independent tracing or runtime authorization. Missing or incomplete evidence blocks configured checks.",
                      f"Coverage: {a['measured_samples']}/{a['samples']} configured samples.",
                      "", "| Metric | Total |", "| --- | ---: |"])
        for k in ("tool_calls", "model_calls", "total_tokens"):
            value = a[k] if a[k] is not None else "unavailable"
            lines.append(f"| {k} | {value} |")
        from collections import Counter
        violations = Counter(v for sample in report["samples"]
                             for v in sample.get("agent_evidence", {}).get("violations", []))
        if violations:
            lines.extend(["", "| Violation | Samples |", "| --- | ---: |"])
            for key,count in sorted(violations.items()):
                lines.append(f"| {key} | {count} |")
    if "deployment_manifest" in report:
        lines.extend(["", "## Declared deployment fingerprints (not verified deployment identity)",
                      "Manifest SHA-256: " + report["deployment_manifest"]["manifest_sha256"]])
        for key,value in sorted(report["deployment_manifest"]["components"].items()):
            lines.append(f"- {key}: `{value}`")
    if "deployment_changes" in report:
        change = report["deployment_changes"]
        lines.extend(["", "Declared component comparison: " + change["status"]])
        if change["components"]:
            lines.extend(["", "| Component | Status |", "| --- | --- |"])
            for row in change["components"]:
                lines.append(f"| {row['component']} | {row['status']} |")
        lines.append("Fingerprints are supplied by the caller; a change does not establish regression causality.")
    return "\n".join(lines) + "\n"


def run_command(args):
    try:
        if args.command == "release-init":
            write_new(args.config, STARTER)
            print(f"Created {args.config}; configure live endpoint and test cases before use.")
            return 0
        if args.command == "fault-proxy":
            from .release_proxy import serve_proxy
            serve_proxy(args)
            return 0
        if args.command == "release-benchmark":
            from .release_demo import run_benchmark
            if Path(args.out).exists():
                raise PolicyError("Benchmark output already exists")
            result = run_benchmark()
            write_new(args.out, json.dumps(result, indent=2, allow_nan=False) + "\n")
            for row in result["scenarios"]:
                print(f"{row['scenario']}: {row['actual']} (expected {row['expected']})")
            return 0 if result["all_expected"] else 1
        if args.command == "policy-diff":
            from .policy_guard import compare_files
            result=compare_files(args.old,args.new,args.old_sha256)
            if args.out:
                write_new(args.out,json.dumps(result,indent=2,allow_nan=False)+"\n")
            print(f"POLICY DIFF: {result['status']} — offline, not release approval")
            print("Contract changed:", "yes; reviewed baseline recapture required" if result["contract_changed"] else "no")
            for row in result["findings"]:
                detail=row["detail"]
                if "old" in row and "new" in row:
                    detail+=f" ({row['old']} -> {row['new']})"
                print(f"{row['classification'].upper()}: {row['path']}: {detail}")
            return 0 if result["status"]=="PASS" else 1
        if args.command == "deployment-manifest":
            from .deployment_manifest import create_manifest
            manifest = create_manifest(args.revision, args.component, args.component_digest)
            write_new(args.out, json.dumps(manifest, indent=2, allow_nan=False) + "\n")
            print("Saved caller-declared release fingerprints (not independent attestation):", args.out)
            return 0
        if args.command in {"promotion-intent", "promotion-issue", "promotion-verify"}:
            from .promotion import (PromotionBlocked, artifact_sha, issue_receipt, make_intent,
                                    read_metadata, secret_from_env, verify_receipt)
            try:
                if args.command == "promotion-intent":
                    result = make_intent(load_policy(args.config), read_metadata(args.deployment_manifest),
                                         destination=args.destination, deployment_id=args.deployment_id,
                                         baseline_sha=args.baseline_sha256)
                    write_new(args.out, json.dumps(result, indent=2, allow_nan=False) + "\n")
                    print("Created deployment intent (not release approval):", args.out)
                elif args.command == "promotion-issue":
                    result = issue_receipt(args.report, args.report_sha256, read_metadata(args.intent),
                                           secret_from_env(args.key_env),
                                           staged_artifact_sha=artifact_sha(args.staged_artifact_file, args.staged_artifact_digest),
                                           ttl=args.ttl_seconds)
                    write_new(args.out, json.dumps(result, indent=2, allow_nan=False) + "\n")
                    print("Created authenticated promotion receipt:", args.out)
                else:
                    result = verify_receipt(read_metadata(args.receipt), read_metadata(args.intent),
                                            read_metadata(args.deployment_manifest),
                                            artifact_sha(args.artifact_file, args.artifact_digest),
                                            secret_from_env(args.key_env))
                    print(json.dumps(result, indent=2, allow_nan=False))
                return 0
            except PromotionBlocked as exc:
                print(f"Promotion BLOCK: {exc}", file=sys.stderr)
                return 1
        policy = load_policy(args.config)
        if args.command == "qualify-mutations":
            from .policy_mutations import qualify_mutations
            result=qualify_mutations(policy,args.suite)
            write_new(args.out,json.dumps(result,indent=2,allow_nan=False)+"\n")
            print(f"OFFLINE GENERATED MUTATIONS: {result['status']} — supplemental, not production evidence")
            print("Caught:",f"{result['caught_count']}/{result['generated_count']}")
            for row in result["mutations"]:
                print(f"{row['id']} {row['mutation']}: {'CAUGHT' if row['caught'] else 'MISSED'}")
            return 0 if result["status"]=="PASS" else 1
        if args.command == "qualify":
            from .release_qualification import qualify_policy
            q = qualify_policy(policy, args.suite)
            write_new(args.out, json.dumps(q, indent=2, allow_nan=False) + "\n")
            print(f"OFFLINE POLICY QUALIFICATION: {q['status']} — not production evidence")
            print("Suite SHA-256:", q["suite_sha256"])
            print(f"Covered required gates: {len(q['covered_gates'])}/{len(q['required_gates'])}")
            for row in q["challenges"]:
                print(f"{row['id']}: {'CAUGHT' if row['caught'] else 'MISSED'}")
            if q["unqualified_gates"]:
                print("Unqualified gates:", ", ".join(q["unqualified_gates"]))
            if q["unqualified_critical_cases"]:
                print("Unqualified critical cases:", ", ".join(q["unqualified_critical_cases"]))
            return 0 if q["status"] == "PASS" else 1
        if args.command == "doctor":
            if args.strict:
                if args.probe:
                    raise PolicyError("Strict doctor is offline; --probe is not permitted")
                from .policy_guard import strict_doctor
                result=strict_doctor(policy,capture_baseline=args.capture_baseline,
                                     baseline=args.baseline,baseline_sha=args.baseline_sha256,
                                     baseline_revision=args.baseline_revision,revision=args.revision,
                                     challenge_suite=args.challenge_suite)
                if args.out:
                    write_new(args.out,json.dumps(result,indent=2,allow_nan=False)+"\n")
                print(f"STRICT DOCTOR: {result['status']} — offline lint, not release approval")
                print("Pinned qualification:", "PASS" if result["pinned_qualification_passed"] else "UNVERIFIED")
                print("Baseline:", "VERIFIED" if result["baseline_verified"] else "NOT VERIFIED / CAPTURE PLAN")
                for issue in result["issues"]:
                    print(f"{issue['code']}: {issue['detail']}")
                return 0 if result["status"]=="PASS" else 1
            if any((args.challenge_suite,args.baseline,args.baseline_sha256,args.baseline_revision,args.revision,args.capture_baseline,args.out)):
                raise PolicyError("Baseline, challenge suite and output options require doctor --strict")
            count = preflight(policy)
            print(f"Policy valid; {count} scheduled normal samples, {len(policy['resilience'])} fault drills; no network calls.")
            if "execution" in policy:
                from .release_policy import planned_http_requests
                print(f"Planned maximum gate-originated HTTP requests: {planned_http_requests(policy)}; limits: {policy['execution']}")
            print("Workload SHA-256:", workload_digest(policy))
            if args.probe:
                from .release_http import run_sample
                sample = run_sample(policy["target"], policy["cases"][0], 0, no_retries=True)
                print(f"Explicit connectivity/response smoke probe: {'PASS' if sample['passed'] else 'BLOCK'}; "
                      f"HTTP status {sample['status_code']}; not a release decision")
                return 0 if sample["passed"] else 1
            return 0
        if args.command == "release-evidence":
            if "external_eval" not in policy:
                raise PolicyError("Policy must configure external_eval")
            obj = import_junit(args.junit, policy, args.revision)
            write_new(args.out, json.dumps(obj, indent=2, allow_nan=False) + "\n")
            print(f"Bound {len(obj['tests'])} caller-provided test results; not an independent attestation.")
            return 0
        if args.command == "release-check":
            if args.advisory:
                policy["policy_mode"] = "advisory-calibration"
            out = Path(args.out)
            if any((out / fname).exists() for fname in ("report.json", "report.md", "response-evidence.json", "response-evidence.md")):
                raise PolicyError("Output report already exists; choose a fresh directory")
            result = check_release(policy, args.revision, baseline_path=args.baseline,
                                   baseline_sha=args.baseline_sha256, baseline_revision=args.baseline_revision,
                                   capture_baseline=args.capture_baseline,
                                   external=read_json(args.eval_report) if args.eval_report else None,
                                   challenge_suite=args.challenge_suite, capture_response_fields=args.capture_response_field,
                                   deployment_manifest=read_json(args.deployment_manifest) if args.deployment_manifest else None)
            from .response_capture import evidence_markdown, split_evidence, write_private
            evidence = split_evidence(result)
            if evidence is not None:
                write_private(out / "response-evidence.json", json.dumps(evidence, indent=2, allow_nan=False) + "\n")
                write_private(out / "response-evidence.md", evidence_markdown(evidence))
                print("Private response evidence saved separately; do not publish those files.")
            md = to_markdown(result)
            write_new(out / "report.json", json.dumps(result, indent=2, allow_nan=False) + "\n")
            write_new(out / "report.md", md)
            print(md, end="")
            return 0 if result["status"] == "PASS" else 1
    except (PolicyError, OSError, RuntimeError) as exc:
        print(f"Release check error: {exc}", file=sys.stderr)
        return 2
    return 2
