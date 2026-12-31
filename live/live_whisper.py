"""Keeps Live's Whisper calls from stalling the job or outlasting Stop.

faster-whisper cannot be interrupted inside a decode step, and it yields segments
only after decoding a whole 30 s window, so a call that is given up on usually
keeps running for a while. WhisperRunner therefore owns the ONE thread Live may
have inside Whisper at a time: while an abandoned call is still alive, no other
call (and so no second model load or competing decode) is started; the chunk is
skipped instead. The cached model is never dropped to get rid of a stuck call:
the thread still holds it, so dropping frees no memory and only makes the next
call load a second copy.
"""
import whisper_models
import collections
import contextvars
import os
import re
import sys
import threading
import time
import traceback
import weakref

import background_jobs
from jobs import job_runner

# A chunk should take well under its own length; this is generous so a busy GPU
# or a slow CPU is warned about long before a chunk is given up on.
MIN_CHUNK_TIMEOUT = 30.0
CHUNK_TIMEOUT_FACTOR = 6.0
# Covers a first-time model download, which has no other time limit.
WARM_UP_TIMEOUT = 900.0
POLL_SECONDS = 0.1
# Whisper's cached model is freed after this long without a Live call. The
# BAIHE_LIVE_WHISPER_IDLE_SECONDS override exists so a test copy can watch
# several unloads in minutes.
IDLE_UNLOAD_SECONDS = 300.0
# How long an abandoned worker gets to reach its next segment before it is
# treated as stuck; kept short so Stop returns within a couple of seconds.
ABANDON_GRACE_SECONDS = 1.0
WARM_UP_SECONDS = 2
WARM_UP_NOISE_LEVEL = 0.01


class ChunkTimeout(Exception):
    """Whisper did not finish a chunk within the limit; `seconds` is the limit."""

    def __init__(self, seconds: float):
        super().__init__(f"Whisper did not finish in {seconds:.0f} s")
        self.seconds = seconds


class WhisperBusy(Exception):
    """An earlier, abandoned Whisper call is still running; `label` names it."""

    def __init__(self, label: str):
        super().__init__(f"Whisper is still busy with {label}")
        self.label = label


class _Abandoned(Exception):
    """Raised inside the worker, from its per-segment callback, to end the decode."""


def chunk_timeout(segment_seconds: float) -> float:
    return max(MIN_CHUNK_TIMEOUT, CHUNK_TIMEOUT_FACTOR * float(segment_seconds))


def _log(level: str, text: str) -> None:
    """App log only: a stack names file paths, which never go to a client."""
    try:
        import applog
        getattr(applog.get_logger(), level)(text)
    except Exception:
        pass


# Same shape as jobs.job_results.URL_PATTERN: a stream URL can carry a
# signed token, so a logged reason never keeps one.
_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)


def log_failure(what: str, exc: BaseException) -> None:
    """Logs why a Live step failed when the page only gets a fixed note."""
    _log("warning", f"Live: {what}: {type(exc).__name__}: {_URL_RE.sub('[URL]', _redacted(exc))}")


# The one Whisper thread this process may have, across jobs: a per-runner field
# would let Stop then Start put a second decode beside an abandoned, stuck one.
# A call the job gave up on while it was alive also holds a gpu_lock claim until
# the thread exits.
_outstanding_lock = threading.Lock()
_outstanding = None


# One decode at a time across Live sessions: sessions with the same Whisper size share one loaded
# model, and a second concurrent call would hit the "one Whisper thread" guard below. A session waiting for its turn
# still notices Stop and its chunk time limit.
_turn = threading.Lock()


def _idle_unload_seconds() -> float:
    try:
        value = float(os.environ.get("BAIHE_LIVE_WHISPER_IDLE_SECONDS", IDLE_UNLOAD_SECONDS))
        return min(max(1.0, value), 86400.0)
    except ValueError:
        return IDLE_UNLOAD_SECONDS


