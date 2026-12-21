"""One shape for a GPU job that runs in its own process, so Cancel kills the
process instead of waiting for a model call that has no safe point to stop at.

Parent side: run_in_child() runs the worker in a spawned child (the whole
process tree killed on cancel or timeout) with a scratch folder removed when it
ends.
Worker side: run_worker() is what every such worker runs inside: own process
group, a watchdog that ends the process at the deadline, scratch as the temp
folder. Kept free of the services that use it so the spawned child imports only
what it needs."""

import multiprocessing
import os
import queue
import shutil
import tempfile
import threading
import time

import background_jobs
from jobs import crash_retry, job_runner, process_worker, warm_worker
import cuda_runtime_path
from jobs import job_process_kill
from jobs import job_process_result
from lib import model_offline
import storage
from engine_backends.shared import redact_secrets

TIMEOUT_MESSAGE = "This job took too long and was stopped."
STOPPING_MESSAGE = "Waiting for the worker to stop"
# The child's watchdog is the deadline; the parent's, this much later, is
# only a backstop for a child stuck before its watchdog starts (a hung import).
PARENT_GRACE_S = 30
# A child's queue feeder thread can land its last item well after the process
# exits (slow on a loaded Windows PC under spawn); declaring the worker lost
# earlier would discard a finished result.
EXIT_DRAIN_GRACE_S = 2
# Bounds the final queue flush in give_up: with the parent gone the join never
# returns, and the watchdog must still end the process.
FLUSH_TIMEOUT_S = 5


def run_worker(body, timeout_s, scratch_dir, result_queue, args=(), on_timeout=None):
    """Runs body(*args, scratch_dir, result_queue) as a process-job worker. body
    puts the ("ok", ...) result itself; an exception it raises is sent as
    ("error", type name, redacted message, redacted traceback). on_timeout is the item sent when
    the deadline passes first (default: an error item with TIMEOUT_MESSAGE).

    The watchdog is a thread in this process: the stuck call (a ctranslate2
    future wait, a CUDA kernel) releases the GIL, so the watchdog can still
    report and end the process. It closes the queue and waits up to
    FLUSH_TIMEOUT_S for its feeder thread before os._exit, or the item would
    die in the buffer and the parent would see a worker that vanished. The
    wait is bounded because a parent that stopped reading would block it
    forever; the channel keeps every message under the pipe's atomic write
    size so a cut-off flush cannot leave a half message."""
    process_worker.start_own_process_group()
    # A child inherits os.environ (PATH) but not the parent's add_dll_directory
    # entries, so the search path is rebuilt here before CTranslate2 is first used.
    cuda_runtime_path.ensure_cuda_runtime_on_path()
    timeout_item = on_timeout or ("error", "TimeoutError", TIMEOUT_MESSAGE)

    def give_up():
        result_queue.put(timeout_item)
        result_queue.close()
        flush = threading.Thread(target=result_queue.join_thread, daemon=True)
        flush.start()
        flush.join(timeout=FLUSH_TIMEOUT_S)
        os._exit(0)

    watchdog = threading.Timer(timeout_s, give_up)
    watchdog.daemon = True
    watchdog.start()
    try:
        os.makedirs(scratch_dir, exist_ok=True)
        # Library code that makes temp files lands them in the job's folder,
        # which the parent removes however the run ends.
        tempfile.tempdir = scratch_dir
        body(*args, scratch_dir, result_queue)
    except Exception as exc:
        result_queue.put(process_worker.error_item(exc))
    finally:
        watchdog.cancel()


def process_entry(body, timeout_s, scratch_dir, *args_and_queue):
    """The process target run_in_child starts: top level and plain arguments so
    it pickles under spawn. args_and_queue ends with the result queue."""
    *args, result_queue = args_and_queue
    run_worker(body, timeout_s, scratch_dir, result_queue, tuple(args))


class ChildFailed(Exception):
    """run_in_child: the worker raised, ran out of time or died. The message
    is plain and redacted, safe to store in a job error."""


class ChildCrashed(ChildFailed):
    """The worker process was ended by a native crash without reporting back
    (crash_retry.is_native_crash). A fault in a GPU library (an access
    violation, exit code 3221225477 on Windows) kills it before Python can
    send an error, so nothing else says why."""

    def __init__(self, message, exitcode):
        super().__init__(message)
        self.exitcode = exitcode


def run_in_child(job_id, body, args, *, timeout_s, poll_s=0.25, on_item=None):
    """For a job that stays a thread job (its next stage needs the parent: the
    database, a translation engine) but whose GPU stage must be killable.
    Runs body(*args, scratch_dir, result_queue) in a spawned child under the
    job's own GPU slot and returns the "ok" result. Blocks, applying the
    child's progress to the job; raises background_jobs.JobCancelled as soon
    as Cancel is seen, after the child and what it started are gone, and
    ChildFailed for an error, the deadline or a child that died silently.

    A body that puts ("item", x) for each unit of work it finishes has
    on_item(x) called in the parent as they arrive, so a caller keeps what was
    done when the run ends early by cancel or timeout.

    timeout_s is enforced by the child's own watchdog, which reports it. The
    parent gives up only PARENT_GRACE_S later, as a backstop for a child stuck
    before its watchdog starts, so the GPU slot can stay held up to that much
    past timeout_s; once timeout_s passes the job's progress text says it is
    waiting for the worker to stop."""
    context = multiprocessing.get_context("spawn")
    channel = job_process_result.wrap_queue(context.Queue(), job_id)
    scratch_dir = storage.new_workdir(job_id)
    proc = context.Process(
        target=model_offline.for_process(process_entry) if model_offline.active() else process_entry,
        args=(body, timeout_s, scratch_dir, *args, channel), daemon=True)
    clean = False
    try:
        # Spawn, not Linux's default fork: a forked child of a process that
        # has already initialised CUDA cannot use the GPU.
        warm_worker.retire_idle("a GPU child process is starting")
        proc.start()
        worker_deadline = time.monotonic() + timeout_s
        result = _await_child(job_id, proc, channel, poll_s, worker_deadline,
                              worker_deadline + PARENT_GRACE_S, on_item)
        clean = True
        return result
    finally:
        if not clean:
            # Cancel must not wait out reap_worker's exit grace.
            job_process_kill.kill_tree(proc)
        job_process_kill.reap_worker(proc, True)
        channel.discard()
        shutil.rmtree(scratch_dir, ignore_errors=True)


