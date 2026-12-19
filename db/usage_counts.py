"""The usage_counts table and the read-only views of job and AI use behind Diagnostics' Feature use pane."""

import contextlib
import time

import db

# Same as activity_log, so the pane's job history and its page history reach back equally far.
KEEP_DAYS = 400


def add_usage_counts(counts: dict) -> None:
    """counts: {(day, kind, name): n}. Adds to the stored totals in one transaction."""
    rows = [(day, kind, name, n) for (day, kind, name), n in counts.items() if n > 0]
    if not rows:
        return
    with contextlib.closing(db.get_conn()) as conn:
        conn.executemany(
            "INSERT INTO usage_counts (day, kind, name, n) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(day, kind, name) DO UPDATE SET n = n + excluded.n", rows)
        conn.commit()


def prune_usage_counts() -> None:
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - KEEP_DAYS * 86400))
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM usage_counts WHERE day < ?", (cutoff,))
        conn.commit()


def read_usage_counts() -> list:
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute("SELECT day, kind, name, n FROM usage_counts").fetchall()]


def job_id_days() -> list:
    """Only the job id and the local day of each finished job: never its label or owner, which
    would tie a job to a title or a person."""
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT job_id, date(ended_at, 'unixepoch', 'localtime') AS day FROM activity_log").fetchall()]


def ai_operation_days() -> list:
    """The operation name and day of each paid LLM call that happened in this library. Never the
    user column; a row brought in by an import is not use of this PC."""
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - KEEP_DAYS * 86400))
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT operation, date(created_at, 'localtime') AS day FROM usage_log "
            "WHERE imported_at IS NULL AND created_at >= ?", (cutoff,)).fetchall()]
