"""ocr_worker.py -- the helper process RapidOCR reads text in, on the GPU when there is room.

Reading ran inside the server before: on the V100 PC a Quick read held the app at
about 460% CPU, a health check took 3 s and a long Review page would not load. In
its own process the reader can't take the server's GIL or cores, it runs at a
lower priority, and a crash in a native library ends only the helper.

Two helpers: one reads on the CPU, the other loads the GPU engine and reads once it is
ready, so neither start-up holds the other up. The parent decides which reads where.
The GPU path uses the app's own PyTorch (see ocr.RAPIDOCR_TORCH_MEDIUM_*). It gives
way like the balloon detector and LaMa do: only while Settings allows the GPU, the card has room and the GPU guard
isn't holding jobs; an out-of-memory read is redone on the CPU, and any other GPU
fault keeps the CPU for the rest of the process. A helper exits after
IDLE_EXIT_SECONDS without a read (the GPU one sooner, GPU_IDLE_EXIT_SECONDS), and
ocr.release_models() stops both, so the GPU memory also goes back whenever this
process frees its models (the GPU guard finding the card short, a Whisper run in
this process). Turning GPU use off, or the guard holding jobs, stops the GPU one.

read_many() hands the GPU helper several pictures in one request, which it reads with GPU_ENGINES
engines on as many threads (an engine reads one picture at a time). One request at a time still
goes down the pipe, so a page read waits for the batch in hand at most, and the lock, timeout,
engine-swap and fallback rules are those of a single read.
"""

import contextlib
import multiprocessing
import os
import sys
import threading
import time
from types import SimpleNamespace

from lib import device_use

def _log(text: str, warning: bool = False) -> None:
    """To the app's log file (applog); a log that can't be written never stops a read."""
    try:
        import applog
        logger = applog.get_logger()
        (logger.warning if warning else logger.info)(text)
    except Exception:
        pass

# Only the medium pair has PyTorch weights here; balloons and pages use it. Korean has none, and
# swapping in the PyTorch detector changed which lines were found (watermarks, stray fragments),
# so it keeps its own ONNX models and uses the GPU only through onnxruntime-gpu (_ort_gpu_installed).
GPU_KEYS = frozenset({"medium", "ko"})
# The helper held 2.25 GB on the V100 while reading Chinese pages (two models, CUDA's own
# share, a page's working memory); a little over that so it only goes on a card with room.
GPU_NEED_MB = 2500
# Engines that read a batch side by side. On the V100, 291 caption strips took 39.3 s with one,
# 22.4 s with two and 18.5 s with four; the last two add little for twice the extra memory.
GPU_ENGINES = 2
# What each engine after the first is assumed to take: the CUDA context is shared, so it is the
# two models' weights and a caption strip's working memory. Not measured.
GPU_EXTRA_ENGINE_MB = 750
# A picture with more pixels than this (a picture subtitle track's whole frame) needs working
# memory like a page's, which GPU_EXTRA_ENGINE_MB leaves no room for: its batch uses one engine.
GPU_STRIP_MAX_PIXELS = 1_000_000
# A batch is this many pictures an engine: enough that the threads are rarely idle at its end,
# few enough that a page read, Cancel or a stop waits about a second (longer for the first
# batch, which builds the extra engine).
READ_AHEAD_PER_ENGINE = 4
# The helper drops its extra engines this long after the last batch, so pages read afterwards
# don't keep their memory held.
EXTRA_ENGINE_IDLE_SECONDS = 60
# After two engines ran out of room or failed, batches use one for this long: longer than
# GPU_OFF_SECONDS, so the GPU is not retried with the set-up that just failed.
ONE_ENGINE_SECONDS = 3600
# read_many's mark for the picture the GPU failed on.
FAULTED = object()
# What a starting GPU job is assumed to need beside the helper (the V100 run measured a large
# transcription at about 8.4 GB peak); no job states its size before it loads, so this is a rough floor.
GPU_JOB_ROOM_MB = 9216
# A card without room is asked again at most this often: each nvidia-smi
# reading can take seconds, and a Quick read makes several reads a page.
GPU_RECHECK_SECONDS = 60
IDLE_EXIT_SECONDS = 600
# The GPU helper gives its memory back sooner than the CPU one. Loading again takes about 11 s
# on the V100, during which reads go to the CPU helper; waiting longer keeps the next page
# after a reading pause fast. A GPU job starting ends it only when the card would run short
# (stop_gpu_unless_room), so the longer wait never holds the card against that job.
GPU_IDLE_EXIT_SECONDS = 300
# The first CPU read also loads its models.
READ_TIMEOUT_SECONDS = 300
_PARENT_CHECK_SECONDS = 5

