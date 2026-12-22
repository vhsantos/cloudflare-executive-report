"""Exclusive cache directory lock (.lock)."""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path

log = logging.getLogger(__name__)


class CacheLockTimeout(Exception):
    pass


def _try_lock(fd: int) -> bool:
    """Take a non-blocking exclusive OS lock on *fd*; False when another process holds it."""
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    with suppress(OSError):
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def cache_lock(cache_root: Path, wait_seconds: float = 30.0) -> Generator[None, None, None]:
    """Acquire an exclusive lock on the cache directory.

    The OS releases the lock when the holder exits or crashes, so a leftover
    ``.lock`` file never blocks later runs. The holder's PID is written to the
    file for troubleshooting only.
    """
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / ".lock"
    deadline = time.monotonic() + wait_seconds
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise CacheLockTimeout(f"Cache lock still held after {wait_seconds}s: {lock_path}")
            time.sleep(0.25)
        # The PID is only for troubleshooting, so never fail the run over writing it
        with suppress(OSError):
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, str(os.getpid()).encode())
        try:
            yield
        finally:
            # Keep the file: deleting a locked file lets a new run lock a different inode
            _unlock(fd)
    finally:
        os.close(fd)
