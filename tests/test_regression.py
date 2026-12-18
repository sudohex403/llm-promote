import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from llm_promote.gate import ConfigValidationError, evaluate_promotion, validate_config
from llm_promote.init_cmd import STARTER_SLO_YAML, run_init


def _make_json_server(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_generated_starter_yaml_parses_and_evaluates():
    parsed = yaml.safe_load(STARTER_SLO_YAML)
    assert parsed["eval_cases"][0]["regex_match"] == r"\b30\b"
    validate_config(parsed, "staging")

    report = evaluate_promotion(parsed, target_env="staging", mock=True, runs_per_case=2)
    assert report.all_passed is True
    assert report.metrics["pass_rate"] == 1.0


def test_rejects_empty_assertion_failed_baseline_nan_and_bool_reg():
    empty_assert_cfg = {
        "service_name": "support-bot",
        "environments": {"prod": {"endpoint": "http://127.0.0.1:8080/v1/chat/completions", "model": "gpt-4o-mini"}},
        "slos": {"max_p95_ms": 5000},
        "eval_cases": [{"prompt": "hi", "must_contain": ""}],
    }
    with pytest.raises(ConfigValidationError):
        evaluate_promotion(empty_assert_cfg, target_env="prod", mock=True)

    bool_reg_cfg = {
        "service_name": "support-bot",
        "environments": {"prod": {"endpoint": "http://127.0.0.1:8080/v1/chat/completions", "model": "gpt-4o-mini"}},
        "slos": {"max_p95_ms": 5000, "max_p95_regression_pct": True},
        "eval_cases": [{"prompt": "hi", "must_contain": "ok"}],
    }
    with pytest.raises(ConfigValidationError):
        evaluate_promotion(
            bool_reg_cfg,
            target_env="prod",
            mock=True,
            baseline={"service_name": "support-bot", "target_env": "prod", "all_passed": True, "metrics": {"p95_ms": 100.0}},
        )


def test_redirect_strips_authorization_header(monkeypatch):
    seen = {"target_auth": "NOT_CALLED"}

    class TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen["target_auth"] = self.headers.get("Authorization")
            body = json.dumps(
                {
                    "choices": [{"message": {"content": "30 days"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            return

    target_srv = _make_json_server(TargetHandler)

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target_srv.server_address[1]}/redirected")
            self.end_headers()

        def log_message(self, format, *args):  # noqa: A002
            return

    redir_srv = _make_json_server(RedirectHandler)
    monkeypatch.setenv("PRIMARY_SECRET", "top-secret-token")
    try:
        cfg = {
            "service_name": "redirect-bot",
            "environments": {
                "staging": {
                    "endpoint": f"http://127.0.0.1:{redir_srv.server_address[1]}/v1/chat/completions",
                    "model": "m1",
                    "api_key_env": "PRIMARY_SECRET",
                }
            },
            "slos": {"max_p95_ms": 5000, "max_cost_per_1k_usd": 5.0, "min_pass_rate": 0.9, "require_failover_check": False},
            "eval_cases": [{"prompt": "return", "must_contain": "30"}],
        }
        report = evaluate_promotion(cfg, target_env="staging", mock=False)
        assert report.all_passed is True
        assert seen["target_auth"] is None
    finally:
        redir_srv.shutdown()
        redir_srv.server_close()
        target_srv.shutdown()
        target_srv.server_close()


def test_run_init_creates_files_and_valid_yaml(tmp_path: Path):
    cfg_file = tmp_path / "ai-slo.yaml"
    wf_file = tmp_path / ".github" / "workflows" / "promote-gate.yml"
    created = run_init(cfg_file, wf_file, force=False)
    assert len(created) == 3
    assert cfg_file.exists()
    assert wf_file.exists()
    assert (tmp_path / ".github" / "workflows" / "mock-demo.yml").exists()

    loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    validate_config(loaded, "staging")
    report = evaluate_promotion(loaded, target_env="staging", mock=True, runs_per_case=2)
    assert report.all_passed is True
