"""Opt-in loopback fault proxy for isolated staging or local drills.

The application must route its two upstream calls through fixed proxy URLs and
propagate the drill nonce. This is not a transparent production traffic proxy.
"""
from __future__ import annotations

import hmac
import http.client
import json
import os
import threading
import time
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .release_http import NONCE_HEADER, request_bytes
from .release_policy import PolicyError, headers_from_env, number, url

MAX_BODY = 1024 * 1024
FAULTS = {"rate_limit": 429, "unavailable": 503, "delay": 503, "timeout": 504}


def valid_nonce(s):
    try:
        return str(uuid.UUID(s)) == s and uuid.UUID(s).version == 4
    except (ValueError, TypeError, AttributeError):
        return False


class _Ledger:
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = OrderedDict()

    def record(self, nonce, kind):
        if not nonce:
            return
        with self.lock:
            now = time.monotonic()
            while self.rows and now - next(iter(self.rows.values()))["touched"] > 600:
                self.rows.popitem(last=False)
            row = self.rows.setdefault(nonce, {"touched": now, "events": []})
            if len(self.rows) > 4096:
                self.rows.popitem(last=False)
                return
            if len(row["events"]) < 128:
                row["events"].append(kind)
            row["touched"] = now
            self.rows.move_to_end(nonce)

    def evidence(self, nonce, fault):
        with self.lock:
            row = self.rows.get(nonce)
            events = list(row["events"]) if row and time.monotonic() - row["touched"] <= 600 else []
        return {"schema_version": 1, "nonce": nonce, "fault": fault, "events": events}


def make_proxy(primary_url, fallback_url, *, fault="rate_limit", delay_ms=1000,
               port=0, primary_key_env=None, fallback_key_env=None,
               evidence_token_env=None, allow_insecure_http=False, upstream_timeout=10):
    if fault not in FAULTS:
        raise PolicyError("Unknown fault scenario")
    number(port, "port", 0, 65535, True)
    number(delay_ms, "delay_ms", 0, 120000, True)
    number(upstream_timeout, "upstream_timeout", .01, 120)
    url(primary_url, "primary URL", allow_insecure_http)
    url(fallback_url, "fallback URL", allow_insecure_http)
    urls = {"primary": primary_url, "fallback": fallback_url}
    keys = {"primary": primary_key_env, "fallback": fallback_key_env}
    for env in (primary_key_env, fallback_key_env, evidence_token_env):
        if env:
            headers_from_env({"Authorization": env})
    ledger = _Ledger()

    class ProxyHandler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *args):
            # No raw URL, headers, request or response content in console logs.
            return

        def reply(self, status, body):
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (OSError, BrokenPipeError):
                pass

        def do_GET(self):
            try:
                parsed = urlsplit(self.path)
            except ValueError:
                self.reply(400, b'{}')
                return
            if parsed.path == "/evidence":
                if evidence_token_env:
                    expected = "Bearer " + os.environ.get(evidence_token_env, "")
                    actual = self.headers.get("Authorization", "")
                    if not os.environ.get(evidence_token_env) or not hmac.compare_digest(actual.encode(), expected.encode()):
                        self.reply(401, b'{}')
                        return
                vals = parse_qs(parsed.query).get("nonce", [])
                if len(vals) != 1 or not valid_nonce(vals[0]):
                    self.reply(400, b'{}')
                    return
                self.reply(200, json.dumps(ledger.evidence(vals[0], fault)).encode())
                return
            self.forward()

        def do_POST(self):
            self.forward()

        def do_PUT(self):
            self.forward()

        def do_PATCH(self):
            self.forward()

        def forward(self):
            route = self.path[1:]
            if route not in urls:
                self.reply(404, b'{}')
                return
            nonce = self.headers.get(NONCE_HEADER, "")
            if nonce and not valid_nonce(nonce):
                self.reply(400, b'{}')
                return
            try:
                if self.headers.get("Transfer-Encoding"):
                    raise ValueError()
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= MAX_BODY:
                    raise ValueError()
                body = self.rfile.read(size) if self.command != "GET" else None
                if size and (body is None or len(body) != size):
                    raise ValueError()
            except (ValueError, OSError):
                self.reply(400, b'{}')
                return

            if route == "primary" and nonce:
                # Only explicit, correlated drill requests are faulted.
                ledger.record(nonce, "primary_fault")
                if fault in ("delay", "timeout"):
                    time.sleep(delay_ms / 1000)
                self.reply(FAULTS[fault], b'{"error":"controlled staging fault"}')
                return

            if route == "fallback":
                ledger.record(nonce, "fallback_attempt")
            h = {"Content-Type": "application/json"}
            if nonce:
                h[NONCE_HEADER] = nonce
            # Do not relay inbound credentials. Use only operator-configured keys.
            try:
                if keys[route]:
                    h["Authorization"] = "Bearer " + headers_from_env({"Authorization": keys[route]})["Authorization"]
                status, raw, _ = request_bytes(urls[route], self.command, body, h, upstream_timeout)
            except (OSError, PolicyError, ValueError, http.client.HTTPException):
                status, raw = 502, b'{"error":"upstream unavailable"}'
            if route == "fallback" and 200 <= status < 300:
                ledger.record(nonce, "fallback_success")
            self.reply(status, raw)

    return ThreadingHTTPServer(("127.0.0.1", port), ProxyHandler)


def serve_proxy(args):
    server = make_proxy(args.primary_url, args.fallback_url, fault=args.fault,
                        delay_ms=args.delay_ms, port=args.port,
                        primary_key_env=args.primary_key_env, fallback_key_env=args.fallback_key_env,
                        evidence_token_env=args.evidence_token_env, allow_insecure_http=args.allow_insecure_http)
    print(f"Fault proxy listening on http://127.0.0.1:{server.server_address[1]} "
          f"({args.fault}); /primary, /fallback, /evidence", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
