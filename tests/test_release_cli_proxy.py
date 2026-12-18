import contextlib
import io
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import yaml

from llm_promote.cli import main
from llm_promote.release_demo import handler_for, running
from llm_promote.release_http import NONCE_HEADER, request_bytes
from llm_promote.release_proxy import FAULTS, make_proxy
from test_release_contract import basic


class CliTests(unittest.TestCase):
    def test_check_returns_exit_codes_and_refuses_overwrite(self):
        state = {"answer": "yes"}
        with running(ThreadingHTTPServer(("127.0.0.1", 0), handler_for(
            lambda body, nonce: (200, {"answer": state["answer"], "price": .001})))) as endpoint, tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            d = Path(temp)
            policy = d / "policy.yaml"
            policy.write_text(yaml.safe_dump(basic(endpoint)))
            assert main(["doctor", "--config", str(policy), "--probe"]) == 0
            args = ["release-check", "--config", str(policy)]
            baseline = d / "base"
            assert main(args + ["--revision", "old", "--capture-baseline", "--out", str(baseline)]) == 0
            assert main(args + ["--revision", "new", "--baseline", str(baseline/"report.json"), "--out", str(d/"pass")]) == 0
            state["answer"] = "incorrect"
            assert main(args + ["--revision", "bad", "--baseline", str(baseline/"report.json"), "--out", str(d/"fail")]) == 1
            before = (d/"fail"/"report.json").read_bytes()
            assert main(args + ["--revision", "bad", "--baseline", str(baseline/"report.json"), "--out", str(d/"fail")]) == 2
            assert (d/"fail"/"report.json").read_bytes() == before
            assert json.loads(before)["status"] == "BLOCK"


class ProxyTests(unittest.TestCase):
    def test_each_proxy_fault_and_authenticated_evidence(self):
        seen = []
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers()
                self.wfile.write(b'{"ok":true}')
        with running(ThreadingHTTPServer(("127.0.0.1",0), Upstream)) as endpoint, patch.dict(os.environ, {"LLMP_TEST_EVIDENCE":"ledger-key","LLMP_TEST_UPSTREAM":"forward-key"}):
            for mode, expected_status in FAULTS.items():
                with self.subTest(mode=mode), running(make_proxy(endpoint, endpoint, fault=mode, delay_ms=1, evidence_token_env="LLMP_TEST_EVIDENCE", fallback_key_env="LLMP_TEST_UPSTREAM")) as proxy:
                    n = str(uuid.uuid4())
                    h = {NONCE_HEADER:n,"Content-Type":"application/json","Authorization":"Bearer inbound-key"}
                    status, _, _ = request_bytes(proxy+"/primary","POST",b"{}",h,2)
                    self.assertEqual(status, expected_status)
                    status, _, _ = request_bytes(proxy+"/fallback","POST",b"{}",h,2)
                    self.assertEqual(status, 200)
                    address = proxy + "/evidence?nonce=" + n
                    self.assertEqual(request_bytes(address,"GET",timeout=2)[0],401)
                    status, raw, _ = request_bytes(address,"GET",headers={"Authorization":"Bearer ledger-key"},timeout=2)
                    self.assertEqual(status, 200)
                    ev = json.loads(raw)
                    self.assertEqual(ev, {"schema_version":1,"nonce":n,"fault":mode,"events":["primary_fault","fallback_attempt","fallback_success"]})
                    self.assertEqual(seen[-1], "Bearer forward-key")
                    # No nonce means no fault injected and no incoming credential forwarded.
                    self.assertEqual(request_bytes(proxy+"/primary","POST",b"{}",{"Authorization":"Bearer inbound-key"},2)[0],200)
                    self.assertIsNone(seen[-1])


if __name__ == "__main__":
    unittest.main()
