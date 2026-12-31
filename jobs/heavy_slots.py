"""jobs/heavy_slots.py -- the one-at-a-time line for heavy jobs that need free RAM.

The server PC is shared with Docker and other programs, so a heavy job (a test
run, a benchmark) must not start while another one runs or while it would push
free RAM under the floor. Any process, the app's own or an outside script
through tools/heavy_wait.py, takes a row in the shared library.db; the table is
how they see each other, as gpu_lock is for the GPU.
"""

import contextlib
import os
import time

import db
import memory_headroom

# Wrappers beat every HEARTBEAT_SECONDS; a row older than this with a dead or
# unknown owner is a crashed holder, not a long job.
HEAVY_LOCK_STALE_SECONDS = 180
HEARTBEAT_SECONDS = 30
MB = 1024


def _owner_alive(pid) -> bool:
    import background_jobs
    return background_jobs.owner_process_alive(pid)


def _alive(row, now) -> bool:
    if now - row["heartbeat_at"] >= HEAVY_LOCK_STALE_SECONDS:
        return False
    pid = row["owner_pid"]
    return pid is None or pid == os.getpid() or _owner_alive(pid)


def _rows(conn):
    return conn.execute("SELECT holder, description, need_mb, acquired_at, heartbeat_at, owner_pid "
                        "FROM heavy_lock ORDER BY acquired_at").fetchall()


def live_rows(now=None) -> list:
    """The heavy jobs that still count, oldest first."""
    now = time.time() if now is None else now
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in _rows(conn) if _alive(r, now)]


def try_take(holder: str, need_mb: float, *, floor_mb: float = 0.0, description: str | None = None):
    """Claims the line for `holder`. Returns None when taken (or already held),
    else a plain-words reason it must wait. Free RAM that can't be read does
    not block: a guess must never stop a job that would have worked."""
    now = time.time()
    floor = max(float(floor_mb), memory_headroom.reserved_mb("ram"))
    with contextlib.closing(db.get_conn()) as conn:
        # The pid probes run before the write lock is taken, as in gpu_slots.
        pre = [r for r in _rows(conn) if _alive(r, now)]
        conn.execute("BEGIN IMMEDIATE")
        live = [r for r in _rows(conn) if r in pre or _alive(r, now)]
        # The name alone is not an identity: a second process using it must wait, not share the row.
        if any(r["holder"] == holder and r["owner_pid"] == os.getpid() for r in live):
            conn.execute("UPDATE heavy_lock SET heartbeat_at = ? WHERE holder = ? AND owner_pid = ?", (now, holder, os.getpid()))
            conn.commit()
            return None
        if live:
            conn.execute("ROLLBACK")
            return f"waiting for '{live[0]['holder']}' to finish"
        try:
            reading = memory_headroom.read_memory_mb("ram")
        except Exception:
            reading = None
        if reading is not None and reading[1] - need_mb < floor:
            conn.execute("ROLLBACK")
            return (f"waiting for RAM: {reading[1] / 1024:.1f} GB free, need {need_mb / 1024:.1f} GB "
                    f"and {floor / 1024:.1f} GB left over")
        conn.execute("DELETE FROM heavy_lock")  # only dead rows can be left here
        conn.execute("INSERT INTO heavy_lock (holder, description, need_mb, acquired_at, heartbeat_at, owner_pid) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (holder, description, need_mb, now, now, os.getpid()))
        conn.commit()
        return None


def heartbeat(holder: str) -> None:
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE heavy_lock SET heartbeat_at = ? WHERE holder = ? AND owner_pid = ?",
                     (time.time(), holder, os.getpid()))
        conn.commit()


def release(holder: str) -> None:
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM heavy_lock WHERE holder = ? AND owner_pid = ?", (holder, os.getpid()))
        conn.commit()
