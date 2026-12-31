"""jobs/gpu_guard.py -- makes Baihe give way when the GPU runs short of memory or gets hot.

The PC is shared with programs Baihe cannot see or limit (Jellyfin's
transcodes are the case this was built for, and the owner does not want them
capped), so Baihe is the one that yields. `tick` runs on the API's GPU-queue
poller: it reads the card, and while free memory is under the reserve or the
card is past its temperature limit it
- holds queued GPU jobs (gpu_slots.acquire asks `hold_reason`),
- unloads idle models (Ollama's and this process's caches) when memory is short,
- after the set minutes, stops the running jobs that registered a restart
  (started inside `restartable`) and starts them again through the same call the user
  made, so they queue, wait for the card to clear and pick up as a fresh start.

Only jobs whose re-start is known to be clean register (see docs/background-jobs.md,
"Giving way to other programs"). Nothing here raises into a caller, and a card
that can't be read never holds or stops anything.
"""

import contextlib
import contextvars
import threading
import time

from jobs.job_table import _jobs, _lock, _mirror_locked, _warn

ENABLED_KEY = "gpu_guard"
TEMP_KEY = "gpu_guard_temp_c"
STOP_MINUTES_KEY = "gpu_guard_stop_minutes"

# A hold ends only once the card has stayed this far clear for CLEAR_SECONDS,
# so a reading that hovers at the limit doesn't start and stop jobs in turn.
CLEAR_MARGIN_MB = 1024
CLEAR_MARGIN_C = 5
CLEAR_SECONDS = 60
# The poller ticks every 20 s; a state older than this means it stopped, and
# an old reading must not keep jobs held.
STALE_SECONDS = 90
# Free memory under this share of the reserve stops running jobs on the next
# poll rather than after the set minutes. On the V100 with a 5 GB reserve,
# four streams left 1.9 GB free while the 2-minute wait ran; under 2.5 GB a
# fifth stream (about 1.2 GB) has little room left.
CRITICAL_SHARE = 0.5
# A job refused because its model would not fit (memory_headroom) waits this
# long for room before it is left as it ended.
ROOM_WAIT_SECONDS = 3600
# Ollama is asked again at most this often while memory stays short.
UNLOAD_EVERY_SECONDS = 60
# A job stopped this many times in a row is not restarted again: its own
# models may be what fills the card, and a loop would never finish it.
MAX_RESTARTS = 3
# A restart refused as "busy" (a stopped translation's last request still
# running at Ollama) is tried again on later ticks for this long.
RESTART_RETRY_SECONDS = 900
NVIDIA_SMI_TIMEOUT_SECONDS = 5

_guard_lock = threading.Lock()
_state: dict = {}
# job id -> {"run", "restart", "principal", "restarts"}: the run that may be
# stopped and how to start it again.
_restartable: dict = {}
# job id -> {"restart", "principal", "restarts", "why", "stopped_at", "run"}:
# stopped by the guard, not started again yet.
_pending: dict = {}


def _fresh_state() -> dict:
    return {"at": None, "short": False, "hot": False, "since": None, "clear_since": None,
            "free_mb": None, "min_free_mb": None, "temp_c": None, "temp_limit": None,
            "unloaded_at": None}


_state.update(_fresh_state())


# --- settings and readings ---------------------------------------------------

def settings() -> dict:
    """{"enabled", "temp_limit", "stop_minutes", "min_free_mb"}. A settings
    read problem keeps the defaults."""
    out = {"enabled": True, "temp_limit": 85, "stop_minutes": 2}
    try:
        import stored_settings
        out["enabled"] = bool(stored_settings.read(ENABLED_KEY))
        for name, key in (("temp_limit", TEMP_KEY), ("stop_minutes", STOP_MINUTES_KEY)):
            value = stored_settings.read(key)
            if isinstance(value, int) and not isinstance(value, bool):
                out[name] = value
    except Exception as exc:
        _warn("GPU guard: settings could not be read; using the defaults", exc)
    out["min_free_mb"] = min_free_mb()
    return out


