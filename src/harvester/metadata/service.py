"""Metadata sets and vocabularies: kept, changed, copied, and as files.

What comes with the package is read-only and is brought to its state at every start; everybody
works with copies of it.

All methods use the database and block, so async code calls them in a thread.
"""

import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from importlib.resources import files
from pathlib import PurePath
from typing import Any, Final, Literal, cast
from weakref import WeakValueDictionary

import structlog
from openpyxl.utils import get_column_letter
from pydantic import Field
from sqlalchemy import ColumnElement, delete, exists, func, select, update
from sqlalchemy.orm import Session

from harvester.accounts.models import User
from harvester.db import Database
from harvester.metadata.definition import (
    FieldDef,
    Label,
    SetDefinition,
    Strict,
    definition_problems,
    make_key,
    parse_definition,
    refuse,
    twice,
    validated,
)
from harvester.metadata.errors import (
    BuiltinError,
    DefinitionError,
    InUseError,
    MetadataFileError,
    MetadataInputError,
    Problem,
    SetChangedError,
    SetNotFoundError,
    VocabularyChangedError,
    VocabularyNotFoundError,
)
from harvester.metadata.models import (
    PAGE_DATA,
    MetadataSet,
    MetadataSetVersion,
    RecordMetadata,
    VocabularyRow,
    is_set_of,
)
from harvester.metadata.schema_files import MAX_VALUES, Archive, Imported, how_many, schemas_of
from harvester.metadata.skos import read_scheme
from harvester.metadata.vocabulary import (
    MAX_ENTRIES,
    Entry,
    Matcher,
    Vocabulary,
    is_uri,
    parse_vocabulary,
    vocabulary_problems,
)
from harvester.previews.paths import PreviewMode
from harvester.sources.errors import AdminNeededError, FileError
from harvester.sources.files import Table, read_table, read_text
from harvester.sources.models import Source

MAX_FILE: Final = 5_000_000
TEMPLATES: Final = (PAGE_DATA, "wlo_base", "wlo_full")
FIRST_DEFAULT: Final = "wlo_base"  # the set for new sources until an admin chooses another one
PACKAGE_PREFIX: Final = "wlo:"  # of the keys of the package's vocabularies
# Another number makes all records out of date, for a release that computes in another way.
_RULES: Final = 1
_KEPT_TOOLS: Final = 16
_KEPT_VERSIONS: Final = 20  # of a set, beside those that records name
_JSON: Final = (".json", ".jsonld")  # endings
_SET_FORMAT: Final = "harvester-metadata-set"
_VOCABULARY_FORMAT: Final = "harvester-vocabulary"
_MAX_NAME: Final = 200
_MAX_DESCRIPTION: Final = 2000
_COLUMNS: Final = {  # of a table with entries, by the names that people give them
    "value": ("value", "wert"),
    "de": ("label_de", "de", "deutsch", "label", "name", "bezeichnung", "begriff"),
    "en": ("label_en", "en", "englisch", "english"),
    "synonyms": ("synonyms", "synonyme"),
    "uri": ("uri", "url"),
    "id": ("id", "key", "schlüssel"),  # the value, if there is none
}
_ADDRESS_LIKE: Final = re.compile(
    r"([^\s;]*://|www\.|https?:).+", re.IGNORECASE
)  # also with a slip in it, but not behind the next cell of a table

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class SetView:
    id: int
    name: str
    description: str
    builtin_key: str | None  # one of `TEMPLATES`, which are read-only
    version: int
    edits: int  # for `MetadataService.save`
    definition: SetDefinition
    created_by: int | None
    created_at: datetime
    updated_at: datetime
    is_default: bool  # as in `MetadataSet`, as is the next one
    hidden: bool
    used_by: Sequence[str]  # the names of the sources


@dataclass(frozen=True)
class VocabularyView:
    id: int
    vocabulary: Vocabulary
    builtin: bool
    fingerprint: str
    edits: int  # for `MetadataService.save_vocabulary`
    updated_at: datetime
    used_by: Sequence[str]  # the names of the sets


@dataclass(frozen=True)
class Tools:
    """A version of a set, ready to work with."""

    definition: SetDefinition
    matchers: Mapping[str, Matcher]
    fingerprints: Mapping[str, str]  # of the vocabularies, by their keys


@dataclass(frozen=True)
class Recipe:
    """What the metadata of a source are computed with now."""

    set_id: int
    set_version: int
    tools: Tools
    extension: str | None  # as in `Source`, as are the next two
    fixed_values: Mapping[str, Any]
    import_map: Mapping[str, str]
    selected: Collection[str]  # the fields that have a selector, if these are on
    value_map: Mapping[str, Mapping[str, str | None]]  # as in `Source`
    with_words: bool  # whether to note the words that are in no list: only for whoever has rules
    preview: PreviewMode  # as in `Source`
    fingerprint: str  # another one whenever the same page could get other values


class SetFile(Strict):
    format: Literal["harvester-metadata-set"]
    version: Literal[1]
    name: str = Field(min_length=1, max_length=_MAX_NAME)
    description: str = Field(default="", max_length=_MAX_DESCRIPTION)
    definition: SetDefinition
    vocabularies: tuple[Vocabulary, ...] = Field(default=(), max_length=500)


def offered(sets: Iterable[SetView], keep: Collection[int] = ()) -> list[SetView]:
    """What a source can choose from: the sets of the users, then the templates that are not
    hidden. Those in ``keep`` are there in any case."""
    found = [one for one in sets if not one.hidden or one.id in keep]
    return sorted(found, key=lambda one: one.builtin_key is not None)


