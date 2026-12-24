"""The key file and what is encrypted with it."""

import stat
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from conftest import in_parallel
from harvester.secrets import SecretBox, SecretKeyError, SecretUnreadableError
from speed import WAIT

RAW = "sk-Ünsafe key"


def test_round_trip(tmp_path: Path) -> None:
    sealed = SecretBox.open(tmp_path).seal(RAW)

    assert RAW not in sealed
    assert SecretBox.open(tmp_path).reveal(sealed) == RAW  # also after a restart


def test_the_key_file_is_private(tmp_path: Path) -> None:
    SecretBox.open(tmp_path)

    (path,) = tmp_path.iterdir()  # nothing temporary stays
    assert path.name == "secret.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_first_use_in_many_threads_makes_one_key(tmp_path: Path) -> None:
    boxes = in_parallel([lambda: SecretBox.open(tmp_path)] * 8)

    first = boxes[0]
    assert isinstance(first, SecretBox)
    sealed = first.seal(RAW)
    for box in boxes:
        assert isinstance(box, SecretBox)
        assert box.reveal(sealed) == RAW
    assert [file.name for file in tmp_path.iterdir()] == ["secret.key"]


def test_two_processes_share_one_key(tmp_path: Path) -> None:
    code = (
        "import sys, pathlib; from harvester.secrets import SecretBox;"
        "sys.stdin.readline(); print(SecretBox.open(pathlib.Path(sys.argv[1])).seal('raw'))"
    )
    processes = [
        subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", code, tmp_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    for process in processes:
        assert process.stdin
        process.stdin.write("go\n")
        process.stdin.flush()
    for process in processes:
        sealed, _ = process.communicate(timeout=WAIT)
        assert SecretBox.open(tmp_path).reveal(sealed.strip()) == "raw"


def test_a_tampered_or_foreign_value_is_refused(tmp_path: Path) -> None:
    box = SecretBox.open(tmp_path)
    sealed = box.seal(RAW)
    middle = len(sealed) // 2
    tampered = sealed[:middle] + ("A" if sealed[middle] != "A" else "B") + sealed[middle + 1 :]
    foreign = Fernet(Fernet.generate_key()).encrypt(b"x").decode()

    for value in (tampered, foreign, sealed[:-8], "", "ä", "plain text"):
        with pytest.raises(SecretUnreadableError) as caught:
            box.reveal(value)
        assert value == "" or value not in str(caught.value)


@pytest.mark.parametrize("content", [b"", b"not a key", b"\xff\xfe" * 22])
def test_a_damaged_key_file_is_named_and_kept(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "secret.key"
    path.write_bytes(content)

    with pytest.raises(SecretKeyError, match=r"secret\.key.*harvester-admin restore"):
        SecretBox.open(tmp_path)

    assert path.read_bytes() == content


def test_a_missing_key_is_not_replaced_when_values_need_it(tmp_path: Path) -> None:
    with pytest.raises(SecretKeyError, match=r"secret\.key.*harvester-admin restore"):
        SecretBox.open(tmp_path, may_create=False)

    assert list(tmp_path.iterdir()) == []
