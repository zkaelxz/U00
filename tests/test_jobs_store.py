"""jobs/job_store.py: the invariants that keep a job's row in library.db honest.

Every transition is written once and the row then matches the job; a failed
write is visible (sync_error, the "could not be saved" suffix) and retried; a
row is closed by anyone but its worker only through one conditional UPDATE;
a server that exits, cleanly or not, leaves no row saying it still runs.
"""
import contextlib
import os
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

import background_jobs as bg
from jobs import job_launch, job_runner, job_settings, job_table
import db
from jobs import job_store

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _finish(*job_ids):
    assert job_runner.wait_for_job_threads(5.0)
    for job_id in job_ids:
        bg.clear_job(job_id)


def _set_row(job_id, **cols):
    with contextlib.closing(db.get_conn()) as conn:
        for col, value in cols.items():
            conn.execute(f"UPDATE job_records SET {col} = ? WHERE job_id = ?", (value, job_id))
        conn.commit()


def app_log_lines(monkeypatch, prefix):
    """The app.log lines that start with `prefix`, logged from here on."""
    import logging
    import applog
    logged = []

    class Keep(logging.Handler):
        def emit(self, record):
            if record.getMessage().startswith(prefix):
                logged.append(record.getMessage())
    logger = applog.get_logger()
    monkeypatch.setattr(logger, "handlers", logger.handlers + [Keep()])
    return logged


def _gpu_holders():
    with contextlib.closing(db.get_conn()) as conn:
        return {r[0] for r in conn.execute("SELECT holder FROM gpu_lock").fetchall()}


def _assert_row_matches_job(job_id):
    job, row = bg.get_status(job_id), db.get_job_record(job_id)
    for field in ("status", "progress", "message", "error"):
        assert row[field] == job.get(field), field


@pytest.fixture
def writes(isolated_db, monkeypatch):
    """(job id, status) of every save_job_record call."""
    calls = []
    real = db.save_job_record

    def spy(job_id, *a, **k):
        calls.append((job_id, k.get("status")))
        return real(job_id, *a, **k)
    monkeypatch.setattr(db, "save_job_record", spy)
    return calls


def _ok_worker(result_queue):
    result_queue.put(("ok", {"line_count": 3}))


class TestAResultThatCannotBeReadStillEndsTheJob:
    """Reading a finished job's result for its outcome text runs after the
    work is done; when that raises, the job must still end and its row with
    it, or job_records says "running" forever."""

    @pytest.fixture
    def unreadable(self, isolated_db, monkeypatch):
        from jobs import job_results

        def boom(*a, **k):
            raise TypeError("object of type 'int' has no len()")
        monkeypatch.setattr(job_results, "derive_outcome", boom)

    def test_a_thread_job(self, unreadable):
        assert job_launch.start_job("st_unread", lambda: bg.set_result("st_unread", {"x": 1}))
        assert _wait_for(lambda: bg.get_status("st_unread")["status"] != "running")
        _finish()
        assert bg.get_status("st_unread")["status"] == "done"
        _assert_row_matches_job("st_unread")
        bg.clear_job("st_unread")

    def test_a_process_job(self, unreadable):
        assert job_launch.start_process_job("st_unread_p", _ok_worker)
        assert _wait_for(lambda: bg.get_status("st_unread_p")["status"] != "running", 30.0)
        _finish()
        assert bg.get_status("st_unread_p")["status"] == "done"
        _assert_row_matches_job("st_unread_p")
        bg.clear_job("st_unread_p")


class TestEveryTransitionIsWrittenOnce:
    def test_running_then_done(self, writes):
        release = threading.Event()
        assert job_launch.start_job("st_done", lambda: release.wait(5.0), description="Store test")
        _assert_row_matches_job("st_done")
        row = db.get_job_record("st_done")
        assert (row["kind"], row["owner_instance"], row["detail_state"]) == (
            "thread", job_store.INSTANCE_ID, None)
        release.set()
        assert _wait_for(lambda: bg.get_status("st_done")["status"] == "done")
        _finish()
        assert [s for j, s in writes if j == "st_done"] == ["running", "done"]
        _assert_row_matches_job("st_done")
        assert "st_done" not in job_store._last_write
        bg.clear_job("st_done")

    def test_running_cancelling_then_cancelled(self, writes):
        heard, stop = threading.Event(), threading.Event()

        def work():
            while not bg.is_cancel_requested("st_cancel"):
                time.sleep(0.01)
            heard.set()
            stop.wait(5.0)
            raise bg.JobCancelled("st_cancel")
        assert job_launch.start_job("st_cancel", work)
        bg.request_cancel("st_cancel")
        assert heard.wait(5.0)
        _assert_row_matches_job("st_cancel")
        assert db.get_job_record("st_cancel")["cancel_requested_at"] == pytest.approx(
            bg.get_status("st_cancel")["cancel_requested_at"])
        stop.set()
        assert _wait_for(lambda: bg.get_status("st_cancel")["status"] == "cancelled")
        _finish()
        # The second "running" write is the Cancelling... message, not a new status.
        assert [s for j, s in writes if j == "st_cancel"] == ["running", "running", "cancelled"]
        _assert_row_matches_job("st_cancel")
        row = db.get_job_record("st_cancel")
        assert row["cancel_requested_at"] is None and row["detail_state"] is None
        bg.clear_job("st_cancel")

    def test_queued_then_cancelled(self, writes):
        job_settings.set_gpu_limit_enabled(True)
        release = threading.Event()
        try:
            assert job_launch.start_job("st_gpu_a", lambda: release.wait(5.0), gpu_touching=True)
            assert job_launch.start_job("st_gpu_b", lambda: None, gpu_touching=True)
            assert bg.get_status("st_gpu_b")["status"] == "queued"
            _assert_row_matches_job("st_gpu_b")
            bg.request_cancel("st_gpu_b")
            _assert_row_matches_job("st_gpu_b")
        finally:
            release.set()
            _finish("st_gpu_a")
        assert [s for j, s in writes if j == "st_gpu_b"][-1] == "cancelled"
        assert [s for j, s in writes if j == "st_gpu_b"].count("cancelled") == 1
        bg.clear_job("st_gpu_b")


