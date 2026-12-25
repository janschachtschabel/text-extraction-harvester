"""What the pages say about proposals, and about questions that the language model has not
answered."""

from collections.abc import Mapping, Sequence
from typing import Final, Literal
from urllib.parse import unquote

from harvester.accounts.service import Language
from harvester.llm.errors import AskReason
from harvester.proposals.errors import ProposalProblem, ProposalState
from harvester.proposals.kinds import LineNote
from harvester.sources.origins import KNOWN, LISTS, kind_of
from harvester.sources.service import PageView
from harvester.sources.urls import words_of
from harvester.ui.i18n import format_number, translate, translate_count

_MOST_NAMES: Final = 10
_MAX_SAMPLE: Final = 60


def origin_text(language: Language, origin: str) -> str:
    """What kind of pages were found there, in words: ``wordpress:posts``, ``link``, or a key of
    `origins`."""
    if origin == LISTS:
        return translate(language, "origin_kind.lists")
    kind = kind_of(origin)
    if not kind.startswith("~"):
        source, _, name = kind.partition(":")
        return translate(language, f"origin.{source}", name=name)
    first, _, name = kind[1:].partition("/")
    if first in ("category", "tag") and name:
        return translate(language, f"origin_kind.{first}_of", name=_kind_text(language, name))
    return _kind_text(language, name or first)


def _kind_text(language: Language, name: str) -> str:
    if name in KNOWN:
        return translate(language, f"origin_kind.{name}")
    return " ".join(word[:1].upper() + word[1:] for word in readable(name).split("-"))


def technical_names(language: Language, origins: Sequence[str]) -> str:
    """The same as the website has it: files and interfaces."""
    names = []
    for origin in origins:
        source, _, name = origin.partition(":")
        if source == "sitemap":
            names.append(name)
        elif source in ("wordpress", "drupal"):
            names.append(translate(language, f"origin.{source}", name=name))
    more = " …" if len(names) > _MOST_NAMES else ""
    return ", ".join(names[:_MOST_NAMES]) + more


def short_samples(samples: Sequence[str]) -> list[str]:
    return [one if len(one) <= _MAX_SAMPLE else f"{one[:_MAX_SAMPLE]}…" for one in samples]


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
