"""Local controlled demo: no model, AWS resources or external network requests."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from http.server import ThreadingHTTPServer

from llm_promote.release_demo import handler_for, running


def main():
    Path("baseline-report").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="v014-local-", dir="baseline-report")).resolve()
    state = {"answer": "free", "status": 200, "code": None}

    def app(_body, _nonce):
        if state["status"] == 200:
            return 200, {"answer": state["answer"], "citation": "shipping"}
        return 503, {"error": {"code": state["code"], "message": "synthetic private error detail",
                               "request_id": "161beaf3-2746-46be-8d90-3ef197b7c911"}}

    results = []
    with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(app))) as url:
        config = {
            "schema_version": 1, "service": "shipping-demo", "environment": "local",
            "target": {"url": url, "error_diagnostics": {
                "code_pointer": "/error/code", "code_map": {"AccessDeniedException": "authorization"},
                "correlation_id_pointer": "/error/request_id"}},
            "sampling": {"runs_per_case": 20, "concurrency": 4, "min_samples": 20},
            "cases": [{"id": "shipping", "critical": True,
                       "body": {"question": "What is the standard shipping charge?"},
                       "assertions": {"equals_any": {"/answer": ["free", "0 USD"]},
                                      "equals": {"/citation": "shipping"}}}],
            "thresholds": {"min_pass_rate": .95, "max_error_rate": .05, "max_p95_ms": 15000},
            "comparison": {"max_pass_rate_drop_pp": 5, "max_case_drop_pp": 10},
            "execution": {"max_http_requests": 20, "max_duration_s": 60},
        }
        policy = root / "policy.json"
        policy.write_text(json.dumps(config, indent=2), encoding="utf-8")
        for scenario, status, answer, code, expected in [
            ("baseline", 200, "free", None, 0),
            ("equivalent", 200, "0 USD", None, 0),
            ("incorrect", 200, "5 USD", None, 1),
            ("reported-auth-failure", 503, None, "AccessDeniedException", 1),
            ("unknown-503", 503, None, "UnmappedError", 1),
        ]:
            state.update(status=status, answer=answer, code=code)
            out = root / scenario
            command = [sys.executable, "-m", "llm_promote.cli", "release-check",
                       "--config", str(policy), "--revision", scenario,
                       "--out", str(out), "--capture-response-field", "/answer",
                       "--capture-response-field", "/citation"]
            command += ["--capture-baseline"] if scenario == "baseline" else [
                "--baseline", str(root / "baseline" / "report.json")]
            run = subprocess.run(command, capture_output=True, text=True, timeout=90)
            if run.returncode != expected or not (out / "report.json").exists():
                print(run.stdout)
                print(run.stderr, file=sys.stderr)
                print(f"Unexpected outcome in {scenario}; see {root}")
                return 2
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            failed = [g["name"] for g in report["gates"] if not g["passed"]]
            diagnostic = report.get("failure_diagnostics_summary", [])
            if status == 503:
                assert diagnostic[0]["observed_category"] == "service_unavailable"
                expected_cat = "authorization" if code == "AccessDeniedException" else "not_reported"
                assert diagnostic[0]["application_reported_category"] == expected_cat
            results.append({"scenario": scenario, "expected_exit": expected, "actual_exit": run.returncode,
                            "quality_pass_rate": report["metrics"]["pass_rate"],
                            "failed_gates": failed, "failures": diagnostic})
            print(f"{scenario}: {report['status']} (exit {run.returncode}, expected {expected})")
            if diagnostic:
                print("  observed:", diagnostic[0]["observed_category"],
                      "| application-reported:", diagnostic[0]["application_reported_category"])
    (root / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("DEMO EXPECTATIONS MET — synthetic loopback application, not cloud or production evidence.")
    print("Reports:", root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
