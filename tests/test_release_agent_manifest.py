"""Regression coverage for opt-in agent and declared deployment contracts."""
import copy
import hashlib
import json
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from llm_promote.agent_contract import evaluate, validate_contract
from llm_promote.deployment_manifest import create_manifest, record, changes
from llm_promote.policy_guard import compare_policies, strict_doctor
from llm_promote.policy_mutations import qualify_mutations
from llm_promote.release_demo import handler_for, running
from llm_promote.release_engine import check_release
from llm_promote.release_http import run_sample
from llm_promote.release_policy import PolicyError, digest, validate_policy
from llm_promote.release_qualification import qualify_policy


def config(url="http://127.0.0.1:8080"):
    return {"schema_version":1,"service":"agent-test","environment":"test",
            "target":{"url":url},
            "sampling":{"runs_per_case":20,"concurrency":4},
            "cases":[{"id":"returns","body":{"prompt":"private synthetic prompt"},"critical":False,
                      "assertions":{"equals":{"/answer":"yes"}},
                      "agent_contract":{"evidence_pointer":"/events","required_tools":["lookup_policy"],
                                        "allowed_tools":["lookup_policy","read_order"],"forbidden_tools":["write_order"],
                                        "max_tool_calls":3,"max_calls_per_tool":2,"max_model_calls":4,
                                        "max_total_tokens":1000,"max_tool_errors":0}}],
            "thresholds":{"min_pass_rate":.95,"max_error_rate":.05,"max_p95_ms":5000},
            "comparison":{"max_agent_tokens_increase_pct":25,"max_agent_tool_calls_increase_pct":25,
                          "max_agent_model_calls_increase_pct":25}}


def response():
    return {"answer":"yes","events":{"schema_version":1,"model_calls":2,"input_tokens":100,"output_tokens":50,
             "tool_calls":[{"id":"private-call-identifier","name":"lookup_policy","status":"success"}]}}


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def manifest(revision, model="m1"):
    return {"schema_version":1,"revision":revision,"components":{"model":sha(model),"prompt":sha("p1")}}


def failures(result):
    return {g["name"] for g in result["gates"] if not g["passed"]}


