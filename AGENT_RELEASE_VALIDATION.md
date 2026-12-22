# Agent release contracts and declared deployment fingerprints (v0.16)

A correct final answer is not enough for a reliable AI agent. A new workflow may invoke the wrong tool, stop consulting a required policy tool, make redundant model calls or consume more tokens. Add a separate agent contract to a case to detect these regressions in staging.

## 1. Test an agent's behavior

Your application (or a trusted staging test adapter) must return the normal business response plus an explicitly summarized record of its **completed request**, with all tool/model calls and aggregate model usage. For a fictional retail support agent:

```json
{
  "answer": "30 days",
  "agent": {
    "schema_version": 1,
    "model_calls": 2,
    "input_tokens": 100,
    "output_tokens": 50,
    "tool_calls": [
      {"id": "call-1", "name": "lookup_policy", "status": "success"}
    ]
  }
}
```

Tool IDs must be unique within the request. Status must be `success` or `error`. Include each attempted tool call, even failures; count every model call and all input/output tokens across turns. No arguments, tool results, prompt text or private IDs beyond the per-request event IDs should be sent in this evidence object. Do not expose the instrumentation on a public endpoint. Models should not generate this summary themselves: derive it from application-side instrumentation.

Add `agent_contract` to the particular case in your existing release policy (other cases remain unchanged):

```yaml
cases:
  - id: returns
    critical: true
    body:
      question: What is the return window for eligible goods?
    assertions:
      equals:
        /answer: "30 days"
    agent_contract:
      evidence_pointer: /agent
      required_tools: [lookup_policy]
      allowed_tools: [lookup_policy, read_order]
      forbidden_tools: [write_order]
      max_tool_calls: 3
      max_calls_per_tool: 2
      max_tool_errors: 0
      max_model_calls: 4
      max_total_tokens: 1000
comparison:
  max_agent_tool_calls_increase_pct: 25
  max_agent_model_calls_increase_pct: 25
  max_agent_tokens_increase_pct: 25
```

These are illustrative limits, not universal recommendations. Keep the rest of the existing release policy (target, sampling, absolute thresholds, etc.). The `comparison` keys above can be added to existing comparison keys.

| Check | Result if failed |
| --- | --- |
| All named required tools successfully called at least once | BLOCK |
| No call to a forbidden tool; all calls belong to allowlist if configured | BLOCK |
| Counts within named per-request ceilings, including tool errors | BLOCK |
| Complete, valid application evidence and exactly one gate-originated HTTP attempt | BLOCK |
| Optional change in total tool/model calls or total tokens across the same configured workload | BLOCK if increase exceeds threshold |

The `agent_contract` gate requires **every** configured normal sample to pass, even noncritical cases. A fault drill referencing such a case also requires the agent contract. Business-quality rates are computed independently; an agent gate can block while quality is 100%. Comparisons use measured totals across configured normal samples, not fault drills, and do not reinterpret missing data as zero. Zero baselines allow no positive increase. A retried HTTP request is intentionally not treated as complete agent evidence.

The schema is strict: 256 tool calls, 1000 model calls and 1 billion each of input and output tokens is the supported maximum per request; lists, rules and integer counts are bounded. Supply at least one rule. A required tool cannot be forbidden, or excluded from an explicit allowlist. Raw call IDs, tool names and raw response bodies are not retained by this feature; normal reports contain coverage, numeric counts and violation codes. Existing optional private response-field capture is separate and should not be used for sensitive data.

Qualification supports agent fixtures: pin a reviewed suite with a good example, known-bad agent behavior and a challenge for each configured agent comparison. The generated mutation command also tests missing agent evidence. Test each business-relevant tool rule in the manual suite; one failed agent gate does not establish that every rule has been challenged. Policy diff blocks weakened tool rules or ceilings, and strict doctor additionally requires all three relative agent comparisons when agent contracts are configured.

**Trust boundary:** this is application-reported evidence, not an independently observed trace, a permission enforcement system, a guarantee that tools were called, or a bill reconciliation tool. Run the gate against controlled synthetic/staging accounts. An omitted or untruthful event can evade checks if the application supplies inaccurate information. Review instrumentation and include authorization and side-effect controls outside this gate. These checks do not prevent a tool from executing; they can block a later release.

## 2. Record what changed in a release

The optional local `deployment-manifest` command hashes known release inputs (up to 8 MiB per file) or records precomputed SHA-256 digests. Use immutable, CI-generated inputs, not mutable tags or secrets. Known component labels are `model`, `prompt`, `retrieval`, `agent_workflow`, `infrastructure`, and `artifact`. A descriptor file should include immutable identifiers for the real model, retrieval index or infrastructure settings; hashing a file name alone doesn't identify the contents of the deployed component. For a large artifact, use its verified precomputed digest.

```bash
llm-promote deployment-manifest --revision approved-rev \
  --component prompt=system-prompt.txt \
  --component agent_workflow=workflow.json \
  --out approved-manifest.json

llm-promote release-check --config release-slo.yaml --revision approved-rev \
  --capture-baseline --deployment-manifest approved-manifest.json \
  --out baseline-report

llm-promote deployment-manifest --revision candidate-rev \
  --component prompt=system-prompt.txt \
  --component agent_workflow=workflow.json \
  --out candidate-manifest.json

llm-promote release-check --config release-slo.yaml --revision candidate-rev \
  --baseline baseline-report/report.json --baseline-sha256 "$APPROVED_BASELINE_SHA" \
  --baseline-revision approved-rev --deployment-manifest candidate-manifest.json \
  --out candidate-report
```

Use the same component labels on both runs, with each descriptor created from that release's immutable inputs. The trusted baseline hash must come from protected CI storage. The report records added, removed, changed or unchanged declared component hashes, or explicitly reports that one manifest was unavailable. Fingerprints are optional metadata and do not change the decision or the workload digest. They bind to the supplied revision, not a remote deployment identity, and cannot prove the cause of a regression. They are not signed attestations; a validation PASS does not prove the candidate is the artifact eventually deployed.

Existing non-agent policies and reports keep their original behavior. Adding or editing an agent contract changes the release contract; after reviewing and qualifying the change, capture a new trusted baseline on the known-good release, not the failed candidate.

## 3. Run the free local demo

```bash
python examples/v016_agent_demo.py
```

The demo sends 20 HTTP requests per variant to a local synthetic application. It checks 13 outcomes: two passing controls, and 11 blocked variants with correct final answers. It shows model/tool/token relative regressions that fit within absolute limits, prohibited or repeated tools, failed required tools, malformed or missing evidence, and a declared prompt fingerprint change. No real model, network service outside loopback, AWS resource or cloud bill is involved. This is a deterministic fixture demonstration, not proof of live-agent behavior or production readiness.

Run the release-contract regression suite with `python -m unittest discover -s tests -p "test_release*.py"`.
