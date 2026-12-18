"""New suite uses only unittest; pytest also discovers it."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from llm_promote.release_demo import handler_for, running, run_benchmark
from llm_promote.release_engine import absolute_gates, check_release, metrics, relative_gates
from llm_promote.release_evidence import evaluate_external, import_junit
from llm_promote.release_http import run_sample, check_assertions
from llm_promote.release_policy import PolicyError, load_policy, validate_policy, preflight, digest, workload_digest
from llm_promote.release_proxy import make_proxy


def basic(url="http://127.0.0.1:8080/api"):
    return {"schema_version": 1, "service": "test-service", "environment": "test",
            "target": {"url": url, "cost": {"usd_pointer": "/price"}},
            "sampling": {"runs_per_case": 20, "concurrency": 4},
            "cases": [{"id": "critical", "body": {"prompt": "sensitive-test-prompt"}, "critical": True,
                       "assertions": {"equals": {"/answer": "yes"}}}],
            "thresholds": {"min_pass_rate": .9, "max_error_rate": .05, "max_p95_ms": 5000,
                           "max_cost_per_1k_usd": 5},
            "comparison": {"max_cost_increase_pct": 10, "max_case_drop_pp": 5}}


class PolicyTests(unittest.TestCase):
    def test_unknown_fields_and_duplicate_yaml(self):
        p = basic()
        p["unexpected"] = True
        with self.assertRaises(PolicyError): validate_policy(p)
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "dup.yaml"
            f.write_text("service: one\nservice: two\n")
            with self.assertRaises(PolicyError): load_policy(f)

    def test_bools_rejected_as_numeric_and_critical(self):
        p = basic()
        p["thresholds"]["max_p95_ms"] = True
        with self.assertRaises(PolicyError): validate_policy(p)
        p = basic()
        p["cases"][0]["critical"] = "false"
        with self.assertRaises(PolicyError): validate_policy(p)

    def test_missing_assertions_and_duplicate_cases(self):
        p = basic()
        p["cases"][0]["assertions"] = {}
        with self.assertRaises(PolicyError): validate_policy(p)
        p = basic()
        p["cases"].append(copy.deepcopy(p["cases"][0]))
        with self.assertRaises(PolicyError): validate_policy(p)

    def test_tail_samples_and_credentials(self):
        p = basic()
        p["thresholds"]["max_p99_ms"] = 1000
        with self.assertRaises(PolicyError): preflight(validate_policy(p))
        p = basic()
        p["target"]["headers_env"] = {"Authorization": "LLMP_TEST_DOES_NOT_EXIST_7BBB"}
        with self.assertRaises(PolicyError): preflight(validate_policy(p))

    def test_remote_plaintext_and_reserved_header_blocked(self):
        p = basic("http://example.com/api")
        with self.assertRaises(PolicyError): validate_policy(p)
        p = basic()
        p["target"]["headers_env"] = {"Host": "HOST"}
        with self.assertRaises(PolicyError): validate_policy(p)

    def test_get_and_json_pointer(self):
        p = basic()
        p["target"]["method"] = "GET"
        p["cases"][0].pop("body")
        self.assertEqual(validate_policy(p)["target"]["method"], "GET")
        self.assertEqual([], check_assertions({"a/b": [True]}, {"equals": {"/a~1b/0": True}}))
        self.assertTrue(check_assertions({"x": 1}, {"equals": {"/x": True}}))
        self.assertTrue(check_assertions({}, {"not_contains": {"/missing": "a"}}))


class EngineTests(unittest.TestCase):
    def test_baseline_and_missing_cost_and_redaction(self):
        status = {"cost": .001, "include": True}
        def respond(body, nonce):
            obj = {"answer": "yes"}
            if status["include"]: obj["price"] = status["cost"]
            return 200, obj
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(respond))) as url, tempfile.TemporaryDirectory() as td:
            p = validate_policy(basic(url))
            with self.assertRaises(PolicyError): check_release(p, "rev1")
            b = check_release(p, "rev1", capture_baseline=True)
            self.assertEqual(b["status"], "PASS")
            self.assertNotIn("sensitive-test-prompt", json.dumps(b))
            file = Path(td) / "baseline.json"
            file.write_text(json.dumps(b))
            sha = hashlib.sha256(file.read_bytes()).hexdigest()
            good = check_release(p, "rev2", baseline_path=file, baseline_sha=sha, baseline_revision="rev1")
            self.assertEqual(good["status"], "PASS")
            status["cost"] = .0015
            high = check_release(p, "rev3", baseline_path=file)
            self.assertEqual(high["status"], "BLOCK")
            self.assertFalse(next(g for g in high["gates"] if g["name"] == "baseline:cost_per_1k_usd")["passed"])
            status["include"] = False
            unknown = check_release(p, "rev4", baseline_path=file)
            self.assertIsNone(unknown["metrics"]["cost_per_1k_usd"])
            self.assertEqual(unknown["status"], "BLOCK")
            with self.assertRaises(PolicyError): check_release(p, "rev1", baseline_path=file)
            with self.assertRaises(PolicyError): check_release(p, "rev3", baseline_path=file, baseline_sha="0"*64)
            broken = copy.deepcopy(b); broken["samples"][0]["passed"] = False
            file.write_text(json.dumps(broken))
            with self.assertRaises(PolicyError): check_release(p, "rev5", baseline_path=file)
            file.write_text(json.dumps(b))
            other = basic(url); other["cases"][0]["body"]["prompt"] = "different"
            with self.assertRaises(PolicyError): check_release(validate_policy(other), "rev5", baseline_path=file)
            other = basic(url); other["thresholds"]["max_error_rate"] = .1
            with self.assertRaises(PolicyError): check_release(validate_policy(other), "rev5", baseline_path=file)
            broken = copy.deepcopy(b); broken["samples"][1] = broken["samples"][0]
            broken.pop("integrity_sha256"); broken["integrity_sha256"] = digest(broken)
            file.write_text(json.dumps(broken))
            with self.assertRaises(PolicyError): check_release(p, "rev5", baseline_path=file)

    def test_quality_critical_even_if_aggregate_passes_and_latency(self):
        p = validate_policy(basic())
        good = {"case_id": "critical", "passed": True, "error": False, "cost_usd": .001,
                "cost_source": "reported", "attempts": 1, "latency_ms": 10}
        samples = [{**good, "run": i} for i in range(20)]
        samples[0].update(passed=False)
        gates = {g["name"]: g["passed"] for g in absolute_gates(p, samples)}
        self.assertTrue(gates["quality"])
        self.assertFalse(gates["critical_cases"])
        self.assertIsNone(metrics(samples)["p99_ms"])
        # A failed request's time is part of the latency distribution.
        for i in range(2): samples[i].update(latency_ms=10000, error=True, passed=False)
        self.assertEqual(metrics(samples)["p95_ms"], 10000)
        p["comparison"] = {"max_p95_increase_pct": 10}
        old = {"samples": [{**good, "run": i} for i in range(20)]}
        self.assertFalse(relative_gates(p, samples, old)[0]["passed"])

    def test_p99_error_and_attempt_drift(self):
        raw = basic(); raw["sampling"]["runs_per_case"] = 100
        raw["comparison"] = {"max_p99_increase_pct": 10, "max_error_rate_increase_pp": 1,
                             "max_attempts_increase_pct": 1}
        p = validate_policy(raw)
        self.assertEqual(preflight(p), 100)
        old = [{"case_id": "critical", "run": i, "passed": True, "error": False,
                "cost_usd": .001, "cost_source": "reported", "attempts": 1,
                "latency_ms": 10} for i in range(100)]
        new = copy.deepcopy(old)
        for i in range(2):
            new[i].update(latency_ms=100, passed=False, error=True, attempts=2, cost_usd=None)
        gates = relative_gates(p, new, {"samples": old})
        self.assertEqual(len(gates), 3)
        self.assertTrue(all(not g["passed"] for g in gates))
        raw["sampling"]["runs_per_case"] = 20
        with self.assertRaises(PolicyError): preflight(validate_policy(raw))

    def test_redirect_blocked_without_forwarding(self):
        seen = []
        class Dest(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200); self.end_headers()
        with running(ThreadingHTTPServer(("127.0.0.1", 0), Dest)) as dest:
            class Redir(BaseHTTPRequestHandler):
                def log_message(self, *args): pass
                def do_POST(self):
                    self.send_response(302); self.send_header("Location", dest); self.end_headers()
            with running(ThreadingHTTPServer(("127.0.0.1", 0), Redir)) as endpoint:
                p = validate_policy(basic(endpoint))
                s = run_sample(p["target"], p["cases"][0], 0)
                self.assertEqual(s["status_code"], 302)
                self.assertFalse(s["passed"])
                self.assertEqual(seen, [])

    def test_retry_unknown_cost_and_protocol_failure(self):
        counter = {"n": 0}
        def respond(body, nonce):
            counter["n"] += 1
            return (503, {"error": "temporary"}) if counter["n"] == 1 else (200, {"price": .001, "answer": "yes"})
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(respond))) as endpoint:
            raw = basic(endpoint); raw["target"]["max_retries"] = 1
            p = validate_policy(raw)
            s = run_sample(p["target"], p["cases"][0], 0)
            self.assertTrue(s["passed"])
            self.assertEqual(s["attempts"], 2)
            self.assertIsNone(s["cost_usd"])
            self.assertGreaterEqual(s["latency_ms"], 50)

    def test_token_pricing_is_explicit_estimate(self):
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(
            lambda body, nonce: (200, {"answer": "yes", "in": 100, "out": 50})))) as endpoint:
            raw = basic(endpoint); raw["target"]["cost"] = {"input_tokens_pointer": "/in",
                "output_tokens_pointer": "/out", "input_usd_per_1k": .01, "output_usd_per_1k": .02}
            p = validate_policy(raw)
            s = run_sample(p["target"], p["cases"][0], 0)
            self.assertAlmostEqual(s["cost_usd"], .002)
            self.assertEqual(s["cost_source"], "estimated_from_reported_tokens")


class ExternalTests(unittest.TestCase):
    def test_junit_binding_fail_closed_and_required_cases(self):
        p = basic()
        p["external_eval"] = {"min_tests": 2, "min_pass_rate": .5, "required_ids": ["suite.required"]}
        p = validate_policy(p)
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "report.xml"
            f.write_text('<testsuite><testcase classname="suite" name="other"/><testcase classname="suite" name="required"><skipped/></testcase></testsuite>')
            obj = import_junit(f, p, "rev1")
            self.assertFalse(evaluate_external(obj, p, "rev1")["passed"])
            with self.assertRaises(PolicyError): evaluate_external(obj, p, "rev2")
            obj["created_epoch"] = 0
            with self.assertRaises(PolicyError): evaluate_external(obj, p, "rev1")
            f.write_text('<!DOCTYPE testsuite [<!ENTITY evil "x">]><testsuite/>')
            with self.assertRaises(PolicyError): import_junit(f, p, "rev1")
            with self.assertRaises(PolicyError): check_release(p, "rev1", capture_baseline=True)

    def test_junit_success(self):
        p = basic()
        p["external_eval"] = {"min_tests": 1, "min_pass_rate": 1, "required_ids": ["required"]}
        p = validate_policy(p)
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "report.xml"; f.write_text('<testsuite><testcase name="required"/></testsuite>')
            obj = import_junit(f, p, "rev1")
            self.assertTrue(evaluate_external(obj, p, "rev1")["passed"])
            self.assertEqual(obj["workload_sha256"], workload_digest(p))


class SyntheticTests(unittest.TestCase):
    def test_benchmark_all_expected(self):
        r = run_benchmark()
        self.assertTrue(r["all_expected"], r)
        self.assertFalse(r["production_evidence"])
        by_id = {x["scenario"]: x for x in r["scenarios"]}
        self.assertIn("resilience:http-429", by_id["spoofed_recovery"]["failed_gates"])
        self.assertIn("baseline:cost_per_1k_usd", by_id["relative_cost_regression"]["failed_gates"])


if __name__ == "__main__":
    unittest.main()
