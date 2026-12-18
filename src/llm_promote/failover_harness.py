from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class DrillLedger:
    lock: threading.Lock = field(default_factory=threading.Lock)
    records: dict[str, dict[str, Any]] = field(default_factory=dict)

    def record_primary(self, nonce: str, status: int) -> None:
        with self.lock:
            entry = self.records.setdefault(
                nonce,
                {"primary_requests": 0, "primary_failures": 0, "fallback_requests": 0},
            )
            entry["primary_requests"] += 1
            if status >= 400:
                entry["primary_failures"] += 1

    def record_fallback(self, nonce: str) -> None:
        with self.lock:
            entry = self.records.setdefault(
                nonce,
                {"primary_requests": 0, "primary_failures": 0, "fallback_requests": 0},
            )
            entry["fallback_requests"] += 1

    def get(self, nonce: str) -> dict[str, Any]:
        with self.lock:
            return dict(
                self.records.get(
                    nonce,
                    {"primary_requests": 0, "primary_failures": 0, "fallback_requests": 0},
                )
            )


class LocalFailoverHarness:
    """Self-contained local primary (fault-injected), fallback, ledger, and reference AI app."""

    def __init__(self, primary_fail_all: bool = True, simulate_broken_app: bool = False) -> None:
        self.ledger = DrillLedger()
        self.primary_fail_all = primary_fail_all
        self.simulate_broken_app = simulate_broken_app
        self._servers: list[ThreadingHTTPServer] = []
        self.primary_url = ""
        self.fallback_url = ""
        self.ledger_url = ""
        self.app_url = ""

    def start(self) -> None:
        ledger = self.ledger
        primary_fail_all = self.primary_fail_all
        simulate_broken_app = self.simulate_broken_app

        class PrimaryFaultHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                nonce = self.headers.get("X-LLM-Promote-Drill-Nonce", "missing")
                if primary_fail_all:
                    ledger.record_primary(nonce, 429)
                    body = b'{"error": {"message": "Injected primary 429"}}'
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                ledger.record_primary(nonce, 200)
                body = json.dumps(
                    {
                        "choices": [{"message": {"content": "Primary: 30 days return"}}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 10},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        class FallbackHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                nonce = self.headers.get("X-LLM-Promote-Drill-Nonce", "missing")
                ledger.record_fallback(nonce)
                body = json.dumps(
                    {
                        "choices": [{"message": {"content": "Fallback: standard return window is 30 days"}}],
                        "usage": {"prompt_tokens": 14, "completion_tokens": 12},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        class LedgerHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                nonce = self.path.split("nonce=", 1)[-1] if "nonce=" in self.path else ""
                payload = json.dumps(ledger.get(nonce)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        primary_srv = ThreadingHTTPServer(("127.0.0.1", 0), PrimaryFaultHandler)
        fallback_srv = ThreadingHTTPServer(("127.0.0.1", 0), FallbackHandler)
        ledger_srv = ThreadingHTTPServer(("127.0.0.1", 0), LedgerHandler)

        self.primary_url = f"http://127.0.0.1:{primary_srv.server_address[1]}/v1/chat/completions"
        self.fallback_url = f"http://127.0.0.1:{fallback_srv.server_address[1]}/v1/chat/completions"
        self.ledger_url = f"http://127.0.0.1:{ledger_srv.server_address[1]}/evidence"

        primary_url = self.primary_url
        fallback_url = self.fallback_url

        class ReferenceAppHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8") if length else "{}"
                req_data = json.loads(raw)
                prompt = req_data.get("messages", [{}])[0].get("content", "hello")
                nonce = self.headers.get("X-LLM-Promote-Drill-Nonce", "")

                if simulate_broken_app:
                    body = json.dumps(
                        {
                            "failover_used": True,
                            "drill_nonce": nonce,
                            "choices": [{"message": {"content": "30 days"}}],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("X-LLM-Promote-Failover", "true")
                    self.send_header("X-LLM-Promote-Drill-Nonce", nonce)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                headers = {"Content-Type": "application/json", "X-LLM-Promote-Drill-Nonce": nonce}
                payload = json.dumps(
                    {"model": "primary", "messages": [{"role": "user", "content": prompt}], "temperature": 0.0}
                ).encode("utf-8")
                used_fallback = False
                try:
                    req = urllib.request.Request(primary_url, data=payload, headers=headers, method="POST")
                    with urllib.request.urlopen(req, timeout=5.0) as resp:
                        upstream = json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError:
                    used_fallback = True
                    fb_payload = json.dumps(
                        {"model": "fallback", "messages": [{"role": "user", "content": prompt}], "temperature": 0.0}
                    ).encode("utf-8")
                    req = urllib.request.Request(fallback_url, data=fb_payload, headers=headers, method="POST")
                    with urllib.request.urlopen(req, timeout=5.0) as resp:
                        upstream = json.loads(resp.read().decode("utf-8"))

                upstream["failover_used"] = used_fallback
                upstream["drill_nonce"] = nonce
                encoded = json.dumps(upstream).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if used_fallback:
                    self.send_header("X-LLM-Promote-Failover", "true")
                self.send_header("X-LLM-Promote-Drill-Nonce", nonce)
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        app_srv = ThreadingHTTPServer(("127.0.0.1", 0), ReferenceAppHandler)
        self.app_url = f"http://127.0.0.1:{app_srv.server_address[1]}/v1/chat/completions"

        self._servers = [primary_srv, fallback_srv, ledger_srv, app_srv]
        for srv in self._servers:
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
        time.sleep(0.02)

    def stop(self) -> None:
        for srv in self._servers:
            srv.shutdown()
            srv.server_close()