class _Call:
    """What a call needs from the thread it runs on (is_alive, join, ident),
    for a call run by the owner thread instead of a thread of its own."""

    def __init__(self, target):
        self._target = target
        self._started = False
        self._done = threading.Event()
        self.ident = None

    def start(self):
        self._started = True
        try:
            _owner.submit(self)
        except BaseException:
            self._started = False
            raise

    def is_alive(self) -> bool:
        return self._started and not self._done.is_set()

    def join(self, timeout=None):
        self._done.wait(timeout)

    def _run(self, on_done=None):
        self.ident = threading.get_ident()
        target = self._target
        assert target is not None   # a call is run once
        try:
            target()
        finally:
            if on_done is not None:
                # Before the call counts as ended, so no one sees the model it loaded unclaimed.
                on_done()
            # The target's closure holds the call's error and its traceback,
            # which hold the model's frame: kept, the model would outlive the
            # idle free and be destroyed on whatever thread drops this last.
            self._target = None
            self._done.set()


class _UnloadRequest:
    """Asks the owner thread to free the models it loaded, for a caller on
    another thread (a job that ended or is starting, Free, the GPU guard)."""

    def __init__(self):
        self.done = threading.Event()
        self.cancelled = False


class _Owner:
    """The ONE thread that loads, decodes with and frees Live's cached Whisper
    model. A CTranslate2 CUDA model freed from a thread other than the one that
    loaded it crashed the whole app (access violation in ctranslate2.dll), and
    a thread per call left every model with a loader that was already gone.
    The models it loaded are registered with whisper_models, whose release
    functions then ask this thread to free them instead of clearing the cache
    themselves. After IDLE_UNLOAD_SECONDS with no call the thread frees them
    too and ends; the next call starts a new thread, which loads afresh."""

    def __init__(self):
        self._cond = threading.Condition()
        self._queue = collections.deque()
        self._thread = None
        self._loaded: dict = {}   # cache key -> weakref of the model the owner built; owner thread only

    def submit(self, call) -> None:
        with self._cond:
            self._queue.append(call)
            if self._thread is None:
                thread = threading.Thread(target=self._loop, daemon=True, name="live-whisper")
                try:
                    thread.start()
                except BaseException:
                    self._queue.remove(call)
                    raise
                self._thread = thread
            self._cond.notify()

    def abandon(self) -> None:
        """Lets the current thread end after its call and starts the next call
        on a new one. For tests, whose stuck calls would hold up the next test."""
        with self._cond:
            self._thread = None
            self._queue.clear()
        self._forget_all()

    def request_unload(self, timeout: float) -> None:
        """Asks the owner to free what it loaded and waits up to `timeout` for
        it. A busy or stuck owner just runs the request when its call ends; the
        caller carries on without the memory. Called on the owner thread
        itself (a Live call whose load needs room), it frees at once."""
        with self._cond:
            if self._thread is None:
                return
            if self._thread is threading.current_thread():
                direct = True
            else:
                direct = False
                request = _UnloadRequest()
                self._queue.append(request)
                self._cond.notify()
        if direct:
            self._free_loaded(max_holders=None)
        else:
            if not request.done.wait(timeout):
                # A request run after its caller moved on could evict a model that
                # a job has taken since.
                request.cancelled = True

    def _loop(self) -> None:
        me = threading.current_thread()
        while True:
            with self._cond:
                if self._thread is not me:
                    return
                if not self._queue:
                    self._cond.wait(_idle_unload_seconds())
                    if self._thread is not me:
                        return
                item = self._queue.popleft() if self._queue else None
            if isinstance(item, _UnloadRequest):
                try:
                    if not item.cancelled:
                        self._free_loaded(max_holders=1)
                finally:
                    item.done.set()
                continue
            if item is not None:
                before = set(whisper_models._whisper_model_cache)
                item._run(on_done=lambda: self._claim_new(me, before))
                continue
            self._free_loaded(max_holders=0)
            with self._cond:
                if self._thread is not me:
                    return
                if not self._queue and not self._loaded:
                    # A call that arrives after this starts a new thread.
                    self._thread = None
                    return

    def _claim_new(self, me, before) -> None:
        """Registers the models this thread itself built during the call just
        run: one a job thread built meanwhile is that job's."""
        if self._thread is not me:
            return
        cache = whisper_models._whisper_model_cache
        for key in [k for k in list(cache) if k not in before]:
            if whisper_models.loaded_by(key) == threading.get_ident():
                try:
                    self._loaded[key] = weakref.ref(cache[key])
                except TypeError:
                    continue
                whisper_models.register_thread_owned(key, self.request_unload)

    def _forget_all(self) -> None:
        for key in list(self._loaded):
            whisper_models.unregister_thread_owned(key)
        self._loaded = {}

    def _free_loaded(self, max_holders) -> None:
        """Frees the models this thread loaded that are still cached as it
        loaded them (a model a job replaced or added is that job's); what could
        not be freed stays listed for the next try. Not while more than
        max_holders GPU jobs hold a slot (None: no check): a Live session holds
        one for its whole run, and a job may be using the cached model. The idle
        timer allows none; a job asking for room allows its own."""
        if not self._loaded:
            return
        try:
            if max_holders is not None:
                from jobs import gpu_slots
                if gpu_slots.holder_count() > max_holders:
                    return
            cache = whisper_models._whisper_model_cache
            ours = [k for k, ref in self._loaded.items() if k in cache and cache[k] is ref()]
            if ours:
                whisper_models.release_whisper_model_keys(ours)
                _log("info", "Live: freed the idle Whisper model")
            self._forget_all()
        except Exception as exc:
            _log("warning", f"Live: could not free the idle Whisper model: {_redacted(exc)}")


