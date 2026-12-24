"""The script that measures a real model, here with the scripted one."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import pytest

from fakes.llm import FakeLlm, Reply, example, failure
from selection.cases import CASES
from selection.oracle import Oracle, answer, asks_for

SCRIPT: Final = Path(__file__).parents[2] / "scripts" / "evaluate_selection.py"


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch, llm: FakeLlm) -> ModuleType:
    spec = importlib.util.spec_from_file_location("evaluate_selection", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("LLM_KEY", llm.key)
    return module


def test_a_good_and_a_bad_model(
    script: ModuleType, llm: FakeLlm, capsys: pytest.CaptureFixture[str]
) -> None:
    case = CASES["school"]
    is_bad = False
    asked: list[Any] = []

    def reply(body: dict[str, Any]) -> Reply:
        text = str(body["messages"])
        if "<wish>" not in text:  # the check of the endpoint
            return Reply(script_answer(body))
        asked.append(asks_for(body))
        (wish,) = (one for one in case.wishes if f"\\n{one.text}\\n" in text)
        if is_bad:
            return answer(
                {"groups": [{"n": n, "verdict": "take", "reason": ""} for n in range(20)]}
            )
        return oracles[wish.text](body)

    oracles = {wish.text: Oracle(case, wish) for wish in case.wishes}
    llm.reply = reply
    given = ["--base-url", llm.url, "--model", llm.model, "--case", "school", "--runs", "1"]
    assert script.main([*given, "--price-input", "0.1", "--price-output", "0.5"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert len(rows) == 3
    assert rows[1].split()[-7:] == ["1", "1.000", "1.000", "0.0%", "3", rows[1].split()[-2], "ok"]
    is_bad = True
    assert script.main(given) == 1
    assert "below the goal" in capsys.readouterr().out


def script_answer(body: dict[str, Any]) -> str:
    """What the check of a profile wants to see."""
    form = body.get("response_format")
    if not form:
        return "No tool."
    return json.dumps(example(form["json_schema"]["schema"]))


def test_without_a_key_or_an_endpoint(
    script: ModuleType, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = ["--base-url", llm.url, "--model", llm.model, "--case", "school"]
    llm.failures = [failure(401) for _ in range(5)]
    assert script.main(given) == 1
    monkeypatch.delenv("LLM_KEY")
    with pytest.raises(SystemExit):
        script.main(given)
