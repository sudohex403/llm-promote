"""Small HTTP transport: no redirects, bounded responses, no global proxies."""
from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request

from .release_policy import MAX_FILE, MISSING, PolicyError, headers_from_env, json_load, lookup, number

from .failure_diagnostics import MAX_ERROR_BODY, enrich_from_body, http_category, transport_category

NONCE_HEADER = "X-LLM-Promote-Drill-Nonce"
RETRYABLE = {408, 429, 500, 502, 503, 504}
MAX_RESPONSE = min(MAX_FILE, 2 * 1024 * 1024)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_bytes(url, method, body=None, headers=None, timeout=15):
    """Return HTTP status/body/content type, including for HTTP errors.

    Network I/O errors propagate. Proxies and redirects are deliberately disabled
    to keep credential routing and fault evidence attributable to the configured target.
    """
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        res = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        res = exc
    with res:
        payload = res.read(MAX_RESPONSE + 1)
        if len(payload) > MAX_RESPONSE:
            raise PolicyError("Response exceeds 2 MiB")
        return res.code, payload, res.headers.get("Content-Type", "application/octet-stream")


def check_assertions(response, spec):
    failures = []
    for kind, entries in spec.items():
        for path, expected in ((p, None) for p in entries) if kind == "exists" else entries.items():
            got = lookup(response, path)
            ok = got is not MISSING
            if ok and kind == "equals":
                # JSON bool and int are distinct; canonical encoding also preserves object shape.
                ok = json.dumps(got, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False)
            elif ok and kind == "equals_any":
                # Exact typed equality, not fuzzy matching, coercion or substring checks.
                ok = got is None or type(got) in (str, int, float, bool)
                if ok:
                    encoded = json.dumps(got, allow_nan=False)
                    ok = any(encoded == json.dumps(value, allow_nan=False) for value in expected)
            elif ok and kind == "contains":
                ok = isinstance(got, str) and expected in got
            elif ok and kind == "not_contains":
                ok = isinstance(got, str) and expected not in got
            if not ok:
                failures.append(f"{kind} failed at {path or '[root]'}")
    return failures


def measure_cost(response, spec):
    if not spec:
        return None, "not_configured"
    try:
        if "usd_pointer" in spec:
            amount = lookup(response, spec["usd_pointer"])
            return float(number(amount, "reported_cost")), "reported"
        inp = number(lookup(response, spec["input_tokens_pointer"]), "input_tokens", integer=True)
        out = number(lookup(response, spec["output_tokens_pointer"]), "output_tokens", integer=True)
        total = inp * spec["input_usd_per_1k"] / 1000 + out * spec["output_usd_per_1k"] / 1000
        return float(number(total, "priced_cost")), "estimated_from_reported_tokens"
    except PolicyError:
        return None, "unavailable"


def run_sample(target, case, run_index, *, nonce=None, override_url=None, no_retries=False, capture_response_fields=()):
    h = headers_from_env(target["headers_env"])
    if nonce is not None:
        h[NONCE_HEADER] = nonce
    request_body = None
    if target["method"] != "GET":
        h["Content-Type"] = "application/json"
        request_body = json.dumps(case["body"], ensure_ascii=False, allow_nan=False).encode()
    start = time.perf_counter()
    attempts = 0
    response = None
    status = None
    error = None
    failed_attempts = []
    diagnostic_spec = target.get("error_diagnostics")
    retries = 0 if no_retries else target["max_retries"]
    for i in range(retries + 1):
        attempts += 1
        status = None
        diagnostic_body = None
        try:
            status, data, _ = request_bytes(override_url or target["url"], target["method"], request_body, h, target["timeout_s"])
            if 200 <= status < 300:
                response = json_load(data)
                error = None
                break
            error = f"http_{status}"
            retryable = status in RETRYABLE
            category = http_category(status)
            if diagnostic_spec and len(data) <= MAX_ERROR_BODY:
                diagnostic_body = data
        except (OSError, urllib.error.URLError, TimeoutError, http.client.HTTPException) as exc:
            error = "transport_error"
            category = transport_category(exc)
            retryable = True
        except (PolicyError, ValueError):
            error = "invalid_or_oversize_json_response"
            category = "invalid_or_oversize_response"
            retryable = False
        failed_attempts.append(({"attempt": attempts, "status_code": status, "observed_category": category},
                                diagnostic_body))
        if not retryable or i == retries:
            break
        time.sleep(.05 * (2 ** i))
    latency = (time.perf_counter() - start) * 1000
    reasons = [error] if error else check_assertions(response, case["assertions"])
    cost, source = (None, "unavailable") if error or attempts > 1 else measure_cost(response, target.get("cost"))
    sample = {"case_id": case["id"], "run": run_index, "passed": not reasons,
            "error": error is not None, "status_code": status, "attempts": attempts,
            "latency_ms": latency, "cost_usd": cost, "cost_source": source,
            "reasons": reasons}
    if failed_attempts:
        # Optional parsing happens after the latency measurement and cannot
        # change the established request/retry outcome or the quality gates.
        diagnostics = []
        for row, data in failed_attempts:
            enrich_from_body(row, data, diagnostic_spec)
            diagnostics.append(row)
        sample["failure_diagnostics"] = diagnostics
    if "agent_contract" in case:
        from .agent_contract import evaluate
        sample["agent_evidence"] = evaluate(response, case["agent_contract"], unavailable=error is not None or attempts != 1)
    if capture_response_fields:
        from .response_capture import capture
        sample["captured_fields"] = capture(response, case, capture_response_fields, unavailable=error is not None)
    return sample
