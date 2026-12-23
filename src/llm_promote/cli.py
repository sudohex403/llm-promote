from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
import yaml

from llm_promote.chaos_server import serve_chaos
from llm_promote.failover_harness import LocalFailoverHarness
from llm_promote.gate import ConfigValidationError, evaluate_promotion
from llm_promote.init_cmd import run_init


def _run_demo() -> int:
    print("=== Scenario 1: Real Failover Recovery (Expected: PASS) ===")
    good = LocalFailoverHarness(primary_fail_all=True, simulate_broken_app=False)
    good.start()
    try:
        good_cfg = {
            "service_name": "demo-support-bot",
            "environments": {
                "staging": {
                    "endpoint": good.app_url,
                    "model": "support-app",
                    "failover_verify_mode": "app_failover",
                    "app_failover_endpoint": good.app_url,
                    "require_fault_observed": True,
                    "require_nonce_echo": True,
                    "require_independent_evidence": True,
                    "drill_evidence_url": good.ledger_url,
                }
            },
            "slos": {
                "max_p95_ms": 5000,
                "max_cost_per_1k_usd": 5.0,
                "min_pass_rate": 0.9,
                "require_failover_check": True,
                "max_retries": 0,
            },
            "eval_cases": [{"prompt": "What is the return window?", "must_contain": "30"}],
        }
        good_report = evaluate_promotion(good_cfg, target_env="staging", mock=False)
        print(good_report.to_markdown())
    finally:
        good.stop()

    print("\n=== Scenario 2: Spoofed False Recovery (Expected: BLOCK) ===")
    bad = LocalFailoverHarness(primary_fail_all=True, simulate_broken_app=True)
    bad.start()
    try:
        bad_cfg = {
            "service_name": "demo-support-bot",
            "environments": {
                "staging": {
                    "endpoint": bad.app_url,
                    "model": "support-app",
                    "failover_verify_mode": "app_failover",
                    "app_failover_endpoint": bad.app_url,
                    "require_fault_observed": True,
                    "require_nonce_echo": True,
                    "require_independent_evidence": True,
                    "drill_evidence_url": bad.ledger_url,
                }
            },
            "slos": {
                "max_p95_ms": 5000,
                "max_cost_per_1k_usd": 5.0,
                "min_pass_rate": 0.9,
                "require_failover_check": True,
                "max_retries": 0,
            },
            "eval_cases": [{"prompt": "What is the return window?", "must_contain": "30"}],
        }
        bad_report = evaluate_promotion(bad_cfg, target_env="staging", mock=False)
        print(bad_report.to_markdown())
    finally:
        bad.stop()

    if good_report.all_passed and not bad_report.all_passed:
        print("\nDEMO OK: Verified recovery PASSED and spoofed recovery was BLOCKED.")
        return 0
    print("\nDEMO FAILED: Unexpected scenario results.", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="llm-promote", description="CLI-first SRE release gate for AI applications.")
    from llm_promote import __version__
    from llm_promote.release_cli import add_commands
    parser.add_argument('--version', action='version', version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_cmd = subparsers.add_parser("init", help="Scaffold starter ai-slo.yaml and GitHub Actions workflows")
    init_cmd.add_argument("--config", default="ai-slo.yaml")
    init_cmd.add_argument("--workflow", default=".github/workflows/promote-gate.yml")
    init_cmd.add_argument("--force", action="store_true")

    subparsers.add_parser("demo", help="Run a self-contained failover demo (PASS real recovery + BLOCK spoofed recovery)")

    check_cmd = subparsers.add_parser("check", help="Run validated SLO, cost, quality, and failover gates")
    check_cmd.add_argument("--config", default="ai-slo.yaml")
    check_cmd.add_argument("--env", default="production")
    check_cmd.add_argument("--runs", type=int, default=1)
    check_cmd.add_argument("--concurrency", type=int, default=1)
    check_cmd.add_argument("--mock", action="store_true")
    check_cmd.add_argument("--baseline", default="")
    check_cmd.add_argument("--max-p95-regression-pct", type=float, default=None)
    check_cmd.add_argument("--max-cost-regression-pct", type=float, default=None)
    check_cmd.add_argument("--max-pass-rate-drop-pct", type=float, default=None)
    check_cmd.add_argument("--markdown-out", default="")
    check_cmd.add_argument("--json-out", default="")
    check_cmd.add_argument("--trace-out", default="")

    chaos_cmd = subparsers.add_parser("chaos-server", help="Run a local mock LLM server simulating faults and latency")
    chaos_cmd.add_argument("--host", default="127.0.0.1")
    chaos_cmd.add_argument("--port", type=int, default=8080)
    chaos_cmd.add_argument("--fail-every", type=int, default=3)
    chaos_cmd.add_argument("--status-code", type=int, default=429)
    chaos_cmd.add_argument("--delay-ms", type=int, default=0)

    agent = subparsers.add_parser("agent-check", help="Check a recorded agent task offline")
    agent.add_argument("--policy", required=True)
    agent.add_argument("--record", required=True)
    add_commands(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from llm_promote.release_cli import NEW_COMMANDS, run_command
    if args.command == "agent-check":
        from .agent_check import run
        return run(args.policy, args.record)

    if args.command in NEW_COMMANDS:
        return run_command(args)

    if args.command == "init":
        created = run_init(Path(args.config), Path(args.workflow), force=args.force)
        print("Created:\n" + "\n".join(f"  - {p}" for p in created) if created else "Files already exist.")
        return 0

    if args.command == "demo":
        return _run_demo()

    if args.command == "chaos-server":
        serve_chaos(args.host, args.port, args.fail_every, args.delay_ms, args.status_code)
        return 0

    if args.command == "check":
        config_path = Path(args.config)
        if not config_path.exists():
            print(f"Error: config file '{config_path}' not found.", file=sys.stderr)
            return 2
        try:
            with config_path.open("r", encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}
            baseline_data = None
            if args.baseline:
                bp = Path(args.baseline)
                if not bp.exists():
                    print(f"Error: baseline file '{bp}' not found.", file=sys.stderr)
                    return 2
                with bp.open("r", encoding="utf-8") as bf:
                    baseline_data = json.load(bf)
            report = evaluate_promotion(
                config=config,
                target_env=args.env,
                mock=args.mock,
                runs_per_case=args.runs,
                concurrency=args.concurrency,
                baseline=baseline_data,
                max_p95_regression_pct=args.max_p95_regression_pct,
                max_cost_regression_pct=args.max_cost_regression_pct,
                max_pass_rate_drop_pct=args.max_pass_rate_drop_pct,
            )
        except (ConfigValidationError, yaml.YAMLError, json.JSONDecodeError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

        md = report.to_markdown()
        print(md)
        if args.markdown_out:
            Path(args.markdown_out).write_text(md + "\n", encoding="utf-8")
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
        if args.trace_out:
            lines = [json.dumps(t.to_dict()) for t in report.traces]
            Path(args.trace_out).write_text(("\n".join(lines) + ("\n" if lines else "")), encoding="utf-8")
        return 0 if report.all_passed else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
