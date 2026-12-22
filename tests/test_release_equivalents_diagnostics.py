"""Typed alternatives and bounded diagnostics, including real loopback HTTP."""
import copy
import hashlib
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from llm_promote.release_cli import to_markdown
from llm_promote.release_demo import handler_for, running
from llm_promote.release_engine import check_release, contract_digest
from llm_promote.release_http import check_assertions, run_sample
from llm_promote.release_policy import PolicyError, load_policy, validate_policy, workload_digest
from llm_promote.release_qualification import qualify_policy
from llm_promote.response_capture import capture, evidence_markdown, split_evidence
from test_release_contract import basic

CONFIG = {"code_pointer": "/error/code", "code_map": {"AccessDeniedException": "authorization",
          "ThrottlingException": "throttling"}, "correlation_id_pointer": "/error/request_id"}
REQUEST_ID = "19abca38-2459-487f-b58d-61da51181d72"


def cfg(url="http://127.0.0.1:8080", diagnostic=True, retries=0):
    raw = basic(url)
    raw["target"]["max_retries"] = retries
    if diagnostic:
        raw["target"]["error_diagnostics"] = copy.deepcopy(CONFIG)
    raw["cases"][0]["assertions"] = {"equals_any": {"/answer": ["free", "0 USD"]},
                                      "equals": {"/citation": "shipping"}}
    return validate_policy(raw)


def failed(code="AccessDeniedException"):
    return {"error": {"code": code, "request_id": REQUEST_ID,
                      "message": "PRIVATE UPSTREAM MESSAGE"}, "answer": "free"}


class EquivalentTests(unittest.TestCase):
    def test_exact_alternatives_and_other_assertions(self):
        a = cfg()["cases"][0]["assertions"]
        for value in ("free", "0 USD"):
            self.assertEqual(check_assertions({"answer": value, "citation": "shipping"}, a), [])
        for value in ("5 USD", "FREE", "free but charge 5 USD", " free", False, None, 0, ["free"]):
            self.assertIn("equals_any failed at /answer", check_assertions({"answer": value, "citation": "shipping"}, a))
        self.assertIn("equals failed at /citation", check_assertions({"answer": "free", "citation": "wrong"}, a))

    def test_missing_null_and_strict_scalar_types(self):
        for alternative, actual in ((True, 1), (1, 1.0), (1, "1"), (False, 0), (None, "")):
            with self.subTest(alternative=alternative, actual=actual):
                a = {"equals_any": {"/a": [alternative]}}
                self.assertEqual(check_assertions({"a": alternative}, a), [])
                self.assertTrue(check_assertions({"a": actual}, a))
                self.assertTrue(check_assertions({}, a))
        self.assertEqual(check_assertions({"a": None}, {"equals_any": {"/a": [None]}}), [])

    def test_reject_invalid_alternatives(self):
        for value in ([], "free", ["a", "a"], [{"a": 1}], [["a"]], ["x"*4097], list(range(17))):
            p = basic()
            p["cases"][0]["assertions"] = {"equals_any": {"/answer": value}}
            with self.subTest(value=str(value)[:50]), self.assertRaises(PolicyError):
                validate_policy(p)
        p = basic()
        p["cases"][0]["assertions"]["equals_any"] = {"/answer": ["yes"]}
        with self.assertRaises(PolicyError):
            validate_policy(p)

    def test_capture_expected_choices(self):
        rows = capture({"answer": "0 USD"}, cfg()["cases"][0], ["/answer"])
        self.assertEqual(rows[0]["expected"], {"state": "allowed_values", "value": ["free", "0 USD"]})
        self.assertEqual(rows[0]["actual"]["value"], "0 USD")

    def test_existing_qualification_checks_equivalents_offline(self):
        ex = Path(__file__).resolve().parents[1] / "examples"
        p = load_policy(ex / "qualification-policy.yaml")
        p["cases"][0]["assertions"] = {"equals_any": {"/answer": ["30 days", "30 calendar days"]}}
        with patch("llm_promote.release_http.request_bytes", side_effect=AssertionError("no network")):
            q = qualify_policy(validate_policy(p), ex / "qualification-challenges.json")
        self.assertEqual(q["status"], "PASS")
        self.assertTrue(q["covered_gates"])

    def test_new_assertions_change_contract_but_diagnostic_settings_do_not(self):
        old = validate_policy(basic())
        self.assertNotEqual(contract_digest(old), contract_digest(cfg(diagnostic=False)))
        self.assertEqual(workload_digest(cfg(diagnostic=False)), workload_digest(cfg()))
        self.assertEqual(contract_digest(cfg(diagnostic=False)), contract_digest(cfg()))


