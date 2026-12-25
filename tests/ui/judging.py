"""The language model that suggests a selection, for the tests of the pages."""

import asyncio
import contextlib
import re
import threading
import time
from collections.abc import Iterator
from typing import Any, cast

from fastapi import FastAPI
from starlette.testclient import TestClient

from fakes.llm import FakeLlm
from harvester.llm.profiles import ProfileData
from harvester.proposals.kinds import Selection
from harvester.selection.service import SelectionService
from selection.setting import NoWorkers
from speed import WAIT


def connect(app: FastAPI, llm: FakeLlm, **changes: Any) -> int:
    """A profile that the chat and the selection use."""
    data = ProfileData("Luna", base_url=llm.url, **changes)
    profile_id: int = app.state.llm_profiles.create(data, llm.key).id
    return profile_id


def _service(app: FastAPI) -> SelectionService:
    """Without workers, so that no page is read."""
    service: SelectionService = app.state.judgements
    service._reader._dispatcher = cast(Any, NoWorkers())
    return service


@contextlib.contextmanager
def judging(app: FastAPI) -> Iterator[None]:
    """The judgements at work, in a loop of their own."""
    service = _service(app)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    loop.call_soon_threadsafe(service.start)
    try:
        yield
    finally:
        asyncio.run_coroutine_threadsafe(service.stop(), loop).result(WAIT)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(WAIT)
        loop.close()


def finish(app: FastAPI, source_id: int) -> None:
    """What the task in the background does with the judgement that is open."""
    service = _service(app)
    until = time.monotonic() + WAIT
    with judging(app):
        while (one := service.latest(source_id)) is None or one.finished_at is None:
            assert time.monotonic() < until
            time.sleep(0.01)


def suggest(app: FastAPI, client: TestClient, source_id: int, **form: str) -> str:
    """From the button to the page with what came of it."""
    answer = client.post(f"/sources/{source_id}/suggest", data=form)
    assert (answer.status_code, answer.headers["location"]) == (
        *(303, f"/sources/{source_id}#suggestion"),
    )
    finish(app, source_id)
    return client.get(f"/sources/{source_id}").text


def card_id(page: str) -> int:
    """The number of the proposal on the page."""
    found = re.search(r'<div class="live" id="proposal-(\d+)"', page)
    assert found, "no card"
    return int(found[1])


def selection_of(app: FastAPI, proposal_id: int, user_id: int = 1) -> Selection:
    payload = app.state.proposals.get(proposal_id, user_id).payload
    assert isinstance(payload, Selection)
    return payload


def line_of(app: FastAPI, proposal_id: int, node: str, origin: str = "") -> Any:
    lines = selection_of(app, proposal_id).lines
    return next(one for one in lines if (one.node, one.origin) == (node, origin))
