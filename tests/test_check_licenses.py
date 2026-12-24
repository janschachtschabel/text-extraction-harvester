"""The licence gate finds a GPL distribution."""

import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

SCRIPT: Final = Path(__file__).parents[1] / "scripts" / "check_licenses.py"


def check(folder: Path, licence: str) -> subprocess.CompletedProcess[str]:
    """Run the gate on a folder that holds one installed distribution with this licence."""
    info = folder / "example-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.4\nName: example\nVersion: 1.0\n{licence}\n", "utf-8"
    )
    return subprocess.run(  # noqa: S603
        [sys.executable, SCRIPT, "--path", folder], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "licence",
    [
        "License-Expression: GPL-3.0-or-later",
        "License-Expression: MIT AND AGPL-3.0-only",
        "Classifier: License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
        "License: GPLv2",
    ],
)
def test_a_gpl_distribution_fails(tmp_path: Path, licence: str) -> None:
    result = check(tmp_path, licence)

    assert result.returncode == 1, result.stderr
    assert "ERROR example 1.0: GPL or AGPL licence" in result.stdout


@pytest.mark.parametrize("licence", ["MIT", "MIT OR GPL-2.0-only", "LGPL-3.0-only"])
def test_a_usable_licence_passes(tmp_path: Path, licence: str) -> None:
    result = check(tmp_path, f"License-Expression: {licence}")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "checked 1 distributions: 0 errors" in result.stdout
