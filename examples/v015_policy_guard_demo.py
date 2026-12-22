"""Offline demo for policy protection. No models, HTTP servers, or AWS calls."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from llm_promote.release_policy import load_policy


def main():
    examples=Path(__file__).resolve().parent
    suite=examples/"qualification-challenges.json"
    Path("baseline-report").mkdir(exist_ok=True)
    root=Path(tempfile.mkdtemp(prefix="v015-policy-",dir="baseline-report")).resolve()
    strong=load_policy(examples/"qualification-policy.yaml")
    strong["execution"]={"max_http_requests":22,"max_duration_s":60}
    weakened=copy.deepcopy(strong)
    weakened["thresholds"].update(min_pass_rate=.8,max_p95_ms=5000,max_cost_per_1k_usd=10)
    weakened["comparison"]["max_cost_increase_pct"]=100
    weakened["cases"][0].update(critical=False,assertions={"equals_any":{"/answer":["30 days","90 days"]}})
    tightened=copy.deepcopy(strong)
    tightened["thresholds"].update(min_pass_rate=.95,max_p95_ms=200)
    changed_prompt=copy.deepcopy(strong)
    changed_prompt["cases"][0]["body"]["question"]="What is the return window for an unrelated product?"
    for name,p in (("approved",strong),("weakened",weakened),("tightened",tightened),("prompt-change",changed_prompt)):
        (root/(name+".json")).write_text(json.dumps(p,indent=2),encoding="utf-8")
    approved=root/"approved.json"
    # Demo only: the trusted reference is generated locally. In CI the approved
    # file and its pin must come from protected, independently trusted storage.
    pin=hashlib.sha256(approved.read_bytes()).hexdigest()
    results=[]
    for name,command,expected in [
        ("unchanged-policy",["policy-diff","--old",str(approved),"--new",str(approved),"--old-sha256",pin],0),
        ("tightened-policy",["policy-diff","--old",str(approved),"--new",str(root/"tightened.json"),"--old-sha256",pin],0),
        ("weakened-policy",["policy-diff","--old",str(approved),"--new",str(root/"weakened.json"),"--old-sha256",pin],1),
        ("changed-prompt",["policy-diff","--old",str(approved),"--new",str(root/"prompt-change.json"),"--old-sha256",pin],1),
        ("strict-baseline-plan",["doctor","--strict","--config",str(approved),"--capture-baseline","--challenge-suite",str(suite)],0),
        ("strict-unpinned-candidate",["doctor","--strict","--config",str(approved),"--challenge-suite",str(suite)],1),
        ("generated-negative-controls",["qualify-mutations","--config",str(approved),"--suite",str(suite)],0),
    ]:
        report=root/(name+"-report.json")
        run=subprocess.run([sys.executable,"-m","llm_promote.cli",*command,"--out",str(report)],
                           capture_output=True,text=True,timeout=60)
        if run.returncode!=expected or not report.exists():
            print(run.stdout);print(run.stderr,file=sys.stderr)
            print("Unexpected result:",name,"Reports:",root)
            return 2
        result=json.loads(report.read_text(encoding="utf-8"))
        print(f"{name}: {result['status']} (exit {run.returncode}, expected {expected})")
        if "findings" in result:
            for finding in result["findings"]:
                if finding["classification"] in {"weakened","review"}:
                    print("  ",finding["classification"],finding["path"])
        if "generated_count" in result:
            print(f"  Caught {result['caught_count']}/{result['generated_count']} generated controls")
        results.append({"scenario":name,"expected_exit":expected,"actual_exit":run.returncode,"status":result["status"]})
    (root/"summary.json").write_text(json.dumps(results,indent=2),encoding="utf-8")
    print("DEMO EXPECTATIONS MET — offline synthetic policy checks, not production evidence.")
    print("Reports:",root)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