_owner = _Owner()


def _detached(entry: dict) -> bool:
    """A model load stopped before it reached its decode. A load has no cancel
    point, so the thread runs on until the model is in the cache, but it then
    quits without decoding: it is no session's call, and the next call waits for
    it (and reuses the model) instead of being refused. A load abandoned at the
    time limit is not detached: it may be stuck, and stays its session's."""
    return entry["detached"]


def outstanding_label():
    """Label of the Whisper call still alive in this process, else None; a
    detached model load is not counted, so it does not block the next Start."""
    with _outstanding_lock:
        entry = _outstanding
        if entry is not None and entry["worker"].is_alive() and not _detached(entry):
            return entry["label"]
    return None


def thread_label():
    """Label of any Whisper thread alive in this process, a detached load
    included, else None. It outlives an abandoned call's job, so admin "nothing
    running" checks use it: the thread may still write the model cache or
    release its gpu_lock row."""
    with _outstanding_lock:
        entry = _outstanding
        if entry is not None and entry["worker"].is_alive():
            return entry["label"]
    return None


def gpu_claim_held() -> bool:
    """True while an abandoned GPU call of this process holds its gpu_lock claim."""
    with _outstanding_lock:
        entry = _outstanding
        return bool(entry is not None and entry["claimed"] and entry["worker"].is_alive())


CLAIM_HOLDER = f"live-whisper:{os.getpid()}"
# Shown on a queued job when only the abandoned call holds the GPU.
WAIT_MESSAGE = "Waiting for the GPU (a Live Whisper call is still finishing)"


def _redacted(exc: BaseException) -> str:
    try:
        from engine_backends.shared import redact_secrets
        return redact_secrets(str(exc))
    except Exception:
        return type(exc).__name__


def wait_for_outstanding(timeout: float) -> bool:
    """Joins the Whisper thread still alive in this process; True once none is.
    Admin actions that replace the database or the model cache call this: an
    abandoned worker can still be writing the model or releasing its gpu_lock
    row after its job has ended."""
    with _outstanding_lock:
        entry = _outstanding
    if entry is not None and entry["worker"].is_alive():
        entry["worker"].join(max(0.0, timeout))
    return thread_label() is None