class _Helper:
    """One helper process: the CPU one reads with onnxruntime, the GPU one with torch."""

    def __init__(self, device: str):
        self.device = device
        self.lock = threading.Lock()
        self.child: tuple | None = None
        # GPU only: the engine was asked to load and has (ready) or hasn't answered yet.
        self.loading = False
        self.ready = False
        self.load_started = 0.0
        self.slow_logged = False
        self.key = ""
        # GPU only: (child, engines it holds, when its last batch ended), so a restarted helper,
        # or one that has since dropped the extra engines, counts from one again.
        self.built: tuple = (None, 1, 0.0)

    def alive(self) -> bool:
        return self.child is not None and self.child[0].is_alive()


_cpu = _Helper("cpu")
_gpu = _Helper("gpu")
_gpu_off_reason = None
_gpu_off_at = 0.0
# Korean's own off state: its onnxruntime-gpu engine can fail (no CUDA provider, a missing
# PyTorch) without the PyTorch engine Chinese and Japanese use being at fault.
_ko_off_reason = None
_ko_off_at = 0.0
# A GPU fault turns the GPU reader off, but for this long only: one fault (a card that was
# briefly full) otherwise left every later read on the CPU until the app restarted.
GPU_OFF_SECONDS = 300
GPU_SLOW_LOAD_SECONDS = 90
GPU_READ_WAIT_SECONDS = 20
# Per key: Korean's engine and weights differ from medium's, so one key's failed check or
# download must not keep the other's reads off the GPU.
_gpu_checked_at: dict = {}
# Batches use one engine until then: the card had no room for more, or failed while two read.
_one_engine_until = 0.0
# Free GPU memory when the helper was last let onto the card, before it took any.
_admitted_free_mb = None
_params_cache: dict = {}
# Tests read in this process with a fake RapidOCR (tests/conftest.py).
inline = False


# A burst of reads (a chapter) ends after this long without one; its counts are then logged,
# so a slow chapter has numbers behind it (GPU against CPU reads, seconds per read).
READ_BURST_GAP_SECONDS = 60
_burst_lock = threading.Lock()
_burst = {"gpu": 0, "cpu": 0, "seconds": [], "last": 0.0, "gpu_loads": 0}


def _note_read(on_gpu_helper: bool, seconds: float) -> None:
    now = time.monotonic()
    with _burst_lock:
        if _burst["last"] and now - _burst["last"] > READ_BURST_GAP_SECONDS:
            _flush_burst_locked()
        _burst["gpu" if on_gpu_helper else "cpu"] += 1
        if len(_burst["seconds"]) < 2000:
            _burst["seconds"].append(seconds)
        _burst["last"] = now


def _flush_burst_locked() -> None:
    reads = sorted(_burst["seconds"])
    if reads:
        _log(f"Text reader stats: {_burst['gpu']} reads on the GPU, {_burst['cpu']} on the CPU, "
             f"{_burst['gpu_loads']} GPU loads, seconds per read median {reads[len(reads) // 2]:.1f}, "
             f"max {reads[-1]:.1f}")
    _burst.update(gpu=0, cpu=0, seconds=[], gpu_loads=0)


def flush_read_stats() -> None:
    with _burst_lock:
        _flush_burst_locked()


def on_gpu() -> bool:
    return _gpu.ready and _gpu.alive()


_cpu_only = threading.local()


@contextlib.contextmanager
def cpu_only():
    """Reads made inside go to the CPU helper and leave the GPU helper alone. The GPU helper
    holds one model set, so an occasional read for another set would end it and load it again
    (seconds each time) for what the CPU answers from an engine that stays loaded."""
    before = getattr(_cpu_only, "on", False)
    _cpu_only.on = True
    try:
        yield
    finally:
        _cpu_only.on = before


