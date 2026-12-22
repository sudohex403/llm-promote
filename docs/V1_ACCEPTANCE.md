# Public v1.0 release bar — HOLD

The project should not be marketed as a 9/10 production-ready solution merely because code or a synthetic demonstration works. The following bars are proposed engineering acceptance requirements. Local results are preliminary until independently reproduced. The maintainer reports v0.17.0 is installable through PyPI; the stable v1.0 release remains on hold. The status below records progress as of December 21, 2026, not independent certification.

| Area | Required evidence before stable release | Current status |
|---|---|---|
| Signature feature | A strict policy qualifies and a deliberately weakened policy fails; independently reviewed business controls; no live requests on missed or missing qualification | Local synthetic proof only |
| Packaging | Clean wheel/sdist build, clean install, CLI smoke tests across supported Python versions | Maintainer reports wheel/sdist build, Twine checks and PyPI installation; broader independent testing pending |
| Regression | Existing commands remain compatible; all test suites under real pytest plus clean-wheel tests | Maintainer reports 106 tests and 76 subtests passed locally before final merge; Original private development repository PR #8 checks reported completed; independent reproduction pending |
| Integration | At least 3 representative AI application stacks (local, containerized, managed-provider-backed) using real application responses and stable deployment identities | Controlled Ollama and Bedrock/ECS experiments; representative external integrations still pending |
| Evidence quality | Representative workloads with independently chosen positive/negative data; repeatability, false-block rate and meaningful regression detection, review sample sizes and inference variability | Pending |
| Execution safety | Bounded retries, requests, time and spend with independently reviewed negative controls, redacted evidence and failure-closed behavior | Request/deadline controls and negative tests exercised; independent review and actual provider bill reconciliation still pending |
| Differentiation | Run at least two comparable tools on an equal-coverage defect suite; record setup effort, request cost/duration, caught defects, false blocks, unsupported checks; repeat in a clean runner | Pending |
| User experience | At least 2 external engineers complete integration from README and provide independently verifiable feedback; target under 10 minutes for supported straightforward HTTP flows (measure, do not assume) | Pending |
| Provenance and publishing | Clear licensing, employer/ownership check, dependency and source-provenance review, release notes and truthful claims | MIT license, release hardening and maintainer-reported secret/dependency scans; retain independent provenance/ownership review |

## Benchmark goals (targets, not results)

- No additional mandatory runtime dependency unless an evidenced need is approved.
- No external calls for policy qualification; live validation must remain separate.
- Detect every explicitly specified critical seeded fault in the agreed benchmark.
- Measure false blocks on repeated healthy releases. Establish tolerances before testing and publish uncertainty/sample count.
- Demonstrate equal or better detection coverage with less integration effort relative to the selected comparable workflows, or state where it does not win.
- No stable release designation or superiority claim until the validation results support it.

Independent industry adoption is a separate outcome; genuine pilots, issues, reproducible outcomes, and contributor records are more meaningful than fabricated statistics or a numeric self-rating.
