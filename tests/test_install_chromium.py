"""``scripts/install_chromium.sh`` with a stand-in for uv and sudo: apt, which once took all the
time of the job, is only asked when Chromium does not start, and nothing is tried a third time."""

import os
import re
import subprocess
from pathlib import Path
from typing import Final

import pytest

SCRIPT: Final = Path(__file__).parents[1] / "scripts" / "install_chromium.sh"

# Writes down each call. What it is to fail at next stands in the file `fails`, a line each.
STAND_IN: Final = """#!/usr/bin/env bash
call="$(basename "$0") $*"
echo "$call" >> "$STATE/calls"
next="$(head -n 1 "$STATE/fails")"
if [[ -n "$next" && "$call" == *"$next"* ]]; then
  sed -i 1d "$STATE/fails"
  exit 1
fi
"""
DOWNLOAD: Final = "playwright install --only-shell chromium"
START: Final = "python -c"
APT: Final = "playwright install-deps chromium"


@pytest.mark.parametrize(
    ("fails", "code", "calls"),
    [
        ([], 0, [DOWNLOAD, START]),
        ([DOWNLOAD], 0, [DOWNLOAD, DOWNLOAD, START]),
        ([DOWNLOAD, DOWNLOAD], 1, [DOWNLOAD, DOWNLOAD]),
        ([START], 0, [DOWNLOAD, START, APT, START]),
        ([START, APT], 0, [DOWNLOAD, START, APT, APT, START]),
        ([START, APT, APT], 1, [DOWNLOAD, START, APT, APT]),
        ([START, START], 1, [DOWNLOAD, START, APT, START]),
    ],
)
def test_what_it_does(tmp_path: Path, fails: list[str], code: int, calls: list[str]) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    for name in ("uv", "sudo"):
        (programs / name).write_text(STAND_IN)
        (programs / name).chmod(0o755)
    (tmp_path / "fails").write_text("".join(f"{one}\n" for one in fails))
    env = {**os.environ, "PATH": f"{programs}:{os.environ['PATH']}", "STATE": str(tmp_path)}
    done = subprocess.run([SCRIPT], env=env, capture_output=True, text=True, check=False)  # noqa: S603
    assert done.returncode == code, done.stderr
    seen = [
        next(known for known in (DOWNLOAD, START, APT) if known in line)
        for line in (tmp_path / "calls").read_text().splitlines()
        if line.startswith(("uv ", "sudo ")) and "dpkg" not in line
    ]
    assert seen == calls


def test_every_installation_has_a_limit() -> None:
    lines = SCRIPT.read_text("utf-8").splitlines()
    commands = [line for line in lines if re.match(r'[^#]*playwright"? install', line)]
    assert len(commands) == 2
    assert all("timeout --kill-after=" in line for line in commands)
