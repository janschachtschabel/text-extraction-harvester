"""``scripts/check_release.py``: what a tag must be before an image or a page is made of it."""

import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

SCRIPT: Final = Path(__file__).parents[1] / "scripts" / "check_release.py"
CHANGELOG: Final = "# Changelog\n\n## [Unreleased]\n\n## [1.0.0] - 2026-12-24\n\n- All.\n"
GIT: Final = shutil.which("git") or "git"


class Repository:
    """A clone, as the workflows have it: the tags, and main as ``origin/main``."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.git("init", "--quiet", "--initial-branch=work")

    def git(self, *arguments: str) -> None:
        identity = ("-c", "user.name=T", "-c", "user.email=t@example.org")
        no_signing = ("-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false")
        subprocess.run(  # noqa: S603
            [GIT, *identity, *no_signing, *arguments],
            cwd=self.folder,
            check=True,
            capture_output=True,
        )

    def commit(
        self, version: str = "1.0.0", locked: str | None = None, changelog: str = CHANGELOG
    ) -> None:
        project = f'[project]\nname = "harvester"\nversion = "{version}"\n'
        lock = (
            '[[package]]\nname = "other"\nversion = "9.9.9"\n\n'
            f'[[package]]\nname = "harvester"\nversion = "{locked or version}"\n'
        )
        (self.folder / "pyproject.toml").write_text(project)
        (self.folder / "uv.lock").write_text(lock)
        (self.folder / "CHANGELOG.md").write_text(changelog)
        self.git("add", ".")
        self.git("commit", "--quiet", "--allow-empty", "-m", "Commit")

    def is_main(self) -> None:
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def check(self, *arguments: str) -> tuple[int, str]:
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-I", str(SCRIPT), *arguments],
            cwd=self.folder,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(tmp_path)


@pytest.mark.parametrize("annotated", [False, True])
def test_a_good_tag(repository: Repository, annotated: bool) -> None:
    repository.commit()
    repository.git("tag", *(("-a", "-m", "Release") if annotated else ()), "v1.0.0")
    # What came later does not count, neither on main nor in the folder.
    repository.commit("1.1.0", changelog="# Changelog\n")
    repository.is_main()
    assert repository.check("v1.0.0") == (0, "v1.0.0 can be released\n")


@pytest.mark.parametrize(
    ("version", "locked", "changelog", "problem"),
    [
        ("1.0.1", "1.0.0", CHANGELOG, r"pyproject\.toml has the version 1\.0\.1"),
        ("1.0.0", "0.9.0", CHANGELOG, r"uv\.lock has the version 0\.9\.0"),
        ("1.0.0", None, "# Changelog\n\n## [Unreleased]\n", r"CHANGELOG\.md has no section"),
        ("1.0.0", None, "## [1.0.0]\n", r"CHANGELOG\.md has no section .* date"),
        ("1.0.0", None, "## [1.0.0] - soon\n", r"CHANGELOG\.md has no section .* date"),
        ("1.0.0", None, "## [1.0.0] - 2026-02-30\n", r"CHANGELOG\.md has no section .* date"),
    ],
)
def test_a_tag_that_does_not_fit_its_commit(
    repository: Repository, version: str, locked: str | None, changelog: str, problem: str
) -> None:
    repository.commit(version, locked, changelog)
    repository.is_main()
    repository.git("tag", "v1.0.0")
    code, said = repository.check("v1.0.0")
    assert code == 1
    assert re.search(problem, said), said
    assert said.count("\n") == 1


def test_a_commit_beside_main(repository: Repository) -> None:
    repository.commit()
    repository.is_main()
    repository.commit()
    repository.git("tag", "v1.0.0")
    assert repository.check("v1.0.0") == (1, "v1.0.0: the commit does not lie on main\n")


def test_every_problem_is_named_at_once(repository: Repository) -> None:
    repository.commit("0.0.1", changelog="# Changelog\n")
    repository.is_main()
    repository.commit("0.0.1", changelog="# Changelog\n")
    repository.git("tag", "v1.0.0")
    assert repository.check("v1.0.0")[1].count("v1.0.0: ") == 4


@pytest.mark.parametrize("tag", ["v1.0", "1.0.0", "v1.0.0-rc.1", "v1.0.0\n", "v01.0.0", "main"])
def test_a_tag_that_is_none_of_a_release(repository: Repository, tag: str) -> None:
    repository.commit()
    repository.is_main()
    code, said = repository.check(tag)
    assert code == 1
    assert "is not a release tag" in said


def test_a_tag_that_does_not_exist(repository: Repository) -> None:
    repository.commit()
    repository.is_main()
    assert repository.check("v1.0.0") == (1, "v1.0.0: there is no such tag\n")


def test_without_a_tag_it_says_how(repository: Repository) -> None:
    code, said = repository.check()
    assert code == 2
    assert "usage" in said
