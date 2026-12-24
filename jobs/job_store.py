"""jobs/job_store.py -- writes and closes the job_records row of every job.

background_jobs' `_jobs` dict decides what a job this process runs does next;
its row in library.db is what every process (and a restarted server) sees.
This module is the only code that writes or closes those rows. See
docs/background-jobs.md for the row's columns and states.
"""

import atexit
import contextlib
import itertools
import os
import secrets
import sqlite3
import threading
import time

import db
from lib import pid as pid_lib

# Tells this server apart from an earlier one that had the same pid, so a
# restarted server never counts as the live owner of a row it did not write.
# After the dot, this process's OS start stamp (lib.pid.process_start_token):
# another process can then tell that a pid now names a different process
# without comparing clocks, and versions that treat the id as opaque still
# work. It rides in owner_instance rather than a column of its own, so the
# library's schema is unchanged and an older version can still open it.
_START_TOKEN = pid_lib.process_start_token(os.getpid())
INSTANCE_ID = secrets.token_hex(8) + (f".{_START_TOKEN}" if _START_TOKEN else "")

ACTIVE = ("queued", "running")
_WRITE_TRIES = 3
_RETRY_DELAY = 0.05
EXIT_FLUSH_SECONDS = 2.0
# A paused owner (laptop lid, debugger) wakes within hours and rewrites its
# row; a server killed without its exit hook never does, and after a reboot
# Windows may hand its pid to an unrelated process that looks like it. With
# a start stamp in the row's owner_instance, pid_reused settles that at once;
# this ceiling covers rows without one (older versions, a refused probe).
STALE_ALIVE_CEILING_SECONDS = 6 * 3600
# A write under job_table._lock waits no longer than this for another
# process's write lock: every get_status waits on that lock too.
UNDER_LOCK_BUSY_SECONDS = 0.5
SYNC_ERROR_SUFFIX = "Job state could not be saved ({}); showing the in-memory state"

# Job ids whose last write failed, retried by heartbeat_tick. Guarded by
# job_table._lock, like the jobs themselves.
_pending = set()
# job id -> a token unique to its latest write not yet landed (same lock;
# dropped once it lands, so finished jobs leave nothing behind). A retry
# written outside the lock applies its outcome only if no transition wrote
# in the meantime, or it could pass off an older state as landed.
_last_write = {}
_tokens = itertools.count()
# One retry_pending at a time (the heartbeat's and the exit flush's can
# overlap): two copying the same job write it twice, and the older copy can
# land after the exit flush has returned. Taken before job_table._lock.
_retry_lock = threading.Lock()
_exit_hook_registered = False
_flushed = False


def _storage_text(text):
    """job_records lands in backups: secrets and URL query strings out."""
    if not text:
        return text
    from engine_backends.shared import redact_for_storage
    return redact_for_storage(text)


def _is_lock_error(exc) -> bool:
    text = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in text or "busy" in text)


def _connect(timeout=None):
    """db.get_conn, with sqlite's busy wait cut to `timeout` seconds (its
    5 s default when None)."""
    conn = db.get_conn()
    if timeout is not None:
        conn.execute(f"PRAGMA busy_timeout = {max(0, int(timeout * 1000))}")
    return conn


def _retrying(fn, deadline=None):
    """Never called under job_table._lock: another process (a second
    server, say) can hold the write lock past sqlite's busy timeout, and a
    short backoff saves the write instead of leaving the row behind the job.
    `fn` gets the seconds left before `deadline` (time.monotonic(); None for
    no limit) and no try or wait runs past it."""
    for attempt in range(_WRITE_TRIES):
        left = None if deadline is None else max(0.0, deadline - time.monotonic())
        try:
            return fn(left)
        except sqlite3.OperationalError as exc:
            delay = _RETRY_DELAY * (2 ** attempt)
            if (attempt == _WRITE_TRIES - 1 or not _is_lock_error(exc)
                    or (left is not None and left <= delay)):
                raise
            time.sleep(delay)
    raise RuntimeError("_WRITE_TRIES must be at least 1")