def min_free_mb() -> float:
    """The free graphics memory below which GPU jobs are held: the same
    number the job-start check uses."""
    import diagnostics_torch
    return diagnostics_torch.external_busy_min_free_mb()


def read_card():
    """(free_mb, temp_c) of the first GPU nvidia-smi lists, the one jobs run
    on (cuda:0) and the other GPU checks read; None when it can't be read.
    temp_c is None on a card that doesn't report it."""
    import shutil
    from lib.proc import run_captured
    if not shutil.which("nvidia-smi"):
        return None
    try:
        result = run_captured(["nvidia-smi", "--query-gpu=memory.used,memory.total,temperature.gpu",
                               "--format=csv,noheader,nounits"], timeout=NVIDIA_SMI_TIMEOUT_SECONDS)
        if result.timed_out or result.returncode != 0:
            return None
        fields = [x.strip() for x in result.stdout.strip().splitlines()[0].split(",")]
        used, total = float(fields[0]), float(fields[1])
        try:
            temp = float(fields[2])
        except (IndexError, ValueError):
            temp = None   # "[N/A]"
        return total - used, temp
    except Exception:
        return None


# --- the state ---------------------------------------------------------------

def _step(state: dict, reading, conf: dict, now: float) -> dict:
    """One reading through the hold state. Enters at once on a reading past a
    limit; leaves once every reading has been clear by the margins for
    CLEAR_SECONDS. No reading clears it: a guess must not hold jobs."""
    state = dict(state)
    if reading is None:
        return {**_fresh_state(), "unloaded_at": state.get("unloaded_at")}
    free, temp = reading
    floor, limit = conf["min_free_mb"], conf["temp_limit"]
    changed = (state.get("min_free_mb"), state.get("temp_limit")) != (floor, limit)
    state.update(at=now, free_mb=free, temp_c=temp, min_free_mb=floor, temp_limit=limit)
    short_now = free < floor
    hot_now = temp is not None and temp >= limit
    if changed and not (short_now or hot_now):
        # A limit the owner just changed is judged afresh: a card already clear
        # of the new one isn't kept waiting out the clear minute of the old one.
        state.update(short=False, hot=False, since=None, clear_since=None)
        return state
    if short_now or hot_now:
        if not (state["short"] or state["hot"]):
            state["since"] = now
        state["short"] = state["short"] or short_now
        state["hot"] = state["hot"] or hot_now
        state["clear_since"] = None
        return state
    if not (state["short"] or state["hot"]):
        return state
    clear = (free >= floor + CLEAR_MARGIN_MB) and (temp is None or temp <= limit - CLEAR_MARGIN_C)
    if not clear:
        state["clear_since"] = None
        return state
    state["clear_since"] = state["clear_since"] or now
    if now - state["clear_since"] >= CLEAR_SECONDS:
        state.update(short=False, hot=False, since=None, clear_since=None)
    return state


def _why(state: dict) -> str:
    if state.get("clear_since") is not None:
        # The clear minute: say what the card reads now, not the old shortage.
        if state["short"]:
            return f"GPU memory is free again ({state['free_mb'] / 1024:.1f} GB free), checking it stays free"
        return f"the GPU has cooled ({state['temp_c']:.0f} °C), checking it stays cool"
    if state["short"]:
        return (f"low GPU memory ({state['free_mb'] / 1024:.1f} GB free, "
                f"{state['min_free_mb'] / 1024:.1f} GB kept free)")
    return f"the GPU is hot ({state['temp_c']:.0f} °C, limit {state['temp_limit']} °C)"


def _held_text(why: str) -> str:
    return f"Held: {why}. Starts by itself when the GPU is clear."


def _stopped_text(why: str) -> str:
    return f"Stopped: {why}. Starts again by itself when the GPU is clear."


def _room_text(need_mb, floor_mb, free_mb) -> str:
    free = "" if free_mb is None else f", and {free_mb / 1024:.1f} GB is free"
    return (f"Waiting for GPU memory: its model needs about {need_mb / 1024:.1f} GB on top of "
            f"the {floor_mb / 1024:.1f} GB kept free{free}. Starts by itself when there is room.")


