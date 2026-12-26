"""Proposals: a change is stored as data, and made only when a user confirms it.

    with database.write() as session:
        proposal_id = service.add(session, "selection", payload, source_id=7, by=user_id)
    service.confirm(proposal_id, user_id)   # makes the change, once, with the rights of the moment

What a proposal can say is in `kinds`. It is carried out by the same service, with the same checks,
as if the user had used the page for it.
"""

from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any, Final, NoReturn, Protocol, assert_never, cast

import structlog
from pydantic import BaseModel
from sqlalchemy import ColumnElement, exists, false, func, or_, select, update
from sqlalchemy.orm import Session

from harvester.accounts.models import User
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.exports.service import ExportFormat, ExportService
from harvester.exports.writers import ExportOptions
from harvester.jobs.kinds import JobKind
from harvester.llm.errors import ProfileNotFoundError
from harvester.metadata.definition import FieldDef, SetDefinition, parse_definition
from harvester.metadata.editing import PlaceGoneError, field_at
from harvester.metadata.errors import (
    DefinitionError,
    ExtensionNotFoundError,
    MetadataInputError,
    SetChangedError,
    SetNotFoundError,
)
from harvester.metadata.models import MetadataSet
from harvester.metadata.service import MetadataService
from harvester.proposals.errors import (
    ProposalNotFoundError,
    ProposalOverError,
    ProposalProblem,
    ProposalState,
    UserInactiveError,
)
from harvester.proposals.kinds import (
    TAKES,
    FileOrder,
    Kind,
    Line,
    LineChoice,
    MetadataChange,
    MetadataValues,
    NewSet,
    NewSource,
    Payload,
    Reading,
    ScheduleValues,
    Selection,
    SetChange,
    SettingsChange,
    SettingsValues,
    Stop,
    as_json,
    parse_payload,
)
from harvester.proposals.models import KEPT_OPEN, Proposal
from harvester.proposals.refreshing import KnownPage, Place, laid_over
from harvester.sources.discovery import DiscoveryService
from harvester.sources.errors import (
    AdminNeededError,
    NothingToReadError,
    OneTimeError,
    SourceBusyError,
    SourceChangedError,
    SourceInputError,
    SourceNotFoundError,
)
from harvester.sources.extent import Extent, root_of, terms_in
from harvester.sources.models import Page, SelectionRule, Source
from harvester.sources.search import domain_of
from harvester.sources.service import (
    MAX_CHOICES,
    Choice,
    SourceLlm,
    SourceMetadata,
    SourceService,
    check_draft,
    check_settings,
    metadata_mark,
    selection_mark,
    settings_mark,
)
from harvester.sources.urls import clean_url
from harvester.updates.schedule import Every, Schedule, ScheduleInputError
from harvester.updates.service import UpdateOpenError, UpdateService
from harvester.workers.client import Selector

_OF_A_SOURCE: Final = ("selection", "metadata", "settings", "reading", "file")
_REFRESHES: Final = 3  # times that a user may correct the proposal while it is worked out
_PROBLEMS: Final[tuple[tuple[type[Exception], ProposalProblem], ...]] = (
    (AdminNeededError, "admin_needed"),
    (SourceBusyError, "busy"),
    (UpdateOpenError, "update_open"),
    (NothingToReadError, "nothing_to_read"),
    (OneTimeError, "one_time"),
    (SetNotFoundError, "set_gone"),
    (ExtensionNotFoundError, "extension_gone"),
    (ProfileNotFoundError, "profile_gone"),
    (SourceInputError, "value"),
    (ScheduleInputError, "value"),
    (DefinitionError, "value"),
    (MetadataInputError, "value"),
)

type _Options = Callable[[ExportFormat], ExportOptions]

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ProposalView:
    id: int
    kind: Kind
    source_id: int | None  # with "source": the new one, once there is one
    chat_id: int | None  # not None: only the user of the chat sees it
    judgement_id: int | None
    state: ProposalState
    payload: Payload  # by ``kind``, see `kinds`
    problem: ProposalProblem | None  # why it has expired, or was not carried out the last time
    link: str | None  # to what came of it
    figures: Mapping[str, int]  # as in `Outcome`
    is_reading: bool  # it has begun a reading whose end its chat has not told yet
    created_by: int | None
    created_at: datetime
    decided_by: int | None
    decided_at: datetime | None


