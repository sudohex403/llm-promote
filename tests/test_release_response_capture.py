"""Response evidence is explicit, bounded, private and does not change gates."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from llm_promote.release_demo import handler_for, running
from llm_promote.release_engine import check_release
from llm_promote.release_policy import PolicyError, digest, validate_policy
from llm_promote.response_capture import bounded_value, capture, evidence_markdown, split_evidence, validate_fields
from test_release_contract import basic
from test_release_execution_budget import server, policy


class CaptureTests(unittest.TestCase):
    def test_validation_rejects_unsafe_or_excessive_selection(self):
        for fields in ([""], ["/*"], ["/a", "/a"], ["bad"], ["/a~2"], ["/a\n"], ["/" + "a"*128],
                       ["/a", "/b", "/c", "/d", "/e"], "/answer"):
            with self.subTest(fields=fields), self.assertRaises(PolicyError):
                validate_fields(fields)
        self.assertEqual(validate_fields(["/answer", "/a~1b"]), ["/answer", "/a~1b"])

    def test_missing_null_type_and_size_statuses_are_distinct(self):
        c = {"assertions": {"equals": {"/null": None}}}
        fields = ["/null", "/missing", "/obj", "/large"]
        rows = capture({"null": None, "obj": {"secret": 1}, "large": "x"*500}, c, fields)
        self.assertEqual([r["actual"]["state"] for r in rows], ["value", "missing", "non_scalar", "too_large"])
        self.assertIsNone(rows[0]["actual"]["value"])
        self.assertEqual(rows[0]["expected"], {"state": "value", "value": None})
        self.assertEqual(rows[1]["expected"], {"state": "no_exact_assertion"})
        self.assertEqual(bounded_value(True), {"state": "value", "value": True})
        self.assertEqual(bounded_value(1), {"state": "value", "value": 1})
        self.assertEqual(capture({"null": None}, c, ["/null"], unavailable=True)[0]["actual"], {"state": "unavailable"})

    def test_default_redaction_and_capture_do_not_alter_verdict(self):
        seen = []
        state = {"answer": "yes"}
        def respond(body, nonce):
            seen.append(1)
            return 200, {"answer": state["answer"], "price": .001, "private": "never-selected"}
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(respond))) as url, tempfile.TemporaryDirectory() as td:
            p = validate_policy(basic(url))
            base = check_release(p, "base", capture_baseline=True)
            self.assertEqual(base["status"], "PASS")
            self.assertNotIn("response_evidence", base)
            self.assertNotIn("never-selected", json.dumps(base))
            fp = Path(td) / "report.json"
            fp.write_text(json.dumps(base))
            pin = hashlib.sha256(fp.read_bytes()).hexdigest()
            state["answer"] = "unexpected-secret-answer"
            regular = check_release(p, "regular", baseline_path=fp, baseline_sha=pin)
            before = len(seen)
            opted = check_release(p, "diagnostic", baseline_path=fp, baseline_sha=pin, capture_response_fields=["/answer"])
            self.assertEqual(len(seen) - before, 20)
            self.assertEqual(opted["status"], regular["status"])
            self.assertEqual(opted["status"], "BLOCK")
            self.assertEqual(opted["workload_sha256"], base["workload_sha256"])
            self.assertEqual(opted["contract_sha256"], base["contract_sha256"])
            self.assertEqual([(g["name"], g["passed"]) for g in opted["gates"]],
                             [(g["name"], g["passed"]) for g in regular["gates"]])
            evidence = split_evidence(opted)
            self.assertEqual(evidence["samples"][0]["fields"][0]["actual"]["value"], state["answer"])
            self.assertEqual(evidence["samples"][0]["fields"][0]["expected"]["value"], "yes")
            self.assertEqual(evidence["report_integrity_sha256"], opted["integrity_sha256"])
            self.assertEqual(opted["integrity_sha256"], digest({k:v for k,v in opted.items() if k != "integrity_sha256"}))
            self.assertNotIn(state["answer"], json.dumps(opted))
            self.assertNotIn("never-selected", json.dumps(evidence))
            self.assertNotIn("sensitive-test-prompt", json.dumps(evidence))

    def test_validation_before_network(self):
        with patch("llm_promote.release_engine.run_sample", side_effect=AssertionError("no network")):
            with self.assertRaises(PolicyError):
                check_release(validate_policy(basic()), "bad", capture_baseline=True, capture_response_fields=[""])

    def test_cli_writes_separate_private_files_and_no_values_to_stdout(self):
        def respond(body, nonce):
            return 200, {"answer": "actual-private-value<iframe>x|y", "price": .001}
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(respond))) as url, tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "policy.json"
            cfg.write_text(json.dumps(basic(url)))
            out = Path(td) / "out"
            args = [sys.executable, "-m", "llm_promote.cli", "release-check", "--config", str(cfg), "--revision", "sample",
                    "--capture-baseline", "--capture-response-field", "/answer", "--out", str(out)]
            r = subprocess.run(args, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertNotIn("actual-private-value", r.stdout + r.stderr)
            self.assertNotIn("actual-private-value", (out / "report.json").read_text())
            self.assertNotIn("actual-private-value", (out / "report.md").read_text())
            side = json.loads((out / "response-evidence.json").read_text())
            self.assertEqual(side["samples"][0]["fields"][0]["actual"]["value"], "actual-private-value<iframe>x|y")
            md = (out / "response-evidence.md").read_text()
            self.assertNotIn("<iframe>", md)
            self.assertIn("&#124;", md)
            self.assertEqual(subprocess.run(args, capture_output=True, timeout=20).returncode, 2)

    def test_bounded_worker_preserves_capture_and_request_budget(self):
        with server() as (url, seen):
            p = policy(url, execution={"max_duration_s": 20, "max_http_requests": 20})
            report = check_release(p, "bounded", capture_baseline=True, capture_response_fields=["/answer"])
            self.assertEqual(report["status"], "PASS")
            self.assertEqual(len(seen), 20)
            self.assertEqual(split_evidence(report)["samples"][0]["fields"][0]["actual"]["value"], "30 days")

    def test_unavailable_response_never_captures_error_body(self):
        def respond(body, nonce):
            return 503, {"answer": "private-upstream-error", "price": .001}
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(respond))) as url:
            report = check_release(validate_policy(basic(url)), "bad-http", capture_baseline=True,
                                   capture_response_fields=["/answer"])
            ev = split_evidence(report)
            self.assertEqual(report["status"], "BLOCK")
            self.assertEqual(ev["samples"][0]["fields"][0]["actual"]["state"], "unavailable")
            self.assertNotIn("private-upstream-error", json.dumps(ev))
