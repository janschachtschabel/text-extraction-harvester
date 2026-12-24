"""Check that a tag may become a release: ``python scripts/check_release.py <vX.Y.Z>``.

The tag names the version of ``pyproject.toml`` and ``uv.lock``, the changelog has a section with a
date for it, and its commit lies on main. All of that is read from the commit of the tag, not from
the folder. The workflows ``image`` and ``release`` run it before they publish anything; the clone
needs the tag and ``origin/main`` with their history. Exit code 1 with a line for every problem.
Standard library only, so the runner's Python is enough.
"""

import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from datetime import date

_NUMBER = r"(?:0|[1-9]\d*)"
_TAG = re.compile(rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}", re.ASCII)


def _git(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["git", *arguments],  # noqa: S607
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


def _file(commit: str, path: str) -> str:
    found = _git("show", f"{commit}:{path}")
    found.check_returncode()
    return found.stdout


def _has_section(changelog: str, version: str) -> bool:
    """Whether there is a heading ``## [version] - YYYY-MM-DD`` with a day that exists."""
    heading = rf"^## \[{re.escape(version)}\] - (\d{{4}}-\d{{2}}-\d{{2}})$"
    found = re.search(heading, changelog, re.ASCII | re.MULTILINE)
    try:
        return found is not None and bool(date.fromisoformat(found[1]))
    except ValueError:
        return False


def problems(tag: str) -> Iterator[str]:
    if not _TAG.fullmatch(tag):
        yield "this is not a release tag, which looks like v1.2.3"
        return
    version = tag.removeprefix("v")
    found = _git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    if found.returncode:
        yield "there is no such tag"
        return
    commit = found.stdout.strip()
    project = tomllib.loads(_file(commit, "pyproject.toml"))["project"]
    if project["version"] != version:
        yield f"pyproject.toml has the version {project['version']}"
    packages = tomllib.loads(_file(commit, "uv.lock"))["package"]
    (locked,) = (one["version"] for one in packages if one["name"] == project["name"])
    if locked != version:
        yield f"uv.lock has the version {locked}"
    if not _has_section(_file(commit, "CHANGELOG.md"), version):
        yield f"CHANGELOG.md has no section for {version} with a date"
    if _git("merge-base", "--is-ancestor", commit, "refs/remotes/origin/main").returncode:
        yield "the commit does not lie on main"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: check_release.py <vX.Y.Z>", file=sys.stderr)
        return 2
    tag = argv[0]
    found = [f"{tag}: {problem}" for problem in problems(tag)]
    if found:
        print("\n".join(found), file=sys.stderr)
        return 1
    print(f"{tag} can be released")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
