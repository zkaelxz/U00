"""jobs/job_runner.py -- runs a started job and handles how it ends.

The thread runner (_spawn) and the process watcher (_process_watcher) record
each run's outcome, free its GPU slot and promote the next queued GPU job;
also the failed-start path, dead-worker reconciliation and waiting for job
threads to exit. Deciding whether a job may start is jobs/job_launch.py's.
"""

import enum
import multiprocessing
import queue
import threading
import time
import traceback
from typing import Final

import db
from engine_backends.redaction import redact_secrets
import gpu_probe
from jobs import job_process_result
from jobs import crash_retry, warm_worker
from lib import storage_errors
from lib.errors import exception_text
from background_jobs import (CANCELLING_MESSAGE, JobCancelled, _db_cancel_requested, _forget_cancel_check,
                             _interrupted_by_stop_locked, is_cancel_requested, stage_ticker, update_progress)
from jobs.job_process_kill import _stop_process, kill_tree, reap_worker
from jobs import user_caps
from jobs.gpu_queue import (GPU_WAIT_MESSAGE, _gpu_queue, _gpu_slot_available_locked, _left_unstarted_hooks,
                            _refresh_queue_messages_locked, _release_gpu_slot, _run_finish_hooks,
                            _running_gpu_job_count_locked, _sort_fair_locked)
from jobs import job_stats
from jobs.job_settings import _notify_job_finished, get_gpu_max_parallel
from jobs.job_table import _job_threads, _jobs, _lock, _mirror_locked, _warn, _workers


def _timing_start(job_id, thread_job=True):
    """(job_timing): a job's per-stage
    timing run starts when it actually runs. Never raises."""
    try:
        import job_timing
        token = job_timing.start_run(job_id)
        if thread_job:
            job_timing.set_current_job(job_id)
        return token
    except Exception:
        return None


def _log_activity(job_id, token, gpu_touching):
    """One activity_log row per run that really started; `token` is the run's start time."""
    if token is None:
        return
    job = _jobs.get(job_id) or {}
    status = job.get("status")
    if status not in ("done", "error", "cancelled"):
        return   # a run sent back to the queue (waiting for memory) has not ended
    if (job.get("started_at") or 0) > token:
        return   # a newer run of this id owns the entry now; its own thread logs it
    outcome = status
    kind = "other"
    try:
        from jobs import job_results
        kind = job_results.job_kind(job_id)
    except Exception:
        pass
    try:
        # The Jobs list says Failed for a "done" run whose result reports a failure; the log agrees.
        from jobs import job_results
        derived, _ = job_results.derive_outcome(status, job.get("error"), job.get("result"), job_id=job_id)
        outcome = "error" if derived == "failed" else "cancelled" if derived in ("cancelled", "interrupted") else status
    except Exception:
        pass
    db.add_activity(job_id, job.get("description") or "", job.get("owner_user_id"), outcome,
                    token, time.time(), gpu_touching)
    job_stats.log_job_end(job_id, kind, job, token, outcome, gpu_touching)


def _timing_finish(job_id, token, thread_job=True, gpu_touching=False):
    """`token` keeps a new run of the same job id, started the moment this
    one was marked finished, from being closed by this one."""
    try:
        import job_timing
        job_timing.finish_run(job_id, token=token)
        _log_activity(job_id, token, gpu_touching)
        if thread_job:
            job_timing.set_current_job(None)
    except Exception:
        pass


def _failed_outcome_error(result, job_id=""):
    """The error text for a worker that returned instead of raising but
    reports a failure (job_results.FAILED_REASON_MESSAGES), else None. The
    job then ends as `error`, so the bell and the Jobs list say Failed, not
    Finished. Other failure reasons stay `done`: their stage panels read
    the done job's result for their own wording."""
    if not isinstance(result, dict):
        return None
    reason = result.get("failed_reason")
    if reason == "dependency_missing":
        return str(result.get("detail") or "A required component is not installed.")
    from jobs import job_results
    if reason == "headroom" and result.get("detail"):
        # memory_headroom.HeadroomError's own sentence names the setting to change.
        return job_results.scrub_text(str(result["detail"]))
    if reason == "model_download":
        text = job_results.model_download_message(job_id)
    elif reason in job_results.FAILED_REASON_MESSAGES:
        text = job_results.FAILED_REASON_MESSAGES[reason]
    else:
        return None
    detail = result.get("detail")
    # The same plain text the outcome line shows; scrubbed because the
    # detail comes from a download, model or provider error.
    return job_results.scrub_text(f"{text} {detail}" if detail else text)


def _soft_ending(result):
    """(notification status, reason) for a job that ended `done` but whose
    result says it failed or was cancelled (a reason not in
    FAILED_REASON_MESSAGES keeps the status for the stage panels), else None.
    Only the notifications read it: the bell and the desktop toast must not
    say Finished for either, and say nothing for a cancel."""
    from jobs import job_results
    outcome, message = job_results.derive_outcome("done", None, result)
    if outcome == "failed":
        return "error", job_results.scrub_text(message)
    if outcome == "cancelled":
        return "cancelled", None
    return None


def _done_note(result):
    """Short plain note a finished job adds to its bell text, or None."""
    from jobs import job_results
    return job_results.left_out_text(result) or job_results.speaker_skip_text(result)


def _refused_need_mb(result):
    """The GPU memory (MB) a result's model needed when memory_headroom
    refused to load it, else None."""
    if isinstance(result, dict) and result.get("failed_reason") == "headroom":
        return result.get("vram_need_mb")
    return None


