"""jobs/heavy_slots.py and tools/heavy_wait.py: one heavy job at a time, only with RAM to spare. Mocked: isolated_db."""
import sys

import pytest

import background_jobs as bg
import memory_headroom
from jobs import heavy_slots
from tools import heavy_wait

DEAD_PID = 2 ** 22 + 12345


@pytest.fixture(autouse=True)
def _env(isolated_db, monkeypatch):
    monkeypatch.setattr(bg, "owner_process_alive", lambda pid: pid != DEAD_PID)
    monkeypatch.setattr(memory_headroom, "reserved_mb", lambda memory: 0.0)
    monkeypatch.setattr(memory_headroom, "read_memory_mb", lambda memory, at_load=False: (30000.0, 20000.0))


def test_second_job_waits_for_first():
    assert heavy_slots.try_take("a", 1000) is None
    assert "'a'" in heavy_slots.try_take("b", 1000)
    heavy_slots.release("a")
    assert heavy_slots.try_take("b", 1000) is None


def test_same_name_from_another_process_waits(monkeypatch):
    heavy_slots.try_take("a", 1000)
    monkeypatch.setattr(heavy_slots.os, "getpid", lambda: 4242)
    assert "'a'" in heavy_slots.try_take("a", 1000)
    heavy_slots.release("a")  # not its row, so the first holder keeps the line
    assert len(heavy_slots.live_rows()) == 1


def test_retaking_own_slot_is_fine():
    assert heavy_slots.try_take("a", 1000) is None
    assert heavy_slots.try_take("a", 1000) is None
    assert len(heavy_slots.live_rows()) == 1


def test_waits_when_ram_would_fall_under_floor():
    assert "waiting for RAM" in heavy_slots.try_take("a", 8000, floor_mb=14000)
    assert heavy_slots.try_take("a", 8000, floor_mb=10000) is None


def test_unreadable_ram_does_not_block(monkeypatch):
    monkeypatch.setattr(memory_headroom, "read_memory_mb", lambda memory, at_load=False: None)
    assert heavy_slots.try_take("a", 99999, floor_mb=99999) is None


def test_dead_owner_row_is_taken_over():
    heavy_slots.try_take("a", 1000)
    import contextlib, db
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE heavy_lock SET owner_pid = ?", (DEAD_PID,))
        conn.commit()
    assert heavy_slots.live_rows() == []
    assert heavy_slots.try_take("b", 1000) is None


def test_stale_heartbeat_row_is_taken_over(monkeypatch):
    heavy_slots.try_take("a", 1000)
    real = heavy_slots.time.time
    monkeypatch.setattr(heavy_slots.time, "time", lambda: real() + heavy_slots.HEAVY_LOCK_STALE_SECONDS + 1)
    monkeypatch.setattr(bg, "owner_process_alive", lambda pid: pid != DEAD_PID and False)
    assert heavy_slots.try_take("b", 1000) is None


def test_wrapper_runs_command_and_frees_line():
    code = heavy_wait.run("w", 1, 0, 0, [sys.executable, "-c", "import sys; sys.exit(3)"], poll=0.01)
    assert code == 3
    assert heavy_slots.live_rows() == []


def test_wrapper_gives_up_when_line_stays_busy():
    heavy_slots.try_take("other", 1000)
    code = heavy_wait.run("w", 1, 0, 0.0001, [sys.executable, "-c", "pass"], poll=0.01)
    assert code == 75
    assert [r["holder"] for r in heavy_slots.live_rows()] == ["other"]
