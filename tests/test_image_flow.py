"""The HTTP part of ``tests/image/check_image.sh`` against the real process, so a changed form
fails here and not only in the workflow that builds the image. As there, the last round follows a
backup and its restore."""

import subprocess
from pathlib import Path
from typing import Final

from processes import HARVESTER, environment, running, wait_for

FLOW: Final = Path(__file__).parent / "image" / "http_flow.sh"


def test_the_flow_of_the_image_check(tmp_path: Path) -> None:
    env = environment(DATA_DIR=str(tmp_path / "data"))

    def admin(*arguments: str) -> str:
        done = subprocess.run(  # noqa: S603
            [str(HARVESTER.with_name("harvester-admin")), *arguments],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    def flow(step: str) -> None:
        with (tmp_path / "log").open("w") as log, running(env, log):
            wait_for(env["INTERNAL_PORT"], "/ready", 200, 15)
            origin = f"http://127.0.0.1:{env['PUBLIC_PORT']}"
            done = subprocess.run(  # noqa: S603
                [FLOW, step, origin, tmp_path], capture_output=True, text=True, check=False
            )
        assert (done.returncode, done.stderr) == (0, "")
        assert done.stdout == f"http_flow: {step} ok\n"

    flow("first")
    flow("again")
    admin("restore", admin("backup"))
    flow("again")
