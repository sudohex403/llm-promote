import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from llm_promote.failover_harness import LocalFailoverHarness
from llm_promote.gate import ConfigValidationError, evaluate_promotion


def test_e2e_real_failover_passes_with_independent_evidence():
    harness = LocalFailoverHarness(primary_fail_all=True, simulate_broken_app=False)
    harness.start()
    try:
        cfg = {
            "service_name": "support-bot",
            "environments": {
                "staging": {
                    "endpoint": harness.app_url,
                    "model": "support-app",
                    "failover_verify_mode": "app_failover",
                    "app_failover_endpoint": harness.app_url,
                    "require_fault_observed": True,
                    "require_nonce_echo": True,
                    "drill_evidence_url": harness.ledger_url,
                }
            },
            "slos": {
                "max_p95_ms": 5000,
                "max_cost_per_1k_usd": 5.0,
                "min_pass_rate": 0.9,
                "require_failover_check": True,
                "max_retries": 0,
            },
            "eval_cases": [{"prompt": "return policy", "must_contain": "30"}],
        }
        report = evaluate_promotion(cfg, target_env="staging", mock=False)
        assert report.all_passed is True
    finally:
        harness.stop()


def test_e2e_spoofed_healthy_app_is_blocked():
    harness = LocalFailoverHarness(primary_fail_all=True, simulate_broken_app=True)
    harness.start()
    try:
        cfg = {
            "service_name": "support-bot",
            "environments": {
                "staging": {
                    "endpoint": harness.app_url,
                    "model": "support-app",
                    "failover_verify_mode": "app_failover",
                    "app_failover_endpoint": harness.app_url,
                    "require_fault_observed": True,
                    "require_nonce_echo": True,
                    "drill_evidence_url": harness.ledger_url,
                }
            },
            "slos": {
                "max_p95_ms": 5000,
                "max_cost_per_1k_usd": 5.0,
                "min_pass_rate": 0.9,
                "require_failover_check": True,
                "max_retries": 0,
            },
            "eval_cases": [{"prompt": "return policy", "must_contain": "30"}],
        }
        report = evaluate_promotion(cfg, target_env="staging", mock=False)
        assert report.all_passed is False
        assert any("0 primary failures" in r.detail for r in report.results)
    finally:
        harness.stop()


def test_explicit_disable_independent_evidence_is_rejected():
    cfg = {
        "service_name": "support-bot",
        "environments": {
            "staging": {
                "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
                "model": "support-app",
                "failover_verify_mode": "app_failover",
                "app_failover_endpoint": "http://127.0.0.1:8081/v1/chat/completions",
                "require_independent_evidence": False,
            }
        },
        "slos": {"max_p95_ms": 5000},
        "eval_cases": [{"prompt": "return policy", "must_contain": "30"}],
    }
    with pytest.raises(ConfigValidationError):
        evaluate_promotion(cfg, target_env="staging", mock=False)


@pytest.mark.parametrize("bad_pf,bad_fb", [(True, 1), ("1", 1), (1, False), (1, "1"), (-1, 1), (1, 1.5)])
def test_evidence_ledger_rejects_bool_string_and_non_int_counts(bad_pf, bad_fb):
    class BadLedgerHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"primary_failures": bad_pf, "fallback_requests": bad_fb}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    bad_srv = ThreadingHTTPServer(("127.0.0.1", 0), BadLedgerHandler)
    t = threading.Thread(target=bad_srv.serve_forever, daemon=True)
    t.start()
    bad_ledger_url = f"http://127.0.0.1:{bad_srv.server_address[1]}/evidence"

    harness = LocalFailoverHarness(primary_fail_all=True, simulate_broken_app=False)
    harness.start()
    try:
        cfg = {
            "service_name": "support-bot",
            "environments": {
                "staging": {
                    "endpoint": harness.app_url,
                    "model": "support-app",
                    "failover_verify_mode": "app_failover",
                    "app_failover_endpoint": harness.app_url,
                    "require_fault_observed": True,
                    "require_nonce_echo": True,
                    "drill_evidence_url": bad_ledger_url,
                }
            },
            "slos": {
                "max_p95_ms": 5000,
                "max_cost_per_1k_usd": 5.0,
                "min_pass_rate": 0.9,
                "require_failover_check": True,
                "max_retries": 0,
            },
            "eval_cases": [{"prompt": "return policy", "must_contain": "30"}],
        }
        report = evaluate_promotion(cfg, target_env="staging", mock=False)
        assert report.all_passed is False
        assert any("invalid " in r.detail for r in report.results)
    finally:
        harness.stop()
        bad_srv.shutdown()
        bad_srv.server_close()