def _waits_for_room_locked(job_id, need_mb, error) -> bool:
    """Caller holds _lock. A run refused for GPU memory waits for room
    (gpu_guard.wait_for_room_locked) instead of ending Failed."""
    if not need_mb:
        return False
    from jobs import gpu_guard
    try:
        return gpu_guard.wait_for_room_locked(job_id, _jobs[job_id], need_mb, error)
    except Exception as exc:
        _warn(f"job {job_id}: could not wait for GPU room", exc)
        return False


def _judge_result(result, job_id):
    """(failure error, soft ending, done note, waiting note) for a
    returned result; the waiting note (job_results.waiting_note) only for
    a job that did not fail. Never raises: it runs after the work is done,
    and a result shape it cannot read must not leave the job "running" in
    job_records forever. Such a result counts as plain success."""
    try:
        failed = _failed_outcome_error(result, job_id)
        if failed:
            return failed, None, None, None
        soft = _soft_ending(result)
        if soft:
            return None, soft, None, None
        from jobs import job_results
        return None, None, _done_note(result), job_results.waiting_note(result)
    except Exception as exc:
        _warn(f"job {job_id}: could not read its result", exc)
        return None, None, None, None


def _line_fields(run):
    """The line columns this run declared at launch (job_launch.start_job)."""
    return (run or {}).get("line_fields")


def _run_on_done(job_id, run, on_done, payload):
    with db.job_line_fields(job_id, _line_fields(run)):
        return on_done(job_id, payload)


def _spawn(job_id, target, args, kwargs, gpu_touching=False, run=None):
    if gpu_touching:
        warm_worker.retire_idle("another GPU job is starting")

    def runner():
        import applog
        logger = applog.get_logger()
        logger.info(f"job {job_id} started")
        _timing = _timing_start(job_id)
        try:
            with db.job_line_fields(job_id, _line_fields(run)), \
                    db.spending_for((run or {}).get("owner_user_id"), job_id):
                target(*args, **kwargs)
            _description = _owner = _reason = _waiting = None
            _with_errors = False
            _outcome = "done"
            _recorded = False
            with _lock:
                if _still_running_locked(job_id, run):
                    _result = _jobs[job_id].get("result")
                    _with_errors = isinstance(_result, dict) and bool(
                        _result.get("errors") or _result.get("left_out_count"))
                    _failed, _soft, _note, _waiting = _judge_result(_result, job_id)
                    _recorded = not (_failed and _waits_for_room_locked(
                        job_id, _refused_need_mb(_result), _failed))
                if _recorded:
                    _jobs[job_id]["status"] = "error" if _failed else "done"
                    if _failed:
                        _outcome = "error"
                        _reason = _failed
                        _jobs[job_id]["error"] = _failed
                        _jobs[job_id]["message"] = ""
                    else:
                        _jobs[job_id]["progress"] = 1.0
                        _finish_message_locked(_jobs[job_id])
                        if _soft:
                            _outcome, _reason = _soft
                        else:
                            _reason = _note
                    _jobs[job_id]["finished_at"] = time.time()
                    _description = _jobs[job_id].get("description")
                    _owner = _jobs[job_id].get("owner_user_id")
                    _mirror_locked(job_id)
            logger.info(f"job {job_id} finished")
            # A run that was cleared, or replaced by a new one, tells no one.
            if _recorded:
                _notify_job_finished(_description, _outcome, job_id=job_id, owner_user_id=_owner,
                                     with_errors=_with_errors, reason=_reason, waiting=_waiting)
        except JobCancelled:
            with _lock:
                _mark_cancelled_locked(job_id, run)
            logger.info(f"job {job_id} cancelled")
        except BaseException as exc:
            # BaseException too: a SystemExit from job code would otherwise
            # leave the job "running" forever. Not re-raised: it would only
            # end this thread, which ends here anyway, and KeyboardInterrupt
            # is only ever delivered to the main thread.
            problem = storage_errors.classify(exc)
            error_msg = problem.message if problem else redact_secrets(exception_text(type(exc).__name__, str(exc)))
            tb = redact_secrets(traceback.format_exc())
            _description = _owner = None
            _recorded = False
            with _lock:
                if _still_running_locked(job_id, run) and not _waits_for_room_locked(
                        job_id, getattr(exc, "vram_need_mb", None), error_msg):
                    _recorded = True
                    _jobs[job_id]["status"] = "error"
                    _jobs[job_id]["error"] = error_msg
                    _jobs[job_id]["traceback"] = tb
                    _jobs[job_id]["finished_at"] = time.time()
                    _description = _jobs[job_id].get("description")
                    _owner = _jobs[job_id].get("owner_user_id")
                    _mirror_locked(job_id)
            logger.error(f"job {job_id} failed: {error_msg}\n{tb}")
            if _recorded:
                _notify_job_finished(_description, "error", job_id=job_id, owner_user_id=_owner)
        finally:
            _timing_finish(job_id, _timing, gpu_touching=gpu_touching)
            _forget_cancel_check(job_id, run)
            _release_gpu_slot(job_id, gpu_touching, run)
            _promote_next_queued_gpu_job()

    _start_job_thread(runner, f"job:{job_id}", worker_for=job_id, worker_run=run)


def _finish_message_locked(job):
    """Caller holds _lock. A cancel that arrived while the job was finishing
    leaves the job `done` (the work completed), so it must stop saying
    "Cancelling..." in the persisted row."""
    if job.get("message") == CANCELLING_MESSAGE or job.get("stop_message"):
        job["message"] = FINISHED_MESSAGE


