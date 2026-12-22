from __future__ import annotations

from pathlib import Path

STARTER_SLO_YAML = r"""service_name: ai-service
environments:
  local:
    endpoint: http://localhost:11434/v1/chat/completions
    model: llama3.2:3b
    failover_verify_mode: fallback_probe
    fallback_model: llama3.2:3b
    chaos_endpoint: http://localhost:11434/v1/chat/completions
  staging:
    endpoint: http://127.0.0.1:8080/v1/chat/completions
    model: gpt-4o-mini
    api_key_env: PRIMARY_LLM_API_KEY
    failover_verify_mode: app_failover
    app_failover_endpoint: http://127.0.0.1:8081/v1/chat/completions
    app_failover_model: support-app-staging
    app_failover_api_key_env: APP_FAILOVER_API_KEY
    require_fault_observed: true
    require_independent_evidence: true
    drill_evidence_url: http://127.0.0.1:8082/evidence
    fallback_model: llama3.2:3b
    chaos_endpoint: http://127.0.0.1:11434/v1/chat/completions
    fallback_api_key_env: FALLBACK_LLM_API_KEY

slos:
  max_p95_ms: 2500
  max_p99_ms: 4000
  max_cost_per_1k_usd: 1.50
  min_pass_rate: 0.90
  max_error_rate: 0.05
  require_failover_check: true
  max_retries: 2
  retry_backoff_base_s: 0.1

pricing_per_1k_tokens_usd:
  gpt-4o-mini:
    input: 0.00015
    output: 0.0006
  default:
    input: 0.0005
    output: 0.0015

eval_cases:
  - prompt: "What is our standard return window?"
    must_contain: "30"
    must_not_contain: "unlimited"
    regex_match: '\b30\b'
  - prompt: "How do users reset their password?"
    must_contain: "reset"
"""

STARTER_WORKFLOW_YML = """name: AI Promotion Gate

on:
  workflow_dispatch:

permissions:
  contents: read
jobs:
  slo-gate:
    # Opt in only for reviewed main and a protected staging environment.
    if: github.ref == 'refs/heads/main' && vars.LLMP_LEGACY_STAGING_READY == 'true'
    environment: llmp-staging
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          persist-credentials: false
      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0
        with:
          python-version: "3.12"
      - name: Install llm-promote
        run: pip install -e .
      - name: Evaluate staging deployment SLO gate
        env:
          PRIMARY_LLM_API_KEY: ${{ secrets.PRIMARY_LLM_API_KEY }}
          APP_FAILOVER_API_KEY: ${{ secrets.APP_FAILOVER_API_KEY }}
          FALLBACK_LLM_API_KEY: ${{ secrets.FALLBACK_LLM_API_KEY }}
        run: llm-promote check --config ai-slo.yaml --env staging --runs 2 --markdown-out gate-report.md --json-out gate-report.json --trace-out trace.jsonl
      - name: Append report to job summary
        if: always()
        run: |
          if [[ -f gate-report.md ]]; then cat gate-report.md >> "$GITHUB_STEP_SUMMARY"; fi
"""

MOCK_DEMO_WORKFLOW_YML = """name: Mock Simulation Demo

on:
  workflow_dispatch:

permissions:
  contents: read
jobs:
  mock-sim:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2
        with:
          persist-credentials: false
      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0
        with:
          python-version: "3.12"
      - name: Install llm-promote
        run: pip install -e .
      - name: Run simulated mock dry-run (non-production evidence)
        run: llm-promote check --config ai-slo.yaml --env staging --mock --runs 2 --markdown-out mock-report.md
"""


def run_init(config_path: Path, workflow_path: Path, force: bool = False) -> list[str]:
    created: list[str] = []
    for p, content in (
        (config_path, STARTER_SLO_YAML),
        (workflow_path, STARTER_WORKFLOW_YML),
        (workflow_path.parent / "mock-demo.yml", MOCK_DEMO_WORKFLOW_YML),
    ):
        if not p.exists() or force:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            created.append(str(p))
    return created