class MetadataService:
    """Safe to use from several threads."""

    def __init__(self, database: Database, now: Callable[[], datetime]) -> None:
        self._database = database
        self._now = now
        self._tools: dict[tuple[int, int], Tools] = {}  # the last ones, by set and version
        # Those in use, by the fingerprints of their vocabularies: the versions of a set share them.
        self._matchers = WeakValueDictionary[str, Matcher]()

    # Sets

    def list_sets(self) -> list[SetView]:
        """The templates in their order, then the others by name."""
        with self._database.read() as session:
            sets = session.scalars(select(MetadataSet).order_by(func.lower(MetadataSet.name)))
            views = _set_views(session, sets.all())
        order = {key: number for number, key in enumerate(TEMPLATES)}
        return sorted(views, key=lambda one: order.get(one.builtin_key or "", len(order)))

    def get_set(self, set_id: int | None) -> SetView:
        """None: the set of the sources that have chosen none."""
        with self._database.read() as session:
            if set_id is None:
                query = select(MetadataSet).where(MetadataSet.builtin_key == PAGE_DATA)
                row = session.scalars(query).one()
            else:
                row = _set(session, set_id)
            (view,) = _set_views(session, [row])
        return view

    def create(self, definition: SetDefinition, name: str, description: str, by: int | None) -> int:
        definition = parse_definition(definition)
        with self._database.write() as session:
            values = self.check_new(session, definition, name, description)
            return self._add_set(session, definition, *values, by)

    def check_new(
        self,
        session: Session,
        definition: SetDefinition,
        name: str,
        description: str,
        *,
        of: MetadataSet | None = None,
    ) -> tuple[str, str]:
        """The name and the description as ``create`` would store them, or its error; ``of``: as
        ``save`` would do it for this set."""
        lost: set[str] = set()
        if of is not None:
            old = SetDefinition.model_validate(of.definition)
            lost = _lost_types(old, _vocabularies(session, old))
        refuse(_unknown_in(definition, _vocabularies(session, definition), lost=lost))
        return _checked_names(session, name, description, None if of is None else of.id)

    def save(
        self,
        set_id: int,
        definition: SetDefinition,
        name: str,
        description: str,
        *,
        expected_edits: int,
        brings: Sequence[Vocabulary] = (),
    ) -> int:
        """Another definition makes a new version, which this returns; another name does not.
        `SetChangedError` if somebody has saved it since it had the ``expected_edits``. ``brings``:
        new vocabularies, which are stored with it or not at all. Each gets a key here that is made
        from its name, so nobody else can have taken it; until then no other one has theirs."""
        definition = parse_definition(definition)
        brings = [parse_vocabulary(one) for one in brings]
        with self._database.write() as session:
            row = _set(session, set_id)
            if row.builtin_key is not None:
                raise BuiltinError
            if row.edits != expected_edits:
                raise SetChangedError
            taken = set(session.scalars(select(VocabularyRow.key)))
            keys = {}
            for one in brings:
                keys[one.key] = make_key(one.name.get("de"), taken)
                taken.add(keys[one.key])
                self._add_vocabulary(session, one.model_copy(update={"key": keys[one.key]}))
            definition = _with_keys(definition, keys) if keys else definition
            old = SetDefinition.model_validate(row.definition)
            lost = _lost_types(old, _vocabularies(session, old))
            refuse(_unknown_in(definition, _vocabularies(session, definition), lost=lost))
            row.name, row.description = _checked_names(session, name, description, row.id)
            self._change(session, row, definition.dump())
            version = row.version
        _log.info("metadata_set_saved", set_id=set_id, version=version)
        return version

    def copy(self, set_id: int, name: str, by: int | None, description: str | None = None) -> int:
        """``description``: another one, since that of a template is a text of the interface."""
        with self._database.write() as session:
            row = _set(session, set_id)
            name, _ = _checked_names(session, name, "")
            definition = SetDefinition.model_validate(row.definition)
            if description is None:
                description = row.description
            return self._add_set(session, definition, name, description, by)

    def remove(self, set_id: int, by: int) -> None:
        """`InUseError` with the names of the sources while there are any. The place of the default
        set is taken by the page data, so only an admin removes that one: `AdminNeededError`."""
        with self._database.write() as session:
            row = _set(session, set_id)
            if row.builtin_key is not None:
                raise BuiltinError
            role = session.scalar(select(User.role).where(User.id == by))
            if row.is_default and role != "admin":
                raise AdminNeededError
            (view,) = _set_views(session, [row])
            if view.used_by:
                raise InUseError(view.used_by)
            if row.is_default:
                _make_default(session, MetadataSet.builtin_key == PAGE_DATA)
            session.delete(row)
        _log.info("metadata_set_removed", set_id=set_id)

    def make_default(self, set_id: int) -> None:
        """Every source that is created from now on gets this set. The others keep theirs."""
        with self._database.write() as session:
            _set(session, set_id)
            _make_default(session, MetadataSet.id == set_id)
        _log.info("metadata_set_made_default", set_id=set_id)

    def hide(self, set_id: int, hidden: bool) -> None:
        """Offer a template no more, or again. `MetadataInputError` for the default set and for
        one that is no template."""
        with self._database.write() as session:
            row = _set(session, set_id)
            if row.builtin_key is None:
                raise MetadataInputError("own_hidden")
            if hidden and row.is_default:
                raise MetadataInputError("default_hidden")
            row.hidden = hidden
        _log.info("metadata_set_hidden", set_id=set_id, hidden=hidden)

    def export_file(self, set_id: int) -> bytes:
        """The set with its vocabularies, for `import_file` here or elsewhere."""
        with self._database.read() as session:
            row = _set(session, set_id)
            definition = SetDefinition.model_validate(row.definition)
            vocabularies = _vocabularies(session, definition).values()
        return _to_json(
            {
                "format": _SET_FORMAT,
                "version": 1,
                "name": row.name,
                "description": row.description,
                "definition": row.definition,
                "vocabularies": [one.model_dump(exclude_defaults=True) for one in vocabularies],
            }
        )

    def import_file(self, content: bytes, by: int | None) -> int:
        """`import_set` of what `read_set` finds in it."""
        return self.import_set(read_set(content), by)

    def import_set(self, file: SetFile, by: int | None) -> int:
        """A new set from an exported one, with all of its vocabularies or not at all. One that is
        here already with the same entries is used; otherwise the new one gets a key of its own.
        A name that is taken gets a number. A type of content may be missing in its vocabulary, as
        in a set from before a new package has left it out."""
        brought = {one.key: one for one in file.vocabularies}
        with self._database.write() as session:
            here = _vocabularies(session, file.definition)
            lists = here | brought
            lost = _lost_types(file.definition, lists)
            refuse(_unknown_in(file.definition, lists, "definition.", lost=lost))
            keys = {
                key: self._take(session, brought[key])
                for key in _keys_in(file.definition)
                if key in brought
            }
            definition = _with_keys(file.definition, keys)
            name = _free_name(session, file.name)
            return self._add_set(session, definition, name, file.description, by)

    def import_schemas(self, new: Imported, by: int | None) -> int:
        """A new set from the schema files of another program, whole or not at all. A list with the
        same name and the same entries in the same order is used again if it is one of the package
        or in a set of this user; that of somebody else could change for reasons of their own."""
        # All that takes long comes before the transaction, which only stores it.
        lists = {one.key: one for one in new.vocabularies}
        refuse(_unknown_in(new.definition, lists, "definition."))
        known = _package_lists()
        mine = self._lists_of(by)
        found: dict[str, tuple[str, str]] = {}  # the keys and fingerprints of those that are here
        rows = {}
        for key, one in lists.items():
            fingerprint = one.fingerprint
            of_package = known.get(_outline(one))
            if of_package is not None and _has_synonyms(of_package, one):
                found[key] = of_package.key, of_package.fingerprint
            elif own := mine.get((fingerprint, one.name)):
                found[key] = own, fingerprint
            rows[key] = self._fill(VocabularyRow(key=key, builtin=False), one)
        with self._database.write() as session:
            query = select(VocabularyRow.key, VocabularyRow.fingerprint)
            here = {key: fingerprint for key, fingerprint in session.execute(query)}
            taken, keys = set(here), {}
            for key, row in rows.items():
                other, fingerprint = found.get(key, ("", ""))
                if fingerprint and here.get(other) == fingerprint:
                    keys[key] = other
                    continue
                row.key = keys[key] = _users_key(key, taken)
                taken.add(row.key)
                session.add(row)
            session.flush()
            definition = _with_keys(new.definition, keys)
            name = _free_name(session, new.name)
            return self._add_set(session, definition, name, new.description, by)

    def _lists_of(self, user_id: int | None) -> dict[tuple[str, Label], str]:
        """The keys of the lists in the sets that the user has made, by what is in them."""
        if user_id is None:
            return {}
        with self._database.read() as session:
            query = select(MetadataSet.definition).where(MetadataSet.created_by == user_id)
            definitions = [SetDefinition.model_validate(one) for one in session.scalars(query)]
            keys = {key for one in definitions for key in _keys_in(one)}
            row = VocabularyRow
            rows = session.execute(select(row.key, row.fingerprint, row.name).where(~row.builtin))
            return {
                (fingerprint, Label.model_validate(name)): key
                for key, fingerprint, name in rows
                if key in keys
            }

    def users_of(self, set_id: int) -> list[tuple[int, str]]:
        """The ids and names of the sources that have chosen this set."""
        with self._database.read() as session:
            query = select(Source.id, Source.name).where(Source.metadata_set_id == set_id)
            rows = session.execute(query.order_by(func.lower(Source.name), Source.id))
            return [(id_, name) for id_, name in rows]

    def sources_using(
        self, set_id: int, keys: Collection[str], extension: str | None = None
    ) -> list[str]:
        """The names of the sources with this set that have a value, a column or a place for one
        of these fields, or have chosen the ``extension``: what they lose with it."""
        found = []
        with self._database.read() as session:
            query = select(Source).where(Source.metadata_set_id == set_id)
            for source in session.scalars(query.order_by(func.lower(Source.name))):
                used = {*source.fixed_values, *source.selectors, *source.import_map.values()}
                chosen = extension is not None and source.extension == extension
                if chosen or not used.isdisjoint(keys):
                    found.append(source.name)
        return found

    def field_users(self, set_id: int) -> dict[str, list[str]]:
        """The keys of the fields that `sources_using` finds, each with the names of its sources."""
        found: dict[str, list[str]] = {}
        with self._database.read() as session:
            query = select(Source).where(Source.metadata_set_id == set_id)
            for source in session.scalars(query.order_by(func.lower(Source.name))):
                for key in {*source.fixed_values, *source.selectors, *source.import_map.values()}:
                    found.setdefault(key, []).append(source.name)
        return found

    def vocabularies_for(self, definition: SetDefinition) -> dict[str, Vocabulary]:
        """The vocabularies that the fields name, by their keys. For a `Matcher` of each, and
        `Vocabulary.fingerprint` tells when it needs a new one."""
        with self._database.read() as session:
            return _vocabularies(session, definition)

    # For the records, in the transaction of the caller

    def recipe(self, session: Session, source: Source) -> Recipe:
        chosen = select(MetadataSet.id, MetadataSet.version).where(is_set_of(source))
        set_id, version = session.execute(chosen).one()
        tools = self.tools(session, set_id, version)
        columns: dict[str, list[str]] = {}
        for column, key in source.import_map.items():
            columns.setdefault(key, []).append(column)  # the first one that is filled counts
        # The address of a selector does not count: only another reading brings other values.
        selected = sorted(source.selectors) if source.rules_on else []
        parts: list[Any] = [
            *(_RULES, set_id, version, tools.fingerprints, source.extension),
            *(source.fixed_values, columns, selected),
        ]
        if source.preview != "page":  # what all sources had when there was no choice
            parts.append(source.preview)
        if source.value_map:  # so that it changes nothing for the sources without one
            parts.append({"words": source.value_map})
        text = json.dumps(parts, sort_keys=True)
        return Recipe(
            set_id,
            version,
            tools,
            source.extension,
            source.fixed_values,
            source.import_map,
            selected,
            source.value_map,
            source.with_metadata and (source.rules_on or bool(source.value_map)),
            cast(PreviewMode, source.preview),
            hashlib.sha256(text.encode()).hexdigest(),
        )

    def tools(self, session: Session, set_id: int, version: int) -> Tools:
        """The vocabularies are those of now; only the sets have versions."""
        known = self._tools.get((set_id, version))
        if known is None:
            row = session.get_one(MetadataSetVersion, (set_id, version))
            definition = SetDefinition.model_validate(row.definition)
        else:
            definition = known.definition
        keys = _keys_in(definition)
        query = select(VocabularyRow.key, VocabularyRow.fingerprint)
        rows = session.execute(query.where(VocabularyRow.key.in_(keys)))
        fingerprints = {key: fingerprint for key, fingerprint in rows}
        if known is not None and known.fingerprints == fingerprints:
            return known
        matchers: dict[str, Matcher] = {}
        for key in keys:
            fingerprint = fingerprints.get(key, "")
            matcher = self._matchers.get(fingerprint)
            if matcher is None and fingerprint:
                found = session.scalars(select(VocabularyRow).where(VocabularyRow.key == key))
                matcher = self._matchers[fingerprint] = Matcher(_from_row(found.one()))
            # One that only an older version of the set names may have been removed.
            matchers[key] = matcher or Matcher(Vocabulary(key=key, name=Label()))
        tools = Tools(definition, matchers, fingerprints)
        kept = [*self._tools.items(), ((set_id, version), tools)]
        self._tools = dict(kept[-_KEPT_TOOLS:])
        return tools

    def _add_set(
        self, session: Session, definition: SetDefinition, name: str, text: str, by: int | None
    ) -> int:
        row = MetadataSet(
            name=name,
            description=text,
            version=0,
            definition={},
            created_by=by,
            created_at=self._now(),
        )
        self._change(session, row, definition.dump())
        _log.info("metadata_set_created", set_id=row.id)
        return row.id

    def _change(self, session: Session, row: MetadataSet, definition: dict[str, Any]) -> None:
        """Give the set this definition, as a new version if it is another one."""
        now = self._now()
        row.updated_at = now
        row.edits = (row.edits or 0) + 1
        if row.definition != definition or row.version == 0:
            row.version += 1
            row.definition = definition
            session.add(row)
            session.flush()
            session.add(
                MetadataSetVersion(
                    set_id=row.id, version=row.version, definition=definition, created_at=now
                )
            )
            old = MetadataSetVersion
            is_named = exists().where(
                RecordMetadata.set_id == old.set_id, RecordMetadata.set_version == old.version
            )
            session.execute(
                delete(old).where(
                    old.set_id == row.id, old.version <= row.version - _KEPT_VERSIONS, ~is_named
                ),
                execution_options={"synchronize_session": False},
            )

    # Vocabularies

    def list_vocabularies(self) -> list[VocabularyView]:
        """By their German names."""
        with self._database.read() as session:
            views = _vocabulary_views(session, session.scalars(select(VocabularyRow)).all())
        return sorted(views, key=lambda one: (one.vocabulary.name.get("de").casefold(), one.id))

    def get_vocabulary(self, vocabulary_id: int) -> VocabularyView:
        with self._database.read() as session:
            (view,) = _vocabulary_views(session, [_vocabulary(session, vocabulary_id)])
        return view

    def create_vocabulary(
        self, name: Label, entries: Sequence[Entry] = (), *, closed: bool = True, key: str = ""
    ) -> int:
        """Without a ``key`` it gets one that is made from the name."""
        key = key.strip()  # as it is stored
        with self._database.write() as session:
            taken = set(session.scalars(select(VocabularyRow.key)))
            if key.startswith(PACKAGE_PREFIX):
                raise MetadataInputError("key_invalid")
            if key in taken:
                raise MetadataInputError("key_taken")
            key = key or make_key(name.get("de"), taken)
            vocabulary = Vocabulary.model_construct(
                key=key, name=name, closed=closed, entries=tuple(entries)
            )
            return self._add_vocabulary(session, parse_vocabulary(vocabulary))

    def save_vocabulary(
        self,
        vocabulary_id: int,
        name: Label,
        entries: Sequence[Entry],
        *,
        closed: bool,
        expected_edits: int,
    ) -> None:
        """The key stays, so the sets keep it. `VocabularyChangedError` if somebody has saved it
        since it had the ``expected_edits``. `InUseError` with the names of the sets that have an
        extension for a value that would be gone."""
        with self._database.write() as session:
            row = _vocabulary(session, vocabulary_id)
            if row.builtin:
                raise BuiltinError
            if row.edits != expected_edits:
                raise VocabularyChangedError
            vocabulary = Vocabulary.model_construct(
                key=row.key, name=name, closed=closed, entries=tuple(entries)
            )
            vocabulary = parse_vocabulary(vocabulary)
            gone = _values(_from_row(row)) - _values(vocabulary)
            if gone and (names := _sets_with_types(session, row.key, gone)):
                raise InUseError(names)
            self._fill(row, vocabulary)
        _log.info("vocabulary_saved", vocabulary_id=vocabulary_id, entries=len(entries))

    def copy_vocabulary(self, vocabulary_id: int, name: Label) -> int:
        source = self.get_vocabulary(vocabulary_id).vocabulary
        return self.create_vocabulary(name, source.entries, closed=source.closed)

    def remove_vocabulary(self, vocabulary_id: int) -> None:
        """`InUseError` with the names of the sets while there are any."""
        with self._database.write() as session:
            row = _vocabulary(session, vocabulary_id)
            if row.builtin:
                raise BuiltinError
            (view,) = _vocabulary_views(session, [row])
            if view.used_by:
                raise InUseError(view.used_by)
            session.delete(row)
        _log.info("vocabulary_removed", vocabulary_id=vocabulary_id)

    def export_vocabulary(self, vocabulary_id: int) -> bytes:
        vocabulary = self.get_vocabulary(vocabulary_id).vocabulary
        head = {"format": _VOCABULARY_FORMAT, "version": 1}
        return _to_json(head | vocabulary.model_dump(exclude_defaults=True))

    def import_vocabulary(self, file_name: str, content: bytes) -> int:
        """A new vocabulary from an exported one, from one in SKOS, or from a table or JSON list of
        entries, which gets the name of the file."""
        data = _json_or_none(file_name, content)
        name = PurePath(file_name).stem.strip()[:_MAX_NAME] or "?"
        if scheme := read_scheme(data):
            return self.create_vocabulary(scheme.name or Label(de=name), scheme.entries)
        if isinstance(data, dict):
            vocabulary = _vocabulary_in(data)
            return self.create_vocabulary(
                vocabulary.name, vocabulary.entries, closed=vocabulary.closed
            )
        return self.create_vocabulary(Label(de=name), read_entries(file_name, content))

    def _add_vocabulary(
        self, session: Session, vocabulary: Vocabulary, *, builtin: bool = False
    ) -> int:
        row = VocabularyRow(key=vocabulary.key, builtin=builtin)
        self._fill(row, vocabulary)
        session.add(row)
        session.flush()
        return row.id

    def _fill(self, row: VocabularyRow, vocabulary: Vocabulary) -> VocabularyRow:
        row.name = vocabulary.name.model_dump(exclude_defaults=True)
        row.closed = vocabulary.closed
        row.entries = vocabulary.dump_entries()
        row.fingerprint = vocabulary.fingerprint
        row.edits = (row.edits or 0) + 1
        row.updated_at = self._now()
        return row

    def _take(self, session: Session, vocabulary: Vocabulary) -> str:
        """The key under which this vocabulary of a file is here now."""
        rows = session.execute(select(VocabularyRow.key, VocabularyRow.fingerprint))
        known = {row.key: row.fingerprint for row in rows}
        if known.get(vocabulary.key) == vocabulary.fingerprint:
            return vocabulary.key
        others = {
            one for one, fingerprint in known.items() if fingerprint != vocabulary.fingerprint
        }
        key = _users_key(vocabulary.key, others)
        if key not in known:
            self._add_vocabulary(session, vocabulary.model_copy(update={"key": key}))
        return key

    # The package

    def sync_builtin(self) -> None:
        """Bring the templates and their vocabularies to the state of the package. Their ids stay,
        and a set of a user that has the name of a new template gets another one. What the
        package no longer has belongs to the users from then on. If it comes back and they have
        changed it, theirs stays as a list of its own, which their sets use."""
        sets, vocabularies = _package()
        with self._database.write() as session:
            rows = {one.key: one for one in session.scalars(select(VocabularyRow))}
            moved: dict[str, str] = {}
            for key, row in rows.items():
                back = vocabularies.get(key)
                if back is not None and not row.builtin and not _is_same(row, back):
                    moved[key] = _users_key(key, rows.keys() | moved.values())
                    # A new row for theirs: the one of the package keeps its id.
                    theirs = _from_row(row).model_copy(update={"key": moved[key]})
                    self._add_vocabulary(session, theirs)
                row.builtin = back is not None
            for key, vocabulary in vocabularies.items():
                known = rows.get(key)
                if known is None:
                    self._add_vocabulary(session, vocabulary, builtin=True)
                elif not _is_same(known, vocabulary):
                    self._fill(known, vocabulary)
            templates = {
                one.builtin_key: one
                for one in session.scalars(
                    select(MetadataSet).where(MetadataSet.builtin_key.is_not(None))
                )
            }
            for old in templates.keys() - sets.keys():
                templates[old].builtin_key = None
                templates[old].hidden = False  # which only a template can be
            for key, (name, definition) in sets.items():
                template = templates.get(key)
                if template is not None and template.name == name:
                    if template.definition != definition:
                        self._change(session, template, definition)
                    continue
                other = session.scalar(select(MetadataSet).where(MetadataSet.name == name))
                if other is not None:
                    other.name = _free_name(session, name)
                    other.edits += 1
                    session.flush()
                now = self._now()
                template = template or MetadataSet(
                    description="", version=0, definition={}, builtin_key=key, created_at=now
                )
                template.name = name
                self._change(session, template, definition)
            if moved:
                self._use_other_lists(session, moved)
            session.flush()
            if session.scalar(select(MetadataSet.id).where(MetadataSet.is_default)) is None:
                first = FIRST_DEFAULT if FIRST_DEFAULT in sets else PAGE_DATA
                _make_default(session, MetadataSet.builtin_key == first)

    def _use_other_lists(self, session: Session, keys: Mapping[str, str]) -> None:
        """Have the sets of the users name these vocabularies by their new keys."""
        for row in session.scalars(select(MetadataSet).where(MetadataSet.builtin_key.is_(None))):
            definition = SetDefinition.model_validate(row.definition)
            if not keys.keys().isdisjoint(_keys_in(definition)):
                self._change(session, row, _with_keys(definition, keys).dump())


