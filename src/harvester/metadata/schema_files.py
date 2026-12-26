"""Sets from the schema files of the metadata agent and its schemata editor.

Such a file is the schema of one type of content, or ``core.json`` with the fields of all of them.
The editor exports a ZIP file with several contexts, each with several versions. What the templates
of this app do with such schemas (`schema_words`) is done here, too; everything else stays as the
file says. `Imported.left` tells what a set of this app cannot hold.

All of it is what somebody has uploaded: nothing is written to the disk, nothing is run and no
address in it is asked for.
"""

import re
import zipfile
import zlib
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from io import BytesIO
from lzma import LZMAError
from pathlib import PurePosixPath
from typing import Any, Final, Literal

from harvester.metadata.definition import (
    KEY,
    MAX_ALL_FIELDS,
    MAX_EXAMPLES,
    MAX_EXTENSIONS,
    MAX_FIELDS,
    MAX_INSTRUCTION,
    MAX_LABEL,
    MAX_LEVELS,
    MAX_PATTERN,
    ORIGINS,
    Extension,
    FieldDef,
    Group,
    Instruction,
    Label,
    SetDefinition,
    make_key,
    parse_definition,
)
from harvester.metadata.errors import DefinitionError, MetadataFileError, Problem
from harvester.metadata.patterns import is_pattern
from harvester.metadata.schema_words import (
    DURATION,
    KLDB,
    LONG,
    PAGE_SOURCES,
    PARTIAL,
    PARTIAL_DATE,
    QUOTE,
    TYPES,
    WITHOUT_LLM,
    readable,
)
from harvester.metadata.skos import entry, label_of, words
from harvester.metadata.vocabulary import (
    MAX_ENTRIES,
    Entry,
    Vocabulary,
    fold,
    parse_vocabulary,
)

MAX_ARCHIVE: Final = 20_000_000  # bytes of all files that are sent; the editor does not compress
MAX_ONE: Final = 5_000_000  # bytes of one schema
# Small files can hold a lot: 5 MB have room for millions of objects, each of which takes 64 bytes
# and more. The largest version of the editor has 2.3 MB and 48,000 values.
MAX_VALUES: Final = 1_000_000  # in all files that are read for one set
_MAX_UNPACKED: Final = 10_000_000  # bytes that are read of one ZIP file: the lists and one version
_MAX_FILES: Final = 2000  # in a ZIP file
_MAX_RAW_FIELDS: Final = 2 * MAX_ALL_FIELDS  # in the files: a set has those of all types once
MAX_CHOICES: Final = 100  # versions of all contexts
_MAX_ALL_ENTRIES: Final = 30_000  # of all lists of one import; the largest version has 2,600
_REGISTRY: Final = "context-registry.json"
_MANIFEST: Final = "manifest.json"
_NUMBERS: Final = ("min", "max", "minimum", "maximum", "minLength")
_ADDRESS: Final = re.compile(r"\^\(?https\?://")
_ENDING: Final = re.compile(r"\\\.\(")  # of an address: \.(jpg|png)
# A pattern says no more than these types.
_SAY_ENOUGH: Final = ("vocabulary", "date", "datetime", "time", "number", "integer")
# Other programs need these; they change no value here.
_TECHNICAL: Final = ("path", "uri", "index", "normalization", "repo_field", "ask_user")

type _Json = Mapping[str, Any]
# What a set cannot hold, as in the texts `schema_left.<kind>`.
type LeftKind = Literal[
    "numbers",  # the smallest or largest value, the shortest text
    "pattern",
    "default",
    "examples",
    "as_text",  # a kind of value that this app does not know
    "empty_list",
    "levels",  # of a list, and its headings
    "twice",  # entries of a list
    "repeated",  # a field of an extension that the set itself has, but not in the same way
    "no_group",  # the field names a group that the file does not have
    "renamed",  # a key with other signs than ours have
    "by_hand",  # the extensions, since a page can have several types
    "no_file",  # a type of content whose fields are in a file that is not there
    "switched_off",  # files of the ZIP file
    "technical",
]


