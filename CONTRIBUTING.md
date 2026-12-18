# Contributing to llm-promote

llm-promote is experimental. The goal is to make pre-release AI reliability checks reproducible and useful to application, SRE, and platform teams.

## Start here

1. Fork or clone the repository and create a branch for your change.
2. Use Python 3.10 or later:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"
   pytest -v
   python -m build
   llm-promote demo
   ```
3. Reproduce the problem with a synthetic test workload. Add a regression test if you change behavior.
4. Keep changes focused and submit a pull request with a description of the problem, the change, and your test results.

## Useful issues and community feedback

- Describe the application and deployment stage without sharing confidential details.
- Provide the llm-promote version, Python version, operating system, command, and a minimal sanitized `ai-slo.yaml`.
- Include the expected and actual gate results, with sanitized reports or logs if useful.
- Clearly distinguish mock simulations, local harness runs, and live staging tests.
- For performance or cost claims, include the test workload, sample size, concurrency, pricing assumptions, environment, and a reproducible comparison.
- For new failover examples, explain where the fault was introduced and how fallback invocation was observed independently of the application response.
- Before contributing a substantial change, open an issue to discuss the use case and intended behavior.

Never share real customer prompts, access tokens, confidential infrastructure details, or personal data. For potentially exploitable security issues, contact the maintainer privately before disclosing details in a public issue.

## Priority contribution areas

- Reproducible integration recipes for OpenAI-compatible staging endpoints.
- Reliable usage and cost accounting when retries or multiple providers are involved.
- Stronger evidence provenance and multi-case failover drills.
- Privacy-preserving traces and OpenTelemetry integration.
- Benchmarks comparing candidate releases under representative workloads.
