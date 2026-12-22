# `llm-promote` (`v0.9.4` — Experimental)

A lightweight, policy-driven CLI release gate for AI and LLM applications that checks quality, latency, error rate, estimated cost, baseline drift, and failover evidence before promotion.

> **Status:** Experimental (`v0.9.4`). Built for SREs, platform engineers, and AI teams who want deterministic CI/CD gating without a separate agent framework. This release is intended for local experiments and controlled staging trials, not as a sole production approval mechanism.

---

## What Problem It Solves

Promoting an LLM application from local development or staging into production often fails in ways unit tests miss:

- **Silent quality drift:** Prompts, retrieval indices, or model versions regress on required facts, regex constraints, or expected JSON keys.
- **Tail-latency & retry blind spots:** Retries and exponential backoff hide real wall-clock latency from callers.
- **Runaway inference spend:** Token pricing or retry storms push projected cost per 1,000 requests over budget.
- **False failover confidence:** Applications or gateways can report healthy/recovered status without actually failing over under upstream faults.
- **Credential & evidence mistakes:** Credentials can be forwarded to an unintended origin, and baselines from the wrong environment, mock runs, or failed releases can undermine comparisons.

`llm-promote` runs in CI/CD, reads a declarative `ai-slo.yaml` policy, executes HTTP checks with Python's standard library (`urllib` + `ThreadPoolExecutor`), emits Markdown/JSON reports and JSONL traces, and exits with:

- `0` — All gates passed
- `1` — One or more SLO/quality/cost/failover/drift gates blocked promotion
- `2` — Configuration, schema, baseline, or input validation error

---

## Why llm-promote?

Most AI teams already use evaluation, observability, load-testing, or gateway tools. llm-promote is designed to complement these systems, not replace them. It puts repeatable output assertions, tail-latency and estimated inference-cost limits, baseline comparisons, and failover evidence in one policy-driven CI check with a machine-readable result.

A concrete use case: an AI support service changes its model or fallback routing. Its ordinary tests pass, but a pre-release drill reveals that the service reports recovery without actually invoking its fallback. The local demo reproduces this distinction using an independent record of primary failures and fallback requests. A team can use the same evidence contract in a controlled staging drill, with its own fault injection and evidence service.

## Key Capabilities

- **Strict Config & Policy Validation:** Rejects unknown top-level/env/SLO/eval-case keys, missing HTTP(S) endpoint prefixes, non-positive latency limits, negative pricing, and vacuous eval cases (requiring at least one assertion unless `allow_unasserted: true`).
- **Rich Quality Assertions:** Supports `must_contain`, `must_not_contain`, `regex_match`, `json_schema_keys`, and `case_sensitive` checks across multi-run samples (`--runs`, `--concurrency`).
- **Latency & Estimated Cost:** Retries transient HTTP errors (`408`, `429`, `500`, `502`, `503`, `504`) and connection/timeout faults with backoff and jitter. Successful sample latency includes retry time; the report shows `p50`, `p95`, and `p99` and enforces `max_p99_ms` when configured. Cost is projected from configured token prices and reported or estimated token usage; charges for failed attempts or hidden upstream calls may not be captured.
- **Independent Failover Verification (`app_failover` & `fallback_probe`):**
  - `fallback_probe` checks fallback endpoint reachability only.
  - `app_failover` requires a separately operated drill evidence endpoint for live checks (`require_independent_evidence: false` is rejected), checks the app's failover signal when `require_fault_observed` is enabled, optionally requires nonce echo, and evaluates the probe's latency, assertions, and estimated cost. The target must be configured to exercise a fault.
- **Separate Credentials & Redirect Handling:** Supports separate bearer-token environment variables per target (`api_key_env`, `app_failover_api_key_env`, `fallback_api_key_env`) and strips `Authorization` headers on cross-origin HTTP redirects.
- **Baseline Drift Gating (`--baseline`):** Rejects empty or failed reports, mock reports used as live baselines, and mismatched `service_name`/`target_env`. When regression thresholds are configured, validates the relevant finite baseline metrics and checks p95, cost, or pass-rate changes.
- **Structured Execution Traces (`--trace-out`):** Exports per-sample JSONL execution records for debugging or CI collection. Both JSON and JSONL include raw prompts; use synthetic or approved test data.

---

## Architecture

```text
ai-slo.yaml ──▶ llm-promote check ──▶ ThreadPoolExecutor + urllib (_SafeRedirectHandler)
                     │                         │
                     ├── validate_config()     ├── Primary / Fallback / App Failover endpoints
                     ├── _evaluate_assertions()└── Drill Ledger (required for live app_failover)
                     └── Baseline Drift Check
                           │
                           ▼
              gate-report.md / gate-report.json / trace.jsonl
```

