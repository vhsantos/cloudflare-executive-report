"""Exclusive cache directory lock (.lock)."""

from __future__ import annotations

import errno
import logging
import os
import stat
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path

log = logging.getLogger(__name__)

_CONTENTION_ERRNOS = frozenset(
    {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)}
)


class CacheLockTimeout(Exception):
    pass


def _try_lock(fd: int) -> bool:
    """Take a non-blocking exclusive OS lock; False only when another holder has it."""
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno in _CONTENTION_ERRNOS:
            return False
        raise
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


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _open_lock_file(lock_path: Path) -> tuple[int, bool]:
    """Open the lock file without following symlinks; return (fd, writable)."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | nofollow, 0o666)
        writable = True
    except PermissionError:
        # Another user's lock file in a shared cache: locking only needs read access
        fd = os.open(str(lock_path), os.O_RDONLY | nofollow)
        writable = False
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, f"Cache lock path is not a regular file: {lock_path}")
    return fd, writable


def _still_current(fd: int, lock_path: Path) -> bool:
    """True when *fd* is still the file at *lock_path* (an old version may have deleted it)."""
    try:
        cur = os.stat(lock_path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    mine = os.fstat(fd)
    return (cur.st_dev, cur.st_ino) == (mine.st_dev, mine.st_ino)


def _held_by_old_version(fd: int) -> bool:
    """True when the file names another live process: an older version that locks by PID only."""
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        content = os.read(fd, 64).decode("utf-8", "replace").strip()
    except OSError:
        return False
    if not content.isdigit():
        return False
    pid = int(content)
    return pid != os.getpid() and _is_pid_alive(pid)


@contextmanager
def cache_lock(cache_root: Path, wait_seconds: float = 30.0) -> Generator[None, None, None]:
    """Acquire an exclusive lock on the cache directory.

    The OS releases the lock when the holder exits or crashes. The holder's PID
    is still written to ``.lock`` and the file removed on release, so older
    versions that lock by PID file keep working alongside this one.
    """
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / ".lock"
    deadline = time.monotonic() + wait_seconds
    while True:
        fd, writable = _open_lock_file(lock_path)
        acquired = False
        try:
            if _try_lock(fd) and _still_current(fd, lock_path) and not _held_by_old_version(fd):
                acquired = True
            else:
                _unlock(fd)
        finally:
            if not acquired:
                os.close(fd)
        if acquired:
            break
        if time.monotonic() >= deadline:
            raise CacheLockTimeout(f"Cache lock still held after {wait_seconds}s: {lock_path}")
        time.sleep(0.25)
    try:
        if writable:
            # The PID is only for troubleshooting, so never fail the run over writing it
            with suppress(OSError):
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, str(os.getpid()).encode())
        try:
            yield
        finally:
            # Remove it while still locked; waiters on this inode see it is gone and retry
            with suppress(OSError):
                lock_path.unlink()
            _unlock(fd)
    finally:
        os.close(fd)
