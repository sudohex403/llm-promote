"""Network-free regression checks, plus one CLI exercise against a loopback fixture."""
import copy
import json
import subprocess
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from llm_promote.policy_guard import compare_policies
from llm_promote.policy_mutations import qualify_mutations
from llm_promote.promotion import make_intent
from llm_promote.release_cli import to_markdown
from llm_promote.release_demo import handler_for, running
from llm_promote.release_engine import (absolute_gates, check_release, contract_digest,
                                        policy_metrics, validated_baseline)
from llm_promote.release_http import run_sample
from llm_promote.release_policy import PolicyError, digest, load_policy, validate_policy, sample_budget
from llm_promote.release_qualification import qualify_policy
from llm_promote.response_contract import allowed_shape, evaluate

EX = Path(__file__).resolve().parents[1] / "examples" / "v019"
GOOD = {"answer": "12 months", "citation": "warranty", "usage": {"input": 40, "output": 6}}


def config():
    p = load_policy(EX / "policy.yaml")
    del p["qualification"], p["execution"]
    p["target"]["max_retries"] = 0
    return p


def reply(value, code=200):
    return (code, value if isinstance(value, bytes) else json.dumps(value).encode(), "application/json")


def call(p, *rows):
    with patch("llm_promote.release_http.request_bytes", side_effect=rows):
        return run_sample(p["target"], p["cases"][0], 0)


def fence(value):
    return b"```json\n" + json.dumps(value).encode() + b"\n```"


def test_fences_are_opt_in():
    p = config()
    strict = call(p, reply(fence(GOOD)))
    assert strict["parse_status"] == "fenced_json" and strict["error"]
    assert strict["assertion_status"] == "not_evaluated" and strict["cost_usd"] > 0
    new = copy.deepcopy(p)
    new["cases"][0]["response_contract"]["allow_fenced_json"] = True
    assert compare_policies(p, new)["status"] == "BLOCK"
    assert contract_digest(new) != contract_digest(p)
    assert call(new, reply(fence(GOOD)))["passed"]
    wrong = call(new, reply(fence(dict(GOOD, answer="13 months"))))
    assert not wrong["passed"] and not wrong["error"] and wrong["assertion_status"] == "failed"


@pytest.mark.parametrize("raw", [b'{"v":1,"v":2}', b'{"v":1e999}', b'{"v":NaN}',
                                  fence(GOOD)[:-3], b"prefix" + fence(GOOD), fence(GOOD) + b"x",
                                  fence(GOOD) * 2, fence([]), b"\xff", b'{"a": '])
def test_malformed_and_ambiguous_replies(raw):
    p = config()
    p["cases"][0]["response_contract"]["allow_fenced_json"] = True
    row = call(p, reply(raw))
    assert row["parse_status"] == "decode_error" and row["error"]
    assert row["cost_usd"] is None


def test_normalization_scope_and_types():
    case = config()["cases"][0]
    assert not evaluate(dict(GOOD, answer=" 12 MONTHS. "), case)
    assert evaluate(dict(GOOD, citation=" WARRANTY "), case)
    for value in (1, True, None, "12 months of parts only", "12 months!"):
        assert evaluate(dict(GOOD, answer=value), case)


@pytest.mark.parametrize("bad", [
    {"allowed_fields": ["/answer", "/answer"]},
    {"allowed_fields": ["/answer", "/citation", "/a", "/a/b"]},
    {"allowed_fields": ["/answer", "/citation", "/*"]},
    {"allowed_fields": ["/answer"]}, {"allow_fenced_json": 1},
    {"normalize": {"/missing": ["trim"]}}, {"normalize": {"/answer": ["fuzzy"]}},
    {"reject_unexpected_fields": False}, {"normalize": {"/answer": []}}])
def test_invalid_contracts(bad):
    p = config()
    p["cases"][0]["response_contract"] = bad
    with pytest.raises(PolicyError):
        validate_policy(p)


def test_nested_shape_and_pointer_escapes():
    paths = ["/a~1b/0/~0", "/second"]
    assert allowed_shape({"a/b": [{"~": True}]}, paths)
    for obj in ({"a/b": [{"~": True, "other": "hidden"}]}, {"a/b": []},
                {"second": {"anything": "hidden"}}, {"second": []}, {"a": 2}, {}):
        assert not allowed_shape(obj, paths)


