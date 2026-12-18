# Gate Qualification (experimental)

The release candidate can appear healthy because a test is incapable of detecting the relevant defect. Gate Qualification tests the team's actual configured readiness rules against independently authored synthetic good/bad controls *before* the application release test starts. It complements evaluation mutation testing, conventional chaos experiments, and baseline analysis rather than replacing them.

## Why it matters

Suppose a return-policy assertion only checks for the phrase "30 days". The application replies "Not 30 days; unlimited." A naive substring check passes. A qualification fixture explicitly labels that response as a known failure and expects the quality gate to block. If the configured evaluation misses it, qualification fails even if an unrelated operational limit also blocks that same response.

## Quick start

```bash
llm-promote qualify --config examples/qualification-policy.yaml --suite examples/qualification-challenges.json --out good.json
llm-promote qualify --config examples/qualification-weak-policy.yaml --suite examples/qualification-challenges.json --out weak.json
```

Expected results: first exits 0; second exits 1. A configuration/format/pin error exits 2. Both are offline and require no API credentials. The examples have team-style synthetic responses and intentionally defined fault conditions; no real external quality result or cloud test is asserted.

## Construct your control suite

The JSON format is:

```json
{
  "schema_version": 1,
  "controls": {
    "cases": {
      "returns": {
        "status_code": 200,
        "latency_ms": 100,
        "response": {"answer": "30 days", "cost_usd": 0.001}
      }
    }
  },
  "challenges": [
    {
      "id": "incorrect-business-answer",
      "expect_block": ["quality", "critical_cases"],
      "case_overrides": [
        {
          "case_id": "returns",
          "runs": "all",
          "response": {"answer": "Not 30 days; unlimited", "cost_usd": 0.001}
        }
      ]
    }
  ]
}
```

This abbreviated fragment illustrates control syntax, not a complete passing suite: every applicable gate needs an explicitly targeted negative control. Use the full [example](../examples/qualification-challenges.json) as a starting point. `controls.cases` must match all configured cases, and normal fixture samples are repeated for the policy's configured run count. Override `runs` with a list of zero-based sample indices to test a sparse defect, e.g. one critical failure hidden by a high aggregate quality rate. The fields are `response`, `status_code`, `latency_ms`, and optional `attempts`. Cost is computed through the live gate's configured cost pointer/pricing logic; omit cost evidence in the response to test a fail-closed cost gate. No synthetic `passed` flag is accepted in normal case fixtures.

A known-good control is also used as the baseline for relative gates; author independent numeric limits in the suite, rather than automatically generating them from the policy. A scenario can change one or more fixture fields and must list at least one expected gate. All explicitly targeted gates must reject it; other rejections cannot hide a targeted miss. Every configured gate must be covered. Every critical case requires a challenge in which that case fails without any other critical case failing. If there are no declared critical cases, the critical aggregate gate still runs but is not challengeable. The same live absolute, comparative, critical-case, quality-assertion, and cost-evidence functions are called.

For external quality checks, provide `controls.external_tests` using the same test ID/boolean structure as the JUnit binding. Negative controls may set `external_tests`, `external_age_s`, or `external_revision` to verify rejection. Those values are synthetic inputs, not independent eval results.

For every configured drill, include a known-good fixture in `controls.drills`, keyed by drill ID, with response/status/latency and `evidence` fields. Evidence format:

```json
{
  "schema_version": 1,
  "nonce": "MATCH",
  "fault": "rate_limit",
  "events": ["primary_fault", "fallback_attempt", "fallback_success"]
}
```

The reserved fixture nonce `MATCH` is replaced with a fixed internal test value; anything else can challenge correlation failure. `drill_overrides` maps drill IDs to changed fields, including evidence with absent/out-of-order events or wrong nonce. The offline and live drill paths share the same verdict verifier. Actual live network/transport behavior still requires an independently observed staging drill.

## Enforce before real application calls

From a trusted branch, review the challenge file and pin its exact bytes:

```bash
python -c "import hashlib; print(hashlib.sha256(open('challenge-suite.json','rb').read()).hexdigest())"
```

Add:

```yaml
qualification:
  suite_sha256: REPLACE_WITH_REVIEWED_LOWERCASE_SHA256
```

Then run baseline capture and every candidate gate with `--challenge-suite challenge-suite.json`. For example:

```bash
llm-promote release-check --config release-slo.yaml --revision known-good \
  --capture-baseline --challenge-suite challenge-suite.json --out baseline-report
llm-promote release-check --config release-slo.yaml --revision candidate \
  --baseline baseline-report/report.json --challenge-suite challenge-suite.json --out candidate-report
```

Pass required external eval evidence and configure actual staging fault drills as appropriate. These commands reject before live HTTP if qualification is absent, pin-mismatched, or inadequate. Run the first standalone `qualify` command to obtain a full diagnostic when the preflight blocks. Candidate reports include the offline qualification result separately from live gate evidence. The baseline contract includes the suite pin; changing it requires a fresh trusted baseline.

The composite Action supports `challenge-suite` as an optional input. When a pinned policy requires it, the live gate cannot omit the suite. Protect both policy and pin in trusted CI; a user able to remove the requirement, modify both the file and pin, or change the checker code could bypass the intended control. Preserve exact line endings for pinned files.

## Scope and limitations

- No API requests, model spend, model SDK, or new runtime dependency.
- Coverage measures the explicit controls the team authored, not all real-world faults, semantic correctness, or a general probability of safe deployment.
- A trivially permissive or poorly chosen fixture suite can give false confidence. Independently review the positive and negative controls; prefer realistic business failure examples and critical cases. No automatic guarantee of independent authorship is provided.
- Qualification never substitutes for real staged endpoint, external evaluator, fault proxy, load, security, or cloud tests.
- Similar methods exist in traditional mutation testing and AI evaluation adequacy research/tools. The proposed differentiation is one pinned, offline qualification step spanning this black-box AI release contract's quality, operational, comparison, external-evaluation and recovery verdicts. It is not a verified industry-first invention.
