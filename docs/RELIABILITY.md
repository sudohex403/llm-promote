# Review an AI release with 0.19.0

A correct warranty answer can still include an invented promise. For example, the service may return an extra field saying the customer also gets a refund. A test that reads only `/answer` cannot see that field. A response allowlist lets the team decide which fields the application may return.

## Start offline

From the repository root with the source installed, run these commands with fresh output paths. Neither command contacts a model.

```shell
llm-promote qualify --config examples/v019/policy.yaml --suite examples/v019/suite.json --out qualification-pass.json
llm-promote qualify-mutations --config examples/v019/policy.yaml --suite examples/v019/suite.json --out qualification-report.json
```

Read [the example policy](../examples/v019/policy.yaml) and [its controls](../examples/v019/suite.json). The question asks how long the warranty lasts. The expected answer is 12 months and the source must be exactly `warranty`. The suite has a wrong answer, an extra claim, an HTTP failure, slow responses, a tail spike and a cost increase. A passing qualification means the example rejected its specified defects. Review the controls before pinning a suite for your own workload.

## Configure one case at a time

The existing `release-check` policy uses `schema_version: 1`. The legacy `ai-slo.yaml` command is unchanged. The following fragment belongs inside one case.

```yaml
assertions:
  equals_any:
    /answer: ["12 months", "12 months."]
  equals:
    /citation: warranty
response_contract:
  allowed_fields: [/answer, /citation, /usage/input, /usage/output]
  allow_fenced_json: false
  normalize:
    /answer: [trim, lowercase]
```

| Actual response change | Result with this fragment |
| --- | --- |
| Answer is " 12 MONTHS " | Answer passes after the selected operations |
| Citation is "Warranty" | Citation fails because its path has no normalization |
| Correct answer plus a new refund field | The response contract blocks, even for one sample |
| Correct answer with an unsupported claim inside the same value | Exact answer fails. A substring check could miss this |
| Markdown around the entire JSON object | Strict decoding rejects it |

- Leaving out `response_contract` keeps previous behavior. Adding `allowed_fields` enables a separate gate that requires every protected response to have an accepted shape. Missing responses also block that gate. List individual scalar or null leaves, including cost and agent metadata. Parent entries do not allow arbitrary descendants. Empty containers are rejected. Up to 128 paths and 32 levels are supported. Array positions need explicit indices. Use assertions to require field presence or check types and values. Shape checks alone cannot verify meaning.
- Use explicit JSON pointers. A slash in a key is `~1` and a tilde is `~0`. A numeric pointer can address an object key or an array index. Use exact object assertions when container type matters.
- Normalization applies to both expected and actual strings on selected `equals` or `equals_any` paths only. Select trim, lowercase, or both in that order. Avoid case folding identifiers, codes and other case-sensitive data. Do not configure both equality rules for the same field.
- Set `allow_fenced_json: true` only for applications that accept one complete lowercase json Markdown block with a JSON object inside. Prose, multiple blocks, duplicate keys and non-finite numbers fail. This applies to the whole HTTP response. If a bridge has already returned HTTP 502, the checker cannot recover the original model body. Implement approved handling in that bridge first.
- Policy changes require review and may require a fresh baseline or new qualification controls. Contract digests include case rules, sampling and pricing settings. Review with `policy-diff` before accepting a change.

## Read the cost and error evidence

By default an error or retry leaves the sample cost unknown. For a service that reports each attempt independently, set `target.cost.per_attempt: true` alongside the existing dollar pointer or token pricing fields. A measured 502 followed by a measured success adds both costs. If either amount is unavailable the total stays unknown, even if the final answer passes. Never enable this for a service that reports cumulative totals on each retry.

The checker can read configured numeric fields from error JSON up to 16 KiB. A bridge should save provider token counts before decoding the model reply and return a small JSON error envelope on a decode failure. Never copy a cost value from untrusted model text into trusted metadata. An invalid HTTP document, timeout or missing usage cannot establish a price. No-call classification belongs to the test harness that deliberately skipped inference. A bare 503 cannot prove zero spend.

Inspect `attempt_usage`, `transport_status`, `parse_status`, `assertion_status` and optional `response_shape` on each sample. The parse result describes the HTTP document. The bridge may separately report a model decoding problem through the existing allowlisted error map. Correlation IDs are hashed. Diagnostic counts cover application HTTP attempts, not hidden provider calls. Drill results are separate. Missing spend remains null. A failed cost gate now carries `cost_measurement_missing` or `cost_budget_exceeded`. A capture of selected response values is still private and opt-in.

## Decide whether a comparison is valid

Use `thresholds.max_p95_to_p50_ratio` to reject a baseline or candidate with a long tail relative to its median. With a limit of 5, a median of 100 ms and p95 of 800 ms give a ratio of 8 and block. A zero median gives no usable ratio and blocks. This is a within-run check. It cannot detect uniform slowness or establish stability across runs. Keep absolute latency thresholds and collect repeat baselines. The p95 floor is 20 samples. The p99 floor defaults to 100 and can be raised to 2,000 with `sampling.min_samples_for_p99`. Under that floor p99 is null, and a required p99 check fails preflight.

| Situation | Behavior |
| --- | --- |
| A baseline is captured | The report says approved or rejected and comparison mode capture |
| Trusted passing baseline with comparison thresholds | Both absolute and relative gates run |
| Missing or failed required baseline in strict mode | Execution stops before candidate HTTP traffic |
| Advisory run with absent baseline or matching failed capture | Only absolute checks run. The comparison is ineligible |
| Incorrect pin, workload or contract | Execution stops even in advisory mode |

Use `--advisory` on `release-check` or set top-level `policy_mode: advisory-calibration`. This **sends the configured staging requests**. A finished advisory run exits 1, has status ADVISORY and records the outcome of evaluated gates separately. It cannot capture a baseline or authorize promotion. A configuration or execution error exits 2. Never treat a nonzero exit as release approval. Keep normal CI in strict mode.

When testing with a new policy, start with a controlled staging endpoint and a known bad output. A changed prompt by itself does not prove that the model produced a defect. Record what failed and who supplied the evidence. Use independently reviewed, unseen cases before relying on the policy in a deployment pipeline.