def _still_running_locked(job_id, run=None) -> bool:
    """Caller holds _lock. A worker records its outcome only over "running":
    a job already ended (cancelled while queued, or marked interrupted by
    reconcile_dead_workers) keeps that state when a late worker returns.
    `run`: the worker's own `_jobs` dict, so a run cleared while it worked
    never records its outcome over a new run started under the same id."""
    job = _jobs.get(job_id)
    return (job is not None and (run is None or job is run)
            and job.get("status") == "running")


def _fail_start(job_id, gpu_touching, exc, proc=None, result_queue=None, run=None):
    """The job was marked "running" but its thread or process could not be
    started (thread limit, fork or pickling failure). Without this the
    record stays "running" forever: the id can't be restarted, a restore
    or reset is refused and the GPU lock is never released. The process
    and its result queue are closed so their pipe fds aren't leaked."""
    import applog
    problem = storage_errors.classify(exc)
    error_msg = (f"Could not start the job: {problem.message}" if problem else
                 redact_secrets(f"Could not start the job: {type(exc).__name__}: {exc}"))
    if proc is not None:
        try:
            if proc.is_alive():
                _stop_process(proc)
        except Exception:
            pass
        try:
            proc.close()
        except Exception:
            pass
    if result_queue is not None:
        try:
            result_queue.close()
            result_queue.discard()
        except Exception:
            pass
    refund = None
    with _lock:
        job = _jobs.get(job_id)
        # "queued": a promoted process job whose Process could not even be
        # built is still its queued run.
        if job is not None and (job.get("status") == "running" or (
                job.get("status") == "queued" and run is not None and job is run)):
            job["status"] = "error"
            job["error"] = error_msg
            job["finished_at"] = time.time()
            _mirror_locked(job_id)
            # A job that never ran must not use up one of its starter's jobs for the day.
            refund = (job.get("owner_user_id"), job.pop("daily_day", None))
    if refund is not None:
        try:
            user_caps.refund_daily_start(*refund)
        except Exception as exc:
            _warn(f"job {job_id}: could not give back its daily start", exc)
    applog.get_logger().error(f"job {job_id} failed to start: {error_msg}")
    _release_gpu_slot(job_id, gpu_touching, run)
    _promote_next_queued_gpu_job()


class _JobThread(threading.Thread):
    # The job a worker thread runs for, which background_jobs reads to tag log
    # lines and wait_for_job_threads uses to pick threads.
    baihe_job_id = None


def _start_job_thread(target, name, *args, worker_for=None, worker_run=None, **kwargs):
    def run():
        try:
            target(*args, **kwargs)
        finally:
            with _lock:
                _job_threads.discard(thread)

    thread = _JobThread(target=run, daemon=True, name=name)
    thread.baihe_job_id = worker_for
    # Started under the lock so wait_for_job_threads never sees (and tries
    # to join) a thread that is registered but not yet started.
    with _lock:
        thread.start()
        _job_threads.add(thread)
        # Only over its own run: one cleared or replaced before this thread
        # started must not have the new run's worker slot.
        if worker_for is not None and worker_for in _jobs and (
                worker_run is None or _jobs[worker_for] is worker_run):
            _workers[worker_for] = (_jobs[worker_for], thread)


WORKER_LOST_MESSAGE = "Interrupted: the job's worker stopped without reporting back."


def reconcile_dead_workers() -> list:
    """Marks every running job whose worker thread has exited as failed
    (WORKER_LOST_MESSAGE), releasing its GPU slot, so it can't read as
    running forever. A worker always records an outcome before it exits,
    so this only catches one that died without doing so. Returns the ids."""
    lost = []
    with _lock:
        for job_id, (job, thread) in list(_workers.items()):
            if _jobs.get(job_id) is not job:
                _workers.pop(job_id, None)
                continue
            if job.get("status") != "running" or thread.is_alive():
                continue
            job["status"] = "error"
            job["error"] = WORKER_LOST_MESSAGE
            job["detail_state"] = "lost"
            job["finished_at"] = time.time()
            _mirror_locked(job_id)
            lost.append((job_id, job))
    for job_id, job in lost:
        _notify_job_finished(job.get("description"), "error", job_id=job_id,
                             owner_user_id=job.get("owner_user_id"), reason=WORKER_LOST_MESSAGE)
        proc = job.get("process")
        try:
            if proc is not None and proc.is_alive():
                _stop_process(proc)
        except Exception as exc:
            _warn(f"job {job_id}: could not stop its process", exc)
        _release_gpu_slot(job_id, job.get("gpu_touching"), job)
    if lost:
        _promote_next_queued_gpu_job()
    return [job_id for job_id, _ in lost]


def wait_for_job_threads(timeout: float, job_ids=None) -> bool:
    """Joins every job thread that has not exited, including one whose job
    already reads as finished or was cleared. True once none is left,
    False if some thread outlived `timeout` seconds. Call it with no job
    running or queued (under acquire_exclusive), before replacing the
    database, or it waits on real work. job_ids: only those jobs' threads."""
    deadline = time.monotonic() + timeout
    with _lock:
        threads = [t for t in _job_threads if t is not threading.current_thread()
                   and (job_ids is None or getattr(t, "baihe_job_id", None) in job_ids)]
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    from live import live_whisper
    return not any(t.is_alive() for t in threads) and (
        job_ids is not None or live_whisper.wait_for_outstanding(deadline - time.monotonic()))


