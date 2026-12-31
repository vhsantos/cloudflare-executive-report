import errno
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cloudflare_executive_report.cache import lock as lock_module
from cloudflare_executive_report.cache.lock import CacheLockTimeout, cache_lock

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="needs fcntl / unprivileged symlinks"
)


def test_cache_lock_basic(tmp_path: Path):
    """The PID file holds our PID while locked and is removed on release."""
    lock_path = tmp_path / ".lock"

    with cache_lock(tmp_path):
        assert int(lock_path.read_text().strip()) == os.getpid()

    assert not lock_path.exists()
    # The OS-lock gate file stays; it is never written to
    assert (tmp_path / ".lock.flock").exists()
    with cache_lock(tmp_path, wait_seconds=0.1):
        pass


def test_cache_lock_contention(tmp_path: Path):
    """A second lock in the same process times out while the first is held."""
    with cache_lock(tmp_path), pytest.raises(CacheLockTimeout):  # noqa: SIM117
        with cache_lock(tmp_path, wait_seconds=0.1):
            pass


def test_cache_lock_stale_recovery(tmp_path: Path):
    """A PID file left by a dead process is taken over quickly."""
    lock_path = tmp_path / ".lock"
    lock_path.write_text("999999")

    start_time = time.monotonic()
    with cache_lock(tmp_path, wait_seconds=1.0):
        assert int(lock_path.read_text().strip()) == os.getpid()

    assert time.monotonic() - start_time < 0.5
    assert not lock_path.exists()


def test_cache_lock_released_after_exception(tmp_path: Path):
    with pytest.raises(RuntimeError), cache_lock(tmp_path):
        raise RuntimeError("boom")
    with cache_lock(tmp_path, wait_seconds=0.1):
        pass


def test_cache_lock_waits_for_old_version_pid_lock(tmp_path: Path):
    """A live PID written by an older version (PID file only) still blocks us."""
    (tmp_path / ".lock").write_text(str(os.getppid()))
    with pytest.raises(CacheLockTimeout), cache_lock(tmp_path, wait_seconds=0.3):
        pass
    # Never remove a PID file that is not ours
    assert (tmp_path / ".lock").read_text() == str(os.getppid())


def test_cache_lock_release_keeps_file_taken_over_by_another_process(tmp_path: Path):
    with cache_lock(tmp_path):
        (tmp_path / ".lock").write_text(str(os.getppid()))
    assert (tmp_path / ".lock").read_text() == str(os.getppid())


@posix_only
def test_cache_lock_refuses_symlinked_gate(tmp_path: Path):
    target = tmp_path / "precious.txt"
    target.write_text("keep me")
    (tmp_path / ".lock.flock").symlink_to(target)
    with pytest.raises(OSError), cache_lock(tmp_path, wait_seconds=0.1):
        pass
    assert target.read_text() == "keep me"


@posix_only
def test_cache_lock_symlinked_pid_file_is_not_overwritten(tmp_path: Path):
    target = tmp_path / "precious.txt"
    target.write_text("keep me")
    (tmp_path / ".lock").symlink_to(target)
    with pytest.raises(CacheLockTimeout), cache_lock(tmp_path, wait_seconds=0.3):
        pass
    assert target.read_text() == "keep me"


@posix_only
def test_cache_lock_reports_real_os_errors(tmp_path: Path, monkeypatch):
    """Errors other than contention must surface instead of looking like a busy lock."""
    import fcntl

    def boom(fd, op):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", boom)
    with pytest.raises(OSError, match="No locks available"), cache_lock(tmp_path, wait_seconds=5):
        pass


def test_cache_lock_held_by_other_process_until_it_dies(tmp_path: Path):
    """Another process holding the lock blocks us; once it is killed we take over."""
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time; from pathlib import Path; "
            "from cloudflare_executive_report.cache.lock import cache_lock; "
            "cm = cache_lock(Path(sys.argv[1])); cm.__enter__(); "
            "print('locked', flush=True); time.sleep(60)",
            str(tmp_path),
        ],
        stdout=subprocess.PIPE,
        text=True,
        # Make the child import the same package copy as this test run
        env={**os.environ, "PYTHONPATH": str(Path(lock_module.__file__).parents[2])},
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(CacheLockTimeout), cache_lock(tmp_path, wait_seconds=0.3):
            pass
    finally:
        holder.kill()
        holder.wait()
    with cache_lock(tmp_path, wait_seconds=2.0):
        assert int((tmp_path / ".lock").read_text().strip()) == os.getpid()