def _write_row(job_id, job, result_json, timeout=None):
    """One transaction, so a sweep keyed on the row's previous owner_instance
    never sees the new run's status before its new owner."""
    detail = job.get("detail_state")
    with contextlib.closing(_connect(timeout)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        db.save_job_record(
            job_id, status=job.get("status"), progress=job.get("progress"),
            message=_storage_text(job.get("message")), error=_storage_text(job.get("error")),
            description=job.get("description"), gpu_touching=bool(job.get("gpu_touching")),
            started_at=job.get("started_at"), finished_at=job.get("finished_at"),
            result_json=result_json, owner_user_id=job.get("owner_user_id"),
            owner_pid=os.getpid(), conn=conn)
        # The first cancel time stands (the requester's, which the owner
        # adopts when it hears the cancel) while the job is active; a final
        # row has none, like cancel_requested.
        conn.execute(
            "UPDATE job_records SET kind = ?, owner_instance = ?, detail_state = ?, sync_error = NULL, "
            "cancel_requested_at = CASE WHEN status IN ('queued', 'running') "
            "THEN COALESCE(cancel_requested_at, ?) END WHERE job_id = ?",
            (job.get("kind"), INSTANCE_ID, None if detail == "unknown" else detail,
             job.get("cancel_requested_at"), job_id))
        conn.commit()


def row_result_json(job_id, job):
    """`job`'s result as its row stores it; None, logged, when it can't be projected."""
    try:
        from jobs.job_results import project_result_json
        return project_result_json(job.get("result"), job.get("run_settings"))
    except Exception:
        import applog
        applog.get_logger().warning(f"job {job_id}: could not project result", exc_info=True)
        return None


def write_transition(job_id, job) -> bool:
    """Caller holds job_table._lock. Writes `job`'s status-transition
    fields to its row in one try with a short busy wait (a retry's backoff,
    or sqlite's 5 s wait on another process's lock, would stall every
    get_status); True when the write landed. A failed write never breaks the
    job, and is never silent: the job carries `sync_error` and detail_state
    "unknown" (the API shows them), the failure is logged once, and
    heartbeat_tick retries it outside the lock until it lands."""
    from jobs import job_table
    if job is None:
        _pending.discard(job_id)
        _last_write.pop(job_id, None)
        return False
    _last_write[job_id] = next(_tokens)
    try:
        _write_row(job_id, job, row_result_json(job_id, job), UNDER_LOCK_BUSY_SECONDS)
    except Exception as exc:
        _note_failure(job_id, job, exc)
        ok = False
    else:
        _landed(job_id, job)
        ok = True
    job_table._emit_change(job_id)
    return ok


def _landed(job_id, job):
    _pending.discard(job_id)
    _last_write.pop(job_id, None)
    job.pop("sync_error", None)
    if job.get("detail_state") == "unknown":
        job.pop("detail_state")


def _note_failure(job_id, job, exc):
    import applog
    from engine_backends import shared
    text = shared.redact_secrets(f"{type(exc).__name__}: {exc}")[:200]
    if job_id not in _pending:
        applog.get_logger().warning(f"job {job_id}: could not save its state to job_records: {text}")
    _pending.add(job_id)
    job["sync_error"] = text
    if job.get("status") in ACTIVE or not job.get("detail_state"):
        job["detail_state"] = "unknown"


def _store_sync_error(job_id, text, deadline=None):
    """Never under job_table._lock (it can wait out sqlite's busy
    timeout). Lands when only the full write failed (a value it could not
    store); with the database down this fails too and the job still
    carries it."""
    left = None if deadline is None else max(0.0, deadline - time.monotonic())
    with contextlib.suppress(Exception), contextlib.closing(_connect(left)) as conn:
        conn.execute("UPDATE job_records SET sync_error = ? WHERE job_id = ?",
                     (_storage_text(text), job_id))
        conn.commit()


def sync_error_suffix(sync_error) -> str:
    return SYNC_ERROR_SUFFIX.format(sync_error)


def heartbeat_tick():
    """One beat of background_jobs' heartbeat thread: reconciles dead
    workers, keeps this process's live rows and GPU slots fresh so another
    process can tell a quiet job from a dead one, and retries failed writes."""
    # The heartbeat thread has no handler of its own: one exception here
    # would end every later beat, and live rows would then look dead.
    try:
        _heartbeat_tick()
    except Exception as e:
        with contextlib.suppress(Exception):
            import applog
            from engine_backends import shared
            applog.get_logger().warning(
                "job heartbeat failed: " + shared.redact_secrets(str(e))[:300])


def _heartbeat_tick():
    from jobs import job_runner, job_table
    from jobs import job_force_stop
    job_runner.reconcile_dead_workers()
    job_force_stop.refresh_abandoned_gpu_rows()
    with job_table._lock:
        live = [j for j, job in job_table._jobs.items() if job.get("status") in ACTIVE]
        queued = [j for j in live if job_table._jobs[j]["status"] == "queued"]
        running_gpu = [j for j in live if job_table._jobs[j]["status"] == "running"
                       and job_table._jobs[j].get("gpu_touching")]
    # Only running job code checks for a Cancel from another process; a
    # queued job would otherwise wait its turn, take the GPU and load its
    # model before it heard it.
    import background_jobs
    for job_id in queued:
        with contextlib.suppress(Exception):
            if background_jobs._db_cancel_requested(job_id):
                # It ended without running, so no worker forgets its check.
                background_jobs._forget_cancel_check(job_id)
    # A job that reports no progress (dub) never refreshes its own row.
    from jobs import gpu_queue, gpu_slots
    with contextlib.suppress(Exception):
        gpu_slots.heartbeat(f"ui:{j}" for j in running_gpu)
    with contextlib.suppress(Exception):
        gpu_queue.retry_unreleased_gpu_slots()
    if live:
        try:
            db.touch_job_records(live)
        except Exception as e:
            # A live job whose heartbeat can't be written for
            # STALE_JOB_SECONDS looks dead to another process's checks.
            # This process's own sweep still sees it as live.
            with contextlib.suppress(Exception):
                import applog
                from engine_backends import shared
                applog.get_logger().warning(
                    "job heartbeat write failed: " + shared.redact_secrets(str(e))[:300])
    retry_pending()


def _acquire(lock, deadline) -> bool:
    if deadline is None:
        return lock.acquire()
    return lock.acquire(timeout=max(0.0, deadline - time.monotonic()))


def retry_pending(deadline=None) -> None:
    """Retries every failed write. Each write runs outside
    job_table._lock, so a locked database never stalls get_status,
    update_progress or a Jobs poll; the lock is held only to copy the job
    and to apply the outcome. Stops at the first "database is locked" (the
    rest would wait on the same lock) and at `deadline` (time.monotonic())."""
    if not _acquire(_retry_lock, deadline):
        return
    try:
        _retry_pending(deadline)
    finally:
        _retry_lock.release()


def _retry_pending(deadline):
    from jobs import job_table
    for _ in range(_WRITE_TRIES):
        if not _acquire(job_table._lock, deadline):
            return
        try:
            batch = []
            for job_id in list(_pending):
                job = job_table._jobs.get(job_id)
                if job is None:
                    _pending.discard(job_id)
                    _last_write.pop(job_id, None)
                    continue
                # A landed write drops the token, so a pending job may have
                # none; without one, a transition landing meanwhile would
                # read as "no newer write" and pass this copy off as landed.
                token = _last_write.setdefault(job_id, next(_tokens))
                batch.append((job_id, job, token, dict(job), row_result_json(job_id, job)))
        finally:
            job_table._lock.release()
        again = False
        for job_id, job, token, copy, result_json in batch:
            if deadline is not None and time.monotonic() >= deadline:
                return
            try:
                _retrying(lambda left, j=job_id, c=copy, r=result_json: _write_row(j, c, r, left),
                          deadline)
                error = None
            except Exception as exc:
                error = exc
            if not _acquire(job_table._lock, deadline):
                return
            sync_error = None
            try:
                current = job_table._jobs.get(job_id)
                if current is None:
                    pass   # still owed: settled below, once its row is dropped
                elif current is not job or _last_write.get(job_id) != token:
                    # A transition wrote while this copy was in flight, and
                    # this older copy may have landed over it: write again.
                    _pending.add(job_id)
                    again = True
                elif error is None:
                    _landed(job_id, job)
                else:
                    _note_failure(job_id, job, error)
                    if not _is_lock_error(error):
                        sync_error = job["sync_error"]
            finally:
                job_table._lock.release()
            if current is None:
                _drop_cleared_row(job_id, copy)
                # Owed until the row is gone: until then owner_gone must not
                # read this process's row as an earlier server's to close.
                if not _acquire(job_table._lock, deadline):
                    return
                try:
                    if job_id not in job_table._jobs:
                        _pending.discard(job_id)
                        _last_write.pop(job_id, None)
                finally:
                    job_table._lock.release()
            if sync_error:
                _store_sync_error(job_id, sync_error, deadline)
                if not _acquire(job_table._lock, deadline):
                    return
                try:
                    # A transition that landed before the UPDATE above had
                    # its cleared sync_error overwritten by this older one;
                    # a full rewrite puts the row back in step.
                    if job_id in job_table._jobs and _last_write.get(job_id) != token:
                        _pending.add(job_id)
                        again = True
                finally:
                    job_table._lock.release()
            job_table._emit_change(job_id)
            if error is not None and _is_lock_error(error):
                return
        if not again:
            return


def _drop_cleared_row(job_id, copy):
    """clear_job deleted the row while a retry was writing it; the retry may
    have put it back. Only that write's row goes, never a new run's."""
    with contextlib.suppress(Exception), contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM job_records WHERE job_id = ? AND owner_instance = ? "
                     "AND started_at IS ? AND status = ?",
                     (job_id, INSTANCE_ID, copy.get("started_at"), copy.get("status")))
        conn.commit()