@dataclass(frozen=True)
class Imported:
    """A set that is not stored yet. ``left``: the names of the fields or files, by the kind of
    what is not in it; ``technical`` has none."""

    name: str
    description: str
    definition: SetDefinition
    vocabularies: Sequence[Vocabulary]
    left: Mapping[LeftKind, Sequence[Label]]


@dataclass(frozen=True)
class Choice:
    """One version of a context in a ZIP file."""

    key: str  # its folder
    name: str  # of the context
    version: str
    files: Sequence[str]
    switched_off: Sequence[str]
    is_default: bool


# Files


def how_many(content: bytes) -> int:
    """At least as many as there are values in this JSON, known before any of them is made."""
    return 1 + sum(content.count(sign) for sign in (b"{", b"[", b","))


def _too_many(path: str) -> DefinitionError:
    return DefinitionError([Problem(path, "too_many")])


class Archive:
    """The schemas in a ZIP file. Only what is asked for is unpacked, up to a limit."""

    def __init__(self, content: bytes, read: Callable[[bytes], object]) -> None:
        self._read, self._left, self._values = read, _MAX_UNPACKED, MAX_VALUES
        # Each file has this mark in the directory, of which the library makes objects at once.
        if content.count(b"PK\1\2") > _MAX_FILES:
            raise MetadataFileError("zip_too_large")
        try:
            self._zip = zipfile.ZipFile(BytesIO(content))
        except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError, OverflowError):
            raise MetadataFileError("unreadable") from None
        # Old programs for Windows write backslashes.
        named = [(one.filename.replace("\\", "/"), one) for one in self._zip.infolist()]
        self._files = {
            name: one for name, one in named if name.endswith(".json") and _is_plain(name)
        }
        self.choices = self._choices()
        if not self.choices:
            raise MetadataFileError("no_schemas")

    def schemas(self, choice: Choice) -> dict[str, _Json]:
        if len(choice.files) > MAX_EXTENSIONS + 1:
            raise _too_many("extensions")
        folder = PurePosixPath(choice.key)
        return schemas_of([(name, self._json(str(folder / name))) for name in choice.files])

    def _json(self, name: str) -> object:
        try:
            with self._zip.open(self._files[name]) as file:
                most = min(MAX_ONE, self._left)
                content = file.read(most + 1)
        except (
            *(zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError),
            *(RuntimeError, NotImplementedError),  # with a password, or packed in a rare way
            *(LZMAError, MemoryError),
        ):
            raise MetadataFileError("unreadable") from None
        if len(content) > most:
            raise MetadataFileError("zip_too_large")
        self._left -= len(content)
        self._values -= how_many(content)
        if self._values < 0:
            raise MetadataFileError("zip_too_large")
        return self._read(content)

    def _choices(self) -> list[Choice]:
        """The default one first, then the others of its context, each with the newest first."""
        registries = [name for name in self._files if PurePosixPath(name).name == _REGISTRY]
        registry: _Json = {}
        root = PurePosixPath()
        if registries:
            first = min(registries, key=lambda one: one.count("/"))
            root = PurePosixPath(first).parent
            registry = _dict(self._json(first))
        listed = {
            str(root / _text(_dict(one).get("path") or key)): (key, _dict(one))
            for key, one in _dict(registry.get("contexts")).items()
        }
        manifests = [name for name in self._files if PurePosixPath(name).name == _MANIFEST]
        found: list[tuple[tuple[Any, ...], Choice]] = []
        for number, name in enumerate(manifests[:MAX_CHOICES]):
            folder = PurePosixPath(name).parent
            manifest = _dict(self._json(name))
            key, context = listed.get(str(folder), (folder.name, {}))
            title = _text(manifest.get("name")) or _text(context.get("name")) or key or "ZIP"
            is_first = not registry or key == registry.get("defaultContext")
            for version, one in _dict(manifest.get("versions")).items():
                there = [
                    [
                        file
                        for file in dict.fromkeys(_texts(_dict(one).get(kind)))
                        if self._has(folder, version, file)
                    ]
                    for kind in ("schemas", "deactivated")
                ]
                if there[0]:
                    default = context.get("defaultVersion")
                    is_default = (
                        version == default if default else bool(_dict(one).get("isDefault"))
                    )
                    order = (not is_first, number, not is_default, _newest_first(version))
                    where = str(folder / f"v{version}")
                    choice = Choice(
                        where, title, version, there[0], there[1], is_default and is_first
                    )
                    found.append((order, choice))
        if not found:
            found = self._folders()
        found.sort(key=lambda one: one[0])
        return [choice for _, choice in found[:MAX_CHOICES]]

    def _has(self, folder: PurePosixPath, version: str, name: str) -> bool:
        return "/" not in name and str(folder / f"v{version}" / name) in self._files

    def _folders(self) -> list[tuple[tuple[Any, ...], Choice]]:
        """A ZIP file that somebody has made of one or more folders with schemas."""
        folders: dict[PurePosixPath, list[str]] = {}
        for name in self._files:
            path = PurePosixPath(name)
            if path.name not in (_REGISTRY, _MANIFEST):
                folders.setdefault(path.parent, []).append(path.name)
        return [
            (
                (_newest_first(path.name),),
                Choice(str(path), path.name or "ZIP", "", names, (), False),
            )
            for path, names in folders.items()
        ]


