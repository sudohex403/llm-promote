# Try LLM-Promote in five minutes

LLM-Promote is an experimental Python CLI for a decision that happens **before** production deployment: does the staged AI application still satisfy the team's release policy?

A normal HTTP health check can return 200 while an AI application gives a wrong business answer, uses more tokens or tools, or fails to recover from a dependency error. A release gate checks those behaviors and can stop the next deployment step.

The first exercise below uses controlled local HTTP fixtures (no model, API key, Docker, AWS account, or cloud bill). Allow about five minutes including installation; time depends on your machine/network. This is a functional demonstration, not a model quality benchmark.

## 1. Install in a clean environment

The pinned install below requires v0.18.1 on PyPI. Before publication, use a v0.18.1 checkout and replace `llm-promote==0.18.1` with `.` in the install command.

You need Python 3.10 or newer. Run one of the following from a **new empty directory**.

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install llm-promote==0.18.1
.\.venv\Scripts\llm-promote.exe --version
.\.venv\Scripts\llm-promote.exe release-benchmark --out synthetic-benchmark.json
```

Linux/macOS (bash/zsh):

```bash
python3 -m venv .venv
.venv/bin/python -m pip install llm-promote==0.18.1
.venv/bin/llm-promote --version
.venv/bin/llm-promote release-benchmark --out synthetic-benchmark.json
```

Installation contacts the configured package index; the benchmark uses only local HTTP services. Choose a new output filename or a new directory when repeating the benchmark to avoid overwriting previous evidence.

Expected version: `0.18.1`.

## 2. Interpret the seven decisions

The fixture uses a fictional support policy. The normal request asks **"What is the return window?"**; the expected answer is **"30 days"**. A known-good baseline is captured using 20 normal requests and four concurrent workers.

| Scenario | Deliberate fixture change | Expected decision |
| --- | --- | --- |
| healthy | Correct answer, normal response, successful observed recovery | PASS |
| quality_regression | Answer changes to "unlimited" | BLOCK |
| latency_spike | Adds 400 ms delay against a 250 ms p95 threshold | BLOCK |
| cost_overrun | Reported synthetic cost goes from $0.50 to $2.00 per 1,000 requests (limit $1.00) | BLOCK |
| relative_cost_regression | Reported synthetic cost goes from $0.50 to $0.60 per 1,000 requests (+20%, allowed +10%) | BLOCK |
| request_errors | Normal requests return HTTP 503 | BLOCK |
| spoofed_recovery | App claims recovery but does not perform the independently observed fallback path | BLOCK |

The output file contains scenario names, expected/actual outcomes, failed gates and measured fixture metrics. Confirm `all_expected: true` and all seven scenarios matched. Benchmark exit 0 means the expected decisions matched, **including** the intended blocks. It does not mean that all candidate fixtures passed.

The synthetic cost values are test data, not actual API charges. Timing can vary on slow or busy machines. If a result differs, preserve it and report the environment; do not change thresholds just to obtain green results.

## 3. Optional: see the actual request, answer and release report

For a closer look at individual candidate checks, clone the [repository](https://github.com/sudohex403/llm-promote), review the example, and select the v0.18.1 release source (if the tag is not available, select a reviewed corresponding commit). Install the pinned package as above in the clone's own virtual environment.

From the repository root, run one command:

- Windows: `.\.venv\Scripts\python.exe examples/v014_local_demo.py`
- Linux/macOS: `.venv/bin/python examples/v014_local_demo.py`

The example starts a local synthetic shipping endpoint, captures a known-good baseline, then runs four candidates against it. It prints the report directory.

| Request | Expected answer | Fixture-provided answer | Expected exit |
| --- | --- | --- | --- |
| What is the standard shipping charge? (baseline) | free or 0 USD | free | 0 (baseline capture, not approval) |
| Same question (equivalent) | free or 0 USD | 0 USD | 0 (candidate PASS) |
| Same question (incorrect) | free or 0 USD | 5 USD | 1 (BLOCK) |
| Same question (reported-auth-failure) | free or 0 USD | No valid answer; HTTP 503 | 1 (BLOCK) |
| Same question (unknown-503) | free or 0 USD | No valid answer; HTTP 503 | 1 (BLOCK) |

The example also checks citation `shipping`. All normal variants use 20 samples. In the printed report directory, open `incorrect/report.md` for blocking gates, `incorrect/response-evidence.md` for the opted-in synthetic expected/actual answer evidence, and `summary.json` for outcomes. The script exits 0 only if its expected outcomes match. The script uses no real provider or production workload.

Never enable selected-response capture for confidential, personal or customer data. Do not upload private response evidence to a public issue.

## 4. Connect to a staging application

This is the actual use case, not the synthetic demo. The application should expose a compatible JSON HTTP endpoint and a safe, repeatable workload. LLM-Promote does not create an application, model, staging deployment, or baseline automatically.

1. Run `llm-promote release-init` to scaffold a policy. Edit it to match your application, or use [a generic HTTP example](../examples/http-app-release.yaml).
2. Specify the staging URL, real request JSON, team-reviewed expected fields, sample count and quality/latency/error thresholds. Configure cost only if the app reports usable measurement data. Store credentials in the CI secret store; use staging-only, non-side-effecting requests.
3. Run `llm-promote doctor --config release-slo.yaml` to validate the plan without sending requests.
4. Point the config at an approved known-good revision; capture its baseline, check that it passed, then store it and its SHA-256 in protected CI storage. Baseline capture is not permission to deploy.
5. Deploy the new candidate to staging. Keep the approved workload and policy contract unchanged. Pass its actual immutable revision to the gate and compare it to the trusted baseline.
6. Allow the deployment step only when the candidate gate succeeds. Exit 1 is a policy block; exit 2 is an error. Both must stop promotion.

```text
Known-good release -> same test workload -> protected baseline
New staged release -> same test workload -> candidate report
                                             |
                              compare with baseline + policy
                                             |
                                    PASS or BLOCK/ERROR
                                             |
                               deployment runs only on PASS
```

See the [release contract integration guide](RELEASE_CONTRACT.md) for exact commands, pass/fail CI integration, policy qualification, external JUnit evaluation evidence and fault drills. See [agent contracts](../AGENT_RELEASE_VALIDATION.md) and [promotion integrity](../PROMOTION_INTEGRITY.md) for optional advanced checks.

This release complements evaluation and observability tools. It is not a complete evaluator or production safety certification; policy quality, trustworthy evidence, environment comparability and integration matter.

## 5. Tell us what happened

Try the first exercise, then choose one of the [evaluation paths](EVALUATE.md). Report both successes and failures. We especially want to understand whether a release problem in your own staging workflow can be reproduced, where integration is confusing, and which functionality is already covered by your current tools.