def read_row(job_id):
    """job_id's row, or None when there is none or it can't be read."""
    try:
        return db.get_job_record(job_id)
    except sqlite3.Error:
        return None


def delete_left_behind(job_id, job: dict, row) -> None:
    """Deletes what `job`, a finished run here, left in job_records: its own row
    in any state (a retry's older copy may just have landed), and `row`, read before
    the delete, when it is an earlier run's the job never managed to overwrite. That one goes
    only as it was read, so a run that wrote it since keeps it, and another
    process's active row always stays."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM job_records WHERE job_id = ? AND owner_instance = ? AND started_at IS ?",
                     (job_id, INSTANCE_ID, job.get("started_at")))
        if row is not None and (row.get("owner_instance") == INSTANCE_ID or (
                job.get("sync_error") and row.get("status") not in ACTIVE
                and (row.get("started_at") or 0) < (job.get("started_at") or 0))):
            conn.execute("DELETE FROM job_records WHERE job_id = ? AND owner_instance IS ? "
                         "AND started_at IS ? AND status = ?",
                         (job_id, row.get("owner_instance"), row.get("started_at"), row["status"]))
        conn.commit()


def owner_gone(record: dict) -> bool:
    """True when the row names an owner process that no longer runs it: an
    exited pid, or this process's own pid with no such job live here (an
    earlier server had the same pid). Rows written before owner_pid existed
    fall back to the heartbeat cutoff. Callers have already checked the job
    isn't live in this process."""
    import background_jobs as bj
    from jobs import job_table
    pid = record.get("owner_pid")
    if pid is None:
        return False
    if pid == os.getpid():
        # A write still owed here means the row is this run's, not an
        # earlier server's with the same pid: the retry (or clear_job's
        # delete) settles it, and closing it here would race them.
        with job_table._lock:
            return record.get("job_id") not in _pending
    return not bj.owner_process_alive(pid) or pid_reused(pid, record.get("owner_instance"))