class DiagnosticsTests(unittest.TestCase):
    def test_optional_diagnostic_config_is_strict(self):
        for invalid in ({}, {"code_pointer": "/code"}, {"code_map": {"x": "authorization"}},
                        {"correlation_id_pointer": ""}, {"correlation_id_pointer": "/*"},
                        {"code_pointer": "/code", "code_map": {}},
                        {"code_pointer": "/code", "code_map": {"x": "arbitrary message"}},
                        {"code_pointer": "/code", "code_map": {"x": ["timeout"]}},
                        {"unknown": True}):
            p = basic()
            p["target"]["error_diagnostics"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(PolicyError):
                validate_policy(p)

    def test_plain_503_does_not_claim_upstream_authorization(self):
        p = cfg(diagnostic=False)
        with patch("llm_promote.release_http.request_bytes", return_value=(503, json.dumps(failed()).encode(), "application/json")):
            sample = run_sample(p["target"], p["cases"][0], 0)
        self.assertEqual(sample["reasons"], ["http_503"])
        self.assertEqual(sample["failure_diagnostics"],
                         [{"attempt": 1, "status_code": 503, "observed_category": "service_unavailable"}])

    def test_explicit_mapping_is_redacted_and_never_overrides_failure(self):
        p = cfg()
        with patch("llm_promote.release_http.request_bytes", return_value=(503, json.dumps(failed()).encode(), "application/json")):
            sample = run_sample(p["target"], p["cases"][0], 0, capture_response_fields=["/answer"])
        row = sample["failure_diagnostics"][0]
        self.assertEqual(row["observed_category"], "service_unavailable")
        self.assertEqual(row["application_reported_category"], "authorization")
        self.assertEqual(row["correlation_id_sha256"], hashlib.sha256(REQUEST_ID.encode()).hexdigest())
        self.assertTrue(sample["error"])
        self.assertFalse(sample["passed"])
        self.assertEqual(sample["captured_fields"][0]["actual"]["state"], "unavailable")
        self.assertNotIn("PRIVATE UPSTREAM MESSAGE", json.dumps(sample))
        self.assertNotIn("AccessDeniedException", json.dumps(sample))
        self.assertNotIn(REQUEST_ID, json.dumps(sample))

    def test_unknown_invalid_oversize_and_duplicate_error_bodies(self):
        p = cfg()
        inputs = (json.dumps({"error": {"code": "unmapped", "message": "private", "request_id": "short"}}).encode(),
                  b"not-json", b"x"*16385, b'{"error":{"code":"AccessDeniedException","code":"ThrottlingException"}}',
                  b'{"error":{"code": ["AccessDeniedException"]}}', b'{"x":"\\ud800"}')
        for data in inputs:
            with self.subTest(data=data[:30]):
                with patch("llm_promote.release_http.request_bytes", return_value=(503, data, "application/json")):
                    sample = run_sample(p["target"], p["cases"][0], 0)
                self.assertFalse(sample["passed"])
                self.assertEqual(sample["failure_diagnostics"][0]["observed_category"], "service_unavailable")
                self.assertNotIn("application_reported_category", sample["failure_diagnostics"][0])

    def test_retry_outcome_and_cost_are_unchanged(self):
        p = cfg(retries=1)
        bad = (429, json.dumps(failed("ThrottlingException")).encode(), "application/json")
        good = (200, b'{"answer":"free","citation":"shipping","price":0.001}', "application/json")
        with patch("llm_promote.release_http.request_bytes", side_effect=[bad, good]) as request:
            sample = run_sample(p["target"], p["cases"][0], 0)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(sample["attempts"], 2)
        self.assertTrue(sample["passed"])
        self.assertFalse(sample["error"])
        self.assertIsNone(sample["cost_usd"])
        self.assertEqual(sample["failure_diagnostics"][0]["observed_category"], "rate_limited")
        self.assertEqual(sample["failure_diagnostics"][0]["application_reported_category"], "throttling")

    def test_transport_timeout_and_invalid_json_are_distinct(self):
        p = cfg()
        with patch("llm_promote.release_http.request_bytes", side_effect=urllib.error.URLError(TimeoutError("private"))):
            sample = run_sample(p["target"], p["cases"][0], 0)
        self.assertEqual(sample["reasons"], ["transport_error"])
        self.assertEqual(sample["failure_diagnostics"][0]["observed_category"], "transport_timeout")
        with patch("llm_promote.release_http.request_bytes", return_value=(200, b"not-json", "application/json")):
            sample = run_sample(p["target"], p["cases"][0], 0)
        self.assertEqual(sample["failure_diagnostics"][0]["observed_category"], "invalid_or_oversize_response")

    def test_loopback_release_decisions_and_report_evidence(self):
        state = {"response": {"answer": "free", "citation": "shipping", "price": .001}, "status": 200}
        def serve(body, nonce):
            return state["status"], state["response"]
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(serve))) as url, tempfile.TemporaryDirectory() as td:
            base = check_release(cfg(url, diagnostic=False), "base", capture_baseline=True)
            self.assertEqual(base["status"], "PASS")
            f = Path(td) / "base.json"
            f.write_text(json.dumps(base))
            p = cfg(url)
            state["response"]["answer"] = "0 USD"
            ok = check_release(p, "equivalent", baseline_path=f, capture_response_fields=["/answer"])
            self.assertEqual(ok["status"], "PASS")
            ev = split_evidence(ok)
            self.assertIn("One of", evidence_markdown(ev))
            self.assertNotIn("0 USD", json.dumps(ok))
            state["response"]["answer"] = "5 USD"
            wrong = check_release(p, "wrong", baseline_path=f)
            self.assertEqual(wrong["status"], "BLOCK")
            self.assertNotIn("failure_diagnostics_summary", wrong)
            state.update(status=503, response=failed())
            bad = check_release(p, "failed", baseline_path=f)
            self.assertEqual(bad["status"], "BLOCK")
            summary = bad["failure_diagnostics_summary"]
            self.assertEqual(summary[0]["failed_attempts"], 20)
            self.assertEqual(summary[0]["application_reported_category"], "authorization")
            self.assertIn("service_unavailable | authorization | 20", to_markdown(bad))
            self.assertNotIn("PRIVATE UPSTREAM MESSAGE", json.dumps(bad))
            self.assertNotIn(REQUEST_ID, json.dumps(bad))
