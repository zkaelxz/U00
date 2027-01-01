"""
services/loaded_models_service.py -- what is loaded right now, read-only.

Three independent sources, each best effort so one failing never hides the
others: Ollama's loaded models, this app's own in-process model caches, and
GPU memory. Plus the "Free app models" action. Responses carry model names,
sizes and booleans only -- never a path or a URL.
"""

import ipaddress
import json
import time
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

import background_jobs
import model_activity
import whisper_models
import memory_headroom
from lib import http
from services import settings_service
from lib.errors import ConflictError
from lib.no_window import NO_WINDOW

# llama.cpp's server default; one fixed probe rather than another setting.
LLAMA_CPP_PORT = 8080
PROBE_TIMEOUT_SECONDS = 2
PROBE_MAX_BYTES = 1_000_000
NVIDIA_SMI_TIMEOUT_SECONDS = 5

_UNKNOWN_MEMORY = {"state": "unknown", "total_bytes": None, "free_bytes": None,
                   "reserved_bytes": 0}

BUSY_MESSAGE = ("A transcription or other GPU job is running. Free the models "
                "when it has finished.")


def is_loopback_url(url: str) -> bool:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _loopback_get(url: str):
    # guard=None: the caller has already checked the address is loopback.
    # trust_env off: a configured proxy must never see (or be asked to
    # reach) a loopback probe.
    return http.get(url, timeout=PROBE_TIMEOUT_SECONDS, max_bytes=PROBE_MAX_BYTES, guard=None,
                    trust_env=False, max_error_bytes=1)


def _ollama_rows() -> dict:
    base = settings_service.ollama_url()
    # A remote Ollama is the user's choice for translation, but this panel
    # must not reach out to other machines just to look.
    if not is_loopback_url(base):
        return {"state": "not_local", "models": []}
    try:
        resp = _loopback_get(f"{base}/api/ps")
        if not resp.ok:
            return {"state": "unavailable", "models": []}
        loaded = json.loads(resp.body).get("models") or []
    except Exception:
        return {"state": "not_running", "models": []}
    models = []
    for item in loaded:
        size = int(item.get("size") or 0)
        models.append({"name": str(item.get("name") or item.get("model") or "?")[:120],
                       "size_bytes": size,
                       "vram_bytes": min(int(item.get("size_vram") or 0), size),
                       "unloads_in_seconds": _seconds_until(item.get("expires_at"))})
    return {"state": "running", "models": models}


_KEEP_ALIVE_CAP_SECONDS = 30 * 24 * 3600


def _seconds_until(stamp) -> int | None:
    """Seconds until an Ollama keep-alive deadline; None when absent, unreadable or "never" (year 1)."""
    try:
        text = str(stamp)
        head, dot, rest = text.partition(".")
        if dot:
            digits = "".join(ch for ch in rest if ch.isdigit())[:6]
            tail = rest[len("".join(ch for ch in rest if ch.isdigit())):]
            text = f"{head}.{digits.ljust(6, '0')}{tail}"
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if when.year < 2000:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        left = int((when - datetime.now(timezone.utc)).total_seconds())
        # keep_alive -1 is reported as a deadline centuries away: that is "stays loaded".
        return None if left > _KEEP_ALIVE_CAP_SECONDS else max(0, left)
    except Exception:
        return None


def _device_label(device: str) -> str:
    return "GPU" if device.startswith("cuda") or device == "gpu" else "CPU"


def _model_label(name: str) -> str:
    # A local model folder is a path; show only its last part.
    return name.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _app_model(name: str, kind: str, device: str, model=None, estimate=None) -> dict:
    """One app row. estimate: (vram_mb, ram_mb) from memory_headroom, a figure for planning, not a measurement."""
    row = {"name": name, "kind": kind, "device": device, "size_bytes": None,
           "loaded_seconds": None, "idle_seconds": None}
    if estimate:
        row["size_bytes"] = int(estimate[0 if device == "GPU" else 1] * memory_headroom.MB)
    seen = model_activity.seconds(model) if model is not None else None
    if seen:
        row["loaded_seconds"], row["idle_seconds"] = int(seen[0]), int(seen[1])
    return row