@lru_cache(maxsize=1)
def _package() -> tuple[dict[str, tuple[str, dict[str, Any]]], dict[str, Vocabulary]]:
    """The names and definitions of the templates, and the vocabularies, by their keys. They are
    checked by the tests, so not here."""
    folder = files("harvester.metadata") / "templates"

    def read(name: str) -> Any:
        return json.loads((folder / f"{name}.json").read_text("utf-8"))

    sets = {key: read(key) for key in TEMPLATES}
    vocabularies = [Vocabulary.model_validate(one) for one in read("vocabularies")]
    return (
        {key: (one["name"], one["definition"]) for key, one in sets.items()},
        {one.key: one for one in vocabularies},
    )


type _Outline = tuple[Label, bool, tuple[tuple[str, Label, str], ...]]


def _outline(vocabulary: Vocabulary) -> _Outline:
    """What a list shows, without its synonyms."""
    entries = tuple((one.value, one.label, one.uri) for one in vocabulary.entries)
    return vocabulary.name, vocabulary.closed, entries


@lru_cache(maxsize=1)
def _package_lists() -> dict[_Outline, Vocabulary]:
    return {_outline(one): one for one in _package()[1].values()}


def _has_synonyms(known: Vocabulary, new: Vocabulary) -> bool:
    """Whether every entry of the ``known`` list has at least the synonyms of the new one."""
    pairs = zip(known.entries, new.entries, strict=True)
    return all({*other.synonyms} <= {*one.synonyms} for one, other in pairs)