def hold_reason(now: float | None = None):
    """The queued-job message while GPU jobs are held, else None. Reads only
    the last tick's state (no nvidia-smi), so it is safe under job_table._lock."""
    now = time.time() if now is None else now
    with _guard_lock:
        state = dict(_state)
    if not (state["short"] or state["hot"]) or state["at"] is None or now - state["at"] > STALE_SECONDS:
        return None
    return _held_text(_why(state)) + _idle_whisper_note(state)


def _idle_whisper_note(state: dict) -> str:
    """The guard no longer frees cached Whisper models (that crashed the app),
    so while memory is short and one is cached, say where that memory is and
    how to get it back instead of leaving a bare "low GPU memory"."""
    if not state["short"]:
        return ""
    import whisper_models
    if not whisper_models._whisper_model_cache:
        return ""
    return (" A speech model stays loaded after Live or a transcription and holds some of it;"
            " it is freed when a transcription ends, in Diagnostics > Loaded now, or when Baihe restarts.")


def status() -> dict:
    """What the guard sees, for Diagnostics and tests. Numbers only."""
    with _guard_lock:
        state = dict(_state)
        pending = len(_pending)
    return {"short": state["short"], "hot": state["hot"], "free_mb": state["free_mb"],
            "min_free_mb": state["min_free_mb"], "temp_c": state["temp_c"],
            "since": state["since"], "pending_restarts": pending}


def restart_pending(job_id: str) -> bool:
    """True while job_id is stopped by the guard and will be started again: its run
    reads "cancelled", but whoever waits on it should keep waiting."""
    with _guard_lock:
        return job_id in _pending


# --- restartable jobs --------------------------------------------------------

# (job_id, restart) offered by the `restartable` block this code runs in.
_offer: contextvars.ContextVar = contextvars.ContextVar("gpu_guard_restart_offer", default=None)
# The _pending entry the guard is starting again, while it does so. The new run
# registers inside that call and can be refused (and moved to _pending) before
# the call returns, so its restart count can't be added afterwards.
_restarting: contextvars.ContextVar = contextvars.ContextVar("gpu_guard_restarting", default=None)


def is_restart() -> bool:
    """True while the guard is starting a run again, which no one pressed anything for."""
    return _restarting.get() is not None


def refuse_cancelled_restart_locked() -> None:
    """Caller holds job_table._lock, before admitting a start. A Cancel that lands
    while the guard prepares a restart has already been answered "cancelled", so the
    start it leads to must not happen."""
    entry = _restarting.get()
    if entry is not None and entry.get("cancelled"):
        from lib.errors import ConflictError
        raise ConflictError("This job was cancelled, so it was not started again.")


@contextlib.contextmanager
def restartable(job_id: str, restart):
    """Inside the block, a start of job_id registers its run for restart
    (allow_restart) as the run is created, before its thread or process can
    run. Registering after the start returned would let a job that is
    refused GPU memory at once end Failed instead of waiting for room. Use
    it only for a job whose stop-and-start again is clean."""
    token = _offer.set((job_id, restart))
    try:
        yield
    finally:
        _offer.reset(token)


def take_restart_offer_locked(job_id: str) -> None:
    """Caller holds job_table._lock, right after creating job_id's run."""
    offer = _offer.get()
    if offer is not None and offer[0] == job_id:
        _register(job_id, _jobs.get(job_id), offer[1])


def allow_restart(job_id: str, restart) -> None:
    """Lets the guard stop job_id's current run and start it again with
    `restart()` (called with the starter's principal, so ownership and caps
    are checked as they were). Starts go through `restartable` instead, so
    the run is registered before it can be refused; this registers a run
    that already exists."""
    with _lock:
        run = _jobs.get(job_id)
    _register(job_id, run, restart)


def _register(job_id, run, restart) -> None:
    from lib import acting
    if run is None or run.get("status") not in ("queued", "running"):
        return
    restarting = _restarting.get()
    restarts = restarting["restarts"] + 1 if restarting else 0
    with _guard_lock:
        _restartable[job_id] = {"run": run, "restart": restart, "restarts": restarts,
                                "principal": acting.acting_principal()}