def run_with_cpu_retry(job_id, body, windows, args_for, timeout_for, *, use_gpu,
                       entry_key, on_item):
    """run_in_child over `windows`; when a GPU worker crashes outright, runs
    once more on the CPU for the windows it had not finished. A Python-level
    GPU failure already falls back to the CPU inside the worker; a native
    crash leaves nobody to do that.

    args_for(windows, use_gpu) builds the body's args; timeout_for(windows)
    its deadline. Each window's first element is the id that the body's
    ("item", entry) carries under entry_key. Returns (the "ok" result, the
    crash reason or None). A crash on the CPU, or of a CPU run, raises
    ChildCrashed as before."""
    finished = set()

    def collect(entry):
        if isinstance(entry, dict):
            finished.add(entry.get(entry_key))
        on_item(entry)

    try:
        return run_in_child(job_id, body, args_for(windows, use_gpu),
                            timeout_s=timeout_for(windows), on_item=collect), None
    except ChildCrashed as exc:
        if not use_gpu:
            raise
        reason = crash_retry.crash_reason(exc.exitcode)
    rest = [w for w in windows if w[0] not in finished]
    import applog
    applog.get_logger().warning(
        f"job {job_id}: {reason}; running the {len(rest)} unfinished of "
        f"{len(windows)} on the CPU")
    if not rest:
        return {}, reason
    return run_in_child(job_id, body, args_for(rest, False), timeout_s=timeout_for(rest),
                        on_item=collect), reason


def _await_child(job_id, proc, channel, poll_s, worker_deadline, deadline, on_item):
    stage = {}    # the running "stage" ticker, as in the process watcher
    try:
        return _read_child_items(job_id, proc, channel, poll_s, worker_deadline, deadline,
                                 on_item, stage)
    finally:
        if stage.get("ticker") is not None:
            stage.pop("ticker").stop()


def _read_child_items(job_id, proc, channel, poll_s, worker_deadline, deadline, on_item, stage):
    drain_until = None
    told_stopping = False
    while True:
        if background_jobs.is_cancel_requested(job_id):
            raise background_jobs.JobCancelled(job_id)
        now = time.monotonic()
        if now > deadline:
            raise ChildFailed(TIMEOUT_MESSAGE)
        if now > worker_deadline and not told_stopping:
            told_stopping = True
            # A live stage ticker would rewrite the message every few seconds.
            if stage.get("ticker") is not None:
                stage.pop("ticker").stop()
            status = background_jobs.get_status(job_id) or {}
            background_jobs.update_progress(job_id, status.get("progress") or 0.0,
                                            STOPPING_MESSAGE)
        try:
            item = channel.get(timeout=poll_s)
        except queue.Empty:
            if proc.is_alive():
                continue
            if drain_until is None:
                drain_until = time.monotonic() + EXIT_DRAIN_GRACE_S
            elif time.monotonic() > drain_until:
                _log_child_failure(job_id, f"worker exited with code {proc.exitcode} "
                                           "without reporting back")
                if crash_retry.is_native_crash(proc.exitcode):
                    raise ChildCrashed(job_runner.WORKER_LOST_MESSAGE, proc.exitcode)
                raise ChildFailed(job_runner.WORKER_LOST_MESSAGE)
            continue
        except OSError:
            raise ChildFailed(job_process_result.RESULT_FILE_ERROR) from None
        if job_runner._apply_progress_item(job_id, item, stage):
            continue
        if item and item[0] == "item":
            if on_item is not None:
                try:
                    on_item(item[1])
                except background_jobs.JobCancelled:
                    raise
                except Exception as exc:
                    raise ChildFailed(redact_secrets(str(exc))) from None
            continue
        if item and item[0] == "ok":
            return item[1]
        if item and item[0] == "error":
            _log_child_failure(job_id, f"{item[1]}: {item[2]}",
                               item[3] if len(item) >= 4 else "")
            raise ChildFailed(item[2])
        raise ChildFailed(job_runner.WORKER_LOST_MESSAGE)


def _log_child_failure(job_id, reason, traceback_text=""):
    # The job's stored error is the plain message only; the type, traceback
    # and exit code (a native crash has nothing else) go to the server log.
    import applog
    text = f"job {job_id}: GPU worker failed: {reason}"
    if traceback_text:
        text += f"\nworker traceback:\n{traceback_text}"
    applog.get_logger().error(redact_secrets(text))