# Rows


def _set(session: Session, set_id: int) -> MetadataSet:
    row = session.get(MetadataSet, set_id)
    if row is None:
        raise SetNotFoundError
    return row


def _make_default(session: Session, chosen: ColumnElement[bool]) -> None:
    """This one set and no other; a hidden one can be seen again."""
    row = session.scalars(select(MetadataSet).where(chosen)).one()
    session.execute(update(MetadataSet).values(is_default=MetadataSet.id == row.id))
    row.hidden = False


def _vocabulary(session: Session, vocabulary_id: int) -> VocabularyRow:
    row = session.get(VocabularyRow, vocabulary_id)
    if row is None:
        raise VocabularyNotFoundError
    return row


def _set_views(session: Session, rows: Iterable[MetadataSet]) -> list[SetView]:
    users: dict[int | None, list[str]] = {}
    query = select(Source.metadata_set_id, Source.name).order_by(func.lower(Source.name))
    for set_id, name in session.execute(query):
        users.setdefault(set_id, []).append(name)
    names = SetView.__dataclass_fields__.keys() - {"definition", "used_by"}
    return [
        SetView(
            **{name: getattr(row, name) for name in names},
            definition=SetDefinition.model_validate(row.definition),
            used_by=users.get(row.id, [])
            + (users.get(None, []) if row.builtin_key == PAGE_DATA else []),
        )
        for row in rows
    ]