def read(key: str, source, allow_download: bool = True):
    """One RapidOCR pass (image path or BGR array) as an object with txts, scores and boxes.

    The GPU engine loads in its own helper while reads go to the CPU one: loaded in the
    same process, torch's import held the CPU reads up (V100: a 63 s first page)."""
    reply = None
    started = time.monotonic()
    # A job's own process keeps every engine it loaded, so there is no swap to avoid there.
    skip_gpu = getattr(_cpu_only, "on", False) and not (inline or multiprocessing.current_process().daemon)
    if (not skip_gpu and _gpu_allowed(key)
            and (allow_download or _gpu_weights_on_disk(key)) and _gpu_ready_or_nearly(key)):
        reply = _ask(_gpu, ("read", f"{key}:gpu", None, source))
        _handle_gpu_fault(reply, key)
        if reply[0] not in ("ok", "error"):
            reply = None
    gpu_read = reply is not None
    if reply is None:
        reply = _ask(_cpu, ("read", f"{key}:cpu", _params(key), source))
        device_use.note(f"text reader ({key})", "CPU")
    else:
        device_use.note(f"text reader ({key})", "GPU")
    _note_read(gpu_read, time.monotonic() - started)
    if reply[0] == "error":
        raise RuntimeError(reply[1])
    return _result(reply)


def _result(reply):
    _, txts, scores, boxes = reply
    return SimpleNamespace(txts=txts, scores=scores, boxes=boxes)


def _handle_gpu_fault(reply: tuple, key: str) -> None:
    if reply[0] == "gpu_failed":
        _gpu_off(reply[1], key)
        _stop_helper(_gpu)
    elif reply[0] == "gpu_later":
        _gpu_retry_later(key)
    elif reply[0] == "gpu_timeout":
        _gpu_off("a GPU read took too long", key)
        _stop_helper(_gpu)


def read_ahead_size() -> int:
    """How many pictures are worth handing to read_many at once; 0 when reads can't be batched
    (a job's own process reads with its own engine, one at a time)."""
    if inline or multiprocessing.current_process().daemon or GPU_ENGINES < 2:
        return 0
    return GPU_ENGINES * READ_AHEAD_PER_ENGINE


def read_many(key: str, sources: list) -> list:
    """The GPU's reads of several BGR arrays, in their order, each as read() returns it. None
    where no read was tried, to be read as if never handed over. FAULTED for the first picture
    the GPU failed on, to be redone with the same models, as a single read is."""
    unread: list = [None] * len(sources)
    if not (sources and read_ahead_size() and _gpu_allowed(key) and _gpu_ready(key)):
        return unread
    engines = _batch_engines(sources)
    started = time.monotonic()
    reply = _ask(_gpu, ("read_many", f"{key}:gpu", sources, engines))
    if reply[0] != "many":
        _handle_gpu_fault(reply, key)
        # "gpu_lost" alone is a helper another read swapped or stopped, not a fault.
        if engines > 1 and reply != ("gpu_lost",):
            _use_one_engine("the GPU helper failed while two engines read")
        return [FAULTED] + unread[1:]
    _, replies, used, why = reply
    fault = next((r for kind in ("gpu_failed", "gpu_later") for r in replies if r[0] == kind), None)
    if used < engines:
        _use_one_engine(f"a second engine did not load ({why})")
    elif engines > 1 and fault is not None:
        _use_one_engine("the GPU ran out or failed while two engines read")
    if fault is not None:
        _handle_gpu_fault(fault, key)
    done: list = [_result(r) if r[0] == "ok" else None for r in replies]
    each = (time.monotonic() - started) / len(sources)
    for _ in filter(None, done):
        device_use.note(f"text reader ({key})", "GPU")
        _note_read(True, each)
    if fault is not None:
        done[next(i for i, r in enumerate(replies) if r[0] != "ok")] = FAULTED
    return done


def _use_one_engine(reason: str, seconds: float = ONE_ENGINE_SECONDS) -> None:
    global _one_engine_until
    _log(f"Text reader: batches use one engine for the next {int(seconds // 60)} minutes: {reason}", warning=True)
    _one_engine_until = time.monotonic() + seconds