def pid_reused(pid, owner_instance) -> bool:
    """True when `pid` now names a different process from the one that wrote
    `owner_instance`: the owner died and the pid went to someone else (after
    a hard kill, often across a reboot). Unknown either side is no evidence."""
    _, dot, stamp = (owner_instance or "").partition(".")
    if not dot or not stamp:
        return False
    try:
        now = pid_lib.process_start_token(int(pid))
    except Exception:
        return False
    return now is not None and now != stamp


def _close(conn, job_id, condition, params, message=None) -> bool:
    """The one way a row is closed by anyone but its worker: a single
    conditional UPDATE, so a live owner's write, heartbeat or new run
    always wins. message: the reason stored (default: Baihe restarted)."""
    import background_jobs as bj
    cur = conn.execute(
        "UPDATE job_records SET status = 'cancelled', finished_at = ?, cancel_requested = 0, "
        "cancel_requested_at = NULL, detail_state = 'interrupted', error = ? "
        f"WHERE job_id = ? AND status IN ('queued', 'running') AND {condition}",
        (time.time(), message or bj.INTERRUPTED_MESSAGE, job_id, *params))
    return cur.rowcount > 0


def _close_one(job_id, condition, params) -> bool:
    def run(_left):
        with contextlib.closing(db.get_conn()) as conn:
            closed = _close(conn, job_id, condition, params)
            conn.commit()
            return closed
    return _retrying(run)


def close_if_owner_gone(record: dict) -> bool:
    """Closes `record`'s row as interrupted if its owner is gone and it still
    names that owner: the instance, or the pid for a row from before
    owner_instance existed."""
    if not owner_gone(record):
        return False
    if record.get("owner_instance"):
        return _close_one(record["job_id"], "owner_instance = ?", (record["owner_instance"],))
    return _close_one(record["job_id"], "owner_instance IS NULL AND owner_pid = ?",
                      (record["owner_pid"],))


