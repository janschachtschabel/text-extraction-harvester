"""Inputs for the value of a field, by its type: for a fixed value of a source and for a
correction. What a user enters goes through the same rules in both places."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from harvester.accounts.service import Language
from harvester.metadata.definition import FieldDef
from harvester.metadata.errors import ValueProblem
from harvester.metadata.values import normalize, number_text
from harvester.metadata.vocabulary import Matcher, Vocabulary
from harvester.records.service import value_problem
from harvester.ui.forms import Form, whole_number
from harvester.ui.i18n import translate

_MOST_BOXES: Final = 12  # entries of a list that are all shown; of more one types the beginning
_MOST_OBJECTS: Final = 50
_HTML_TYPES: Final = {
    **{"number": "number", "integer": "number", "date": "date", "time": "time", "url": "url"},
}


@dataclass(frozen=True)
class Choice:
    value: str
    text: str
    chosen: bool = False


@dataclass(frozen=True)
class ValueInput:
    """The parts of an ``object`` have names below its own, as `raw_of` reads them."""

    kind: Literal["boxes", "menu", "line", "words", "lines", "object"]
    name: str
    label: str
    value: str = ""
    html_type: str = "text"
    hint: str = ""
    choices: Sequence[Choice] = ()
    menus: Sequence[str] = ("",)  # the value of each menu or line of ``words``
    items: Sequence[Sequence["ValueInput"]] = ()  # the parts, for each object


def input_for(
    field: FieldDef,
    name: str,
    raw: Any,
    vocabularies: Mapping[str, Vocabulary],
    language: Language,
) -> ValueInput:
    """``raw``: a value of the field, or what `raw_of` has read of a form that is shown again."""
    label = field.label.get(language)
    several = raw if isinstance(raw, list) else [] if raw in (None, "") else [raw]
    if field.type == "object":
        shown = [*several, {}] if field.multiple else several or [{}]
        items = [
            [
                input_for(
                    part, f"{name}/{number}/{part.key}", one.get(part.key), vocabularies, language
                )
                for part in field.fields
            ]
            for number, one in enumerate(shown[:_MOST_OBJECTS])
            if isinstance(one, dict)
        ]
        return ValueInput("object", name, label, items=items)
    vocabulary = vocabularies.get(field.vocabulary or "")
    if field.type == "boolean" or (vocabulary and vocabulary.closed):
        if vocabulary and vocabulary.closed:
            entries = [
                (one.value, one.label.get(language) or one.value) for one in vocabulary.entries
            ]
        else:
            entries = [(key, translate(language, f"yes_no.{key}")) for key in ("true", "false")]
        texts = [str(one).lower() if isinstance(one, bool) else str(one) for one in several]
        choices = [Choice(value, text, value in texts) for value, text in entries]
        if vocabulary and len(entries) > _MOST_BOXES:
            return _words(field, name, vocabulary, texts, language)
        if not field.multiple:
            return ValueInput("menu", name, label, choices=choices, menus=texts[:1] or [""])
        return ValueInput("boxes", name, label, choices=choices)
    if field.multiple:
        hint = translate(language, "value_input.lines")
        text = "\n".join(map(_plain, several))
        return ValueInput("lines", name, label, text, hint=hint)
    text = _plain(several[0]) if several else ""
    if field.type == "long_text":
        return ValueInput("lines", name, label, text)
    hint = translate(language, "value_input.datetime") if field.type == "datetime" else ""
    known = vocabulary.entries if vocabulary else ()
    words = [one.label.get(language) or one.value for one in known]
    return ValueInput(
        *("line", name, label, text, _HTML_TYPES.get(field.type, "text"), hint),
        choices=[Choice(one, one) for one in words],
    )


def _words(
    field: FieldDef, name: str, vocabulary: Vocabulary, texts: Sequence[str], language: Language
) -> ValueInput:
    """Lines to type in, with the entries of a long list as suggestions. What is typed is found by
    `Matcher`, as everywhere, so an entry whose label belongs to another one, too, has its value
    there."""
    matcher = Matcher(vocabulary)
    shown = {}
    for one in vocabulary.entries:
        text = one.label.get(language)
        shown[one.value] = text if text and matcher.match(text) is one else one.value
    lines = [shown.get(one, one) for one in texts]
    return ValueInput(
        "words",
        name,
        field.label.get(language),
        hint=translate(language, "value_input.words" if field.multiple else "value_input.word"),
        choices=[Choice(one, one) for one in shown.values()],
        menus=[*lines, ""] if field.multiple else lines[:1] or [""],
    )


def _plain(value: Any) -> str:
    return number_text(value) if isinstance(value, float) else str(value)


def raw_of(field: FieldDef, form: Form, name: str) -> Any:
    """What a form has for the field, in the form that `normalize` takes; None: nothing."""
    if field.type == "object":
        found = []
        for number in range(min(whole_number(form[f"{name}/n"]) or 0, _MOST_OBJECTS)):
            parts = {
                one.key: raw_of(one, form, f"{name}/{number}/{one.key}") for one in field.fields
            }
            if one := {key: value for key, value in parts.items() if value is not None}:
                found.append(one)
        return (found if field.multiple else found[0]) if found else None
    if field.multiple:
        # A list, so that a "|" in a line separates nothing.
        lines = [line.strip() for text in form.all(name) for line in text.splitlines()]
        return [line for line in lines if line] or None
    return form[name].strip() or None


def checked(
    language: Language, field: FieldDef, raw: Any, matchers: Mapping[str, Matcher]
) -> tuple[Any, str | None]:
    """The value as it is stored, and what is wrong with it."""
    found = normalize(field, raw, matchers)
    if found.note is None:
        return found.value, None
    return None, problem_text(language, field, value_problem(field, raw), found.note)


def problem_text(language: Language, field: FieldDef, problem: ValueProblem, left: str) -> str:
    kind = f"invalid_{field.type}" if problem == "invalid" else problem
    return translate(language, f"value_problem.{kind}", left=left, most=field.max_length or "")