@dataclass(frozen=True)
class Outcome:
    source_id: int | None
    link: str | None  # to the page with what came of it
    words: str  # a `Kind`, "set_copy", or "already"
    # With "selection": selected, left, open and kept, see `Applied`. With "stop": how many "jobs"
    # were not over yet. With "file": the id of the "export".
    figures: Mapping[str, int] = field(default_factory=dict)
    reads: Mapping[str, int] = field(default_factory=dict)  # what has begun: "run" or "update"
    file: ExportOptions | None = None  # of the one to be made when the reading is over


class Steered(Protocol):
    @property
    def can_pause(self) -> bool: ...

    @property
    def can_resume(self) -> bool: ...

    @property
    def can_stop(self) -> bool: ...


class Steering(Protocol):
    """What the proposals need of `jobs.service.JobsService`."""

    def get(self, kind: JobKind, id: int, /) -> Steered | None: ...

    def pause(self, kind: JobKind, id: int, /) -> None: ...

    def stop(self, kind: JobKind, id: int, /) -> None: ...


class ProposalService:
    """Safe to use from several threads."""

    def __init__(
        self,
        database: Database,
        now: Callable[[], datetime],
        sources: SourceService,
        discoveries: DiscoveryService,
        metadata: MetadataService,
        updates: UpdateService,
        on_run: Callable[[], object] = lambda: None,
    ) -> None:
        """``on_run`` has the dispatcher look at a new run at once."""
        self._database = database
        self._now = now
        self._sources = sources
        self._discoveries = discoveries
        self._metadata = metadata
        self._updates = updates
        self._on_run = on_run
        # Both are made later than this service. Without them nothing can be stopped, and no file
        # be made.
        self.jobs: Steering | None = None
        self.exports: ExportService | None = None
        # Called after a proposal was carried out, declined or found to have expired.
        self.on_decided: Callable[[ProposalView], None] = lambda _view: None

    def settle_interrupted(self) -> None:
        """For the start: nobody knows how far those have come that the end of the process has
        broken off."""
        with self._database.write() as session:
            query = update(Proposal).where(Proposal.state == "working").values(state="unclear")
            ids = session.scalars(query.returning(Proposal.id)).all()
        if ids:
            _log.warning("proposals_unclear", proposal_ids=list(ids))

    def add(
        self,
        session: Session,
        kind: Kind,
        payload: Mapping[str, Any] | BaseModel,
        *,
        source_id: int | None,
        by: int | None,
        mark: str | None = None,
        chat_id: int | None = None,
        judgement_id: int | None = None,
    ) -> int:
        """Store a proposal in the transaction of the caller; returns its id. ``mark`` is what the
        payload was made from: that of the source for this kind, read before; None: as it is now.
        An open one of the same kind for the same source and chat is replaced; new sources and
        new sets stand beside each other.

        `pydantic.ValidationError`, or the error of the service that would carry it out, if this
        could never go well."""
        checked = parse_payload(kind, payload)
        if kind not in _OF_A_SOURCE:
            source_id = None
        elif source_id is None:
            raise ValueError("this kind of proposal is about a source")
        else:
            present = _mark(session, kind, source_id)
            mark = present if mark is None else mark
        row = Proposal(
            kind=kind,
            source_id=source_id,
            chat_id=chat_id,
            judgement_id=judgement_id,
            state="open",
            payload=as_json(self._completed(session, checked, source_id)),
            mark=mark,
            created_by=by,
            created_at=self._now(),
        )
        self._replace_others(session, row)
        session.add(row)
        session.flush()
        _log.info("proposal_added", proposal_id=row.id, kind=kind, source_id=source_id)
        return row.id

    def order_file(
        self, source_id: int, format: ExportFormat, options: Mapping[str, Any], by: int
    ) -> int | None:
        """Have the file made that a confirmed reading has asked for. ``options``: as its result
        has them. None: the source has gone. In a transaction of its own; the same order twice, as
        after a restart, is one while its file is not ready."""
        if self.exports is None:
            raise RuntimeError("nobody has said who makes the files")
        try:
            return self.exports.begin(source_id, format, ExportOptions(**options), by)
        except SourceNotFoundError:
            return None

    def add_file(
        self,
        session: Session,
        format: ExportFormat,
        export_id: int | None,
        *,
        source_id: int,
        chat_id: int,
        by: int | None,
    ) -> int:
        """The card of a file from `order_file`, on which nobody has to press anything before the
        file is there. Without one it is open, and its button makes the file."""
        about = {"format": format}
        proposal_id = self.add(session, "file", about, source_id=source_id, chat_id=chat_id, by=by)
        if export_id is not None:
            row = session.get_one(Proposal, proposal_id)
            row.state, row.decided_by, row.decided_at = "accepted", by, self._now()
            row.result = _file_result(export_id)
        return proposal_id

    def _completed(self, session: Session, payload: Payload, source_id: int | None) -> Payload:
        """With what only the server knows, after the checks that need the database."""
        source = None if source_id is None else session.get(Source, source_id)
        match payload:
            case Selection():
                lines = tuple(
                    one.model_copy(update={"proposed": one.proposed or one.choice})
                    for one in payload.lines
                )
                at = payload.judged_at or self._now()
                return payload.model_copy(update={"lines": lines, "judged_at": at})
            case NewSource():
                check_draft(payload.draft())
            case NewSet():
                self._metadata.check_new(
                    session, payload.definition, payload.name, payload.description
                )
            case SetChange():
                return self._completed_set(session, payload)
            case MetadataChange() if source is not None:
                _check_set(session, payload)
                before = None  # there is none while only the texts are wanted
                if source.with_metadata:
                    before = MetadataValues(
                        set_id=source.metadata_set_id,
                        extension=source.extension,
                        llm=source.llm_enabled,
                        cap=source.llm_cap,
                    )
                return payload.model_copy(
                    update={"before": before, "cap": payload.cap or source.llm_cap}
                )
            case SettingsChange() if source is not None:
                check_settings(session, source.id, payload.changes())
                values: dict[str, Any] = {name: getattr(source, name) for name in payload.changes()}
                if payload.purpose is not None:
                    values["purpose"] = source.purpose
                if payload.schedule is not None:
                    values["schedule"] = ScheduleValues(
                        every=cast(Every, source.schedule),
                        at=source.schedule_at,
                        day=source.schedule_day,
                        month=source.schedule_month,
                    )
                return payload.model_copy(update={"before": SettingsValues.model_validate(values)})
        return payload

    def _completed_set(self, session: Session, payload: SetChange) -> SetChange:
        row = session.get(MetadataSet, payload.set_id)
        if row is None:
            raise SetNotFoundError
        now = SetDefinition.model_validate(row.definition)

        def known(place: str, key: str) -> FieldDef | None:
            try:
                return field_at(now, (place, key))
            except PlaceGoneError:
                return None

        changes = tuple(
            one.model_copy(update={"before": known(one.place, one.key)}) for one in payload.changes
        )
        is_copy = row.builtin_key is not None
        payload = payload.model_copy(
            update={
                **{"changes": changes, "name": payload.name or row.name, "is_copy": is_copy},
                **{"old_name": row.name, "edits": row.edits},
            }
        )
        definition = parse_definition(payload.of(now))
        self._metadata.check_new(
            *(session, definition, payload.name or "", row.description), of=None if is_copy else row
        )
        return payload

    def _replace_others(self, session: Session, row: Proposal) -> None:
        values = {"state": "replaced", "decided_at": self._now()}
        session.execute(update(Proposal).where(*_rivals(row)).values(values))

    # Looking at them

    def get(self, proposal_id: int, user_id: int) -> ProposalView:
        """`ProposalNotFoundError` also for one from the chat of another user."""
        with self._database.read() as session:
            view = self._view(_row(session, proposal_id, user_id))
        if view.state != "open" or not isinstance(view.payload, Stop):
            return view
        problem = self._needless(view.payload)
        return view if problem is None else replace(view, state="expired", problem=problem)

    def _needless(self, payload: Stop) -> ProposalProblem | None:
        """Why there is nothing to stop or to pause; it can be otherwise a moment later."""
        found = (
            [] if self.jobs is None else [self.jobs.get(one.kind, one.id) for one in payload.jobs]
        )
        jobs = [one for one in found if one is not None]
        if any(one.can_pause if payload.pauses else one.can_stop for one in jobs):
            return None
        return "job_paused" if any(one.can_resume for one in jobs) else "job_over"

    def open_for(
        self, source_id: int, user_id: int, kind: Kind | None = None
    ) -> ProposalView | None:
        """The newest open one for the source that this user may see. Without any, the last one
        for its selection if this has expired, since it can be refreshed."""
        query = (
            select(Proposal)
            .where(Proposal.source_id == source_id, _is_visible(user_id))
            .order_by(Proposal.id.desc())
            .limit(1)
        )
        if kind is not None:
            query = query.where(Proposal.kind == kind)
        since = self._now() - KEPT_OPEN
        is_open = (Proposal.state == "open", Proposal.created_at > since)
        with self._database.read() as session:
            if (row := session.scalar(query.where(*is_open))) is not None:
                return self._view(row)
            last = session.scalar(query.where(Proposal.kind == "selection"))
            view = None if last is None else self._view(last)
        return view if view is not None and view.state == "expired" else None

    def _view(self, row: Proposal) -> ProposalView:
        state, problem = self._state(row)
        result = row.result or {}
        return ProposalView(
            id=row.id,
            kind=cast(Kind, row.kind),
            source_id=row.source_id,
            chat_id=row.chat_id,
            judgement_id=row.judgement_id,
            state=state,
            payload=parse_payload(cast(Kind, row.kind), row.payload),
            problem=problem,
            link=result.get("link"),
            figures=result.get("figures", {}),
            is_reading="reads" in result,
            created_by=row.created_by,
            created_at=row.created_at,
            decided_by=row.decided_by,
            decided_at=row.decided_at,
        )

    def _state(self, row: Proposal) -> tuple[ProposalState, ProposalProblem | None]:
        """As it is now, whether or not somebody has noted that it has expired."""
        if row.state == "open":
            if row.kind in _OF_A_SOURCE and row.source_id is None:
                return "expired", "source_gone"
            if row.created_at <= self._now() - KEPT_OPEN:
                return "expired", "old"
        return cast(ProposalState, row.state), (row.result or {}).get("problem")

    # Correcting them

    def choose(self, proposal_id: int, line: int, choice: LineChoice, by: int) -> None:
        """What to do with a line, by its number. The proposed choice brings back what the model
        has said about single pages, too; any other one counts for all of them."""
        if choice not in TAKES:
            raise ValueError("no such choice")

        def chosen(one: Line) -> Line:
            singles = one.singles
            if choice == one.proposed:
                said = {"take": True, "leave": False, "unsure": None}
                takes = [said[single.verdict] for single in singles]
            else:
                takes = [None if one.is_rule else TAKES[choice]] * len(singles)
            changed = tuple(
                single.model_copy(update={"take": take})
                for single, take in zip(singles, takes, strict=True)
            )
            return one.model_copy(update={"choice": choice, "singles": changed})

        self._correct(proposal_id, by, lambda one: one.number == line, chosen)

    def choose_all(
        self,
        proposal_id: int,
        lines: Collection[int],
        choice: LineChoice,
        by: int,
        *,
        leave: Collection[int] = (),
    ) -> None:
        """The same for several lines at once, and leave some others. It counts for each page in
        them, whatever the model has said about single ones."""
        take = TAKES[choice]

        def chosen(one: Line) -> Line:
            now, says = ("leave", False) if one.number in leave else (choice, take)
            value = None if one.is_rule else says
            singles = tuple(single.model_copy(update={"take": value}) for single in one.singles)
            return one.model_copy(update={"choice": now, "singles": singles})

        meant = {*lines, *leave}
        if not lines:
            raise ProposalNotFoundError
        self._correct(proposal_id, by, lambda one: one.number in meant, chosen)

    def choose_page(self, proposal_id: int, page_id: int, take: bool | None, by: int) -> None:
        """What to do with a single page that the proposal names; None: what its line says."""

        def chosen(one: Line) -> Line:
            singles = tuple(
                single.model_copy(update={"take": take}) if single.page_id == page_id else single
                for single in one.singles
            )
            return one.model_copy(update={"singles": singles})

        def has_it(one: Line) -> bool:
            return any(single.page_id == page_id for single in one.singles)

        self._correct(proposal_id, by, has_it, chosen)

    def _correct(
        self,
        proposal_id: int,
        by: int,
        is_meant: Callable[[Line], bool],
        changed: Callable[[Line], Line],
    ) -> None:
        with self._database.write() as session:
            row = _row_to_decide(session, proposal_id, by)
            state, problem = self._state(row)
            if row.kind != "selection":
                raise ProposalNotFoundError
            if state != "open":
                raise ProposalOverError(state, problem)
            payload = Selection.model_validate(row.payload)
            if not any(is_meant(one) for one in payload.lines):
                raise ProposalNotFoundError
            lines = tuple(changed(one) if is_meant(one) else one for one in payload.lines)
            row.payload = as_json(payload.model_copy(update={"lines": lines}))

    def set_extent(
        self, proposal_id: int, extent: Extent, by: int, *, words: str = "", address: str = ""
    ) -> None:
        """How much of its website a new source is about. ``words``: another topic; ``address``:
        one of the same website, for its area. `SourceInputError` if something is missing."""
        with self._database.write() as session:
            row = _row_to_decide(session, proposal_id, by)
            state, problem = self._state(row)
            payload = parse_payload(cast(Kind, row.kind), row.payload)
            if not isinstance(payload, NewSource) or payload.extent is None:
                raise ProposalNotFoundError
            if state != "open":
                raise ProposalOverError(state, problem)
            if extent == payload.extent and not (words.strip() or address.strip()):
                return  # the second one of two clicks
            website = payload.website
            if address.strip():
                other = clean_url(address)
                if other is None or domain_of(other) != domain_of(website):
                    raise SourceInputError("start_url_invalid")
                website = other
            terms = terms_in(words) or payload.words
            changed = NewSource.about(extent, website, terms, payload.wish)
            if extent == "whole" and payload.extent != "whole":
                changed = changed.model_copy(update={"start_url": root_of(website)})
            kept = {"purpose": payload.purpose, "with_metadata": payload.with_metadata}
            changed = changed.model_copy(update=kept)
            check_draft(changed.draft())
            row.payload = as_json(changed)

    def refresh(self, proposal_id: int, by: int) -> None:
        """Lay the verdicts of a selection, open or expired, over the pages that are there now;
        see `laid_over`. The model is not asked."""
        for _ in range(_REFRESHES):
            with self._database.read() as session:
                row = _row_to_decide(session, proposal_id, by)
                source_id, before = self._refreshable(row), row.payload
                mark = selection_mark(session, source_id)
                selection, now = Selection.model_validate(before), self._now()
                parts = _present(session, source_id, selection)
            fresh = laid_over(selection, *parts, selection.judged_at or row.created_at, now)
            if len(fresh.lines) > MAX_CHOICES:
                raise ProposalOverError("expired", "changed")  # only a new judgement helps
            with self._database.write() as session:
                row = _row(session, proposal_id, by)
                self._refreshable(row)
                if row.payload != before:
                    continue  # the user has corrected it in the meantime
                row.payload, row.mark, row.created_at = as_json(fresh), mark, now
                row.state, row.result = "open", None
                row.decided_by = row.decided_at = None
                self._replace_others(session, row)
            _log.info("proposal_refreshed", proposal_id=proposal_id, lines=len(fresh.lines))
            return
        raise SourceBusyError

    def open_reading(self, chat_id: int, source_id: int) -> tuple[int, Reading] | None:
        """The card about reading that is still open in the chat."""
        query = select(Proposal).where(
            *(Proposal.chat_id == chat_id, Proposal.source_id == source_id),
            *(Proposal.kind == "reading", Proposal.state == "open"),
            Proposal.created_at > self._now() - KEPT_OPEN,
        )
        with self._database.read() as session:
            row = session.scalar(query.order_by(Proposal.id.desc()).limit(1))
            return None if row is None else (row.id, Reading.model_validate(row.payload))

    def reading_mark(self, source_id: int) -> str:
        """For ``renew_reading``; read it before the figures."""
        with self._database.read() as session:
            return _mark(session, "reading", source_id) or ""

    def renew_reading(self, proposal_id: int, reading: Reading, mark: str) -> bool:
        """New figures for an open card about reading, after the source has changed. ``mark``: see
        ``reading_mark``. False: it is not open any more."""
        with self._database.write() as session:
            row = session.get(Proposal, proposal_id)
            if row is None or row.kind != "reading" or row.state != "open":
                return False
            row.payload, row.mark, row.created_at = as_json(reading), mark, self._now()
            row.result = None
        _log.info("proposal_renewed", proposal_id=proposal_id)
        return True

    def _refreshable(self, row: Proposal) -> int:
        """Its source."""
        if row.kind != "selection":
            raise ProposalNotFoundError
        state, problem = self._state(row)
        if state not in ("open", "expired") or row.source_id is None:
            raise ProposalOverError(state, problem)
        return row.source_id

    # Deciding about them

    def decline(self, proposal_id: int, by: int) -> None:
        with self._database.write() as session:
            row = _row_to_decide(session, proposal_id, by)
            if row.state in ("declined", "replaced"):
                return
            if row.state not in ("open", "expired", "unclear"):
                raise ProposalOverError(*self._state(row))
            row.state, row.decided_by, row.decided_at = "declined", by, self._now()
            row.result = None
            view = self._view(row)
        _log.info("proposal_decided", proposal_id=proposal_id, kind=row.kind, state="declined")
        self._tell(view)

    def confirm(
        self,
        proposal_id: int,
        by: int,
        options: _Options | None = None,
    ) -> Outcome:
        """Make the change that the proposal says, once: whoever comes second is told "already".

        `ProposalOverError` if nothing can be done with it any more, as when something else has
        changed what it was made from. `UserInactiveError`. A refusal of the service that makes the
        change is raised as it is, and the proposal stays open with its ``problem``. A file needs
        the ``options`` for its format, since they come from the page."""
        with self._database.write() as session:
            row = _row_to_decide(session, proposal_id, by)
            if row.state in ("working", "accepted"):
                result = row.result or {}
                figures = result.get("figures", {})
                return Outcome(row.source_id, result.get("link"), "already", figures)
            state, problem = self._state(row)
            if row.state != "open":
                raise ProposalOverError(state, problem)
            kind, source_id, mark = cast(Kind, row.kind), row.source_id, row.mark or ""
            if state == "open":
                # The others are checked when they are carried out, in the same transaction.
                has_changed = kind == "reading" and mark != _mark(session, kind, source_id)
                problem = "changed" if has_changed else None  # not that of the last time
            if problem is None:
                row.state, row.result = "working", None
                payload = parse_payload(kind, row.payload)
            else:
                expired = self._expired(row, problem)
        if problem is not None:
            self._tell(expired)
            raise ProposalOverError("expired", problem)
        try:
            outcome = self._carry_out(payload, source_id, by, mark, options)
        except (SourceChangedError, SetChangedError, PlaceGoneError):
            self._give_up(proposal_id, "changed")
        except SourceNotFoundError:
            self._give_up(proposal_id, "source_gone")
        except Exception as error:
            self._reopen(proposal_id, _problem_of(error))
            raise
        with self._database.write() as session:
            # Meanwhile it may have gone with its chat, or its source may have. The change is made.
            stored = session.get(Proposal, proposal_id)
            if stored is None:
                _log.info("proposal_gone", proposal_id=proposal_id, kind=kind)
                return outcome
            row = stored
            row.state, row.decided_by, row.decided_at = "accepted", by, self._now()
            source = None if outcome.source_id is None else session.get(Source, outcome.source_id)
            row.source_id = None if source is None else source.id
            row.result = {
                "words": outcome.words,
                "link": outcome.link,
                "figures": dict(outcome.figures),
            }
            if outcome.reads:  # until its chat has told how it has ended
                row.result |= {"reads": dict(outcome.reads)}
            if outcome.file is not None:
                row.result |= {"file": asdict(outcome.file)}
            view = self._view(row)
        _log.info(
            "proposal_decided",
            **{"proposal_id": proposal_id, "kind": kind, "state": "accepted"},
            **{"source_id": outcome.source_id, "user_id": by},
        )
        self._tell(view)
        return outcome

    def _give_up(self, proposal_id: int, problem: ProposalProblem) -> NoReturn:
        with self._database.write() as session:
            row = session.get(Proposal, proposal_id)
            view = None if row is None else self._expired(row, problem)
        if view is not None:
            self._tell(view)
        raise ProposalOverError("expired", problem)

    def _expired(self, row: Proposal, problem: ProposalProblem) -> ProposalView:
        row.state, row.result, row.decided_at = "expired", {"problem": problem}, self._now()
        _log.info("proposal_decided", proposal_id=row.id, state="expired", problem=problem)
        return self._view(row)

    def _reopen(self, proposal_id: int, problem: ProposalProblem) -> None:
        with self._database.write() as session:
            row = session.get(Proposal, proposal_id)
            if row is not None:
                is_newer = exists().where(*_rivals(row), Proposal.id > row.id)
                is_replaced = session.scalar(select(is_newer))
                row.state = "replaced" if is_replaced else "open"
                row.result = {"problem": problem}
        _log.info("proposal_refused", proposal_id=proposal_id, problem=problem)

    def _tell(self, view: ProposalView) -> None:
        """What has happened stays, whatever becomes of the one who wants to know."""
        try:
            self.on_decided(view)
        except Exception:
            _log.exception("proposal_not_told", proposal_id=view.id)

    def _carry_out(
        self, payload: Payload, source_id: int | None, by: int, mark: str, options: _Options | None
    ) -> Outcome:
        if isinstance(payload, NewSource):
            return self._create_source(payload, by)
        if isinstance(payload, NewSet):
            created = self._metadata.create(
                payload.definition, payload.name, payload.description, by
            )
            return Outcome(None, f"/metadata/sets/{created}", "set")
        if isinstance(payload, SetChange):
            return self._change_set(payload, by)
        if isinstance(payload, Stop):
            return self._stop(payload)
        if source_id is None:
            raise SourceNotFoundError
        page = f"/sources/{source_id}"
        match payload:
            case Selection():
                return self._select(payload, source_id, by, mark)
            case MetadataChange():
                self._change_metadata(payload, source_id, by, mark)
                return Outcome(source_id, f"{page}/metadata", "metadata")
            case SettingsChange():
                self._change_settings(payload, source_id, by, mark)
                return Outcome(source_id, f"{page}/settings", "settings")
            case Reading():
                if payload.what == "new":
                    self._sources.leave_out_pictures(source_id)
                    reads = {"run": self._sources.start_run(source_id, by, only_unread=True)}
                    self._on_run()
                else:
                    read_all = payload.what == "update_all"
                    reads = {"update": self._updates.begin(source_id, by, read_all=read_all)}
                # The page knows them only now, and nobody is there at the end.
                file = None
                if payload.file is not None and options is not None:
                    file = options(payload.file)
                return Outcome(source_id, f"{page}/runs", "reading", reads=reads, file=file)
            case FileOrder():
                if self.exports is None or options is None:
                    raise ValueError("a file needs its options and somebody who makes it")
                made = self.exports.begin(source_id, payload.format, options(payload.format), by)
                known = _file_result(made)
                return Outcome(source_id, known["link"], known["words"], known["figures"])
            case _:
                assert_never(payload)

    def _change_set(self, payload: SetChange, by: int) -> Outcome:
        """A template stays as it is: then this makes a set of its own with the changes."""
        view = self._metadata.get_set(payload.set_id)
        if view.edits != payload.edits:
            raise SetChangedError
        definition, name = payload.of(view.definition), payload.name or view.name
        if payload.is_copy:
            made = self._metadata.create(definition, name, view.description, by)
            return Outcome(None, f"/metadata/sets/{made}", "set_copy")
        self._metadata.save(
            *(view.id, definition, name, view.description), expected_edits=payload.edits
        )
        return Outcome(None, f"/metadata/sets/{view.id}", "set_change")

    def _stop(self, payload: Stop) -> Outcome:
        """What is over by now stays as it is."""
        if self.jobs is None:
            raise RuntimeError("nobody has said who steers the jobs")
        count = 0
        for one in payload.jobs:
            job = self.jobs.get(one.kind, one.id)
            if job is None or not (job.can_pause if payload.pauses else job.can_stop):
                continue
            count += 1
            if payload.pauses:
                self.jobs.pause(one.kind, one.id)
            else:
                self.jobs.stop(one.kind, one.id)
        return Outcome(None, "/jobs", "stop", {"jobs": count})

    def _create_source(self, payload: NewSource, by: int) -> Outcome:
        source_id = self._sources.create(payload.draft(), by, wish=payload.wish or None)
        try:
            self._discoveries.begin(source_id, by)
        except Exception:  # the source is there, and its page has a button for this
            _log.exception("proposal_discovery_not_begun", source_id=source_id)
        return Outcome(source_id, f"/sources/{source_id}", "source")

    def _select(self, payload: Selection, source_id: int, by: int, mark: str) -> Outcome:
        choices = [
            Choice(one.node, one.origin, TAKES[one.choice]) for one in payload.lines if one.is_rule
        ]
        pages = {
            single.page_id: single.take
            for one in payload.lines
            for single in one.singles
            if single.take is not None
        }
        # Among the selected ones the wish says only what is to be weeded out.
        wish = None if payload.among == "selected" else payload.wish or None
        done = self._sources.apply_selection(source_id, choices, pages, by, seen=mark, wish=wish)
        figures = {
            "selected": done.selected,
            "left": done.left,
            "open": done.open,
            "kept": done.kept,
        }
        return Outcome(source_id, f"/sources/{source_id}", "selection", figures)

    def _change_metadata(self, payload: MetadataChange, source_id: int, by: int, mark: str) -> None:
        # What the payload does not say stays. If it changes in between, so does the mark.
        now = self._sources.get(source_id)
        rules = {key: Selector.model_validate(rule) for key, rule in now.selectors.items()}
        self._sources.change_metadata(
            source_id,
            SourceMetadata(
                metadata_set_id=payload.set_id,
                extension=payload.extension,
                fixed_values=now.fixed_values,
                selectors=rules,
                import_map=now.import_map,
            ),
            by,
            llm=SourceLlm(payload.llm, now.llm_profile_id, payload.cap),
            seen=mark,
        )

    def _change_settings(self, payload: SettingsChange, source_id: int, by: int, mark: str) -> None:
        wanted = None if payload.schedule is None else payload.schedule.checked()

        def schedule(session: Session, source: Source) -> None:
            new = wanted
            if payload.purpose is not None and new is None:
                new = Schedule() if payload.purpose == "once" else _schedule_of(source)
            if new is not None:
                self._updates.change_schedule(session, source, new, by, purpose=payload.purpose)

        self._sources.change_settings(
            source_id, payload.changes(), by, seen=mark, on_changed=schedule
        )
        self._updates.wake()


