# llm-promote

**Catch faulty AI application releases before they reach production.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE) ![Status](https://img.shields.io/badge/status-experimental-orange)

**llm-promote** is an open-source, policy-driven CI/CD release gate for AI-powered HTTP applications. It runs representative requests against a staged candidate, checks quality and operational limits, compares the candidate with a trusted baseline, and returns a machine-readable **PASS / BLOCK** decision.

**One Python package. One YAML policy. One release decision.** No mandatory model SDK, hosted dashboard, database, agent, or paid evaluator. The runtime uses PyYAML and the Python standard library.

> **Status:** v0.19.0 is experimental. A passing check means the configured tests passed; it is not proof of production safety or correctness for every input.

New in this source tree, [response contracts and release diagnostics](docs/RELIABILITY.md) can reject an unexpected field even if the answer is correct. Cost reporting can include measured retries. Use `--advisory` to inspect a staging run without authorizing promotion.

## Try it in five minutes — no API key required

The bundled local benchmark runs against HTTP fixtures, so you do **not** need an LLM, cloud account, Docker, or API key.

```bash
git clone https://github.com/sudohex403/llm-promote.git
cd llm-promote
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install .
llm-promote --version
llm-promote release-benchmark --out synthetic-benchmark.json
```

**Expected demonstration:** one healthy candidate **PASS** and six intentionally defective candidates **BLOCK**. This tests whether the gate makes the expected decisions on controlled fixtures; it is **not** a production benchmark.

- [Five-minute quickstart](docs/QUICKSTART.md)
- [Evaluate against your own safe test application](docs/EVALUATE.md)
- [Controlled AWS sandbox case study](docs/AWS_SANDBOX_CASE_STUDY.md)

## What does it check?

| Gate | What it evaluates |
| --- | --- |
| **Quality and regression** | Exact response assertions, critical cases, imported evaluation evidence, and changes against an approved baseline. |
| **Latency and errors** | p50/p95/p99, retry-inclusive request time, error rates, and configured limits. |
| **Cost** | Application-reported cost or explicitly labeled token-based estimates, with limits and regression checks. Missing required evidence blocks rather than counting as zero. |
| **Resilience** | Optional controlled HTTP 429/503 fault drills with observed fallback behavior. |
| **Release decision** | Exit code `0` for pass, `1` for block or advisory, `2` for configuration/evidence/execution error; JSON and Markdown reports. |

All checks are only as meaningful as the workloads, assertions, measurements, and thresholds you configure.

## How it fits into CI/CD

```mermaid
flowchart LR
    A[CI/CD pipeline] --> B[Staged AI application]
    B --> C[llm-promote]
    P[Release policy] --> C
    D[Approved baseline] --> C
    C --> E{Release decision}
    E -->|PASS| F[Allow promotion]
    E -->|BLOCK| G[Stop release]
    C --> H[JSON / Markdown report]
```

The gate tests your **application's HTTP interface**, not a provider's model API directly. It can work with applications backed by local or hosted models when they expose the configured request/response contract.

## Validate a real staged candidate

1. Run `llm-promote release-init` to generate the **new release workflow** policy, `release-slo.yaml`.
2. Configure your staged application endpoint, representative requests, response assertions, sample counts, and limits.
3. Run `llm-promote doctor` to validate configuration without contacting the application.
4. Capture a known-good baseline from an approved deployment.
5. Run a candidate check against the **distinct** staged revision using the same workload and release contract.
6. Make deployment depend on the candidate check's exit code.

```bash
# First, configure release-slo.yaml for your approved known-good deployment.
llm-promote release-check --revision approved-revision \
  --capture-baseline --out baseline-report

# Then update the target endpoint to the staged candidate,
# retaining the same workload and release contract.
llm-promote release-check --revision candidate-revision \
  --baseline baseline-report/report.json \
  --baseline-revision approved-revision \
  --out candidate-report
```

These commands are **illustrative** and require an application implementing your configured JSON contract. Store baselines in trusted CI artifacts; do not automatically recapture a baseline to bypass a failed comparison. See the [release contract guide](docs/RELEASE_CONTRACT.md).

### Example policy excerpt

```yaml
schema_version: 1
service: customer-support
environment: staging
target:
  url: https://staging.example.invalid/support
  method: POST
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

The example URL is intentionally nonfunctional. Replace it with your own staging endpoint and match the expected request/response fields. The policy's sample floor is a safeguard, **not** a guarantee of statistical adequacy.

## A useful extra check: test the gate itself

A weak release policy can accept a bad application. **Gate Qualification** challenges the configured release gate with known-good and known-bad cases to verify that targeted checks actually reject the intended defects.

```bash
llm-promote qualify --config examples/qualification-policy.yaml \
  --suite examples/qualification-challenges.json --out qualification-pass.json

llm-promote qualify --config examples/qualification-weak-policy.yaml \
  --suite examples/qualification-challenges.json --out qualification-block.json
```

The bundled strict policy passes 11 targeted controls. A deliberately weakened assertion is rejected by the second example. These are **offline, synthetic tests**, not independent proof of model safety.

See [Gate Qualification](docs/GATE_QUALIFICATION.md), [generated negative controls](docs/GATE_QUALIFICATION.md), and [public acceptance criteria](docs/V1_ACCEPTANCE.md).

## Additional capabilities

- **Policy-change review:** `policy-diff` flags relaxed or ambiguous policy changes before promotion.
- **Stricter preflight:** `doctor --strict` checks an opinionated set of policy, baseline, and qualification requirements.
- **Agent workflow checks:** optional checks for reported tool use, model calls, and token limits; evidence is application-reported, not independent tracing. [Agent guide](AGENT_RELEASE_VALIDATION.md).
- **Promotion integrity:** optional intent, issue, and verify commands to bind a passing report to declared deployment artifacts and a destination. This is not a deployment system or signed supply-chain attestation. [Promotion guide](PROMOTION_INTEGRITY.md).
- **Privacy-conscious reports:** ordinary release reports omit raw prompts, response bodies, and credentials. Optional private response evidence is explicit opt-in and intended only for approved non-sensitive workloads.
- **CI integration:** reference [composite GitHub Action](action.yml) and workflow examples. Pin reviewed immutable commits and protect credentials and baselines.

## Examples and documentation

| Resource | Link |
| --- | --- |
| Quickstart | [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| Release policy and contract | [docs/RELEASE_CONTRACT.md](docs/RELEASE_CONTRACT.md) |
| Generic HTTP application | [examples/http-app-release.yaml](examples/http-app-release.yaml) |
| Ollama-backed application | [examples/ollama-release.yaml](examples/ollama-release.yaml) |
| Bedrock-backed application (unverified cloud recipe) | [examples/bedrock-backed-app.yaml](examples/bedrock-backed-app.yaml) |
| Fault drill | [examples/fault-drill.yaml](examples/fault-drill.yaml) |
| AWS sandbox case study | [docs/AWS_SANDBOX_CASE_STUDY.md](docs/AWS_SANDBOX_CASE_STUDY.md) |
| Release notes | [CHANGELOG.md](CHANGELOG.md) |
| Security guidance | [SECURITY.md](SECURITY.md) |
| Contribution guide | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Maintainer evidence log | [EVIDENCE_LOG.md](EVIDENCE_LOG.md) |

### Using an earlier llm-promote workflow?

The earlier `ai-slo.yaml` workflow and `init`, `check`, `demo`, and `chaos-server` commands remain available. They are **different from** the newer `release-slo.yaml` / `release-init` / `release-check` workflow described above. See [legacy documentation](README-legacy.md).

## Limits and trust boundaries

- A **PASS** only applies to the configured workload, thresholds, and evidence. It cannot guarantee an absence of hallucinations, unsafe responses, or production incidents.
- Local fixture benchmarks and maintainer-run sandbox tests do **not** establish independent production adoption or performance.
- Cost estimates are not provider-billing reconciliation. Agent evidence supplied by an application is not independently verified.
- Fault injection requires deliberate staging routing and correlation. Do not run destructive or state-changing workloads against production systems.
- External evaluation evidence must come from a trusted CI process. Protect baselines, policies, artifacts, and secrets from unreviewed changes.
- Streaming, native cloud SDK adapters, full semantic evaluation, general agent trajectory analysis, and production deployment benchmarking are outside the current experimental release.

See [security guidance](SECURITY.md) and [acceptance criteria](docs/V1_ACCEPTANCE.md) for more detail.

## Feedback and contributions

I built llm-promote to make pre-deployment AI application checks reproducible and actionable in ordinary CI/CD pipelines. If you try it, feedback on the quickstart, policy design, failure cases, and integration experience is especially useful.

Please [open an issue](https://github.com/sudohex403/llm-promote/issues) with a reproducible example or see [CONTRIBUTING.md](CONTRIBUTING.md) before submitting a change.

## License

[MIT](LICENSE).
