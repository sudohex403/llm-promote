import json
from pathlib import Path

import pytest

from llm_promote.agent_check import assess
from llm_promote.cli import main
from llm_promote.release_policy import read_json

ROOT = Path(__file__).resolve().parents[1] / "examples" / "agent-check"


def check(**changes):
    record = read_json(ROOT / "healthy.json")
    return assess(read_json(ROOT / "policy.json"), {**record, **changes})


@pytest.mark.parametrize("kind", ["extra", "missing", "newline", "changed"])
def test_files(kind):
    files = read_json(ROOT / "healthy.json")["files"]
    if kind == "extra":
        files["../other"] = "private"
    elif kind == "missing":
        del files["keep.txt"]
    elif kind == "changed":
        files["keep.txt"] = "changed"
    else:
        files["config.yaml"] = files["config.yaml"].rstrip()
    result = check(files=files)
    assert not result["checks"]["task_correctness"]
    assert result["checks"]["efficiency"]
    assert result["verdict"] == "BLOCK"


def test_format():
    result = check(provider_reply="additional text DONE")
    assert result["checks"]["task_correctness"]
    assert not result["checks"]["provider_format"]
    assert result["verdict"] == "BLOCK"
    assert not check(reply="wrong")["checks"]["application_reply"]
    policy = read_json(ROOT / "policy.json")
    del policy["provider_reply"]
    record = read_json(ROOT / "healthy.json")
    del record["provider_reply"]
    assert assess(policy, record)["verdict"] == "PASS"


def test_invalid_agent():
    agent = read_json(ROOT / "healthy.json")["agent"]
    agent["tool_calls"] *= 2
    for bad in (agent, None, {}, False):
        assert check(agent=bad)["verdict"] == "BLOCK"


def test_tool_failure():
    agent = read_json(ROOT / "healthy.json")["agent"]
    agent["tool_calls"][0]["status"] = "error"
    checks = check(agent=agent)["checks"]
    assert not checks["tool_contract"] and checks["efficiency"]


def test_cli(tmp_path, capsys):
    args = ["agent-check", "--policy", str(ROOT / "policy.json"), "--record"]
    assert main(args + [str(ROOT / "healthy.json")]) == 0
    capsys.readouterr()
    assert main(args + [str(ROOT / "repeated.json")]) == 1
    report = capsys.readouterr().out
    assert "return_days" not in report and "execute_code" not in report
    checks = json.loads(report)["checks"]
    assert [key for key, ok in checks.items() if not ok] == ["efficiency"]
    invalid = tmp_path / "bad.json"
    invalid.write_text('{"private":1,"private":2}')
    assert main(args + [str(invalid)]) == 2
    assert "private" not in capsys.readouterr().out
