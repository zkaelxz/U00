"""services/gpu_process_job.run_in_child with real spawned children: a large
result, a raising body, the deadline, Cancel, per-line items, and the
parent-side deadline for a child that never starts its own timer. The
retranscribe_timeout_s formula is pinned here too."""
import os
import queue
import signal
import tempfile
import threading
import time

import pytest

import background_jobs
from jobs import job_launch, job_runner
import storage
from services import gpu_process_job, retranscribe_worker


def hang_body(marker, scratch_dir, result_queue):
    """Worker body whose model call never returns."""
    with open(marker, "w") as f:
        f.write(str(os.getpid()))
    time.sleep(600)


def big_body(size, scratch_dir, result_queue):
    result_queue.put(("ok", {"blob": "x" * size}))


def huge_item_body(size, scratch_dir, result_queue):
    result_queue.put(("item", {"blob": "x" * size}))
    result_queue.put(("ok", {}))


def raising_body(secret, scratch_dir, result_queue):
    raise ValueError(f"boom token={secret}")


def items_then_hang_body(marker, scratch_dir, result_queue):
    result_queue.put(("item", {"n": 1}))
    result_queue.put(("item", {"n": 2}))
    hang_body(marker, scratch_dir, result_queue)


def crash_on_gpu_body(windows, use_gpu, scratch_dir, result_queue):
    """Hears one window, then dies on the GPU the way a native access violation
    does: no Python error, no result."""
    for n, (key,) in enumerate(windows):
        if use_gpu and n == 1:
            time.sleep(0.5)    # the first item reaches the parent first
            os.kill(os.getpid(), signal.SIGSEGV)
        result_queue.put(("item", {"id": key, "gpu": use_gpu}))
    result_queue.put(("ok", {"on_gpu": use_gpu}))


def stuck_entry(body, timeout_s, scratch_dir, *args_and_queue):
    """A worker stuck before its watchdog starts (a hung import)."""
    *args, _queue = args_and_queue
    body(*args, scratch_dir, _queue)


def _app_log_text(isolated_db):
    import applog
    for h in applog.get_logger().handlers:
        h.flush()
    path = os.path.join(isolated_db.LIBRARY_DIR, "logs", "app.log")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read()


def wait_until(predicate, what, timeout=60):
    deadline = time.time() + timeout
    while not predicate():
        assert time.time() < deadline, what
        time.sleep(0.05)


def pid_gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def scratch_dirs(job_id):
    return [d for d in os.listdir(storage.temp_root()) if d.startswith(job_id)]


def test_a_large_result_comes_back_through_the_result_file(isolated_db):
    result = gpu_process_job.run_in_child(
        "gpujob_big", big_body, (50_000,), timeout_s=60)
    assert len(result["blob"]) == 50_000
    assert not scratch_dirs("gpujob_big")


def test_a_raising_body_becomes_a_plain_redacted_child_failed(isolated_db):
    secret = "sk-ant-api03-" + "a" * 40
    with pytest.raises(gpu_process_job.ChildFailed) as err:
        gpu_process_job.run_in_child("gpujob_raise", raising_body, (secret,), timeout_s=60)
    assert "boom" in str(err.value) and secret not in str(err.value)
    assert not scratch_dirs("gpujob_raise")
    log = _app_log_text(isolated_db)
    assert "job gpujob_raise: GPU worker failed: ValueError: boom" in log
    assert "worker traceback:" in log and "raising_body" in log
    assert secret not in log


def test_the_worker_deadline_ends_the_run_and_the_worker_is_gone(isolated_db, tmp_path):
    marker = str(tmp_path / "started")
    started = time.monotonic()
    with pytest.raises(gpu_process_job.ChildFailed) as err:
        gpu_process_job.run_in_child("gpujob_timeout", hang_body, (marker,), timeout_s=2)
    assert time.monotonic() - started < 30
    assert str(err.value) == gpu_process_job.TIMEOUT_MESSAGE
    assert str(tmp_path) not in str(err.value)
    wait_until(lambda: pid_gone(int(open(marker).read())), "the worker outlived the run", 10)
    assert not scratch_dirs("gpujob_timeout")


def test_the_parent_deadline_frees_a_child_that_never_starts_its_timer(
        isolated_db, tmp_path, monkeypatch):
    # With no grace and a long worker timeout only the parent's deadline can fire.
    monkeypatch.setattr(gpu_process_job, "PARENT_GRACE_S", -298)
    marker = str(tmp_path / "started")
    started = time.monotonic()
    with pytest.raises(gpu_process_job.ChildFailed) as err:
        gpu_process_job.run_in_child("gpujob_parent", hang_body, (marker,), timeout_s=300)
    assert time.monotonic() - started < 30
    assert str(err.value) == gpu_process_job.TIMEOUT_MESSAGE
    wait_until(lambda: pid_gone(int(open(marker).read())), "the worker outlived the run", 10)


