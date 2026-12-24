"""
services/setup_readiness_service.py -- what is installed and configured, as
booleans, so the UI can say why a control is off and where to fix it.

The facts come from the checks Diagnostics already makes (importability from
package metadata, `which`, one nvidia-smi query, one Ollama /api/tags probe).
Nothing here imports torch, spawns the CUDA probe or reads a version string:
the answer is only ever true or false, so it carries no path, URL or key and a
household member may read it.
"""

import logging
import shutil
import sys
import threading
import time

import diagnostics
import diagnostics_torch
import qwen3_native
from engine_backends import compatible_server, local, engine_registry
import whisper_models
from engine_backends.redaction import redact_secrets
from services import settings_service

log = logging.getLogger(__name__)

# Long enough that a page of controls asking at once costs one nvidia-smi and one
# Ollama probe, short enough that an install shows up on the next look.
CACHE_SECONDS = 5.0

_lock = threading.Lock()
_cached = None  # (taken at, answer)

# flag -> the import names that must all be importable.
_PACKAGES = {
    "faster_whisper": ("faster_whisper",),
    "torch": ("torch",),
    "torchaudio": ("torchaudio",),
    "uroman": ("uroman",),
    "soundfile": ("soundfile",),
    "audio_separator": ("audio_separator",),
    "pyannote": ("pyannote.audio",),
    "librosa": ("librosa",),
    "onnxruntime": ("onnxruntime",),
    "openai": ("openai",),
    "anthropic": ("anthropic",),
    "yt_dlp": ("yt_dlp",),
    "pypdf": ("pypdf",),
    "genanki": ("genanki",),
    "ebooklib": ("ebooklib",),
    "cv2": ("cv2",),
    "jieba": ("jieba",),
    "sudachi": ("sudachipy", "sudachidict_core"),
    "kiwi": ("kiwipiepy",),
    "nagisa": ("nagisa",),
    "soynlp": ("soynlp",),
    "pytesseract": ("pytesseract",),
    # paddleocr 3.x does not pull in the paddlepaddle wheel (module `paddle`), so the
    # first alone would report an OCR backend that fails on first use.
    "paddle_ocr": ("paddleocr", "paddle"),
    "manga_ocr": ("manga_ocr",),
    "plyer": ("plyer",),
    "trafilatura": ("trafilatura",),
    "playwright": ("playwright",),
}
_KEYS = ("claude", "deepseek", "gemini", "openai", "groq")


def clear_cache() -> None:
    global _cached
    with _lock:
        _cached = None


def _safe(check, default=False) -> bool:
    """A check that fails reads as not ready: a broken probe must not break the page."""
    try:
        return bool(check())
    except Exception as exc:
        # Logged because the page only says "not installed", which hides a probe that itself broke.
        log.warning("Setup readiness probe %s failed: %s", getattr(check, "__name__", "?"), redact_secrets(str(exc)))
        return default


def _torch_cuda() -> bool:
    """Whether the installed torch is a CUDA build, from its package metadata (no import).
    A wheel with no build tag is PyPI's: CUDA on Linux, CPU-only on Windows and macOS."""
    build = diagnostics_torch.torch_family_versions()["torch"]
    if not build["version"]:
        return False
    if build["build"] is None:
        return sys.platform.startswith("linux")
    return build["build"] == "cuda"


def _tesseract_program_found() -> bool:
    return shutil.which(str(settings_service.get("tesseract_cmd")) or "tesseract") is not None


def _ollama_state() -> tuple:
    """(server answers, the default model is pulled); the model is only asked after the server answers."""
    url = settings_service.ollama_url()
    if not local.check_ollama_reachable(url):
        return False, False
    try:
        model = engine_registry.effective_default_model("ollama")
        if model is None:
            raise LookupError("Ollama has no default model.")
        local.check_ollama_model_installed(url, model)
    except Exception:
        return True, False
    return True, True


def whisper_cached_flag(size: str) -> str:
    """The readiness flag for one Live Whisper size ("large-v3-turbo" -> "whisper_cached_large_v3_turbo", "ja-1.5b" -> "whisper_cached_ja_15b")."""
    return "whisper_cached_" + size.replace("-", "_").replace(".", "")


def _compute() -> dict:
    out = {flag: all(_safe(lambda n=n: diagnostics.check_dependency(n)) for n in names)
           for flag, names in _PACKAGES.items()}
    out["transformers_ok"] = _safe(lambda: qwen3_native.transformers_problem("Qwen3") is None)
    out["qwen3_asr"] = out["torch"] and out["soundfile"] and out["transformers_ok"]
    try:
        ffmpeg = diagnostics.check_ffmpeg()
    except Exception:
        ffmpeg = {}
    out["ffmpeg"] = bool(ffmpeg.get("found"))
    # libass is reported as unknown (None) when ffmpeg's flags could not be read: not ready.
    out["ffmpeg_libass"] = out["ffmpeg"] and ffmpeg.get("libass") is True
    out["js_runtime"] = _safe(lambda: diagnostics.check_js_runtime().get("found"))
    out["tesseract_program"] = _safe(_tesseract_program_found)
    # The browser for JavaScript-only sites: Playwright's own Chromium, a system Chrome/Edge or an explicit path.
    out["browser_found"] = _safe(lambda: diagnostics.check_browser().get("found"))
    for size in whisper_models.LIVE_WHISPER_SIZES:
        out[whisper_cached_flag(size)] = _safe(lambda s=size: whisper_models.is_whisper_model_cached(s))
    out["gpu_found"] = _safe(lambda: diagnostics_torch.nvidia_driver_info() is not None)
    out["torch_cuda"] = _safe(_torch_cuda)
    out["hf_token_configured"] = _safe(lambda: settings_service.resolve_key("hf_token"))
    out["speaker_token_needed"] = _safe(_speaker_token_needed)
    out["nemotron_transformers"] = _safe(_nemotron_transformers_ok)
    for engine in _KEYS:
        out[f"key_{engine}"] = _safe(lambda e=engine: settings_service.resolve_key(e))
    out["openai_compatible_set_up"] = _safe(compatible_server.is_set_up)
    try:
        out["ollama_reachable"], out["ollama_model_pulled"] = _ollama_state()
    except Exception:
        out["ollama_reachable"] = out["ollama_model_pulled"] = False
    return out


def _nemotron_transformers_ok() -> bool:
    from diarization import diarize_nemotron
    return "transformers" not in diarize_nemotron.missing_packages()


def _speaker_token_needed() -> bool:
    # Imported here: diarization_service pulls in the transcription stack.
    from services import diarization_service
    return diarization_service.needs_pyannote()


def get_readiness() -> dict:
    """{flag: bool}, cached CACHE_SECONDS. The lock is held while computing so a burst of
    callers shares one set of probes."""
    global _cached
    with _lock:
        if _cached and time.monotonic() - _cached[0] < CACHE_SECONDS:
            return dict(_cached[1])
        answer = _compute()
        # Stamped after the probes: they can take longer than the cache lives, and callers queued on
        # the lock must reuse this answer instead of re-running them back to back.
        _cached = (time.monotonic(), answer)
        return dict(answer)
