from __future__ import annotations

import json
import math
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any


RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
ALLOWED_TOP_LEVEL_KEYS = {"service_name", "environments", "slos", "pricing_per_1k_tokens_usd", "eval_cases"}
ALLOWED_ENV_KEYS = {
    "endpoint",
    "model",
    "api_key_env",
    "failover_verify_mode",
    "app_failover_endpoint",
    "app_failover_model",
    "app_failover_api_key_env",
    "require_fault_observed",
    "require_nonce_echo",
    "require_independent_evidence",
    "drill_evidence_url",
    "fallback_model",
    "chaos_endpoint",
    "fallback_api_key_env",
}
ALLOWED_SLO_KEYS = {
    "max_p95_ms",
    "max_p99_ms",
    "max_cost_per_1k_usd",
    "min_pass_rate",
    "max_error_rate",
    "require_failover_check",
    "max_retries",
    "retry_backoff_base_s",
    "max_p95_regression_pct",
    "max_cost_regression_pct",
    "max_pass_rate_drop_pct",
}
ALLOWED_EVAL_CASE_KEYS = {
    "prompt",
    "must_contain",
    "must_not_contain",
    "regex_match",
    "json_schema_keys",
    "case_sensitive",
    "allow_unasserted",
}


class ConfigValidationError(ValueError):
    """Raised when an SLO, environment, or baseline configuration is invalid or incomplete."""


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevents Authorization headers from leaking across origins on HTTP redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_p = urllib.parse.urlparse(req.full_url)
        new_p = urllib.parse.urlparse(newurl)
        old_origin = (old_p.scheme.lower(), old_p.hostname, old_p.port or (443 if old_p.scheme == "https" else 80))
        new_origin = (new_p.scheme.lower(), new_p.hostname, new_p.port or (443 if new_p.scheme == "https" else 80))
        if old_origin != new_origin:
            for h in list(new_req.headers.keys()):
                if h.lower() == "authorization":
                    del new_req.headers[h]
            for h in list(new_req.unredirected_hdrs.keys()):
                if h.lower() == "authorization":
                    del new_req.unredirected_hdrs[h]
        return new_req


@dataclass
class GateResult:
    name: str
    passed: bool
    detail: str


@dataclass
class ExecutionTraceRecord:
    case_index: int
    run_index: int
    prompt: str
    passed: bool
    attempts: int
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    failure_reasons: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_index": self.case_index,
            "run_index": self.run_index,
            "prompt": self.prompt,
            "passed": self.passed,
            "attempts": self.attempts,
            "latency_ms": round(self.latency_ms, 2),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": round(self.cost_usd, 8),
            "failure_reasons": self.failure_reasons,
            "error": self.error,
        }


@dataclass
class PromotionReport:
    service_name: str
    target_env: str
    is_mock: bool = False
    results: list[GateResult] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    traces: list[ExecutionTraceRecord] = field(default_factory=list)

    @property
    def all_passed(self) -> bool:
        return bool(self.results) and all(r.passed for r in self.results)

    def to_markdown(self) -> str:
        if self.is_mock:
            status = (
                "SIMULATION PASSED (Mock Only — Not Production Evidence)"
                if self.all_passed
                else "SIMULATION FAILED (Mock Gate Failed)"
            )
        else:
            status = "PASSED — Safe to Promote" if self.all_passed else "BLOCKED — Gate Failed"

        lines = [
            f"### `llm-promote` Gate Report: `{self.service_name}` -> `{self.target_env}`",
            f"**Mode:** {'MOCK SIMULATION (NON-PRODUCTION EVIDENCE)' if self.is_mock else 'LIVE / TARGET GATE'}",
            f"**Status:** {status}",
            "",
            "| Gate | Result | Details |",
            "| :--- | :---: | :--- |",
        ]
        for r in self.results:
            icon = "PASS" if r.passed else "FAIL"
            lines.append(f"| {r.name} | **{icon}** | {r.detail} |")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "service_name": self.service_name,
            "target_env": self.target_env,
            "is_mock": self.is_mock,
            "all_passed": self.all_passed,
            "results": [
                {"name": r.name, "passed": r.passed, "detail": r.detail}
                for r in self.results
            ],
            "metrics": self.metrics,
            "traces": [t.to_dict() for t in self.traces],
        }


