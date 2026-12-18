r"""Local teaching demo: real Ollama inference, controlled application regression.

Run using the project's installed virtual-environment Python:
    .\.venv\Scripts\python.exe ollama_regression_demo.py
Requires Ollama listening on localhost with llama3.2:3b already downloaded.
No cloud APIs, credentials, extra dependencies, or Git changes are used.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

MODEL = "llama3.2:3b"
PROMPT = "Respond with the single word READY."
CASE = {"id": "readiness-answer", "critical": True,
        "body": {"question": PROMPT},
        "assertions": {"equals": {"/answer": "READY"}}}
RUNS = 20
OLLAMA = "127.0.0.1"

def inference(question: str) -> str:
    body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": question}],
                       "temperature": 0.0, "stream": False, "max_tokens": 32})
    c = http.client.HTTPConnection(OLLAMA, 11434, timeout=60)
    try:
        c.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read(1024 * 1024 + 1)
        if r.status != 200 or len(data) > 1024 * 1024:
            raise RuntimeError("Ollama request failed")
        value = json.loads(data)["choices"][0]["message"]["content"]
        if not isinstance(value, str):
            raise ValueError("Invalid model response")
        return value.strip()
    finally:
        c.close()

@contextmanager
def application(delay_ms: int):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def reply(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_POST(self):
            if self.path != "/support":
                return self.reply(404, {"error": "not_found"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError("invalid body size")
                question = json.loads(self.rfile.read(size))["question"]
                if question != PROMPT:
                    raise ValueError("only the demo question is allowed")
                answer = inference(question)
                if delay_ms:
                    time.sleep(delay_ms / 1000)
                return self.reply(200, {"answer": answer})
            except (ValueError, KeyError, TypeError, UnicodeError):
                return self.reply(400, {"error": "invalid_request_or_response"})
            except (OSError, RuntimeError, http.client.HTTPException):
                return self.reply(502, {"error": "local_inference_failed"})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/support"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

def run_variant(root: Path, name: str, delay_ms: int, baseline: Path | None = None):
    print(f"\n=== {name}: {RUNS} real-model requests; injected delay={delay_ms} ms ===", flush=True)
    with application(delay_ms) as endpoint:
        config = {"schema_version": 1, "service": "ollama-demo-support",
                  "environment": "local-test", "target": {"url": endpoint, "timeout_s": 65},
                  "sampling": {"runs_per_case": RUNS, "concurrency": 1, "min_samples": RUNS},
                  "cases": [CASE], "thresholds": {"min_pass_rate": 0.95, "max_error_rate": 0.05,
                   "max_p95_ms": 15000},
                  "comparison": {"max_p95_increase_pct": 150, "max_case_drop_pp": 5}}
        # JSON is valid YAML; JSON encoding also avoids a new dependency here.
        path = root / f"{name}.json"
        path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        out = root / name
        cmd = [sys.executable, "-m", "llm_promote.cli", "release-check", "--config", str(path),
               "--revision", "demo-" + name, "--out", str(out)]
        if baseline is None:
            cmd.append("--capture-baseline")
        else:
            cmd += ["--baseline", str(baseline), "--baseline-revision", "demo-baseline",
                    "--baseline-sha256", hashlib.sha256(baseline.read_bytes()).hexdigest()]
        code = subprocess.run(cmd, check=False).returncode
        if code not in (0, 1):
            raise RuntimeError(f"Release gate setup error: exit {code}")
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        if (code == 0) != (report["status"] == "PASS"):
            raise RuntimeError("Report and exit status disagree")
        return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delay-ms", type=int, default=1500,
                        help="Intentional application-side delay in slow candidate")
    args = parser.parse_args()
    if not 100 <= args.delay_ms <= 5000:
        parser.error("delay must be between 100 and 5000 ms")
    try:
        print("Warming up Ollama and checking the demo answer...", flush=True)
        if inference(PROMPT) != "READY":
            raise RuntimeError("Model did not return exactly READY; investigate before running the demo")
        root = Path("baseline-report") / ("ollama-app-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f"))
        root.mkdir(parents=True, exist_ok=False)
        base = run_variant(root, "baseline", 0)
        if base["status"] != "PASS":
            raise RuntimeError("Known-good baseline did not pass; no candidate comparison was attempted")
        baseline = root / "baseline" / "report.json"
        healthy = run_variant(root, "healthy", 0, baseline)
        slow = run_variant(root, "slow", args.delay_ms, baseline)
        gates = {g["name"]: g["passed"] for g in slow["gates"]}
        caught = slow["status"] == "BLOCK" and gates.get("baseline:p95_ms") is False
        quality_ok = gates.get("quality") is True and gates.get("critical_cases") is True
        success = healthy["status"] == "PASS" and caught and quality_ok
        summary = {"model_requested": MODEL, "injected_delay_ms": args.delay_ms,
                   "samples_per_variant": RUNS, "cost_and_failover_tested": False,
                   "baseline_p95_ms": base["metrics"]["p95_ms"],
                   "healthy_p95_ms": healthy["metrics"]["p95_ms"],
                   "slow_p95_ms": slow["metrics"]["p95_ms"],
                   "baseline_status": base["status"], "healthy_status": healthy["status"],
                   "slow_status": slow["status"], "slow_quality_passed": quality_ok,
                   "slow_regression_gate_blocked": caught,
                   "demo_expectations_met": success}
        (root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print("\n=== DEMO SUMMARY ===")
        print(json.dumps(summary, indent=2))
        print(f"Reports: {root}")
        print("DEMO EXPECTATIONS MET" if success else "INCONCLUSIVE OR FAILED: inspect reports; do not change thresholds to force a pass.")
        return 0 if success else 1
    except (OSError, RuntimeError, ValueError, KeyError, http.client.HTTPException) as exc:
        print(f"Demo stopped: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