def _is_plain(name: str) -> bool:
    """Whether the name of a file stays in its folder. Nothing is written, but what looks like an
    attack is not read either, nor what a Mac or an editor adds for itself."""
    parts = PurePosixPath(name).parts
    is_hidden = any(one.startswith(".") or one == "__MACOSX" for one in parts)
    return not is_hidden and not name.startswith("/") and ":" not in name


def _newest_first(version: str) -> list[int]:
    return [-int(one[:9]) for one in re.findall(r"[0-9]+", version)] or [1]


def is_schema(data: object) -> bool:
    return isinstance(data, dict) and isinstance(data.get("fields"), list) and "format" not in data


def schemas_of(files: Iterable[tuple[str, object]]) -> dict[str, _Json]:
    """The schemas by the names of their files without the ending. `MetadataFileError` if one is
    something else; the two lists of versions may lie beside them."""
    found: dict[str, _Json] = {}
    for name, data in files:
        path = PurePosixPath(name.replace("\\", "/"))
        if path.name in (_REGISTRY, _MANIFEST):
            continue
        if not is_schema(data):
            raise MetadataFileError("unknown_format")
        assert isinstance(data, dict)  # noqa: S101 - for the type checker
        # "core (1)": the browser has numbered a second download.
        stem = re.sub(r" ?\([0-9]+\)$", "", path.stem)
        if stem in found:
            raise MetadataFileError("same_name")
        found[stem] = data
    if not found:
        raise MetadataFileError("no_schemas")
    return found


# What is in a file, which may be anything


