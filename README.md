# llm-promote — v0.14.0 (experimental)

A lightweight, policy-driven release readiness check for AI-powered HTTP applications. Run a representative workload against a staged candidate, enforce quality and operational limits, compare with a known-good release, and return a machine-readable promotion decision.

**One Python package, one YAML policy, one release decision.** The runtime uses PyYAML and Python's standard library: no mandatory model SDK, dashboard, database, service agent, or paid evaluator.

## Architecture

llm-promote operates as a pre-release validation layer within existing
CI/CD pipelines. It evaluates a staged AI application against declarative
release policies, baseline metrics, external evaluation evidence, and
optional resilience checks before allowing promotion.

```mermaid
flowchart TD
    A[CI/CD Pipeline] --> B[Staging Candidate]
    B --> C[llm-promote]
    P[Release Policy YAML] --> C
    Q[Optional Qualification Suite] --> C
    E[External Eval Evidence] --> C
    R[Approved Baseline] --> C

    C <-->|HTTP Requests and Responses| D[Staged AI Application]
    D <--> F[LLM or Agent Backend]

    subgraph Release Gates
        G[Quality]
        H[Latency and Errors]
        I[Cost and Regression]
        J[Optional Resilience]
    end

    C --> G
    C --> H
    C --> I
    C --> J

    G --> K{Release Decision}
    H --> K
    I --> K
    J --> K

    K --> L[JSON and Markdown Reports]
    K -->|Pass| M[Allow Promotion]
    K -->|Fail or Error| N[Block Promotion]

    style C fill:#2563eb,color:#fff
    style M fill:#15803d,color:#fff
    style N fill:#dc2626,color:#fff
```
## Quick start without API keys

Requires Python 3.10+. This distribution is source-installable; public PyPI and GitHub Marketplace publication have not yet been completed.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
llm-promote --version
llm-promote release-benchmark --out synthetic-benchmark.json
```

The benchmark starts local HTTP fixtures and independently observed fault paths. It should accept the healthy candidate and reject intentionally broken quality, latency, cost, relative cost, HTTP-error, and false-recovery scenarios. It does not contact a real model or establish production performance.

Existing users can continue using `init`, `check`, `demo`, and `chaos-server` with the original `ai-slo.yaml`. The legacy evaluator and reference harness are unchanged. See [legacy documentation](README-legacy.md).

## Signature capability: Gate Qualification

A release check is valuable only if it can recognize the failures the team cares about. Gate Qualification evaluates a team-owned, known-good control and explicit known-bad controls against the **actual configured release gate**, including response assertions, quality, latency, errors, actual configured cost measurement, baseline drift, external eval evidence, and observed-failover evidence. Coverage is explicit: each configured gate and each critical case must be challenged, and an unrelated failed gate cannot substitute for the one expected to catch the defect.

Try the supplied offline example:

```bash
llm-promote qualify --config examples/qualification-policy.yaml \
  --suite examples/qualification-challenges.json --out qualification-pass.json
llm-promote qualify --config examples/qualification-weak-policy.yaml \
  --suite examples/qualification-challenges.json --out qualification-block.json
```

The strict example passes all 11 targeted controls. The deliberately weakened keyword assertion mistakenly accepts a wrong answer containing the expected phrase; the second command rejects the weak policy. Neither command loads credentials or sends application requests.

Pin the team-reviewed challenge file's SHA-256 in a trusted policy using `qualification.suite_sha256`. When present, `release-check --challenge-suite PATH` reruns qualification **before sending live requests** and fails closed on a missing, changed or inadequate challenge suite. This is a policy check, not proof of every possible defect, evaluator correctness, or production safety.

- [Qualification guide](docs/GATE_QUALIFICATION.md)
- [Experimental results: strong policy](benchmarks/qualification-pass.json)
- [Experimental results: weakened policy](benchmarks/qualification-block.json)
- [Public release acceptance criteria](docs/V1_ACCEPTANCE.md)

## Connect your application

1. Run `llm-promote release-init`.
2. Open the resulting `release-slo.yaml`; set the exact candidate application endpoint, representative JSON request bodies, expected response values and release thresholds. HTTP loopback or HTTPS is allowed by default. Use synthetic or approved prompts.
3. Run `llm-promote doctor` to validate policy, planned samples, and environment variables without contacting the service. Optionally run `llm-promote doctor --probe` to send one real request (may incur cost or side effects; not a release approval).
4. Capture a trusted known-good release, then evaluate a distinct staged candidate using the same release contract. Make the next deployment step depend on a successful candidate check.

Illustrative policy (the app must implement this example JSON contract):

```yaml
schema_version: 1
service: customer-support
environment: staging
target:
  url: https://staging.example.invalid/support
  method: POST
  headers_env:
    Authorization: APP_AUTHORIZATION
  cost:
    usd_pointer: /billing/usd
