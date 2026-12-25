"""What large blocks leave behind in the threads that held them."""

import subprocess
import sys

import pytest

from speed import WAIT

# Ten threads hold a block at the same time, one after the other some more, and all of them stay.
_CODE = """
import re, sys, threading
from pathlib import Path
from harvester.memory import give_back_large_blocks

def used():
    return int(re.search(r"RssAnon:\\s+(\\d+)", Path("/proc/self/status").read_text())[1]) // 1000

def work():
    for _ in range(3):
        block = b"x" * 18_000_000
        met.wait()
        del block
    met.wait()
    ends.wait()

if sys.argv[1] == "yes":
    give_back_large_blocks()
met, ends = threading.Barrier(11), threading.Event()
before = used()
threads = [threading.Thread(target=work) for _ in range(10)]
for one in threads:
    one.start()
for _ in range(4):
    met.wait()
print(used() - before)
ends.set()
"""


@pytest.mark.skipif(sys.platform != "linux", reason="about the allocator of Linux")
@pytest.mark.parametrize(("gives_back", "least", "most"), [("yes", 0, 20), ("no", 60, 1000)])
def test_threads_keep_no_large_blocks(gives_back: str, least: int, most: int) -> None:
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _CODE, gives_back],
        capture_output=True,
        text=True,
        timeout=WAIT,
        check=True,
    )
    assert least <= int(done.stdout) <= most
