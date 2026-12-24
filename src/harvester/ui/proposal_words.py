"""What the pages say about proposals, and about questions that the language model has not
answered."""

from collections.abc import Mapping
from typing import Literal
from urllib.parse import unquote

from harvester.accounts.service import Language
from harvester.llm.errors import AskReason
from harvester.proposals.errors import ProposalProblem, ProposalState
from harvester.proposals.kinds import LineNote
from harvester.sources.service import PageView
from harvester.sources.urls import words_of
from harvester.ui.i18n import format_number, translate, translate_count


def origin_text(language: Language, origin: str) -> str:
    """Where pages were found, in words: ``wordpress:posts``, ``sitemap:news.xml``, ``link``."""
    kind, _, name = origin.partition(":")
    return translate(language, f"origin.{kind}", name=name)


def readable(key: str) -> str:
    """A folder of the tree as a person writes it."""
    text = unquote(key).rstrip("/")
    return text if text.isprintable() else key


def title_of(page: PageView) -> str:
    return page.title or words_of(page.url)


def ask_error_text(language: Language, reason: AskReason | Literal["internal_error"]) -> str:
    """What has happened, and what a user or an admin can do about it."""
    return " ".join(translate(language, f"ask_error.{reason}.{one}") for one in ("what", "do"))


def state_text(language: Language, state: ProposalState) -> str:
    return translate(language, f"proposal_state.{state}")


def problem_text(language: Language, problem: ProposalProblem) -> str:
    return translate(language, f"proposal_problem.{problem}")


def note_text(language: Language, note: LineNote) -> str:
    return translate(language, f"proposal_note.{note}")


def done_text(language: Language, words: str, figures: Mapping[str, int]) -> str:
    """``words`` and ``figures`` as in `Outcome`."""
    numbers = {name: format_number(language, number) for name, number in figures.items()}
    text = translate(language, f"proposal_done.{words}", **numbers)
    if words == "selection" and (kept := figures.get("kept")):
        text += " " + translate_count(language, "proposal_done.kept", kept)
    return text
