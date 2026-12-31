"""lib/heavy_line.py and tools/heavy_wait.py: one heavy job at a time, only with RAM to spare, and the
line stays taken while the command runs. No database, no network; real child processes only."""
import json
import os
import subprocess
import sys

import pytest

from lib import heavy_line, pid as pid_lib
from tools import heavy_wait


def test_second_job_waits_then_takes_over(tmp_path):
    assert heavy_line.try_take(str(tmp_path), "a", 1000) is None
    assert "'a'" in heavy_line.try_take(str(tmp_path), "b", 1000, free_mb=50000)
    heavy_line.release(str(tmp_path), "a")
    assert heavy_line.try_take(str(tmp_path), "b", 1000) is None
    assert heavy_line.read(str(tmp_path))["name"] == "b"


def test_waits_when_ram_would_fall_under_floor(tmp_path):
    assert "waiting for RAM" in heavy_line.try_take(str(tmp_path), "a", 8000, floor_mb=14000, free_mb=20000)
    assert heavy_line.try_take(str(tmp_path), "a", 8000, floor_mb=10000, free_mb=20000) is None


def test_unreadable_ram_does_not_block(tmp_path):
    assert heavy_line.try_take(str(tmp_path), "a", 99999, floor_mb=99999, free_mb=None) is None


def _write(tmp_path, processes, name="old"):
    (tmp_path / heavy_line.LINE_FILE).write_text(json.dumps({"name": name, "need_mb": 1, "processes": processes}))


def test_dead_holder_is_taken_over(tmp_path):
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    _write(tmp_path, [{"pid": done.pid, "token": None}])
    assert heavy_line.read(str(tmp_path)) is None
    assert heavy_line.try_take(str(tmp_path), "b", 1000) is None


def test_reused_pid_with_other_start_token_is_dead(tmp_path):
    if pid_lib.process_start_token(os.getpid()) is None:
        pytest.skip("no start token on this OS")
    _write(tmp_path, [{"pid": os.getpid(), "token": "not-this-process"}])
    assert heavy_line.read(str(tmp_path)) is None


def test_line_stays_held_while_command_runs_after_wrapper_dies(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write(tmp_path, [{"pid": 2 ** 22 + 99999, "token": None}, {"pid": child.pid, "token": None}])
        assert "waiting" in heavy_line.try_take(str(tmp_path), "b", 1000)
    finally:
        child.kill()
        child.wait()
    assert heavy_line.try_take(str(tmp_path), "b", 1000) is None


def test_release_leaves_another_holders_file(tmp_path):
    _write(tmp_path, [{"pid": os.getpid() + 1, "token": None}], name="a")
    heavy_line.release(str(tmp_path), "a")
    assert (tmp_path / heavy_line.LINE_FILE).exists()


def test_wrapper_runs_command_and_frees_line(tmp_path):
    code = heavy_wait.run(str(tmp_path), "w", 1, 0, 0, [sys.executable, "-c", "import sys; sys.exit(3)"], poll=0.01)
    assert code == 3
    assert heavy_line.read(str(tmp_path)) is None


def test_wrapper_gives_up_when_line_stays_busy(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _write(tmp_path, [{"pid": child.pid, "token": None}], name="other")
        code = heavy_wait.run(str(tmp_path), "w", 1, 0, 0.0001, [sys.executable, "-c", "pass"], poll=0.01)
    finally:
        child.kill()
        child.wait()
    assert code == heavy_wait.NO_TURN_EXIT


def test_stale_guard_from_a_dead_process_is_cleared(tmp_path):
    guard = tmp_path / "heavy-line.guard"
    guard.write_text("")
    old = os.path.getmtime(guard) - 60
    os.utime(guard, (old, old))
    assert heavy_line.try_take(str(tmp_path), "a", 1000) is None


def test_waiters_cannot_both_take_a_dead_holders_line(tmp_path):
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    _write(tmp_path, [{"pid": done.pid, "token": None}])
    results = []
    import threading

    def go(name):
        results.append(heavy_line.try_take(str(tmp_path), name, 1))

    # Same pid for both threads, so the second sees the first's claim as its own process alive.
    threads = [threading.Thread(target=go, args=(n,)) for n in ("x", "y")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r is None for r in results) == [False, True]


def test_attach_refuses_when_line_is_not_held_by_this_job(tmp_path):
    with pytest.raises(RuntimeError):
        heavy_line.attach_command(str(tmp_path), "nobody", os.getpid())


def test_unreadable_line_file_is_not_junk(tmp_path, monkeypatch):
    heavy_line.try_take(str(tmp_path), "a", 1)
    monkeypatch.setattr(heavy_line, "_read", lambda path: (_ for _ in ()).throw(PermissionError()))
    assert "waiting" in heavy_line.try_take(str(tmp_path), "b", 1)
