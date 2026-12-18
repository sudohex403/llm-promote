# Benchmark evidence

`local-synthetic-results.json` is the saved output from the local controlled HTTP fixture benchmark for v0.10.0. It is not an LLM quality benchmark, external adoption evidence, production experiment, or third-party tool comparison.

Reproduce from the repository root:

```bash
python -m pip install -e .
llm-promote release-benchmark --out another-run.json
```

The healthy fixture is accepted; intentionally broken quality, tail latency, cost, cost drift, HTTP errors, and a false recovery signal must all block. Timing numbers vary with hardware and load. The fixture includes one controlled 429 resilience drill per scenario.

## Future external comparison protocol (not performed)

For each competing approach, pin the tool version, configure it according to its documentation, run the same independently controlled baseline/candidate service and identical test cases, and measure:

- Wall-clock setup time from a clean CI runner, dependency/installation footprint, configuration effort, and additional services required.
- Correct detection and false-block rate across healthy releases and deliberately introduced release defects. Separate supported from unsupported cases.
- Total gate duration, request count, and verified cost assumptions, reported with workload and concurrency.
- Credential isolation, report provenance, baseline comparability, and handling of missing measurements.
- Reproduce with at least two independent teams or reviewers. Record raw results with permission; avoid claiming adoption or comparative superiority until independently verified.

## v0.11.0 policy qualification

The two qualification JSON reports are saved outputs using the same pinned explicit control suite: a strict assertion versus a weakened substring assertion. They test whether the configured gates reject the intended synthetic known-bad fixtures; they do not demonstrate real provider or production behavior. The strict example qualifies 11/11 challengeable gate names. The weakened example misses the misleading answer and is blocked (8/11 coverage).