def _forget_ended_locked() -> None:
    """Caller holds both locks. Drops registrations of runs that ended or were
    replaced. A queued process job gets a new job dict when it is promoted
    (job_runner._register_process_job), which is the same run: the
    registration follows it. The queued dict is left behind as it was, so it
    still says "queued"; a run cancelled or cleared while queued doesn't."""
    for job_id, entry in list(_restartable.items()):
        run = _jobs.get(job_id)
        if _follows_promotion(entry, run):
            entry["run"] = run
        if run is None or run is not entry["run"] or run.get("status") not in ("queued", "running"):
            del _restartable[job_id]


def _follows_promotion(entry, run) -> bool:
    return (run is not None and run is not entry["run"] and entry["run"].get("status") == "queued"
            and run.get("kind") == "process" and run.get("status") == "running")


def wait_for_room_locked(job_id: str, run: dict, need_mb, error: str) -> bool:
    """Caller holds job_table._lock, as `run` ends refused by memory_headroom
    for `need_mb` MB of GPU memory. A registered run then goes back to
    "queued", saying it waits for room, instead of ending Failed: True, and
    the caller records nothing more and sends no notification. A run already
    asked to stop ends cancelled instead, also True. False (it ends as usual)
    when the guard isn't reading the card, the run didn't register or it
    already used its restarts."""
    if not need_mb:
        return False
    if run.get("cancel_requested"):
        from jobs import job_runner
        job_runner._mark_cancelled_locked(job_id, run)
        return True
    now = time.time()
    with _guard_lock:
        entry = _restartable.get(job_id)
        if entry is None or not (entry["run"] is run or _follows_promotion(entry, run)) \
                or entry["restarts"] >= MAX_RESTARTS or _pending_other_than_restart(job_id) \
                or _state["at"] is None or now - _state["at"] > STALE_SECONDS:
            return False
        del _restartable[job_id]
        _pending[job_id] = {**entry, "run": run, "why": "not enough free GPU memory for its model",
                            "room_mb": float(need_mb), "error": error, "stopped_at": now}
        floor, free = _state["min_free_mb"], _state["free_mb"]
    run.pop("result", None)
    run.update(status="queued", error=None, message=_room_text(need_mb, floor, free))
    _mirror_locked(job_id)
    return True


def cancel_restart(job_id: str) -> bool:
    """Ends job_id's pending restart because the user cancelled it. A run the guard
    stopped reads "cancelled" already; one waiting for room is still queued, with no
    thread and no place in the GPU queue to end it, so it is ended here. False when a
    run is left for the caller to cancel (end_restart_locked)."""
    import background_jobs
    hooks = []
    # Both steps under one hold of _lock: a tick already past reading _pending
    # would otherwise find the run still queued and start it.
    with _lock:
        if not end_restart_locked(job_id):
            return False
        if _jobs[job_id].get("status") == "queued":
            hooks = background_jobs._cancel_queued_locked(job_id, _jobs[job_id])
    background_jobs._run_finish_hooks(hooks)
    return True


def end_restart_locked(job_id: str) -> bool:
    """Caller holds job_table._lock and cancels job_id for the user. Drops its pending
    restart, refusing one already under way (refuse_cancelled_restart_locked), and says
    so on the run; a run still waiting for room is left queued for the caller to end.
    False when none was pending, the stopped run is still running or finished first,
    or a newer run took its place."""
    with _guard_lock:
        entry = _pending.pop(job_id, None)
        if entry is None:
            return False
        entry["cancelled"] = True
    run = entry["run"]
    if _jobs.get(job_id) is not run:
        return False   # run again by hand since: the Cancel is for that run
    text = f"Stopped: {entry['why']}. Cancelled, so it was not started again."
    if run.get("status") not in ("queued", "cancelled"):
        run["stop_message"] = text   # what it says if it does stop, rather than finish
        return False
    run["message"] = text
    if run.get("status") == "cancelled":
        _mirror_locked(job_id)
    return True


