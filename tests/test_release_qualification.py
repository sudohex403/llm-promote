import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from llm_promote.release_demo import handler_for, running
from llm_promote.release_engine import check_release
from llm_promote.release_policy import PolicyError, digest, load_policy, validate_policy
from llm_promote.release_qualification import qualify_policy
from test_release_contract import basic

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.good = load_policy(EXAMPLES / "qualification-policy.yaml")
        self.weak = load_policy(EXAMPLES / "qualification-weak-policy.yaml")
        self.suite_path = EXAMPLES / "qualification-challenges.json"
        self.suite = json.loads(self.suite_path.read_text())

    def rewritten_suite(self, td, obj, p):
        f = Path(td) / "suite.json"
        f.write_text(json.dumps(obj))
        p = copy.deepcopy(p)
        p["qualification"] = {"suite_sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
        return f, p

    def test_strong_weak_no_network_and_no_raw_responses(self):
        with patch("llm_promote.release_http.request_bytes", side_effect=AssertionError("no network")):
            q = qualify_policy(self.good, self.suite_path)
            weak = qualify_policy(self.weak, self.suite_path)
        self.assertEqual(q["status"], "PASS")
        self.assertEqual(len(q["covered_gates"]), 11)
        self.assertEqual(weak["status"], "BLOCK")
        self.assertFalse(weak["production_evidence"])
        self.assertIn("quality", weak["unqualified_gates"])
        self.assertNotIn("Not 30 days; unlimited", json.dumps(q))
        self.assertIn("misleading-answer-with-expected-keyword", [r["id"] for r in weak["challenges"] if not r["caught"]])

    def test_suite_pin_and_missing_coverage_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            modified = Path(td) / "whitespace.json"
            modified.write_bytes(self.suite_path.read_bytes() + b" ")
            with self.assertRaises(PolicyError):
                qualify_policy(self.good, modified)
            edited = copy.deepcopy(self.suite)
            edited["challenges"] = [r for r in edited["challenges"] if r["id"] != "provider-error"]
            path, p = self.rewritten_suite(td, edited, self.good)
            result = qualify_policy(p, path)
            self.assertEqual(result["status"], "BLOCK")
            self.assertIn("error_rate", result["unqualified_gates"])

    def test_unrelated_block_does_not_satisfy_expected_quality_gate(self):
        with tempfile.TemporaryDirectory() as td:
            edited = copy.deepcopy(self.suite)
            wrong = edited["challenges"][0]["case_overrides"][0]["response"]
            wrong["cost_usd"] = 10.0
            path, p = self.rewritten_suite(td, edited, self.weak)
            result = qualify_policy(p, path)
            row = result["challenges"][0]
            self.assertIn("inference_cost", row["observed_block"])
            self.assertIn("quality", row["missed"])
            self.assertFalse(row["caught"])
            self.assertEqual(result["status"], "BLOCK")

    def test_positive_control_must_pass(self):
        with tempfile.TemporaryDirectory() as td:
            edited = copy.deepcopy(self.suite)
            edited["controls"]["cases"]["returns"]["latency_ms"] = 1000
            path, p = self.rewritten_suite(td, edited, self.good)
            result = qualify_policy(p, path)
            self.assertFalse(result["positive_control_passed"])
            self.assertEqual(result["status"], "BLOCK")

    def test_missing_or_weak_required_suite_prevents_live_requests(self):
        with patch("llm_promote.release_engine.run_sample", side_effect=AssertionError("must never send request")) as sample:
            with self.assertRaisesRegex(PolicyError, "requires --challenge-suite"):
                check_release(self.good, "rev1", capture_baseline=True)
            with self.assertRaisesRegex(PolicyError, "qualification BLOCKED"):
                check_release(self.weak, "rev2", capture_baseline=True, challenge_suite=self.suite_path)
            sample.assert_not_called()

    def test_each_critical_case_needs_isolated_negative_control(self):
        p = copy.deepcopy(self.good)
        second = copy.deepcopy(p["cases"][0]); second["id"] = "second"
        p["cases"].append(second)
        obj = copy.deepcopy(self.suite)
        obj["controls"]["cases"]["second"] = copy.deepcopy(obj["controls"]["cases"]["returns"])
        # Target both failing cases together; this cannot certify second independently.
        obj["challenges"][0]["case_overrides"].append({"case_id":"second", "response":{"answer":"no","cost_usd":.001}})
        obj["challenges"][0]["expect_block"].append("baseline:case:second")
        with tempfile.TemporaryDirectory() as td:
            path, p = self.rewritten_suite(td,obj,p)
            q = qualify_policy(p,path)
            self.assertEqual(q["status"],"BLOCK")
            self.assertIn("second",q["unqualified_critical_cases"])

    def test_matching_contract_pins_baseline_and_candidate(self):
        control = {"response":{"answer":"yes","price":.001},"latency_ms":100,"status_code":200}
        def challenge(cid, expect, **changes):
            return {"id":cid,"expect_block":expect,"case_overrides":[{"case_id":"critical","runs":"all",**changes}]}
        obj = {"schema_version":1,"controls":{"cases":{"critical":control}},"challenges":[
            challenge("bad-answer",["quality","critical_cases","baseline:case:critical"],response={"answer":"no","price":.001}),
            challenge("http-error",["error_rate"],status_code=503),
            challenge("slow",["p95_latency"],latency_ms=6000),
            challenge("cost",["inference_cost","baseline:cost_per_1k_usd"],response={"answer":"yes","price":.01})]}
        with running(ThreadingHTTPServer(("127.0.0.1",0),handler_for(lambda body,nonce:(200,{"answer":"yes","price":.001})))) as endpoint, tempfile.TemporaryDirectory() as td:
            suite, policy = self.rewritten_suite(td,obj,basic(endpoint))
            p = validate_policy(policy)
            b = check_release(p,"old",capture_baseline=True,challenge_suite=suite)
            self.assertEqual(b["status"],"PASS")
            self.assertEqual(b["qualification"]["status"],"PASS")
            path = Path(td)/"base.json"
            path.write_text(json.dumps(b))
            r = check_release(p,"new",baseline_path=path,challenge_suite=suite)
            self.assertEqual(r["status"],"PASS")
            tampered = copy.deepcopy(b)
            tampered.pop("qualification"); tampered.pop("integrity_sha256")
            tampered["integrity_sha256"]=digest(tampered)
            path.write_text(json.dumps(tampered))
            with self.assertRaisesRegex(PolicyError,"missing passing qualification"):
                check_release(p,"new",baseline_path=path,challenge_suite=suite)

    def test_compute_sample_floor_without_loading_credentials(self):
        p = copy.deepcopy(self.good)
        p["target"]["headers_env"] = {"Authorization":"NONEXISTENT_QUALIFY_SECRET"}
        self.assertEqual(qualify_policy(p,self.suite_path)["status"],"PASS")
        p["sampling"]["min_samples"] = 100
        with self.assertRaises(PolicyError):
            qualify_policy(p,self.suite_path)
