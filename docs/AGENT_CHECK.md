# Offline agent checks

Run from the repository root after installing the project.

```sh
llm-promote agent-check --policy examples/agent-check/policy.json --record examples/agent-check/healthy.json
llm-promote agent-check --policy examples/agent-check/policy.json --record examples/agent-check/repeated.json
```

The first synthetic record passes (0). The second has the same correct files and replies but calls the helper twice. Only efficiency blocks (1). Invalid JSON, unknown top-level fields or invalid policy return 2. Missing required observations block. Reports go to standard output as JSON.

Keep the policy in a trusted location separate from candidate-controlled records. Both inputs are JSON up to 8 MiB each. The policy specifies an exact text snapshot (1–256 names), application reply, optional provider reply and a v0.17 agent contract pointing to /agent with at least one limit. File names are opaque keys. Additional files, absent entries and trailing newline differences matter. Use a trusted collector to include every file in the task scope, including unchanged files. Keep raw records private.

Task correctness combines the file and application checks. Provider formatting is required only when configured. Tool contract checks membership, required success and configured tool error limits. Efficiency checks configured count and token limits. A repeated name can represent legitimate work. Only set max_calls_per_tool to one for a task that requires that limit. Invalid agent evidence blocks both workflow checks. Every configured check must pass.

This command evaluates a single supplied record offline. It cannot verify the filesystem, detect omissions by the collector, execute tools, infer semantic correctness or authorize deployment. It neither changes release-check nor issues a receipt. The example is inspired by a controlled Hermes trial. Its identifiers and usage numbers are synthetic.