def _claim_gpu(entry: dict) -> None:
    """Holds a gpu_lock slot while an abandoned GPU call may still decode, so a
    queued GPU job (or a CLI run) is not promoted into its VRAM after the Live
    job released its own slot. Never heartbeated: a call stuck forever stops
    counting after gpu_slots.GPU_LOCK_STALE_SECONDS, like any silent holder."""
    if not entry["gpu"]:
        return
    try:
        from jobs import gpu_slots
        with _outstanding_lock:
            if entry["ended"]:
                return
            # Up to the table's cap, not the user's gpu_max_parallel: the Live
            # job still holds its own slot at this moment.
            entry["claimed"] = gpu_slots.take(
                CLAIM_HOLDER, "an abandoned Live Whisper decode",
                max_holders=gpu_slots.GPU_LOCK_MAX_SLOTS)
    except Exception as exc:
        _log("warning", f"Live: could not claim the GPU for the abandoned call: {_redacted(exc)}")


def _worker_ended(entry: dict) -> None:
    """Releases the claim and wakes the queue: a GPU job held back by the claim
    has nothing else to wake it."""
    with _outstanding_lock:
        entry["ended"] = True
        held, entry["claimed"] = entry["claimed"], False
        if held:
            try:
                from jobs import gpu_slots
                gpu_slots.release(CLAIM_HOLDER)
            except Exception as exc:
                _log("warning", f"Live: could not release the GPU claim: {_redacted(exc)}")
    if held:
        try:
            job_runner._promote_next_queued_gpu_job()
        except Exception as exc:
            _log("warning", f"Live: could not promote the next GPU job: {_redacted(exc)}")


class WhisperRunner:
    """Runs Whisper calls one at a time on a worker thread the job polls. Stop
    and a time limit are noticed within a poll; the worker quits at its next
    segment. `clock`, `poll` and `grace` are injectable so tests need no sleeps."""

    def __init__(self, should_stop, note, clock=None, poll: float | None = None, grace: float | None = None,
                 gpu: bool = False):
        self._should_stop = should_stop
        self._note = note
        self._clock = clock or time.monotonic
        self._poll = POLL_SECONDS if poll is None else poll
        self._grace = grace
        self._gpu = bool(gpu)
        self._closed = False
        self._entry = None

    @property
    def grace(self) -> float:
        return ABANDON_GRACE_SECONDS if self._grace is None else self._grace

    def busy_with(self):
        """Label of this runner's own call still running, else None: another
        session's decode is not this job's to report."""
        entry = self._entry
        if entry is not None and entry["worker"].is_alive() and not _detached(entry):
            return entry["label"]
        return None

    def close(self):
        """Marks the job over; returns the label of a call still running, to be
        named in the final status. That thread ends by itself at its next segment."""
        self._closed = True
        return self.busy_with()

    def run(self, call, timeout: float, label: str, give_up=None, loads_first: bool = False):
        """give_up() is a second, per-call Stop. loads_first: `call` loads the
        model before its first progress_cb, and is detached if given up on then."""
        should_stop = self._should_stop if give_up is None else (
            lambda: self._should_stop() or give_up())
        deadline = self._clock() + timeout
        while not _turn.acquire(timeout=self._poll):
            if should_stop():
                raise background_jobs.JobCancelled("live whisper")
            if self._clock() >= deadline:
                raise ChunkTimeout(timeout)
        try:
            return self._run_in_turn(call, max(deadline - self._clock(), self._poll), label,
                                     should_stop, loads_first)
        finally:
            _turn.release()

    def _run_in_turn(self, call, timeout: float, label: str, should_stop, loads_first: bool):
        """call(progress_cb) -> result. progress_cb(fraction) must be called by
        `call` once per segment: it is where an abandoned worker ends. Raises
        WhisperBusy when an earlier call (not a detached load, which it waits
        out) is still alive, JobCancelled once Stop
        is pressed and ChunkTimeout after `timeout` seconds; the worker is
        abandoned in the last two cases."""
        abandoned = threading.Event()
        box = {}
        entry = {"worker": None, "label": label, "gpu": self._gpu, "claimed": False, "ended": False,
                 "loading": bool(loads_first), "detached": False}

        def progress(_fraction):
            # Under the lock, so a Stop sees the load and decode stages apart.
            with _outstanding_lock:
                if abandoned.is_set():
                    raise _Abandoned
                entry["loading"] = False

        def work():
            try:
                box["value"] = call(progress)
            except _Abandoned:
                pass
            except BaseException as exc:
                box["error"] = exc
            finally:
                if abandoned.is_set():
                    _log("info", f"Live: the abandoned Whisper call ({label}) has ended"
                         + (" after the job did" if self._closed else ""))
                _worker_ended(entry)

        global _outstanding
        # The job's context goes along: a session started away from the PC
        # loads Whisper offline (lib/model_offline.py), and a new thread
        # would otherwise start with an empty context.
        context = contextvars.copy_context()
        worker = _Call(lambda: context.run(work))
        entry["worker"] = worker
        # Read before the worker starts: a call that finishes its first step
        # (or a test clock moved by it) must not push the limit further out.
        deadline = self._clock() + timeout
        while True:
            with _outstanding_lock:
                current = _outstanding
                if current is None or not current["worker"].is_alive():
                    worker.start()
                    # Only a started thread is outstanding: join() on an unstarted one raises.
                    _outstanding = entry
                    self._entry = entry
                    break
                if not _detached(current):
                    raise WhisperBusy(current["label"])
            # A detached load ends by itself with the model cached; this call then reuses it.
            current["worker"].join(self._poll)
            if should_stop():
                raise background_jobs.JobCancelled("live whisper")
            if self._clock() >= deadline:
                raise ChunkTimeout(timeout)
        while True:
            worker.join(self._poll)
            if not worker.is_alive():
                break
            if should_stop():
                self._abandon(entry, abandoned, "stop")
                raise background_jobs.JobCancelled("live whisper")
            if self._clock() >= deadline:
                self._abandon(entry, abandoned, "time limit")
                raise ChunkTimeout(timeout)
        if "error" in box:
            raise box["error"]
        return box["value"]

    def finish(self) -> str:
        """Closes the runner and returns the job's final status. A call that
        outlives the job is named in the notes, because the final status message
        is replaced by the cancel text."""
        busy = self.close()
        if busy:
            self._note(f"Whisper is still finishing {busy} in the background; it ends by itself.")
        return "Stopped."

    def timing(self, path: str, audio_seconds: float) -> "ChunkTiming":
        return ChunkTiming(path, audio_seconds, self._gpu)

    def _abandon(self, entry: dict, abandoned: threading.Event, why: str) -> None:
        worker = entry["worker"]
        with _outstanding_lock:
            entry["detached"] = entry["loading"] and why == "stop"
            abandoned.set()
        # A load has no segment to end at, so waiting the grace out only delays Stop.
        if not entry["detached"]:
            worker.join(self.grace)
        if not worker.is_alive():
            return
        _claim_gpu(entry)
        frame = sys._current_frames().get(worker.ident)
        stack = "".join(traceback.format_stack(frame)) if frame is not None else "(gone)"
        _log("warning", f"Live: Whisper call abandoned ({why}); it is at:\n{stack}")


