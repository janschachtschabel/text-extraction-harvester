"""The workflows pin every action to a commit and publish only what every check has passed."""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Final

import yaml

ROOT: Final = Path(__file__).parents[1]
FOLDER: Final = ROOT / ".github" / "workflows"
IMAGE_TESTS: Final = ROOT / "tests" / "image"
_USES: Final = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S.*?)\s*$", re.MULTILINE)
_PINNED: Final = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
PUSHES: Final = "github.event_name != 'pull_request'"
ON_MAIN: Final = "github.ref == 'refs/heads/main'"


def _load(name: str) -> dict[Any, Any]:
    workflow: dict[Any, Any] = yaml.safe_load((FOLDER / name).read_text("utf-8"))
    return workflow


def _triggers(name: str) -> dict[str, Any]:
    triggers: dict[str, Any] = _load(name)[True]  # YAML reads the key `on` as True
    return triggers


def _image_steps() -> dict[str, dict[str, Any]]:
    return {step.get("name"): step for step in _load("image.yml")["jobs"]["image"]["steps"]}


def _commands(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_every_action_is_pinned_to_a_commit() -> None:
    uses = [
        (path.name, line)
        for path in sorted(FOLDER.glob("*.yml"))
        for line in _USES.findall(path.read_text("utf-8"))
    ]
    assert {name for name, _ in uses} == {"ci.yml", "evaluate.yml", "image.yml", "release.yml"}
    own = ("image.yml", "./.github/workflows/ci.yml")  # of the same commit
    assert [one for one in uses if not _PINNED.fullmatch(one[1])] == [own]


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
    assert "scripts/install_chromium.sh" in jobs["browser"]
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


def test_the_checks_run_once_for_a_pull_request_and_once_for_a_push() -> None:
    """On its own for a pull request; for main and tags as a part of ``image``, which needs it."""
    assert _triggers("ci.yml").keys() == {"pull_request", "workflow_call"}
    assert _triggers("image.yml") == {
        "push": {"branches": ["main"], "tags": ["v*.*.*"]},
        "pull_request": None,
    }
    checks = _load("image.yml")["jobs"]["checks"]
    assert checks == {"if": PUSHES, "uses": "./.github/workflows/ci.yml"}


def test_an_image_is_published_only_after_every_check_and_for_both_platforms() -> None:
    jobs = _load("image.yml")["jobs"]
    # One that fails or is skipped skips what needs it, unless a condition asks for its status.
    assert set(jobs["push"]["needs"]) == {"checks", "tag", "image"}
    assert jobs["publish"]["needs"] == "push"
    assert jobs["tag"]["if"] == PUSHES
    for job in jobs.values():
        assert "continue-on-error" not in str(job)
        assert not re.search(r"always\(|failure\(|cancelled\(", str(job))
    matrix = jobs["push"]["strategy"]["matrix"]["include"]
    assert {one["arch"] for one in matrix} == {"amd64", "arm64"}
    assert jobs["push"]["outputs"].keys() == {"amd64", "arm64"}


def test_a_tag_is_checked_before_anything_is_pushed() -> None:
    checkout, check = _load("image.yml")["jobs"]["tag"]["steps"]
    assert checkout["with"]["fetch-depth"] == 0  # to see whether the commit lies on main
    assert check["if"] == "github.ref_type == 'tag'"
    assert check["run"] == 'python3 scripts/check_release.py "$TAG"'
    assert check["env"] == {"TAG": "${{ github.ref_name }}"}


def test_the_update_from_what_is_published_is_tried() -> None:
    steps = _image_steps()
    latest = steps["Update from the published latest"]
    release = steps["Update from the newest release"]
    for step in (latest, release):
        assert step["if"] == "github.ref_type != 'tag'"
        assert "tests/image/upgrade_flow.sh" in step["run"]
        assert '"$CHECK_TAG"' in step["run"]
        # What is published cannot be repaired, if that keeps the repair from being published.
        assert "|| code=$?" in step["run"]
        assert "code == 3" in step["run"]
        assert "::warning::" in step["run"]
        assert 'exit "$code"' in step["run"]
    assert '"$IMAGE:latest"' in latest["run"]
    assert "--exclude-pre-releases" in release["run"]  # those before 1.0.0


def test_the_backup_before_an_update_is_tried_with_an_image_that_never_changes() -> None:
    """``latest`` mostly has the same database as the new image, so it would prove nothing."""
    step = _image_steps()["Update that changes the database, and back"]
    assert "if" not in step
    old = re.search(r"\bold=\"\$IMAGE:sha-[0-9a-f]{7}\"", step["run"])
    assert old
    assert 'tests/image/upgrade_flow.sh "$old" "$CHECK_TAG" changed' in step["run"]
    assert "code" not in step["run"]  # this one stays red: another image can be named here


# Stands for Docker in upgrade_flow.sh: an image named broken does not run, the database of an
# image is the part behind its colon, and only an update that changes it writes a backup.
_DOCKER: Final = """#!/usr/bin/env bash
cd "$(dirname "$0")"
case "$1" in
  run)
    [[ "$*" != *broken* ]] || exit 1
    if [[ "$*" == *restore* ]]; then exit; fi
    new="${!#}"
    if [[ -e volume && "$(cat volume)" != "${new#*:}" ]]; then touch backup; fi
    echo "${new#*:}" > volume ;;
  exec)
    case "$*" in
      *backups*) if [[ -e backup ]]; then echo /data/backups/before-update-1.tar.gz; fi ;;
      *sqlite3*) cat volume ;;
    esac ;;
  port) echo 127.0.0.1:1 ;;
esac
"""


def _upgrade(folder: Path, *arguments: str, flow: str = "exit 0") -> tuple[int, str]:
    folder.mkdir()
    shutil.copy(IMAGE_TESTS / "upgrade_flow.sh", folder)
    for name, text in (("docker", _DOCKER), ("http_flow.sh", f"#!/usr/bin/env bash\n{flow}\n")):
        (folder / name).write_text(text)
        (folder / name).chmod(0o755)
    done = subprocess.run(  # noqa: S603
        [folder / "upgrade_flow.sh", *arguments],
        env={"PATH": f"{folder}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def test_an_old_image_that_fails_is_told_from_a_new_one(tmp_path: Path) -> None:
    assert _upgrade(tmp_path / "same", "old:1", "new:1") == (
        0,
        "upgrade_flow: old:1 to new:1 ok, the database stays at 1\n",
    )
    code, said = _upgrade(tmp_path / "changed", "old:1", "new:2", "changed")
    assert (code, "from 1 to 2" in said) == (0, True)

    assert _upgrade(tmp_path / "old", "broken:1", "new:1")[0] == 3
    assert _upgrade(tmp_path / "forms", "old:1", "new:1", flow='[[ "$1" != first ]]')[0] == 3
    assert _upgrade(tmp_path / "new", "old:1", "broken:1")[0] == 1
    assert _upgrade(tmp_path / "lost", "old:1", "new:1", flow='[[ "$1" != again ]]')[0] == 1


def test_an_update_that_was_to_change_the_database_must_do_so(tmp_path: Path) -> None:
    code, said = _upgrade(tmp_path / "flow", "old:1", "new:1", "changed")
    assert (code, "the database stays at 1" in said) == (1, True)


def test_every_image_knows_its_commit() -> None:
    """Shown beside the version. In both builds alike, so the second one is the first one."""
    jobs = _load("image.yml")["jobs"]
    given = [
        step["with"].get("build-args")
        for name in ("image", "push")
        for step in jobs[name]["steps"]
        if "docker/build-push-action@" in step.get("uses", "")
    ]
    assert given == ["HARVESTER_COMMIT=${{ github.sha }}"] * 2
    assert _image_steps()["Check the image"]["env"] == {"COMMIT": "${{ github.sha }}"}
    runtime = (ROOT / "Dockerfile").read_text("utf-8").split(" AS runtime\n")[1]
    assert "ARG HARVESTER_COMMIT\nENV HARVESTER_COMMIT=$HARVESTER_COMMIT\n" in runtime


def test_a_release_page_needs_the_image_of_its_own_commit() -> None:
    """If a tag is set again on another commit, the old image is still there for a while."""
    (job,) = _load("release.yml")["jobs"].values()
    names = [step.get("name") for step in job["steps"]]
    steps = {step.get("name"): step for step in job["steps"]}
    wait = steps["Wait for the image"]["run"]
    assert "org.opencontainers.image.revision" in wait
    assert 'git rev-parse "refs/tags/$TAG^{commit}"' in wait
    check = steps["Check the published image"]["run"]
    assert "git worktree add" in check  # with the forms of the tag, not those of main
    assert "tests/image/check_image.sh" in check
    assert (
        names.index("Wait for the image")
        < names.index("Check the published image")
        < names.index("Create or update the release page")
    )


def test_a_clean_machine_installs_what_was_published_on_main() -> None:
    job = _load("image.yml")["jobs"]["clean-machine"]
    assert job["needs"] == "publish"
    assert job["if"] == ON_MAIN
    assert "permissions" not in job
    assert "login" not in str(job)  # like anybody
    assert _commands(job).strip() == "tests/image/clean_machine.sh"


def test_the_clean_machine_takes_the_commands_of_the_guide() -> None:
    done = subprocess.run(  # noqa: S603
        [IMAGE_TESTS / "clean_machine.sh", "commands"], capture_output=True, text=True, check=True
    )
    raw = "https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main"
    assert done.stdout.splitlines() == [
        "mkdir text-extraction-harvester && cd text-extraction-harvester",
        f"curl -fsSLO {raw}/docker-compose.yml",
        f"curl -fsSL {raw}/.env.example -o .env",
        "docker compose up -d --wait",
    ]


def test_the_image_is_checked_with_the_memory_of_the_compose_file() -> None:
    given = {
        found
        for name in ("check_image.sh", "upgrade_flow.sh")
        for found in re.findall(r"--memory (\S+)", (IMAGE_TESTS / name).read_text("utf-8"))
    }
    assert given == {"1g"}
    compose = (ROOT / "docker-compose.yml").read_text("utf-8")
    assert set(re.findall(r"\$\{HARVESTER_MEMORY:-(\w+)\}", compose)) <= given


def test_the_scripts_of_the_workflows_are_valid_and_can_be_run() -> None:
    scripts = [*IMAGE_TESTS.glob("*.sh"), ROOT / "scripts" / "install_chromium.sh"]
    assert len(scripts) == 5
    for script in scripts:
        assert script.stat().st_mode & 0o111, script
        subprocess.run(["bash", "-n", script], check=True)  # noqa: S603, S607


def test_only_the_installation_of_the_browser_is_tried_again() -> None:
    steps = _load("ci.yml")["jobs"]["browser"]["steps"]
    (cache,) = [step for step in steps if "actions/cache@" in step.get("uses", "")]
    assert cache["with"]["path"] == "~/.cache/ms-playwright"
    assert "hashFiles('uv.lock')" in cache["with"]["key"]
    names = [step.get("run", step.get("uses")) for step in steps]
    assert names.index("scripts/install_chromium.sh") > names.index(cache["uses"])
    (tests,) = [step for step in steps if "pytest" in step.get("run", "")]
    assert tests["run"] == "uv run pytest -m browser -q"
    assert tests["timeout-minutes"] == 15


def test_a_real_model_is_only_asked_by_hand() -> None:
    workflow = _load("evaluate.yml")
    assert _triggers("evaluate.yml").keys() == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["environment"] == "evaluation"
    assert set(job["strategy"]["matrix"]["what"]) == {"selection", "chat"}
    assert job["strategy"]["fail-fast"] is False
    with_key = [step for step in job["steps"] if "secrets.LLM_KEY }}" in str(step)]
    assert [step["name"] for step in with_key] == ["Evaluate"]
    commands = _commands(job)
    assert "${{" not in commands  # what somebody typed never becomes a part of the script
    assert "scripts/evaluate_selection.py" in commands
    assert "--chat" in commands
    assert "secrets.LLM_KEY" not in "".join(
        path.read_text("utf-8") for path in FOLDER.glob("*.yml") if path.name != "evaluate.yml"
    )


def test_latest_comes_only_from_main() -> None:
    (meta,) = [step for step in _load("image.yml")["jobs"]["publish"]["steps"] if "id" in step]
    assert meta["with"]["flavor"] == "latest=false"
    on_main = f"enable=${{{{ {ON_MAIN} }}}}"
    assert meta["with"]["tags"].split() == [
        *f"type=raw,value=latest,{on_main}".split(),
        *f"type=sha,prefix=sha-,format=short,{on_main}".split(),
        "type=semver,pattern={{version}}",
        "type=semver,pattern={{major}}.{{minor}}",
    ]
