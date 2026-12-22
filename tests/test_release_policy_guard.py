"""Policy diff, offline strict lint and supplemental negative-control generation."""
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from llm_promote.policy_guard import compare_files, compare_policies, strict_doctor
from llm_promote.policy_mutations import qualify_mutations
from llm_promote.release_demo import handler_for, running
from llm_promote.release_engine import check_release
from llm_promote.release_policy import PolicyError, digest, load_policy, validate_policy
from test_release_contract import basic

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
SUITE = EXAMPLES / "qualification-challenges.json"


def strict_fixture():
    p=load_policy(EXAMPLES/"qualification-policy.yaml")
    p["execution"]={"max_http_requests":22,"max_duration_s":60}
    return validate_policy(p)


def changed(before, modify):
    after=copy.deepcopy(before)
    modify(after)
    return validate_policy(after)


class PolicyDiffTests(unittest.TestCase):
    def test_equal_and_tightened_only(self):
        old=strict_fixture()
        self.assertEqual(compare_policies(old,copy.deepcopy(old))["status"],"PASS")
        new=changed(old,lambda p:p["thresholds"].update(min_pass_rate=.99,max_p95_ms=200))
        r=compare_policies(old,new)
        self.assertEqual(r["status"],"PASS")
        self.assertTrue(r["contract_changed"])
        self.assertEqual({x["classification"] for x in r["findings"]},{"strengthened"})

    def test_lower_quality_higher_cost_latency_and_comparison(self):
        old=strict_fixture()
        def modify(p):
            p["thresholds"].update(min_pass_rate=.8,max_p95_ms=1000,max_cost_per_1k_usd=20)
            p["comparison"]["max_cost_increase_pct"]=100
        new=changed(old,modify)
        r=compare_policies(old,new)
        self.assertEqual(r["status"],"BLOCK")
        self.assertEqual(len([x for x in r["findings"] if x["classification"]=="weakened"]),4)

    def test_exact_allowlist_expansion_narrowing_and_replacement(self):
        old=strict_fixture()
        new=changed(old,lambda p:p["cases"][0].update(assertions={"equals_any":{"/answer":["30 days","90 days"]}}))
        r=compare_policies(old,new)
        exact=[x for x in r["findings"] if x["path"].endswith(".exact")][0]
        self.assertEqual(exact["classification"],"weakened")
        self.assertEqual(exact["new_count"],2)
        self.assertNotIn("90 days",json.dumps(r))
        self.assertEqual(compare_policies(new,old)["status"],"PASS")
        replace=changed(old,lambda p:p["cases"][0]["assertions"]["equals"].update({"/answer":"90 days"}))
        self.assertEqual(compare_policies(old,replace)["findings"][0]["classification"],"review")
        equal_repr=changed(old,lambda p:p["cases"][0].update(assertions={"equals_any":{"/answer":["30 days"]}}))
        self.assertEqual(compare_policies(old,equal_repr)["status"],"BLOCK")

    def test_critical_case_and_assertion_removal(self):
        old=strict_fixture()
        weaker=changed(old,lambda p:p["cases"][0].update(critical=False,assertions={"contains":{"/answer":"30"}}))
        r=compare_policies(old,weaker)
        self.assertEqual(r["status"],"BLOCK")
        self.assertTrue(any(x["path"].endswith(".critical") and x["classification"]=="weakened" for x in r["findings"]))
        self.assertTrue(any(x["path"].endswith(".exact") and x["classification"]=="weakened" for x in r["findings"]))
        old=validate_policy(basic())
        extra=copy.deepcopy(old["cases"][0]);extra["id"]="second"
        old["cases"].append(extra)
        new=changed(old,lambda p:p["cases"].pop())
        self.assertTrue(any(x["path"]=="cases.second" and x["classification"]=="weakened"
                            for x in compare_policies(old,new)["findings"]))

    def test_remove_qualification_external_and_drill(self):
        old=strict_fixture()
        new=changed(old,lambda p:(p.pop("qualification"),p.pop("external_eval"),p.update(resilience=[])))
        result=compare_policies(old,new)
        self.assertEqual(result["status"],"BLOCK")
        weak={r["path"] for r in result["findings"] if r["classification"]=="weakened"}
        self.assertTrue({"qualification","external_eval","resilience.throttle"}<=weak)

    def test_ambiguous_routing_prompt_retry_and_sampling_changes_redacted(self):
        old=strict_fixture()
        def modify(p):
            p["target"]["url"]="https://private.example.invalid/path?token=SECRET"
            p["target"]["headers_env"]={"Authorization":"SECRET_ENV"}
            p["target"]["max_retries"]=1
            p["sampling"]["concurrency"]=1
            p["cases"][0]["body"]={"question":"SECRET PROMPT"}
        new=changed(old,modify)
        r=compare_policies(old,new)
        self.assertEqual(r["status"],"BLOCK")
        self.assertNotIn("SECRET",json.dumps(r))
        self.assertTrue(any(x["path"]=="policy.preflight" for x in r["findings"]))

    def test_budget_and_sample_floor_relaxations(self):
        old=strict_fixture()
        new=changed(old,lambda p:(p["execution"].update(max_http_requests=50),p["sampling"].update(min_samples=1)))
        r=compare_policies(old,new)
        self.assertEqual({x["path"] for x in r["findings"] if x["classification"]=="weakened"},
                         {"execution.max_http_requests","sampling.min_samples"})

    def test_trusted_file_pin_and_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            old=Path(td)/"old.json";new=Path(td)/"new.json"
            old.write_text(json.dumps(basic()));new.write_text(json.dumps(basic()))
            sha=hashlib.sha256(old.read_bytes()).hexdigest()
            result=compare_files(old,new,sha)
            self.assertEqual(result["status"],"PASS")
            self.assertTrue(result["approved_file_pin_checked"])
            self.assertNotIn("sensitive-test-prompt",json.dumps(result))
            self.assertEqual(result["integrity_sha256"],digest({k:v for k,v in result.items() if k!="integrity_sha256"}))
            with self.assertRaises(PolicyError):
                compare_files(old,new,"0"*64)

    def test_changed_required_external_ids_and_cost_measurement(self):
        old=strict_fixture()
        new=changed(old,lambda p:(p["external_eval"].update(required_ids=[]),
                                  p["target"]["cost"].update(usd_pointer="/different")))
        r=compare_policies(old,new)
        categories={x["path"]:x["classification"] for x in r["findings"]}
        self.assertEqual(categories["external_eval.required_ids"],"weakened")
        self.assertEqual(categories["target.cost"],"review")


