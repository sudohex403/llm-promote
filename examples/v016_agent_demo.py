"""Local synthetic agent contract demo. No paid model or cloud calls."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
from http.server import ThreadingHTTPServer
from pathlib import Path

from llm_promote.release_demo import handler_for, running


def response():
    return {"answer": "30 days", "agent": {"schema_version": 1, "model_calls": 2,
            "input_tokens": 100, "output_tokens": 50,
            "tool_calls": [{"id": "call-1", "name": "lookup_policy", "status": "success"}]}}


def policy(url):
    return {"schema_version": 1, "service": "retail-agent-demo", "environment": "local-test",
            "target": {"url": url},
            "sampling": {"runs_per_case": 20, "concurrency": 4},
            "execution": {"max_http_requests": 20, "max_duration_s": 60},
            "cases": [{"id": "returns", "critical": False,
                       "body": {"question": "What is the return window for eligible goods?"},
                       "assertions": {"equals": {"/answer": "30 days"}},
                       "agent_contract": {"evidence_pointer": "/agent",
                                          "required_tools": ["lookup_policy"],
                                          "allowed_tools": ["lookup_policy", "read_order"],
                                          "forbidden_tools": ["write_order"],
                                          "max_tool_calls": 3, "max_calls_per_tool": 2,
                                          "max_tool_errors": 0, "max_model_calls": 4,
                                          "max_total_tokens": 1000}}],
            "thresholds": {"min_pass_rate": .95, "max_error_rate": .05, "max_p95_ms": 5000},
            "comparison": {"max_agent_tool_calls_increase_pct": 25,
                           "max_agent_model_calls_increase_pct": 25,
                           "max_agent_tokens_increase_pct": 25}}


def scenarios():
    good = response()
    yield "baseline", good, 0, set()
    yield "healthy", copy.deepcopy(good), 0, set()
    for name, mutate, gates in [
        ("missing-tool", lambda a: a["tool_calls"].clear(), {"agent_contract"}),
        ("forbidden-tool", lambda a: a["tool_calls"].append({"id":"call-2","name":"write_order","status":"success"}), {"agent_contract"}),
        ("repeated-tool", lambda a: a["tool_calls"].extend({"id":f"call-{i}","name":"lookup_policy","status":"success"} for i in (2,3)), {"agent_contract"}),
        ("failed-tool", lambda a: a["tool_calls"][0].update(status="error"), {"agent_contract"}),
        ("absolute-token-overrun", lambda a: a.update(input_tokens=1100), {"agent_contract"}),
        ("absolute-model-overrun", lambda a: a.update(model_calls=5), {"agent_contract"}),
        ("relative-model-regression", lambda a: a.update(model_calls=3), {"baseline:agent_model_calls"}),
        ("relative-token-regression", lambda a: a.update(input_tokens=150), {"baseline:agent_total_tokens"}),
        ("relative-tool-regression", lambda a: a["tool_calls"].append({"id":"call-2","name":"read_order","status":"success"}), {"baseline:agent_tool_calls"}),
        ("duplicate-call-id", lambda a: a["tool_calls"].append(copy.deepcopy(a["tool_calls"][0])), {"agent_contract"}),
    ]:
        obj = copy.deepcopy(good)
        mutate(obj["agent"])
        yield name, obj, 1, gates
    yield "missing-evidence", {"answer":"30 days"}, 1, {"agent_contract"}


def main():
    Path("baseline-report").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="v016-agent-", dir="baseline-report")).resolve()
    active = {"response": response()}
    server = ThreadingHTTPServer(("127.0.0.1",0), handler_for(lambda body,nonce: (200,active["response"])))
    rows = []
    with running(server) as url:
        config = root/"policy.json"
        config.write_text(json.dumps(policy(url),indent=2),encoding="utf-8")
        model = root/"model.txt"; model.write_text("synthetic model v1",encoding="utf-8")
        prompt = root/"prompt.txt"; prompt.write_text("synthetic prompt v1",encoding="utf-8")
        workflow = root/"workflow.txt"; workflow.write_text("synthetic workflow v1",encoding="utf-8")
        baseline = root/"baseline"/"report.json"
        for name,obj,expected,expected_gates in scenarios():
            active["response"] = obj
            if name == "healthy":
                prompt.write_text("synthetic prompt v2",encoding="utf-8")
            manifest = root/(name+"-manifest.json")
            command = [sys.executable,"-m","llm_promote.cli"]
            result = subprocess.run(command+["deployment-manifest","--revision",name,
                                            "--component",f"model={model}","--component",f"prompt={prompt}",
                                            "--component",f"agent_workflow={workflow}","--out",str(manifest)],
                                    capture_output=True,text=True,timeout=60)
            if result.returncode != 0:
                print(result.stderr); return 2
            args = command+["release-check","--config",str(config),"--revision",name,
                            "--deployment-manifest",str(manifest),"--out",str(root/name)]
            if name == "baseline":
                args += ["--capture-baseline"]
            else:
                args += ["--baseline",str(baseline),"--baseline-sha256",hashlib.sha256(baseline.read_bytes()).hexdigest(),
                         "--baseline-revision","baseline"]
            result = subprocess.run(args,capture_output=True,text=True,timeout=75)
            file = root/name/"report.json"
            if result.returncode != expected or not file.exists():
                print(result.stdout,result.stderr); print("Unexpected result:",name,root); return 2
            report = json.loads(file.read_text(encoding="utf-8"))
            gates = {g["name"]:g["passed"] for g in report["gates"]}
            failed = {k for k,v in gates.items() if not v}
            if not gates["quality"] or not expected_gates <= failed or (expected == 0 and failed):
                print("Unexpected gates",name,gates); return 2
            if name == "healthy":
                changes = {r["component"]:r["status"] for r in report["deployment_changes"]["components"]}
                if changes != {"model":"unchanged","prompt":"changed","agent_workflow":"unchanged"}:
                    print("Unexpected changes",changes); return 2
            print(f"{name}: {report['status']} (quality PASS; exit {result.returncode}, expected {expected})")
            if failed:
                print("  Blocking gates:",", ".join(sorted(failed)))
            if name == "healthy":
                print("  Declared prompt fingerprint changed; model/workflow unchanged.")
            rows.append({"scenario":name,"expected_exit":expected,"actual_exit":result.returncode,
                         "quality_pass":gates["quality"],"blocking_gates":sorted(failed)})
    (root/"summary.json").write_text(json.dumps(rows,indent=2),encoding="utf-8")
    print("DEMO EXPECTATIONS MET — synthetic loopback responses and declared fingerprints, not live agent or production evidence.")
    print("Reports:",root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
