"""An endpoint and a service for the judgements."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from fakes.llm import FakeLlm
from harvester.db import Database
from harvester.secrets import SecretBox
from selection.setting import Judges


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


@pytest.fixture
def judges(database: Database, secrets: SecretBox, llm: FakeLlm, tmp_path: Path) -> Judges:
    return Judges(database, secrets, llm, tmp_path)