def test_cache_lock_pid_write_failure_leaves_no_file(tmp_path: Path, monkeypatch):
    def full(fd, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(lock_module.os, "write", full)
    with pytest.raises(OSError, match="No space left"), cache_lock(tmp_path, wait_seconds=1):
        pass
    monkeypatch.undo()
    assert not (tmp_path / ".lock").exists()
    with cache_lock(tmp_path, wait_seconds=0.5):
        pass


@posix_only
def test_cache_lock_refuses_symlinked_gate_without_nofollow(tmp_path: Path, monkeypatch):
    target = tmp_path / "precious.txt"
    target.write_text("keep me")
    (tmp_path / ".lock.flock").symlink_to(target)
    monkeypatch.delattr(lock_module.os, "O_NOFOLLOW")
    with pytest.raises(OSError, match="not a regular file"), cache_lock(tmp_path, wait_seconds=0.1):
        pass


def test_cache_lock_relocks_when_gate_was_replaced(tmp_path: Path, monkeypatch):
    """If an older clean deleted the gate we locked, lock the new file instead."""
    real = lock_module._gate_is_current
    calls = {"n": 0}

    def flaky(fd, path):
        calls["n"] += 1
        return False if calls["n"] == 1 else real(fd, path)

    monkeypatch.setattr(lock_module, "_gate_is_current", flaky)
    with cache_lock(tmp_path, wait_seconds=2.0):
        assert calls["n"] == 2


def test_cache_lock_gate_identity_detects_deleted_file(tmp_path: Path):
    gate = tmp_path / ".lock.flock"
    fd = lock_module._open_gate(gate)
    try:
        assert lock_module._gate_is_current(fd, gate)
        gate.unlink()
        gate.write_text("")
        assert not lock_module._gate_is_current(fd, gate)
    finally:
        os.close(fd)


def test_cache_lock_takes_over_own_leftover_pid_file(tmp_path: Path):
    """A .lock with our own PID (a failed earlier unlink) must not block us."""
    (tmp_path / ".lock").write_text(str(os.getpid()))
    with cache_lock(tmp_path, wait_seconds=0.3):
        pass
    assert not (tmp_path / ".lock").exists()


def test_cache_lock_identity_check_error_releases_gate(tmp_path: Path, monkeypatch):
    """An error while checking the gate must not leave it locked for later attempts."""

    def broken(fd, path):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(lock_module, "_gate_is_current", broken)
    with pytest.raises(OSError, match="I/O error"), cache_lock(tmp_path, wait_seconds=1):
        pass
    monkeypatch.undo()
    with cache_lock(tmp_path, wait_seconds=0.5):
        pass


def test_open_gate_closes_fd_when_check_fails(tmp_path: Path, monkeypatch):
    closed: list[int] = []
    real_close = os.close

    def track_close(fd):
        closed.append(fd)
        real_close(fd)

    def broken_lstat(path, *a, **k):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(lock_module.os, "close", track_close)
    monkeypatch.setattr(lock_module.os, "lstat", broken_lstat)
    with pytest.raises(OSError, match="I/O error"):
        lock_module._open_gate(tmp_path / ".lock.flock")
    assert len(closed) == 1


def test_is_pid_alive_never_signals_on_windows(monkeypatch):
    """On Windows os.kill would terminate the process, so it must not be called."""
    calls: list[int] = []
    monkeypatch.setattr(lock_module.sys, "platform", "win32")
    monkeypatch.setattr(lock_module, "_is_pid_alive_windows", lambda pid: calls.append(pid) or True)
    monkeypatch.setattr(lock_module.os, "kill", lambda *a: pytest.fail("os.kill called"))
    assert lock_module._is_pid_alive(1234) is True
    assert calls == [1234]


def test_gate_identity_assumed_when_platform_reports_no_file_id(tmp_path: Path, monkeypatch):
    gate = tmp_path / ".lock.flock"
    fd = lock_module._open_gate(gate)
    real_fstat = os.fstat

    class NoIno:
        def __init__(self, st):
            self.st_mode, self.st_dev, self.st_ino = st.st_mode, st.st_dev, 0

    try:
        monkeypatch.setattr(lock_module.os, "fstat", lambda f: NoIno(real_fstat(f)))
        assert lock_module._gate_is_current(fd, gate)
    finally:
        monkeypatch.undo()
        os.close(fd)
