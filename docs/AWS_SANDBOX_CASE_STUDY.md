# Controlled AWS sandbox case study: correct answers are not enough

**Maintainer experiment, December 2026.** The candidate checks below used LLM-Promote v0.17.0 development code in a personal controlled AWS sandbox. The final publicly distributed v0.17.0 subsequently received additional release-workflow hardening and package tests; this is not a claim that the exact final package was rerun against all cloud scenarios. The application and questions were fictional. These are maintainer-run experiments, not independent production use or a comparative benchmark.

## Problem

A retail support agent answers questions about returns, refunds, warranties, shipping and contact. A new release can answer everything correctly while making more model/tool calls or failing when the primary provider is throttled. A conventional health check or answer-only test would not detect those issues by itself.

## Setup

The sample agent ran in Amazon ECS in Ohio, invoking Amazon Bedrock in Northern Virginia. The baseline performed a policy lookup tool call and two model calls per normal request. The runner used the same configured workload (5 fictional cases, 4 repetitions each, 20 normal samples) against baseline and candidate. Both used the release policy's configured absolute limits, agent counts and relative regression gates. A separately correlated gateway throttling drill injected HTTP 429 and observed recovery through a fallback model. The fault was injected by the test gateway, not a genuine Bedrock outage.

```text
Trusted baseline deployment               Staged candidate deployment
       |                                          |
       +-------- Same five-question workload -----+
                          |
              HTTP response + agent evidence
                          |
       Quality, cost, latency, counts, fallback policy
                          |
                  Pass / Block decision
                          |
              Verify tested artifact before launch
```

## What we changed and observed

| Scenario | Deliberate change | Normal answer quality | Agent/fault evidence | Release result |
| --- | --- | --- | --- | --- |
| Healthy control | Same declared components, distinct candidate revision | 20/20 | 20 tool calls; 40 model calls; 23,496 reported tokens; observed fallback | PASS; same approved immutable task definition launched and checked healthy in sandbox |
| Extra model call | Add a model call per request while keeping answer correct | 20/20 | 60 vs 40 calls (+50% vs allowed +25%); 37,168 vs 23,496 tokens (+58.19% vs allowed +35%) | BLOCK; no promotion task started |
| Extra tool call | Add a tool call per request while keeping output correct | 20/20 | 40 vs 20 tool calls (+100% vs allowed +25%) | BLOCK; no promotion task started |
| Broken fallback | Disable the recovery path for the gateway fault | 20/20 | HTTP 503 on the drill; primary fault observed, no successful fallback observed | BLOCK; no promotion task started |

The healthy candidate's estimated inference cost was $0.050736 per 1,000 normal requests; the extra-model-call candidate's was $0.082327 per 1,000. These are estimates based on reported usage and configured pricing, not measured invoices or total AWS infrastructure cost. Each candidate is compared with its own captured baseline, not a fixed universal reference. The small fictional workload is not statistically representative of a production agent.

A separate negative check proposed an untested container image after the healthy decision. The promotion verification rejected the mismatched image digest; the untested task did not launch. The receipt mechanism authenticates specified trusted inputs under a protected CI secret. It does not independently attest remote deployment identity, perform deployment, or replace supply-chain controls.

### Why this matters

Three intentionally defective candidates gave correct answers on all 20 normal requests. The configured release gates still stopped them based on operational behavior. The result illustrates why answer quality alone is insufficient for an AI release decision.

Agent counts and tokens were reported by the sample app, not furnished by independently verified tracing. The gateway drill provides correlated observations for that configured path, not general outage resilience. The specific code changes and thresholds were controlled by the maintainer. The exercise demonstrates behavior on seeded faults, not the false-negative rate for naturally occurring defects.

## Reproduce the idea locally

The [quick start](QUICKSTART.md) runs a no-provider-cost seven-scenario local benchmark. From reviewed release source, run `python examples/v016_agent_demo.py` and `python examples/v017_promotion_demo.py` with the installed package to explore agent regressions and artifact authentication using synthetic fixtures. Those scripts are not the AWS lab, and reproducing them does not reproduce the cloud metrics above.

The original sandbox archives are maintained privately; a public sanitized cloud reproduction bundle is not yet available. We invite independent engineers to choose their own application and report results, including failures. Please see [evaluation guidance](EVALUATE.md).