def _batch_engines(sources: list) -> int:
    """How many engines this batch may use: GPU_ENGINES when the helper already holds them or
    the card has room for the rest, else one."""
    if time.monotonic() < _one_engine_until or any(
            height * width > GPU_STRIP_MAX_PIXELS
            for height, width in (getattr(source, "shape", (0, 0))[:2] for source in sources)):
        return 1
    child, built, ended = _gpu.built
    # A little before the helper's own timer, so it never builds one that was not checked for.
    if child is not _gpu.child or time.monotonic() - ended > EXTRA_ENGINE_IDLE_SECONDS - 10:
        built = 1
    if built >= GPU_ENGINES:
        return GPU_ENGINES
    extra = (GPU_ENGINES - built) * GPU_EXTRA_ENGINE_MB
    try:
        import vram
        free = vram.free_vram_mb()
        if free is not None and _admitted_free_mb is not None:
            # The first engine grows towards GPU_NEED_MB only when it reads a page, so what is
            # free now still counts memory it will want: the card must have had room for both.
            # Both checks honour Settings > Keep free memory for the GPU.
            vram.check_fits("RapidOCR text reader", required_mb=GPU_NEED_MB + extra, free_mb=_admitted_free_mb)
            vram.check_fits("RapidOCR text reader", required_mb=extra, free_mb=free)
            return GPU_ENGINES
    except Exception:
        pass
    _use_one_engine("not enough free GPU memory for a second", GPU_RECHECK_SECONDS)
    return 1


def start_gpu_load(key: str = "medium", wait: float = 0.0) -> bool:
    """Starts the GPU engine's load now, so a first read does not fall back to the CPU while it
    loads, and waits up to `wait` seconds for it. True once it is ready; False when the GPU
    is not allowed (the reads stay on the CPU) or is still loading."""
    if not (_gpu_allowed(key) and _gpu_weights_on_disk(key)):
        return False
    deadline = time.monotonic() + wait
    while True:
        if _gpu_ready(key):
            return True
        if time.monotonic() >= deadline or not _gpu.alive():
            return False
        time.sleep(0.2)


def stop() -> None:
    """Ends the helpers and frees what they hold; the next read starts them again."""
    flush_read_stats()
    _stop_helper(_gpu)
    _stop_helper(_cpu)
    _params_cache.clear()
    with _inline_lock():
        _inline_engines().clear()


def stop_gpu_unless_room(room_mb: float = GPU_JOB_ROOM_MB) -> bool:
    """For a GPU job that is starting: ends the GPU helper only when the card, with the helper
    still on it, has less than room_mb free (or cannot be read), so the job can start beside
    it otherwise. True when it ended the helper. The CPU one keeps reading either way."""
    if not _gpu.alive():
        return False
    import vram
    free = vram.free_vram_mb()
    if free is not None and free >= room_mb:
        return False
    _log(f"Text reader: freeing the GPU engine for a starting job ({'unreadable' if free is None else f'{free:.0f} MB'} "
         f"free, {room_mb:.0f} MB wanted)")
    flush_read_stats()
    _stop_helper(_gpu)
    return True


def _stop_helper(helper: _Helper) -> None:
    with helper.lock:
        child, helper.child = helper.child, None
        helper.loading = helper.ready = False
    if child is not None:
        _end(child)


def _params(key: str) -> dict:
    # Building them checks the model files on disk; once per process is enough.
    if key not in _params_cache:
        from image_ocr import ocr
        _params_cache[key] = ocr._rapidocr_params(key)
    return _params_cache[key]


def _gpu_off(reason: str, key: str = "medium") -> None:
    global _gpu_off_reason, _gpu_off_at, _ko_off_reason, _ko_off_at
    current = _ko_off_reason if key == "ko" else _gpu_off_reason
    if current is None:
        _log(f"Text reader: using the CPU for the next {GPU_OFF_SECONDS // 60} minutes: {reason}",
             warning=True)
    if key == "ko":
        _ko_off_reason, _ko_off_at = reason, time.monotonic()
    else:
        _gpu_off_reason, _gpu_off_at = reason, time.monotonic()


def _gpu_retry_later(key: str) -> None:
    _stop_helper(_gpu)
    _gpu_checked_at[key] = time.monotonic()


def _gpu_weights_on_disk(key: str = "medium") -> bool:
    import os
    from image_ocr import ocr
    if key == "ko":
        return os.path.isfile(ocr.rapidocr_model_path(ocr.RAPIDOCR_KOREAN_MODEL))
    return all(os.path.isfile(ocr.rapidocr_model_path(spec)) for spec in (
        ocr.RAPIDOCR_TORCH_MEDIUM_DET_MODEL, ocr.RAPIDOCR_TORCH_MEDIUM_REC_MODEL, ocr.RAPIDOCR_MEDIUM_DICT))


