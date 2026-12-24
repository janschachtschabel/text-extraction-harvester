"""Every error has a sentence for what happened and one for what to do, in both languages."""

from typing import get_args

import pytest

from fakes import contract
from harvester.accounts.service import Language
from harvester.queue import ledger, store
from harvester.queue.store import TASK_STATES, RunState, WaitReason
from harvester.ui.i18n import CATALOGUES, LANGUAGES
from harvester.ui.templating import error_text
from harvester.workers.client import PageError
from harvester.workers.errors import InputProblem, WorkerErrorKind, WorkerProblem

CODES = contract.SPEC["components"]["schemas"]["ErrorCode"]["enum"]
OWN_CODES = {one.code for one in vars(ledger).values() if isinstance(one, PageError)} | {
    store.INVALID_URL
}


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_error_code_has_both_texts(language: Language) -> None:
    assert len(CODES) > 25
    assert {"internal_error", "unreadable_answer", "invalid_url"} <= OWN_CODES
    for code in [*CODES, *OWN_CODES, "unknown"]:
        for part in ("what", "do"):
            text = CATALOGUES[language][f"error.{code}.{part}"]
            assert text.endswith("."), code
            assert code not in text


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_word_of_the_application_has_a_text(language: Language) -> None:
    texts = CATALOGUES[language]
    # The first argument of `WorkerProblem` is `WorkerErrorKind`.
    for kind in (*get_args(WorkerErrorKind.__value__), *get_args(WorkerProblem.__value__)[1:]):
        assert {f"worker_problem.{kind}.what", f"worker_problem.{kind}.do"} <= texts.keys()
    for problem in get_args(InputProblem.__value__):
        assert f"worker_input.{problem}" in texts
    for reason in get_args(WaitReason.__value__):
        assert f"wait.{reason}" in texts
    for state in TASK_STATES:
        assert {f"task_state.{state}", f"queue.count.{state}"} <= texts.keys()
    for state in get_args(RunState.__value__):
        assert f"run_state.{state}" in texts


def test_a_code_of_a_newer_worker() -> None:
    assert error_text("de", "brand_new", "what") == CATALOGUES["de"]["error.unknown.what"]
    assert error_text("en", "back", "what") == CATALOGUES["en"]["error.unknown.what"]
    assert error_text("en", "timeout", "do") == CATALOGUES["en"]["error.timeout.do"]