def _promote_next_queued_gpu_job():
    """Called whenever a GPU-touching job/slot finishes -- starts the next
    queued GPU-touching job, if the GPU is actually free and anything is
    still waiting. Skips (and drops) queue entries that were cleared out
    from under the queue in the meantime. Dispatches to the thread-based
    or process-based starter depending on how that entry was queued.

    The GPU can also be free-in-this-process but still held
    cross-process (another process) -- checked via _gpu_slot_available_locked,
    same as start_job/start_process_job. If that's the case, this leaves
    the entry at the head of the queue and returns rather than popping it;
    there's no cross-process notification when the other process later releases it,
    so a still-queued job resumes the next time some other job's finish
    triggers this function again, not immediately -- an accepted latency
    for this same soft, best-effort guard, not a correctness gap (the GPU
    is never actually shared, it just may sit idle a bit before the queued
    job notices)."""
    dropped = []
    try:
        _promote_one_queued_gpu_job(dropped)
    finally:
        _run_finish_hooks(dropped)


def _next_promotable_entry_locked(dropped):
    """Caller holds _lock. Drops entries whose job was cleared or ended
    (their finish hooks go to `dropped`) and returns the first one left
    whose starter is under their running cap (jobs/user_caps.py), else
    None. A held entry keeps its place in line and can't deadlock: it
    becomes promotable when one of its starter's running jobs ends, and
    every job's end runs a promotion."""
    for entry in list(_gpu_queue):
        job = _jobs.get(entry["job_id"])
        if job is None or job["status"] != "queued":
            _gpu_queue[:] = [e for e in _gpu_queue if e is not entry]
            dropped.extend(_left_unstarted_hooks(entry))
            continue
        if not user_caps.held(_jobs, entry):
            return entry
    return None


def _promote_one_queued_gpu_job(dropped):
    """_promote_next_queued_gpu_job's body. Appends the finish hooks of the
    entries it drops, and of a promoted process job that fails to start, to
    `dropped`, which the caller runs once _lock is released."""
    proc = result_queue = build_error = None
    if _gpu_queue:
        next_key = _retire_unless_next_uses_it(dropped)
        gpu_probe.prefetch(held_mb=warm_worker.reusable_held_mb(next_key))
        warm_worker.retire_if_the_card_reads_busy()
    with _lock:
        if not _gpu_queue or _running_gpu_job_count_locked(None) >= get_gpu_max_parallel():
            return
        _sort_fair_locked()      # a job that just ended changes whose turn it is
        entry = _next_promotable_entry_locked(dropped)
        if entry is None:
            return
        job_id = entry["job_id"]
        if not _gpu_slot_available_locked(job_id, entry["description"]):
            return
        _gpu_queue[:] = [e for e in _gpu_queue if e is not entry]
        _refresh_queue_messages_locked()
        if entry.get("kind") == "process":
            on_done = entry.get("on_done")
            on_finish = entry.get("on_finish")
            kill_whole_tree = entry.get("kill_whole_tree", False)
            run = _jobs[job_id]
            proc = result_queue = None
            build_error = None
            try:
                proc, result_queue = _register_process_job(
                    job_id, entry["target"], entry["args"],
                    run["gpu_touching"], entry["description"],
                    run.get("owner_user_id"), start_method=entry.get("start_method"),
                    run_settings=run.get("run_settings"),
                    initial_result=run.get("result"), line_fields=_line_fields(run),
                    daily_day=run.get("daily_day"), origin_device=run.get("origin_device"),
                    on_partial=run.get("on_partial"), warm_key=entry.get("warm_key"))
                run = _jobs[job_id]
            except Exception as exc:
                # mp.Queue()/Process() can fail (no fds, no /dev/shm)
                # after the GPU row was claimed and the entry popped:
                # handled below like a failed start, so the job ends,
                # its row is released and its on_finish runs once.
                build_error = exc
        else:
            _jobs[job_id]["status"] = "running"
            _jobs[job_id]["message"] = "Starting..."
            _jobs[job_id]["queue_wait_s"] = time.time() - (_jobs[job_id].get("started_at") or time.time())
            _jobs[job_id]["started_at"] = time.time()
            _mirror_locked(job_id)
            target, args, kwargs = entry["target"], entry["args"], entry["kwargs"]
            run = _jobs[job_id]
    try:
        if entry.get("kind") == "process":
            if build_error is not None:
                raise build_error
            if proc is None:
                raise RuntimeError("the process job's worker was not built")
            _start_worker(proc, True)
            _start_job_thread(_process_watcher, f"job-watcher:{job_id}",
                              job_id, proc, result_queue, True, on_done=on_done,
                              on_finish=on_finish, kill_whole_tree=kill_whole_tree, run=run,
                              cpu_retry=entry.get("cpu_retry"), worker_for=job_id,
                              worker_run=run)
        else:
            _spawn(job_id, target, args, kwargs, gpu_touching=True, run=run)
    except Exception as exc:
        # Runs in another job's finishing thread: record it, don't raise.
        if entry.get("kind") == "process":
            _fail_start(job_id, True, exc, proc, result_queue, run=run)
            if on_finish is not None:
                dropped.append((job_id, on_finish))
        else:
            _fail_start(job_id, True, exc, run=run)


def _retire_unless_next_uses_it(dropped):
    """Before the queue's slot check, outside _lock: an idle warm worker the
    next job in line cannot use is retired, so the free-VRAM checks do not take
    its memory for another program's. Returns that job's warm key, or None."""
    if not warm_worker.has_idle():
        return None
    with _lock:
        _sort_fair_locked()
        entry = _next_promotable_entry_locked(dropped)
    if entry is None:
        return None
    warm_worker.retire_idle("another GPU job is next", keep_key=entry.get("warm_key"))
    return entry.get("warm_key")