Package layout:

- `src/llm_promote/cli.py` — CLI entry point (`init`, `demo`, `check`, `chaos-server`)
- `src/llm_promote/gate.py` — Config validation, execution engine, SLO/drift evaluators, redirect guard
- `src/llm_promote/failover_harness.py` — Local fault-injected primary, fallback, reference app, and evidence ledger
- `src/llm_promote/chaos_server.py` — Local OpenAI-compatible server simulating `429`/`503` faults and latency
- `src/llm_promote/init_cmd.py` — Scaffolds starter `ai-slo.yaml` and GitHub Actions workflows
- `tests/test_e2e_failover.py` & `tests/test_regression.py` — End-to-end failover and regression test suites

---

## Installation & Quick Start

Requires Python 3.10+ and PyYAML. From the extracted or cloned repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -v
llm-promote demo
```

The demo starts a local reference app, simulated primary and fallback endpoints, and a separate evidence ledger on loopback ports. No API key or paid model is needed. Expected final result:

```text
DEMO OK: Verified recovery PASSED and spoofed recovery was BLOCKED.
```

This demonstrates the local failover evidence mechanism; it does not certify a real cloud deployment.

Or run the bundled verification script:

```bash
chmod +x setup_and_verify.sh
./setup_and_verify.sh
```

---

## CLI Reference

### `llm-promote init`
Scaffolds a starter `ai-slo.yaml` and GitHub Actions workflows (`.github/workflows/promote-gate.yml` and `.github/workflows/mock-demo.yml`).

```bash
llm-promote init --config ai-slo.yaml --workflow .github/workflows/promote-gate.yml
```

### `llm-promote demo`
Runs a self-contained local demonstration with zero paid APIs: a reference app that actually routes to its simulated fallback **PASSES**, while an app that only claims recovery is **BLOCKED**.

```bash
llm-promote demo
```

### `llm-promote check`
Evaluates SLO, quality, estimated cost, failover, and optional baseline gates against a target environment.

The supplied staging URLs are loopback examples, not running services. Replace them with your own reachable staging endpoints and configure the required credentials and failover drill before a live check. The demo does not leave its local servers running.

```bash
llm-promote check \
  --config ai-slo.yaml \
  --env staging \
  --runs 2 \
  --concurrency 2 \
  --markdown-out gate-report.md \
  --json-out gate-report.json \
  --trace-out trace.jsonl
```

For simulated dry-runs (explicitly labeled as **non-production evidence**):

```bash
llm-promote check --config ai-slo.yaml --env staging --mock --runs 2
```

For a baseline comparison, retain a trusted report from an earlier successful live run of the same service and environment as `baseline-report.json`. Run the same workload and specify the regression budgets (illustrative values below):

```bash
llm-promote check \
  --config ai-slo.yaml \
  --env staging \
  --runs 2 \
  --concurrency 2 \
  --baseline baseline-report.json \
  --max-p95-regression-pct 20 \
  --max-cost-regression-pct 10 \
  --max-pass-rate-drop-pct 5 \
  --json-out candidate-report.json
```

A `--max-pass-rate-drop-pct` of 5 allows a drop of five percentage points. A baseline without regression thresholds is validated but does not establish quantitative drift limits. Use representative sample sizes; two runs per case are suitable for a smoke test, not reliable p99 measurement.

### `llm-promote chaos-server`
Starts a local mock OpenAI-compatible endpoint that can inject periodic HTTP errors and delay successful responses. It does not implement a real model or the independent evidence ledger by itself.

```bash
llm-promote chaos-server --host 127.0.0.1 --port 8080 --fail-every 3 --status-code 429 --delay-ms 100
```

---

## Configuration (`ai-slo.yaml`) Example

Illustrative policy for a staging service; change the endpoints, model IDs, pricing, prompts, and thresholds to match your application. The prices are examples, not a provider's current rate card.

```yaml
service_name: support-rag-agent
environments:
  staging:
    endpoint: http://127.0.0.1:8080/v1/chat/completions
    model: gpt-4o-mini
    api_key_env: PRIMARY_LLM_API_KEY
    failover_verify_mode: app_failover
    app_failover_endpoint: http://127.0.0.1:8081/v1/chat/completions
    app_failover_model: support-app-staging
    app_failover_api_key_env: APP_FAILOVER_API_KEY
    require_fault_observed: true
    require_independent_evidence: true
    drill_evidence_url: http://127.0.0.1:8082/evidence
    fallback_model: llama3.2:3b
    fallback_api_key_env: FALLBACK_LLM_API_KEY

