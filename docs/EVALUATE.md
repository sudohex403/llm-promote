# Evaluate LLM-Promote

We welcome candid technical evaluations of the experimental v0.18.1 release. No endorsement, favorable result, star or production access is requested.

## Choose one evaluation

| Who | Exercise | What to observe |
| --- | --- | --- |
| Any engineer (5–10 min) | [Five-minute quick start](QUICKSTART.md) | Installation time, 7/7 expected decisions, errors and unclear steps |
| DevOps / platform engineer (30–60 min estimate) | Run the benchmark in a disposable CI pipeline; then use the [release contract](RELEASE_CONTRACT.md) with a safe sample app | Time to first decision, whether blocking exit stops the next deploy step, baseline storage |
| AI / RAG engineer (30–60 min estimate) | Choose non-sensitive expected answers, capture the known-good behavior, then introduce one controlled prompt/retrieval change | Correct and wrong answers, false passes/blocks, workload coverage |
| SRE (30–60 min estimate) | Run the included synthetic failover demo; optionally configure a safe staging drill using the integration guide | Whether observed fallback actually occurred, false recovery handling |
| Agent engineer (30–60 min estimate) | Read [agent contracts](../AGENT_RELEASE_VALIDATION.md); on a controlled app change a tool or model call count while preserving quality | Evidence availability, whether the configured policy detects extra work |
| Release engineer (30–60 min estimate) | Try the synthetic example in [promotion integrity](../PROMOTION_INTEGRITY.md) | Whether the tested versus proposed artifact is checked correctly |

Estimates are starting points, not measured onboarding times. Start with a safe fictional/approved application; require permission to use any real system. Do not test customer or production workloads without authorization. Do not run state-changing operations.

## Suggested experiment design

Before using the tool, record the behavior to protect and the policy threshold. Use sanitized cases and mark any particularly important ones as critical. Capture an approved baseline under comparable conditions; don't automatically recapture a failed candidate. Ideally repeat a healthy run and a deliberately defective run several times. Keep cases and thresholds fixed. Document failures, flaky decisions, and unsupported checks. Statistical conclusions require a sufficiently representative workload, not just the 20-sample demo.

If comparing with other tools, use equivalent inputs, test budgets, effort and expected defects; record checks that are not supported by either tool. The benchmark provided here does not establish competitive superiority.

## Share your findings

Open a [GitHub issue](https://github.com/sudohex403/llm-promote/issues/new/choose) using the evaluation template, or send privately if you cannot share the details. Include:

- Version, operating system, Python version and environment (synthetic, sandbox or live authorized staging).
- What you were trying to protect, your existing process and why this experiment matters.
- Commands, expected decisions, actual results and sanitized evidence.
- Time to first successful result and integration effort (if measured).
- Whether the tool caught the chosen regression; whether any healthy build was falsely blocked.
- What you would change; whether you would use it again, and why.
- Optional public links to your independent test repository, CI run or redacted results; any permission needed to share your identity/results.

Do not include API keys, private reports, employer/customer details, sensitive prompts, production data, unredacted cloud identifiers or account IDs. No company identity is required. Use the [security reporting instructions](../SECURITY.md) for exploitable findings.

Independent evaluations, reproduction artifacts and actual repeated use are distinct milestones. A completed demo is not production adoption. Honest negative feedback is as useful as a successful trial.