def owner_alive_elsewhere(pid, updated_at, now=None) -> bool:
    """True when `pid` (a row's owner_pid) is another process that still
    runs and the row was written within STALE_ALIVE_CEILING_SECONDS: its
    row may be quiet but is not abandoned."""
    import background_jobs as bj
    now = time.time() if now is None else now
    if (updated_at or 0) < now - STALE_ALIVE_CEILING_SECONDS:
        return False
    return pid is not None and pid != os.getpid() and bj.owner_process_alive(pid)


def close_stale(job_id: str, cutoff: float) -> bool:
    """Closes the row as interrupted only if its owner has not written or
    heartbeated since `cutoff` and is not a live process (owner_alive_elsewhere).
    A paused owner (laptop lid, debugger, a long GC) stops heartbeating but
    rewrites the row when it wakes, which would flip a closed row back to
    running; only a row with no owner_pid, or one quiet past the ceiling, is
    judged by heartbeat age alone."""
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT owner_pid, updated_at FROM job_records WHERE job_id = ?",
                           (job_id,)).fetchone()
    if row is None:
        return False
    pid, updated_at = row
    if owner_alive_elsewhere(pid, updated_at):
        return False
    # The pid read above must still be the row's owner, and any write since
    # the read moves updated_at past `cutoff`, so a woken owner always wins.
    return _close_one(job_id, "COALESCE(updated_at, 0) < ? AND owner_pid IS ?", (cutoff, pid))


def _log_interrupted(rec: dict, why: str) -> None:
    """One app.log line per row the sweep closes. Only the id, the kind
    (the description up to its first "(", which is where a title or source
    name would start) and the numbers: the progress message can name files."""
    # Logging only: a row with odd values must never stop the sweep closing it.
    with contextlib.suppress(Exception):
        import applog
        import background_jobs as bj
        from engine_backends import shared
        kind = (rec.get("description") or "").split("(", 1)[0].strip()[:60] or "job"
        progress = rec.get("progress")
        if rec.get("status") == "queued":
            where = "was queued, not started"
        elif isinstance(progress, (int, float)):
            where = f"was running at {round(progress * 100)}%"
        else:
            where = "was running"
        if str(rec.get("job_id")).startswith(bj.BULK_POLL_JOB_PREFIX):
            what = "the bulk batch resume at startup decides whether it runs again"
        else:
            what = "not started again; left for the person to run again"
        applog.get_logger().warning(shared.redact_secrets(
            f"Interrupted job {rec.get('job_id')} ({kind}): {where} when its server stopped "
            f"({why}); marked interrupted, {what}."))


def sweep_dead_owners(stale_seconds: float, records=None, closed_out=None) -> int:
    """Closes every queued/running row that is not live in this process and
    whose owner is gone (close_if_owner_gone) or has not heartbeated for
    `stale_seconds`. Also marks this process's own running jobs whose
    worker thread is gone (job_runner.reconcile_dead_workers). `records`:
    the job_records rows the caller has just read, so they aren't read
    twice. `closed_out`: a list each closed row is appended to. Returns how
    many rows it closed."""
    import background_jobs as bj
    from jobs import job_runner
    job_runner.reconcile_dead_workers()
    cutoff = time.time() - stale_seconds
    closed = 0
    for rec in db.list_job_records() if records is None else records:
        job_id = rec.get("job_id")
        if rec.get("status") not in ACTIVE or bj.get_status(job_id):
            continue
        if close_if_owner_gone(rec):
            why = "its process is gone"
        elif (rec.get("updated_at") or 0) < cutoff and close_stale(job_id, cutoff):
            why = f"no heartbeat for {int(stale_seconds // 60)} min"
        else:
            continue
        _log_interrupted(rec, why)
        closed += 1
        if closed_out is not None:
            closed_out.append(rec)
    return closed


def fresh_active(job_ids=None, prefix=None, exclude=None) -> bool:
    """True while a matching job is queued or running: live in this process,
    or a job_records row another process (a second server, say) wrote within
    STALE_JOB_SECONDS. An older row was left by a process that died, and
    must not refuse the caller forever. Matches every job unless narrowed
    to `job_ids` and/or an id `prefix`; `exclude` is one id never counted
    (a job asking about the others)."""
    import background_jobs as bj
    from jobs import job_table
    wanted = set(job_ids) if job_ids is not None else None

    def matches(job_id):
        job_id = str(job_id or "")
        return (job_id != exclude and (wanted is None or job_id in wanted)
                and (prefix is None or job_id.startswith(prefix)))

    if any(matches(jid) and job.get("status") in ACTIVE
           for jid, job in bj.list_all_jobs().items()):
        return True
    cutoff = time.time() - job_table.STALE_JOB_SECONDS
    # job_records keeps every job ever run and its rows carry result blobs, so
    # ask for the matching ids only instead of loading the table.
    return any(matches(jid) for jid in db.fresh_active_job_ids(wanted, cutoff))