def test_past_its_budget_the_job_says_it_is_waiting_for_the_worker(
        isolated_db, tmp_path, monkeypatch):
    # The worker's watchdog never gets to fire; the parent's backstop does.
    monkeypatch.setattr(gpu_process_job, "PARENT_GRACE_S", 3)
    monkeypatch.setattr(gpu_process_job, "process_entry", stuck_entry)
    marker = str(tmp_path / "started")
    messages, outcome = [], []
    real = background_jobs.update_progress
    monkeypatch.setattr(background_jobs, "update_progress",
                        lambda job_id, frac, message="": (messages.append(message),
                                                          real(job_id, frac, message)))

    def job():
        try:
            gpu_process_job.run_in_child("gpujob_stop", hang_body, (marker,), timeout_s=1)
        except gpu_process_job.ChildFailed as exc:
            outcome.append(str(exc))
    assert job_launch.start_job("gpujob_stop", job, description="Stuck")
    assert job_runner.wait_for_job_threads(60)
    assert outcome == [gpu_process_job.TIMEOUT_MESSAGE]
    assert messages == [gpu_process_job.STOPPING_MESSAGE]
    background_jobs.clear_job("gpujob_stop")


def test_cancel_kills_the_worker_and_keeps_the_items_already_sent(isolated_db, tmp_path):
    marker = str(tmp_path / "started")
    items, outcome = [], []

    def job():
        try:
            gpu_process_job.run_in_child(
                "gpujob_cancel", items_then_hang_body, (marker,), timeout_s=300,
                on_item=items.append)
        except background_jobs.JobCancelled:
            outcome.append("cancelled")
    assert job_launch.start_job("gpujob_cancel", job, description="Hanging")
    wait_until(lambda: os.path.getsize(marker) > 0 and len(items) == 2
               if os.path.exists(marker) else False, "worker never got going")
    pid = int(open(marker).read())
    background_jobs.request_cancel("gpujob_cancel")
    job_runner.wait_for_job_threads(30)
    assert outcome == ["cancelled"] and items == [{"n": 1}, {"n": 2}]
    wait_until(lambda: pid_gone(pid), "Cancel did not kill the worker", 10)
    assert not scratch_dirs("gpujob_cancel")


class _FakeProc:
    exitcode = 3221225477    # a native access violation on Windows

    def __init__(self, alive_until):
        self._alive_until = alive_until

    def is_alive(self):
        return time.monotonic() < self._alive_until


class _LateChannel:
    """Delivers one item at a set time, like a feeder thread that is slow."""

    def __init__(self, item, at):
        self._item, self._at = item, at

    def get(self, timeout):
        time.sleep(timeout)
        if self._item is not None and time.monotonic() >= self._at:
            item, self._item = self._item, None
            return item
        raise queue.Empty


def test_a_result_landing_after_the_child_exits_is_not_lost(isolated_db):
    now = time.monotonic()
    result = gpu_process_job._await_child(
        "gpujob_late", _FakeProc(now), _LateChannel(("ok", {"n": 1}), now + 0.6),
        0.1, now + 30, now + 30, None)
    assert result == {"n": 1}


def test_a_child_that_exits_with_nothing_is_lost_after_the_grace(isolated_db, monkeypatch):
    monkeypatch.setattr(gpu_process_job, "EXIT_DRAIN_GRACE_S", 0.3)
    now = time.monotonic()
    with pytest.raises(gpu_process_job.ChildFailed) as err:
        gpu_process_job._await_child(
            "gpujob_lost", _FakeProc(now), _LateChannel(None, 0), 0.1, now + 30, now + 30, None)
    assert str(err.value) == job_runner.WORKER_LOST_MESSAGE
    assert time.monotonic() - now >= 0.3
    assert "job gpujob_lost: GPU worker failed: worker exited with code 3221225477" \
        in _app_log_text(isolated_db)


def test_a_raising_on_item_becomes_a_plain_redacted_child_failed(isolated_db):
    secret = "sk-ant-api03-" + "a" * 40

    def on_item(_item):
        raise RuntimeError(f"db write failed {secret}")

    now = time.monotonic()
    channel = _LateChannel(("item", {"n": 1}), now)
    with pytest.raises(gpu_process_job.ChildFailed) as err:
        gpu_process_job._await_child(
            "gpujob_onitem", _FakeProc(now + 30), channel, 0.01, now + 30, now + 30, on_item)
    assert "db write failed" in str(err.value) and secret not in str(err.value)


