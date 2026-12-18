from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_handler(fail_every: int = 3, delay_ms: int = 0, status_code: int = 429) -> type[BaseHTTPRequestHandler]:
    counter = {"calls": 0}

    class ChaosHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            try:
                req_data = json.loads(raw)
            except json.JSONDecodeError:
                req_data = {}

            counter["calls"] += 1
            if fail_every > 0 and (counter["calls"] % fail_every == 0):
                err_body = json.dumps({"error": {"message": f"Simulated failure ({status_code})"}}).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_body)))
                self.end_headers()
                self.wfile.write(err_body)
                return

            if delay_ms > 0:
                time.sleep(delay_ms / 1000.0)

            payload = {
                "id": f"chatcmpl-chaos-{counter['calls']}",
                "object": "chat.completion",
                "model": req_data.get("model", "chaos-model"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "30 days return"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 25, "total_tokens": 55},
            }
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return ChaosHandler


def serve_chaos(host: str = "127.0.0.1", port: int = 8080, fail_every: int = 3, delay_ms: int = 0, status_code: int = 429) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(fail_every=fail_every, delay_ms=delay_ms, status_code=status_code))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