class StrictTests(unittest.TestCase):
    def test_capture_plan_is_offline_and_requires_pinned_suite(self):
        p=strict_fixture()
        # Credential values are not required for strict offline lint.
        p["target"]["headers_env"]={"Authorization":"ABSENT_STRICT_TEST_ENV"}
        with patch("llm_promote.release_http.request_bytes",side_effect=AssertionError("no network")):
            r=strict_doctor(p,capture_baseline=True,challenge_suite=SUITE)
        self.assertEqual(r["status"],"PASS")
        self.assertFalse(r["production_evidence"])
        self.assertFalse(r["baseline_verified"])
        self.assertTrue(r["pinned_qualification_passed"])

    def test_weak_policy_and_missing_pin_are_blocked(self):
        weak=validate_policy(basic())
        weak["cases"][0]["assertions"]={"contains":{"/answer":"yes"}}
        weak["cases"][0]["critical"]=False
        r=strict_doctor(weak)
        self.assertEqual(r["status"],"BLOCK")
        self.assertTrue({"missing_pinned_qualification","missing_baseline_pin","missing_execution_budget",
                         "no_critical_case","no_exact_assertion","missing_comparison"}<={i["code"] for i in r["issues"]})

    def test_strict_candidate_baseline_must_be_pinned_verified_and_matching(self):
        # Real local baseline with the pinned offline suite, but no drills/external
        # test needed here: build compact independently supplied qualification fixture.
        with tempfile.TemporaryDirectory() as td:
            td=Path(td)
            fixtures={"schema_version":1,"controls":{"cases":{"critical":{"status_code":200,"latency_ms":100,
                       "response":{"answer":"yes","price":.001}}}},"challenges":[
                {"id":"err","expect_block":["quality","error_rate","critical_cases","baseline:pass_rate_drop_pp","baseline:case:critical"],
                 "case_overrides":[{"case_id":"critical","status_code":503}]},
                {"id":"slow","expect_block":["p95_latency","baseline:p95_ms"],
                 "case_overrides":[{"case_id":"critical","latency_ms":6000}]},
                {"id":"expensive","expect_block":["inference_cost","baseline:cost_per_1k_usd"],
                 "case_overrides":[{"case_id":"critical","response":{"answer":"yes","price":.1}}]}]}
            suite=td/"suite.json";suite.write_text(json.dumps(fixtures))
            raw=basic();raw["qualification"]={"suite_sha256":hashlib.sha256(suite.read_bytes()).hexdigest()}
            raw["comparison"].update(max_pass_rate_drop_pp=5,max_p95_increase_pct=20)
            raw["execution"]={"max_http_requests":20,"max_duration_s":30}
            with running(ThreadingHTTPServer(("127.0.0.1",0),handler_for(lambda b,n:(200,{"answer":"yes","price":.001})))) as url:
                raw["target"]["url"]=url;p=validate_policy(raw)
                b=check_release(p,"approved",capture_baseline=True,challenge_suite=suite)
            self.assertEqual(b["status"],"PASS")
            path=td/"baseline.json";path.write_text(json.dumps(b));sha=hashlib.sha256(path.read_bytes()).hexdigest()
            kwargs={"baseline":path,"baseline_sha":sha,"baseline_revision":"approved","revision":"candidate","challenge_suite":suite}
            with patch("llm_promote.release_http.request_bytes",side_effect=AssertionError("no network")):
                self.assertEqual(strict_doctor(p,**kwargs)["status"],"PASS")
                self.assertEqual(strict_doctor(p,**{**kwargs,"baseline_sha":"0"*64})["status"],"BLOCK")
                self.assertEqual(strict_doctor(p,**{**kwargs,"revision":"approved"})["status"],"BLOCK")
                self.assertEqual(strict_doctor(p,**{**kwargs,"baseline_revision":"other"})["status"],"BLOCK")

    def test_strict_rejects_probe(self):
        p=EXAMPLES/"qualification-policy.yaml"
        run=subprocess.run([sys.executable,"-m","llm_promote.cli","doctor","--config",str(p),
                            "--strict","--probe"],capture_output=True,text=True)
        self.assertEqual(run.returncode,2)
        self.assertIn("offline",run.stderr)