sampling:
  runs_per_case: 20
  concurrency: 4
  min_samples: 20
cases:
  - id: returns
    critical: true
    body:
      question: What is the return window?
    assertions:
      equals:
        /answer: 30 days
thresholds:
  min_pass_rate: 0.95
  max_error_rate: 0.05
  max_p95_ms: 2500
  max_cost_per_1k_usd: 2.00
comparison:
  max_p95_increase_pct: 20
  max_cost_increase_pct: 10
  max_case_drop_pp: 5
```

Set `APP_AUTHORIZATION` to the full authorization header value (for example, a bearer token) through a trusted secret store, not in YAML.

```bash
# Point the policy at your approved known-good deployment.
llm-promote release-check --revision approved-revision --capture-baseline --out baseline-report

# Point target.url at the staged candidate deployment; keep the workload and
# policy contract identical. Use actual immutable build/deployment identifiers.
llm-promote release-check --revision candidate-revision \
  --baseline baseline-report/report.json \
  --baseline-revision approved-revision \
  --out candidate-report
```

Exit codes: `0` means configured checks passed, `1` means blocked, and `2` means a configuration, evidence, or execution setup error. Baseline capture is explicitly labeled and is **not** a candidate approval. Report directories cannot be reused without removing their old reports; protect stored baselines in trusted CI artifact storage. Optionally use `--baseline-sha256` from an independently trusted file hash.

### Optional private response evidence

A failing assertion tells you which field was incorrect, but ordinary reports intentionally do not retain response values. For approved synthetic or non-sensitive staging workloads only, opt in to selected scalar fields:

```bash
llm-promote release-check --config release-slo.yaml --revision candidate-rev \
  --baseline baseline-report/report.json --out candidate-private-report \
  --capture-response-field /answer --capture-response-field /citation
```

Use explicit JSON pointers matching your application's response. Repeat the flag up to four times. The same flag can be used with `--capture-baseline` to retain baseline values for later inspection. An older baseline without capture remains compatible; missing historical values cannot be recovered.

Two separate files, `response-evidence.json` and `response-evidence.md`, show the exact scalar values observed for each normal sample and the expected value when an exact `equals` or `equals_any` assertion exists. JSON null, missing fields, non-scalar fields, values over 256 serialized ASCII bytes and unavailable HTTP/JSON responses are distinguished. The ordinary reports and console remain value-free. No extra requests, changes to gate thresholds, or added runtime dependencies. Fault-drill and upstream error bodies are not captured.

**Privacy:** explicit CLI opt-in only. Values may contain secrets, personal data or proprietary content even when bounded. Do not enable for sensitive workloads or upload diagnostic files to public CI artifacts. Use a restricted local directory and retention policy. POSIX files are created with owner-only permissions; Windows uses inherited directory ACLs. The evidence digest links the private diagnostics to the redacted release report for consistency, not authentication or independent attestation.


### Explicit equivalent answers and failure diagnostics

When different values are acceptable under the business contract, list the exact permitted JSON scalars:

```yaml
assertions:
  equals_any:
    /answer: ["free", "0 USD"]
  equals:
    /citation: "shipping"
```

All assertions must pass. `equals_any` accepts 1–16 unique, bounded scalar alternatives; there is no substring matching, whitespace or case normalization, fuzzy comparison, or numeric/string coercion. Missing fields do not match JSON null. Strings, numbers and booleans retain their type (including integer versus decimal encoding). Review an expanded allowlist as a **release-contract change**: a previous baseline using `equals` or different alternatives is not comparable. Approve the new policy, include good and bad alternatives in qualification fixtures, and capture a new trusted baseline. Existing policies that do not use the option retain their assertion semantics.

Failed application-facing HTTP attempts are classified from observed status/transport errors, including earlier attempts that eventually succeeded after retry. The JSON report retains each failed attempt and summarizes counts in the Markdown report. The categories are diagnostic only, not gates or provider root causes.

Optionally map explicit codes returned in small JSON **non-2xx application responses**:

```yaml
target:
  url: http://127.0.0.1:8080/support
  error_diagnostics:
    code_pointer: /error/code
    code_map:
      AccessDeniedException: authorization
      ThrottlingException: throttling
    correlation_id_pointer: /error/request_id