def drop_backlog(pending: list[tuple[int, str]], keep: int, skips: "SkipNotes", before_remove=None):
    """(waiting, last dropped index or None): deletes the files of the chunks
    split_backlog drops and counts them. before_remove(idx, path) sees each
    dropped file before it goes."""
    skipped, waiting = split_backlog(pending, keep)
    for stale_idx, stale_path in skipped:
        if before_remove is not None:
            before_remove(stale_idx, stale_path)
        try:
            os.remove(stale_path)
        except OSError:
            pass
    if skipped:
        skips.catch_up(len(skipped))
    return waiting, (skipped[-1][0] if skipped else None)


def speed_text(took, audio) -> str:
    """Whisper's speed on the last chunk, or "" before there is one."""
    if took is None or audio <= 0:
        return ""
    # Processing time over audio time reads as "0.06x" and sounds slow; say how much faster.
    ratio = took / audio
    if ratio > 1:
        speed = f"{ratio:.1f}x slower than real time"
    else:
        speed = f"about {1 / max(ratio, 0.01):.0f}x faster than real time"
    return f"{audio:.0f} s of audio in {took:.1f} s ({speed})"


def model_cached() -> bool:
    """Whether a Whisper model is already cached, so a chunk's time holds no load."""
    return bool(whisper_models._whisper_model_cache)


