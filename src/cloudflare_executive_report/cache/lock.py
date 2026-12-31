"""Exclusive cache directory lock.

Two layers:

- ``.lock.flock`` is an OS lock (``flock``, ``msvcrt`` on Windows) that serializes
  every run of this version and is released by the OS if a run crashes.
- ``.lock`` is the PID file older versions use. It is still taken (create-exclusive,
  take over only from a dead PID) so mixed versions keep excluding each other.
"""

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

GATE_FILENAME = ".lock.flock"
PID_FILENAME = ".lock"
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


def _open_gate(path: Path) -> int:
    """Open the gate file without following symlinks; it is never written to."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR | nofollow, 0o666)
    except PermissionError:
        # Another user's gate in a shared cache: an OS lock only needs read access
        fd = os.open(str(path), os.O_RDONLY | nofollow)
    # Checked after opening too, since Windows has no O_NOFOLLOW
    try:
        try:
            is_link = stat.S_ISLNK(os.lstat(path).st_mode)
        except FileNotFoundError:
            is_link = False
        if is_link or not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, f"Cache lock path is not a regular file: {path}")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _gate_is_current(fd: int, path: Path) -> bool:
    """True when *fd* is still the regular file at *path* (not deleted or swapped since)."""
    try:
        cur = os.lstat(path)
    except FileNotFoundError:
        return False
    mine = os.fstat(fd)
    if not stat.S_ISREG(cur.st_mode):
        return False
    # Some platforms (Windows on Python 3.11) report no file ID from fstat; can't compare then
    if not cur.st_ino or not mine.st_ino:
        return True
    return (cur.st_dev, cur.st_ino) == (mine.st_dev, mine.st_ino)


def _is_pid_alive_windows(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            # Only "invalid parameter" means no such process; any other failure counts as alive
            return bool(ctypes.get_last_error() != 87)
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    return True


def _is_pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID exists."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        # os.kill terminates the process on Windows, so only query it
        return _is_pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists but we lack permission to signal it.
        return True
    return True


def _read_lock_pid(lock_path: Path) -> int | None:
    """Read the PID stored in the lock file, or None if unreadable."""
    try:
        return int(lock_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _try_steal_stale_lock(lock_path: Path) -> bool:
    """Remove the PID file if its owner is gone; True when the caller should retry."""
    pid = _read_lock_pid(lock_path)
    if pid is None:
        log.warning(
            "Lock file %s exists but has unreadable PID; cannot verify staleness", lock_path
        )
        return False
    # Our own PID can only be a file we failed to remove earlier, since we hold the gate
    if pid != os.getpid() and _is_pid_alive(pid):
        return False
    log.warning("Removing stale lock file %s (PID %d is no longer running)", lock_path, pid)
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _acquire_pid_file(lock_path: Path, deadline: float, wait_seconds: float) -> None:
    stale_checked = False
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            if not stale_checked:
                stale_checked = True
                if _try_steal_stale_lock(lock_path):
                    continue
            if time.monotonic() >= deadline:
                raise CacheLockTimeout(
                    f"Cache lock still held after {wait_seconds}s: {lock_path}"
                ) from None
            time.sleep(0.25)
            continue
        try:
            os.write(fd, str(os.getpid()).encode())
        except OSError:
            # An empty PID file could never be judged stale, so don't leave one behind
            os.close(fd)
            with suppress(OSError):
                lock_path.unlink()
            raise
        os.close(fd)
        return


def _release_pid_file(lock_path: Path) -> None:
    # Only remove our own file, never one another process has since taken over
    if _read_lock_pid(lock_path) == os.getpid():
        with suppress(OSError):
            lock_path.unlink()


@contextmanager
def cache_lock(cache_root: Path, wait_seconds: float = 30.0) -> Generator[None, None, None]:
    """Acquire an exclusive lock on the cache directory."""
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / PID_FILENAME
    deadline = time.monotonic() + wait_seconds
    gate_path = cache_root / GATE_FILENAME
    while True:
        gate_fd = _open_gate(gate_path)
        try:
            # An older version's clean may have deleted the gate; then lock the new one
            if _try_lock(gate_fd):
                if _gate_is_current(gate_fd, gate_path):
                    break
                _unlock(gate_fd)
        except BaseException:
            _unlock(gate_fd)
            os.close(gate_fd)
            raise
        os.close(gate_fd)
        if time.monotonic() >= deadline:
            raise CacheLockTimeout(f"Cache lock still held after {wait_seconds}s: {lock_path}")
        time.sleep(0.25)
    try:
        try:
            _acquire_pid_file(lock_path, deadline, wait_seconds)
            try:
                yield
            finally:
                _release_pid_file(lock_path)
        finally:
            _unlock(gate_fd)
    finally:
        os.close(gate_fd)
