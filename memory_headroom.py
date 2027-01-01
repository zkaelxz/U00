"""Keep-free headroom for GPU memory (VRAM) and system RAM.

The owner shares one server with other programs (a media server doing
hardware transcoding, say). Settings > Keep free memory lets them reserve some
graphics memory and RAM; before a local model loads, `check` compares the
model's estimated need and the memory that is free right now with that
reserve and refuses the load, in plain words, when it would eat into it.
A refusal is early and clean: nothing has been allocated yet, so there is
no out-of-memory crash halfway through a job.

Every model load goes through the shared loaders, which call
`before_load` / `check`, so they behave alike. Everything is off at 0 (the
default) and reads nothing then. When memory can't be read (no GPU, no
nvidia-smi, an unsupported OS) the check is skipped rather than blocking:
a guess must never stop a job that would have worked.

Separately, `wait_for_free_ram` is a floor for long developer and benchmark
runs, which load model after model: it is on by default and set only by
environment variable.

Sizes in ESTIMATES_MB are approximations of weights plus a working margin,
not measurements; the error text says so. Cloud engines and a remote Ollama
use none of this machine's memory and are never checked.
"""

import math
import os
import sys
import time


MB = 1024 * 1024
KEEP_FREE_KEYS = {"vram": "keep_free_vram_gb", "ram": "keep_free_ram_gb"}
# Generous so a typo can't make a read fail; the write path also checks the
# machine's detected total.
MAX_KEEP_FREE_GB = 1024

# (VRAM MB when run on the GPU, RAM MB when run on the CPU).
_WHISPER_MB = {
    "tiny": (400, 300), "base": (500, 400), "small": (1100, 900), "medium": (2800, 2200),
    "large-v1": (4800, 3800), "large-v2": (4800, 3800), "large-v3": (4800, 3800),
    "large": (4800, 3800), "turbo": (2600, 2000), "large-v3-turbo": (2600, 2000),
    "distil-large-v3": (3200, 2500),
    # An estimate from the 3.1 GB model.bin plus decoding overhead, not a measurement.
    "ja-1.5b": (4200, 3300),
    # An estimate from large-v2's size (the 3.1 GB float16 model.bin), not a measurement.
    "breeze-asr-25": (4800, 3800),
    # An estimate from the 1.5 GB float16 model.bin plus activations, not a measurement.
    "anime-whisper": (2200, 1600),
    # GPU: the V100 Thai test's 4.0 GB torch peak at batch 4 plus CUDA's own overhead. CPU
    # (float32 weights, twice the size) is an estimate, not a measurement.
    "thonburian-large-v3": (5000, 8000),
}
_QWEN_ASR_MB = {"0.6B": (2500, 2500), "1.7B": (5200, 5200)}
_ESTIMATES_MB = {
    # mms: an estimate from the 1.1 GB MMS_FA download plus activations, not a measurement.
    # fusealign: an estimate from the 1.3 GB checkpoint plus activations for 30 s windows, not a measurement.
    "aligner": {"qwen3": (2000, 2000), "mms": (1500, 1500), "fusealign": (2200, 2200)},
    "separation": {"separator": (3000, 3000)},
    # VRAM: 5.5 GB measured on a V100 in float16. RAM (CPU run): the 4.3 GB bfloat16 weights plus margin, an estimate.
    "second_engine": {"cohere-transcribe-2.0": (5600, 4800)},
}
# System RAM a GPU run also takes, on top of its VRAM. Measured on a V100 server: free RAM fell
# 3.1 GB while loading and 4.5 to 4.7 GB while transcribing (Python, torch and CUDA included).
_GPU_RUN_RAM_MB = {("second_engine", "cohere-transcribe-2.0"): 5000}
_LABELS = {"whisper": "Whisper", "qwen_asr": "Qwen3-ASR", "aligner": "the Qwen3 forced aligner",
           "separation": "vocal separation", "second_engine": "the second speech engine"}
_MEMORY_WORDS = {"vram": ("graphics memory (VRAM)", "Keep free graphics memory"),
                 "ram": ("RAM", "Keep free RAM")}

_warned_unreadable = set()