@pytest.fixture
def client(isolated_db):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from api.api_config import ApiSettings
    from api.server import create_app
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False,
                      headers={"X-Baihe-Local": "1"})


class TestAFailedWriteIsVisibleAndRetried:
    def test_failed_final_write_shows_on_the_job_and_heals_on_the_heartbeat(
            self, client, monkeypatch):
        real = db.save_job_record

        def fail_final(job_id, *a, **k):
            if k.get("status") == "done":
                raise sqlite3.OperationalError("disk I/O error, key sk-ant-SECRET1234567890abcdef")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", fail_final)
        assert job_launch.start_job("st_fail", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_fail")["status"] == "done")
        _finish()
        job = bg.get_status("st_fail")
        assert job["sync_error"] and "SECRET1234567890" not in job["sync_error"]
        assert job["detail_state"] == "unknown"
        # The row still says running; the list shows how the job ended, and that it isn't saved.
        assert db.get_job_record("st_fail")["status"] == "running"
        listed = {j["job_id"]: j for j in client.get("/api/jobs").json()["items"]}["st_fail"]
        assert (listed["status"], listed["outcome"]) == ("done", "ok")
        assert "Job state could not be saved (" in listed["message"]
        assert "showing the in-memory state" in listed["message"]
        assert "SECRET1234567890" not in str(listed)
        assert "st_fail" in job_store._pending

        monkeypatch.setattr(db, "save_job_record", real)
        job_table._heartbeat_once()
        job = bg.get_status("st_fail")
        assert "sync_error" not in job and "detail_state" not in job
        assert "st_fail" not in job_store._pending
        row = db.get_job_record("st_fail")
        assert row["status"] == "done" and row["sync_error"] is None
        listed = client.get("/api/jobs/st_fail").json()
        assert listed["status"] == "done"
        assert "could not be saved" not in (listed["message"] or "")
        bg.clear_job("st_fail")

    def test_the_failure_is_logged_once_and_redacted(self, isolated_db, monkeypatch):
        import applog
        logged = []
        monkeypatch.setattr(applog, "get_logger", lambda: type(
            "L", (), {"warning": lambda self, m, **k: logged.append(m),
                      "info": lambda self, m, **k: None,
                      "error": lambda self, m, **k: None})())

        def boom(*a, **k):
            raise sqlite3.OperationalError("disk I/O error sk-ant-SECRET1234567890abcdef")
        monkeypatch.setattr(db, "save_job_record", boom)
        assert job_launch.start_job("st_log", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_log")["status"] == "done")
        _finish()
        with job_table._lock:
            job_store.write_transition("st_log", job_table._jobs["st_log"])
        mine = [m for m in logged if "st_log" in m and "could not save" in m]
        assert len(mine) == 1
        assert "SECRET1234567890" not in mine[0]
        bg.clear_job("st_log")
        job_table._heartbeat_once()   # a cleared job's retry is dropped, never written
        assert "st_log" not in job_store._pending
        assert db.get_job_record("st_log") is None

    def test_database_is_locked_once_is_retried_and_lands(self, isolated_db, monkeypatch):
        real = db.save_job_record
        failed = []

        def locked_once(job_id, *a, **k):
            if k.get("status") == "done" and not failed:
                failed.append(1)
                raise sqlite3.OperationalError("database is locked")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", locked_once)
        assert job_launch.start_job("st_locked", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_locked")["status"] == "done")
        _finish()
        # One try under job_table._lock; the retry runs outside it.
        assert failed == [1] and "st_locked" in job_store._pending
        job_table._heartbeat_once()
        assert "sync_error" not in bg.get_status("st_locked")
        assert db.get_job_record("st_locked")["status"] == "done"
        assert "st_locked" not in job_store._pending
        bg.clear_job("st_locked")


class TestAWriteUnderTheJobsLockNeverWaitsLong:
    @pytest.mark.parametrize("failure", ["locked", "disk"])
    def test_a_database_held_by_another_connection_fails_fast(
            self, isolated_db, monkeypatch, failure):
        release = threading.Event()
        assert job_launch.start_job("st_held", lambda: release.wait(10.0))
        if failure == "disk":
            # A non-lock failure must not follow up with its own write under
            # the lock: that write would wait out the holder below.
            def boom(*a, **k):
                raise sqlite3.OperationalError("disk I/O error")
            monkeypatch.setattr(job_store, "_write_row", boom)
        holding, done = threading.Event(), threading.Event()

        def hold():
            with contextlib.closing(db.get_conn()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                holding.set()
                done.wait(10.0)
                conn.rollback()
        holder = threading.Thread(target=hold)
        holder.start()
        try:
            assert holding.wait(5.0)
            t0 = time.monotonic()
            with job_table._lock:
                ok = job_store.write_transition("st_held", job_table._jobs["st_held"])
            assert time.monotonic() - t0 < 2.0
            assert ok is False
            assert bg.get_status("st_held")["sync_error"]
            assert "st_held" in job_store._pending
        finally:
            done.set()
            holder.join(10)
            monkeypatch.undo()
            release.set()
            _finish()
        job_table._heartbeat_once()
        assert "st_held" not in job_store._pending
        bg.clear_job("st_held")


class TestRowsOfGoneOwners:
    def test_my_pid_with_another_instance_is_swept_a_live_other_pid_is_not(self, isolated_db):
        db.save_job_record("st_earlier", "running", owner_pid=os.getpid())
        _set_row("st_earlier", owner_instance="an-earlier-server")
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            db.save_job_record("st_other", "running", owner_pid=other.pid)
            _set_row("st_other", owner_instance="another-server")
            assert job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS) == 1
            assert db.get_job_record("st_other")["status"] == "running"
        finally:
            other.kill()
            other.wait(timeout=10)
        row = db.get_job_record("st_earlier")
        assert (row["status"], row["detail_state"], row["error"]) == (
            "cancelled", "interrupted", bg.INTERRUPTED_MESSAGE)

    def test_each_closed_row_gets_one_log_line_with_ids_and_kinds_only(self, isolated_db, monkeypatch):
        logged = app_log_lines(monkeypatch, "Interrupted job")
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait(timeout=30)
        rows = (("translate_7", "running", 0.4, "Ollama translation (A Private Title)"),
                ("transcribe_8", "queued", None, "Transcription (title #8)"),
                (f"{bg.BULK_POLL_JOB_PREFIX}3", "running", None, "Bulk translation (title #9)"))
        for job_id, status, progress, description in rows:
            db.save_job_record(job_id, status, progress=progress, description=description,
                               message="Reading C:/Users/Alex Example/a.mp3", owner_pid=gone.pid)
            _set_row(job_id, owner_instance="an-earlier-server")
        assert job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS) == 3
        assert sorted(logged) == sorted([
            "Interrupted job translate_7 (Ollama translation): was running at 40% when its server "
            "stopped (its process is gone); marked interrupted, not started again; left for the "
            "person to run again.",
            "Interrupted job transcribe_8 (Transcription): was queued, not started when its server "
            "stopped (its process is gone); marked interrupted, not started again; left for the "
            "person to run again.",
            "Interrupted job bulkpoll_3 (Bulk translation): was running when its server stopped "
            "(its process is gone); marked interrupted, the bulk batch resume at startup decides "
            "whether it runs again.",
        ])
        assert db.get_job_record("translate_7")["error"].endswith(
            "It was not started again: run it again from its page.")
        job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS)
        assert len(logged) == 3

    def test_a_stale_heartbeat_closes_a_dead_owners_row_not_a_live_ones(self, isolated_db):
        """A live owner that stopped heartbeating (paused, under a debugger)
        rewrites its row when it wakes, so heartbeat age must not close it."""
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait(timeout=30)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            for job_id, pid in (("st_paused", other.pid), ("st_dead", gone.pid)):
                db.save_job_record(job_id, "running", owner_pid=pid)
                _set_row(job_id, owner_instance="another-server", updated_at=time.time() - 3600)
            cutoff = time.time() - job_table.STALE_JOB_SECONDS
            assert job_store.close_stale("st_paused", cutoff) is False
            assert db.get_job_record("st_paused")["status"] == "running"
            assert job_store.close_stale("st_dead", cutoff) is True
        finally:
            other.kill()
            other.wait(timeout=10)
        assert db.get_job_record("st_dead")["detail_state"] == "interrupted"

    def test_a_live_pid_protects_a_quiet_row_only_up_to_the_ceiling(self, isolated_db):
        """After a hard kill and reboot an unrelated process can hold the dead
        server's pid; past the ceiling the row must close anyway."""
        from services import jobs_service
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            ages = {"st_reused": job_store.STALE_ALIVE_CEILING_SECONDS + 60,
                    "st_napping": job_table.STALE_JOB_SECONDS + 60}
            for job_id, age in ages.items():
                db.save_job_record(job_id, "running", owner_pid=other.pid)
                _set_row(job_id, owner_instance="another-server", updated_at=time.time() - age)
            assert jobs_service.is_stale(db.get_job_record("st_reused")) is True
            assert jobs_service.is_stale(db.get_job_record("st_napping")) is False
            cutoff = time.time() - job_table.STALE_JOB_SECONDS
            assert job_store.close_stale("st_napping", cutoff) is False
            assert job_store.close_stale("st_reused", cutoff) is True
        finally:
            other.kill()
            other.wait(timeout=10)
        assert db.get_job_record("st_napping")["status"] == "running"
        assert db.get_job_record("st_reused")["detail_state"] == "interrupted"

    def test_a_pid_now_naming_another_process_is_not_the_owner(self, isolated_db):
        """The owner was hard-killed and its pid went to another process: the
        start stamp in owner_instance no longer matches, so the row closes at
        once instead of after the ceiling. The row is fresh, so neither the
        heartbeat age nor the ceiling could have closed it."""
        from lib import pid as pid_lib
        from services import jobs_service
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            stamp = pid_lib.process_start_token(other.pid)
            if stamp is None:
                pytest.skip("this OS gives no process start stamp")
            owners = {"st_reused": "aaaa." + stamp + "0", "st_same": "bbbb." + stamp,
                      "st_unstamped": "an-older-version"}
            for job_id, instance in owners.items():
                db.save_job_record(job_id, "running", owner_pid=other.pid)
                _set_row(job_id, owner_instance=instance)
            assert job_store.owner_gone(db.get_job_record("st_reused")) is True
            assert jobs_service.is_stale(db.get_job_record("st_reused")) is True
            assert job_store.owner_gone(db.get_job_record("st_same")) is False
            assert job_store.owner_gone(db.get_job_record("st_unstamped")) is False
            assert job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS) == 1
        finally:
            other.kill()
            other.wait(timeout=10)
        assert db.get_job_record("st_reused")["detail_state"] == "interrupted"
        assert db.get_job_record("st_same")["status"] == "running"
        assert db.get_job_record("st_unstamped")["status"] == "running"

    def test_an_unreadable_start_stamp_is_no_evidence(self, monkeypatch):
        def boom(pid):
            raise OSError("denied")
        monkeypatch.setattr(job_store.pid_lib, "process_start_token", boom)
        assert job_store.pid_reused(os.getppid(), "aaaa.l-x-1") is False
        monkeypatch.setattr(job_store.pid_lib, "process_start_token", lambda pid: None)
        assert job_store.pid_reused(os.getppid(), "aaaa.l-x-1") is False

    def test_this_process_stamps_its_own_rows(self):
        from lib import pid as pid_lib
        stamp = pid_lib.process_start_token(os.getpid())
        if stamp is None:
            pytest.skip("this OS gives no process start stamp")
        assert job_store.INSTANCE_ID.endswith("." + stamp)
        assert job_store.pid_reused(os.getpid(), job_store.INSTANCE_ID) is False

    def test_my_own_row_with_a_write_still_pending_is_not_closed(self, isolated_db):
        """A job cleared from memory while its last write is owed: the row
        is this process's to write, not an earlier server's to close."""
        db.save_job_record("st_owed", "running", owner_pid=os.getpid())
        _set_row("st_owed", owner_instance=job_store.INSTANCE_ID)
        with job_table._lock:
            job_store._pending.add("st_owed")
        try:
            assert job_store.owner_gone(db.get_job_record("st_owed")) is False
            assert job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS) == 0
            assert db.get_job_record("st_owed")["status"] == "running"
        finally:
            with job_table._lock:
                job_store._pending.discard("st_owed")
        assert job_store.close_if_owner_gone(db.get_job_record("st_owed")) is True

    def test_a_close_loses_to_a_new_run_by_another_instance(self, isolated_db):
        db.save_job_record("st_race", "running", owner_pid=os.getpid())
        _set_row("st_race", owner_instance="an-earlier-server")
        seen = db.get_job_record("st_race")
        _set_row("st_race", owner_instance="a-new-server")   # a new run in between
        assert job_store.close_if_owner_gone(seen) is False
        assert db.get_job_record("st_race")["status"] == "running"

    def test_cancel_time_is_kept_and_does_not_refresh_staleness(self, isolated_db):
        db.save_job_record("st_flag", "running")
        _set_row("st_flag", updated_at=time.time() - 3600)
        before = db.get_job_record("st_flag")
        assert job_store.request_cancel("st_flag")
        first = db.get_job_record("st_flag")
        assert first["cancel_requested"] == 1 and first["cancel_requested_at"]
        assert first["updated_at"] == before["updated_at"]
        assert job_store.request_cancel("st_flag")
        assert db.get_job_record("st_flag")["cancel_requested_at"] == first["cancel_requested_at"]

    def test_force_stop_is_not_offered_for_a_job_not_live_here(self, isolated_db):
        """force_stop knows only this process's jobs: offering it for another
        process's job would answer 409."""
        from services import jobs_service
        from jobs import job_results
        db.save_job_record("st_hung", "running", owner_pid=os.getppid())
        _set_row("st_hung", kind="thread", cancel_requested_at=time.time() - 90)
        out = jobs_service.get_job("st_hung")
        assert out["can_force_stop"] is False
        for internal in ("owner_pid", "owner_instance", "detail_state", "sync_error",
                         "cancel_requested_at"):
            assert internal not in out
        assert out["kind"] == job_results.job_kind("st_hung")

    def test_a_sweep_between_the_two_writes_cannot_close_a_new_run(self, isolated_db, monkeypatch):
        db.save_job_record("st_mid", "running", owner_pid=os.getpid())
        _set_row("st_mid", owner_instance="an-earlier-server")
        seen = db.get_job_record("st_mid")
        sweeps = []
        # owner_gone waits on job_table._lock, which start_job holds
        # for the whole write; another process's sweep has no such lock, so
        # only the single transaction can keep its UPDATE out from between.
        monkeypatch.setattr(job_store, "owner_gone", lambda record: True)
        real_connect = job_store._connect

        class SweepBeforeOwnerUpdate:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, *a):
                if sql.startswith("UPDATE job_records SET kind") and not sweeps:
                    t = threading.Thread(
                        target=lambda: sweeps.append(job_store.close_if_owner_gone(seen)))
                    sweeps.append(t)
                    t.start()
                    t.join(0.3)   # long enough to land if nothing holds it off
                return self._conn.execute(sql, *a)

            def __getattr__(self, name):
                return getattr(self._conn, name)
        monkeypatch.setattr(job_store, "_connect",
                            lambda timeout=None: SweepBeforeOwnerUpdate(real_connect(timeout)))
        release = threading.Event()
        assert job_launch.start_job("st_mid", lambda: release.wait(5.0))
        try:
            sweeps[0].join(10)
            assert sweeps[1:] == [False]
            row = db.get_job_record("st_mid")
            assert (row["status"], row["owner_instance"]) == ("running", job_store.INSTANCE_ID)
        finally:
            release.set()
            _finish("st_mid")

    def test_the_requesters_cancel_time_stands_and_the_owner_adopts_it(self, isolated_db):
        release = threading.Event()
        assert job_launch.start_job("st_adopt", lambda: release.wait(5.0))
        try:
            asked = time.time() - 30
            _set_row("st_adopt", cancel_requested=1, cancel_requested_at=asked)
            bg._last_db_cancel_check.clear()
            assert bg.is_cancel_requested("st_adopt")
            assert bg.get_status("st_adopt")["cancel_requested_at"] == pytest.approx(asked)
            with job_table._lock:
                job_table._jobs["st_adopt"]["cancel_requested_at"] = time.time()
                job_store.write_transition("st_adopt", job_table._jobs["st_adopt"])
            assert db.get_job_record("st_adopt")["cancel_requested_at"] == pytest.approx(asked)
        finally:
            release.set()
            _finish("st_adopt")