def test_shape_blocks_even_when_quality_would_pass():
    p = config()
    p["cases"][0]["critical"] = False
    extra = call(p, reply(dict(GOOD, unasserted_claim="secret-content")))
    assert extra["assertion_status"] == "passed" and extra["response_shape"] == "failed"
    assert "secret-content" not in str(extra)
    gates = absolute_gates(p, [extra] + [call(p, reply(GOOD))] * 19)
    assert {g["name"] for g in gates if not g["passed"]} == {"response_contract"}


def test_cost_on_error_and_redaction():
    p = config()
    p["target"]["headers_env"] = {"Authorization": "LLMP_TEST_TOKEN"}
    payload = dict(GOOD, error="invalid_model_json", trace="sensitive_trace_value",
                   message="/private/user/secret abc123", prompt="not-for-reports")
    with patch.dict("os.environ", LLMP_TEST_TOKEN="authorization-value"), patch(
            "llm_promote.release_http.request_bytes", return_value=reply(payload, 502)):
        report = check_release(p, "r1", capture_baseline=True)
    row = report["samples"][0]
    assert row["cost_usd"] == pytest.approx(.000052)
    assert row["attempt_usage"][0]["input_tokens"] == 40
    assert row["failure_diagnostics"][0]["application_reported_category"] == "adapter_decode_error"
    assert report["baseline_status"] == "rejected"
    assert report["status"] == "BLOCK"
    assert next(g for g in report["gates"] if g["name"] == "inference_cost")["passed"]
    for secret in [payload["message"], payload["trace"], payload["prompt"], "authorization-value"]:
        assert secret not in json.dumps(report) + to_markdown(report)


def test_retry_sums_revalidate(tmp_path):
    p = config()
    p["thresholds"].pop("max_p95_to_p50_ratio")
    p["target"]["max_retries"] = 1
    with patch("llm_promote.release_http.request_bytes", side_effect=[reply(GOOD, 429), reply(GOOD)] * 20), \
         patch("llm_promote.release_http.time.sleep"):
        report = check_release(p, "base", capture_baseline=True)
    assert report["samples"][0]["cost_usd"] == pytest.approx(.000104)
    assert report["diagnostics"]["usage_coverage"]["measured_attempts"] == 40
    base = tmp_path / "base.json"
    base.write_text(json.dumps(report))
    validated_baseline(base, p, "next")
    report["samples"][0]["attempt_usage"][0]["input_tokens"] += 1
    report.pop("integrity_sha256")
    report["integrity_sha256"] = digest(report)
    base.write_text(json.dumps(report))
    with pytest.raises(PolicyError):
        validated_baseline(base, p, "next")


def test_unknown_first_cost_cannot_turn_into_zero():
    p = config()
    p["target"]["max_retries"] = 1
    sample = call(p, TimeoutError("secret"), reply(GOOD))
    assert sample["passed"] and sample["cost_usd"] is None
    assert sample["attempt_usage"][0]["parse_status"] == "no_response"
    assert sample["attempt_usage"][1]["cost_usd"] > 0
    assert "secret" not in str(sample)
    missing = call(p, reply({"cost_source": "synthetic_no_call"}, 503), reply({}, 503))
    assert missing["cost_usd"] is None


@pytest.mark.parametrize("value,code", [(True, "cost_measurement_missing"), (-1, "cost_measurement_missing"),
                                         (10000, "cost_budget_exceeded")])
def test_distinct_cost_reasons(value, code):
    p = config()
    row = call(p, reply(dict(GOOD, usage={"input": value, "output": 2})))
    failed = [g for g in absolute_gates(p, [row] * 20) if g["name"] == "inference_cost"]
    assert failed[0]["reason_code"] == code


def test_p99_floor_and_stability():
    p = config()
    p["sampling"]["min_samples_for_p99"] = 150
    row = call(p, reply(GOOD))
    fast = dict(row, latency_ms=10)
    slow = dict(row, latency_ms=300)
    assert policy_metrics(p, [fast] * 149)["p99_ms"] is None
    assert policy_metrics(p, [fast] * 150)["p99_ms"] == 10
    gates = absolute_gates(p, [fast] * 18 + [slow] * 2)
    assert [g["name"] for g in gates if not g["passed"]] == ["latency_stability"]
    p["thresholds"]["max_p99_ms"] = 500
    with pytest.raises(PolicyError):
        sample_budget(p)
    p["sampling"]["min_samples_for_p99"] = 99
    with pytest.raises(PolicyError):
        validate_policy(p)