def starting_again(job_id: str) -> bool:
    """True while the guard is starting job_id again: its old run already
    reads "cancelled" (a start refuses an id still queued) and the new run
    is not created yet."""
    with _guard_lock:
        entry = _pending.get(job_id)
        return bool(entry and entry.get("restarting"))


def _pending_other_than_restart(job_id) -> bool:
    """Caller holds _guard_lock. True while job_id waits in _pending, unless
    it is the stopped run the guard is starting again right now: the new run
    may itself be refused at once and wait in its place."""
    entry = _pending.get(job_id)
    return entry is not None and not entry.get("restarting")


def _start_again(entry) -> None:
    """entry's restart(), as its starter, marked as the guard's restart of entry."""
    def marked():
        _restarting.set(entry)
        return entry["restart"]()
    _call_as(entry["principal"], marked)


def _drop_pending(job_id, entry) -> bool:
    """Drops entry from _pending. False if it had already left: the user cancelled it
    (its run then keeps what the cancel wrote), or a new run of job_id waits in its place."""
    with _guard_lock:
        if _pending.get(job_id) is not entry:
            return False
        del _pending[job_id]
        return True


def _claim_restart(job_id, entry) -> bool:
    """Marks entry as being started again. False if a Cancel took it out of _pending
    since the tick read it."""
    with _guard_lock:
        if _pending.get(job_id) is not entry:
            return False
        entry["restarting"] = True
        return True


def _call_as(principal, fn):
    """fn() with `principal` as the acting principal, in a context of its own."""
    from lib import acting

    def run():
        token = acting.bind_request()
        try:
            if principal is not None:
                acting.note_acting_principal(principal)
            return fn()
        finally:
            acting.unbind_request(token)
    return contextvars.Context().run(run)


# --- one tick ----------------------------------------------------------------

def _any_job_running() -> bool:
    with _lock:
        return any(j.get("status") == "running" for j in _jobs.values())


def _free_idle_models(state: dict, now: float) -> None:
    """Unloads what no running job needs. Only while nothing in Baihe runs: a
    running job may be using any of them, and the caches can't say which. An
    idle warm worker runs no job, so it goes whatever else runs."""
    from jobs import warm_worker
    warm_worker.retire_idle("the GPU is short of memory")
    if state["unloaded_at"] is not None and now - state["unloaded_at"] < UNLOAD_EVERY_SECONDS:
        return
    if _any_job_running():
        return
    state["unloaded_at"] = now
    try:
        import whisper_models
        # Not the Whisper models: freeing a CTranslate2 CUDA model from the
        # poller's thread crashed the whole app (access violation), and the
        # same family of crash made shutdown stop freeing them.
        whisper_models.release_gpu_models(ctranslate2=False)
        # What Live's thread loaded it frees itself; a busy one is left alone.
        # Short, because this is the poller's thread.
        whisper_models.request_owned_unload(timeout=2.0)
    except Exception as exc:
        _warn("GPU guard: freeing the app's models failed", exc)


def _stop_due(state: dict, now: float, stop_minutes: int) -> bool:
    """After the set minutes of one unbroken hold; at once when free memory
    is under CRITICAL_SHARE of the reserve, since then the next stream may
    not start at all. Never in the clear minute, and never with 0 minutes."""
    if stop_minutes <= 0 or state["since"] is None or state.get("clear_since") is not None:
        return False
    if state["short"] and state["free_mb"] is not None \
            and state["free_mb"] < state["min_free_mb"] * CRITICAL_SHARE:
        return True
    return now - state["since"] >= stop_minutes * 60


