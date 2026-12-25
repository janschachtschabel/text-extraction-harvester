"""Give the memory of large blocks back to the system as soon as they are free.

The allocator of Linux keeps up to 64 MB for each thread that once held a large block, such as an
uploaded file or the answer of a worker, since it takes one more as likely. With forty threads that
is more than the whole container may use, though nothing is in work any more.
"""

import ctypes
from typing import Final

_M_TRIM_THRESHOLD: Final = -1  # from malloc.h
_M_MMAP_THRESHOLD: Final = -3
_LARGE: Final = 1 << 20  # bytes; from here on a block is taken from the system and given back


def give_back_large_blocks() -> None:
    """For the start of the process. Without effect where the C library does not know it."""
    try:
        mallopt = ctypes.CDLL(None).mallopt
    except (OSError, AttributeError):  # not glibc
        return
    # Setting them ends that the allocator raises them by itself.
    mallopt(_M_MMAP_THRESHOLD, _LARGE)
    mallopt(_M_TRIM_THRESHOLD, _LARGE)