def _vocabulary_views(session: Session, rows: Iterable[VocabularyRow]) -> list[VocabularyView]:
    users: dict[str, list[str]] = {}
    query = select(MetadataSet.name, MetadataSet.definition).order_by(func.lower(MetadataSet.name))
    for name, definition in session.execute(query):
        for key in _keys_in(SetDefinition.model_validate(definition)):
            users.setdefault(key, []).append(name)
    return [
        VocabularyView(
            id=row.id,
            vocabulary=_from_row(row),
            builtin=row.builtin,
            fingerprint=row.fingerprint,
            edits=row.edits,
            updated_at=row.updated_at,
            used_by=users.get(row.key, []),
        )
        for row in rows
    ]


def _from_row(row: VocabularyRow) -> Vocabulary:
    names = ("key", "name", "closed", "entries")
    return Vocabulary.model_validate({name: getattr(row, name) for name in names})


def _is_same(row: VocabularyRow, vocabulary: Vocabulary) -> bool:
    name = vocabulary.name.model_dump(exclude_defaults=True)
    return (row.fingerprint, row.name) == (vocabulary.fingerprint, name)


def _vocabularies(session: Session, definition: SetDefinition) -> dict[str, Vocabulary]:
    query = select(VocabularyRow).where(VocabularyRow.key.in_(_keys_in(definition)))
    return {row.key: _from_row(row) for row in session.scalars(query)}