def _schedule_of(source: Source) -> Schedule:
    every = cast(Every, source.schedule)
    return Schedule(every, source.schedule_at, source.schedule_day, source.schedule_month)


def _is_visible(user_id: int) -> Any:
    is_mine = exists().where(Chat.id == Proposal.chat_id, Chat.user_id == user_id)
    return or_(Proposal.chat_id.is_(None), is_mine)


def _row(session: Session, proposal_id: int, user_id: int) -> Proposal:
    query = select(Proposal).where(Proposal.id == proposal_id, _is_visible(user_id))
    row = session.scalar(query)
    if row is None:
        raise ProposalNotFoundError
    return row


def _row_to_decide(session: Session, proposal_id: int, user_id: int) -> Proposal:
    """`UserInactiveError` for one who was switched off: a page may still be open."""
    row = _row(session, proposal_id, user_id)
    user = session.get(User, user_id)
    if user is None or not user.active:
        raise UserInactiveError
    return row


def _rivals(row: Proposal) -> list[ColumnElement[bool]]:
    """The other open ones of the same kind for the same source and chat."""
    if row.source_id is None and row.chat_id is None:
        return [false()]  # loose ones stand beside each other
    is_same: list[ColumnElement[bool]] = []
    if row.kind == "set_change":
        is_same = [Proposal.payload["set_id"].as_integer() == row.payload["set_id"]]
    elif row.kind not in _OF_A_SOURCE and row.kind != "stop":
        return [false()]  # a new source beside another one is no other version of it
    return [
        *is_same,
        *(Proposal.kind == row.kind, Proposal.state == "open", Proposal.id != (row.id or 0)),
        Proposal.source_id.is_not_distinct_from(row.source_id),
        Proposal.chat_id.is_not_distinct_from(row.chat_id),
    ]


