"""The tables of the metadata."""

from datetime import datetime
from typing import Any, Final

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ColumnElement,
    ForeignKey,
    Index,
    Select,
    String,
    case,
    text,
    update,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from harvester.db import Base, UtcDateTime
from harvester.sources.models import Source

PAGE_DATA: Final = "page_data"  # the template of the sources without a set
HAS_WORDS: Final = "words <> '{}'"  # the condition of an index, which a query repeats


class VocabularyRow(Base):
    """A list of values that a field may have."""

    __tablename__ = "vocabularies"
    # The id of a removed row is never used again, so an old tab cannot reach another list.
    __table_args__ = {"sqlite_autoincrement": True}  # noqa: RUF012 - read by SQLAlchemy

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String, unique=True)  # the sets name it by this
    name: Mapped[dict[str, str]] = mapped_column(JSON)
    closed: Mapped[bool]
    builtin: Mapped[bool]  # comes with the package and is read-only
    entries: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    fingerprint: Mapped[str] = mapped_column(String)  # `Vocabulary.fingerprint`
    edits: Mapped[int] = mapped_column(default=0)  # rises with every save, also of the name alone
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)


class MetadataSet(Base):
    """A set of fields as it is now."""

    __tablename__ = "metadata_sets"
    __table_args__ = {"sqlite_autoincrement": True}  # noqa: RUF012 - as above

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    description: Mapped[str] = mapped_column(String)
    builtin_key: Mapped[str | None] = mapped_column(String, unique=True)  # of a template
    version: Mapped[int]  # rises with every other definition
    edits: Mapped[int] = mapped_column(default=0)  # rises with every save, also of the name alone
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)
    # One set at most is the default, which every new source gets.
    is_default: Mapped[bool] = mapped_column(default=False, server_default="0")
    # A template that no source is offered. Those that have it keep it.
    hidden: Mapped[bool] = mapped_column(default=False, server_default="0")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)


class MetadataSetVersion(Base):
    """What a version of a set was, the current one included. Old ones go, unless a record names
    them."""

    __tablename__ = "metadata_set_versions"

    set_id: Mapped[int] = mapped_column(
        ForeignKey("metadata_sets.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    definition: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)


class RecordMetadata(Base):
    """The computed values of a record, and what they were made with. ``due``: to be computed."""

    __tablename__ = "record_metadata"
    __table_args__ = (
        CheckConstraint("state IN ('due', 'done')", name="state"),
        Index(None, "set_id", "set_version"),  # tells which versions of a set are in use
        Index("ix_record_metadata_words", "record_id", sqlite_where=text(HAS_WORDS)),
    )

    record_id: Mapped[int] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String, index=True)
    # Grows with everything that makes older results wrong, so that a late one is not stored.
    revision: Mapped[int] = mapped_column(default=0, server_default="0")
    set_id: Mapped[int | None] = mapped_column(ForeignKey("metadata_sets.id", ondelete="SET NULL"))
    set_version: Mapped[int | None]
    fingerprint: Mapped[str | None] = mapped_column(String)  # `Recipe.fingerprint`
    values: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # `Value.dump` by key
    notes: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    # `Computed.words`. None: when they were computed, the source had no rules.
    words: Mapped[dict[str, list[str]] | None] = mapped_column(JSON(none_as_null=True))
    computed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # With ``due``: it is computed with the version that it has and not with the newest one, after
    # a correction that brings other fields.
    keeps_version: Mapped[bool] = mapped_column(default=False, server_default="0")
    # With ``due``: the run that has read the page anew. What differs then goes into the history.
    # No foreign key: only a note.
    cause_run_id: Mapped[int | None]
    # When a computation last gave other values than before, for whoever asks what has changed.
    # None: not since version 0.3.
    changed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


def mark_due(session: Session, record_ids: Select[int], *, run_id: int | None = None) -> None:
    """Have the metadata of these records computed again. ``run_id``: the run that has read them,
    if the page is the cause, or what a language model has said about it. None: another cause,
    such as a new set, which says nothing about the page."""
    row = RecordMetadata
    # A cause that waits is not forgotten over another one.
    waiting = case((row.state == "due", row.cause_run_id), else_=None)
    session.execute(
        update(row)
        .where(row.record_id.in_(record_ids))
        .values(
            state="due",
            revision=row.revision + 1,
            keeps_version=False,
            cause_run_id=waiting if run_id is None else run_id,
        ),
        execution_options={"synchronize_session": False},
    )


class ManualValue(Base):
    """A value that a user has set. No computation touches it."""

    __tablename__ = "manual_values"

    record_id: Mapped[int] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)  # None: the field stays empty
    by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    at: Mapped[datetime] = mapped_column(UtcDateTime)


def is_set_of(source: Source) -> ColumnElement[bool]:
    """The condition for the set that a source uses."""
    if source.metadata_set_id is None:
        return MetadataSet.builtin_key == PAGE_DATA
    return MetadataSet.id == source.metadata_set_id
