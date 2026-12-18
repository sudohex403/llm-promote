"""Optional process-isolated release-check deadline (standard library only).

The parent never publishes a child report after a timeout. Killing the local
checker cannot cancel already-dispatched work in the tested application.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from .release_policy import PolicyError


def bounded_check(policy, revision, kwargs):
    duration = policy["execution"]["max_duration_s"]
    kwargs = dict(kwargs)
    for key in ("baseline_path", "challenge_suite"):
        if kwargs.get(key) is not None:
            kwargs[key] = os.fspath(kwargs[key])
    job = json.dumps({"policy": policy, "revision": revision, "kwargs": kwargs}, allow_nan=False)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "llm_promote.release_budget"],
            input=job, text=True, encoding="utf-8", capture_output=True,
            timeout=duration, check=False,
        )
    except subprocess.TimeoutExpired:
        raise PolicyError(
            f"Execution deadline exceeded ({duration:g} s); local checker stopped; no approval report produced. "
            "Already-dispatched upstream work may continue."
        ) from None
    if result.returncode != 0:
        raise PolicyError("Isolated execution worker failed; no approval report produced")
    try:
        reply = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        reply = None
    if isinstance(reply, dict):
        if reply.get("ok") is True and isinstance(reply.get("report"), dict):
            return reply["report"]
        if reply.get("ok") is False and isinstance(reply.get("message"), str):
            raise PolicyError(reply["message"])
    raise PolicyError("Invalid isolated execution result; no approval report produced")


def _worker():
    # The subprocess receives only the validated in-memory job (not command-line
    # prompt strings or credentials). It emits a report to the parent, never to disk.
    from .release_engine import _check_release_impl
    from .release_policy import validate_policy
    try:
        job = json.load(sys.stdin)
        p = validate_policy(job["policy"])
        report = _check_release_impl(p, job["revision"], **job["kwargs"])
        print(json.dumps({"ok": True, "report": report}, allow_nan=False), flush=True)
    except (PolicyError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"ok": False, "message": str(exc)}, allow_nan=False), flush=True)


if __name__ == "__main__":
    _worker()