def chunk_age(path: str) -> float:
    """Seconds since the chunk file was finished, i.e. how long it waited."""
    try:
        return max(0.0, time.time() - os.path.getmtime(path))
    except OSError:
        return 0.0


def split_backlog(pending: list[tuple[int, str]], keep: int):
    """(skipped, kept): chunks beyond the newest `keep` are never transcribed, so
    a slow stretch costs the oldest audio instead of delay that only grows."""
    if keep < 1 or len(pending) <= keep:
        return [], list(pending)
    return list(pending[:-keep]), list(pending[-keep:])


def warm_up(whisper_size: str, use_gpu: bool, progress_cb=None) -> None:
    """Loads the model and decodes a couple of seconds of low-level noise,
    before the first chunk is captured: the load and CUDA/cuBLAS initialisation
    take seconds that would otherwise put chunk 1 behind the live edge. Calls
    the model directly with the VAD filter off: with it on, digital silence
    produces no speech, so the encoder never runs and nothing is initialised."""
    import numpy
    model = whisper_models.load_whisper_model(whisper_size, use_gpu=use_gpu)
    # Ends the load stage: a load given up on stops here instead of decoding.
    if progress_cb:
        progress_cb(0.0)
    noise = numpy.random.default_rng(0).standard_normal(16000 * WARM_UP_SECONDS)
    audio = (noise * WARM_UP_NOISE_LEVEL).astype("float32")
    segments, _info = model.transcribe(audio, language="en", vad_filter=False, beam_size=1,
                                       condition_on_previous_text=False)
    for _segment in segments:
        if progress_cb:
            progress_cb(0.0)


# A chunk that takes more than this many times its own audio is called out in
# the status, so the owner sees a stall without opening the log.
SLOW_CHUNK_FACTOR = 3.0


class SkipNotes:
    """Counts skipped chunks per reason into one note each. The status keeps only
    a few notes, so one line per skipped chunk would push the earlier ones out
    exactly while skipping is happening. `note(text, key)` replaces the note
    with the same key and moves it to the newest position."""

    def __init__(self, note, segment_seconds: float):
        self._note = note
        self._seconds = segment_seconds
        self._counts = {"catch_up": 0, "timeout": 0, "busy": 0}

    def _count(self, reason: str, chunks: int) -> int:
        self._counts[reason] += chunks
        return self._counts[reason]

    def _chunks_text(self, total: int) -> str:
        return f"{total} chunks (~{total * self._seconds:.0f} s)"

    def catch_up(self, chunks: int) -> None:
        total = self._count("catch_up", chunks)
        self._note(f"Skipped {self._chunks_text(total)} to catch up.", "skip-catch-up")

    def timed_out(self, idx: int, limit: float) -> None:
        total = self._count("timeout", 1)
        if total == 1:
            text = f"Skipped chunk {idx} (Whisper did not finish in {limit:.0f} s)."
        else:
            text = (f"Skipped {total} chunks (Whisper did not finish in {limit:.0f} s; "
                    f"latest: chunk {idx}).")
        self._note(text, "skip-timeout")

    def busy(self, idx: int, busy_label: str) -> None:
        total = self._count("busy", 1)
        what = f"chunk {idx}" if total == 1 else self._chunks_text(total)
        self._note(f"Skipped {what}: Whisper is still busy with {busy_label}.", "skip-busy")


class ChunkTiming:
    """Where one chunk's time went: waiting for its turn, Whisper (which holds
    the model load on a cold start), then translation."""

    def __init__(self, path: str, audio_seconds: float, use_gpu: bool = False):
        self.audio = audio_seconds
        self.use_gpu = use_gpu
        self.cold = not model_cached()
        self.queued = chunk_age(path)
        self.whisper = 0.0
        self._whisper_done = None

    def whisper_done(self, took: float) -> None:
        self.whisper, self._whisper_done = took, time.monotonic()

    def report(self, idx: int, note, cues=None, queue_wait: float = 0.0, queue_depth: int = 0) -> float:
        """The chunk's total seconds; queue_wait is time spent waiting for the
        translation worker, kept out of the translate figure."""
        translate = time.monotonic() - (self._whisper_done or time.monotonic()) - queue_wait
        return log_chunk(idx, self.audio, self.queued, self.whisper, max(0.0, translate), self.cold,
                         note, self.use_gpu, cues=cues, queue_wait=queue_wait, queue_depth=queue_depth)