def test_strict_preflight_and_advisory():
    p = config()
    with patch("llm_promote.release_http.request_bytes") as req:
        with pytest.raises(PolicyError):
            check_release(p, "candidate")
        req.assert_not_called()
    p["policy_mode"] = "advisory-calibration"
    with pytest.raises(PolicyError):
        make_intent(p, {}, destination="prod", deployment_id="test", baseline_sha="1"*64)
    with pytest.raises(PolicyError):
        check_release(p, "candidate", capture_baseline=True)
    with patch("llm_promote.release_http.request_bytes", return_value=reply(GOOD)):
        report = check_release(p, "candidate")
    assert report["status"] == "ADVISORY" and report["baseline_status"] == "missing"
    assert report["comparison_mode"] == "absolute_only"


def test_qualification_and_mutations(tmp_path):
    p = load_policy(EX / "policy.yaml")
    suite = EX / "suite.json"
    assert qualify_policy(p, suite)["status"] == "PASS"
    result = qualify_mutations(p, suite)
    assert result["status"] == "PASS"
    assert {"unexpected_response_field", "tail_spread"} <= {m["mutation"] for m in result["mutations"]}
    del p["qualification"]
    altered = json.loads(suite.read_text())
    altered["challenges"][1]["case_overrides"][0] = {"case_id": "warranty", "runs": [0], "status_code": 503}
    path = tmp_path / "altered.json"
    path.write_text(json.dumps(altered))
    assert qualify_policy(p, path)["status"] == "BLOCK"


def test_cli_advisory_is_nonzero(tmp_path):
    with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(lambda body, nonce: (200, GOOD)))) as url:
        p = config()
        p["target"]["url"] = url
        p["execution"] = {"max_duration_s": 60}
        p["thresholds"].pop("max_p95_to_p50_ratio")
        path = tmp_path / "policy.json"
        path.write_text(json.dumps(p))
        result = subprocess.run([sys.executable, "-m", "llm_promote.cli", "release-check",
                                 "--config", str(path), "--revision", "trial", "--advisory",
                                 "--out", str(tmp_path / "report")], capture_output=True, text=True)
    assert result.returncode == 1, result.stderr
    assert "ADVISORY" in result.stdout and "No promotion" in result.stdout



def test_rejected_capture_only_permits_explicit_calibration(tmp_path):
    p = config()
    p["thresholds"].pop("max_p95_to_p50_ratio")
    with patch("llm_promote.release_http.request_bytes", return_value=reply(dict(GOOD, answer="wrong"))):
        failed = check_release(p, "old", capture_baseline=True)
    path = tmp_path / "failed.json"
    path.write_text(json.dumps(failed))
    with patch("llm_promote.release_http.request_bytes", return_value=reply(GOOD)) as request:
        with pytest.raises(PolicyError):
            check_release(p, "new", baseline_path=path)
        p["policy_mode"] = "advisory-calibration"
        with pytest.raises(PolicyError):
            check_release(p, "new", baseline_path=path, baseline_sha="0"*64)
        request.assert_not_called()
        result = check_release(p, "new", baseline_path=path)
    assert result["baseline_status"] == "rejected" and result["comparison_mode"] == "absolute_only"
    assert result["status"] == "ADVISORY"
    assert not any(g["name"].startswith("baseline:") for g in result["gates"])


def test_missing_envelope_usage_is_unknown():
    p = config()
    row = call(p, reply({"error": "invalid_model_json"}, 502))
    assert row["cost_usd"] is None
    assert row["attempt_usage"][0]["cost_source"] == "unavailable"
    assert row["parse_status"] == "raw_json"
    assert row["failure_diagnostics"][0]["application_reported_category"] == "adapter_decode_error"


def test_real_http_error_then_recovery():
    p = config()
    p["target"]["max_retries"] = 1
    responses = iter([(502, {"error": "invalid_model_json", "usage": GOOD["usage"]}), (200, GOOD)])
    with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(lambda body, nonce: next(responses)))) as url:
        p["target"]["url"] = url
        sample = run_sample(p["target"], p["cases"][0], 0)
    assert sample["passed"] and sample["cost_usd"] == pytest.approx(.000104)
    assert [r["status_code"] for r in sample["attempt_usage"]] == [502, 200]
