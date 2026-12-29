# Release contract integration guide

This guide describes the additive v0.10.0 command family plus optional v0.11.0 qualification. Legacy flags and files remain supported through the unchanged v0.9.4 gate engine. The new policy schema is deliberately separate rather than silently changing the meaning of the old YAML.

## Commands

| Command | Purpose |
| --- | --- |
| release-init | Create a starter policy without overwriting existing files |
| qualify | Dry-run team-owned positive/negative fixtures against actual configured gates |
| doctor | Validate policy, planned request count and credential environment, no network by default |
| doctor --probe | Explicit single-request connectivity and response smoke test (not approval) |
| release-check | Run live HTTP release checks and generate report.json/report.md |
| release-evidence | Bind an already-produced JUnit report to a revision and workload |
| fault-proxy | Explicit loopback staging proxy for two fixed upstream endpoints |
| release-benchmark | Run the reproducible local synthetic integration scenarios |

From the repository root, install the package using `python -m pip install -e .`. On Windows, activate your virtual environment using your shell's corresponding activation command.

## Optional policy qualification

For the pinned offline control suite, see [Gate Qualification](GATE_QUALIFICATION.md). When enabled, candidate and baseline release checks both require `--challenge-suite` and rerun it before live HTTP. It is optional to preserve existing policy compatibility.

## 1. HTTP integration

A service exposes a JSON endpoint. Set `target.url` to the deployed candidate itself, rather than a raw model if that would skip your application logic. The runner uses case bodies exactly as provided in the policy; `GET` omits a body. Each assertion takes a JSON pointer (RFC-style pointer with /, ~0 and ~1; the empty pointer selects the root). For example:

```yaml
assertions:
  equals:
    /status: approved
  contains:
    /answer: '30'
  not_contains:
    /answer: unlimited
  exists:
    - /citations
```

These are deterministic checks, not a full JSON Schema validator or a proof of factual accuracy. Use real evaluation datasets and include critical business cases. Every critical case must pass every sample. Failed or malformed HTTP responses count as errors and failed quality samples. Retries are off by default; enabling retries on non-idempotent endpoints can cause duplicate actions. Redirects are intentionally refused and system proxies disabled. Only operator-configured URLs are contacted; do not let untrusted users edit policies. Never configure production side-effecting endpoints for a drill.

Credentials: `target.headers_env` maps a header to the name of an environment variable containing the full header value; nothing here automatically adds a bearer prefix. Prefer HTTPS. Loopback HTTP is allowed for local work; other plaintext endpoints require explicit `allow_insecure_http: true`. The timeout is per HTTP attempt, not a hard whole-run deadline. Sample count is capped at 2,000 and concurrency at 32. Response size is capped at 2 MiB.

Cost contract (optional): either set a response JSON pointer containing one nonnegative USD number (reported by the application), or supply `input_tokens_pointer`, `output_tokens_pointer`, `input_usd_per_1k`, `output_usd_per_1k`. The latter is a projection from reported token counts and caller-provided prices. By default a failed or retried sample has unknown total cost. See [per-attempt evidence](RELIABILITY.md) for the opt-in contract, response allowlists, advisory runs and stability limits. Missing required costs still block. Hidden upstream calls, retries inside the app, provider discounts and caching are only captured if the application reports them. If the app supplies no reliable cost measurement, omit cost limits rather than invent a price.

## 2. Baselines and anomaly checks

```bash
llm-promote doctor --config release-slo.yaml
llm-promote release-check --config release-slo.yaml --revision known-good-build --capture-baseline --out baseline-report
llm-promote release-check --config release-slo.yaml --revision new-build --baseline baseline-report/report.json --baseline-revision known-good-build --out candidate-report
```

Each run binds the report to service/environment, revision, method, same case IDs and contents, sampling, measurement rules, thresholds, regression policy, and drill contract. The endpoint URL and credentials may legitimately differ for candidate and baseline. Make sure the deployment really corresponds to the specified revision, and that environment capacity, workload conditions, prices, and cache behavior are comparable. The CLI cannot assert remote build identity or normalize infrastructure differences. A changed policy/workload/threshold contract requires a fresh approved baseline.

Use `max_p95_increase_pct`, `max_p99_increase_pct`, `max_cost_increase_pct`, and `max_attempts_increase_pct` (relative percent); `max_pass_rate_drop_pp`, `max_case_drop_pp`, and `max_error_rate_increase_pp` (absolute percentage points). Baseline capture intentionally skips comparative gates; never use capture as a promotion gate. Baseline reports must be passing, use live HTTP mode, contain the required passing gates, and contain exactly the expected sample identities. Their absolute results are recomputed before comparing. `--baseline-sha256` pins entire file bytes against a trusted value; an internal content hash only detects accidental changes, not malicious re-signing. Use protected artifacts and trusted build identities.

At least 20 normal samples for p95 and 100 for p99; these are only minimum empirical percentile safeguards. Tune repetitions/concurrency, use representative datasets, stratify critical cases, and review natural variation before imposing aggressive regression thresholds. Relative costs are fail-closed if either run lacks complete cost coverage. Reports include all finished attempts, including failed requests. Separate fault probes are excluded from ordinary workload percentiles and cost.

## 3. Bring your own quality evaluation

Add this to the release policy:

```yaml
external_eval:
  min_pass_rate: 0.95
  min_tests: 2
  max_age_s: 3600
  required_ids:
    - test_quality.test_critical_business_rule
```

