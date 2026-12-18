import contextlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from llm_promote.release_engine import check_release
from llm_promote.release_policy import (PolicyError, planned_http_requests, preflight,
                                        validate_policy, workload_digest)


@contextlib.contextmanager
def server(delay=0, status=200):
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(1)
            if delay:
                time.sleep(delay)
            body = b'{"answer":"30 days"}'
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}", seen
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)


def policy(url, execution=None, retries=0, drills=None):
    p = {"schema_version": 1, "service": "budget-demo", "environment": "local",
         "target": {"url": url, "timeout_s": 15, "max_retries": retries},
         "sampling": {"runs_per_case": 20, "concurrency": 4},
         "cases": [{"id": "returns", "body": {"q": "return policy"},
                    "assertions": {"equals": {"/answer": "30 days"}}}],
         "thresholds": {"min_pass_rate": .95, "max_error_rate": .05, "max_p95_ms": 5000}}
    if execution is not None:
        p["execution"] = execution
    if drills is not None:
        p["resilience"] = drills
    return validate_policy(p)


class ExecutionBudgetTests(unittest.TestCase):
    def test_budget_refuses_before_network_including_retries_and_drills(self):
        with server() as (url, seen):
            drill = {"id": "rate", "case_id": "returns", "fault": "rate_limit",
                     "evidence_url": url + "/evidence", "max_latency_ms": 5000}
            p = policy(url, {"max_http_requests": 41}, retries=1, drills=[drill])
            self.assertEqual(planned_http_requests(p), 42)
            with self.assertRaisesRegex(PolicyError, "before network"):
                check_release(p, "bounded")
            self.assertEqual(seen, [])

    def test_exact_budget_allows_normal_samples(self):
        with server() as (url, seen):
            p = policy(url, {"max_http_requests": 20})
            self.assertEqual(preflight(p), 20)
            result = check_release(p, "bounded")
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(len(seen), 20)
            self.assertEqual(result["execution_budget"]["planned_max_http_requests"], 20)

    def test_retry_worst_case_request_count(self):
        with server(status=503) as (url, seen):
            p = policy(url, {"max_http_requests": 40}, retries=1)
            result = check_release(p, "bounded")
            self.assertEqual(result["status"], "BLOCK")
            self.assertEqual(len(seen), 40)

    def test_successful_isolated_worker(self):
        with server() as (url, seen):
            p = policy(url, {"max_http_requests": 20, "max_duration_s": 10})
            result = check_release(p, "bounded")
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(len(seen), 20)
            self.assertEqual(result["execution_budget"]["limits"]["max_duration_s"], 10)

    def test_deadline_refuses_report_and_stops_checker(self):
        with server(delay=3) as (url, seen), tempfile.TemporaryDirectory() as d:
            p = policy(url, {"max_http_requests": 20, "max_duration_s": 1})
            path = Path(d) / "policy.json"
            path.write_text(json.dumps(p), encoding="utf-8")
            out = Path(d) / "result"
            result = subprocess.run([sys.executable, "-m", "llm_promote.cli", "release-check",
                                     "--config", str(path), "--revision", "bounded", "--out", str(out)],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 2)
            self.assertIn("Execution deadline exceeded", result.stderr)
            self.assertFalse((out / "report.json").exists())
            self.assertFalse((out / "report.md").exists())
            self.assertLessEqual(len(seen), 20)

    def test_validation_and_optional_contract_binding(self):
        url = "http://127.0.0.1:8080"
        for limits in ({}, {"max_http_requests": True}, {"max_duration_s": 0}, {"unknown": 10}):
            with self.subTest(limits=limits), self.assertRaises(PolicyError):
                policy(url, limits)
        self.assertNotEqual(workload_digest(policy(url)), workload_digest(policy(url, {"max_http_requests": 20})))

    def test_isolated_worker_preserves_error_message(self):
        with server() as (url, seen):
            p = policy(url, {"max_duration_s": 5})
            with self.assertRaisesRegex(PolicyError, "revision"):
                check_release(p, "")
            self.assertEqual(seen, [])