def _is_finite_number(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _is_non_negative_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _validate_regression_limit(val: Any, name: str) -> float | None:
    if val is None:
        return None
    if not _is_finite_number(val):
        raise ConfigValidationError(f"Regression threshold '{name}' must be a finite number.")
    return float(val)


def validate_config(config: dict[str, Any], target_env: str) -> dict[str, Any]:
    if not isinstance(config, dict) or not config:
        raise ConfigValidationError("Configuration must be a non-empty mapping.")

    unknown_top = set(config.keys()) - ALLOWED_TOP_LEVEL_KEYS
    if unknown_top:
        raise ConfigValidationError(f"Unknown top-level config keys: {', '.join(sorted(unknown_top))}.")

    service_name = config.get("service_name")
    if not isinstance(service_name, str) or not service_name.strip():
        raise ConfigValidationError("'service_name' must be a non-empty string.")

    envs = config.get("environments")
    if not isinstance(envs, dict) or not envs:
        raise ConfigValidationError("'environments' must be a non-empty mapping.")

    if target_env not in envs:
        raise ConfigValidationError(
            f"Environment '{target_env}' not found in config (available: {', '.join(sorted(envs.keys()))})."
        )

    env_cfg = envs[target_env]
    if not isinstance(env_cfg, dict):
        raise ConfigValidationError(f"Environment '{target_env}' must be a mapping.")

    unknown_env = set(env_cfg.keys()) - ALLOWED_ENV_KEYS
    if unknown_env:
        raise ConfigValidationError(
            f"Environment '{target_env}' has unknown keys: {', '.join(sorted(unknown_env))}."
        )

    endpoint = env_cfg.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint.startswith(("http://", "https://")):
        raise ConfigValidationError(f"Environment '{target_env}' requires a valid http(s) 'endpoint'.")

    model = env_cfg.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ConfigValidationError(f"Environment '{target_env}' requires a non-empty 'model'.")

    verify_mode = env_cfg.get("failover_verify_mode", "fallback_probe")
    if verify_mode not in ("fallback_probe", "fallback_reachability", "app_failover"):
        raise ConfigValidationError(
            f"Environment '{target_env}' has invalid 'failover_verify_mode': '{verify_mode}'."
        )

    if verify_mode == "app_failover":
        app_url = env_cfg.get("app_failover_endpoint")
        if not isinstance(app_url, str) or not app_url.startswith(("http://", "https://")):
            raise ConfigValidationError(
                f"Environment '{target_env}' with failover_verify_mode='app_failover' requires a valid 'app_failover_endpoint'."
            )
        if env_cfg.get("require_independent_evidence") is False:
            raise ConfigValidationError(
                f"Environment '{target_env}' cannot disable require_independent_evidence in app_failover mode."
            )

    slos = config.get("slos")
    if not isinstance(slos, dict):
        raise ConfigValidationError("'slos' must be a mapping.")

    unknown_slos = set(slos.keys()) - ALLOWED_SLO_KEYS
    if unknown_slos:
        raise ConfigValidationError(f"Unknown keys in 'slos': {', '.join(sorted(unknown_slos))}.")

    max_p95 = slos.get("max_p95_ms", 2500)
    if not _is_finite_number(max_p95) or float(max_p95) <= 0:
        raise ConfigValidationError("'slos.max_p95_ms' must be a positive finite number.")

    if "max_p99_ms" in slos and slos["max_p99_ms"] is not None:
        if not _is_finite_number(slos["max_p99_ms"]) or float(slos["max_p99_ms"]) <= 0:
            raise ConfigValidationError("'slos.max_p99_ms' must be a positive finite number.")

    max_cost = slos.get("max_cost_per_1k_usd", 1.50)
    if not _is_finite_number(max_cost) or float(max_cost) < 0:
        raise ConfigValidationError("'slos.max_cost_per_1k_usd' must be >= 0.")

    min_pass_rate = slos.get("min_pass_rate", 0.90)
    if not _is_finite_number(min_pass_rate) or not (0.0 <= float(min_pass_rate) <= 1.0):
        raise ConfigValidationError("'slos.min_pass_rate' must be between 0.0 and 1.0.")

    max_error_rate = slos.get("max_error_rate", 0.05)
    if not _is_finite_number(max_error_rate) or not (0.0 <= float(max_error_rate) <= 1.0):
        raise ConfigValidationError("'slos.max_error_rate' must be between 0.0 and 1.0.")

    max_retries = slos.get("max_retries", 2)
    if not _is_non_negative_int(max_retries):
        raise ConfigValidationError("'slos.max_retries' must be an integer >= 0.")

    retry_backoff = slos.get("retry_backoff_base_s", 0.1)
    if not _is_finite_number(retry_backoff) or float(retry_backoff) < 0:
        raise ConfigValidationError("'slos.retry_backoff_base_s' must be >= 0.")

    for reg_key in ("max_p95_regression_pct", "max_cost_regression_pct", "max_pass_rate_drop_pct"):
        _validate_regression_limit(slos.get(reg_key), reg_key)

    pricing_map = config.get("pricing_per_1k_tokens_usd")
    if pricing_map is not None:
        if not isinstance(pricing_map, dict):
            raise ConfigValidationError("'pricing_per_1k_tokens_usd' must be a mapping.")
        for p_model, p_vals in pricing_map.items():
            if not isinstance(p_vals, dict):
                raise ConfigValidationError(f"Pricing for '{p_model}' must be a mapping.")
            for field_name in ("input", "output"):
                val = p_vals.get(field_name, 0.0)
                if not _is_finite_number(val) or float(val) < 0:
                    raise ConfigValidationError(f"Pricing '{p_model}.{field_name}' must be >= 0.")

    eval_cases = config.get("eval_cases")
    if not isinstance(eval_cases, list) or not eval_cases:
        raise ConfigValidationError("'eval_cases' must be a non-empty list.")

    for idx, case in enumerate(eval_cases):
        if not isinstance(case, dict):
            raise ConfigValidationError(f"eval_cases[{idx}] must be a mapping.")
        unknown_case = set(case.keys()) - ALLOWED_EVAL_CASE_KEYS
        if unknown_case:
            raise ConfigValidationError(f"eval_cases[{idx}] has unknown keys: {', '.join(sorted(unknown_case))}.")
        if not isinstance(case.get("prompt"), str) or not case["prompt"].strip():
            raise ConfigValidationError(f"eval_cases[{idx}] requires a non-empty 'prompt'.")

        has_valid_assertion = False
        for s_key in ("must_contain", "must_not_contain", "regex_match"):
            val = case.get(s_key)
            if val is not None:
                if not isinstance(val, str) or not val.strip():
                    raise ConfigValidationError(f"eval_cases[{idx}].{s_key} must be a non-empty string.")
                has_valid_assertion = True
        schema_keys = case.get("json_schema_keys")
        if schema_keys is not None:
            if not isinstance(schema_keys, list) or not schema_keys or not all(
                isinstance(k, str) and k.strip() for k in schema_keys
            ):
                raise ConfigValidationError(f"eval_cases[{idx}].json_schema_keys must be a non-empty string list.")
            has_valid_assertion = True

        if not has_valid_assertion and not bool(case.get("allow_unasserted", False)):
            raise ConfigValidationError(f"eval_cases[{idx}] has no non-empty quality assertion configured.")

        if case.get("regex_match"):
            try:
                re.compile(str(case["regex_match"]))
            except re.error as exc:
                raise ConfigValidationError(f"eval_cases[{idx}].regex_match is invalid regex: {exc}") from exc

    return env_cfg


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def _build_headers(env_cfg: dict[str, Any], env_var_key: str = "api_key_env") -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    api_key_env = env_cfg.get(env_var_key)
    if api_key_env:
        token = os.environ.get(str(api_key_env), "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
    return headers


def _resolve_pricing(config: dict[str, Any], model: str) -> tuple[float, float]:
    pricing_map = config.get("pricing_per_1k_tokens_usd", {}) or {}
    entry = pricing_map.get(model) or pricing_map.get("default") or {"input": 0.0005, "output": 0.0015}
    return float(entry.get("input", 0.0)), float(entry.get("output", 0.0))


def _call_chat_endpoint(
    endpoint: str,
    model: str,
    prompt: str,
    headers: dict[str, str],
    timeout_s: float = 20.0,
) -> tuple[str, int, int, float, dict[str, Any], dict[str, str]]:
    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
        }
    ).encode("utf-8")

    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    start = time.perf_counter()
    with opener.open(req, timeout=timeout_s) as resp:
        raw_text = resp.read().decode("utf-8")
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
    elapsed_ms = (time.perf_counter() - start) * 1000.0

    body = json.loads(raw_text)
    if not isinstance(body, dict):
        raise ValueError("Malformed model response: root JSON is not an object.")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("Malformed model response: missing valid 'choices' list.")
    message = choices[0].get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("Malformed model response: missing 'choices[0].message.content' string.")

    content = message["content"]
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    raw_in = usage.get("prompt_tokens", max(1, len(prompt) // 4))
    raw_out = usage.get("completion_tokens", max(1, len(content) // 4))
    if not _is_finite_number(raw_in) or float(raw_in) < 0 or float(raw_in) % 1 != 0:
        raise ValueError(f"Invalid prompt_tokens usage value: {raw_in!r}.")
    if not _is_finite_number(raw_out) or float(raw_out) < 0 or float(raw_out) % 1 != 0:
        raise ValueError(f"Invalid completion_tokens usage value: {raw_out!r}.")

    return content, int(raw_in), int(raw_out), elapsed_ms, body, resp_headers


def _fetch_drill_evidence(evidence_url: str, nonce: str) -> dict[str, Any]:
    sep = "&" if "?" in evidence_url else "?"
    url = f"{evidence_url}{sep}nonce={urllib.parse.quote(nonce)}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Drill evidence ledger returned non-object JSON.")
    return data


def _is_strict_failover_signal(body: dict[str, Any], resp_headers: dict[str, str]) -> bool:
    if resp_headers.get("x-llm-promote-failover", "").strip().lower() == "true":
        return True
    return body.get("failover_used") is True


def _evaluate_assertions(reply: str, case: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    case_sensitive = bool(case.get("case_sensitive", False))
    haystack = reply if case_sensitive else reply.lower()

    if case.get("must_contain") is not None:
        needle = str(case["must_contain"]) if case_sensitive else str(case["must_contain"]).lower()
        if needle not in haystack:
            reasons.append(f"missing expected substring '{case['must_contain']}'")
    if case.get("must_not_contain") is not None:
        forbidden = str(case["must_not_contain"]) if case_sensitive else str(case["must_not_contain"]).lower()
        if forbidden in haystack:
            reasons.append(f"contained disallowed substring '{case['must_not_contain']}'")
    if case.get("regex_match"):
        flags = 0 if case_sensitive else re.IGNORECASE
        if not re.search(str(case["regex_match"]), reply, flags=flags):
            reasons.append(f"did not match regex '{case['regex_match']}'")
    if case.get("json_schema_keys"):
        try:
            parsed = json.loads(reply)
            if not isinstance(parsed, dict):
                reasons.append("response JSON root was not an object")
            else:
                missing = [k for k in case["json_schema_keys"] if k not in parsed]
                if missing:
                    reasons.append(f"missing JSON keys: {', '.join(missing)}")
        except json.JSONDecodeError:
            reasons.append("response was not valid JSON for json_schema_keys check")
    return len(reasons) == 0, reasons


def evaluate_promotion(
    config: dict[str, Any],
    target_env: str = "production",
    mock: bool = False,
    runs_per_case: int = 1,
    concurrency: int = 1,
    baseline: dict[str, Any] | None = None,
    max_p95_regression_pct: float | None = None,
    max_cost_regression_pct: float | None = None,
    max_pass_rate_drop_pct: float | None = None,
) -> PromotionReport:
    if not isinstance(runs_per_case, int) or isinstance(runs_per_case, bool) or runs_per_case < 1:
        raise ConfigValidationError("--runs must be an integer >= 1.")
    if not isinstance(concurrency, int) or isinstance(concurrency, bool) or concurrency < 1:
        raise ConfigValidationError("--concurrency must be an integer >= 1.")

    env_cfg = validate_config(config, target_env)
    service_name = str(config["service_name"]).strip()
    model_name = str(env_cfg["model"]).strip()
    slos = config["slos"]
    eval_cases = config["eval_cases"]
    in_price_1k, out_price_1k = _resolve_pricing(config, model_name)

    max_p95_ms = float(slos.get("max_p95_ms", 2500))
    max_p99_ms = float(slos["max_p99_ms"]) if slos.get("max_p99_ms") is not None else None
    max_cost_1k = float(slos.get("max_cost_per_1k_usd", 1.50))
    min_pass_rate = float(slos.get("min_pass_rate", 0.90))
    max_error_rate = float(slos.get("max_error_rate", 0.05))
    require_failover = bool(slos.get("require_failover_check", True))
    max_retries = int(slos.get("max_retries", 2))
    backoff_base_s = float(slos.get("retry_backoff_base_s", 0.1))

    p95_reg_limit = _validate_regression_limit(
        max_p95_regression_pct if max_p95_regression_pct is not None else slos.get("max_p95_regression_pct"),
        "max_p95_regression_pct",
    )
    cost_reg_limit = _validate_regression_limit(
        max_cost_regression_pct if max_cost_regression_pct is not None else slos.get("max_cost_regression_pct"),
        "max_cost_regression_pct",
    )
    pass_drop_limit = _validate_regression_limit(
        max_pass_rate_drop_pct if max_pass_rate_drop_pct is not None else slos.get("max_pass_rate_drop_pct"),
        "max_pass_rate_drop_pct",
    )

    if any(x is not None for x in (p95_reg_limit, cost_reg_limit, pass_drop_limit)) and baseline is None:
        raise ConfigValidationError("Regression thresholds are configured, but no --baseline report was provided.")

    primary_headers = _build_headers(env_cfg, "api_key_env")
    fallback_headers = _build_headers(env_cfg, "fallback_api_key_env")
    app_failover_headers = _build_headers(env_cfg, "app_failover_api_key_env")

    report = PromotionReport(service_name=service_name, target_env=target_env, is_mock=mock)
    tasks = [(idx, run_idx, case) for idx, case in enumerate(eval_cases) for run_idx in range(runs_per_case)]

    def _run_one(idx: int, run_idx: int, case: dict[str, Any]) -> ExecutionTraceRecord:
        prompt = case["prompt"]
        if mock:
            elapsed = 350.0 + (idx * 160.0) + (run_idx * 35.0)
            if case.get("json_schema_keys"):
                reply = json.dumps({k: "ok" for k in case["json_schema_keys"]})
            else:
                hint = case.get("must_contain") or case.get("regex_match") or "ok"
                reply = f"Mock simulation response covering {hint}."
            in_tok, out_tok = 45, 65
            matched, reasons = _evaluate_assertions(reply, case)
            req_cost = ((in_tok / 1000.0) * in_price_1k) + ((out_tok / 1000.0) * out_price_1k)
            return ExecutionTraceRecord(idx, run_idx, prompt, matched, 1, elapsed, in_tok, out_tok, req_cost, reasons, None)

        attempts_used = 0
        cum_in = 0
        cum_out = 0
        cum_cost = 0.0
        last_err: str | None = None
        start = time.perf_counter()

        for attempt in range(max_retries + 1):
            attempts_used = attempt + 1
            try:
                reply, in_tok, out_tok, _ms, _body, _rh = _call_chat_endpoint(
                    env_cfg["endpoint"], model_name, prompt, primary_headers
                )
                wall_ms = (time.perf_counter() - start) * 1000.0
                cum_in += in_tok
                cum_out += out_tok
                cum_cost += ((in_tok / 1000.0) * in_price_1k) + ((out_tok / 1000.0) * out_price_1k)
                matched, reasons = _evaluate_assertions(reply, case)
                return ExecutionTraceRecord(idx, run_idx, prompt, matched, attempts_used, wall_ms, cum_in, cum_out, cum_cost, reasons, None)
            except urllib.error.HTTPError as exc:
                last_err = f"HTTP {exc.code}: {exc.reason}"
                retryable = exc.code in RETRYABLE_HTTP_CODES
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                last_err = f"Connection/response error: {exc}"
                retryable = isinstance(exc, (urllib.error.URLError, TimeoutError))

            if not retryable or attempt >= max_retries:
                break
            sleep_s = (backoff_base_s * (2**attempt)) + random.uniform(0.0, backoff_base_s * 0.25)
            if sleep_s > 0:
                time.sleep(sleep_s)

        wall_ms = (time.perf_counter() - start) * 1000.0
        return ExecutionTraceRecord(idx, run_idx, prompt, False, attempts_used, wall_ms, cum_in, cum_out, cum_cost, [last_err or "request failed"], last_err)

    traces: list[ExecutionTraceRecord] = []
    with ThreadPoolExecutor(max_workers=max(1, min(concurrency, len(tasks)))) as pool:
        for fut in as_completed([pool.submit(_run_one, i, r, c) for i, r, c in tasks]):
            traces.append(fut.result())
    traces.sort(key=lambda t: (t.case_index, t.run_index))
    report.traces = traces

    ok_traces = [t for t in traces if t.error is None]
    err_traces = [t for t in traces if t.error is not None]
    latencies = [t.latency_ms for t in ok_traces]
    passed_cases = sum(1 for t in traces if t.passed)
    total_cost = sum(t.cost_usd for t in traces)
    total_attempts = sum(t.attempts for t in traces)
    total_retries = sum(max(0, t.attempts - 1) for t in traces)
    total_samples = len(tasks)
    err_rate = (len(err_traces) / total_samples) if total_samples else 0.0
    pass_rate = (passed_cases / total_samples) if total_samples else 0.0

    report.results.append(
        GateResult(
            "Error Rate Gate",
            err_rate <= max_error_rate,
            f"{len(err_traces)}/{total_samples} errored ({err_rate:.1%} vs {max_error_rate:.1%} max; {total_retries} retries across {total_attempts} attempts)",
        )
    )
    report.results.append(
        GateResult(
            "Quality Gate",
            (pass_rate >= min_pass_rate) and (len(err_traces) == 0),
            f"{passed_cases}/{total_samples} passed ({pass_rate:.0%} vs {min_pass_rate:.0%} min)",
        )
    )
    p50_ms = _percentile(latencies, 50)
    p95_ms = _percentile(latencies, 95)
    p99_ms = _percentile(latencies, 99)
    report.results.append(
        GateResult(
            "Latency SLO (p95)",
            bool(latencies) and (p95_ms <= max_p95_ms),
            f"p95 {p95_ms:.1f} ms (p50 {p50_ms:.1f} ms, p99 {p99_ms:.1f} ms, retry-inclusive) vs {max_p95_ms:.0f} ms max" if latencies else "no successful samples",
        )
    )
    if max_p99_ms is not None:
        report.results.append(
            GateResult(
                "Latency SLO (p99)",
                bool(latencies) and (p99_ms <= max_p99_ms),
                f"p99 {p99_ms:.1f} ms (retry-inclusive) vs {max_p99_ms:.0f} ms max" if latencies else "no successful samples",
            )
        )
    proj_1k_cost = (total_cost / total_samples) * 1000.0 if total_samples else 0.0
    report.results.append(
        GateResult(
            "Cost per 1k Reqs",
            proj_1k_cost <= max_cost_1k,
            f"${proj_1k_cost:.4f} vs ${max_cost_1k:.2f} max (model='{model_name}', retry-inclusive)",
        )
    )

    if require_failover:
        verify_mode = str(env_cfg.get("failover_verify_mode", "fallback_probe"))
        fallback_model = env_cfg.get("fallback_model")
        require_fault = bool(env_cfg.get("require_fault_observed", True))
        require_nonce = bool(env_cfg.get("require_nonce_echo", False))
        # Independent evidence is mandatory in app_failover mode and cannot be bypassed.
        require_indep = bool(env_cfg.get("require_independent_evidence", True))
        evidence_url = env_cfg.get("drill_evidence_url")

        if mock:
            ok = bool(fallback_model)
            report.results.append(
                GateResult("Chaos Failover (Mock)", ok, f"Mock simulation: fallback '{fallback_model}' configured" if ok else "No fallback_model")
            )
        elif verify_mode == "app_failover":
            app_url = str(env_cfg["app_failover_endpoint"])
            app_model = str(env_cfg.get("app_failover_model") or model_name)
            probe = eval_cases[0]
            nonce = str(uuid.uuid4())
            req_headers = dict(app_failover_headers)
            req_headers["X-LLM-Promote-Drill-Nonce"] = nonce
            try:
                reply, f_in, f_out, elapsed, body, resp_headers = _call_chat_endpoint(
                    app_url, app_model, str(probe["prompt"]), req_headers, timeout_s=10.0
                )
                f_in_p, f_out_p = _resolve_pricing(config, app_model)
                f_1k_cost = (((f_in / 1000.0) * f_in_p) + ((f_out / 1000.0) * f_out_p)) * 1000.0
                assert_ok, assert_reasons = _evaluate_assertions(reply, probe)
                signal_ok = _is_strict_failover_signal(body, resp_headers)
                echoed = resp_headers.get("x-llm-promote-drill-nonce") or str(body.get("drill_nonce", ""))
                nonce_ok = (not require_nonce) or (echoed == nonce)
                lat_ok = elapsed <= max_p95_ms and (max_p99_ms is None or elapsed <= max_p99_ms)
                cost_ok = f_1k_cost <= max_cost_1k

                issues: list[str] = []
                if not assert_ok:
                    issues.append(f"failed assertions: {', '.join(assert_reasons)}")
                if require_fault and not signal_ok:
                    issues.append("no valid failover signal")
                if not nonce_ok:
                    issues.append("nonce mismatch")
                if not lat_ok:
                    issues.append(f"failover latency {elapsed:.1f} ms exceeded SLO")
                if not cost_ok:
                    issues.append(f"failover cost ${f_1k_cost:.4f}/1k exceeded SLO")

                if not require_indep or not evidence_url:
                    issues.append("UNVERIFIED — BLOCKED: independent drill_evidence_url evidence is required")
                else:
                    ev = _fetch_drill_evidence(str(evidence_url), nonce)
                    pf = ev.get("primary_failures")
                    fb = ev.get("fallback_requests")
                    if not _is_non_negative_int(pf):
                        issues.append(f"invalid primary_failures count in ledger: {pf!r} (expected non-negative int)")
                    elif pf < 1:
                        issues.append("independent ledger recorded 0 primary failures")
                    if not _is_non_negative_int(fb):
                        issues.append(f"invalid fallback_requests count in ledger: {fb!r} (expected non-negative int)")
                    elif fb < 1:
                        issues.append("independent ledger recorded 0 fallback invocations")

                if issues:
                    report.results.append(GateResult("Chaos Failover (App)", False, "; ".join(issues)))
                else:
                    report.results.append(
                        GateResult("Chaos Failover (App)", True, f"Verified failover in {elapsed:.1f} ms, ${f_1k_cost:.4f}/1k")
                    )
            except Exception as exc:
                report.results.append(GateResult("Chaos Failover (App)", False, f"Application failover check failed: {exc}"))
        else:
            chaos_url = env_cfg.get("chaos_endpoint")
            if not chaos_url:
                report.results.append(GateResult("Fallback Probe", False, "No chaos_endpoint configured"))
            else:
                try:
                    _call_chat_endpoint(str(chaos_url), str(fallback_model or model_name), "ping", fallback_headers, timeout_s=5.0)
                    report.results.append(GateResult("Fallback Probe", True, f"Fallback target '{chaos_url}' reachable (probe only)"))
                except Exception as exc:
                    report.results.append(GateResult("Fallback Probe", False, f"Fallback target failed: {exc}"))

    if baseline is not None:
        if not isinstance(baseline, dict) or not isinstance(baseline.get("metrics"), dict) or not baseline["metrics"]:
            raise ConfigValidationError("Baseline report is empty or missing metrics.")
        if baseline.get("all_passed") is not True:
            raise ConfigValidationError("Refusing to use a baseline from a previously failed release (all_passed != true).")
        base_service = baseline.get("service_name")
        if not isinstance(base_service, str) or not base_service.strip() or base_service != service_name:
            raise ConfigValidationError("Baseline service_name is missing or does not match current service_name.")
        base_env = baseline.get("target_env")
        if not isinstance(base_env, str) or not base_env.strip() or base_env != target_env:
            raise ConfigValidationError("Baseline target_env is missing or does not match current target_env.")
        if not mock and bool(baseline.get("is_mock", False)):
            raise ConfigValidationError("Refusing to use a mock simulation baseline for a live release gate.")

        bm = baseline["metrics"]
        reg_issues: list[str] = []
        reg_notes: list[str] = []

        if p95_reg_limit is not None:
            bp = bm.get("p95_ms")
            if not _is_finite_number(bp) or float(bp) <= 0:
                raise ConfigValidationError("Baseline missing valid finite metrics.p95_ms.")
            delta = ((p95_ms - float(bp)) / float(bp)) * 100.0
            reg_notes.append(f"p95 {delta:+.1f}% vs {float(bp):.1f}ms")
            if delta > p95_reg_limit:
                reg_issues.append("p95 regression exceeded")

        if cost_reg_limit is not None:
            bc = bm.get("projected_cost_per_1k_usd")
            if not _is_finite_number(bc) or float(bc) < 0:
                raise ConfigValidationError("Baseline missing valid finite metrics.projected_cost_per_1k_usd.")
            if float(bc) == 0.0 and proj_1k_cost > 0.0:
                reg_issues.append("cost increased from $0.0000 baseline")
            elif float(bc) > 0.0:
                delta = ((proj_1k_cost - float(bc)) / float(bc)) * 100.0
                reg_notes.append(f"cost {delta:+.1f}% vs ${float(bc):.4f}")
                if delta > cost_reg_limit:
                    reg_issues.append("cost regression exceeded")

        if pass_drop_limit is not None:
            br = bm.get("pass_rate")
            if not _is_finite_number(br):
                raise ConfigValidationError("Baseline missing valid finite metrics.pass_rate.")
            drop = (float(br) - pass_rate) * 100.0
            reg_notes.append(f"pass rate drop {drop:+.1f}pp")
            if drop > pass_drop_limit:
                reg_issues.append("pass rate drop exceeded")

        report.results.append(
            GateResult("Baseline Drift", len(reg_issues) == 0, "; ".join(reg_issues + reg_notes) if reg_issues else ", ".join(reg_notes))
        )

    report.metrics = {
        "samples_completed": len(ok_traces),
        "samples_errored": len(err_traces),
        "samples_total": total_samples,
        "pass_rate": round(pass_rate, 4),
        "error_rate": round(err_rate, 4),
        "total_attempts": total_attempts,
        "total_retries": total_retries,
        "p50_ms": round(p50_ms, 1),
        "p95_ms": round(p95_ms, 1),
        "p99_ms": round(p99_ms, 1),
        "projected_cost_per_1k_usd": round(proj_1k_cost, 6),
        "errors": [t.error for t in err_traces if t.error],
    }
    return report
