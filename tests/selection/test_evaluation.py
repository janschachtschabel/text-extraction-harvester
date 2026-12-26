"""The script that measures a real model, here with the scripted one."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import pytest

from chat.sentences import SENTENCES
from fakes.llm import FakeLlm, Reply, called, example, failure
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


def test_the_sentences_of_the_chat(
    script: ModuleType, llm: FakeLlm, capsys: pytest.CaptureFixture[str]
) -> None:
    """A model that understands all but one of them."""
    dull = SENTENCES[9].en
    texts = {text: one for one in SENTENCES for text in (one.de, one.en)}
    assert len(SENTENCES) == 14
    assert len(texts) == 28
    judge = Oracle(CASES["school"], CASES["school"].wishes[0])

    def reply(body: dict[str, Any]) -> Reply:
        rules = str(body["messages"][0]["content"])
        if body.get("tools") and "You are the assistant" not in rules:  # the check
            return called("weather", city="Paris")
        if "You are the assistant" not in rules:
            return judge(body) if "<wish>" in str(body) else Reply(script_answer(body))
        messages = body["messages"]
        sent = [one["content"] or "" for one in messages if one["role"] == "user"]
        said = next(text for text in texts if any(text in one for one in sent))
        if messages[-1]["role"] == "tool" and "Sets, each" in str(messages[-1]["content"]):
            return called(_TOOLS["set_change"][0], **_TOOLS["set_change"][1])
        if messages[-1]["role"] == "tool" or said == dull:
            return Reply("Gut.")
        name, arguments = _TOOLS[texts[said].card]
        if name == "suggest_set_change":
            name, arguments = "list_sets", {}  # its number comes first
        return called(name, **arguments)

    llm.reply = reply
    given = ["--base-url", llm.url, "--model", llm.model, "--runs", "1", "--chat"]
    assert script.main(given) == 1
    rows = capsys.readouterr().out.splitlines()
    assert len(rows) == 1 + 28 + 1
    assert [row for row in rows if "not understood" in row] == [rows[1 + 14 + 9]]
    assert rows[-1] == "27 of 28 understood"
    dull = ""
    assert script.main(given) == 0


_FIELD: Final = {
    **{"label_de": "Titel", "label_en": "Title", "type": "text", "several": False},
    **{"required": True, "instruction": None, "vocabulary": None, "page_source": None},
}
_NO_SETTINGS: Final = dict.fromkeys(
    (
        *("name", "format", "mode", "preview", "languages", "pages_per_minute"),
        *("purpose", "every", "at", "day", "month"),
    )
)
_TOOLS: Final[dict[str, tuple[str, dict[str, Any]]]] = {
    "source": (
        "suggest_source",
        {
            **{"kind": "website", "address": "a.example", "extent": "whole"},
            **{"terms": None, "wish": "alles", "purpose": "keep", "texts_only": False},
        },
    ),
    "set": ("draft_set", {"name": "Neu", "fields": [_FIELD]}),
    "selection": ("suggest_selection", {"wish": "alle Unterrichtsmaterialien", "among": "all"}),
    "metadata": (
        "suggest_metadata",
        {"set": None, "extension": None, "with_ai": True, "cap": 2},
    ),
    "settings": ("suggest_settings", _NO_SETTINGS | {"pages_per_minute": 20}),
    "set_change": (
        "suggest_set_change",
        {"set": 1, "name": None, "add": [_FIELD], "change": None, "remove": None},
    ),
    "reading": ("suggest_reading", {"what": "new", "file": None}),
}