class MutationTests(unittest.TestCase):
    def test_controls_replayed_offline_with_exact_and_missing_fields(self):
        p=strict_fixture()
        with patch("llm_promote.release_http.request_bytes",side_effect=AssertionError("no network")):
            r=qualify_mutations(p,SUITE)
        self.assertEqual(r["status"],"PASS")
        self.assertEqual(r["generated_count"],r["caught_count"])
        self.assertTrue({"all_http_503","wrong_exact_value","missing_exact_field","high_latency","missing_cost",
                         "missing_fallback_success","wrong_external_revision"}<={row["mutation"] for row in r["mutations"]})
        self.assertNotIn("30 days",json.dumps(r))
        self.assertFalse(r["production_evidence"])
        self.assertTrue(all(x["mutated_samples_failed_quality_without_http_error"]
                            for x in r["mutations"] if "mutated_samples_failed_quality_without_http_error" in x))

    def test_alternatives_are_tested_with_disallowed_values(self):
        p=strict_fixture()
        p["cases"][0]["assertions"]={"equals_any":{"/answer":["30 days","30 calendar days"]}}
        self.assertEqual(qualify_mutations(validate_policy(p),SUITE)["status"],"PASS")

    def test_manual_failure_cannot_be_fixed_by_generated_checks(self):
        p=load_policy(EXAMPLES/"qualification-weak-policy.yaml")
        r=qualify_mutations(p,SUITE)
        self.assertEqual(r["manual_qualification_status"],"BLOCK")
        self.assertEqual(r["status"],"BLOCK")

    def test_unpinned_or_changed_suite_rejected(self):
        p=strict_fixture()
        p.pop("qualification")
        with self.assertRaises(PolicyError):
            qualify_mutations(p,SUITE)
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/"suite.json";f.write_bytes(SUITE.read_bytes()+b" ")
            with self.assertRaises(PolicyError):
                qualify_mutations(strict_fixture(),f)

    def test_nested_json_pointer_and_root(self):
        from llm_promote.policy_mutations import _mutate
        response={"a/b":[{"~key":"yes"}]}
        self.assertEqual(_mutate(response,"/a~1b/0/~0key","bad"),{"a/b":[{"~key":"bad"}]})
        self.assertEqual(_mutate(response,"/a~1b/0/~0key"),{"a/b":[{}]})
        self.assertEqual(response,{"a/b":[{"~key":"yes"}]})
        self.assertEqual(_mutate("yes","","bad"),"bad")

    def test_generated_budget_fails_closed(self):
        with patch("llm_promote.policy_mutations.MAX_MUTATIONS",1):
            with self.assertRaises(PolicyError):
                qualify_mutations(strict_fixture(),SUITE)
