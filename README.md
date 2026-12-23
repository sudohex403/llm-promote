# llm-promote — v0.18.0 (experimental)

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

Requires Python 3.10+. For the v0.18.0 source checkout, run `python -m pip install .` in a fresh virtual environment. Once v0.18.0 is on PyPI, you can also install the pinned package below.

```bash
python -m pip install llm-promote==0.18.0
llm-promote --version
llm-promote release-benchmark --out synthetic-benchmark.json
```

The benchmark uses local HTTP fixtures. Expected: one healthy candidate PASS and six intentionally defective candidates BLOCK. No model, API key, Docker or cloud account is required for this exercise. A successful benchmark means the expected decisions matched, not that the tool is production-certified.

- [Five-minute quick start (Windows, Linux/macOS)](docs/QUICKSTART.md)
- [Controlled AWS sandbox case study](docs/AWS_SANDBOX_CASE_STUDY.md)
- [Evaluate it on your own safe test application](docs/EVALUATE.md)

To work on the source rather than the installed distribution, clone the repository and run `python -m pip install -e ".[dev]"` from a virtual environment at the repository root.

Existing users can continue using `init`, `check`, `demo`, and `chaos-server` with the original `ai-slo.yaml`. The legacy evaluator and reference harness are unchanged. See [legacy documentation](README-legacy.md).

## Can an agent finish correctly and still fail a check?

Yes. Imagine an agent that updates a return policy. It writes the right files and replies `DONE`, but runs the same helper twice. If your workflow allows only one call, `agent-check` reports that the task succeeded and the efficiency check failed.

Run these synthetic examples from the v0.18.0 repository root with the CLI installed. They require no API key or cloud account.

```bash
llm-promote agent-check --policy examples/agent-check/policy.json --record examples/agent-check/healthy.json
llm-promote agent-check --policy examples/agent-check/policy.json --record examples/agent-check/repeated.json
```

| Example | Files and application reply | Helper calls | Efficiency | Verdict | Exit code |
| --- | --- | ---: | --- | --- | ---: |
| Healthy | Correct | 1 | PASS | PASS | 0 |
| Repeated | Correct | 2 | BLOCK | BLOCK | 1 |

The second command intentionally exits with code 1. Look for `max_calls_per_tool_exceeded`. Set the limit for your task. Some tools legitimately run more than once.