def _register_process_job(job_id, target, args, gpu_touching, description, owner_user_id=None,
                          start_method=None, run_settings=None,
                          initial_result=None, line_fields=None, daily_day=None,
                          origin_device=None, on_partial=None, warm_key=None):
    """Caller must already hold _lock. Builds the Process and its result
    queue and records the job dict entry, but doesn't call proc.start()
    itself -- constructing a Process is cheap, but actually starting one
    (forking/spawning a real OS process) shouldn't happen while holding
    _lock, so callers start it themselves right after releasing the
    lock. Returns (proc, result_queue) for that. start_method None keeps
    the platform's default context. warm_key (jobs/warm_worker.py): the job
    runs in the warm worker when it is free, a WarmJob standing in for the
    Process."""
    proc = warm_worker.claim(job_id, target, args, warm_key) if warm_key else None
    if proc is not None:
        result_queue = proc.channel
    else:
        mp = multiprocessing.get_context(start_method) if start_method else multiprocessing
        result_queue = job_process_result.wrap_queue(mp.Queue(), job_id)
        proc = mp.Process(target=target, args=(*args, result_queue), daemon=True)
    try:
        _jobs[job_id] = _new_entry("running", "process", gpu_touching, description, owner_user_id,
                                   run_settings, result=initial_result, process=proc,
                                   line_fields=line_fields, daily_day=daily_day,
                                   origin_device=origin_device, on_partial=on_partial)
        _mirror_locked(job_id)
    except BaseException:
        if isinstance(proc, warm_worker.WarmJob):
            proc.close()   # the claimed warm worker goes back
        raise
    return proc, result_queue


def _start_worker(proc, gpu_touching):
    """proc.start() for a process job. An idle warm worker is retired first
    unless proc is a run in it: it must not hold VRAM this job needs."""
    if gpu_touching and not isinstance(proc, warm_worker.WarmJob):
        warm_worker.retire_idle("another GPU job is starting")
    proc.start()


def _new_entry(status, kind, gpu_touching, description, owner_user_id, run_settings,
               result=None, **extra) -> dict:
    """A new run's `_jobs` entry, "queued" or "running". A process job passes
    process= (None while queued)."""
    return {
        "status": status, "progress": 0.0,
        "message": GPU_WAIT_MESSAGE if status == "queued" else "Starting...",
        "error": None, "started_at": time.time(), "finished_at": None,
        "cancel_requested": False, "result": result,
        "gpu_touching": gpu_touching, "description": description, "kind": kind,
        "owner_user_id": owner_user_id, "run_settings": run_settings, **extra,
    }


def _apply_progress_item(job_id, item, stage=None, run=None) -> bool:
    """True if `item` was a ("progress", frac, message), ("stage", frac,
    message), ("unit", scope, unit_id, payload) or ("partial", payload) tuple
    (applied to the job, with the message secret-redacted; a unit is recorded
    as a checkpoint; a partial goes to the run's on_partial hook);
    False for anything else, which is the worker's final result tuple.
    `stage` holds the watcher's running stage_ticker under "ticker": any
    progress or stage item stops it, a stage item with a message starts a
    new one."""
    if isinstance(item, tuple) and item and item[0] == "partial":
        _apply_partial(job_id, run, item[1] if len(item) > 1 else None)
        return True
    if isinstance(item, tuple) and item and item[0] == "unit":
        try:
            db.record_checkpoint_unit(*item[1:])
        except Exception as exc:
            _warn(f"job {job_id}: a checkpoint unit was not recorded", exc)
        return True
    if not (isinstance(item, tuple) and item and item[0] in ("progress", "stage")):
        return False
    try:
        kind, frac, message = item
        message = redact_secrets(str(message or ""))
        if stage is not None and stage.get("ticker") is not None:
            stage.pop("ticker").stop()
        if kind == "progress":
            if stage is not None and "t0" in stage:
                _log_first_progress(job_id, stage)
            update_progress(job_id, float(frac), message)
        elif message and stage is not None:
            stage["ticker"] = stage_ticker(job_id, message, frac=float(frac)).start()
    except Exception:
        pass   # malformed progress must never kill the watcher
    return True


def _apply_partial(job_id, run, payload) -> None:
    """Hands a worker's work-so-far (process_worker.report_partial) to the run's
    on_partial hook (start_process_job's), under the job's
    line-field declaration as on_done is. Skipped once the run was cleared or a
    cancel is pending: a stopped run applies nothing more. Never fails the watcher."""
    hook = (run or {}).get("on_partial")
    if hook is None:
        return
    with _lock:
        if _jobs.get(job_id) is not run:
            return
    if is_cancel_requested(job_id):
        return
    try:
        with db.job_line_fields(job_id, _line_fields(run)):
            hook(job_id, payload)
    except Exception as exc:
        _warn(f"job {job_id}: work so far was not applied", exc)


def _log_first_progress(job_id, stage):
    """One INFO line per worker start: seconds from process start to its first progress item, which
    is when its model has loaded. Lets us see whether reloading per job costs enough to merge jobs."""
    seconds = time.monotonic() - stage.pop("t0")
    import applog
    applog.get_logger().info(f"job {job_id}: worker reported first progress after {seconds:.1f} s")


CANCELLED_MESSAGE = "Cancelled."
FINISHED_MESSAGE = "Finished."


