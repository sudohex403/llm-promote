# Changelog

## 0.19.0 — Release reliability (unreleased)

- Added opt-in JSON field allowlists, bounded Markdown JSON handling and per-field string normalization.
- Separated transport, parse, assertion and field checks. Added explicit baseline and comparison states.
- Added per-attempt usage, distinct cost failure reasons, optional tail stability and a configurable p99 minimum.
- Added advisory calibration, deterministic policy challenges and offline tests. Existing defaults remain strict.
- See [configuration and migration](docs/RELIABILITY.md).

## 0.18.1 — Packaging correction

The 0.18.0 source archive included a local test environment and benchmark output. This release restricts source archive contents and adds a release file check. CLI behavior is unchanged.

## 0.18.0 — Offline agent checks (experimental)

- Added `agent-check --policy POLICY.json --record RECORD.json` to evaluate a single recorded task.
- Report exact file matches, application reply, optional provider formatting, tool rules and efficiency separately. All configured checks must pass.
- Added synthetic examples and eight tests, including correct output with an extra tool call.
- Existing `release-check` behavior and runtime dependencies remain unchanged.

## 0.17.0 — Initial public experimental release candidate

This is a cumulative release candidate, not a claim of production certification.

- Policy-driven HTTP release checks for quality, critical cases, latency,
  errors, cost, baseline regression, and controlled fallback.
- Offline policy qualification, external JUnit evidence, protected policy diff
  and mutation checks.
- Opt-in selected-response evidence, exact typed equivalent answers,
  bounded request/deadline controls, and categorized failure diagnostics.
- Optional agent contracts and comparison of tool calls, model calls, and
  tokens, plus caller-declared deployment component fingerprints.
- Optional time-limited authenticated promotion receipts that bind trusted
  candidate results to an expected deployment intent and immutable artifact.
- Lightweight Python CLI with PyYAML as its sole declared runtime dependency.
- CI security hardening: restricted legacy live workflow, immutable action
  references, read-only repository token scopes, no persisted checkout
  credentials, and optional deployment-manifest input for the composite Action.

Local and controlled sandbox validation exercise representative scenarios;
these are not evidence of independent adoption or general production readiness.
See the README for scope and limitations. The legacy check and demo remain
available.