The offline checker compares a supplied JSON record with a trusted policy. It cannot inspect the live filesystem or verify that an application reported every call. Keep raw records private. See the [agent check guide](https://github.com/sudohex403/llm-promote/blob/main/docs/AGENT_CHECK.md) for the schema and limits.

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


### Protect the release policy before promotion (optional)

Compare a reviewed policy from a protected source with the candidate policy *before* running model requests:

```bash
llm-promote policy-diff --old approved-policy.yaml --new release-slo.yaml \
  --old-sha256 "$APPROVED_POLICY_SHA" --out policy-diff.json
```

The comparator uses normalized policies, so explicitly declaring a default value does not create a false difference. It classifies directional changes (thresholds, comparison limits, sample floors, execution budgets, critical cases, answer allowlist expansions/narrowing, removed assertions, drills, and evidence requirements). Ambiguous changes such as a different request, target endpoint, measurement configuration, qualification pin, assertion value or concurrency require review. The report omits actual prompt bodies, URLs, header names/values, and accepted answer values. Case/drill identifiers and hashed assertion pointers can identify affected tests; do not embed sensitive information in identifiers. A candidate with weakened guardrails, ambiguous changes or invalid sample/execution budgets returns exit 1; unchanged or tightening-only review returns 0; invalid input or a mismatched trusted pin returns 2.

This is a conservative policy-change check, not mathematical proof that a policy is safe. Even a tightening-only PASS can change the release contract and require an explicitly approved new baseline. Do not automatically accept or recapture a baseline to bypass blocked comparisons. A trusted old policy must come from protected CI storage or a protected branch; the optional SHA-256 pin should come from a separate trusted source, not be calculated from an untrusted candidate. Running the command as a required CI step protects against unnoticed changes only if that step, the reference policy, and approval process are protected. Ordinary `release-check` remains compatible; it does not automatically run the new optional policy-diff step.

For a stricter, offline policy-lint profile:

```bash
llm-promote doctor --strict --config release-slo.yaml \
  --challenge-suite reviewed-challenges.json \
  --baseline approved-report/report.json --baseline-sha256 "$APPROVED_BASELINE_SHA" \
  --baseline-revision approved-revision --revision candidate-revision
```

Strict doctor requires at least one critical case, at least one exact assertion per case, overall/per-case quality comparisons, relative comparisons for configured absolute latency/cost limits, both HTTP-request and duration execution limits, and passing pinned manual qualification. Non-loopback plaintext HTTP permission is not allowed in this opinionated profile. In candidate mode it verifies the trusted baseline file pin, baseline revision, distinct candidate revision, and passing report/contract evidence. For initial baseline planning use `--capture-baseline` without prior baseline arguments. Strict doctor never sends requests or reads credential environment values, and rejects `--probe`. It is not release approval or proof that thresholds are appropriate to your workload. Optional strict failures do not change the behavior of ordinary `doctor`.

Supplement independently reviewed manual qualification with automatically generated, bounded offline negative controls:

```bash
llm-promote qualify-mutations --config release-slo.yaml \
  --suite reviewed-challenges.json --out mutation-report.json
```

The command requires the existing pinned original suite; it does not rewrite its pin or replace manual qualification. It exercises all-HTTP-failure, wrong and missing exact fields, high latency where reachable, missing cost evidence, missing fallback success, and incorrect external evidence revision when applicable. For an exact field of a critical case, it changes only one sample; for noncritical cases it changes that case's samples and verifies the expected assertion failure even if configured aggregate limits legitimately tolerate it. It verifies the actual gate outcomes against expected targets and reports which required gates were not targeted, including inapplicable/skipped generated scenarios. Mutation PASS also requires manual qualification PASS and all good normal samples passing. The original fixture suite is limited to 256 KiB and at most 64 generated scenarios; exceeding that budget is an explicit error. Raw mutated fixture content is not retained in the report. These deterministic tests check policy enforcement against synthetic fixtures; they do not prove semantic evaluation, resilience or production correctness.

Run a reproducible offline demonstration using the bundled reviewed fixture example:

```bash
python examples/v015_policy_guard_demo.py
```

It stores reports in a fresh `baseline-report/v015-policy-*/` directory and checks unchanged/tightened/relaxed/ambiguous policies, strict capture planning, missing baseline authorization, and generated negative controls.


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

## Validate agent workflows and record release changes (optional)

An AI agent may give the right answer while calling the wrong tool or consuming more model calls and tokens. Configure a per-case `agent_contract` to enforce required successful tools, allowed/forbidden tools, call/error counts and token limits as a separate hard release gate. Optional baseline comparisons catch relative increases in total tool calls, model calls and tokens, even when absolute limits pass.

The application must return a bounded, truthful evidence summary. It is **application-reported**, not independent tracing or runtime authorization. Missing, malformed or retried evidence blocks configured checks. The regular report contains redacted counters and violation codes, not raw tool events.

The optional `deployment-manifest` command creates caller-declared component fingerprints for a release revision (model, prompt, retrieval, workflow, infrastructure, artifact). When provided to `release-check`, the report compares them with the baseline. This helps reviewers see declared changes; hashes do not verify the remote deployment or prove root cause.

Run the 13-scenario local synthetic demo, which requires no model or AWS credentials:

```bash
python examples/v016_agent_demo.py
```

See [agent release validation and deployment fingerprints](AGENT_RELEASE_VALIDATION.md) for the JSON and YAML contracts, usage, trust limits and examples. Adding an agent contract requires an approved new baseline; existing non-agent contracts remain compatible.

## Authenticate a release decision before deployment (optional)

A tested candidate can differ from the artifact actually deployed. Use `promotion-intent` to define the protected deployment target and expected artifact/component fingerprints, `promotion-issue` to authenticate a fresh passing candidate report using the independently obtained staging artifact digest and a protected CI secret, and `promotion-verify` immediately before deployment to match the intended run, destination, policy, baseline and actual artifact. The receipt expires and fails closed on mismatches.

```bash
python examples/v017_promotion_demo.py
```

See [promotion integrity](PROMOTION_INTEGRITY.md) for the complete optional workflow and its trust boundaries. The feature does not deploy, verify remote identity, enforce single-use receipts, replace supply-chain provenance, or add any runtime dependency.

## CI integration and examples

- [Detailed setup, release contract and usage](docs/RELEASE_CONTRACT.md)
- [Generic HTTP example](examples/http-app-release.yaml)
- [Ollama-style example](examples/ollama-release.yaml)
- [Bedrock-backed application example](examples/bedrock-backed-app.yaml) (application API, not direct Bedrock API; unverified cloud recipe)
- [Staging fault drill example](examples/fault-drill.yaml)
- [Composite Action](action.yml) — reference a reviewed immutable commit; optionally pass a deployment manifest for promotion receipt creation. See the trusted workflow example in the integration guide.
- [Security](SECURITY.md) and [Release notes](CHANGELOG.md).
- [Verified impact log](EVIDENCE_LOG.md) and [contribution guidance](CONTRIBUTING.md).

## What this does not prove

The new release gate evaluates only the specified workload and thresholds. A pass is not a guarantee of general safety, lack of hallucinations, compliant handling of sensitive data, or production readiness. Native cloud SDK adapters, streaming, full schema/semantic evals, general agent trajectory testing, signed attestations and live production deployment benchmarks are outside this release. Runtime tracing and billing systems remain complementary. The local fault proxy requires deliberate staging routing/correlation, not arbitrary automatic fault injection.

No independent external adoption or third-party comparative performance benchmark is established. The controlled AWS sandbox results are maintainer-run; local tests do not establish production readiness. The 0.11.0 Gate Qualification feature is an experimental differentiator; it is not a world-first priority claim. Use trusted code and scoped staging credentials in a restricted environment; never run live gates on unreviewed public PR code. The legacy staging workflow is manual, restricted to reviewed `main`, and opt-in via `LLMP_LEGACY_STAGING_READY=true`. Configure the protected `llmp-staging` environment before enabling it. Public pull requests run only self-contained tests.

## License

[MIT](LICENSE). New modules were implemented for this project without incorporating competitor source code; standard library and declared dependencies retain their own licenses.