# The first load after a restart reads gigabytes from a cold disk (80 s for Breeze, 23 s warm);
# reading the files ahead leaves them in the OS cache without holding any GPU memory.
PREFETCH_EVERY_SECONDS = 1800
_prefetched: dict = {}
_prefetch_lock = threading.Lock()


def prefetch_model_files(model_size: str, busy=lambda: False) -> bool:
    """Starts reading a downloaded model's files in the background, at most once per
    PREFETCH_EVERY_SECONDS; False when nothing was started. `busy` skips it while a session
    is capturing, so the read never competes with a live decode for the disk."""
    folder = whisper_models.model_snapshot_folder(model_size)
    if folder is None or busy():
        return False
    with _prefetch_lock:
        now = time.monotonic()
        if now - _prefetched.get(model_size, -PREFETCH_EVERY_SECONDS) < PREFETCH_EVERY_SECONDS:
            return False
        _prefetched[model_size] = now

    def read():
        try:
            for root, _dirs, names in os.walk(folder):
                for name in names:
                    with open(os.path.join(root, name), "rb") as f:
                        while f.read(8 << 20):
                            pass
        except OSError as exc:
            _log("info", f"Live: could not read {model_size} ahead of time: {type(exc).__name__}")
    threading.Thread(target=read, daemon=True, name="live-model-prefetch").start()
    return True


def warm_start(runner: "WhisperRunner", whisper_size: str, use_gpu: bool, give_up=None) -> float:
    """Seconds the model took to be ready; the load runs under the runner, so
    Stop, give_up() and the time limit apply and no other Whisper call starts beside it."""
    started = time.monotonic()
    runner.run(lambda progress_cb: warm_up(whisper_size, use_gpu, progress_cb),
               WARM_UP_TIMEOUT, "the model load", give_up=give_up, loads_first=True)
    return time.monotonic() - started


def log_chunk(idx: int, audio: float, queued: float, whisper: float, translate: float,
              cold: bool, note, use_gpu: bool = False, cues=None, queue_wait: float = 0.0,
              queue_depth: int = 0) -> float:
    """One app-log line per chunk with where the time went, plus nvidia-smi's
    free/total VRAM when it can be read (numbers only: nothing to redact beyond
    what redact_secrets would pass anyway). A chunk far slower than its audio
    also gets a one-line status note."""
    total = queued + whisper + queue_wait + translate
    slow = audio > 0 and total > SLOW_CHUNK_FACTOR * audio
    gpu = ""
    # nvidia-smi is a subprocess on the job thread: only worth it for a GPU run
    # whose chunk was slow, when the VRAM reading explains why.
    if use_gpu and slow:
        try:
            import diagnostics_torch
            load = diagnostics_torch.external_gpu_load()
            if load:
                gpu = f", GPU free {load['memory_free_mb']:.0f} of {load['memory_total_mb']:.0f} MB"
        except Exception:
            pass
    line = (f"chunk {idx}: {audio:.1f} s of audio; waited {queued:.1f} s, Whisper {whisper:.1f} s"
            f"{' (model was not loaded yet)' if cold else ''}, translate {translate:.1f} s"
            + (f"; {cues} cues, translate queue wait {queue_wait:.1f} s, depth {queue_depth}"
               if cues is not None else "") + gpu)
    try:
        from engine_backends.shared import redact_secrets
        _log("info", "Live " + redact_secrets(line))
    except Exception:
        pass
    if slow:
        note(f"Chunk {idx} took {total:.0f} s for {audio:.0f} s of audio: waited {queued:.1f} s, "
             f"Whisper {whisper:.1f} s, translate {translate:.1f} s"
             f"{f' after {queue_wait:.1f} s in the queue' if queue_wait else ''}{gpu}.", "slow-chunk")
    return total
