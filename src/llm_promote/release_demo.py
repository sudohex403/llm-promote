"""Reproducible, no-provider-cost synthetic integration benchmark."""
from __future__ import annotations

import contextlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from .release_engine import check_release
from .release_http import NONCE_HEADER, request_bytes
from .release_policy import validate_policy
from .release_proxy import make_proxy


@contextlib.contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def handler_for(callback):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            code, response = callback(body, self.headers.get(NONCE_HEADER, ""))
            raw = json.dumps(response).encode()
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except OSError:
                pass

    return Handler


def run_benchmark():
    healthy = {"answer": "30 days", "billing": {"usd": .0005}}
    state = {"scenario": "healthy"}
    with contextlib.ExitStack() as stack:
        upstream = stack.enter_context(running(ThreadingHTTPServer(
            ("127.0.0.1", 0), handler_for(lambda body, nonce: (200, healthy)))))
        proxy = stack.enter_context(running(make_proxy(upstream, upstream)))

        def app(body, nonce):
            scenario = state["scenario"]
            if nonce:
                if scenario == "spoofed_recovery":
                    return 200, {**healthy, "failover_used": True}
                headers = {"Content-Type": "application/json", NONCE_HEADER: nonce}
                status, raw, _ = request_bytes(proxy + "/primary", "POST", body, headers, 1)
                if status >= 400:
                    status, raw, _ = request_bytes(proxy + "/fallback", "POST", body, headers, 1)
                return status, json.loads(raw)
            if scenario == "quality_regression":
                return 200, {"answer": "unlimited", "billing": {"usd": .0005}}
            if scenario == "latency_spike":
                time.sleep(.4)
            if scenario == "cost_overrun":
                return 200, {"answer": "30 days", "billing": {"usd": .002}}
            if scenario == "relative_cost_regression":
                return 200, {"answer": "30 days", "billing": {"usd": .0006}}
            if scenario == "request_errors":
                return 503, {"error": "provider unavailable"}
            return 200, healthy

        endpoint = stack.enter_context(running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(app))))
        policy = validate_policy({
            "schema_version": 1, "service": "local-synthetic-benchmark", "environment": "local-test",
            "target": {"url": endpoint, "timeout_s": 3, "cost": {"usd_pointer": "/billing/usd"}},
            "sampling": {"runs_per_case": 20, "concurrency": 4, "min_samples": 20},
            "cases": [{"id": "return-policy", "body": {"question": "What is the return window?"},
                       "critical": True, "assertions": {"equals": {"/answer": "30 days"}}}],
            "thresholds": {"min_pass_rate": .95, "max_error_rate": .05, "max_p95_ms": 250,
                           "max_cost_per_1k_usd": 1},
            "comparison": {"max_cost_increase_pct": 10, "max_case_drop_pp": 5},
            "resilience": [{"id": "http-429", "case_id": "return-policy", "fault": "rate_limit",
                            "evidence_url": proxy + "/evidence", "max_latency_ms": 3000}],
        })
        with TemporaryDirectory() as root:
            baseline = check_release(policy, "known-good", capture_baseline=True)
            if baseline["status"] != "PASS":
                raise RuntimeError("Local fixture baseline unexpectedly blocked")
            base = Path(root) / "baseline.json"
            base.write_text(json.dumps(baseline), encoding="utf-8")
            scenarios = {"healthy": "PASS", "quality_regression": "BLOCK",
                         "latency_spike": "BLOCK", "cost_overrun": "BLOCK", "relative_cost_regression": "BLOCK",
                         "request_errors": "BLOCK", "spoofed_recovery": "BLOCK"}
            rows = []
            for scenario, expected in scenarios.items():
                state["scenario"] = scenario
                report = check_release(policy, "candidate-" + scenario, baseline_path=base)
                rows.append({"scenario": scenario, "expected": expected, "actual": report["status"],
                             "matched": expected == report["status"],
                             "failed_gates": [g["name"] for g in report["gates"] if not g["passed"]],
                             "metrics": report["metrics"]})
    return {"type": "local_synthetic_http_benchmark", "production_evidence": False,
            "all_expected": all(r["matched"] for r in rows), "scenarios": rows,
            "limitations": "Synthetic fixtures, fixed responses and one local fault scenario; no real model, production measurements or comparison against a third-party tool."}