class HeadroomError(RuntimeError):
    """Raised before a load that would break the keep-free reserve. The
    message is for the user. `vram_need_mb` is the GPU memory the model
    needs (None for RAM), so the GPU guard can wait for room and start the
    job again (jobs/gpu_guard.py)."""

    def __init__(self, message: str, vram_need_mb: float | None = None):
        super().__init__(message)
        self.vram_need_mb = vram_need_mb


def reserved_mb(memory: str) -> float:
    """The configured reserve in MB (0 = off). A settings read problem means
    off: it must not change behaviour."""
    try:
        import db
        if not os.path.exists(db.DB_PATH):
            return 0.0  # no library yet means no saved setting; reading would create one
        import stored_settings
        gb = stored_settings.read(KEEP_FREE_KEYS[memory])
        return max(0.0, float(gb) if isinstance(gb, (int, float)) else 0.0) * 1024
    except Exception:
        return 0.0


def _read_vram_mb(at_load: bool = False):
    # torch's mem_get_info creates a CUDA context if none exists, and that
    # context holds VRAM until the process exits: exactly what this setting
    # reserves. So only the load-time check, and only once CUDA is already
    # initialized by a job, may use it; the settings panel and Settings save
    # read nvidia-smi.
    torch = sys.modules.get("torch") if at_load else None
    if torch is not None:
        try:
            if torch.cuda.is_initialized():
                free, total = torch.cuda.mem_get_info()
                return total / MB, free / MB
        except Exception:
            pass
    try:
        import diagnostics_torch
        load = diagnostics_torch.external_gpu_load()
    except Exception:
        load = None
    if load and load.get("memory_total_mb") is not None and load.get("memory_free_mb") is not None:
        return float(load["memory_total_mb"]), float(load["memory_free_mb"])
    return None


def _read_ram_mb():
    try:
        if sys.platform == "win32":
            import ctypes

            class _MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                            ("total_phys", ctypes.c_ulonglong), ("avail_phys", ctypes.c_ulonglong),
                            ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                            ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                            ("avail_extended", ctypes.c_ulonglong)]
            status = _MemoryStatus()
            status.length = ctypes.sizeof(_MemoryStatus)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return status.total_phys / MB, status.avail_phys / MB
        values = {}
        with open("/proc/meminfo", encoding="ascii", errors="replace") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    values[key] = float(rest.split()[0]) / 1024  # kB -> MB
        if len(values) == 2:
            return values["MemTotal"], values["MemAvailable"]
    except Exception:
        pass
    return None


def read_memory_mb(memory: str, at_load: bool = False):
    """(total_mb, free_mb) for "vram" or "ram", or None when it can't be read.
    at_load: the caller is about to load a model (see _read_vram_mb)."""
    return _read_vram_mb(at_load) if memory == "vram" else _read_ram_mb()


def total_mb(memory: str):
    reading = read_memory_mb(memory)
    return reading[0] if reading else None


def _gb(mb: float) -> str:
    return f"{max(mb, 0) / 1024:.1f} GB"


def _warn_unreadable_once(memory: str) -> None:
    if memory in _warned_unreadable:
        return
    _warned_unreadable.add(memory)
    try:
        import applog
        applog.get_logger().warning(
            f"{_MEMORY_WORDS[memory][1]} is set but {_MEMORY_WORDS[memory][0]} can't be read on this "
            "machine, so the setting is not being enforced.")
    except Exception:
        pass


def check_need(label: str, need_mb, memory: str, free_mb=None) -> None:
    """Raises HeadroomError if loading `label` (about `need_mb` MB of
    `memory`: "vram" or "ram") would leave less than the reserve free.
    `free_mb` skips the read when the caller already has it.

    Check and load are not atomic: two GPU jobs running in parallel
    (gpu_max_parallel) can both pass on the same free memory. The reserve is
    a best-effort guard against one job's footprint, not a lock."""
    reserved = reserved_mb(memory)
    if reserved <= 0 or not need_mb:
        return
    if free_mb is None:
        reading = read_memory_mb(memory, at_load=True)
        if reading is None:
            _warn_unreadable_once(memory)
            return
        free_mb = reading[1]
    if free_mb - need_mb >= reserved:
        return
    word, setting = _MEMORY_WORDS[memory]
    raise HeadroomError(
        f"Not loading {label}: it needs about {_gb(need_mb)} of {word}, {_gb(free_mb)} is free, "
        f"and {_gb(reserved)} is kept free for other programs (Settings > Keep free memory > {setting}). "
        "The needed size is an estimate. To go ahead: unload another model (Diagnostics > Loaded now, "
        "once no job is running), use a smaller model or int8 where offered, or lower the setting.",
        vram_need_mb=float(need_mb) if memory == "vram" else None)