def _app_rows() -> dict:
    """Reads the caches as they are; loads nothing and imports nothing new."""
    models, held = [], []
    try:
        for key, model in list(whisper_models._whisper_model_cache.items()):
            target = key.rsplit("_", 1)[0]
            info = whisper_models._whisper_device_info.get(key) or {}
            device = info.get("device") or ("cuda" if key.endswith("_gpu") else "cpu")
            models.append(_app_model(_model_label(target), "Whisper", _device_label(device), model,
                                     memory_headroom.estimate_mb("whisper", target)))
            held.append(model)
        asr = sys.modules.get("asr_backend")
        for key, model in list(getattr(asr, "_asr_model_cache", {}).items()):
            device = key.rsplit("_", 1)[-1]
            size = key.rsplit("_", 1)[0]
            moss = key.startswith("moss_")
            models.append(_app_model("Moss transcribe + diarize" if moss else f"Qwen3-ASR {size}",
                                     "Speech recognition", _device_label(device), model,
                                     None if moss else memory_headroom.estimate_mb("qwen_asr", size)))
            held.append(model)
        aligner = sys.modules.get("forced_align")
        for key, model in list(getattr(aligner, "_aligner_model_cache", {}).items()):
            models.append(_app_model("Qwen3 forced aligner", "Alignment", _device_label(key), model,
                                     memory_headroom.estimate_mb("aligner", "qwen3")))
            held.append(model)
        detector = getattr(sys.modules.get("scanlate.scanlate_detect"), "_bubble_ml_gpu", None)
        if detector:
            models.append(_app_model("Comic text and bubble detector", "Comic balloon finder", "GPU",
                                     detector.get("cuda")))
            held.append(detector.get("cuda"))
        lama = getattr(sys.modules.get("scanlate.scanlate_lama"), "_lama_gpu", None)
        if lama:
            models.append(_app_model("LaMa-manga", "Comic text eraser", "GPU", lama.get("cuda")))
            held.append(lama.get("cuda"))
        ocr_module = sys.modules.get("image_ocr.ocr")
        for name, device, model in (ocr_module.loaded_gpu_models(with_objects=True) if ocr_module else []):
            models.append(_app_model(name, "Text reading (OCR)", _device_label(device), model))
            held.append(model)
    except Exception:
        return {"state": "unavailable", "models": []}
    model_activity.prune(m for m in held if m is not None)
    return {"state": "ok", "models": models}


def _gpu_from_torch():
    torch = sys.modules.get("torch")
    if torch is None or not torch.cuda.is_available():
        return None
    # One index for both reads: mem_get_info() defaults to the current device,
    # so a hard-coded 0 for the name would label another card's memory.
    device = torch.cuda.current_device()
    free, total = torch.cuda.mem_get_info(device)
    return {"state": "ok", "name": torch.cuda.get_device_name(device),
            "total_bytes": int(total), "free_bytes": int(free),
            "used_bytes": int(total - free)}


def _gpu_from_nvidia_smi():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    out = subprocess.run(
        [exe, "--query-gpu=name,memory.total,memory.used,memory.free",
         "--format=csv,noheader,nounits"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=NVIDIA_SMI_TIMEOUT_SECONDS, check=True, creationflags=NO_WINDOW)
    name, total, used, free = [part.strip() for part in out.stdout.splitlines()[0].split(",")]
    mib = 1024 * 1024
    return {"state": "ok", "name": name, "total_bytes": int(total) * mib,
            "used_bytes": int(used) * mib, "free_bytes": int(free) * mib}


def _gpu_row() -> dict:
    # torch is only asked if something already imported it; nvidia-smi sees
    # memory used by other programs too (Ollama), which torch's own counter
    # alone would not.
    for source in (_gpu_from_nvidia_smi, _gpu_from_torch):
        try:
            row = source()
        except Exception:
            row = None
        if row:
            return row
    return {"state": "unknown"}


def _llama_cpp_running() -> bool:
    try:
        resp = _loopback_get(f"http://127.0.0.1:{LLAMA_CPP_PORT}/v1/models")
        return bool(resp.ok and isinstance(json.loads(resp.body).get("data"), list))
    except Exception:
        return False


def _gpu_job_running() -> bool:
    return any(job.get("gpu_touching") and job.get("status") in ("running", "queued")
               for job in background_jobs.list_all_jobs().values())


def _gpu_job_seconds() -> int | None:
    """How long the longest-running GPU job has gone. Which app model it uses is not tracked, so this
    is shown beside the table rather than against a row."""
    now = time.time()
    started = [float(job["started_at"]) for job in background_jobs.list_all_jobs().values()
               if job.get("gpu_touching") and job.get("status") == "running" and job.get("started_at")]
    return int(now - min(started)) if started else None


def _memory_row() -> dict:
    # Reads the same source the loaders' keep-free check uses, so the panel
    # shows what that check will see.
    return memory_headroom.status()


def _guarded(source, fallback):
    try:
        return source()
    except Exception:
        return fallback


def get_loaded_models() -> dict:
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ollama": _guarded(_ollama_rows, {"state": "unavailable", "models": []}),
        "app": _guarded(_app_rows, {"state": "unavailable", "models": []}),
        "gpu": _guarded(_gpu_row, {"state": "unknown"}),
        "memory": _guarded(_memory_row, {"vram": _UNKNOWN_MEMORY, "ram": _UNKNOWN_MEMORY}),
        "llama_cpp_running": _guarded(_llama_cpp_running, False),
        # Unknown job state must not read as "idle" for the free action.
        "gpu_job_running": _guarded(_gpu_job_running, True),
        "gpu_job_seconds": _guarded(_gpu_job_seconds, None),
    }


def free_app_models() -> dict:
    """Drops the app's cached models, except Whisper's: freeing a CTranslate2 model from a thread
    that did not load it (this request's) crashed the app, so it stays until Baihe restarts.
    Refused while a GPU job runs: it may be using one of them, and the cache gives no way to tell which."""
    if _gpu_job_running():
        raise ConflictError(BUSY_MESSAGE)
    whisper_models.release_gpu_models(ctranslate2=False)
    return get_loaded_models()