def _checked_names(
    session: Session, name: str, description: str, set_id: int | None = None
) -> tuple[str, str]:
    """The name and the description for a set, as they are stored."""
    name, description = name.strip(), description.strip()
    if not name:
        raise MetadataInputError("name_missing")
    if len(name) > _MAX_NAME or not name.isprintable():
        raise MetadataInputError("name_invalid")
    if len(description) > _MAX_DESCRIPTION:
        raise MetadataInputError("description_too_long")
    taken = select(MetadataSet.id).where(MetadataSet.name == name, MetadataSet.id != (set_id or 0))
    if session.scalar(taken) is not None:
        raise MetadataInputError("name_taken")
    return name, description


def _free_name(session: Session, name: str) -> str:
    taken = set(session.scalars(select(MetadataSet.name)))
    first, number = name, 2
    while name in taken:
        name, number = f"{first[: _MAX_NAME - 10]} ({number})", number + 1
    return name


# Definitions and their vocabularies


def _keys_in(definition: SetDefinition) -> list[str]:
    """The keys of the vocabularies that the fields name, each once."""
    return list(
        dict.fromkeys(field.vocabulary for _, field in definition.walk() if field.vocabulary)
    )


def _unknown_in(
    definition: SetDefinition,
    vocabularies: Mapping[str, Vocabulary],
    path: str = "",
    *,
    lost: Collection[str] = (),
) -> Iterator[Problem]:
    """The vocabularies and types of content that the definition names and nobody has. A type that
    is ``lost`` already may stay."""
    for where, field in definition.walk():
        if field.vocabulary and field.vocabulary not in vocabularies:
            yield Problem(f"{path}{where}.vocabulary", "unknown")
    unknown = _lost_types(definition, vocabularies) - set(lost)
    for number, extension in enumerate(definition.extensions):
        if extension.type_value in unknown:
            yield Problem(f"{path}extensions.{number}.type_value", "unknown")


def _types_in(definition: SetDefinition) -> tuple[str, set[str]]:
    """The key of the vocabulary with the types of content, and the values with an extension."""
    field = next((one for one in definition.fields if one.key == definition.type_field), None)
    types = {one.type_value for one in definition.extensions if one.type_value is not None}
    return (field and field.vocabulary) or "", types


def _lost_types(definition: SetDefinition, vocabularies: Mapping[str, Vocabulary]) -> set[str]:
    """The types with an extension that their vocabulary does not have, as when a new package
    has left one out."""
    key, types = _types_in(definition)
    return types - _values(vocabularies[key]) if key in vocabularies else set()


def _sets_with_types(session: Session, key: str, values: Collection[str]) -> list[str]:
    """The names of the sets with an extension for one of these values of a vocabulary."""
    query = select(MetadataSet.name, MetadataSet.definition).order_by(func.lower(MetadataSet.name))
    return [
        name
        for name, definition in session.execute(query)
        for used, types in [_types_in(SetDefinition.model_validate(definition))]
        if used == key and not types.isdisjoint(values)
    ]


def _values(vocabulary: Vocabulary) -> set[str]:
    return {one.value for one in vocabulary.entries}


def _users_key(key: str, taken: Collection[str]) -> str:
    """A key like this one that is not taken and does not look like one of the package."""
    first = key
    while first.startswith(PACKAGE_PREFIX) or first[:1] in {*"_:.-"}:
        first = first.removeprefix(PACKAGE_PREFIX).lstrip("_:.-")
    first = key = first or "x"
    number = 2
    while key in taken:
        key, number = f"{first[:90]}-{number}", number + 1
    return key


