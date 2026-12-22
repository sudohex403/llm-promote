"""Promotion receipt security and compatibility tests using synthetic HTTP only."""
import copy
import hashlib
import json
import os
import secrets
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from llm_promote.promotion import (MAX_REPORT_AGE_SECONDS, MAX_TTL_SECONDS, PromotionBlocked,
                                   artifact_sha, issue_receipt, make_intent, read_metadata,
                                   secret_from_env, verify_receipt)
from llm_promote.release_demo import handler_for, running
from llm_promote.release_engine import check_release
from llm_promote.release_policy import PolicyError, digest, validate_policy


def raw_policy(url):
    return {"schema_version": 1, "service": "retail-agent", "environment": "staging",
            "target": {"url": url}, "sampling": {"runs_per_case": 20, "concurrency": 4},
            "cases": [{"id": "returns", "critical": True, "body": {"question": "Return period?"},
                       "assertions": {"equals": {"/answer": "30 days"}}}],
            "thresholds": {"min_pass_rate": .95, "max_error_rate": .05, "max_p95_ms": 5000},
            "comparison": {"max_pass_rate_drop_pp": 5, "max_case_drop_pp": 5}}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def manifest(rev, artifact):
    return {"schema_version": 1, "revision": rev,
            "components": {"artifact": artifact, "prompt": sha(b"prompt v1")}}


class ReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.file = cls.root / "candidate.bin"
        cls.file.write_bytes(b"synthetic immutable candidate")
        cls.artifact = artifact_sha(file=cls.file)
        cls.manifest = manifest("candidate", cls.artifact)
        with running(ThreadingHTTPServer(("127.0.0.1",0), handler_for(lambda body,nonce:(200,{"answer":"30 days"})))) as url:
            cls.p = validate_policy(raw_policy(url))
            b = check_release(cls.p,"baseline",capture_baseline=True,
                              deployment_manifest=manifest("baseline",sha(b"old")))
            cls.base_file = cls.root / "baseline.json"
            cls.base_file.write_text(json.dumps(b),encoding="utf-8")
            cls.base_sha = sha(cls.base_file.read_bytes())
            cls.report = check_release(cls.p,"candidate",baseline_path=cls.base_file,
                                       baseline_sha=cls.base_sha,baseline_revision="baseline",
                                       deployment_manifest=cls.manifest)
        cls.report_path = cls.root / "report.json"
        cls.report_path.write_text(json.dumps(cls.report),encoding="utf-8")
        cls.report_sha = sha(cls.report_path.read_bytes())
        cls.now = int(cls.report["created_epoch"] + cls.report["duration_s"]) + 1
        cls.key = secrets.token_bytes(32)
        cls.intent = make_intent(cls.p,cls.manifest,destination="retail-production",
                                 deployment_id="pipeline-123",baseline_sha=cls.base_sha)
        cls.receipt = issue_receipt(cls.report_path,cls.report_sha,cls.intent,cls.key,staged_artifact_sha=cls.artifact,now=cls.now)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def verify(self, receipt=None, intent=None, manifest_obj=None, artifact=None, key=None, now=None):
        return verify_receipt(self.receipt if receipt is None else receipt,
                              self.intent if intent is None else intent,
                              self.manifest if manifest_obj is None else manifest_obj,
                              self.artifact if artifact is None else artifact,
                              self.key if key is None else key,
                              now=self.now if now is None else now)

    def altered_report(self, mutate):
        report = copy.deepcopy(self.report)
        mutate(report)
        report["integrity_sha256"] = digest({k:v for k,v in report.items() if k!="integrity_sha256"})
        path = self.root/"altered.json";path.write_text(json.dumps(report),encoding="utf-8")
        return path,sha(path.read_bytes())

    def test_approved_artifact_matches_and_key_not_stored(self):
        result=self.verify()
        self.assertEqual(result["status"],"PASS")
        self.assertEqual(result["report_sha256"],self.report_sha)
        self.assertNotIn(self.key.hex(),json.dumps(self.receipt))
        self.assertEqual(artifact_sha(declared_digest="sha256:"+self.artifact), self.artifact)

    def test_issue_rejects_unexpected_staging_artifact(self):
        with self.assertRaises(PromotionBlocked):
            issue_receipt(self.report_path,self.report_sha,self.intent,self.key,
                          staged_artifact_sha=sha(b"different staging artifact"),now=self.now)

    def test_swapped_artifact_and_manifest(self):
        with self.assertRaises(PromotionBlocked): self.verify(artifact=sha(b"swapped"))
        other=copy.deepcopy(self.manifest);other["components"]["prompt"]=sha(b"changed prompt")
        with self.assertRaises(PromotionBlocked): self.verify(manifest_obj=other)

    def test_scope_and_deployment_id_mismatch(self):
        for key,value in (("destination","another-production"),("deployment_id","pipeline-124"),
                          ("service","different"),("revision","different"),
                          ("policy_sha256",sha(b"policy")),("baseline_file_sha256",sha(b"baseline"))):
            obj=copy.deepcopy(self.intent);obj[key]=value
            with self.subTest(key=key),self.assertRaises(PromotionBlocked): self.verify(intent=obj)

    def test_authentication_and_wrong_key(self):
        r=copy.deepcopy(self.receipt);r["payload"]["intent"]["destination"]="other"
        with self.assertRaises(PromotionBlocked): self.verify(receipt=r)
        r=copy.deepcopy(self.receipt);r["hmac_sha256"]="0"*64
        with self.assertRaises(PromotionBlocked): self.verify(receipt=r)
        with self.assertRaises(PromotionBlocked): self.verify(key=secrets.token_bytes(32))

    def test_expiration_and_maximum_ttl(self):
        with self.assertRaises(PromotionBlocked): self.verify(now=self.receipt["payload"]["expires_at"])
        with self.assertRaises(PolicyError):
            issue_receipt(self.report_path,self.report_sha,self.intent,self.key,staged_artifact_sha=self.artifact,ttl=MAX_TTL_SECONDS+1,now=self.now)
        with self.assertRaises(PromotionBlocked):
            issue_receipt(self.report_path,self.report_sha,self.intent,self.key,staged_artifact_sha=self.artifact,
                          now=self.now+MAX_REPORT_AGE_SECONDS)
        with self.assertRaises(PromotionBlocked):
            issue_receipt(self.report_path,self.report_sha,self.intent,self.key,staged_artifact_sha=self.artifact,now=self.now-120)
        # An accepted report near the age limit cannot mint an extension beyond the limit.
        near = self.now+MAX_REPORT_AGE_SECONDS-30
        r=issue_receipt(self.report_path,self.report_sha,self.intent,self.key,staged_artifact_sha=self.artifact,ttl=3600,now=near)
        self.assertLessEqual(r["payload"]["expires_at"],r["payload"]["report_completed_at"]+MAX_REPORT_AGE_SECONDS)
        self.assertEqual(self.verify(receipt=r,now=near)["status"],"PASS")

    def test_pinned_bytes_and_report_integrity(self):
        with self.assertRaises(PromotionBlocked):
            issue_receipt(self.report_path,"0"*64,self.intent,self.key,staged_artifact_sha=self.artifact,now=self.now)
        bad=copy.deepcopy(self.report);bad["duration_s"]=0
        path=self.root/"tampered-report.json";path.write_text(json.dumps(bad),encoding="utf-8")
        with self.assertRaises(PromotionBlocked):
            issue_receipt(path,sha(path.read_bytes()),self.intent,self.key,staged_artifact_sha=self.artifact,now=self.now)

    def test_no_approval_for_baseline_or_failed_gates_or_incomplete_evidence(self):
        for change in (lambda r:r.update(role="baseline"),lambda r:r.update(status="BLOCK"),
                       lambda r:r.update(mode="mock"),lambda r:r["gates"][0].update(passed=False),
                       lambda r:r.update(gates=[g for g in r["gates"] if g["name"]!="quality"]),
                       lambda r:r.update(gates=[g for g in r["gates"] if not g["name"].startswith("baseline:")]),
                       lambda r:r["samples"].pop(),lambda r:r.update(policy_sha256="0"*64),
                       lambda r:r.update(baseline_file_sha256="0"*64)):
            path,pin=self.altered_report(change)
            with self.subTest(change=change),self.assertRaises(PolicyError):
                issue_receipt(path,pin,self.intent,self.key,staged_artifact_sha=self.artifact,now=self.now)
        with self.assertRaises(PromotionBlocked):
            issue_receipt(self.base_file,self.base_sha,self.intent,self.key,staged_artifact_sha=self.artifact,now=self.now)

    def test_report_manifest_mismatch_even_with_valid_internal_hash(self):
        from llm_promote.deployment_manifest import record
        changed=manifest("candidate",sha(b"other"))
        path,pin=self.altered_report(lambda r:r.update(deployment_manifest=record(changed,"candidate")))
        with self.assertRaises(PromotionBlocked):
            issue_receipt(path,pin,self.intent,self.key,staged_artifact_sha=self.artifact,now=self.now)

    def test_intent_requires_artifact_and_relative_baseline(self):
        m=copy.deepcopy(self.manifest); del m["components"]["artifact"]
        with self.assertRaises(PolicyError):
            make_intent(self.p,m,destination="prod",deployment_id="job-1",baseline_sha=self.base_sha)
        p=copy.deepcopy(self.p);p["comparison"]={}
        with self.assertRaises(PolicyError):
            make_intent(p,self.manifest,destination="prod",deployment_id="job-1",baseline_sha=self.base_sha)

    def test_invalid_key_invalid_digest_and_metadata_bound(self):
        with patch.dict(os.environ,{"PROMOTION_TEST_KEY":"not-a-key"}):
            with self.assertRaises(PolicyError): secret_from_env("PROMOTION_TEST_KEY")
        with patch.dict(os.environ,{"PROMOTION_TEST_KEY":self.key.hex()}):
            self.assertEqual(secret_from_env("PROMOTION_TEST_KEY"),self.key)
        with self.assertRaises(PolicyError): artifact_sha(declared_digest="latest")
        path=self.root/"large.json";path.write_bytes(b" "*65537)
        with self.assertRaises(PolicyError): read_metadata(path)
        path.write_text('{"schema_version":1,"schema_version":1}',encoding="utf-8")
        with self.assertRaises(PolicyError): read_metadata(path)
        with self.assertRaises(PolicyError): self.verify(key=b"short")


if __name__=="__main__":
    unittest.main()
