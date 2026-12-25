"""The two compose files. The root ``docker-compose.yml`` runs the published image and follows the
rules of Docker panels such as Hostinger's Docker Manager ("Compose from URL" takes only this
file, copies ``.env.example`` to ``.env`` and has no field for variables before the first deploy
works); ``docker-compose.build.yml`` builds the image from a checkout."""

import re
import subprocess
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

ROOT: Final = Path(__file__).parents[1]
ROOT_FILE: Final = ROOT / "docker-compose.yml"
BUILD_FILE: Final = ROOT / "docker-compose.build.yml"
DOCKERFILE: Final = ROOT / "Dockerfile"
TEXT: Final = ROOT_FILE.read_text("utf-8")


def _service(path: Path) -> dict[str, Any]:
    services: dict[str, Any] = yaml.safe_load(path.read_text("utf-8"))["services"]
    assert list(services) == ["harvester"]
    service: dict[str, Any] = services["harvester"]
    return service


def test_the_text_suits_a_web_editor_and_a_deploy_without_variables() -> None:
    events = list(yaml.parse(TEXT))
    assert not [event for event in events if getattr(event, "anchor", None)]
    assert "<<" not in TEXT
    assert "\t" not in TEXT
    assert ":?" not in TEXT, "a required variable aborts the first deploy"
    assert not re.search(r"\$\{[^}]*\$\{", TEXT), "no nested variables"
    assert all(":-" in one for one in re.findall(r"\$\{[^}]*\}", TEXT)), "a default for each"


def test_the_image_is_the_published_one() -> None:
    service = _service(ROOT_FILE)
    assert service["image"] == (
        "ghcr.io/janschachtschabel/text-extraction-harvester:${HARVESTER_VERSION:-latest}"
    )
    assert service["pull_policy"] == "always"  # so a redeploy is an update
    assert service["restart"] == "unless-stopped"
    assert "build" not in service
    assert "env_file" not in service  # it could move DATA_DIR away from the volume


def test_the_example_settings_name_no_version_that_is_not_there() -> None:
    """Whoever enters one gets a deploy that fails, since there is no such image."""
    example = (ROOT / ".env.example").read_text("utf-8")
    assert "\nHARVESTER_VERSION=latest\n" in example
    released = re.findall(
        r"^## \[(.+)\] - \d{4}-", (ROOT / "CHANGELOG.md").read_text("utf-8"), re.MULTILINE
    )
    # Three numbers and no fourth, which would be an address.
    named = re.findall(r"(?<![\d.])\d+\.\d+\.\d+(?![\d.]*\d)", example)
    assert set(named) <= set(released)


def test_data_is_in_a_named_volume() -> None:
    service = _service(ROOT_FILE)
    assert service["volumes"] == ["data:/data"]
    assert yaml.safe_load(TEXT)["volumes"] == {"data": {}}


def test_only_the_public_port_is_published() -> None:
    assert _service(ROOT_FILE)["ports"] == ["${HARVESTER_PORT:-8090}:8080"]


def test_the_network_is_created_when_it_is_missing() -> None:
    assert yaml.safe_load(TEXT)["networks"] == {
        "default": {"name": "${TRAEFIK_NETWORK:-text-extraction-harvester-web}"}
    }


def test_traefik_routes_the_domain() -> None:
    router = "traefik.http.routers.${TRAEFIK_ROUTER:-text-extraction-harvester}"
    service = "traefik.http.services.${TRAEFIK_ROUTER:-text-extraction-harvester}"
    assert _service(ROOT_FILE)["labels"] == [
        "traefik.enable=true",
        "traefik.docker.network=${TRAEFIK_NETWORK:-text-extraction-harvester-web}",
        f"{router}.rule=Host(`${{DOMAIN:-}}`)",
        f"{router}.entrypoints=${{TRAEFIK_ENTRYPOINT:-websecure}}",
        f"{router}.tls.certresolver=${{TRAEFIK_CERTRESOLVER:-letsencrypt}}",
        f"{service}.loadbalancer.server.port=8080",
    ]


@pytest.mark.parametrize("path", [ROOT_FILE, BUILD_FILE], ids=["root", "build"])
def test_the_container_is_hardened(path: Path) -> None:
    service = _service(path)
    assert service["read_only"] is True
    assert service["tmpfs"] == ["/tmp"]  # noqa: S108
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["stop_grace_period"] == "30s"
    assert "9090/ready" in " ".join(service["healthcheck"]["test"])


@pytest.mark.parametrize("path", [ROOT_FILE, BUILD_FILE], ids=["root", "build"])
def test_the_memory_has_a_limit(path: Path) -> None:
    """Else a small server would stop whatever is largest, such as the worker beside it."""
    assert _service(path)["mem_limit"] == "${HARVESTER_MEMORY:-1g}"


def test_the_build_file_differs_only_in_the_image() -> None:
    """So a check of the build file holds for the root file as well."""
    root, build = _service(ROOT_FILE), _service(BUILD_FILE)
    assert build.pop("build") == "."
    assert build.pop("image") == "text-extraction-harvester:dev"
    for key in ("image", "pull_policy", "labels"):
        del root[key]
    assert build == root


def test_the_image_gives_the_volume_to_its_user() -> None:
    """A new named volume takes the owner of the image's folder at its mount point."""
    runtime = DOCKERFILE.read_text("utf-8").split(" AS runtime\n", 1)[1]
    assert "install -d -o 10001 -g 10001 /data" in runtime
    assert "DATA_DIR=/data" in runtime
    assert "\nUSER 10001\n" in runtime


def test_the_scripts_of_the_image_check_can_run() -> None:
    for script in (ROOT / "tests" / "image").glob("*.sh"):
        subprocess.run(["bash", "-n", script], check=True)  # noqa: S603, S607
        assert script.stat().st_mode & 0o100, f"{script.name} is not executable"
