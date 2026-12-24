"""What a job will cost, before it begins."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest

from harvester.db import Database
from harvester.llm.errors import NoProfileError
from harvester.llm.estimate import Estimate
from harvester.secrets import SecretBox
from harvester.sources.service import SourceMetadata
from llm.setting import FIELDS, ONE, TITLE, WITH_TYPES, LlmSetting, answered, llm_fake
from llm.tools import field
from queue_tools import SimulatedTime


@pytest.fixture
def setting(database: Database, secrets: SecretBox) -> Iterator[LlmSetting]:
    for fake in llm_fake():
        yield LlmSetting(database, secrets, fake, SimulatedTime())


def test_from_the_lengths_of_the_texts(setting: LlmSetting) -> None:
    source_id = setting.add(4, content="Wort " * 700)
    found = setting.estimates.for_records(source_id)
    assert (found.calls, found.is_measured) == (4, False)
    assert 4 * 1300 < found.tokens_input < 4 * 2500  # 1,000 of each page, and the question
    assert found.tokens_output > 0
    assert found.cost is not None
    assert Decimal("0.0005") < found.cost < Decimal("0.01")

    longer = setting.add(4, name="M", content="Wort " * 100_000)
    assert setting.estimates.for_records(longer).tokens_input < 4 * 10_000  # the budget
    per_page = setting.estimates.for_records(longer, 1000)
    assert per_page.calls == 1000


def test_a_source_without_records(setting: LlmSetting) -> None:
    source_id = setting.add(0)
    assert setting.estimates.for_records(source_id) == Estimate(0, 0, 0, Decimal(0), False)
    found = setting.estimates.for_records(source_id, 1000)
    assert found.calls == 1000
    assert found.tokens_input > 3_000_000


def test_without_prices(database: Database, secrets: SecretBox) -> None:
    nothing: dict[str, Any] = dict.fromkeys(("price_input", "price_cached", "price_output"))
    for fake in llm_fake():
        setting = LlmSetting(database, secrets, fake, SimulatedTime(), **nothing)
        found = setting.estimates.for_records(setting.add(1))
        assert (found.calls, found.cost) == (1, None)


def test_without_a_profile(setting: LlmSetting) -> None:
    source_id = setting.add(1)
    setting.profiles.set_enabled(setting.profile_id, False)
    with pytest.raises(NoProfileError):
        setting.estimates.for_records(source_id)


def test_nothing_that_the_llm_may_fill(setting: LlmSetting) -> None:
    source_id = setting.add(3)
    setting.change_set({"fields": [TITLE]})
    assert setting.estimates.for_records(source_id).calls == 0


def test_measured_from_the_answers(setting: LlmSetting) -> None:
    source_id = setting.add(25)
    setting.jobs.recompute(source_id, 1, cap=None, only="all")
    setting.work()
    assert setting.estimates.for_records(source_id).calls == 0  # all have their answer
    found = setting.estimates.for_records(source_id, 100)
    assert found == Estimate(100, 120_000, 3000, 100 * ONE, True)

    setting.change_set({"fields": [*FIELDS["fields"], field("n", origins=["llm"])]})
    found = setting.estimates.for_records(source_id)
    assert (found.calls, found.is_measured) == (25, False)  # another question


def test_only_empty_fields(setting: LlmSetting) -> None:
    source_id = setting.add(4)
    setting.jobs.recompute(source_id, 1, cap=None, only="all")
    setting.work()
    setting.compute()
    # Another text of the question; the fields have their values.
    setting.change_set({"fields": [TITLE, field("s", origins=["llm"], instruction={"de": "X"})]})
    assert setting.estimates.for_records(source_id, only="missing").calls == 0
    assert setting.estimates.for_records(source_id, only="all").calls == 4


def test_a_second_call_for_the_type(database: Database, secrets: SecretBox) -> None:
    for fake in llm_fake():
        setting = LlmSetting(database, secrets, fake, SimulatedTime(), WITH_TYPES)
        source_id = setting.add(20)
        assert setting.estimates.for_records(source_id).calls == 40  # at most
        fake.reply = lambda body: answered(f1="Tagung" if "Tagung" in str(body) else "Berlin")(body)
        setting.jobs.recompute(source_id, 1, cap=None, only="all")
        setting.work()
        assert setting.estimates.for_records(source_id, 10).calls == 20
        setting.sources.change_metadata(
            source_id,
            SourceMetadata(setting.set_id, "event"),
            1,
        )
        assert setting.estimates.for_records(source_id, 10).calls == 10