def _ort_gpu_installed() -> bool:
    """Whether onnxruntime-gpu (not the CPU build) is installed, from its metadata: importing
    onnxruntime here would load it into the app server."""
    import diagnostics
    return diagnostics.get_installed_version("onnxruntime-gpu") is not None


def _gpu_ready_or_nearly(key: str) -> bool:
    """_gpu_ready, but a load that was already under way before this read is waited for (up to
    GPU_READ_WAIT_SECONDS after it started): the GPU reads a page in about a second where
    the CPU takes ten, so a few seconds of waiting pays for itself. A load this read starts is
    not waited for, so a lone read is never held up."""
    under_way = _gpu.loading and _gpu.alive() and _gpu.key == key
    if _gpu_ready(key):
        return True
    if not under_way:
        return False
    deadline = _gpu.load_started + GPU_READ_WAIT_SECONDS
    while _gpu.loading and _gpu.alive() and time.monotonic() < deadline:
        time.sleep(0.2)
        if _gpu_ready(key):
            return True
    return False


_STOPPED_LOADING = ("gpu_failed", "the GPU helper stopped while loading")


def _load_lost(helper: _Helper) -> tuple | None:
    """Why a load ended with its helper gone, or None. Without it a helper that crashes while loading
    would be started again by every read. One that loaded and then left for being idle lost nothing."""
    if not helper.loading or helper.child is None or helper.alive():
        return None
    conn = helper.child[1]
    try:
        last = conn.recv() if conn.poll(0) else _STOPPED_LOADING
    except (EOFError, OSError):
        last = _STOPPED_LOADING
    return None if last[0] == "ready" else last


def _gpu_ready(key: str) -> bool:
    """True once the GPU helper has its engine; otherwise starts or checks on its load without
    waiting, so the caller reads on the CPU meanwhile."""
    if inline or multiprocessing.current_process().daemon:
        return True
    with _gpu.lock:
        if _gpu.key != key and _gpu.child is not None:
            # An engine is built for one model set; a read for another needs its own load.
            _end(_gpu.child)
            _gpu.child, _gpu.loading, _gpu.ready = None, False, False
        if _gpu.ready and _gpu.alive():
            return True
        lost = _load_lost(_gpu)
        if lost is None and not (_gpu.loading and _gpu.alive()):
            if _gpu.child is not None:
                _end(_gpu.child)
            child = _start()
            _gpu.child, _gpu.ready, _gpu.load_started = child, False, time.monotonic()
            _gpu.key = key
            _gpu.slow_logged = False
            child[1].send(("load", f"{key}:gpu", key, GPU_IDLE_EXIT_SECONDS))
            _gpu.loading = True
            with _burst_lock:
                _burst["gpu_loads"] += 1
            _log("Text reader: loading the GPU engine; reads use the CPU until it is ready")
            return False
        assert _gpu.child is not None
        conn = _gpu.child[1]
        try:
            if lost is None and not conn.poll(0):
                if time.monotonic() - _gpu.load_started > GPU_SLOW_LOAD_SECONDS and not _gpu.slow_logged:
                    _gpu.slow_logged = True
                    _log(f"Text reader: the GPU engine is still loading after {GPU_SLOW_LOAD_SECONDS} s "
                         "(a busy CPU slows it); reads stay on the CPU", warning=True)
                return False
            reply = lost or conn.recv()
        except (EOFError, OSError):
            reply = _STOPPED_LOADING
        _gpu.loading = False
        if reply[0] == "ready":
            _gpu.ready = True
            _log(f"Text reader: GPU engine ready {time.monotonic() - _gpu.load_started:.1f} s "
                 "after its load started")
            _gpu.load_started = 0.0
            return True
    if reply[0] == "gpu_later":
        _gpu_skipped("the GPU engine found no room while loading")
        _gpu_retry_later(key)
    else:
        _gpu_off(reply[1] if len(reply) > 1 else "the GPU engine did not load", key)
        _stop_helper(_gpu)
    return False


_last_gpu_skip = None


def _gpu_skipped(reason: str) -> bool:
    """False, after logging why reads stay on the CPU the first time that reason is seen: a
    run on the CPU is ten times slower and was otherwise silent."""
    global _last_gpu_skip
    if reason != _last_gpu_skip:
        _last_gpu_skip = reason
        _log(f"Text reader: not using the GPU: {reason}", warning=True)
    return False


