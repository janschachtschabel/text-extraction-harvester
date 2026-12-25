import json
import logging
from typing import Any

import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient

from harvester.logging import configure_logging
from harvester.tracing import TraceMiddleware


def stdout_lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if line]


def test_one_json_object_per_line(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")
    configure_logging("INFO", "json")  # a second call does not double the lines

    structlog.get_logger("app").info("hello", answer=42)
    logging.getLogger("third.party").warning("from the standard library")

    first, second = (json.loads(line) for line in stdout_lines(capsys))
    assert (first["event"], first["level"], first["answer"]) == ("hello", "info", 42)
    assert first["timestamp"].endswith("Z")
    assert (second["event"], second["level"]) == ("from the standard library", "warning")
    assert second["timestamp"].endswith("Z")


def test_text_format(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "text")

    structlog.get_logger("app").info("hello", answer=42)

    (line,) = stdout_lines(capsys)
    assert "hello" in line
    assert "answer" in line
    with pytest.raises(json.JSONDecodeError):
        json.loads(line)


def test_level_filters_events(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("WARNING", "json")

    structlog.get_logger("app").info("dropped")
    logging.getLogger("other").info("dropped too")
    structlog.get_logger("app").warning("kept")

    (line,) = stdout_lines(capsys)
    assert json.loads(line)["event"] == "kept"


@pytest.mark.parametrize("level", ["DEBUG", "WARNING", "ERROR"])
def test_the_http_client_is_muted(capsys: pytest.CaptureFixture[str], level: str) -> None:
    """Its lines have the addresses, and at DEBUG the headers, of the calls to the workers
    and the language models."""
    configure_logging(level, "json")

    for name in (
        *("httpx", "httpcore.connection", "httpcore.http11"),
        *("httpx2", "httpcore2.connection", "openai._base_client"),
    ):
        logging.getLogger(name).debug("a header")
        logging.getLogger(name).info("HTTP Request: GET https://example.org")

    assert stdout_lines(capsys) == []


def test_a_traceback_is_one_json_line_without_locals(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")

    def fail() -> None:
        password = "hunter2"  # noqa: F841, S105 - a local that must not be logged
        raise RuntimeError("boom")

    try:
        fail()
    except RuntimeError:
        logging.getLogger("uvicorn.error").exception("failed")

    (line,) = stdout_lines(capsys)
    assert json.loads(line)["exception"][0]["exc_type"] == "RuntimeError"
    assert "hunter2" not in line


def test_text_format_never_uses_rich(monkeypatch: pytest.MonkeyPatch) -> None:
    """structlog takes `rich` for tracebacks when it is installed, and rich prints frame locals."""
    renderers: list[dict[str, object]] = []
    original = structlog.dev.ConsoleRenderer

    def spy(**options: Any) -> structlog.dev.ConsoleRenderer:
        renderers.append(options)
        return original(**options)

    monkeypatch.setattr(structlog.dev, "ConsoleRenderer", spy)

    configure_logging("INFO", "text")

    (options,) = renderers
    assert options["exception_formatter"] is structlog.dev.plain_traceback


def traced_client() -> TestClient:
    app = FastAPI()
    app.add_middleware(TraceMiddleware)

    @app.post("/login")
    async def login() -> None:
        structlog.get_logger("app").info("inside")

    return TestClient(app)


def test_access_line_has_the_trace_and_no_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")

    with traced_client() as client:
        client.post(
            "/login?code=in-query",
            content="password=in-body",
            headers={
                "cookie": "harvester_session=in-cookie",
                "x-client-trace-id": "trace-42",
                "x-b3-spanid": "e457b5a2e4d86bd1",
            },
        )

    # The test client logs its own request line (with the query string) under "httpx2".
    entries = [json.loads(line) for line in stdout_lines(capsys)]
    lines = [entry for entry in entries if entry["logger"] != "httpx2"]
    inside, access = lines
    assert (inside["event"], inside["trace_id"]) == ("inside", "trace-42")
    assert access["event"] == "request"
    assert (access["method"], access["path"], access["status"]) == ("POST", "/login", 200)
    assert (access["trace_id"], access["x_b3_spanid"]) == ("trace-42", "e457b5a2e4d86bd1")
    assert access["duration_ms"] >= 0
    for secret in ("in-query", "in-body", "in-cookie"):
        assert secret not in json.dumps(lines)


def test_pages_that_ask_again_and_again_are_quiet(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")

    with traced_client() as client:
        client.get("/openapi.json", headers={"hx-request": "true"})
        client.get("/openapi.json")
        client.get("/nowhere", headers={"hx-request": "true"})  # trouble is always said
        client.post("/login", headers={"hx-request": "true"})  # and so is what changes something

    lines = [json.loads(line) for line in stdout_lines(capsys) if '"request"' in line]
    assert [(one["path"], one["status"]) for one in lines] == [
        ("/openapi.json", 200),
        ("/nowhere", 404),
        ("/login", 200),
    ]


def test_an_invalid_trace_id_is_replaced(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")

    with traced_client() as client:
        client.post("/login", headers={"x-client-trace-id": "not valid {}"})

    access = [json.loads(line) for line in stdout_lines(capsys) if '"request"' in line][-1]
    assert len(access["trace_id"]) == 32