# The speech detectors take the whole file as a 16 kHz mono float32 array.
# Decoding also holds the int16 samples and a float32 temporary while it
# converts: about 160 KB per second of audio at the peak.
_WHOLE_AUDIO_BYTES_PER_SECOND = 16000 * (2 + 4 + 4)


def check_whole_audio(read_seconds) -> None:
    """Raises HeadroomError, before anything is decoded, when a file this long
    would need more RAM than is free now. read_seconds() gives the length; it
    is only asked once the free RAM is known. Unknown length or RAM: no check,
    since an estimate is no reason to stop a job that might fit."""
    reading = read_memory_mb("ram")
    if reading is None:
        return
    seconds = read_seconds()
    if not seconds:
        return
    need_mb = seconds * _WHOLE_AUDIO_BYTES_PER_SECOND / MB
    if need_mb <= reading[1]:
        return
    raise HeadroomError(
        f"This file is about {seconds / 3600:.1f} hours long. Reading it for speech detection "
        f"needs about {_gb(need_mb)} of RAM, and {_gb(reading[1])} is free. Split it into "
        "shorter files and transcribe them one at a time.")


# The test PC also runs other services, which stall when benchmarks take its last RAM.
MIN_FREE_RAM_ENV = "BAIHE_MIN_FREE_RAM_GB"
DEFAULT_MIN_FREE_RAM_GB = 4.0
RAM_WAIT_ENV = "BAIHE_RAM_WAIT_MINUTES"
DEFAULT_RAM_WAIT_MINUTES = 10.0
_RAM_POLL_SECONDS = 5


class LowRamError(HeadroomError):
    """Free RAM stayed under the floor for the whole wait, so the run should end."""