def _dict(value: Any) -> _Json:
    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> list[_Json]:
    return [one for one in value if isinstance(one, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _texts(value: Any) -> list[str]:
    return [one for one in value if isinstance(one, str)] if isinstance(value, list) else []


def _label(item: _Json, else_: str) -> Label:
    known = label_of(item.get("label")) or {"de": else_[:MAX_LABEL]}
    return Label(**{one: " ".join(text.split()) for one, text in known.items()})


# The set


def convert(schemas: Mapping[str, _Json], choice: Choice | None = None) -> Imported:
    """One set from schemas by their names: the fields of ``core`` with an extension for each other
    one; without it those of a single schema, or an extension for each of several."""
    source = _Source(schemas)
    raw = source.definition()
    if not raw.fields and not any(one.fields for one in raw.extensions):
        raise MetadataFileError("no_schemas")
    definition = parse_definition(raw)
    # A field that the set has already may have brought a list that nobody needs.
    used = {one.vocabulary for _, one in definition.walk()}
    if choice is not None:
        name = " ".join(filter(None, (choice.name, choice.version)))
        for one in choice.switched_off:
            source.leave("switched_off", Label(de=PurePosixPath(one).stem[:MAX_LABEL]))
    else:
        first = source.main or next(iter(schemas))
        name = " ".join(filter(None, (first, _text(schemas[first].get("version"))[:40])))
    name = "".join(one for one in name if one.isprintable())[:200].strip() or "Schema"
    return Imported(
        name,
        "",
        definition,
        [parse_vocabulary(one) for key, one in source.vocabularies.items() if key in used],
        {kind: list(names) for kind, names in source.left.items()},
    )


class _Keys:
    """Gives keys that nobody has yet, in the same time however many there are with one name."""

    def __init__(self, taken: Iterable[str] = ()) -> None:
        self._taken = set(taken)
        self._next: dict[str, int] = {}

    def take(self, key: str) -> bool:
        """Whether it was free."""
        was_free = key not in self._taken
        self._taken.add(key)
        return was_free

    def free(self, name: str, prefix: str = "") -> str:
        first = key = f"{prefix}{make_key(name, ())}"[:90]
        number = self._next.get(first, 2)
        while not self.take(key):
            key, number = f"{first}_{number}", number + 1
        self._next[first] = number
        return key


@dataclass
class _Source:
    """Turns the schemas into fields of ours, and collects their lists and what is left out."""

    schemas: Mapping[str, _Json]
    vocabularies: dict[str, Vocabulary] = field(default_factory=dict)
    left: dict[LeftKind, dict[Label, None]] = field(default_factory=dict)  # each once
    _list_keys: _Keys = field(default_factory=_Keys)
    _lists: dict[str, str] = field(default_factory=dict)  # their keys by their fingerprints
    _group_ids: _Keys = field(default_factory=_Keys)
    _entries: int = 0
    _raw_fields: int = 0

    @property
    def main(self) -> str | None:
        """The schema with the fields of all types: the one that names the others."""
        if len(self.schemas) == 1:
            return next(iter(self.schemas))
        naming = [name for name, one in self.schemas.items() if _type_field(one)]
        if "core" in self.schemas and naming in ([], ["core"]):
            return "core"
        if len(naming) > 1:
            raise MetadataFileError("several_cores")
        return naming[0] if naming else None

    def leave(self, kind: LeftKind, label: Label | None = None) -> None:
        known = self.left.setdefault(kind, {})
        if label is not None:
            known[label] = None

    def _refuse_too_many(self) -> None:
        """Before anything is made of it."""
        if len(self.schemas) > MAX_EXTENSIONS + 1:
            raise _too_many("extensions")
        fields = [len(_dicts(one.get("fields"))) for one in self.schemas.values()]
        if sum(fields) > _MAX_RAW_FIELDS:
            raise _too_many("fields")
        if any(len(_dicts(one.get("groups"))) > MAX_FIELDS for one in self.schemas.values()):
            raise _too_many("groups")

    def definition(self) -> SetDefinition:
        self._refuse_too_many()
        main = self.main
        schema = self.schemas[main] if main else {}
        groups, ids = self._groups(schema, "")
        fields = self._fields(schema, ids, {})
        base = {one.key: one for one in fields}
        chooser = _type_field(schema)
        types: dict[str, dict[str, Label]] = {}  # their values, by the names of their files
        type_field = None
        if chooser is not None:
            chosen = next((one for one in fields if one.key == _key(chooser)), None)
            known = self.vocabularies.get((chosen and chosen.vocabulary) or "")
            # Of two ways to write an address the list has only the first one.
            kept = {fold(one.value): one.value for one in known.entries} if known else {}
            for one in _dicts(_vocabulary_in(chooser).get("concepts")):
                stem = PurePosixPath(_text(one.get("schema_file"))).stem
                if stem:
                    label, value = _label(one, stem), _value(one)
                    types.setdefault(stem, {}).setdefault(kept.get(fold(value), value), label)
                    if stem not in self.schemas:
                        self.leave("no_file", label)
            if chosen is not None and chosen.type == "vocabulary" and not chosen.multiple:
                type_field = chosen.key
            elif chosen is not None and len(self.schemas) > 1:
                self.leave("by_hand", chosen.label)
        others = [name for name in self.schemas if name != main]
        if sum(len(types.get(name, " ")) for name in others) > MAX_EXTENSIONS:
            raise _too_many("extensions")
        extensions = []
        values: set[str] = set()
        keys = _Keys()
        for name in others:
            key, one = keys.free(name), self.schemas[name]
            more, ids = self._groups(one, f"{key}:")
            extra = self._fields(one, ids, base)
            used = {one.group for one in extra}
            groups += [group for group in more if group.id in used]
            of_no_type = {"": Label(de=name.replace("_", " ")[:MAX_LABEL])}
            # Several types can have the same fields: each gets an extension.
            for number, (value, label) in enumerate(types.get(name, of_no_type).items()):
                by_type = bool(type_field and value and value not in values)
                values.add(value)
                extensions.append(
                    Extension(
                        key=keys.free(name) if number else key,
                        label=label,
                        type_value=value if by_type else None,
                        by_llm=by_type,
                        fields=tuple(extra),
                    )
                )
        has_types = any(one.type_value for one in extensions)
        return SetDefinition.model_construct(
            groups=tuple(groups),
            fields=tuple(fields),
            extensions=tuple(extensions),
            type_field=type_field if has_types else None,
        )

    def _groups(self, schema: _Json, prefix: str) -> tuple[list[Group], dict[str, str]]:
        """The groups in the order of the editor, and their ids here by those in the file."""
        ids: dict[str, str] = {}
        found: list[tuple[float, Group]] = []
        for one in _dicts(schema.get("groups")):
            old = _text(one.get("id"))
            if old in ids:
                continue
            id_ = f"{prefix}{old}"
            is_key = len(id_) <= 100 and re.fullmatch(KEY, id_)
            if not is_key or not self._group_ids.take(id_):
                id_ = self._group_ids.free(old, prefix)
            ids[old] = id_
            order = one.get("order")
            place = order if isinstance(order, int | float) else 0
            found.append((place, Group.model_construct(id=id_, label=_label(one, old or "?"))))
            if one.get("icon"):
                self.leave("technical")
        found.sort(key=lambda one: one[0])
        return [group for _, group in found], ids

    def _fields(
        self, schema: _Json, groups: Mapping[str, str], base: Mapping[str, FieldDef]
    ) -> list[FieldDef]:
        """``base``: the fields that a page has anyway; these win."""
        found: dict[str, FieldDef] = {}
        keys = _Keys(base)
        for raw in _dicts(schema.get("fields")):
            one = self._field(raw, groups, found, keys)
            same = base.get(one.key)
            if same is None:
                found[one.key] = one
                keys.take(one.key)
            elif same.model_copy(update={"group": one.group}) != one:
                self.leave("repeated", one.label)
        return list(found.values())

    # Fields

    def _field(
        self, raw: _Json, groups: Mapping[str, str], taken: Collection[str], keys: _Keys
    ) -> FieldDef:
        key = _key(raw)
        label = _label(raw, _text(raw.get("id")) or key)
        if key != _text(raw.get("id")) or key in taken:
            key = keys.free(key) if key in taken else key
            self.leave("renamed", label)
        group = _text(raw.get("group"))
        if group and group not in groups:
            self.leave("no_group", label)
        system = _dict(raw.get("system"))
        values = self._values(raw, key, label, 0)
        origins = ORIGINS
        if key in WITHOUT_LLM or system.get("ai_fillable") is False:
            origins = tuple(one for one in ORIGINS if one != "llm")
        return FieldDef.model_construct(
            **values,
            group=groups.get(group, ""),
            origins=origins,
            page_sources=PAGE_SOURCES.get(key, ()),
            quote=key in QUOTE,
        )

    def _values(self, raw: _Json, key: str, top: Label, level: int) -> dict[str, Any]:
        """What a field and a sub-field have in common. ``top``: the name of the whole field, which
        a message says."""
        self._raw_fields += 1
        if self._raw_fields > _MAX_RAW_FIELDS:
            raise _too_many("fields")
        system = _dict(raw.get("system"))
        rules = _dict(system.get("validation"))
        values: dict[str, Any] = {
            "key": key,
            "label": _label(raw, key),
            "multiple": system.get("multiple") is True or system.get("datatype") == "array",
            "required": system.get("required") is True,
            "instruction": self._instruction(raw),
        }
        if system.get("multiple") is False:
            values["multiple"] = False
        values |= self._typed(raw, key, top, level)
        type_ = values["type"]
        values["examples"] = self._examples(
            raw, top, self.vocabularies.get(values.get("vocabulary", ""))
        )
        if any(name in rules for name in _NUMBERS):
            self.leave("numbers", top)
        if "default" in system:
            self.leave("default", top)
        if any(name in system for name in _TECHNICAL):
            self.leave("technical")
        most = rules.get("maxLength")
        if type(most) is int and type_ in ("text", "long_text") and 1 <= most <= 100_000:
            values["max_length"] = most
        elif most is not None:
            self.leave("numbers", top)
        self._pattern(rules, values, key, top)
        return values

    def _pattern(self, rules: _Json, values: dict[str, Any], key: str, top: Label) -> None:
        pattern = rules.get("pattern") or rules.get("regex")
        if key in PARTIAL and values["type"] in ("date", "text"):
            values |= {"type": "text", "pattern": PARTIAL_DATE}
            return
        if rules.get("format") in ("url", "uri") and values["type"] == "text":
            values["type"] = "url"
        if not pattern:
            return
        if not isinstance(pattern, str) or len(pattern) > MAX_PATTERN:
            self.leave("pattern", top)
            return
        type_ = values["type"]
        if type_ == "text" and _ADDRESS.match(pattern):
            values["type"] = type_ = "url"
        if type_ == "url":
            if not _ADDRESS.match(pattern) or _ENDING.search(pattern):
                self.leave("pattern", top)
        elif type_ in ("text", "long_text"):
            # Each file has another one for a length of time.
            pattern = DURATION if pattern.startswith("^P(T") else _for_the_whole(pattern)
            if len(pattern) <= MAX_PATTERN and is_pattern(pattern):
                values["pattern"] = pattern
            else:
                self.leave("pattern", top)
        elif type_ not in _SAY_ENOUGH:
            self.leave("pattern", top)

    def _typed(self, raw: _Json, key: str, top: Label, level: int) -> dict[str, Any]:
        """The type, with its list or its sub-fields."""
        system = _dict(raw.get("system"))
        items = _dict(system.get("items"))
        vocabulary = _vocabulary_in(raw)
        if _dicts(vocabulary.get("concepts")):
            return {"type": "vocabulary", "vocabulary": self._vocabulary(raw, vocabulary, top)}
        if vocabulary:
            self.leave("empty_list", top)
            return {"type": "text"}
        variants = _dicts(system.get("variants")) or _dicts(items.get("variants"))
        for one in (raw, items):
            if not variants and _dicts(one.get("fields")):
                variants = [one]
        name = items.get("datatype") or items.get("type") or system.get("datatype")
        if any(_dicts(one.get("fields")) for one in variants):
            if level < MAX_LEVELS:
                return {"type": "object", "fields": self._sub_fields(raw, variants, top, level + 1)}
            name = "object"
        type_ = TYPES.get(name, "text") if isinstance(name, str) else "text"
        if type_ == "object" or name not in (*TYPES, "string", "array", None):
            self.leave("as_text", top)
            return {"type": "long_text"}
        if _dict(system.get("validation")).get("integer") is True and type_ == "number":
            type_ = "integer"
        if type_ == "text":
            type_ = "url" if key in ("url", "sameAs") else "long_text" if key in LONG else "text"
        return {"type": type_}

    def _sub_fields(
        self, raw: _Json, variants: Sequence[_Json], top: Label, level: int
    ) -> tuple[FieldDef, ...]:
        """Those of all variants, each once. With several variants the first tells which."""
        fields: dict[str, FieldDef] = {}
        if len(variants) > 1:
            label = _label(raw, "")
            name = Label(de=f"{label.get('de')[:200]}: Art", en=f"{label.get('en')[:200]}: kind")
            concepts = [
                {"value": _text(one.get("@type")) or str(number), "label": one.get("label")}
                for number, one in enumerate(variants, 1)
            ]
            fields["@type"] = FieldDef.model_construct(
                key="@type",
                label=Label(de="Art", en="Kind"),
                type="vocabulary",
                vocabulary=self._keep(name, self._read(concepts, top), closed=True),
            )
        for one in (part for variant in variants for part in _dicts(variant.get("fields"))):
            key = _key(one)
            if key not in fields:
                fields[key] = FieldDef.model_construct(**self._values(one, key, top, level))
        return tuple(fields.values())

    # Texts

    def _instruction(self, raw: _Json) -> Instruction:
        """What the editor has in two places: the description for people, and the prompt."""
        found = {}
        prompts, about = words(raw.get("prompt")), words(raw.get("description"))
        hints = _text(_dict(raw.get("promptInstructions")).get("extractionHints"))
        concepts = [
            {"value": _text(one.get("value")), "label": label}
            for one in _dicts(_vocabulary_in(raw).get("concepts"))
            if prompts and (label := label_of(one.get("label"))).get("de")
        ]
        for language in ("de", "en"):
            prompt = " ".join(prompts.get(language) or prompts.get("", []))[:MAX_INSTRUCTION]
            prompt = readable(prompt, language, concepts)[:MAX_INSTRUCTION] if prompt else ""
            text = " ".join(" ".join(about.get(language) or about.get("", [])).split())
            if fold(text).rstrip(".") in fold(prompt):
                text = ""
            parts = [one for one in (text, prompt, hints) if one]
            whole = "\n".join(parts)
            if len(whole) > MAX_INSTRUCTION:
                whole = "\n".join(parts[1:]) if len(parts) > 1 else whole
            found[language] = whole
        return Instruction.model_construct(de=found["de"], en=found["en"])

    def _examples(self, raw: _Json, top: Label, known: Vocabulary | None) -> tuple[str, ...]:
        """``known``: the list of the field, whose examples are its words, as in the question to
        the AI, and not its values."""
        given = raw.get("examples")
        if isinstance(given, dict):
            given = given.get("de") or given.get("en")
        entries = known.entries if known and given else ()
        labels = {fold(one.value): one.label.get("de") for one in entries}
        found: dict[str, None] = {}
        lines = given if isinstance(given, list) else [given] if given else []
        for value in (
            one for line in lines for one in (line if isinstance(line, list) else [line])
        ):
            text = _text(value)
            text = labels.get(fold(text), text)
            if text in found:
                continue
            if not text or len(text) > MAX_LABEL or len(found) == MAX_EXAMPLES:
                self.leave("examples", top)
            else:
                found[text] = None
        return tuple(found)

    # Lists

    def _vocabulary(self, raw: _Json, vocabulary: _Json, top: Label) -> str:
        concepts = _dicts(vocabulary["concepts"])
        found = self._read(concepts, top)
        return self._keep(_label(raw, _key(raw)), found, closed=vocabulary.get("type") != "open")

    def _read(self, concepts: Sequence[_Json], top: Label) -> list[Entry]:
        self._entries += len(concepts)
        if self._entries > _MAX_ALL_ENTRIES:
            raise MetadataFileError("zip_too_large")
        if len(concepts) > MAX_ENTRIES + 100:  # some are headings
            raise _too_many("entries")
        headings = [one for one in concepts if one.get("type") == "ConceptScheme"]
        concepts = [one for one in concepts if one.get("type") != "ConceptScheme"]
        if headings or any(_text(one.get("broader")) for one in concepts):
            self.leave("levels", top)
        if any(one.get("icon") for one in concepts):
            self.leave("technical")
        labels = _told_apart(concepts)
        entries: dict[str, Entry] = {}
        for one, label in zip(concepts, labels, strict=True):
            value = _value(one)
            if fold(value) in entries:
                self.leave("twice", top)
                continue
            others = [text for texts in words(one.get("altLabels")).values() for text in texts]
            # The editor writes the words of one language in one line.
            others = [text.strip() for line in others for text in line.split(",") if text.strip()]
            entries[fold(value)] = entry(value, label or {"de": value[:MAX_LABEL]}, others)
        return list(entries.values())

    def _keep(self, name: Label, entries: Sequence[Entry], *, closed: bool) -> str:
        """The key of a list with these entries: the first one that has them."""
        vocabulary = Vocabulary.model_construct(
            key="x", name=name, closed=closed, entries=tuple(entries)
        )
        mark = vocabulary.fingerprint
        if mark not in self._lists:
            key = self._lists[mark] = self._list_keys.free(name.get("de"))
            self.vocabularies[key] = vocabulary.model_copy(update={"key": key})
        return self._lists[mark]


def _for_the_whole(pattern: str) -> str:
    """Here a pattern is for the whole text, there it could be anywhere in it."""
    ends = re.search(r"(\\*)\$$", pattern)
    has_end = ends is not None and len(ends[1]) % 2 == 0  # else it is the sign itself
    if pattern.startswith("^") and has_end and not _has_choices(pattern):
        return pattern
    return f"(?s:.*)(?:{pattern})(?s:.*)"


def _has_choices(pattern: str) -> bool:
    """Whether it is ``a|b``, where ``^`` and ``$`` belong to one of them only."""
    # Without what is escaped and without the sets of signs, which can hold any of these.
    plain = re.sub(r"\\.|\[\^?\]?(?:\\.|[^\]\\])*\]", "", pattern, flags=re.DOTALL)
    depth = 0
    for sign in plain:
        depth += (sign == "(") - (sign == ")")
        if sign == "|" and depth == 0:
            return True
    return False


def _key(raw: _Json) -> str:
    """The id of a field in the signs that a key has here."""
    text = _text(raw.get("id"))
    if len(text) <= 100 and re.fullmatch(KEY, text):
        return text
    return re.sub(r"[^A-Za-z0-9_:.@-]+", "_", text).strip("_:.-")[:100] or "feld"


def _vocabulary_in(raw: _Json) -> _Json:
    return _dict(_dict(raw.get("system")).get("vocabulary"))


def _type_field(schema: _Json) -> _Json | None:
    """The field whose values name other schemas."""
    for one in _dicts(schema.get("fields")):
        if any(_text(it.get("schema_file")) for it in _dicts(_vocabulary_in(one).get("concepts"))):
            return one
    return None


def _value(concept: _Json) -> str:
    """What is stored: the address, else the value, else the word itself, as in the editor."""
    label = label_of(concept.get("label"))
    return (
        _text(concept.get("uri"))
        or _text(concept.get("value"))
        or label.get("de")
        or label.get("en")
        or "?"
    )


def _told_apart(concepts: Sequence[_Json]) -> list[dict[str, str]]:
    """The labels. Nobody could choose between two entries with the same one, so these get the
    word above them in brackets, and groups of occupations their code."""
    labels = [label_of(one.get("label")) for one in concepts]
    by_value = {_value(one): label for one, label in zip(concepts, labels, strict=True)}
    same: dict[str, list[int]] = {}
    for number, label in enumerate(labels):
        same.setdefault(fold(label.get("de") or label.get("en") or ""), []).append(number)
    found = list(labels)
    for name, numbers in same.items():
        if len(numbers) < 2 or not name:
            continue
        ends = {number: _value(concepts[number]).rpartition("/")[2] for number in numbers}
        if all(KLDB in _value(concepts[number]) for number in numbers):
            for number in sorted(numbers, key=lambda one: ends[one])[:-1]:  # the last: a sub-group
                found[number] = {
                    language: f"{text[:250]} (KldB {ends[number][:40]})"
                    for language, text in labels[number].items()
                }
            continue
        for number in numbers:
            above = by_value.get(_text(concepts[number].get("broader")), {})
            found[number] = {
                language: f"{text[:140]} ({above[language][:140]})" if above.get(language) else text
                for language, text in labels[number].items()
            }
    return found