def _with_keys(definition: SetDefinition, keys: Mapping[str, str]) -> SetDefinition:
    """The definition with other keys for its vocabularies."""

    def changed(fields: Iterable[FieldDef]) -> tuple[FieldDef, ...]:
        return tuple(
            field.model_copy(
                update={
                    "vocabulary": keys.get(field.vocabulary or "", field.vocabulary),
                    "fields": changed(field.fields),
                }
            )
            for field in fields
        )

    extensions = tuple(
        one.model_copy(update={"fields": changed(one.fields)}) for one in definition.extensions
    )
    return definition.model_copy(
        update={"fields": changed(definition.fields), "extensions": extensions}
    )


# Files


def open_files(
    files: Sequence[tuple[str, bytes]],
) -> bytes | Archive | dict[str, Mapping[str, Any]]:
    """What somebody has sent for a new set, by the names of the files: one that `export_file` has
    written, for `import_file`; a ZIP file of the schemata editor; or some of its schemas.
    `MetadataFileError` for anything else."""
    zipped = [content for _, content in files if content.startswith(b"PK")]
    if zipped:
        if len(files) > 1:
            raise MetadataFileError("mixed")
        return Archive(zipped[0], _json)
    if sum(how_many(content) for _, content in files) > MAX_VALUES:
        raise MetadataFileError("too_much")
    data = [(name, _json(content)) for name, content in files]
    if any(isinstance(one, dict) and one.get("format") == _SET_FORMAT for _, one in data):
        if len(files) > 1:
            raise MetadataFileError("mixed")
        return files[0][1]
    return schemas_of(data)


def read_set(content: bytes) -> SetFile:
    """What `MetadataService.export_file` has written, checked."""
    file = validated(SetFile, _from_json(content, _SET_FORMAT))
    refuse(_problems_in(file))
    return file


def _to_json(data: object) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=1).encode()


def _from_json(content: bytes, format: str) -> dict[str, Any]:
    data = _json(content)
    if not isinstance(data, dict) or data.get("format") != format:
        raise MetadataFileError("unknown_format")
    return data


def _json(content: bytes) -> object:
    if len(content) > MAX_FILE:
        raise MetadataFileError("too_large")
    if how_many(content) > MAX_VALUES:
        raise MetadataFileError("too_much")
    try:
        # Half characters are allowed in JSON, but not in the database.
        text = json.dumps(
            json.loads(content.decode("utf-8-sig"), object_pairs_hook=_object), ensure_ascii=False
        )
        return json.loads(text.encode("utf-8", "replace"))
    except (ValueError, RecursionError):
        raise MetadataFileError("unreadable") from None


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """`json` itself would keep only the last one of two parts with the same name."""
    found: dict[str, Any] = {}
    for name, value in pairs:
        if name in found:
            raise DefinitionError([Problem(name, "twice")])
        found[name] = value
    return found


def _problems_in(file: SetFile) -> Iterator[Problem]:
    if not file.name.isprintable():
        yield Problem("name", "invalid")
    for one in definition_problems(file.definition):
        yield replace(one, path=f"definition.{one.path}")
    yield from twice("vocabularies", "key", (one.key for one in file.vocabularies))
    for number, vocabulary in enumerate(file.vocabularies):
        for one in vocabulary_problems(vocabulary):
            yield replace(one, path=f"vocabularies.{number}.{one.path}")


def _json_or_none(file_name: str, content: bytes) -> object:
    return _json(content) if PurePath(file_name).suffix.lower() in _JSON else None


def _vocabulary_in(data: dict[str, Any]) -> Vocabulary:
    if data.get("format") != _VOCABULARY_FORMAT:
        raise MetadataFileError("unknown_format")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise DefinitionError([Problem("version", "invalid" if "version" in data else "missing")])
    return parse_vocabulary({k: one for k, one in data.items() if k not in ("format", "version")})


def read_entries(file_name: str, content: bytes) -> list[Entry]:
    """The entries in an uploaded or pasted list, for a new vocabulary or an open one. JSON has a
    list of entries or of words, or SKOS; any other table one row for each: with the columns
    ``value``, ``label_de``, ``label_en``, ``synonyms`` (with ``|`` between them) and ``uri`` in any
    order, or without their names in this one; one with nothing but addresses is that of the URIs.
    A single column holds words that are value and label, and in a text also ``word | URI``. The
    value is that of the column ``value``, else of ``id``, else the URI, else the word.

    `MetadataFileError` if it is no such file, `DefinitionError` if an entry is not usable; the
    vocabulary itself is checked when it is saved."""
    data = _json_or_none(file_name, content)
    if scheme := read_scheme(data):
        return list(scheme.entries)
    if isinstance(data, dict):
        return list(_vocabulary_in(data).entries)
    if isinstance(data, list):
        found: Iterable[object] = (
            {"value": one, "label": {"de": one}} if isinstance(one, str) else _with_value(one)
            for one in data
        )
    elif data is not None:
        raise MetadataFileError("unknown_format")
    elif (lines := _lines_with_uris(file_name, content)) is not None:
        found = lines
    else:
        found = _rows(_read_table(file_name, content))
    return list(validated(_Entries, {"entries": list(found)}).entries)


def _with_value(entry: object) -> object:
    """An entry of a JSON file that has only a URI has it as its value, as everywhere."""
    if isinstance(entry, dict) and "value" not in entry and "uri" in entry:
        return {"value": entry["uri"]} | {key: one for key, one in entry.items() if key != "uri"}
    return entry


def has_ids(file_name: str, content: bytes) -> bool:
    """Whether the values come from a column ``id`` beside one with URIs. Nobody has called them the
    values, and before there were URIs in the lists, those were taken from such a table. After
    `read_entries`."""
    if (
        _json_or_none(file_name, content) is not None
        or _lines_with_uris(file_name, content) is not None
    ):
        return False
    places = _named_places(_read_table(file_name, content).columns)
    return places["value"] is None and None not in (places["id"], places["uri"])


