# v0.10.0 local validation

Tested on Python 3.12 in a local workspace. The new implementation uses no additional runtime package dependency beyond PyYAML.

| Check | Local result |
| --- | --- |
| New unittest suite | 17/17 test methods passed, including all four proxy scenario subtests |
| Legacy test functions | 13/13 cases passed by direct invocation of the original test functions (minimal pytest fixture/raises/parametrize substitutes; not an actual pytest run) |
| Legacy CLI demo | Genuine simulated recovery passed; spoofed recovery blocked |
| Legacy bundled policy mock | Passed, explicitly non-production simulation |
| New local HTTP benchmark | All seven expected candidate decisions |
| Python syntax compilation | Passed |
| Example policy validation | Four examples parsed/validated |
| Generated starter policy + doctor | Passed |
| CLI result codes, report integrity and refusal to overwrite | Passed locally |
| Workflow/action manifests | Parsed as YAML; remote GitHub execution unverified |
| Legacy application modules/config/tests | Existing gate.py, failover_harness.py, chaos_server.py, init_cmd.py, ai-slo.yaml and both legacy tests byte-identical |
| Python wheel/sdist build and installation | Not verified locally: hatchling, pytest and build were unavailable in the execution environment |
| Real provider endpoints, production benchmarks, independent adoption | Not performed/established |

The new test suite does not need pytest and can be run via:

```bash
PYTHONPATH=src python -m unittest discover -s tests -p 'test_release*.py' -v
```

Full project CI is configured to run pytest, package building, clean wheel install, and local synthetic checks. Review a real GitHub run before publishing. Product-specific cloud recipes have not been validated against live services.

# v0.11.0 local validation

- 25/25 release-contract unittest methods passed (17 retained, 8 new).
- 13/13 original legacy cases passed by direct invocation with minimal pytest substitutes, not a full pytest run.
- Legacy CLI demo still verified real simulated recovery and blocked spoofed recovery.
- Offline qualification: strict policy qualified all 11/11 configured challengeable gates; deliberately weakened policy qualified 8/11 and was blocked. Repeated report generation produced identical JSON for each policy.
- Tested missing or modified pinned suite, wrong named gate, missing critical-case isolation, positive control failure, missing baseline qualification evidence, and offline sample-budget validation.
- No additional mandatory dependencies; no model credentials or external requests used for qualification.
- These are local synthetic results, not evidence of production compatibility, complete defect coverage, or comparative superiority. Full CI, real package builds, live integrations and independent trials remain necessary.