def _mark_cancelled_locked(job_id, run=None):
    """Caller holds _lock. A process job's subprocess was stopped (or its
    result dropped) because of a cancel: the record stops saying
    "Cancelling..."."""
    if _still_running_locked(job_id, run):
        job = _jobs[job_id]
        job["status"] = "cancelled"
        job["finished_at"] = time.time()
        if job.get("cancel_requested"):
            job["message"] = job.get("stop_message") or CANCELLED_MESSAGE
        _interrupted_by_stop_locked(job)
        _mirror_locked(job_id)


# The watcher's steps return this when the job was cancelled or cleared and
# must record nothing further.
class _Stopped(enum.Enum):
    STOPPED = "stopped"


# An enum member, not a bare object(), so the checker narrows `x is _STOPPED`.
_STOPPED: Final = _Stopped.STOPPED


def _process_watcher(job_id, proc, result_queue, gpu_touching=False, poll_interval=0.3,
                     on_done=None, on_finish=None, kill_whole_tree=False, run=None,
                     cpu_retry=None):
    """Runs in this (the main) process, not the child -- a
    multiprocessing.Process can't write back into this process's _jobs
    dict itself (separate memory space), so this polls proc.is_alive()
    and this job's cancel_requested flag, and is the one place that
    actually calls proc.terminate() for a real, non-cooperative stop.
    Also terminates the process if its job record is cleared out from
    under it while still running (clear_job() on a thread-based job can
    only leave it running invisibly; here, holding the real Process
    object, cleanup can be immediate and complete instead).

    cpu_retry (crash_retry.plan): a worker that dies of a native crash
    without a result is run once more on the CPU; proc and result_queue
    then name the CPU run, so every later step and the cleanup act on it.
    The CPU run keeps the job's GPU slot, so queued GPU jobs wait for it."""
    import applog
    logger = applog.get_logger()
    _timing = _timing_start(job_id, thread_job=False)
    # Start-up cost: every process job reloads its model, and this is the only place that can see it.
    stage = {"t0": time.monotonic()}
    reaped = False
    crash = None
    try:
        while True:
            outcome = _poll_for_outcome(job_id, proc, result_queue, poll_interval, stage,
                                        kill_whole_tree, run, logger)
            if outcome is _STOPPED:
                return
            if outcome is None:
                outcome = _drain_after_exit(job_id, result_queue, stage, run)
            if (outcome is None and isinstance(proc, warm_worker.WarmJob)
                    and (proc.ended_before_its_job() or proc.crashed_in_reused_worker())):
                rerun = _rerun_in_fresh_process(job_id, run, proc, result_queue, kill_whole_tree,
                                                stage, logger)
                if rerun is _STOPPED:
                    return
                proc, result_queue = rerun
                continue
            if outcome is not None or cpu_retry is None or crash is not None:
                break
            restarted = _restart_on_cpu(job_id, run, proc, result_queue, cpu_retry,
                                        kill_whole_tree, stage, logger)
            if restarted is None:
                break
            if restarted is _STOPPED:
                return
            proc, result_queue, crash = restarted
        outcome = crash_retry.mark_result(outcome, crash)
        _stop_stage_ticker(stage)
        # Before the job's final status: "done" must mean the worker is gone.
        reap_worker(proc, kill_whole_tree)
        reaped = True
        hook_error = None
        result = outcome[1] if outcome and outcome[0] == "ok" else None
        if outcome and outcome[0] == "ok" and on_done is not None:
            hooked = _run_completion_hook(job_id, run, on_done, outcome[1], logger)
            if hooked is _STOPPED:
                return
            returned, hook_error = hooked
            if returned is not None:
                result = returned
        finished = _record_final_status(job_id, run, proc, outcome, result, hook_error, logger)
        if finished is None:
            return
        _description, _status, _owner, _reason, _waiting = finished
        _notify_job_finished(_description, _status, job_id=job_id, owner_user_id=_owner,
                             reason=_reason, waiting=_waiting)
    except Exception as exc:
        _record_watcher_failure(job_id, proc, run, exc, logger)
    finally:
        _end_watch(job_id, proc, result_queue, gpu_touching, on_finish, kill_whole_tree, run,
                   stage, reaped, _timing)


CPU_RETRY_MESSAGE = "GPU worker crashed; running again on the CPU..."


def _restart_on_cpu(job_id, run, proc, result_queue, retry, kill_whole_tree, stage, logger):
    """After a native crash: (CPU process, its queue, crash reason) once it
    has started, None when the exit was not a native crash, or _STOPPED when
    the job was cancelled or cleared meanwhile."""
    exitcode = proc.exitcode
    if not crash_retry.is_native_crash(exitcode):
        return None
    reason = crash_retry.crash_reason(exitcode)
    started = _rerun(job_id, run, proc, result_queue, retry, kill_whole_tree, stage, logger,
                     f"{reason}; running it again on the CPU", CPU_RETRY_MESSAGE)
    return started if started is _STOPPED else (*started, reason)


def _rerun_in_fresh_process(job_id, run, proc, result_queue, kill_whole_tree, stage, logger):
    """A warm worker ended without this job's result before taking it, by a
    clean exit (WarmJob.ended_before_its_job) or by a native crash of a reused
    worker (crashed_in_reused_worker): the same job runs once in a fresh
    process of its own, and a crash there still goes on to the CPU retry.
    (process, queue), or _STOPPED."""
    retry = {"target": proc.target, "args": tuple(proc.args), "start_method": "spawn"}
    return _rerun(job_id, run, proc, result_queue, retry, kill_whole_tree, stage, logger,
                  "its warm worker ended before reporting; running it in a fresh GPU process", None)


