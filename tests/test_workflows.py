"""The workflows pin every action to a commit and push an image only after its check."""

import re
from pathlib import Path
from typing import Any, Final

import yaml

FOLDER: Final = Path(__file__).parents[1] / ".github" / "workflows"
_USES: Final = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S.*?)\s*$", re.MULTILINE)
_PINNED: Final = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
PUSHES: Final = "github.event_name != 'pull_request'"


def _load(name: str) -> dict[Any, Any]:
    workflow: dict[Any, Any] = yaml.safe_load((FOLDER / name).read_text("utf-8"))
    return workflow


def _commands(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_every_action_is_pinned_to_a_commit() -> None:
    uses = [
        (path.name, line)
        for path in sorted(FOLDER.glob("*.yml"))
        for line in _USES.findall(path.read_text("utf-8"))
    ]
    assert {name for name, _ in uses} == {"ci.yml", "image.yml", "release.yml"}
    assert [one for one in uses if not _PINNED.fullmatch(one[1])] == []


def test_ci_runs_every_check() -> None:
    workflow = _load("ci.yml")
    assert workflow["permissions"] == {"contents": "read"}
    jobs = {name: _commands(job) for name, job in workflow["jobs"].items()}
    assert jobs.keys() == {"ci", "browser", "compose"}
    for command in (
        "uv sync --locked",
        "ruff check .",
        "ruff format --check .",
        "uv run mypy",
        "pytest -q",
        "check_licenses.py --lock uv.lock",
    ):
        assert command in jobs["ci"]
    assert "playwright install --with-deps --only-shell chromium" in jobs["browser"]
    assert "pytest -m browser -q" in jobs["browser"]
    assert jobs["compose"].count("docker compose config -q") == 2
    assert "cp .env.example .env" in jobs["compose"]


def test_a_pull_request_builds_and_checks_but_cannot_push() -> None:
    workflow = _load("image.yml")
    assert workflow["permissions"] == {"contents": "read"}
    check = workflow["jobs"]["image"]
    assert "if" not in check
    assert "permissions" not in check
    assert "tests/image/check_image.sh" in _commands(check)
    assert "docker/login-action" not in str(check)
    for name in ("push", "publish"):
        assert workflow["jobs"][name]["if"] == PUSHES
        assert workflow["jobs"][name]["permissions"] == {"contents": "read", "packages": "write"}


def test_an_image_is_published_only_after_its_check_and_for_both_platforms() -> None:
    jobs = _load("image.yml")["jobs"]
    assert jobs["push"]["needs"] == "image"
    assert jobs["publish"]["needs"] == "push"
    matrix = jobs["push"]["strategy"]["matrix"]["include"]
    assert {one["arch"] for one in matrix} == {"amd64", "arm64"}
    assert jobs["push"]["outputs"].keys() == {"amd64", "arm64"}


def test_latest_comes_only_from_main() -> None:
    (meta,) = [step for step in _load("image.yml")["jobs"]["publish"]["steps"] if "id" in step]
    assert meta["with"]["flavor"] == "latest=false"
    on_main = "enable=${{ github.ref == 'refs/heads/main' }}"
    assert meta["with"]["tags"].split() == [
        *f"type=raw,value=latest,{on_main}".split(),
        *f"type=sha,prefix=sha-,format=short,{on_main}".split(),
        "type=semver,pattern={{version}}",
        "type=semver,pattern={{major}}.{{minor}}",
    ]