def _stop_running(state: dict, now: float, stop_minutes: int) -> None:
    import background_jobs
    if not _stop_due(state, now, stop_minutes):
        return
    stop = {}
    with _lock, _guard_lock:
        _forget_ended_locked()
        for job_id, entry in list(_restartable.items()):
            run = entry["run"]
            if run.get("status") != "running" or not run.get("gpu_touching") \
                    or run.get("cancel_requested") or job_id in _pending:
                continue
            stop[job_id] = _pending[job_id] = {**entry, "why": _why(state), "stopped_at": now}
            # The message the run keeps once it is cancelled (job_runner._mark_cancelled_locked),
            # so a guard stop doesn't read like the user's own Cancel.
            run["stop_message"] = _stopped_text(_why(state))
            del _restartable[job_id]
    for job_id, entry in stop.items():
        _log(f"GPU guard: stopping job {job_id}: {entry['why']}")
        with _lock:
            with _guard_lock:
                pending = _pending.get(job_id) is entry
            run = entry["run"]
            if not pending or _jobs.get(job_id) is not run:
                continue   # the user cancelled it since; that Cancel stops this run
            background_jobs.request_cancel(job_id)
            # Replaces "Cancelling..." only while it is still stopping.
            if run.get("status") == "running":
                run["message"] = f"Stopping: {entry['why']}."
                _mirror_locked(job_id)


def _set_message(job_id, run, text) -> None:
    with _lock:
        if _jobs.get(job_id) is run:
            run["message"] = text
            _mirror_locked(job_id)


def _set_pending_message(job_id, entry, text) -> None:
    """What the job says while entry waits; nothing once a Cancel ended the wait."""
    with _lock:
        with _guard_lock:
            pending = _pending.get(job_id) is entry
        if pending:
            _set_message(job_id, entry["run"], text)


def _waiting_locked(job_id, run) -> bool:
    """Caller holds _lock. Still the run waiting for room: not cancelled,
    cleared or started again by hand meanwhile."""
    return _jobs.get(job_id) is run and run.get("status") == "queued"


def _end_waiting(job_id: str, entry: dict, note: str) -> None:
    """Ends a run that waited for room the way it would have ended without
    the wait: Failed with its own sentence, and the failure notification."""
    from jobs.job_settings import _notify_job_finished
    run = entry["run"]
    _drop_pending(job_id, entry)
    with _lock:
        if not _waiting_locked(job_id, run):
            return
        run.update(status="error", error=entry["error"], message=note, finished_at=time.time())
        _mirror_locked(job_id)
    _notify_job_finished(run.get("description"), "error", job_id=job_id,
                         owner_user_id=run.get("owner_user_id"), reason=entry["error"])


def _room_step(job_id: str, entry: dict, state: dict, now: float) -> None:
    """A run refused for GPU memory (wait_for_room_locked) starts again once
    free memory covers the reserve plus its model, for up to an hour."""
    from jobs import job_launch
    run, room = entry["run"], entry["room_mb"]
    with _lock:
        waiting = _waiting_locked(job_id, run)
    if not waiting or job_launch.is_stopping():
        _drop_pending(job_id, entry)
        return
    free, floor = state["free_mb"], state["min_free_mb"]
    if free is None or state["short"] or state["hot"] or free < floor + room:
        if now - entry["stopped_at"] >= ROOM_WAIT_SECONDS:
            _end_waiting(job_id, entry, "The GPU did not have room for its model within an hour.")
        else:
            with _lock:
                if _waiting_locked(job_id, run):
                    _set_message(job_id, run, _room_text(room, floor, free))
        return
    with _lock:
        if not _waiting_locked(job_id, run):
            return
        # The start refuses a job id that is still queued; the new run replaces this record.
        # Cancelled and still pending, like a guard stop, so a waiter reads it as still
        # going during the start rather than Failed.
        run.update(status="cancelled", message="", finished_at=now)
        _mirror_locked(job_id)
        with _guard_lock:
            entry["restarting"] = True
    try:
        _start_again(entry)
    except Exception as exc:
        from engine_backends.redaction import redact_secrets
        from jobs.job_settings import _notify_job_finished
        if not _drop_pending(job_id, entry):
            return
        _warn(f"GPU guard: job {job_id} could not be started again", exc)
        with _lock:
            run.update(status="error", error=entry["error"],
                       message="It did not start again: " + redact_secrets(str(exc))[:200])
            if _jobs.get(job_id) is run:
                _mirror_locked(job_id)
        _notify_job_finished(run.get("description"), "error", job_id=job_id,
                             owner_user_id=run.get("owner_user_id"), reason=entry["error"])
        return
    _drop_pending(job_id, entry)
    _log(f"GPU guard: job {job_id} started again once the GPU had room")