def _env_number(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return max(value, 0.0) if math.isfinite(value) else default


def wait_for_free_ram(step: str, *, say=None, cancelled=None, release=None) -> None:
    """Call before each heavy step. Returns at once while enough RAM is free (or it can't be
    read, or the floor is 0). Otherwise calls release() to drop this process's own cached
    models, waits, and raises LowRamError when the wait runs out. `say(line)` shows each
    "RAM floor" line as well as logging it; `cancelled()` ends the wait early."""
    floor = _env_number(MIN_FREE_RAM_ENV, DEFAULT_MIN_FREE_RAM_GB) * 1024

    def free():
        reading = read_memory_mb("ram")
        return reading[1] if reading else None

    now_free = free() if floor else None
    if now_free is None or now_free >= floor:
        return
    if release:
        release()
        now_free = free()
        if now_free is None or now_free >= floor:
            return

    def tell(line):
        import applog
        applog.get_logger().warning(line)
        if say:
            say(line)

    minutes = _env_number(RAM_WAIT_ENV, DEFAULT_RAM_WAIT_MINUTES)
    tell(f"RAM floor: {_gb(now_free)} free, under {_gb(floor)}; waiting up to {minutes:g} min before {step}.")
    deadline = time.monotonic() + minutes * 60
    while now_free is not None and now_free < floor:
        if cancelled and cancelled():
            return
        if time.monotonic() >= deadline:
            line = f"RAM floor: stopping before {step}; still only {_gb(now_free)} free, under {_gb(floor)}."
            tell(line)
            raise LowRamError(line)
        time.sleep(_RAM_POLL_SECONDS)
        now_free = free()
    tell(f"RAM floor: {_gb(now_free) if now_free is not None else 'unknown'} free; continuing with {step}.")


def whisper_key(name: str):
    """The known model size for a Whisper size name or an offline model
    folder (by its last path part, e.g. faster-whisper-large-v3), else None.
    Only this key ever reaches user text, never the folder path."""
    name = str(name or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    name = name.removeprefix("faster-whisper-").removeprefix("whisper-").removesuffix(".en")
    return name if name in _WHISPER_MB else None


def estimate_mb(kind: str, name: str):
    """(vram_mb, ram_mb) for a model, or None when it isn't known (a custom
    model folder, a new size): an unknown model is never blocked."""
    name = str(name or "")
    if kind == "whisper":
        key = whisper_key(name)
        return _WHISPER_MB.get(key) if key else None
    if kind == "qwen_asr":
        return _QWEN_ASR_MB.get(name)
    return _ESTIMATES_MB.get(kind, {}).get(name)


def largest_speech_model_vram_mb() -> float:
    """The most graphics memory any Whisper or Qwen3-ASR model is estimated to need."""
    return max(need[0] for table in (_WHISPER_MB, _QWEN_ASR_MB) for need in table.values())


def check(kind: str, name: str, use_gpu: bool) -> None:
    """Headroom check for a local model about to load, on the GPU or the CPU."""
    need = estimate_mb(kind, name)
    if need is None:
        return
    if kind == "whisper":
        name = whisper_key(name) or name
    label = f"{_LABELS.get(kind, kind)} {name}" if kind in ("whisper", "qwen_asr") else _LABELS[kind]
    if (kind, name) == ("aligner", "mms"):
        label = "the MMS word aligner"
    if (kind, name) == ("aligner", "fusealign"):
        label = "the FuseAlign timing model"
    check_need(label, need[0] if use_gpu else need[1], "vram" if use_gpu else "ram")
    if use_gpu and (kind, name) in _GPU_RUN_RAM_MB:
        check_need(label, _GPU_RUN_RAM_MB[(kind, name)], "ram")


def check_separation(use_gpu) -> None:
    """use_gpu=None leaves the device to the separator library, which takes
    CUDA whenever torch reports it. Mirror that without creating a CUDA
    context: only an already-imported torch is asked, and when the device
    can't be told the check is skipped rather than guessed."""
    if use_gpu is None:
        torch = sys.modules.get("torch")
        try:
            use_gpu = bool(torch is not None and torch.cuda.is_available())
        except Exception:
            return
    # A CPU run (torch sees no CUDA) is judged against system RAM and its reserve, not VRAM.
    check("separation", "separator", bool(use_gpu))


# Room kept on top of both estimates before two models load side by side: the estimates are guesses.
_SIDE_BY_SIDE_MARGIN_MB = 1024


def fits_beside_separation(kind: str, name: str, use_gpu: bool) -> bool:
    """Whether a model of `kind`/`name` can load while vocal separation runs, without either
    eating into the reserve. Unlike `check`, anything unknown (an unread memory, an unestimated
    model) says no: this only decides whether to start early, so a guess must not risk a crash."""
    memory = "vram" if use_gpu else "ram"
    need = estimate_mb(kind, name)
    separation = estimate_mb("separation", "separator")
    reading = read_memory_mb(memory, at_load=True)
    if need is None or separation is None or reading is None:
        return False
    slot = 0 if use_gpu else 1
    return reading[1] - reserved_mb(memory) >= need[slot] + separation[slot] + _SIDE_BY_SIDE_MARGIN_MB


def before_load(kind: str, name: str, use_gpu: bool, cached: bool) -> None:
    """The ASR / aligner loaders' one hook; a cached model needs no check."""
    if not cached:
        check(kind, name, use_gpu)


def status() -> dict:
    """Free / total / reserved bytes for the Settings panel. No paths."""
    out = {}
    for memory in ("vram", "ram"):
        reading = read_memory_mb(memory)
        out[memory] = {"state": "ok" if reading else "unknown",
                       "total_bytes": int(reading[0] * MB) if reading else None,
                       "free_bytes": int(reading[1] * MB) if reading else None,
                       "reserved_bytes": int(reserved_mb(memory) * MB)}
    return out