class AgentTests(unittest.TestCase):
    def test_invalid_policy(self):
        for spec in ({"evidence_pointer":"/events"}, {"evidence_pointer":"","max_model_calls":1},
                     {"evidence_pointer":"/a~2","max_model_calls":1},
                     {"evidence_pointer":"/a","required_tools":["x"],"forbidden_tools":["x"]},
                     {"evidence_pointer":"/a","required_tools":["x"],"allowed_tools":[]},
                     {"evidence_pointer":"/a","required_tools":["x","x"]},
                     {"evidence_pointer":"/a","required_tools":["x"],"max_tool_calls":0},
                     {"evidence_pointer":"/a","max_model_calls":True}):
            with self.subTest(spec=spec), self.assertRaises(PolicyError):
                validate_contract(spec)
        p=config(); del p["cases"][0]["agent_contract"]
        with self.assertRaises(PolicyError): validate_policy(p)

    def test_evidence_validation_and_redaction(self):
        spec=config()["cases"][0]["agent_contract"]
        result=evaluate(response(),spec)
        self.assertTrue(result["passed"])
        self.assertEqual(result["total_tokens"],150)
        self.assertNotIn("lookup_policy",json.dumps(result))
        self.assertNotIn("private-call-identifier",json.dumps(result))
        self.assertEqual(evaluate({},spec)["state"],"missing")
        self.assertEqual(evaluate(response(),spec,unavailable=True)["state"],"unavailable")
        for mutate,expected in [
            (lambda e:e.update(input_tokens=True),"invalid"),
            (lambda e:e.update(model_calls=0),"invalid"),
            (lambda e:e["tool_calls"].append(copy.deepcopy(e["tool_calls"][0])),"invalid"),
            (lambda e:e["tool_calls"][0].update(arguments={"secret":"x"}),"invalid"),
            (lambda e:e["tool_calls"].clear(),"measured"),
            (lambda e:e["tool_calls"][0].update(status="error"),"measured"),
            (lambda e:e["tool_calls"][0].update(name="write_order"),"measured"),
            (lambda e:e.update(input_tokens=1001),"measured"),
            (lambda e:e.update(model_calls=5),"measured")]:
            obj=response(); mutate(obj["events"])
            with self.subTest(mutate=mutate):
                row=evaluate(obj,spec)
                self.assertEqual(row["state"],expected)
                self.assertFalse(row["passed"])
                self.assertTrue(row["violations"])

    def test_live_gate_relative_manifest_and_tamper(self):
        active={"response":response()}
        with running(ThreadingHTTPServer(("127.0.0.1",0),handler_for(lambda body,nonce:(200,active["response"])))) as url, tempfile.TemporaryDirectory() as td:
            p=validate_policy(config(url)); path=Path(td)/"baseline.json"
            baseline=check_release(p,"old",capture_baseline=True,deployment_manifest=manifest("old"))
            self.assertEqual(baseline["status"],"PASS")
            self.assertNotIn("private-call-identifier",json.dumps(baseline))
            path.write_text(json.dumps(baseline),encoding="utf-8")
            pin=hashlib.sha256(path.read_bytes()).hexdigest()
            def check(revision="new"):
                return check_release(p,revision,baseline_path=path,baseline_sha=pin,
                                     deployment_manifest=manifest(revision,"m2"))
            passed=check()
            self.assertEqual(passed["status"],"PASS")
            self.assertEqual({r["component"]:r["status"] for r in passed["deployment_changes"]["components"]},
                             {"model":"changed","prompt":"unchanged"})
            active["response"]["events"]["model_calls"]=3
            self.assertEqual(failures(check()),{"baseline:agent_model_calls"})
            active["response"]={"answer":"yes"}
            bad=check()
            self.assertEqual(bad["metrics"]["pass_rate"],1)
            self.assertIn("agent_contract",failures(bad))
            self.assertIsNone(bad["agent_metrics"]["total_tokens"])
            self.assertIn("baseline:agent_total_tokens",failures(bad))
            bad=copy.deepcopy(baseline); bad["samples"][0]["agent_evidence"]["total_tokens"]=999
            bad["integrity_sha256"]=digest({k:v for k,v in bad.items() if k!="integrity_sha256"})
            path.write_text(json.dumps(bad),encoding="utf-8")
            with self.assertRaises(PolicyError): check_release(p,"new",baseline_path=path)
            bad=copy.deepcopy(baseline); bad["deployment_manifest"]["components"]["model"]=sha("tamper")
            bad["integrity_sha256"]=digest({k:v for k,v in bad.items() if k!="integrity_sha256"})
            path.write_text(json.dumps(bad),encoding="utf-8")
            with self.assertRaises(PolicyError): check_release(p,"new",baseline_path=path)

    def test_retried_sample_has_no_agent_evidence(self):
        count=[0]
        def handler(body,nonce):
            count[0]+=1
            return (503,{}) if count[0]==1 else (200,response())
        with running(ThreadingHTTPServer(("127.0.0.1",0),handler_for(handler))) as url:
            raw=config(url); raw["target"]["max_retries"]=1
            p=validate_policy(raw)
            sample=run_sample(p["target"],p["cases"][0],0)
            self.assertTrue(sample["passed"])
            self.assertEqual(sample["attempts"],2)
            self.assertEqual(sample["agent_evidence"]["state"],"unavailable")

    def test_agent_policy_diff(self):
        old=validate_policy(config())
        new=copy.deepcopy(old)
        new["cases"][0]["agent_contract"]["allowed_tools"].append("extra_tool")
        new["cases"][0]["agent_contract"]["max_total_tokens"]=2000
        result=compare_policies(old,validate_policy(new))
        self.assertEqual(result["status"],"BLOCK")
        self.assertEqual({r["path"] for r in result["findings"] if r["classification"]=="weakened"},
                         {"cases.returns.agent_contract.allowed_tools","cases.returns.agent_contract.max_total_tokens"})
        new=copy.deepcopy(old); new["cases"][0]["agent_contract"]["max_model_calls"]=3
        self.assertEqual(compare_policies(old,validate_policy(new))["status"],"PASS")
        new=copy.deepcopy(old); new["comparison"].clear(); new["cases"][0].pop("agent_contract")
        self.assertEqual(compare_policies(old,validate_policy(new))["status"],"BLOCK")
        new=copy.deepcopy(old); new["comparison"].clear()
        issues=strict_doctor(validate_policy(new),capture_baseline=True)["issues"]
        self.assertTrue(any("max_agent_tokens_increase_pct" in x["detail"] for x in issues))

    def test_qualification_and_mutation(self):
        good=response()
        rel=["baseline:agent_tool_calls","baseline:agent_model_calls","baseline:agent_total_tokens"]
        suite={"schema_version":1,
               "controls":{"cases":{"returns":{"status_code":200,"latency_ms":100,"response":good}}},
               "challenges":[
                   {"id":"provider-error","expect_block":["quality","error_rate"],
                    "case_overrides":[{"case_id":"returns","runs":"all","status_code":503}]},
                   {"id":"slow","expect_block":["p95_latency"],
                    "case_overrides":[{"case_id":"returns","runs":"all","latency_ms":6000}]},
                   {"id":"missing-evidence","expect_block":["agent_contract",*rel],
                    "case_overrides":[{"case_id":"returns","runs":[0],"response":{"answer":"yes"}}]}]}
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/"suite.json"; f.write_text(json.dumps(suite),encoding="utf-8")
            raw=config(); raw["qualification"]={"suite_sha256":hashlib.sha256(f.read_bytes()).hexdigest()}
            p=validate_policy(raw)
            q=qualify_policy(p,f)
            self.assertEqual(q["status"],"PASS",q)
            m=qualify_mutations(p,f)
            self.assertEqual(m["status"],"PASS",m)
            self.assertTrue(any(r["mutation"]=="missing_agent_evidence" and r["caught"] for r in m["mutations"]))