class TestRetriesNeverHoldTheJobsLock:
    def test_a_blocked_retry_never_blocks_get_status(self, isolated_db, monkeypatch):
        real = db.save_job_record

        def fail_final(job_id, *a, **k):
            if k.get("status") == "done":
                raise sqlite3.OperationalError("disk I/O error")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", fail_final)
        assert job_launch.start_job("st_slow", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_slow")["status"] == "done")
        _finish()
        assert "st_slow" in job_store._pending
        blocked = []

        def locked_for_2s(job_id, *a, **k):
            if not blocked:
                blocked.append(1)
                time.sleep(2.0)
                raise sqlite3.OperationalError("database is locked")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", locked_for_2s)
        beat = threading.Thread(target=job_table._heartbeat_once)
        beat.start()
        assert _wait_for(lambda: blocked)
        worst = 0.0
        while beat.is_alive():
            t0 = time.monotonic()
            bg.get_status("st_slow")
            worst = max(worst, time.monotonic() - t0)
            time.sleep(0.005)
        beat.join()
        assert worst < 0.05
        assert db.get_job_record("st_slow")["status"] == "done"
        assert "st_slow" not in job_store._pending
        bg.clear_job("st_slow")

    def test_a_retry_that_raced_a_new_transition_is_written_again(self, isolated_db, monkeypatch):
        real = db.save_job_record
        release = threading.Event()
        assert job_launch.start_job("st_race2", lambda: release.wait(5.0))
        with job_table._lock:
            job_store._pending.add("st_race2")
        moved = []

        def transition_meanwhile(job_id, *a, **k):
            real(job_id, *a, **k)
            if not moved:
                moved.append(1)
                with job_table._lock:   # what a progress message change does
                    job_table._jobs["st_race2"]["message"] = "newer"
                    job_store.write_transition("st_race2", job_table._jobs["st_race2"])
                real(job_id, *a, **k)   # the older copy lands last
        monkeypatch.setattr(db, "save_job_record", transition_meanwhile)
        try:
            job_store.retry_pending()
            assert db.get_job_record("st_race2")["message"] == "newer"
            assert "st_race2" not in job_store._pending
        finally:
            release.set()
            _finish("st_race2")

    def test_a_second_retry_waits_for_the_one_in_flight(self, isolated_db, monkeypatch):
        """The heartbeat's retry and the exit flush's can overlap; the second
        would write an older copy that can land after the first returned."""
        real = job_store._write_row
        release = threading.Event()
        assert job_launch.start_job("st_two", lambda: release.wait(5.0))
        with job_table._lock:
            job_store._pending.add("st_two")
        inside, active, overlapped = threading.Event(), [], []

        def slow_write(job_id, job, result_json, timeout=None):
            overlapped.append(bool(active))
            active.append(1)
            inside.set()
            time.sleep(0.3)
            real(job_id, job, result_json, timeout)
            active.pop()
        monkeypatch.setattr(job_store, "_write_row", slow_write)
        first = threading.Thread(target=job_store.retry_pending)
        try:
            first.start()
            assert inside.wait(5.0)
            second = threading.Thread(target=job_store.retry_pending)
            second.start()
            first.join(5.0)
            second.join(5.0)
            assert not first.is_alive() and not second.is_alive()
            assert overlapped == [False]
            assert "st_two" not in job_store._pending
        finally:
            release.set()
            _finish("st_two")


    def test_a_sync_error_stored_after_a_newer_write_landed_is_rewritten(
            self, isolated_db, monkeypatch):
        real_save, real_store = db.save_job_record, job_store._store_sync_error
        failing = [True]

        def disk_error_once(job_id, *a, **k):
            if failing[0]:
                raise sqlite3.OperationalError("disk I/O error")
            return real_save(job_id, *a, **k)

        def store_after_a_transition(job_id, text, deadline=None):
            failing[0] = False
            with job_table._lock:   # lands before the older sync_error is stored
                job_table._jobs["st_stale"]["message"] = "newer"
                assert job_store.write_transition("st_stale", job_table._jobs["st_stale"])
            real_store(job_id, text, deadline)
        release = threading.Event()
        assert job_launch.start_job("st_stale", lambda: release.wait(5.0))
        monkeypatch.setattr(db, "save_job_record", disk_error_once)
        monkeypatch.setattr(job_store, "_store_sync_error", store_after_a_transition)
        try:
            with job_table._lock:
                job_store._pending.add("st_stale")
            job_store.retry_pending()
            row = db.get_job_record("st_stale")
            assert (row["message"], row["sync_error"]) == ("newer", None)
            assert "st_stale" not in job_store._pending
        finally:
            release.set()
            _finish("st_stale")

    def test_a_cleared_job_leaves_no_token_behind(self, isolated_db, monkeypatch):
        real = db.save_job_record

        def fail_final(job_id, *a, **k):
            if k.get("status") == "done":
                raise sqlite3.OperationalError("disk I/O error")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", fail_final)
        assert job_launch.start_job("st_gone", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_gone")["status"] == "done")
        _finish("st_gone")
        assert "st_gone" in job_store._pending and "st_gone" in job_store._last_write
        job_store.retry_pending()
        assert "st_gone" not in job_store._pending
        assert "st_gone" not in job_store._last_write

    def test_a_job_cleared_mid_retry_stays_owed_until_its_row_is_dropped(
            self, isolated_db, monkeypatch):
        real_save, real_drop = db.save_job_record, job_store._drop_cleared_row

        def fail_final(job_id, *a, **k):
            if k.get("status") == "done":
                raise sqlite3.OperationalError("disk I/O error")
            return real_save(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", fail_final)
        assert job_launch.start_job("st_mid_clear", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_mid_clear")["status"] == "done")
        _finish()

        def cleared_while_writing(job_id, *a, **k):
            real_save(job_id, *a, **k)
            with job_table._lock:   # clear_job's in-memory part
                bg._clear_job_locked(job_id)
        owed_while_dropping = []

        def drop(job_id, copy):
            with job_table._lock:
                owed_while_dropping.append(job_id in job_store._pending)
            real_drop(job_id, copy)
        monkeypatch.setattr(db, "save_job_record", cleared_while_writing)
        monkeypatch.setattr(job_store, "_drop_cleared_row", drop)
        job_store.retry_pending()
        assert owed_while_dropping == [True]
        assert "st_mid_clear" not in job_store._pending
        assert "st_mid_clear" not in job_store._last_write
        assert db.get_job_record("st_mid_clear") is None

    def test_a_queued_job_hears_a_cancel_from_another_process_on_the_heartbeat(self, isolated_db):
        job_settings.set_gpu_limit_enabled(True)
        release = threading.Event()
        assert job_launch.start_job("st_hb_a", lambda: release.wait(5.0), gpu_touching=True)
        assert job_launch.start_job("st_hb_b", lambda: None, gpu_touching=True)
        try:
            assert bg.get_status("st_hb_b")["status"] == "queued"
            assert job_store.request_cancel("st_hb_b")    # what another server's Cancel writes
            bg._last_db_cancel_check.clear()
            job_store._heartbeat_tick()
            assert bg.get_status("st_hb_b")["status"] == "cancelled"
            assert db.get_job_record("st_hb_b")["status"] == "cancelled"
            assert "st_hb_b" not in bg._last_db_cancel_check
        finally:
            release.set()
            _finish("st_hb_a", "st_hb_b")

    def test_one_failed_beat_does_not_raise_out_of_the_heartbeat(self, isolated_db, monkeypatch):
        def boom():
            raise RuntimeError("reconcile failed")
        monkeypatch.setattr(job_runner, "reconcile_dead_workers", boom)
        job_table._heartbeat_once()


class TestExitFlush:
    def test_a_running_row_is_closed_as_interrupted_and_its_gpu_slot_freed(self, isolated_db):
        job_settings.set_gpu_limit_enabled(True)
        release = threading.Event()
        assert job_launch.start_job("st_exit", lambda: release.wait(5.0), gpu_touching=True)
        try:
            assert "ui:st_exit" in _gpu_holders()
            job_store.flush_at_exit()
            row = db.get_job_record("st_exit")
            assert (row["status"], row["detail_state"], row["error"]) == (
                "cancelled", "interrupted", bg.INTERRUPTED_MESSAGE)
            assert "ui:st_exit" not in _gpu_holders()
        finally:
            release.set()
            _finish("st_exit")

    def test_a_job_still_running_after_a_clean_stop_reads_as_stopped(self, isolated_db,
                                                                      monkeypatch):
        release = threading.Event()
        assert job_launch.start_job("st_exit_stop", lambda: release.wait(5.0))
        try:
            monkeypatch.setattr(job_launch, "_stopping", True)
            job_store.flush_at_exit()
            row = db.get_job_record("st_exit_stop")
            assert (row["status"], row["detail_state"], row["error"]) == (
                "cancelled", "interrupted", bg.STOPPED_MESSAGE)
        finally:
            release.set()
            _finish("st_exit_stop")

    def test_a_queued_gpu_jobs_slot_name_is_left_alone(self, isolated_db):
        job_settings.set_gpu_limit_enabled(True)
        release = threading.Event()
        assert job_launch.start_job("st_ex_a", lambda: release.wait(5.0), gpu_touching=True)
        assert job_launch.start_job("st_ex_b", lambda: None, gpu_touching=True)
        try:
            assert bg.get_status("st_ex_b")["status"] == "queued"
            with contextlib.closing(db.get_conn()) as conn:   # another process's job
                conn.execute("INSERT INTO gpu_lock (id, holder, description, acquired_at, heartbeat_at, "
                             "owner_pid, owner_instance) VALUES (2, 'ui:st_ex_b', 'x', ?, ?, ?, 'other')",
                             (time.time(), time.time(), os.getpid() + 1))
                conn.commit()
            job_store.flush_at_exit()
            assert "ui:st_ex_b" in _gpu_holders()
            assert "ui:st_ex_a" not in _gpu_holders()
        finally:
            release.set()
            _finish("st_ex_a")

    def test_flush_keeps_to_its_budget_on_a_locked_database(self, isolated_db, monkeypatch):
        real = db.save_job_record

        def fail_final(job_id, *a, **k):
            if k.get("status") == "done":
                raise sqlite3.OperationalError("disk I/O error")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", fail_final)
        assert job_launch.start_job("st_ex_pending", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_ex_pending")["status"] == "done")
        _finish()
        release = threading.Event()
        assert job_launch.start_job("st_ex_live", lambda: release.wait(5.0))

        class Locked:
            """Waits out its busy timeout (sqlite's 5 s unless set), then fails."""
            def __init__(self):
                self.wait = 5.0

            def execute(self, sql, *a):
                if sql.startswith("PRAGMA busy_timeout"):
                    self.wait = int(sql.rsplit("=", 1)[1]) / 1000
                    return
                time.sleep(self.wait)
                raise sqlite3.OperationalError("database is locked")

            def close(self):
                pass
        real_conn = db.get_conn
        monkeypatch.setattr(db, "get_conn", Locked)
        monkeypatch.setattr(job_store, "EXIT_FLUSH_SECONDS", 0.5)
        try:
            t0 = time.monotonic()
            job_store.flush_at_exit()
            assert time.monotonic() - t0 < 3.0
        finally:
            monkeypatch.setattr(db, "get_conn", real_conn)
            release.set()
            _finish("st_ex_live")
            # The heartbeat's own retry may be asleep inside the Locked fake with
            # _retry_lock held (up to its 5 s busy wait); the next test's flush
            # would then wait out its whole budget for that lock.
            assert _wait_for(lambda: not job_store._retry_lock.locked(), timeout=10.0)
        assert "st_ex_pending" in job_store._pending
        bg.clear_job("st_ex_pending")

    def test_flush_retries_a_pending_write_first(self, isolated_db, monkeypatch):
        real = db.save_job_record

        def fail_final(job_id, *a, **k):
            if k.get("status") == "done":
                raise sqlite3.OperationalError("disk I/O error")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", fail_final)
        assert job_launch.start_job("st_exit_pending", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_exit_pending")["status"] == "done")
        _finish()
        monkeypatch.setattr(db, "save_job_record", real)
        job_store.flush_at_exit()
        assert db.get_job_record("st_exit_pending")["status"] == "done"
        assert "st_exit_pending" not in job_store._pending
        bg.clear_job("st_exit_pending")

    def test_flush_waits_for_a_retry_already_writing_the_row(self, isolated_db, monkeypatch):
        real = db.save_job_record
        failing = [True]

        def save(job_id, *a, **k):
            if k.get("status") == "done" and failing[0]:
                raise sqlite3.OperationalError("disk I/O error")
            return real(job_id, *a, **k)
        monkeypatch.setattr(db, "save_job_record", save)
        assert job_launch.start_job("st_exit_race", lambda: None)
        assert _wait_for(lambda: bg.get_status("st_exit_race")["status"] == "done")
        _finish()
        assert "st_exit_race" in job_store._pending
        # A heartbeat retry is mid-write on the row when the exit flush starts.
        in_write, release, flushed = threading.Event(), threading.Event(), threading.Event()

        def blocking(job_id, *a, **k):
            if k.get("status") == "done":
                in_write.set()
                assert release.wait(10.0)
            return real(job_id, *a, **k)
        failing[0] = False
        monkeypatch.setattr(db, "save_job_record", blocking)
        retry = threading.Thread(target=job_store.retry_pending)
        retry.start()
        assert in_write.wait(5.0)
        flush = threading.Thread(target=lambda: (job_store.flush_at_exit(), flushed.set()))
        flush.start()
        # It queues behind the retry (same lock) instead of racing it.
        assert not flushed.wait(0.3)
        release.set()
        retry.join(5.0)
        assert flushed.wait(5.0)
        flush.join(5.0)
        assert db.get_job_record("st_exit_race")["status"] == "done"
        assert "st_exit_race" not in job_store._pending
        bg.clear_job("st_exit_race")


_OWNER_SCRIPT = r"""
import os, sys, threading
sys.path.insert(0, sys.argv[2])
import db
from jobs import job_launch, job_store
db.configure_library_dir(sys.argv[1])
job_store.register_exit_flush()   # as the server's lifespan does
job_launch.start_job("st_owner", lambda: threading.Event().wait(60))
assert db.get_job_record("st_owner")["status"] == "running"
if sys.argv[3] == "kill":
    os._exit(1)   # what SIGKILL or a crash leaves: no atexit
"""


@pytest.mark.parametrize("how", ["exit", "kill"])
def test_an_exited_server_leaves_no_running_row(isolated_db, how):
    """A clean exit closes the row itself (the server's atexit hook); a hard kill skips atexit,
    so the next start's sweep closes it. Either way it ends interrupted."""
    proc = subprocess.run([sys.executable, "-c", _OWNER_SCRIPT, db.LIBRARY_DIR, REPO, how],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == (1 if how == "kill" else 0), proc.stderr
    row = db.get_job_record("st_owner")
    if how == "kill":
        assert row["status"] == "running"
        assert job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS) == 1
        row = db.get_job_record("st_owner")
    assert (row["status"], row["detail_state"], row["error"]) == (
        "cancelled", "interrupted", bg.INTERRUPTED_MESSAGE)


@pytest.mark.parametrize("module", ["jobs", "jobs.job_store"])
def test_each_jobs_module_imports_alone(module):
    proc = subprocess.run([sys.executable, "-c", f"import {module}"], cwd=REPO,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_importing_the_store_registers_no_exit_hook():
    script = ("import atexit; calls = []; "
              "atexit.register = lambda fn, *a, **k: calls.append(fn.__module__); "
              "import jobs.job_store; print(calls.count('jobs.job_store'))")
    proc = subprocess.run([sys.executable, "-c", script], cwd=REPO,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "0"


def test_starting_the_server_registers_the_exit_flush_once(isolated_db, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import atexit
    import api.background as api_bg
    from fastapi.testclient import TestClient
    from api.api_config import ApiSettings
    from api.server import create_app
    for name in ("start_background_services", "start_gpu_queue_poller", "stop_gpu_queue_poller",
                 "start_reeval_scheduler", "stop_reeval_scheduler"):
        monkeypatch.setattr(api_bg, name, lambda *a: None)
    monkeypatch.setattr(api_bg, "start_remote_health_monitor", lambda settings: None)
    monkeypatch.setattr(api_bg, "stop_remote_health_monitor", lambda: None)
    registered = []
    monkeypatch.setattr(atexit, "register", lambda fn, *a, **k: registered.append(fn))
    monkeypatch.setattr(job_store, "_exit_hook_registered", False)
    for _ in range(2):
        with TestClient(create_app(ApiSettings(background_services=True))):
            pass
    assert registered.count(job_store._flush_unless_flushed) == 1


def test_the_exit_hook_skips_a_flush_shutdown_already_ran(isolated_db, monkeypatch):
    runs = []
    monkeypatch.setattr(job_store, "_flushed", False)
    real = job_store.flush_at_exit
    monkeypatch.setattr(job_store, "flush_at_exit", lambda: (runs.append(1), real()))
    job_store.flush_at_exit()          # shutdown_service.stop_services
    job_store._flush_unless_flushed()  # atexit
    assert len(runs) == 1


class TestInterruptedOutcome:
    def test_a_row_closed_by_a_restart_lists_as_interrupted_not_cancelled(self, isolated_db):
        """The sweep stores a dead owner's row as cancelled; the job list must
        still tell it apart from a job someone cancelled."""
        from services import jobs_service
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait(timeout=30)
        db.save_job_record("st_restarted", "running", owner_pid=gone.pid)
        _set_row("st_restarted", owner_instance="another-server")
        db.save_job_record("st_user_cancel", "cancelled")
        listed = {j["job_id"]: j for j in jobs_service.list_jobs()}
        restarted = listed["st_restarted"]
        assert restarted["status"] == "cancelled"
        assert restarted["outcome"] == "interrupted"
        assert restarted["outcome_message"] == bg.INTERRUPTED_MESSAGE
        assert listed["st_user_cancel"]["outcome"] == "cancelled"


class TestFreshActive:
    """One rule for "is such a job still on": live in this process, or a
    queued/running row written within STALE_JOB_SECONDS by another one."""

    @pytest.fixture(autouse=True)
    def _jobs(self, isolated_db, monkeypatch):
        self.live = {}
        monkeypatch.setattr(bg, "list_all_jobs", lambda: dict(self.live))

    def test_a_live_job_counts_by_id_prefix_or_any(self):
        self.live["dub_1"] = {"status": "running"}
        assert job_store.fresh_active(job_ids={"dub_1", "narration_1"}) is True
        assert job_store.fresh_active(prefix="dub_") is True
        assert job_store.fresh_active() is True
        assert job_store.fresh_active(job_ids={"dub_2"}) is False
        assert job_store.fresh_active(prefix="narration_") is False

    def test_a_finished_live_job_does_not_count(self):
        self.live["dub_1"] = {"status": "done"}
        assert job_store.fresh_active() is False

    def test_exclude_drops_one_id_from_both_sources(self):
        self.live["dub_1"] = {"status": "running"}
        db.save_job_record("dub_1", "running")
        assert job_store.fresh_active(exclude="dub_1") is False
        assert job_store.fresh_active(job_ids={"dub_1"}, exclude="dub_1") is False

    def test_a_row_counts_until_it_goes_stale(self, monkeypatch):
        db.save_job_record("source_import_x", "queued")
        db.save_job_record("translate_3", "done")
        real = time.time()
        monkeypatch.setattr(time, "time", lambda: real + job_table.STALE_JOB_SECONDS - 60)
        assert job_store.fresh_active(prefix="source_import_") is True
        assert job_store.fresh_active(job_ids={"translate_3"}) is False
        monkeypatch.setattr(time, "time", lambda: real + job_table.STALE_JOB_SECONDS + 60)
        assert job_store.fresh_active(prefix="source_import_") is False
        assert job_store.fresh_active() is False


def test_fresh_active_reads_rows_by_key_not_the_whole_table(isolated_db, monkeypatch):
    import time
    from jobs import job_store
    db.save_job_record("dub_7", "running")
    db.save_job_record("dub_8", "finished")
    monkeypatch.setattr(db, "list_job_records", lambda *a: pytest.fail("scanned the table"))
    ids = [f"job_{i}" for i in range(60)]
    assert job_store.fresh_active(job_ids=[*ids, "dub_7"])
    assert not job_store.fresh_active(job_ids=[*ids, "dub_8"])
    assert job_store.fresh_active(prefix="dub_")
    assert not job_store.fresh_active(job_ids=[*ids, "dub_7"], exclude="dub_7")
    with contextlib.closing(db.get_conn()) as conn, conn:
        conn.execute("UPDATE job_records SET updated_at = ? WHERE job_id = 'dub_7'", (time.time() - 10**6,))
    assert not job_store.fresh_active(job_ids=[*ids, "dub_7"])


def test_the_sweep_reports_the_rows_it_closed(isolated_db):
    from jobs import job_store, job_table
    db.save_job_record("translate_7", "running", description="Translation (drama #7)",
                       owner_pid=os.getpid())
    _set_row("translate_7", owner_instance="an-earlier-server")
    closed = []
    assert job_store.sweep_dead_owners(job_table.STALE_JOB_SECONDS, closed_out=closed) == 1
    assert [r["job_id"] for r in closed] == ["translate_7"]
    assert closed[0]["description"] == "Translation (drama #7)"