Run your actual eval suite in a trusted pipeline (e.g. `pytest --junitxml=quality.xml` or a compatible JUnit export from your chosen evaluation tool). Check the exported classname/name: each identity is `classname.name` or just `name` when classname is absent. Skipped tests, errors and failures count as failed. Duplicate test identities, no testcases, mismatched revision/workload or stale bound evidence do not pass. The caller is responsible for actually running it against the same candidate and binding freshly generated results; the binding does not remotely attest the evaluator or establish original execution time.

```bash
llm-promote release-evidence --revision new-build --junit quality.xml --out quality-evidence.json
llm-promote release-check --revision new-build --baseline baseline-report/report.json --eval-report quality-evidence.json --out candidate-report
```

Capture the baseline with its own bound eval evidence when required. Keep dataset IDs, required external test names, and actual test code under trusted review. No external tool is installed or invoked automatically by llm-promote.

## 4. Optional application resilience drill

Run the proxy in a controlled staging environment where the app can reach loopback. It listens ONLY on 127.0.0.1; the application and test runner can share the same host/network namespace. It forwards exact `/primary` and `/fallback` routes to two fixed upstream URLs; it is not a generic forwarding proxy. A valid v4 UUID `X-LLM-Promote-Drill-Nonce` on a primary request triggers the injected response; normal requests without a nonce are forwarded. A fallback attempt and actual upstream HTTP 2xx response are recorded separately. The response is relayed to the application, which still must return a correct response to the gate.

```bash
llm-promote fault-proxy --primary-url http://127.0.0.1:9001/completion \
  --fallback-url http://127.0.0.1:9002/completion --port 8089 --fault rate_limit
```

Configure the staged app's primary and fallback provider endpoints to `http://127.0.0.1:8089/primary` and `http://127.0.0.1:8089/fallback`. It must propagate the nonce header on both upstream requests so the evidence matches the drill. Point the release policy at the APP endpoint, not the proxy. Use the `resilience` policy from the example and optionally specify a separate dedicated app drill URL per scenario.

```yaml
resilience:
  - id: provider-throttle
    case_id: returns
    fault: rate_limit
    evidence_url: http://127.0.0.1:8089/evidence
    max_latency_ms: 3000
```

Supported scenarios: `rate_limit` (429), `unavailable` (503), `delay` (wait then 503), `timeout` (wait then 504; a real caller timeout occurs only if its timeout limit is shorter than the delay). Use `--delay-ms` to configure the last two. Bind a separate proxy port and isolated application route for each scenario. Optionally provide `--primary-key-env`, `--fallback-key-env` (tokens, bearer prefix added by proxy), and `--evidence-token-env` (token). Then include a full bearer header in the drill's `headers_env` using a secret environment variable. Inbound app credentials are not forwarded to upstreams. Redirects are refused.

The ledger stores only bounded in-memory event identities (4,096 entries, 128 events per entry, 10-minute evidence expiration), not prompts or outputs. The gate checks nonce/scenario matching and observed fault → fallback attempt → successful fallback sequence, plus application assertions and drill latency. The drill inherits the normal configured cost limit unless it declares a different `max_cost_per_1k_usd`; missing drill cost evidence blocks when that check is required. It does not cryptographically attest routing, prove the app returned bytes from the fallback, or detect arbitrary faults in a managed service. Run the proxy as a separately controlled component in an isolated environment. Never use it for production traffic. `release-benchmark` demonstrates these checks with no credentials.

## 5. GitHub Actions

The root composite Action prepares llm-promote directly from the checked-out action source (no PyPI publication is required). A future adopter can reference the published repository at a reviewed immutable commit. The following is an illustrative step **after a trusted workflow has deployed the actual candidate and retrieved a trusted baseline**:

```yaml
- uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0
  with:
    python-version: '3.12'
- uses: sudohex403/llm-promote@REPLACE_WITH_REVIEWED_COMMIT_SHA
  env:
    APP_AUTHORIZATION: ${{ secrets.STAGING_AUTHORIZATION }}
  with:
    config: release-slo.yaml
    revision: ${{ vars.STAGED_DEPLOYMENT_REVISION }}
    baseline: trusted-baseline/report.json
    baseline-sha256: ${{ vars.APPROVED_BASELINE_SHA256 }}
    baseline-revision: ${{ vars.APPROVED_BASELINE_REVISION }}
    output-directory: candidate-report
    # Optional; include this when the trusted promotion process requires a receipt.
    # deployment-manifest: candidate-manifest.json
# Use a separate artifact-upload step if retention is required.
# Deploy only after this action succeeds, never after baseline capture.
```

Adjust the action repository path once published. Pin source and use protected deployment credentials; do not expose them to unreviewed pull requests. Explicitly bind the revision to the actual deployed build. The included `release-contract-tests.yml` runs no-paid-API tests on Python 3.10/3.12 and attempts a wheel build/install in CI. These remote workflows have not yet run as part of this local distribution review. The optional `deployment-manifest` input forwards the caller-declared manifest to release-check. Generate it from the trusted staged release and use the separate receipt commands described in [PROMOTION_INTEGRITY.md](../PROMOTION_INTEGRITY.md); the composite Action does not issue receipts or deploy. The legacy source live staging job is manual, restricted to reviewed main, and opt-in via `LLMP_LEGACY_STAGING_READY=true`. Configure a protected `llmp-staging` environment with scoped credentials and approval controls before enabling it. Never configure live staging credentials for public PR jobs.

## Compatibility and boundaries

The package adds no runtime dependency beyond the prior PyYAML requirement. Hosted services (AWS Bedrock, Azure, etc.) work only through a compatible deployed application HTTP wrapper in the generic mode; direct SigV4/SSE/tool-call protocols are not implemented. The examples are templates, not claims of provider validation. The old `check` command retains its original reporting and limitations, including raw prompts in reports; new release-check paths avoid them. Use the new versioned contract for stricter validation.
