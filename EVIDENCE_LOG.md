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


## December 21, 2026 — v0.17.0 experimental distribution

Maintainer-reported evidence (not an external evaluation):

- Release hardening was completed in the original private development repository (PR #8, original commit `8978832`); maintainer-reported checks passed. The replacement repository preserves the release source and development history with corrected commit metadata. Historical commit hashes differ.
- Wheel/sdist built; both passed Twine validation. Latest dependency audit found no known vulnerabilities among audited packages; the unpublished project itself was skipped at that time. Secret scan reported no leaks across scanned commits. These checks do not certify security.
- PyPI installation returned v0.17.0 (80 KB wheel transfer) and PyYAML. The maintainer ran the installed CLI outside the repository: version/help succeeded and the seven local synthetic benchmark outcomes matched.
- Earlier controlled local Ollama and AWS ECS/Bedrock experiments exercised model/prompt/retrieval/agent/infra variations; latest cloud scenarios caught seeded operational regressions while normal quality remained correct. See [case study](docs/AWS_SANDBOX_CASE_STUDY.md). The cloud test preceded final workflow hardening.
- [PyPI](https://pypi.org/project/llm-promote/0.17.0/) · [Release source](https://github.com/sudohex403/llm-promote/tree/v0.17.0)

No independent evaluation, upstream adoption, production usage or measurable external benefit is documented at this milestone. Maintain the external adoption table separately; do not count maintainer installs, invited tests or download volume as adoption.

## 2026-12-28 — 0.19.0 development review

Pre-change evidence remains tied to `c6c3dad1935db195cc9750fb91cb92ec4638ef77`. In a separate AI-assisted offline replay, explicit field allowlists blocked 96 previously missed extra-field probes. The same policy replay blocked 1,728 primary defective fixtures and passed 384 healthy controls. These were known controls used during development.

The Ohio replay reproduced all 96 recorded condition decisions using archived latency. Recovering usage increased the number of calls with cost estimates from 1,251 to 1,680 of 1,680. Approved baselines increased from 7 to 8 of 16. Separately allowing one complete JSON fence increased eligibility to 10 of 16. All 27 wrong wrapped values still failed their assertions. The eligible changed-prompt trials contained zero intended INVALID outputs. No new provider requests, billing verification, independent validation, tagged release or production adoption are claimed. Record a fresh study under its actual reviewed revision.