def _rerun(job_id, run, proc, result_queue, retry, kill_whole_tree, stage, logger, note, message):
    """Runs the job again in a new process (crash_retry.build_process) once the
    old worker is gone: (process, queue), or _STOPPED when the job was
    cancelled or cleared meanwhile."""
    _stop_stage_ticker(stage)
    # The old worker's tree is gone before the new run starts: nothing it
    # started still holds VRAM or writes into the job's scratch folder.
    reap_worker(proc, kill_whole_tree)
    from jobs import job_launch
    should_stop, was_cleared = _stop_requested(job_id, run)
    # A clean stop refuses new work; this run would outlive its grace time.
    if should_stop or job_launch.is_stopping():
        _stop_for_cancel(job_id, proc, kill_whole_tree, run, was_cleared, logger)
        return _STOPPED
    new_proc, new_queue = crash_retry.build_process(job_id, retry)
    with _lock:
        if not _still_running_locked(job_id, run):
            new_queue.discard()
            return _STOPPED
        # Read by the lost-worker sweep, which must stop the live process.
        _jobs[job_id]["process"] = new_proc
    try:
        result_queue.close()
        result_queue.discard()
    except Exception:
        pass
    logger.warning(f"job {job_id}: {note}")
    if message:
        update_progress(job_id, 0.0, message)
    try:
        new_proc.start()
    except Exception:
        new_queue.discard()
        raise
    return new_proc, new_queue


def _stop_stage_ticker(stage):
    if stage.get("ticker") is not None:
        stage.pop("ticker").stop()


def _stop_requested(job_id, run):
    """(should_stop, was_cleared): the job asked to stop, or its record was
    cleared (and maybe replaced by a new run of this id)."""
    with _lock:
        job = _jobs.get(job_id)
        if run is not None and job is not run:
            job = None   # cleared, and maybe replaced by a new run of this id
        should_stop = job is None or job.get("cancel_requested")
    if not should_stop and _db_cancel_requested(job_id):
        should_stop = True
    return should_stop, job is None


def _stop_for_cancel(job_id, proc, kill_whole_tree, run, was_cleared, logger):
    # terminate()/join() happen OUTSIDE the lock -- join can block
    # for real seconds, and nothing else here should have to wait
    # on that (another job's update_progress, a UI's get_status).
    if kill_whole_tree:
        kill_tree(proc)
        # SIGKILL is async; "cancelled" must mean the worker is gone.
        proc.join(timeout=5)
    else:
        _stop_process(proc)
    with _lock:
        _mark_cancelled_locked(job_id, run)
    logger.info(f"job {job_id} {'cleared' if was_cleared else 'cancelled'} "
               f"(subprocess terminated)")


def _poll_for_outcome(job_id, proc, result_queue, poll_interval, stage, kill_whole_tree, run,
                      logger):
    """While the worker runs: applies its progress items and stops it on a
    cancel. Returns its final item, None if it exited before one was read,
    or _STOPPED after a cancel stopped it."""
    while True:
        should_stop, was_cleared = _stop_requested(job_id, run)
        if should_stop:
            _stop_for_cancel(job_id, proc, kill_whole_tree, run, was_cleared, logger)
            return _STOPPED
        # Drain the queue continuously while the process is
        # still alive, not only after it exits. A child that has put()
        # more onto the queue than fits in one OS pipe buffer (~64KB on
        # Linux) cannot exit until this side actually reads from it --
        # waiting on proc.is_alive() first deadlocks both sides forever
        # on any result past that size (real at this app's own scale:
        # any drama with roughly 250+ lines, in dub/re-segment/diarize/
        # auto-tune's subprocess workers, all of which return one item
        # per line/turn/segment). Reusing poll_interval as the get()
        # timeout keeps the same cancel-latency and CPU-use profile the
        # previous plain time.sleep(poll_interval) had.
        try:
            item = result_queue.get(timeout=poll_interval)
        except queue.Empty:
            pass
        else:
            if _apply_progress_item(job_id, item, stage, run):
                continue
            return item
        if not proc.is_alive():
            return None


def _drain_after_exit(job_id, result_queue, stage, run=None):
    """The worker exited before its final item was read: the item (or None
    if it never arrives), applying any progress items queued ahead of it."""
    while True:
        try:
            # Not get_nowait(): multiprocessing.Queue.put() hands the
            # pickled item to an internal feeder thread rather than
            # writing it synchronously, so a process that exits right
            # after put()ing its result can have already exited
            # (proc.is_alive() already False when this runs) before
            # that item is actually readable from this end -- a real,
            # documented race, not just a test timing quirk. A short
            # blocking get gives it time to land.
            item = result_queue.get(timeout=1)
        except queue.Empty:
            return None
        if not _apply_progress_item(job_id, item, stage, run):
            if item is not None:
                return item


def _run_completion_hook(job_id, run, on_done, payload, logger):
    """(on_done's return value, hook error text or None), or _STOPPED when
    the run was cleared or cancelled and records nothing more."""
    with _lock:
        if job_id not in _jobs or (run is not None and _jobs[job_id] is not run):
            return _STOPPED
    # A cancel that arrived while the subprocess was finishing: the
    # job applies nothing.
    if is_cancel_requested(job_id):
        with _lock:
            _mark_cancelled_locked(job_id, run)
        logger.info(f"job {job_id} cancelled (after its subprocess finished)")
        return _STOPPED
    # Outside the lock: the hook does real DB/file work.
    try:
        return _run_on_done(job_id, run, on_done, payload), None
    except JobCancelled:
        # The hook applied its work, then a stop began (see
        # _apply_transcription): cancelled, nothing is rolled back.
        with _lock:
            _mark_cancelled_locked(job_id, run)
        return _STOPPED
    except Exception as exc:
        problem = storage_errors.classify(exc)
        hook_error = problem.message if problem else redact_secrets(exception_text(type(exc).__name__, str(exc)))
        logger.error(f"job {job_id} on_done hook failed: {hook_error}",
                     exc_info=True)
        return None, hook_error


