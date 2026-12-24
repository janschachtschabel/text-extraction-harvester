"""What an update has brought, in a line: its figures, or why it has failed."""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Final, cast

from harvester.accounts.service import Language
from harvester.llm.errors import AskReason
from harvester.ui.i18n import CATALOGUES, format_number, translate
from harvester.ui.proposal_words import ask_error_text
from harvester.ui.templating import error_text
from harvester.updates.service import OPEN, UpdateView

# The figures that a report names, in this order; texts `figure.<name>`, and where their pages are
# listed below the address of the source. The numbers of ``failed``, ``gone`` and ``undecided``
# are those of the update, while the lists show how it is now.
_PLACES: Final[dict[str, str]] = {
    "new": "/results?update={id}&status=new#records",
    "changed": "/results?update={id}&status=changed#records",
    "gone": "?show=gone#pages",
    "failed": "?show=failed#pages",
    "undecided": "?show=news#pages",
}


@dataclass(frozen=True)
class Part:
    """A figure of a report, such as "3 new"."""

    name: str
    number: int
    text: str
    link: str


@dataclass(frozen=True)
class Report:
    update: UpdateView
    parts: Sequence[Part]
    trouble: str  # what went wrong, if it has failed
    advice: str
    ai: str  # why the language model has not finished
    hits: str  # why it has not judged all new hits, which are still open

    @property
    def is_open(self) -> bool:
        return self.update.state in OPEN


def report_of(language: Language, view: UpdateView) -> Report:
    base = f"/sources/{view.source_id}"
    numbers = asdict(view.figures)
    parts = [
        Part(name, numbers[name], text, base + _PLACES[name].format(id=view.id))
        for name, text in figure_texts(language, numbers).items()
    ]
    has_failed = view.state == "failed"
    code = view.error_code or "unknown"
    return Report(
        view,
        parts,
        error_text(language, code, "what") if has_failed else "",
        error_text(language, code, "do") if has_failed else "",
        _ai_text(language, view.ai_note),
        hits_text(language, view.hits_note),
    )


def figure_texts(language: Language, numbers: Mapping[str, int]) -> dict[str, str]:
    """Those that are not 0, by their names in `Figures`."""
    return {
        name: translate(language, f"figure.{name}", count=format_number(language, numbers[name]))
        for name in _PLACES
        if numbers[name]
    }


def hits_text(language: Language, note: str | None) -> str:
    if note is None:
        return ""
    if note in ("cap", "no_answer", "cancelled"):  # the next update goes on by itself
        return translate(language, f"hits_note.{note}")
    return ask_error_text(language, cast(AskReason, note))


def _ai_text(language: Language, note: str | None) -> str:
    if note is None:
        return ""
    key = f"llm_pause.{note}"
    return translate(language, key if key in CATALOGUES[language] else "llm_pause.other")