def _mark(session: Session, kind: Kind, source_id: int | None) -> str | None:
    """Of what a proposal of this kind for the source is made from."""
    if source_id is None:
        return None
    match kind:
        case "selection":
            return selection_mark(session, source_id)
        case "metadata":
            return metadata_mark(session, source_id)
        case "settings":
            return settings_mark(session, source_id)
        case "reading":
            return f"{selection_mark(session, source_id)} {metadata_mark(session, source_id)}"
        case _:
            return None


def _file_result(export_id: int) -> dict[str, Any]:
    figures = {"export": export_id}
    return {"words": "file", "link": f"/exports/{export_id}/file", "figures": figures}


def _problem_of(error: Exception) -> ProposalProblem:
    if isinstance(error, MetadataInputError) and error.problem == "name_taken":
        return "name_taken"
    found = (problem for kind, problem in _PROBLEMS if isinstance(error, kind))
    return next(found, "internal_error")


def _check_set(session: Session, payload: MetadataChange) -> None:
    row = None if payload.set_id is None else session.get(MetadataSet, payload.set_id)
    if payload.set_id is not None and row is None:
        raise SetNotFoundError
    if payload.extension is not None:
        definition = SetDefinition.model_validate(row.definition if row else {})
        if payload.extension not in {one.key for one in definition.extensions}:
            raise ExtensionNotFoundError


def _present(
    session: Session, source_id: int, selection: Selection
) -> tuple[list[Place], dict[tuple[str, str], bool | None], dict[int, KnownPage]]:
    """What `laid_over` needs to know of the source."""
    is_live = (Page.source_id == source_id, Page.gone_at.is_(None))
    places = session.execute(
        select(
            *(Page.node, Page.origin, func.count(), func.min(Page.first_seen_at)),
            func.count().filter(Page.decision == "open"),
        )
        .where(*is_live)
        .group_by(Page.node, Page.origin)
    )
    found = [Place(*row) for row in places]
    rule = SelectionRule
    query = select(rule.node, rule.origin, rule.take).where(rule.source_id == source_id)
    rules = {(node, origin): take for node, origin, take in session.execute(query)}
    ids = [single.page_id for line in selection.lines for single in line.singles]
    pages: dict[int, KnownPage] = {}
    for start in range(0, len(ids), 500):
        some = select(Page.id, Page.decision, Page.decided_by, Page.moved_at).where(
            *is_live, Page.id.in_(ids[start : start + 500])
        )
        for page_id, decision, decided_by, moved_at in session.execute(some):
            pages[page_id] = KnownPage(decision, decided_by == "user", moved_at)
    return found, rules, pages