slos:
  max_p95_ms: 2500
  max_p99_ms: 4000
  max_cost_per_1k_usd: 1.50
  min_pass_rate: 0.90
  max_error_rate: 0.05
  require_failover_check: true
  max_retries: 2
  retry_backoff_base_s: 0.1

pricing_per_1k_tokens_usd:
  gpt-4o-mini:
    input: 0.00015
    output: 0.0006
  default:
    input: 0.0005
    output: 0.0015

eval_cases:
  - prompt: "What is the standard return window?"
    must_contain: "30"
    must_not_contain: "unlimited"
    regex_match: '\b30\b'
```

---

## Integrating an application failover drill

The built-in harness demonstrates the following contract. To use it against an existing application in staging:

1. Set `endpoint` to the candidate service's OpenAI-compatible chat-completions endpoint. Set `app_failover_endpoint` to its failover-test entry point.
2. Arrange a controlled upstream failure in an isolated staging environment. The CLI does not automatically inject faults into arbitrary services or cloud providers.
3. Propagate the request header `X-LLM-Promote-Drill-Nonce` to the independently monitored primary and fallback paths. Record the observed upstream failure and fallback invocation against this nonce.
4. Return a correct application response and a failover signal (`X-LLM-Promote-Failover: true` or JSON boolean `failover_used: true`). To require an echoed correlation ID, set `require_nonce_echo: true` and echo the nonce header or JSON `drill_nonce`.
5. Provide a reachable, separately controlled `drill_evidence_url` that accepts `GET ?nonce=<nonce>` and returns JSON such as `{"primary_failures": 1, "fallback_requests": 1}` based on actual observations. Both counts must be non-negative integers, and both must be positive for the drill to pass. Configure network isolation and access controls; the CLI does not authenticate or cryptographically attest the ledger.
6. Execute a live `check` and retain the report. A failed gate must block promotion through your release pipeline. Do not treat a mock result or standalone fallback reachability probe as evidence that the application recovered.

For a working example, see [the local failover harness](src/llm_promote/failover_harness.py) and `llm-promote demo`.

## GitHub Actions Workflows

- `.github/workflows/ci-tests.yml` — Runs `pytest -v`, `python -m build`, and `llm-promote demo` on push/PR.
- `.github/workflows/promote-gate.yml` — Runs a live `llm-promote check` against staging only on manual dispatch of reviewed `main` when `LLMP_LEGACY_STAGING_READY=true` and the protected `llmp-staging` environment is configured, writes Markdown/JSON/JSONL output files, and appends the Markdown report to the job summary. It does not upload persistent artifacts or deploy the application.
- `.github/workflows/mock-demo.yml` — Manual (`workflow_dispatch`) mock simulation dry-run.

**Before enabling the live promotion workflow:** The provided sample policy points to localhost services that are not started by the workflow. Modify the workflow and policy for reachable staging services, configure environment-scoped GitHub secrets and appropriate environment protections, and run live gates only on trusted code with scoped credentials. For public or forked PRs, prefer the self-contained CI workflow; do not expose sensitive staging credentials to unreviewed PR code. Disable the live workflow until your staging integration is ready. Make a validated gate a required deployment check in your own pipeline if you want it to block promotion. The example workflows assume the llm-promote source package is present in the repository (`pip install -e .`).

---

## Limitations & Roadmap

- Supports OpenAI-compatible chat-completions HTTP endpoints; native cloud-provider API adapters, streaming and agent tool-call/trajectory evaluations are not implemented.
- Quality assertions are deterministic checks, including JSON key presence, not full semantic evaluation, RAG faithfulness, or full JSON Schema validation.
- Cost is an estimate, not a bill reconciliation tool. Missing token usage is approximated; failed or hidden upstream calls may be unaccounted for. Main latency percentiles cover completed requests, with the failover probe evaluated separately. Final request errors currently also fail the quality gate.
- The live failover gate exercises the first evaluation case in a single correlated probe. It trusts the configured evidence service rather than verifying signed provenance or event order. Baseline reports are not signed or bound to a dataset or candidate revision. Protect these inputs from tampering.
- Execution traces (`--trace-out`) are structured JSONL records, not native OpenTelemetry/OTLP spans. Reports containing raw prompts or error details must be handled as potentially sensitive.
- Cloud-provider benchmarks and external adoption have not yet been established. See [EVIDENCE_LOG.md](EVIDENCE_LOG.md) for verified evidence as it becomes available.

## Contributing

Contributions and controlled pilot feedback are welcome, especially reproducible release failures, compatibility reports, stronger evidence validation, and real-world benchmarking. See [CONTRIBUTING.md](CONTRIBUTING.md) for the local workflow and what to include with an issue.

## License

[MIT License](LICENSE).