def _gpu_allowed(key: str) -> bool:
    global _gpu_off_reason, _ko_off_reason
    if _gpu_off_reason is not None and time.monotonic() - _gpu_off_at >= GPU_OFF_SECONDS:
        _gpu_off_reason = None
        _log("Text reader: trying the GPU again")
    if _ko_off_reason is not None and time.monotonic() - _ko_off_at >= GPU_OFF_SECONDS:
        _ko_off_reason = None
        _log("Text reader: trying the Korean GPU engine again")
    if key not in GPU_KEYS or (_ko_off_reason if key == "ko" else _gpu_off_reason) is not None:
        return False
    if key == "ko" and not _ort_gpu_installed():
        return False
    try:
        import stored_settings
        from jobs import gpu_guard
        refused = not stored_settings.read("use_gpu") or gpu_guard.hold_reason() is not None
    except Exception:
        refused = True
    if refused:
        if _gpu.alive():
            _stop_helper(_gpu)     # Settings or the guard turned it off: give the memory back now
        return _gpu_skipped("turned off in Settings or held by the GPU guard")
    # Its load or reads already passed the check below (a job's own process keeps its
    # engine in this process instead, where the check would count its own memory).
    if (_gpu.alive() and _gpu.key == key) or ((inline or multiprocessing.current_process().daemon)
                        and f"{key}:gpu" in _inline_engines()):
        return True
    now = time.monotonic()
    checked = _gpu_checked_at.get(key)
    if checked is not None and now - checked < GPU_RECHECK_SECONDS:
        return False
    _gpu_checked_at[key] = now
    try:
        import vram
        free = vram.free_vram_mb()
        if free is None:
            return _gpu_skipped("the free GPU memory could not be read (no NVIDIA card, or "
                                "nvidia-smi did not answer)")
        # Also honours Settings > Keep free memory for the GPU.
        try:
            vram.check_fits("RapidOCR text reader", required_mb=GPU_NEED_MB, free_mb=free)
        except Exception:
            # An idle warm transcription worker holds the card for a job that may never
            # come; a page being read is waiting now, so the worker goes and the card is read again.
            from jobs import warm_worker
            if not warm_worker.has_idle():
                raise
            warm_worker.retire_idle("a page is being read")
            free = vram.free_vram_mb()
            if free is None:
                raise
            vram.check_fits("RapidOCR text reader", required_mb=GPU_NEED_MB, free_mb=free)
    except Exception as exc:
        return _gpu_skipped(f"not enough free GPU memory ({type(exc).__name__}: {exc})")
    _gpu_checked_at.pop(key, None)
    global _last_gpu_skip, _admitted_free_mb
    _admitted_free_mb = free
    _last_gpu_skip = None
    return True


def _ask(helper: _Helper, message) -> tuple:
    """Sends one request to `helper` and waits for its reply, starting it when needed. A helper
    that went away (its idle exit, or a crash) is started again once; the GPU one is not,
    since its engine would have to load again (the caller then reads on the CPU)."""
    # A job already running in its own process (a daemon, which may not start one) reads there.
    if inline or multiprocessing.current_process().daemon:
        with _inline_lock():
            return _serve(_inline_engines(), *message[1:])
    with helper.lock:
        # Checked again under the lock the request is sent under: since the caller found the GPU
        # engine ready, a read for another key may have swapped it and queued that key's load,
        # whose reply this read would otherwise take as its own.
        if helper.device == "gpu" and not (helper.ready and message[1] == f"{helper.key}:gpu"):
            return ("gpu_lost",)
        for attempt in (1, 2):
            if not helper.alive():
                if helper.device == "gpu":
                    if helper.child is not None:
                        _end(helper.child)
                    helper.child, helper.ready, helper.loading = None, False, False
                    return ("gpu_lost", "stopped")
                if helper.child is not None:
                    _end(helper.child)
                helper.child = _start()
                helper.load_started = time.monotonic()
            child = helper.child
            assert child is not None
            process, conn = child
            try:
                conn.send(message)
                if not _answered(process, conn):
                    helper.child = None
                    helper.ready = False
                    _end((process, conn))
                    if helper.device == "gpu":
                        return ("gpu_timeout",)
                    return ("error", "Reading the text took too long and was stopped.")
                reply = conn.recv()
                if reply[0] == "many":  # recorded under the lock, against the child that answered
                    held = helper.built[1] if helper.built[0] is child else 1
                    helper.built = (child, max(held, reply[2]), time.monotonic())
                if helper.load_started:
                    _log(f"Text reader: first {helper.device} read answered "
                         f"{time.monotonic() - helper.load_started:.1f} s after its helper started")
                    helper.load_started = 0.0
                return reply
            except (EOFError, OSError):
                helper.child = None
                helper.ready = False
                _end((process, conn))
                if attempt == 2 or helper.device == "gpu":
                    break
    if helper.device == "cpu":
        return ("error", "The text reader stopped unexpectedly.")
    return ("gpu_lost", "stopped")


