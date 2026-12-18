r"""llm-promote local business-quality and HTTP-429 failover experiment.

Run from the project root with the project's installed virtualenv Python:
    .\.venv\Scripts\python.exe ollama_quality_failover_demo.py
Requires the local Ollama models llama3.2:3b and llama3.2:1b.
No cloud services, secrets, extra packages, or production endpoints are used.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import urlencode

from llm_promote.release_http import NONCE_HEADER, request_bytes
from llm_promote.release_proxy import make_proxy

OLLAMA = "http://127.0.0.1:11434/v1/chat/completions"
PRIMARY = "llama3.2:3b"
FALLBACK = "llama3.2:1b"
QUESTION = "What is the standard return window for eligible items?"
GOOD_ANSWER = "30 days"
BAD_ANSWER = "Not 30 days; unlimited"
SYSTEM = ("You are a store support application. The return policy for eligible items "
          "is 30 days. Answer the question using only the exact plain text phrase: 30 days. "
          "Do not include quotes, punctuation, or explanations.")
RUNS = 20
DRILL_ID = "http-429"

def completion(url: str, model: str, nonce: str = ""):
    body = json.dumps({"model": model, "messages": [{"role": "system", "content": SYSTEM},
                       {"role": "user", "content": QUESTION}], "temperature": 0.0,
                       "stream": False, "max_tokens": 32}).encode()
    headers = {"Content-Type": "application/json"}
    if nonce:
        headers[NONCE_HEADER] = nonce
    status, data, _ = request_bytes(url, "POST", body, headers, 70)
    if status != 200:
        return status, None
    answer = json.loads(data)["choices"][0]["message"]["content"]
    if not isinstance(answer, str):
        raise ValueError("Unexpected model response")
    return status, answer.strip()

@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

def application(proxy: str, scenario: str, verified_cached_answer: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def reply(self, status, payload):
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except OSError:
                pass

        def do_POST(self):
            if self.path != "/support":
                return self.reply(404, {"error": "not_found"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError("Unexpected request length")
                if json.loads(self.rfile.read(size))["question"] != QUESTION:
                    raise ValueError("Only the fixed demo question is allowed")
                nonce = self.headers.get(NONCE_HEADER, "")
                status, answer = completion(proxy + "/primary", PRIMARY, nonce)
                if status in (429, 503):
                    if scenario == "broken_fallback" and nonce:
                        # Intentionally defective candidate returns a previously obtained answer
                        # without attempting fallback. The proxy sees the actual primary fault.
                        return self.reply(200, {"answer": verified_cached_answer, "failover_used": True})
                    status, answer = completion(proxy + "/fallback", FALLBACK, nonce)
                if status != 200:
                    return self.reply(502, {"error": "local_provider_failure"})
                if scenario == "bad_quality" and not nonce:
                    # Intentional application output regression after real inference.
                    answer = BAD_ANSWER
                return self.reply(200, {"answer": answer})
            except (ValueError, KeyError, TypeError, UnicodeError):
                return self.reply(400, {"error": "invalid_request_or_response"})
            except (OSError, RuntimeError):
                return self.reply(502, {"error": "local_provider_failure"})
    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)

def run_variant(root: Path, name: str, proxy: str, cached: str, baseline: Path | None = None):
    print(f"\n=== {name}: {RUNS} business-answer requests + one HTTP-429 drill ===", flush=True)
    with running(application(proxy, name, cached)) as endpoint:
        cfg = {"schema_version": 1, "service": "local-support-return-policy",
               "environment": "local-test", "target": {"url": endpoint + "/support", "timeout_s": 90},
               "sampling": {"runs_per_case": RUNS, "concurrency": 1, "min_samples": RUNS},
               "cases": [{"id": "return-window", "body": {"question": QUESTION},
                          "critical": True, "assertions": {"equals": {"/answer": GOOD_ANSWER}}}],
               "thresholds": {"min_pass_rate": .95, "max_error_rate": .05, "max_p95_ms": 15000},
               "comparison": {"max_pass_rate_drop_pp": 5, "max_case_drop_pp": 5},
               "resilience": [{"id": DRILL_ID, "case_id": "return-window", "fault": "rate_limit",
                               "evidence_url": proxy + "/evidence", "max_latency_ms": 60000}]}
        policy = root / f"{name}.json"
        policy.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        out = root / name
        cmd = [sys.executable, "-m", "llm_promote.cli", "release-check",
               "--config", str(policy), "--revision", "demo-" + name, "--out", str(out)]
        if baseline is None:
            cmd.append("--capture-baseline")
        else:
            cmd.extend(["--baseline", str(baseline), "--baseline-revision", "demo-baseline",
                        "--baseline-sha256", hashlib.sha256(baseline.read_bytes()).hexdigest()])
        rc = subprocess.run(cmd, check=False).returncode
        if rc not in (0, 1):
            raise RuntimeError(f"Release gate setup failed: exit {rc}")
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        if (rc == 0) != (report["status"] == "PASS"):
            raise RuntimeError("Exit code and report disagree")
        drill = report["drills"][0]
        status, data, _ = request_bytes(proxy + "/evidence?" + urlencode({"nonce": drill["nonce"]}),
                                        "GET", timeout=5)
        if status != 200:
            raise RuntimeError("Independent evidence capture failed")
        evidence = json.loads(data)
        (out / "proxy-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        return report, evidence

def main():
    try:
        print("Warming both models and checking exact business-policy answer...", flush=True)
        for model in (PRIMARY, FALLBACK):
            status, answer = completion(OLLAMA, model)
            print(f"{model}: HTTP {status}; exact answer {'PASS' if answer == GOOD_ANSWER else 'BLOCK'}")
            if status != 200 or answer != GOOD_ANSWER:
                raise RuntimeError("Warm-up failed; verify both models are installed and can return exactly 30 days")
        root = Path("baseline-report") / ("ollama-quality-failover-" +
               datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f"))
        root.mkdir(parents=True, exist_ok=False)
        # Existing llm-promote proxy is separate from the app HTTP server and owns its
        # ledger; both model endpoints run on the same local Ollama service.
        with running(make_proxy(OLLAMA, OLLAMA, fault="rate_limit", upstream_timeout=60)) as proxy:
            base, base_ev = run_variant(root, "baseline", proxy, GOOD_ANSWER)
            if base["status"] != "PASS":
                raise RuntimeError("Baseline blocked; examine its reports before comparing candidates")
            baseline = root / "baseline" / "report.json"
            healthy, healthy_ev = run_variant(root, "healthy", proxy, GOOD_ANSWER, baseline)
            bad, bad_ev = run_variant(root, "bad_quality", proxy, GOOD_ANSWER, baseline)
            broken, broken_ev = run_variant(root, "broken_fallback", proxy, GOOD_ANSWER, baseline)

        def gates(report):
            return {g["name"]: g["passed"] for g in report["gates"]}
        resil = "resilience:" + DRILL_ID
        correct_events = ["primary_fault", "fallback_attempt", "fallback_success"]
        base_ok = base_ev["events"] == correct_events
        healthy_ok = (healthy["status"] == "PASS" and gates(healthy).get(resil) is True
                      and healthy_ev["events"] == correct_events)
        quality_ok = (bad["status"] == "BLOCK" and gates(bad).get("quality") is False
                      and gates(bad).get("critical_cases") is False
                      and gates(bad).get("error_rate") is True and gates(bad).get(resil) is True
                      and bad_ev["events"] == correct_events)
        broken_ok = (broken["status"] == "BLOCK" and gates(broken).get("quality") is True
                     and gates(broken).get("error_rate") is True
                     and broken["drills"][0]["passed"] is True
                     and gates(broken).get(resil) is False
                     and broken_ev["events"] == ["primary_fault"])
        summary = {
            "primary_model_requested": PRIMARY, "fallback_model_requested": FALLBACK,
            "samples_per_variant": RUNS, "fault_injected": "HTTP 429 on correlated primary request",
            "shared_local_ollama_server": True, "cost_tested": False,
            "baseline_status": base["status"], "baseline_proxy_events": base_ev["events"],
            "healthy_status": healthy["status"], "healthy_proxy_events": healthy_ev["events"],
            "bad_quality_status": bad["status"], "bad_quality_failed_gates": [k for k,v in gates(bad).items() if not v],
            "broken_fallback_status": broken["status"], "broken_fallback_normal_quality_passed": gates(broken).get("quality"),
            "broken_fallback_drill_answer_passed": broken["drills"][0]["passed"],
            "broken_fallback_proxy_events": broken_ev["events"],
            "broken_fallback_failed_gates": [k for k,v in gates(broken).items() if not v],
            "demo_expectations_met": base_ok and healthy_ok and quality_ok and broken_ok,
            "scope": "Controlled local app regressions using Ollama; separate model names, shared daemon and hardware, not separate provider availability."
        }
        (root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print("\n=== DEMO SUMMARY ===")
        print(json.dumps(summary, indent=2))
        print(f"Reports: {root}")
        print("DEMO EXPECTATIONS MET" if summary["demo_expectations_met"] else "INCONCLUSIVE OR FAILED: inspect gates; do not force a pass.")
        return 0 if summary["demo_expectations_met"] else 1
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(f"Demo stopped: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
