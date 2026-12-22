import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cloudflare_executive_report.cache import lock as lock_module
from cloudflare_executive_report.cache.lock import CacheLockTimeout, cache_lock


def test_cache_lock_basic(tmp_path: Path):
    """Test that we can acquire and release the lock."""
    lock_path = tmp_path / ".lock"

    with cache_lock(tmp_path):
        assert lock_path.exists()
        # Verify PID is in the file
        pid = int(lock_path.read_text().strip())
        assert pid == os.getpid()

    # The file is kept on purpose; the lock itself is released
    assert lock_path.exists()
    with cache_lock(tmp_path, wait_seconds=0.1):
        pass


def test_cache_lock_contention(tmp_path: Path):
    """Test that a second lock wait fails after timeout."""
    with cache_lock(tmp_path):  # noqa: SIM117
        # Try to acquire again with a very short timeout
        with pytest.raises(CacheLockTimeout):
            with cache_lock(tmp_path, wait_seconds=0.1):
                pass


def test_cache_lock_stale_recovery(tmp_path: Path):
    """A leftover lock file from a dead process does not block a new run."""
    lock_path = tmp_path / ".lock"

    # Manually create a lock file with a PID that (likely) doesn't exist.
    # We use a very high PID or one we know is dead.
    # On Linux, /proc/sys/kernel/pid_max is usually 32768 or higher.
    # We'll use a PID that is not running.
    stale_pid = 999999

    tmp_path.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(str(stale_pid))

    # This should detect the PID is dead and take the lock.
    start_time = time.monotonic()
    with cache_lock(tmp_path, wait_seconds=1.0):
        assert lock_path.exists()
        current_pid = int(lock_path.read_text().strip())
        assert current_pid == os.getpid()

    # Should be fast (not wait the full 1.0s)
    assert time.monotonic() - start_time < 0.5


def test_cache_lock_released_after_exception(tmp_path: Path):
    with pytest.raises(RuntimeError), cache_lock(tmp_path):
        raise RuntimeError("boom")
    with cache_lock(tmp_path, wait_seconds=0.1):
        pass


def test_cache_lock_held_by_other_process_until_it_dies(tmp_path: Path):
    """Another process holding the lock blocks us; the OS frees it when that process is killed."""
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