def _answered(process, conn) -> bool:
    """Whether `conn` has a reply, waiting up to READ_TIMEOUT_SECONDS. A helper that died
    without closing its end (a crash while it started, or a spawned copy that failed to import)
    is noticed within a second instead of after the whole timeout, and counts as an EOF."""
    deadline = time.monotonic() + READ_TIMEOUT_SECONDS
    while True:
        if conn.poll(min(1, max(0, deadline - time.monotonic()))):
            return True
        if not process.is_alive():
            if conn.poll(0):
                return True
            raise EOFError("the text reader helper stopped")
        if time.monotonic() >= deadline:
            break
    return False


def _start():
    started = time.monotonic()
    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe()
    threads = max(1, (os.cpu_count() or 2) // 2)
    process = ctx.Process(target=_child_main, args=(child_conn, threads),
                          name="baihe-ocr-worker", daemon=True)
    process.start()
    child_conn.close()
    _log(f"Text reader: helper process started in {time.monotonic() - started:.1f} s")
    return process, parent_conn


def _end(child) -> None:
    process, conn = child
    try:
        conn.send(("stop",))
    except Exception:
        pass
    process.join(5)
    if process.is_alive():
        process.kill()
        process.join(5)
    try:
        conn.close()
    except Exception:
        pass


def _inline_lock():
    # The shared in-process OCR models' lock, as these reads took before the helper existed.
    from image_ocr import ocr
    return ocr._MODEL_LOCK


def _inline_engines() -> dict:
    from image_ocr import ocr
    engines = getattr(ocr, "_rapidocr_instances", None)
    if engines is None:
        engines = {}
        setattr(ocr, "_rapidocr_instances", engines)
    return engines


def _child_main(conn, threads: int) -> None:
    try:
        _child_loop(conn, threads)
    finally:
        import applog
        applog.drop_empty_crash_dump()


def _child_loop(conn, threads: int) -> None:
    # Before numpy, cv2 or torch load, since they read these once.
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ[name] = str(threads)
    _lower_priority()
    import applog
    applog.enable_crash_dump("ocr-reader")
    parent = multiprocessing.parent_process()
    engines: dict = {}
    idle_exit = IDLE_EXIT_SECONDS
    last = last_batch = time.monotonic()
    while True:
        if time.monotonic() - last_batch > EXTRA_ENGINE_IDLE_SECONDS:
            _drop_extra_engines(engines)
        if conn.poll(_PARENT_CHECK_SECONDS):
            try:
                message = conn.recv()
            except EOFError:
                return
            if message[0] == "stop":
                return
            if message[0] == "load":
                idle_exit = message[3]
                conn.send(_load_gpu_engine(engines, message[1], message[2], threads))
            elif message[0] == "read_many":
                conn.send(_serve_many(engines, *message[1:], threads=threads))
                last_batch = time.monotonic()
            else:
                conn.send(_serve(engines, *message[1:]))
            last = time.monotonic()
        elif parent is not None and not parent.is_alive():
            return
        elif time.monotonic() - last > idle_exit:
            return


def _serve(engines: dict, engine_id: str, params, source) -> tuple:
    """One read with the engine `engine_id`, built from `params` on first use (a GPU engine
    without params builds its own, as in tests and in a job's own process)."""
    on_gpu = engine_id.endswith(":gpu")
    try:
        if engine_id not in engines:
            if params is None:
                from image_ocr import ocr
                params = ocr._rapidocr_params(engine_id.split(":")[0], gpu=on_gpu)
            from rapidocr import RapidOCR
            engines[engine_id] = RapidOCR(params=params)
        result = engines[engine_id](source)
        return ("ok", result.txts, getattr(result, "scores", None), getattr(result, "boxes", None))
    except Exception as exc:
        if not on_gpu:
            from engine_backends.redaction import redact_secrets
            return ("error", redact_secrets(f"{type(exc).__name__}: {exc}"))
        return _gpu_fault(engines, engine_id, exc)


def _drop_extra_engines(engines: dict) -> None:
    extras = [engine_id for engine_id in engines if "#" in engine_id]
    for engine_id in extras:
        del engines[engine_id]
    torch = sys.modules.get("torch")
    if extras and torch is not None:
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass


def _serve_many(engines: dict, engine_id: str, sources: list, wanted: int, threads: int) -> tuple:
    """("many", one _serve reply per source in order, engines used, why fewer than wanted). Extra
    engines are built here, before any thread starts, and one that won't load leaves the batch to
    fewer."""
    key = engine_id.split(":")[0]
    ids = [engine_id]
    why = ""
    for n in range(1, wanted):
        extra = f"{key}#{n}:gpu"
        if extra not in engines:
            loaded = _load_gpu_engine(engines, extra, key, threads)
            if loaded[0] != "ready":
                why = loaded[1] if len(loaded) > 1 else "no room on the card"
                break
        ids.append(extra)
    replies: list = [("gpu_later",)] * len(sources)

    def work(slot: int) -> None:
        for i in range(slot, len(sources), len(ids)):
            replies[i] = _serve(engines, ids[slot], None, sources[i])
            if replies[i][0] != "ok":
                return  # the parent redoes the rest on the CPU

    others = [threading.Thread(target=work, args=(slot,), daemon=True) for slot in range(1, len(ids))]
    for thread in others:
        thread.start()
    work(0)
    for thread in others:
        thread.join()
    return ("many", replies, len(ids), why)


def _gpu_fault(engines: dict, engine_id: str, exc: Exception) -> tuple:
    """The reply for a GPU failure. A full card, or weights that could not be fetched this
    time, is tried again later (an OOM read keeps the engine); anything else drops it and
    keeps the CPU."""
    from image_ocr import ocr
    from engine_backends.redaction import redact_secrets
    torch = sys.modules.get("torch")
    oom = torch is not None and isinstance(exc, getattr(torch.cuda, "OutOfMemoryError", ()))
    if isinstance(exc, ocr.RapidOcrModelUnavailable):
        return ("gpu_later",)
    if not oom:
        engines.pop(engine_id, None)
    if torch is not None:
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass
    return ("gpu_later",) if oom else ("gpu_failed", redact_secrets(f"{type(exc).__name__}: {exc}"))


def _load_gpu_engine(engines: dict, engine_id: str, key: str, threads) -> tuple:
    """Builds the GPU engine and loads both models now (RapidOCR loads them on first use). The
    PyTorch weights are fetched here on first use, so that download never holds a read up."""
    try:
        import torch
        torch.set_num_threads(threads)
        from image_ocr import ocr
        params = ocr._rapidocr_params(key, gpu=True)
        from rapidocr import RapidOCR
        if key == "ko":
            # torch is imported above, which loads the CUDA 12 DLLs onnxruntime-gpu then finds;
            # a build without the provider would read on the CPU in a helper meant for the GPU.
            _add_torch_dll_directory(torch)
            import onnxruntime
            if "CUDAExecutionProvider" not in onnxruntime.get_available_providers():
                return ("gpu_failed", "onnxruntime has no CUDA provider")
        engine = RapidOCR(params=params)
        for name in ("_load_det_model", "_load_rec_model"):
            getattr(engine, name, lambda: None)()
        engines[engine_id] = engine
        return ("ready",)
    except Exception as exc:
        return _gpu_fault(engines, engine_id, exc)


def _add_torch_dll_directory(torch) -> None:
    """onnxruntime-gpu 1.19 has no preload_dlls(); on Windows it finds the CUDA 12 and cuDNN 9
    DLLs PyTorch ships only when torch's lib folder is on the DLL search path."""
    if hasattr(os, "add_dll_directory"):
        lib = os.path.join(os.path.dirname(torch.__file__), "lib")
        if os.path.isdir(lib):
            getattr(os, "add_dll_directory")(lib)  # Windows-only, so the checker can't see it on Linux


def _lower_priority() -> None:
    try:
        if os.name == "nt":
            import ctypes
            below_normal = 0x00004000
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),
                                                    below_normal)
        else:
            os.nice(5)
    except Exception:
        pass
