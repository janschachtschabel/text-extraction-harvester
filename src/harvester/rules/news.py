"""What rules do not cope with by now: words that nobody has said the meaning of, and places that
have become empty."""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy import ColumnElement, func, or_, select, text, true
from sqlalchemy.orm import Session

from harvester.metadata.models import HAS_WORDS, RecordMetadata
from harvester.metadata.vocabulary import fold
from harvester.records.models import Record
from harvester.sources.models import Page, Source

MOST_WORDS: Final = 200  # of a field that are shown and asked about, the most frequent ones
_LOST_SHARE: Final = 5  # one of so many pages is no accident any more


@dataclass(frozen=True)
class OpenWord:
    text: str  # as it is written most often
    pages: int

    @property
    def key(self) -> str:
        return fold(self.text)


@dataclass(frozen=True)
class RuleNews:
    """Of a source. ``pages``: that have a word without a meaning; ``broken``: the fields whose
    place is empty on many pages where it was not, with their number."""

    pages: int = 0
    broken: tuple[tuple[str, int], ...] = ()

    def __bool__(self) -> bool:
        return bool(self.pages or self.broken)


def open_words(
    session: Session, source: Source, is_entry: Callable[[str, str], bool]
) -> dict[str, list[OpenWord]]:
    """The words by the keys of the fields. What the map says something about is left out, also
    while the records are still computed anew. An entry that has left its list says nothing:
    ``is_entry`` gets the key of a field and the value."""
    fields = func.json_each(RecordMetadata.words).table_valued("key", "value", name="of_field")
    words = func.json_each(fields.c.value).table_valued("value", name="word")
    query = (
        select(fields.c.key, words.c.value, func.count())
        .select_from(RecordMetadata)
        .join(Record)
        .join(Page, Page.id == Record.page_id)
        .join(fields, true())
        .join(words, true())
        .where(text(HAS_WORDS), Record.source_id == source.id, Page.gone_at.is_(None))
        .group_by(fields.c.key, words.c.value)
        .order_by(func.count().desc(), words.c.value)
    )
    found: dict[str, dict[str, OpenWord]] = {}
    for key, word, pages in session.execute(query):
        same = found.setdefault(key, {})
        folded = fold(word)
        decided = source.value_map.get(key, {})
        if folded in decided and ((to := decided[folded]) is None or is_entry(key, to)):
            continue
        before = same.get(folded)
        same[folded] = OpenWord(
            before.text if before else word, pages + (before.pages if before else 0)
        )
    return {
        key: sorted(same.values(), key=lambda one: -one.pages)
        for key, same in found.items()
        if same
    }


def news_of(session: Session, source_ids: Collection[int] | None = None) -> dict[int, RuleNews]:
    """By the numbers of the sources, only of those with rules or a map that have some.
    ``source_ids``: None for all."""
    uses = [
        *(or_(Source.rules_on, Source.value_map != {}), Source.with_metadata.is_(True)),
        Source.removing_at.is_(None),
    ]
    if source_ids is not None:
        uses.append(Source.id.in_(source_ids))
    query = (
        select(Record.source_id, func.count())
        .select_from(RecordMetadata)
        .join(Record)
        .join(Page, Page.id == Record.page_id)
        .join(Source, Source.id == Record.source_id)
        .where(text(HAS_WORDS), Page.gone_at.is_(None), *uses)
        .group_by(Record.source_id)
    )
    pages = {source_id: count for source_id, count in session.execute(query)}
    broken = _broken(session, uses)
    return {
        one: RuleNews(pages.get(one, 0), tuple(broken.get(one, ())))
        for one in pages.keys() | broken.keys()
    }


def _broken(
    session: Session, uses: Sequence[ColumnElement[bool]]
) -> dict[int, list[tuple[str, int]]]:
    keys = func.json_each(Record.lost).table_valued("value", name="lost_key")
    query = (
        select(Record.source_id, keys.c.value, func.count())
        .select_from(Record)
        .join(Page, Page.id == Record.page_id)
        .join(Source, Source.id == Record.source_id)
        .join(keys, true())
        .where(Source.rules_on, Record.lost.is_not(None), Page.gone_at.is_(None), *uses)
        .group_by(Record.source_id, keys.c.value)
    )
    lost = [(source_id, key, count) for source_id, key, count in session.execute(query)]
    if not lost:
        return {}
    has = func.json_each(Record.selected_values).table_valued("key", "value", name="has_key")
    counted = (
        select(Record.source_id, has.c.key, func.count())
        .select_from(Record)
        .join(Page, Page.id == Record.page_id)
        .join(has, true())
        .where(Record.source_id.in_({one for one, _, _ in lost}), Page.gone_at.is_(None))
        .where(has.c.value.is_not(None), has.c.value.not_in(("", "[]")))
        .group_by(Record.source_id, has.c.key)
    )
    found = {(source_id, key): count for source_id, key, count in session.execute(counted)}
    selectors: Mapping[int, Mapping[str, object]] = {
        source_id: rules
        for source_id, rules in session.execute(
            select(Source.id, Source.selectors).where(Source.id.in_({one for one, _, _ in lost}))
        )
    }
    broken: dict[int, list[tuple[str, int]]] = {}
    for source_id, key, count in lost:
        if key not in selectors[source_id]:
            continue
        if _LOST_SHARE * count >= count + found.get((source_id, key), 0):
            broken.setdefault(source_id, []).append((key, count))
    return broken
