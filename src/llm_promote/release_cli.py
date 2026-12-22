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
    x = sub.add_parser("release-check", help="Evaluate a candidate using the new strict release contract")
    x.add_argument("--config", default="release-slo.yaml")
    x.add_argument("--revision", default=os.environ.get("GITHUB_SHA", ""))
    x.add_argument("--baseline")
    x.add_argument("--baseline-sha256")
    x.add_argument("--baseline-revision")
    x.add_argument("--capture-baseline", action="store_true")
    x.add_argument("--eval-report")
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


NEW_COMMANDS = {"release-init", "doctor", "release-check", "release-evidence", "fault-proxy", "release-benchmark", "qualify"}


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
    # Report only safe identifiers and generated details, not server response bodies.
    for g in report["gates"]:
        detail = g["detail"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {g['name']} | {'PASS' if g['passed'] else 'BLOCK'} | {detail} |")
    if report.get("failure_diagnostics_summary"):
        lines.extend(["", "## Failed application HTTP attempts (diagnostic only)",
                      "Includes failed retries, even when the final sample succeeded. Reported categories are application claims, not verified root causes.",
                      "", "| Scope | Observed | Application-reported | Attempts |", "| --- | --- | --- | ---: |"])
        for row in report["failure_diagnostics_summary"]:
            lines.append(f"| {row['scope']} | {row['observed_category']} | "
                         f"{row['application_reported_category']} | {row['failed_attempts']} |")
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
        policy = load_policy(args.config)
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
            out = Path(args.out)
            if any((out / fname).exists() for fname in ("report.json", "report.md", "response-evidence.json", "response-evidence.md")):
                raise PolicyError("Output report already exists; choose a fresh directory")
            result = check_release(policy, args.revision, baseline_path=args.baseline,
                                   baseline_sha=args.baseline_sha256, baseline_revision=args.baseline_revision,
                                   capture_baseline=args.capture_baseline,
                                   external=read_json(args.eval_report) if args.eval_report else None,
                                   challenge_suite=args.challenge_suite, capture_response_fields=args.capture_response_field)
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
