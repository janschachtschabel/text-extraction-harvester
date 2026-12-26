"""The tables of the sources."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from harvester.db import Base, Usd, UtcDateTime


class Source(Base):
    """A website, a list of addresses or a search order, and how its pages are found and read."""

    __tablename__ = "sources"
    __table_args__ = (
        CheckConstraint("kind IN ('website', 'list', 'search')", name="kind"),
        CheckConstraint("scope IN ('host', 'path')", name="scope"),
        CheckConstraint(
            "preview IN ('page_or_screenshot', 'screenshot', 'page', 'none')", name="preview"
        ),
        CheckConstraint(
            "schedule IN ('never', 'daily', 'weekly', 'monthly', 'yearly')", name="schedule"
        ),
        CheckConstraint("purpose IN ('once', 'keep')", name="purpose"),
        # The id of a removed row is never used again, so an old tab cannot reach another source.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    start_url: Mapped[str | None] = mapped_column(String)
    overview_urls: Mapped[list[str]] = mapped_column(JSON)  # pages whose links are read, too
    max_pages: Mapped[int]  # with the next two: how far a discovery goes
    depth: Mapped[int]
    scope: Mapped[str] = mapped_column(String)
    mode: Mapped[str] = mapped_column(String)  # with the next two: as in `ExtractOptions`
    format: Mapped[str] = mapped_column(String)
    languages: Mapped[list[str]] = mapped_column(JSON)
    contract: Mapped[bool]
    contract_note: Mapped[str | None] = mapped_column(String)  # on the agreement with the site
    pages_per_minute: Mapped[int]  # as in `Run`, as is the next one
    pages_at_once: Mapped[int]
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)
    # When its removal began. It goes on from there after a crash; nothing else begins any more.
    removing_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # None: the template "Nur Seitendaten" (`metadata.models.PAGE_DATA`).
    metadata_set_id: Mapped[int | None] = mapped_column(ForeignKey("metadata_sets.id"))
    extension: Mapped[str | None] = mapped_column(String)  # the key of one, for all pages
    # By the keys of fields: a value for all pages, and `workers.client.Selector` as JSON.
    fixed_values: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default="{}")
    selectors: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default="{}")
    # The column of an uploaded file to the key of the field that it fills.
    import_map: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, server_default="{}")
    # Whether the selectors are used; else they are only kept.
    rules_on: Mapped[bool] = mapped_column(default=False, server_default="0")
    # What found words mean, by the keys of fields: the folded word to the value of an entry, or to
    # None if it is to be left out.
    value_map: Mapped[dict[str, dict[str, str | None]]] = mapped_column(
        JSON, default=dict, server_default="{}"
    )
    # Whether a language model fills what stays empty. None as the profile: the one for metadata.
    llm_enabled: Mapped[bool] = mapped_column(default=False, server_default="0")
    llm_profile_id: Mapped[int | None] = mapped_column(ForeignKey("llm_profiles.id"))
    llm_cap: Mapped[Decimal | None] = mapped_column(Usd)  # the most that one job may cost
    # Where preview images come from. The sources that were there before have "page".
    preview: Mapped[str] = mapped_column(
        String, default="page_or_screenshot", server_default="page"
    )
    # Whether everybody who has the address of a screenshot sees it.
    preview_public: Mapped[bool] = mapped_column(default=True, server_default="1")
    # When it is updated by itself, as `updates.schedule.Schedule` has it.
    schedule: Mapped[str] = mapped_column(String, default="never", server_default="never")
    schedule_at: Mapped[str | None] = mapped_column(String)
    schedule_day: Mapped[int | None]
    next_update_at: Mapped[datetime | None] = mapped_column(UtcDateTime, index=True)
    schedule_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # `search.SearchOrder` as JSON; only a search order has it.
    search: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    wish: Mapped[str | None] = mapped_column(String)  # which pages a user wants, in own words
    # Whether the language model also says of each page that it reads if it fits the wish.
    check_fit: Mapped[bool | None]  # None: nobody has chosen yet
    # The ids of the workers that may work for it, in their order. None: all. A removed worker
    # leaves the list, and an empty one is none, not all.
    worker_ids: Mapped[list[int] | None] = mapped_column(JSON(none_as_null=True))
    # "once": an order, which is read and done; it has no updates, no schedule and no stable links.
    # "keep": a source, which is kept up to date.
    purpose: Mapped[str] = mapped_column(String, default="keep", server_default="keep")
    # False: only the texts are wanted. The metadata settings stay for whoever wants them later.
    with_metadata: Mapped[bool] = mapped_column(default=True, server_default="1")
    schedule_month: Mapped[int | None]  # with "yearly"

    @property
    def rules(self) -> dict[str, Any]:
        """The selectors that a reading uses: none if they are off, or if only texts are wanted."""
        return self.selectors if self.rules_on and self.with_metadata else {}


class Page(Base):
    """An address of a source. ``decision`` always agrees with the rules, unless a user has
    decided about this page (``decided_by``). An open one with "rule" lies below a rule that asks;
    without a rule it is None."""

    __tablename__ = "pages"
    __table_args__ = (
        CheckConstraint("decision IN ('open', 'selected', 'rejected')", name="decision"),
        CheckConstraint("decided_by IN ('rule', 'user')", name="decided_by"),
        CheckConstraint("read_state IN ('success', 'partial', 'failed')", name="read_state"),
        CheckConstraint("gone_by IN ('answer', 'missing', 'list')", name="gone_by"),
        UniqueConstraint("source_id", "url_key"),
        Index(None, "source_id", "node"),
        Index(None, "source_id", "origin", "decided_by"),  # their counts, for `selection_mark`
        # Begins with (source_id, decision); the rest counts the pages without reading the rows.
        Index(None, "source_id", "decision", "gone_at", "read_state"),
        Index(None, "source_id", "moved_at"),  # the last move, for `selection_mark`
        # Few pages have a doubt, so this finds them without a look at all the others.
        Index("ix_pages_doubt", "source_id", "decision", sqlite_where=text("doubt IS NOT NULL")),
        # As for the sources.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(String)
    url_key: Mapped[str] = mapped_column(String)  # `urls.url_key`
    node: Mapped[str] = mapped_column(String)  # `urls.node_of`
    origin: Mapped[str] = mapped_column(String)  # where it was found: see `FoundPage`
    title: Mapped[str | None] = mapped_column(String)
    type_guess: Mapped[str | None] = mapped_column(String)
    lastmod: Mapped[str | None] = mapped_column(String)  # as the website writes it
    decision: Mapped[str] = mapped_column(String)
    decided_by: Mapped[str | None] = mapped_column(String)
    first_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    gone_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    read_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # the last attempt
    read_state: Mapped[str | None] = mapped_column(String)
    error_code: Mapped[str | None] = mapped_column(String)
    # The columns of an uploaded file. SQLite reads through it to the later ones, so these are
    # none that a list or a counter needs.
    extra: Mapped[dict[str, str] | None] = mapped_column(JSON(none_as_null=True))
    # Complete discoveries in a row that did not have it.
    missed: Mapped[int] = mapped_column(default=0, server_default="0")
    read_lastmod: Mapped[str | None] = mapped_column(String)  # the ``lastmod`` that was read
    # Why it is gone: it has answered 404 or 410, two complete discoveries in a row did not have
    # it, or a new list does not.
    gone_by: Mapped[str | None] = mapped_column(String)
    snippet: Mapped[str | None] = mapped_column(String)  # what a search engine says about it
    # When it last joined or left the pages that others get: it was selected or left out, or came
    # back after it was gone. ``gone_at`` says when it went. For whoever asks what has changed.
    moved_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # Why the language model thinks that it does not fit the wish, which may be empty, until a user
    # has decided. A selected page with one is kept back from others.
    doubt: Mapped[str | None] = mapped_column(String)


class SelectionRule(Base):
    """Take or leave the pages of a node and below, or ask about each of them; with an ``origin``
    only those of this origin that lie directly in the node. The most specific rule wins."""

    __tablename__ = "selection_rules"
    __table_args__ = (UniqueConstraint("source_id", "node", "origin"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    node: Mapped[str] = mapped_column(String)
    origin: Mapped[str] = mapped_column(String, default="")
    take: Mapped[bool | None]  # None: they stay open, whatever a rule above says


class Discovery(Base):
    """One search for the pages of a source."""

    __tablename__ = "discoveries"
    __table_args__ = (
        CheckConstraint(
            "state IN ('waiting', 'running', 'finished', 'failed', 'cancelled')", name="state"
        ),
        # The id of a removed row is never used again, so late pages cannot reach another.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("workers.id", ondelete="SET NULL"))
    job_id: Mapped[str | None] = mapped_column(String)
    state: Mapped[str] = mapped_column(String)
    stage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    found: Mapped[int] = mapped_column(default=0)
    added: Mapped[int] = mapped_column(default=0)
    outside: Mapped[int] = mapped_column(default=0)
    blocked: Mapped[int] = mapped_column(default=0)
    error_code: Mapped[str | None] = mapped_column(String)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, index=True)
    hidden_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # as in `queue.models.Run`
