"""What the pages of sets and vocabularies share: their names, and what is wrong in words."""

import hashlib
import json
from collections.abc import Iterable, Iterator, Sequence
from typing import Any, Final
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.metadata.errors import DefinitionError, InUseError, MetadataFileError
from harvester.metadata.errors import Problem as Mistake
from harvester.metadata.service import TEMPLATES, MetadataService
from harvester.metadata.vocabulary import Entry, fold
from harvester.ui.forms import Problem
from harvester.ui.i18n import CATALOGUES, translate, translate_count
from harvester.ui.session import language_of
from harvester.ui.templating import render

_MOST_SHOWN: Final = 5  # mistakes, or names
# Parts of a path that say nothing to a reader.
_SILENT: Final = frozenset({"definition", "de", "en"})


class OtherwiseChangedError(Exception):
    """Somebody else has changed what a form is about since it was opened."""


def metadata_of(request: Request) -> MetadataService:
    service: MetadataService = request.app.state.metadata
    return service


def mark(*values: object) -> str:
    """Another one whenever one of the values is. A form carries it, so that saving notices what
    somebody else has changed since the form was opened."""
    text = json.dumps(values, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def set_name(language: Language, name: str) -> str:
    """The templates have German names in the database, and here one in each language."""
    for key in TEMPLATES:
        if name == translate("de", f"set_template.{key}.name"):
            return translate(language, f"set_template.{key}.name")
    return name


def some_names(language: Language, names: Sequence[str], most: int = _MOST_SHOWN) -> str:
    """The first ones, and how many more there are."""
    shown = ", ".join(set_name(language, one) for one in names[:most])
    more = len(names) - most
    if more <= 0:
        return shown
    return " ".join((shown, translate_count(language, "sets.more_names", more)))


def value_and_uri(entry: Entry) -> dict[str, str]:
    """For their two inputs: a value that is the URI is not there twice."""
    is_same = entry.address == entry.value
    return {"value": "" if is_same else entry.value, "uri": entry.address}


def same_uri(language: Language, entries: Sequence[Entry]) -> str:
    """A hint if entries have the same URI, with their names; else empty."""
    found: dict[str, list[str]] = {}
    for one in entries:
        if one.address:
            found.setdefault(fold(one.address), []).append(one.label.get(language))
    names = [name for some in found.values() if len(some) > 1 for name in some]
    if not names:
        return ""
    return translate(language, "lists.same_uri", names=some_names(language, names))


def _places(language: Language, path: str) -> Iterator[str]:
    """``fields.3.vocabulary`` as "field 4" and "list"."""
    parts = path.split(".")
    texts = CATALOGUES[language]
    for name, after in zip(parts, [*parts[1:], ""], strict=True):
        numbered = f"problem_place.{name}.number"
        if after.isdecimal() and numbered in texts:
            yield translate(language, numbered, number=int(after) + 1)
        elif name and name not in _SILENT and not name.isdecimal():
            yield texts.get(f"problem_place.{name}", name[:50])


def sentences(language: Language, mistakes: Iterable[Mistake]) -> str:
    """The first mistakes, each with its place."""
    mistakes = list(mistakes)
    lines = []
    for one in mistakes[:_MOST_SHOWN]:
        place = ", ".join(_places(language, one.path)) or translate(language, "problem_place.whole")
        lines.append(f"{place}: {translate(language, f'definition_problem.{one.code}')}")
    if len(mistakes) > _MOST_SHOWN:
        lines.append(translate(language, "definition_problem.more"))
    return " ".join(lines)


def file_problem(
    request: Request, error: MetadataFileError | DefinitionError, field: str = "file"
) -> Problem:
    language = language_of(request)
    if isinstance(error, MetadataFileError):
        return Problem(422, translate(language, f"metadata_file.{error.code}"), field)
    text = sentences(language, error.problems)
    if not error.problems[0].path.startswith("lines."):  # of a text there is no file to look at
        text = f"{text} {translate(language, 'metadata_file.compare')}"
    return Problem(422, text, field)


def in_use(request: Request, error: InUseError, key: str) -> Problem:
    language = language_of(request)
    return Problem(409, translate(language, key, names=some_names(language, error.names)))


def ask(request: Request, *, changed: bool, consequence: str, **question: Any) -> Response:
    """The question before something is removed. ``changed``: the user has said yes already, but
    to something else than what is there now."""
    if changed:
        word = translate(language_of(request), "confirm.changed")
        consequence = f"{word} {consequence}"
    status = 409 if changed else 200
    return render(request, "confirm.html", status_code=status, consequence=consequence, **question)


def json_file(content: bytes, name: str) -> Response:
    """A download that is called ``name``."""
    name = quote(f"{name.replace('/', '-')}.json", safe="")
    headers = {"content-disposition": f"attachment; filename*=UTF-8''{name}"}
    return Response(content, media_type="application/json", headers=headers)
