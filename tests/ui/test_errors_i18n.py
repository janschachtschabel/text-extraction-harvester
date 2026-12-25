"""Every error has a sentence for what happened and one for what to do, in both languages."""

from collections.abc import Iterator
from typing import Any, get_args

import pytest

from fakes import contract
from harvester.accounts.service import Language
from harvester.exports.service import ExportProblem
from harvester.jobs.kinds import JobKind
from harvester.jobs.views import JobState
from harvester.llm.errors import AskReason
from harvester.metadata import definition, schema_files
from harvester.metadata import errors as metadata_errors
from harvester.proposals.errors import ProposalProblem, ProposalState
from harvester.proposals.kinds import Kind, LineNote
from harvester.queue import ledger, store
from harvester.queue.store import TASK_STATES, WaitReason
from harvester.records.service import PAGE_FIELDS, SAME_TEXT
from harvester.sources import discovery, site
from harvester.sources import errors as source_errors
from harvester.sources.search import Period
from harvester.ui.i18n import CATALOGUES, LANGUAGES
from harvester.ui.proposal_words import (
    ask_error_text,
    done_text,
    note_text,
    problem_text,
    state_text,
)
from harvester.ui.routes_results import VALUE_ORIGINS
from harvester.ui.routes_sources import _FIELDS, _LANGUAGES
from harvester.ui.source_page import Stage
from harvester.ui.templating import error_text, license_place
from harvester.workers.client import PageError
from harvester.workers.errors import InputProblem, WorkerErrorKind, WorkerProblem

CODES = contract.SPEC["components"]["schemas"]["ErrorCode"]["enum"]
OWN_CODES = {one.code for one in vars(ledger).values() if isinstance(one, PageError)} | {
    store.INVALID_URL,
    store.PAGE_GONE,
    "target_busy",
    "target_failed",
    SAME_TEXT,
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
    for state in get_args(JobState.__value__):
        assert f"job_state.{state}" in texts
    for job_kind in get_args(JobKind.__value__):
        assert {f"job_kind.{job_kind}", f"jobs.stop_text.{job_kind}"} <= texts.keys()


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_word_of_the_sources_has_a_text(language: Language) -> None:
    texts = CATALOGUES[language]
    keys = {f"source_input.{one}" for one in get_args(source_errors.InputProblem.__value__)}
    keys |= {f"file_error.{one}" for one in get_args(source_errors.FileProblem.__value__)}
    keys |= {f"export_error.{one}" for one in get_args(ExportProblem.__value__)}
    keys |= {f"wait.{one}" for one in get_args(get_args(discovery.DiscoveryWait.__value__)[1])}
    keys |= {f"source_state.{one}" for one in get_args(Stage.__value__)}
    keys |= {f"search_period.{one}" for one in get_args(Period.__value__)}
    keys |= {f"search_language.{one}" for one in _LANGUAGES}
    keys |= {f"page_field.{one}" for one in PAGE_FIELDS}
    places = contract.SPEC["components"]["schemas"]["License"]["properties"]["source"]["enum"]
    keys |= {f"license_place.{one.replace('-', '_')}" for one in places}
    # These two have a place of their own.
    notes = site._WARNINGS | {discovery.PAGE_LIMIT, "sitemap_unread", "overview_unread"}
    notes |= {site.PAGE_UNREAD, discovery.FEW_FOUND}
    notes |= {discovery.TERM_FAILED, discovery.ENGINES_FAILED, discovery.MORE_HITS}
    keys |= {f"search_note.{one}" for one in notes - {"max_pages_reached", "limits_lowered"}}
    assert keys - texts.keys() == set()
    assert set(get_args(source_errors.InputProblem.__value__)) == _FIELDS.keys()


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_word_of_the_metadata_has_a_text(language: Language) -> None:
    words = {
        "definition_problem": metadata_errors.ProblemCode,
        "metadata_input": metadata_errors.InputProblem,
        "metadata_file": metadata_errors.FileProblem,
        "field_type": definition.FieldType,
        "schema_left": schema_files.LeftKind,
        "origin": definition.Origin,
        "page_source": definition.PageSource,
    }
    keys = {f"{group}.{one}" for group, names in words.items() for one in get_args(names.__value__)}
    keys |= {f"origin_badge.{one}" for one in VALUE_ORIGINS}
    types = set(get_args(definition.FieldType.__value__)) - {"text", "long_text", "vocabulary"}
    keys |= {f"value_problem.invalid_{one}" for one in types}
    keys |= {f"value_problem.{one}" for one in get_args(metadata_errors.ValueProblem.__value__)[:3]}
    assert keys - CATALOGUES[language].keys() == set()


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_word_of_the_proposals_has_a_text(language: Language) -> None:
    def leaves(alias: Any) -> Iterator[Any]:
        for one in get_args(getattr(alias, "__value__", alias)):
            yield from [one] if isinstance(one, str) else leaves(one)

    texts = [ask_error_text(language, one) for one in leaves(AskReason)]
    assert len(texts) == 16
    texts.append(ask_error_text(language, "internal_error"))
    texts += [problem_text(language, one) for one in leaves(ProposalProblem)]
    texts += [note_text(language, one) for one in leaves(LineNote)]
    figures = {"selected": 12345, "left": 2, "open": 3, "kept": 1}
    texts += [done_text(language, one, figures) for one in (*leaves(Kind), "already")]
    assert all(text.endswith(".") and "{" not in text and "_" not in text for text in texts)
    assert all(" " in text for text in texts)  # so none is a key
    states = [state_text(language, one) for one in leaves(ProposalState)]
    assert not any(text.startswith("proposal_state") for text in states)
    number = {"de": "12.345", "en": "12,345"}[language]
    selection = done_text(language, "selection", figures)
    assert number in selection
    assert "1 " in selection.split(". ")[1]


def test_a_code_of_a_newer_worker() -> None:
    assert error_text("de", "brand_new", "what") == CATALOGUES["de"]["error.unknown.what"]
    assert error_text("en", "back", "what") == CATALOGUES["en"]["error.unknown.what"]
    assert error_text("en", "timeout", "do") == CATALOGUES["en"]["error.timeout.do"]
    assert license_place("en", "json-ld") == CATALOGUES["en"]["license_place.json_ld"]
    assert license_place("en", "brand-new") == "brand-new"


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_error_of_a_preview_has_a_text(language: Language) -> None:
    for code in ("worker", "no_picture", "file_missing", "internal_error"):
        assert CATALOGUES[language][f"preview_error.{code}"].endswith(".")