_ANY_OWNER = object()


def request_cancel(job_id: str, owner_user_id=_ANY_OWNER) -> bool:
    """Flags a still queued/running row as cancel-requested, with the time,
    so the owner (maybe another process) stops it and every process judges
    Force stop from the same moment. With `owner_user_id`, only a row that
    person started (see background_jobs.request_cancel). Returns whether it
    flagged a row."""
    sql = ("UPDATE job_records SET cancel_requested = 1, "
           "cancel_requested_at = COALESCE(cancel_requested_at, ?) "
           "WHERE job_id = ? AND status IN ('queued', 'running')")
    params = (time.time(), job_id)
    if owner_user_id is not _ANY_OWNER:
        sql += " AND owner_user_id IS ?"
        params += (owner_user_id,)

    def run(_left):
        with contextlib.closing(db.get_conn()) as conn:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount > 0
    return _retrying(run)


def row_cancel_time(job_id: str):
    """The time a cancel was requested on the row (now, for a flag set
    without one), or None when none was."""
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT cancel_requested, cancel_requested_at FROM job_records "
                           "WHERE job_id = ?", (job_id,)).fetchone()
    if not row or not row[0]:
        return None
    return row[1] or time.time()


def flush_at_exit() -> None:
    """Leaves no row of this server saying queued or running after it is
    gone: retries failed writes, closes this instance's still-active rows as
    interrupted and frees their GPU slots, all within EXIT_FLUSH_SECONDS.
    Runs from shutdown_service after the jobs' grace wait and, in the
    server, at exit (register_exit_flush).
    A hard kill skips it; the next start's sweep (sweep_dead_owners) closes
    those rows instead."""
    global _flushed
    from jobs import job_table
    from jobs import job_force_stop
    _flushed = True
    deadline = time.monotonic() + EXIT_FLUSH_SECONDS
    retry_pending(deadline)
    # A daemon worker can hold the lock while the interpreter exits.
    if not _acquire(job_table._lock, deadline):
        return
    try:
        active = [j for j, job in job_table._jobs.items() if job.get("status") in ACTIVE]
        # ui:<id> names no instance: only a running job here holds its slot.
        gpu_holders = {f"ui:{j}" for j in active if job_table._jobs[j]["status"] == "running"
                       and job_table._jobs[j].get("gpu_touching")}
        gpu_holders |= {f"ui:{j}" for j in list(job_force_stop._abandoned)
                        if job_force_stop.abandoned_alive_locked(j)}
    finally:
        job_table._lock.release()
    if not active and not gpu_holders:
        return
    try:
        with contextlib.closing(_connect(max(0.0, deadline - time.monotonic()))) as conn:
            # A job that outlived a clean stop's grace wait was stopped, not
            # cut off by a crash: it reads like the ones that stopped in time.
            from jobs import job_launch
            import background_jobs as bj
            why = bj.STOPPED_MESSAGE if job_launch.is_stopping() else None
            for job_id in active:
                _close(conn, job_id, "owner_instance = ?", (INSTANCE_ID,), why)
            from jobs import gpu_slots
            for holder in gpu_holders:
                gpu_slots.release(holder, conn=conn)
            conn.commit()
    except Exception as exc:
        with contextlib.suppress(Exception):
            import applog
            from engine_backends import shared
            applog.get_logger().warning(
                "could not close this server's job rows at exit: "
                + shared.redact_secrets(str(exc))[:300])


def _flush_unless_flushed() -> None:
    # shutdown_service has usually flushed already; a second pass at exit
    # would only spend EXIT_FLUSH_SECONDS redoing it.
    if not _flushed:
        flush_at_exit()


def register_exit_flush() -> None:
    """Only the server that runs jobs closes their rows at interpreter exit;
    registering at import would hand the hook to every importer (tests,
    spawned GPU workers). Safe to call more than once."""
    global _exit_hook_registered
    if not _exit_hook_registered:
        _exit_hook_registered = True
        atexit.register(_flush_unless_flushed)
