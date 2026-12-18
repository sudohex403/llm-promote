# llm-promote Adoption & Impact Log

Record reproducible results and independently verifiable community activity. Do not count mock simulations as production evidence or infer adoption from stars or downloads.

## Releases & Milestones

- `v0.8.2`: Local failover demonstration and evidence-ledger validation.
- `v0.9.0–v0.9.3`: Pre-launch hardening, including explicit rejection of disabled independent evidence in application failover mode, corrected starter-policy regex escaping, and regression test updates.
- `v0.9.4`: Expanded README and version metadata. Corrected distribution restores the complete MIT license, ignore rules and three CI workflow files; clarifies integration requirements and experimental limitations, and adds a contribution guide. Application source, configuration, and tests remain unchanged from the original v0.9.4 distribution.

## External Adoption & Community Signals

No independently verified external adoption or production benchmarks are recorded in this distribution.

| Date | External contributor or organization | Activity or use case | Verifiable link / evidence |
| --- | --- | --- | --- |
| — | — | No entries yet | — |

For future entries, record the version, test mode (mock, local harness, or live staging), workload, measured results, and source. Obtain permission before naming organizations or sharing their data.

## v0.10.0 experimental development milestone

- Additive release contract, generic JSON HTTP checks, strict comparisons, external JUnit evidence, loopback fault proxy, synthetic benchmark and composite Action template.
- No claim of public release, cloud validation, independently verified adoption, or competitive benchmark. Local measured results are documented in the validation notes.

## v0.11.0 experimental development milestone

- Added pinned, offline Gate Qualification to exercise actual configured release gates against explicit known-good/bad controls. Strict local fixture qualified 11/11 configured challengeable gates; a deliberately weakened keyword-only assertion caused qualification to block with 8/11 covered. These are controlled synthetic results, not proof of industry-first novelty, cloud deployment readiness, competitor performance, adoption, or legal authorship.
- See `benchmarks/qualification-pass.json`, `benchmarks/qualification-block.json`, and `docs/V1_ACCEPTANCE.md`. Stable public release remains on hold.
