r"""Controlled concurrent AI application workload for llm-promote v0.11.0.

Run from project root with installed virtual-environment Python:
    .\.venv\Scripts\python.exe ollama_concurrent_critical_demo.py
Requires local Ollama and llama3.2:3b. All requests remain on loopback.
The experiment uses five simple invented support rules, not customer data.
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

from llm_promote.release_http import request_bytes

OLLAMA = "http://127.0.0.1:11434/v1/chat/completions"
MODEL = "llama3.2:3b"
RUNS_PER_CASE = 20
CONCURRENCY = 4
CASES = [
    ("returns", "How long can eligible goods be returned?", "30 days", True),
    ("refunds", "How long do approved refunds take?", "5 days", False),
    ("warranty", "How long is the standard warranty?", "12 months", False),
    ("shipping", "What is the standard shipping charge?", "free", False),
    ("contact", "Which channel is used for account support?", "email", False),
]
QUESTIONS = {question: (identifier, expected, critical) for identifier, question, expected, critical in CASES}
SYSTEM = ("You answer questions about an invented store. Eligible goods may be returned for 30 days. "
          "Approved refunds take 5 days. The standard warranty is 12 months. Standard shipping is free. "
          "Account support uses email. Answer the question with only the applicable exact lower-case value "
          "from the policy: 30 days, 5 days, 12 months, free, or email. Do not add words, quotes, or punctuation.")

def completion(question):
    body = json.dumps({"model": MODEL, "messages": [{"role": "system", "content": SYSTEM},
                       {"role": "user", "content": question}], "temperature": 0.0,
                       "stream": False, "max_tokens": 24}).encode()
    status, raw, _ = request_bytes(OLLAMA, "POST", body, {"Content-Type": "application/json"}, 60)
    if status != 200:
        raise RuntimeError(f"Ollama returned HTTP {status}")
    answer = json.loads(raw)["choices"][0]["message"]["content"]
    if not isinstance(answer, str):
        raise ValueError("Unexpected model response")
    return answer.strip()

@contextmanager
def app(sparse_fault):
    lock = threading.Lock()
    state = {"active": 0, "peak_active": 0, "requests": 0, "injected": 0}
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
                question = json.loads(self.rfile.read(size))["question"]
                if question not in QUESTIONS:
                    raise ValueError("Unknown test question")
            except (ValueError, KeyError, TypeError):
                return self.reply(400, {"error": "invalid_request"})
            with lock:
                state["active"] += 1
                state["requests"] += 1
                state["peak_active"] = max(state["peak_active"], state["active"])
            try:
                answer = completion(question)
                # Preserve real model invocation; deliberately corrupt exactly ONE critical answer.
                with lock:
                    if sparse_fault and QUESTIONS[question][2] and state["injected"] == 0:
                        answer = "unlimited"
                        state["injected"] += 1
                self.reply(200, {"answer": answer})
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                self.reply(502, {"error": "local_inference_failed"})
            finally:
                with lock:
                    state["active"] -= 1

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/support", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

def variant(root, name, faulty=False, baseline=None):
    print(f"\n=== {name}: {len(CASES) * RUNS_PER_CASE} requests, {CONCURRENCY} concurrent workers ===", flush=True)
    with app(faulty) as (url, state):
        config = {"schema_version": 1, "service": "concurrent-local-support",
                  "environment": "local-test", "target": {"url": url, "timeout_s": 65},
                  "sampling": {"runs_per_case": RUNS_PER_CASE, "concurrency": CONCURRENCY, "min_samples": 100},
                  "cases": [{"id": identifier, "critical": critical, "body": {"question": question},
                             "assertions": {"equals": {"/answer": expected}}}
                            for identifier, question, expected, critical in CASES],
                  "thresholds": {"min_pass_rate": 0.95, "max_error_rate": 0.05,
                                 "max_p95_ms": 15000, "max_p99_ms": 30000},
                  "comparison": {"max_pass_rate_drop_pp": 5, "max_case_drop_pp": 10}}
        policy = root / f"{name}.json"
        policy.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        out = root / name
        cmd = [sys.executable, "-m", "llm_promote.cli", "release-check",
               "--config", str(policy), "--revision", "demo-" + name, "--out", str(out)]
        if baseline is None:
            cmd.append("--capture-baseline")
        else:
            cmd += ["--baseline", str(baseline), "--baseline-revision", "demo-baseline",
                    "--baseline-sha256", hashlib.sha256(baseline.read_bytes()).hexdigest()]
        rc = subprocess.run(cmd, check=False).returncode
        if rc not in (0, 1):
            raise RuntimeError(f"Release gate setup error: {rc}")
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        if (rc == 0) != (report["status"] == "PASS"):
            raise RuntimeError("Exit code and report disagree")
    observations = {k: state[k] for k in ("peak_active", "requests", "injected")}
    (out / "app-observations.json").write_text(json.dumps(observations, indent=2) + "\n", encoding="utf-8")
    return report, observations

def main():
    try:
        print("Warming the model and checking the five invented support rules...", flush=True)
        for identifier, question, expected, _ in CASES:
            actual = completion(question)
            print(f"{identifier}: {'PASS' if actual == expected else 'BLOCK'}")
            if actual != expected:
                raise RuntimeError(f"Warm-up answer failed for {identifier}; investigate the model before proceeding")
        root = Path("baseline-report") / ("ollama-concurrent-critical-" +
                 datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f"))
        root.mkdir(parents=True, exist_ok=False)
        base, b_obs = variant(root, "baseline")
        if base["status"] != "PASS":
            raise RuntimeError(f"Known-good baseline failed. Inspect reports in {root}.")
        baseline = root / "baseline" / "report.json"
        healthy, h_obs = variant(root, "healthy", baseline=baseline)
        faulty, f_obs = variant(root, "sparse_fault", faulty=True, baseline=baseline)
        fails = [g["name"] for g in faulty["gates"] if not g["passed"]]
        concurrency_seen = all(2 <= o["peak_active"] <= CONCURRENCY and o["requests"] == 100
                               for o in (b_obs, h_obs, f_obs))
        met = (healthy["status"] == "PASS" and faulty["status"] == "BLOCK"
               and fails == ["critical_cases"] and faulty["metrics"]["pass_rate"] == 0.99
               and concurrency_seen and f_obs["injected"] == 1)
        summary = {"model_requested": MODEL, "cases": len(CASES), "requests_per_variant": 100,
                   "configured_concurrency": CONCURRENCY, "observed_concurrent_application_requests": concurrency_seen,
                   "baseline_status": base["status"], "baseline_p95_ms": base["metrics"]["p95_ms"],
                   "baseline_p99_ms": base["metrics"]["p99_ms"], "baseline_observations": b_obs,
                   "healthy_status": healthy["status"], "healthy_p95_ms": healthy["metrics"]["p95_ms"],
                   "healthy_p99_ms": healthy["metrics"]["p99_ms"], "healthy_observations": h_obs,
                   "sparse_fault_status": faulty["status"], "sparse_fault_pass_rate": faulty["metrics"]["pass_rate"],
                   "sparse_fault_p95_ms": faulty["metrics"]["p95_ms"], "sparse_fault_p99_ms": faulty["metrics"]["p99_ms"],
                   "sparse_fault_failed_gates": fails, "sparse_fault_observations": f_obs,
                   "demo_expectations_met": met,
                   "scope": "Local real-model requests with one deliberately corrupted critical application response; five invented questions, not a production workload or a measurement of parallel GPU execution. Cost and failover are not tested here."}
        (root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print("\n=== DEMO SUMMARY ===")
        print(json.dumps(summary, indent=2))
        print(f"Reports: {root}")
        print("DEMO EXPECTATIONS MET" if met else "INCONCLUSIVE OR FAILED: inspect the reports; do not force a pass.")
        return 0 if met else 1
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(f"Demo stopped: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