```

For example, HTTP 503 remains observed `service_unavailable`; a mapped code may additionally report `authorization`. The second value is an application claim, not independent evidence. The supported normalized categories are `authentication`, `authorization`, `throttling`, `timeout`, `unavailable`, `invalid_request`, `invalid_response`, `model_error`, `quota_exceeded`, and `dependency_error`. Unmapped/malformed/oversized (over 16 KiB) error responses are not classified beyond the observed failure. A configured correlation ID is SHA-256 hashed only when it matches the bounded identifier grammar (16–128 ASCII letters, digits, dot, underscore, colon or hyphen); the original ID, raw error messages and bodies are not retained. Hashes are correlation aids, not anonymization or authenticity proofs. Configure only non-sensitive correlation identifiers. Diagnostics do not inspect application errors encoded as HTTP 200 or the separate fault-drill ledger transport. They do not alter retry rules or cost/quality/error gates, require no additional API requests, and are not part of the workload/contract fingerprint.

Run the controlled demonstration locally after installing the package (no cloud or model needed):

```bash
python examples/v014_local_demo.py
```

It writes the baseline and four candidates to a fresh `baseline-report/v014-local-*/` directory (five scenarios, 20 samples each). Expected results: baseline PASS; equivalent PASS; wrong answer BLOCK; explicitly reported authorization failure BLOCK; unknown 503 BLOCK. These are loopback fixtures, not production or provider tests.


## Features

- Generic JSON HTTP targets (GET, POST, PUT, PATCH); arbitrary request bodies and JSON-pointer assertions. Avoid state-changing workloads unless specifically isolated.
- Critical cases, error rate, retry-inclusive wall time across **all** normal requests, p50/p95/p99, and strict sample floors (20 for p95, 100 for p99). Sample floors are minimum safeguards, not statistically sufficient workload validation.
- Reported cost or explicitly labeled estimates from reported token usage. Missing usage and failed/retried attempts become unavailable; a configured cost limit or comparison fails closed instead of treating them as zero. Does not reconcile provider bills.
- Workload- and release-contract-bound baselines, candidate revision checks, absolute thresholds and per-case regression budgets. Optional trusted baseline file hash pin; the embedded integrity hash alone is not tamper-proof.
- External JUnit results from pytest, Promptfoo JUnit export or other evaluators, with revision/workload binding, minimum pass rate, required tests and freshness checks. Run the evaluator in trusted CI; importing cannot certify where or when it really ran.
- Optional local staging HTTP fault proxy with a separate nonce-correlated evidence service. An observed primary fault, subsequent fallback request, and successful fallback plus passing application assertions are required. Supports injected 429, 503 and delayed 503/504 responses.
- Redacted JSON/Markdown release reports: no raw prompt bodies, response bodies, credential values or upstream HTTP error bodies in the new report format. Case IDs and assertion paths appear in evidence; do not place confidential data there.
- Optional [execution budgets](EXECUTION_BUDGET.md) reject over-budget HTTP plans before live requests and enforce a local checker subprocess deadline. They do not cap upstream provider billing or cancel already-dispatched work.
- Composite GitHub Action template and self-contained CI validation workflow; no mandatory hosted platform.

## CI integration and examples

- [Detailed setup, release contract and usage](docs/RELEASE_CONTRACT.md)
- [Generic HTTP example](examples/http-app-release.yaml)
- [Ollama-style example](examples/ollama-release.yaml)
- [Bedrock-backed application example](examples/bedrock-backed-app.yaml) (application API, not direct Bedrock API; unverified cloud recipe)
- [Staging fault drill example](examples/fault-drill.yaml)
- [Composite Action](action.yml) — after the source repository is published, reference an immutable reviewed commit. See the trusted workflow example in the integration guide.
- [Verified impact log](EVIDENCE_LOG.md) and [contribution guidance](CONTRIBUTING.md).

## What this does not prove

The new release gate evaluates only the specified workload and thresholds. A pass is not a guarantee of general safety, lack of hallucinations, compliant handling of sensitive data, or production readiness. Native cloud SDK adapters, streaming, full schema/semantic evals, general agent trajectory testing, signed attestations and live production deployment benchmarks are outside this release. Runtime tracing and billing systems remain complementary. The local fault proxy requires deliberate staging routing/correlation, not arbitrary automatic fault injection.

No external adoption, third-party comparative performance benchmark, public package availability, or remote CI success is established by the local tests. The 0.11.0 Gate Qualification feature is an experimental differentiator; it is not a world-first priority claim. Use trusted code and scoped staging credentials in a restricted environment; never run live gates on unreviewed public PR code. The original legacy staging workflow is opt-in via the repository variable `LLMP_LEGACY_STAGING_READY`.

## License

[MIT](LICENSE). New modules were implemented for this project without incorporating competitor source code; standard library and declared dependencies retain their own licenses.
