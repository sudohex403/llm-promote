# Optional execution budgets (v0.12.0)

A release contract can now bound the checker before it generates unnecessary HTTP attempts and terminate a slow local checker. No new dependency is required.

```yaml
execution:
  max_http_requests: 40
  max_duration_s: 60
```

- **HTTP budget:** the conservative planned maximum is normal samples × (1 + max retries) + 2 × number of fault drills. Each drill can issue one application request and one evidence GET. An insufficient budget is rejected before network access (exit 2). This is a limit on gate-originated HTTP transport calls, including retries, not upstream model invocations, token use, or billed spend. The checker does not control traffic generated inside the target application.
- **Deadline:** an opt-in subprocess runs the full release evaluation (including qualification and baseline checks). The parent terminates the subprocess if the configured timeout elapses, exits 2, and does not write an approval report. Process creation, parent preflight, job serialization and termination/cleanup overhead are outside the subprocess timeout; it is not an exact whole-CI-job deadline. Already-dispatched application or provider work may continue. Use CI job timeouts and provider-side budgets as complementary controls.
- Both settings are optional; without them the previous in-process behavior and workload digest remain unchanged. Adding or changing these settings changes the policy contract; capture a new trusted baseline.
- `doctor` shows the worst-case request plan without contacting the application. `doctor --probe` is a separate explicit one-request diagnostic, governed by the per-attempt timeout, not the release-check process deadline.
- Exit 0 permits promotion only if the configured candidate checks pass. Exit 1 means a completed evaluation blocked. Exit 2 means a setup/evidence/budget error; the pipeline must block in both nonzero cases.

Try with a local installed Ollama model:

```bash
llm-promote doctor --config examples/ollama-budget-release.yaml
llm-promote release-check --config examples/ollama-budget-release.yaml --revision local-budget-test --capture-baseline --out baseline-report
```

Use a fresh output directory. A baseline capture is not candidate approval. The budget does not establish a guaranteed inference cost: retries and upstream application calls are not always visible. Require trusted application cost evidence when using cost checks and provider-side spending/rate limits where appropriate.