def loses_levels(file_name: str, content: bytes) -> bool:
    """Whether the list in this file has levels, which it does not have here. After
    `read_entries`, which finds its mistakes."""
    scheme = read_scheme(_json_or_none(file_name, content))
    return scheme is not None and scheme.has_levels


def names_itself(file_name: str, content: bytes) -> bool:
    """Whether the list in this file has a name, so that nobody has to enter one."""
    data = _json_or_none(file_name, content)
    scheme = read_scheme(data)
    return bool(scheme.name) if scheme else isinstance(data, dict)


class _Entries(Strict):
    entries: tuple[Entry, ...] = Field(max_length=MAX_ENTRIES)


def _read_table(file_name: str, content: bytes) -> Table:
    if len(content) > MAX_FILE:
        raise MetadataFileError("too_large")
    try:
        if PurePath(file_name).suffix.lower() == ".txt":
            lines = read_text(content).strip().splitlines()
            file_name = "table.csv" if lines and _names_columns(lines[0]) else file_name
        return read_table(file_name, content)
    except FileError as error:
        if error.code == "too_many_rows":
            raise DefinitionError([Problem("entries", "too_many")]) from None
        code = error.code if error.code == "unknown_format" else "unreadable"
        raise MetadataFileError(code) from None


def has_uri_lines(text: str) -> bool:
    """Whether lines of a text are ``word | URI``, also with a slip in the address. Then no other
    character separates anything in it."""
    lines = [line for line in text.splitlines() if line.strip()]
    tails = [tail.strip() for _, bar, tail in (one.rpartition("|") for one in lines) if bar]
    return any(map(_ADDRESS_LIKE.fullmatch, tails)) and not _names_columns(lines[0])


def has_only_bars(file_name: str, content: bytes) -> bool:
    """Whether every line of a text has a bar and none an address behind it. A word may have a bar,
    but this looks like addresses that were not understood. After `read_entries`."""
    if PurePath(file_name).suffix.lower() != ".txt":
        return False
    text = read_text(content)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or _names_columns(lines[0]) or has_uri_lines(text):
        return False
    return all("|" in line for line in lines)


def _names_columns(line: str) -> bool:
    """Whether this is the head of a table."""
    known = {name for names in _COLUMNS.values() for name in names}
    cells = ({name.strip().casefold() for name in line.split(sign)} for sign in "|;\t")
    return any(len(names) > 1 and names <= known for names in cells)


def _lines_with_uris(file_name: str, content: bytes) -> list[dict[str, Any]] | None:
    """The entries in a text with lines ``word | URI``; None if it is no such one.
    `DefinitionError` with the numbers of the lines that have something else than an address."""
    if PurePath(file_name).suffix.lower() != ".txt" or len(content) > MAX_FILE:
        return None
    try:
        text = read_text(content)
    except FileError:
        return None  # which is said where it is read as a table
    if not has_uri_lines(text):
        return None
    found: list[dict[str, Any]] = []
    problems = []
    for number, line in enumerate(text.splitlines()):
        word, bar, uri = (one.strip() for one in line.rpartition("|"))
        if not bar:
            word, uri = uri, ""
        if not word and not uri:
            continue
        if uri and not is_uri(uri):
            problems.append(Problem(f"lines.{number}.uri", "no_uri"))
        elif not word:
            problems.append(Problem(f"lines.{number}.label", "missing"))
        found.append({"value": uri or word, "label": {"de": word}})
    refuse(problems)
    return found


def _named_places(columns: Sequence[str]) -> dict[str, int | None]:
    names = [name.strip().casefold() for name in columns]
    return {
        part: next((names.index(name) for name in known if name in names), None)
        for part, known in _COLUMNS.items()
    }


def _rows(table: Table) -> Iterator[dict[str, Any]]:
    names, places = table.columns, _named_places(table.columns)
    rows = table.rows
    if all(place is None for place in places.values()):
        # They were no names, or `read_table` has made them: A, B, C where a cell was empty.
        first = [
            "" if name == get_column_letter(number) else name
            for number, name in enumerate(table.columns, 1)
        ]
        rows = [first, *rows] if any(first) else rows
        places = _places(rows, len(names))
        if (at := places["uri"]) is not None:
            refuse(
                Problem(f"entries.{number}.uri", "no_uri")
                for number, row in enumerate(rows)
                if row[at] and not is_uri(row[at])
            )

    def cell(row: Sequence[str], part: str) -> str:
        place = places[part]
        return "" if place is None else row[place]

    for row in rows:
        if len(names) == 1:
            yield {"value": row[0], "label": {"en" if places["en"] == 0 else "de": row[0]}}
            continue
        uri = cell(row, "uri")
        own = cell(row, "value") or cell(row, "id") or uri
        value = own or cell(row, "de") or cell(row, "en")
        label = {"de": cell(row, "de"), "en": cell(row, "en")}
        synonyms = [one.strip() for one in cell(row, "synonyms").split("|") if one.strip()]
        yield {
            "value": value,
            "label": label if any(label.values()) else {"de": value},
            "synonyms": synonyms,
            "uri": uri,
        }


def _places(rows: Sequence[Sequence[str]], width: int) -> dict[str, int | None]:
    """The columns of a table without their names, by what is in them. A first column with
    addresses is that of the values, as it always was; another one has the URIs, also if some cells
    are none, which is said then."""

    def has_uris(at: int) -> bool:
        cells = [row[at] for row in rows if row[at]]
        return bool(cells) and 2 * sum(map(is_uri, cells)) >= len(cells)

    uris = next((at for at in range(1, width) if has_uris(at)), None)
    rest = [at for at in range(width) if at != uris]
    # A word and its address, or what a table has had here since before there were URIs.
    parts = ("de",) if uris is not None and len(rest) == 1 else ("value", "de", "en", "synonyms")
    places: dict[str, int | None] = dict.fromkeys(_COLUMNS)
    return places | dict(zip(parts, rest, strict=False)) | {"uri": uris}