def test_a_cancelling_on_item_surfaces_as_a_cancel(isolated_db):
    def on_item(_item):
        raise background_jobs.JobCancelled("gpujob_oncancel")

    now = time.monotonic()
    channel = _LateChannel(("item", {"n": 1}), now)
    with pytest.raises(background_jobs.JobCancelled):
        gpu_process_job._await_child(
            "gpujob_oncancel", _FakeProc(now + 30), channel, 0.01, now + 30, now + 30, on_item)


def test_a_huge_item_from_a_real_child_arrives_whole(isolated_db):
    items = []
    gpu_process_job.run_in_child(
        "gpujob_hugeitem", huge_item_body, (50_000,), timeout_s=60, on_item=items.append)
    assert len(items[0]["blob"]) == 50_000


def test_give_up_ends_the_process_even_if_the_queue_flush_blocks(monkeypatch, tmp_path):
    release = threading.Event()
    exited = []

    class BlockedQueue:
        def put(self, item):
            pass

        def close(self):
            pass

        def join_thread(self):
            release.wait(30)

    # run_worker points tempfile at the job's scratch folder for good.
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    monkeypatch.setattr(gpu_process_job, "FLUSH_TIMEOUT_S", 0.2)
    monkeypatch.setattr(gpu_process_job.process_worker, "start_own_process_group", lambda: None)
    monkeypatch.setattr(gpu_process_job.os, "_exit", lambda code: exited.append(code))

    def body(scratch_dir, result_queue):
        # Outlives the 0.05 s deadline so give_up runs while the body is busy.
        deadline = time.monotonic() + 3
        while not exited and time.monotonic() < deadline:
            time.sleep(0.02)

    try:
        gpu_process_job.run_worker(body, 0.05, str(tmp_path / "scratch"), BlockedQueue())
        # Before release: only the bounded flush can have let the exit happen.
        assert exited == [0]
    finally:
        release.set()


def test_timeout_formula_has_a_per_line_term_and_scales_with_audio():
    fn = retranscribe_worker.retranscribe_timeout_s
    assert fn(0.0) >= 1800
    assert fn(100.0, 1) - fn(0.0, 1) == 100 * retranscribe_worker._PER_AUDIO_S
    # Whisper pads each clip to 30 s, so 200 one-second lines need far more
    # than their 200 s of audio suggests.
    assert fn(200.0, 200) - fn(200.0, 1) == 199 * retranscribe_worker._PER_WINDOW_S
    assert fn(200.0, 200) >= 1800 + 200 * 30


class _ScriptedChannel:
    def __init__(self, items):
        self.items = list(items)

    def get(self, timeout=None):
        if self.items:
            return self.items.pop(0)
        raise queue.Empty


class _LiveProc:
    def is_alive(self):
        return True


def test_a_stage_item_from_the_child_shows_the_stage_and_ends_with_the_run(isolated_db):
    seen = {}
    assert job_launch.start_job("stage_job", lambda: None)
    assert job_runner.wait_for_job_threads(5.0)
    with background_jobs._lock:
        background_jobs._jobs["stage_job"]["status"] = "running"
    channel = _ScriptedChannel([("stage", 0.2, "Loading the model"),
                                ("item", {"n": 1})])

    def on_item(_item):
        seen.update(background_jobs.get_status("stage_job"))
        channel.items.append(("ok", {"done": True}))
    result = gpu_process_job._await_child("stage_job", _LiveProc(), channel, 0.01,
                                          time.monotonic() + 30, time.monotonic() + 60, on_item)
    assert result == {"done": True}
    # While the stage was loading the job said so and did not claim progress,
    # which is what stretches the "may be stalled" warning to 15 minutes.
    assert "Loading the model" in seen["message"]
    assert seen["can_report_progress"] is False
    background_jobs.clear_job("stage_job")


def test_the_stopping_message_is_not_overwritten_by_a_running_stage_ticker(isolated_db):
    assert job_launch.start_job("stop_job", lambda: None)
    assert job_runner.wait_for_job_threads(5.0)
    with background_jobs._lock:
        background_jobs._jobs["stop_job"]["status"] = "running"
    ticker = background_jobs.stage_ticker("stop_job", "Loading the model", interval=0.02).start()
    stage = {"ticker": ticker}
    try:
        with pytest.raises(gpu_process_job.ChildFailed):
            gpu_process_job._read_child_items(
                "stop_job", _LiveProc(), _ScriptedChannel([]), 0.01,
                time.monotonic() - 1, time.monotonic() + 0.4, None, stage)
        assert background_jobs.get_status("stop_job")["message"] == gpu_process_job.STOPPING_MESSAGE
    finally:
        ticker.stop()
        background_jobs.clear_job("stop_job")


def _crash_args(windows, use_gpu):
    return (list(windows), use_gpu)