def _restart_pending(state: dict, now: float) -> None:
    from jobs import job_launch
    from jobs.job_settings import get_gpu_limit_enabled
    from lib.errors import ConflictError
    with _guard_lock:
        pending = list(_pending.items())
    for job_id, entry in pending:
        run = entry["run"]
        if entry.get("room_mb"):
            _room_step(job_id, entry, state, now)
            continue
        if not entry.get("restarting") and _jobs.get(job_id) is not run:
            # Cleared, or run again by hand: the stopped run is no longer the job's run.
            _drop_pending(job_id, entry)
            continue
        if run.get("status") in ("queued", "running") or entry["stopped_at"] == now:
            continue   # still stopping; a run stopped this tick starts again on the next
        if run.get("status") != "cancelled":
            # It finished (or failed) before the stop took: nothing to start again.
            _drop_pending(job_id, entry)
            continue
        if job_launch.is_stopping():
            _drop_pending(job_id, entry)
            continue
        if entry["restarts"] >= MAX_RESTARTS:
            if _drop_pending(job_id, entry):
                _set_message(job_id, run, f"Stopped: {entry['why']}. Stopped {entry['restarts'] + 1} times, "
                                          "so it was not started again.")
            continue
        # With the GPU limit off a start is never queued, so it would load at
        # once on a card that is still short: wait for the card to clear.
        if (state["short"] or state["hot"]) and not get_gpu_limit_enabled():
            _set_pending_message(job_id, entry, _stopped_text(entry["why"]))
            continue
        if not _claim_restart(job_id, entry):
            continue
        try:
            _start_again(entry)
        except ConflictError:
            with _guard_lock:
                entry["restarting"] = False
            if now - entry["stopped_at"] < RESTART_RETRY_SECONDS:
                _set_pending_message(job_id, entry, _stopped_text(entry["why"]))
            elif _drop_pending(job_id, entry):
                _set_message(job_id, run,
                             f"Stopped: {entry['why']}. It could not start again: it was still busy.")
            continue
        except Exception as exc:
            from engine_backends.redaction import redact_secrets
            if not _drop_pending(job_id, entry):
                continue
            _warn(f"GPU guard: job {job_id} could not be started again", exc)
            _set_message(job_id, run, f"Stopped: {entry['why']}. It did not start again: "
                                      + redact_secrets(str(exc))[:200])
            continue
        _drop_pending(job_id, entry)
        _log(f"GPU guard: job {job_id} started again")


def tick(now: float | None = None, reading=...) -> dict:
    """One guard step (the API's GPU-queue poller, before it re-checks the
    queue). `reading` is for tests. Never raises; returns status()."""
    now = time.time() if now is None else now
    try:
        conf = settings()
        if not conf["enabled"]:
            with _guard_lock:
                _state.clear()
                _state.update(_fresh_state())
                waiting = [(jid, e) for jid, e in _pending.items() if e.get("room_mb")]
                _pending.clear()
            for job_id, entry in waiting:
                _end_waiting(job_id, entry, "")
            return status()
        reading = read_card() if reading is ... else reading
        with _guard_lock:
            state = _step(_state, reading, conf, now)
        if state["short"]:
            _free_idle_models(state, now)
        _stop_running(state, now, conf["stop_minutes"])
        with _guard_lock:
            _state.clear()
            _state.update(state)
        _restart_pending(state, now)
    except Exception as exc:
        _warn("GPU guard tick failed", exc)
    return status()


def _log(text: str) -> None:
    try:
        import applog
        applog.get_logger().warning(text)
    except Exception:
        pass


def reset_for_tests() -> None:
    with _guard_lock:
        _state.clear()
        _state.update(_fresh_state())
        _restartable.clear()
        _pending.clear()