class ManifestTests(unittest.TestCase):
    def test_manifest_create_and_status(self):
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/"model.txt"; f.write_text("model v1",encoding="utf-8")
            obj=create_manifest("old",[f"model={f}"],["artifact=sha256:"+sha("artifact")])
            self.assertEqual(obj["components"]["model"],hashlib.sha256(f.read_bytes()).hexdigest())
            old=record(obj,"old"); new=record(manifest("new"),"new")
            self.assertEqual(changes(None,new)["status"],"baseline_manifest_unavailable")
            self.assertEqual(changes(old,None)["status"],"candidate_manifest_unavailable")
            self.assertEqual({r["component"]:r["status"] for r in changes(old,new)["components"]},
                             {"artifact":"removed","model":"changed","prompt":"added"})
            with self.assertRaises(PolicyError): create_manifest("old",[f"model={f}"],["model="+sha("duplicate")])
        for obj in (manifest("wrong"),{"schema_version":1,"revision":"old","components":{"unknown":sha("a")}},
                    {"schema_version":1,"revision":"old","components":{"model":"secret"}}):
            with self.assertRaises(PolicyError): record(obj,"old")

    def test_wrong_manifest_rejected_before_network(self):
        calls=[]
        def handler(body,nonce):
            calls.append(1);return 200,response()
        with running(ThreadingHTTPServer(("127.0.0.1",0),handler_for(handler))) as url:
            p=validate_policy(config(url))
            with self.assertRaises(PolicyError):
                check_release(p,"right",capture_baseline=True,deployment_manifest=manifest("wrong"))
        self.assertFalse(calls)


if __name__=="__main__":
    unittest.main()