def _record_final_status(job_id, run, proc, outcome, result, hook_error, logger):
    """Records how the run ended, if it is still this run and "running".
    Returns (description, status to notify, owner, reason, waiting note)
    for the finish notification, or None when nothing was recorded."""
    _jobs_reason = _waiting = _notify_status = None
    with _lock:
        if not _still_running_locked(job_id, run):
            return None
        job = _jobs[job_id]
        if hook_error is not None:
            job["status"] = "error"
            job["error"] = f"Completion hook failed: {hook_error}"
            job["finished_at"] = time.time()
        elif outcome and outcome[0] == "ok" and _waits_for_room_locked(
                job_id, _refused_need_mb(result), _failed_outcome_error(result, job_id)):
            return None
        elif outcome and outcome[0] == "ok":
            _jobs_reason, _notify_status, _waiting = _record_ok_locked(job_id, job, result, logger)
        elif outcome and outcome[0] == "error":
            # process_worker.error_item adds the worker's traceback; older
            # three-item workers have none.
            _, exc_type, msg, *worker_tb = outcome
            # The worker's message can carry a key (a provider's error
            # echoing it back): redact before storing or logging.
            error_msg = redact_secrets(exception_text(exc_type, msg))
            problem = storage_errors.classify_text(exc_type, msg)
            job["status"] = "error"
            job["error"] = problem.message if problem else error_msg
            job["finished_at"] = time.time()
            tb_text = redact_secrets(str(worker_tb[0])) if worker_tb and worker_tb[0] else ""
            if tb_text:
                job["traceback"] = tb_text
            logger.error(f"job {job_id} failed: {error_msg}"
                         + (f"\nworker traceback:\n{tb_text}" if tb_text else ""))
        else:
            job["status"] = "error"
            job["error"] = (
                f"Subprocess exited unexpectedly (exit code {proc.exitcode}) without "
                "reporting a result.")
            job["finished_at"] = time.time()
            logger.error(f"job {job_id} subprocess died with no result "
                        f"(exit code {proc.exitcode})")
        _mirror_locked(job_id)
        _final_status = job["status"]
        return (job.get("description"), _notify_status or _final_status,
                job.get("owner_user_id"), _jobs_reason, _waiting)


def _record_ok_locked(job_id, job, result, logger):
    """Caller holds _lock. The worker returned a result: `error` when it
    reports a failure, else `done`. Returns (notification reason,
    notification status when it differs from the job's, waiting note)."""
    job["result"] = result
    job["finished_at"] = time.time()
    _failed, _soft, _note, _waiting = _judge_result(result, job_id)
    if _failed:
        job["status"] = "error"
        job["error"] = _failed
        job["message"] = ""
        logger.error(f"job {job_id} failed: {_failed}")
        return _failed, None, None
    job["status"] = "done"
    job["progress"] = 1.0
    _finish_message_locked(job)
    logger.info(f"job {job_id} finished")
    if _soft:
        return _soft[1], _soft[0], _waiting
    return _note, None, _waiting


def _record_watcher_failure(job_id, proc, run, exc, logger):
    # A complete message that fails to unpickle, a broken queue or any
    # other watcher failure: without this the job stays "running"
    # forever.
    error_msg = redact_secrets(exception_text(type(exc).__name__, str(exc)))
    logger.error(f"job {job_id} watcher failed: {error_msg}")
    try:
        _stop_process(proc)
    except Exception:
        pass
    notice = None
    with _lock:
        if _still_running_locked(job_id, run):
            job = _jobs[job_id]
            job["status"] = "error"
            job["error"] = f"Lost contact with the job's process: {error_msg}"
            job["finished_at"] = time.time()
            _mirror_locked(job_id)
            notice = (job.get("description"), job.get("owner_user_id"), job["error"])
    if notice:
        _notify_job_finished(notice[0], "error", job_id=job_id, owner_user_id=notice[1], reason=notice[2])


def _end_watch(job_id, proc, result_queue, gpu_touching, on_finish, kill_whole_tree, run,
               stage, reaped, timing):
    """The watcher's cleanup on every path, in this order."""
    _stop_stage_ticker(stage)
    # The cancel and watcher-failure paths get here unreaped: no zombie,
    # and the worker is ended before the GPU slot and finish hook are
    # released. Then close the queue's pipe fds.
    if not reaped:
        reap_worker(proc, kill_whole_tree)
    try:
        result_queue.close()
        result_queue.discard()
    except Exception:
        pass
    _timing_finish(job_id, timing, thread_job=False, gpu_touching=gpu_touching)
    _forget_cancel_check(job_id, run)
    _release_gpu_slot(job_id, gpu_touching, run)
    try:
        _promote_next_queued_gpu_job()
    finally:
        # Last: removing a large temp folder must not hold the GPU slot.
        if on_finish is not None:
            _run_finish_hooks([(job_id, on_finish)])


def recheck_gpu_queue():
    """Public entry point for _promote_next_queued_gpu_job(), for callers
    outside this module. Nothing here polls the GPU queue on its own: a job
    queued because the GPU was busy with something Baihe didn't start, or
    held by the GPU guard, is otherwise re-checked only when another
    GPU-touching job finishes. The API's GPU-queue poller (api/background.py)
    calls this on a timer to close that gap."""
    _promote_next_queued_gpu_job()