@pytest.mark.skipif(os.name == "nt", reason="crashes the child with SIGSEGV")
def test_a_gpu_worker_crash_reruns_the_unfinished_windows_on_the_cpu(isolated_db, monkeypatch):
    monkeypatch.setattr(gpu_process_job, "EXIT_DRAIN_GRACE_S", 0.5)
    entries = []
    result, reason = gpu_process_job.run_with_cpu_retry(
        "gpujob_crash", crash_on_gpu_body, [("a",), ("b",), ("c",)], _crash_args,
        lambda windows: 60, use_gpu=True, entry_key="id", on_item=entries.append)
    assert entries == [{"id": "a", "gpu": True}, {"id": "b", "gpu": False},
                       {"id": "c", "gpu": False}]
    assert result == {"on_gpu": False}
    assert reason == f"GPU worker crashed, exit code {-signal.SIGSEGV}"
    assert "running the 2 unfinished of 3 on the CPU" in _app_log_text(isolated_db)
    assert not scratch_dirs("gpujob_crash")


def exits_quietly_body(scratch_dir, result_queue):
    os._exit(3)


def test_a_worker_that_exits_without_a_native_crash_is_not_run_again(isolated_db, monkeypatch):
    monkeypatch.setattr(gpu_process_job, "EXIT_DRAIN_GRACE_S", 0.3)
    with pytest.raises(gpu_process_job.ChildFailed) as err:
        gpu_process_job.run_with_cpu_retry(
            "gpujob_quiet", exits_quietly_body, [("a",)], lambda windows, use_gpu: (),
            lambda windows: 60, use_gpu=True, entry_key="id", on_item=lambda e: None)
    assert not isinstance(err.value, gpu_process_job.ChildCrashed)
    assert str(err.value) == job_runner.WORKER_LOST_MESSAGE


def _fake_children(monkeypatch, outcomes):
    """run_in_child stand-in: each call sends its items then raises or returns."""
    calls = []

    def run(job_id, body, args, *, timeout_s, on_item=None, **kw):
        calls.append(args)
        items, end = outcomes[len(calls) - 1]
        for item in items:
            on_item(item)
        if isinstance(end, Exception):
            raise end
        return end
    monkeypatch.setattr(gpu_process_job, "run_in_child", run)
    return calls


def _crash():
    return gpu_process_job.ChildCrashed(job_runner.WORKER_LOST_MESSAGE, 3221225477)


def test_a_cpu_worker_crash_is_not_run_again(isolated_db, monkeypatch):
    calls = _fake_children(monkeypatch, [([{"id": "a"}], _crash())])
    with pytest.raises(gpu_process_job.ChildCrashed):
        gpu_process_job.run_with_cpu_retry(
            "gpujob_cpu_crash", crash_on_gpu_body, [("a",), ("b",)], _crash_args,
            lambda w: 60, use_gpu=False, entry_key="id", on_item=lambda e: None)
    assert len(calls) == 1


def test_a_crash_of_the_cpu_rerun_too_raises_and_keeps_what_was_heard(isolated_db, monkeypatch):
    calls = _fake_children(monkeypatch, [([{"id": "a"}], _crash()),
                                         ([{"id": "b"}], _crash())])
    entries = []
    with pytest.raises(gpu_process_job.ChildCrashed):
        gpu_process_job.run_with_cpu_retry(
            "gpujob_twice", crash_on_gpu_body, [("a",), ("b",), ("c",)], _crash_args,
            lambda w: 60, use_gpu=True, entry_key="id", on_item=entries.append)
    assert calls == [([("a",), ("b",), ("c",)], True), ([("b",), ("c",)], False)]
    assert entries == [{"id": "a"}, {"id": "b"}]


def test_an_error_or_timeout_the_worker_reported_is_not_run_again(isolated_db, monkeypatch):
    calls = _fake_children(monkeypatch, [([], gpu_process_job.ChildFailed("boom"))])
    with pytest.raises(gpu_process_job.ChildFailed) as err:
        gpu_process_job.run_with_cpu_retry(
            "gpujob_err", crash_on_gpu_body, [("a",)], _crash_args,
            lambda w: 60, use_gpu=True, entry_key="id", on_item=lambda e: None)
    assert not isinstance(err.value, gpu_process_job.ChildCrashed)
    assert len(calls) == 1


def test_a_crash_after_every_window_was_heard_does_not_start_a_cpu_run(isolated_db, monkeypatch):
    calls = _fake_children(monkeypatch, [([{"id": "a"}], _crash())])
    result, reason = gpu_process_job.run_with_cpu_retry(
        "gpujob_late", crash_on_gpu_body, [("a",)], _crash_args,
        lambda w: 60, use_gpu=True, entry_key="id", on_item=lambda e: None)
    assert (result, reason) == ({}, "GPU worker crashed, exit code 3221225477")
    assert len(calls) == 1
