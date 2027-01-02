"""
services/model_download_service.py -- the Diagnostics "Download" button: fetch a
model's files now, so the first run (or a run from another device, which is
refused when its model is not on disk) finds them in the cache.

Only the models listed in CATALOG can be fetched, at the revisions
model_pins records; nothing in a request chooses a repo. The routes are
local_only(): like every first-use download, it spends the server PC's disk
and connection, so only a request from that PC may start one
(docs/remote-access-decision.md). A download is a background job, one at a
time, and "downloaded" is the same cache check a run's readiness test uses
(model_readiness_service), so the button and the refusal always agree.
"""

import functools
import importlib.util
import os
import shutil
import time

import background_jobs
import model_pins
from diagnostics_report import redact_for_support
from jobs import job_launch
from lib.errors import ConflictError, InvalidInputError
from services import model_readiness_service as readiness

JOB_PREFIX = "model_download_"


def _qwen_repos() -> list:
    import qwen3_native
    # The repos get_backend builds by default (model_readiness_service.qwen_asr_ready).
    return [qwen3_native.asr_repo_id("1.7B"), qwen3_native.ALIGNER_REPO]


def _manga_ocr_repos() -> list:
    from image_ocr import ocr
    return [ocr.MANGA_OCR_REPO]


def _manga_ocr_ar_repo() -> str:
    from image_ocr import ocr
    return ocr.MANGA_OCR_AR_REPO


def _paddle_vl_18_repo() -> str:
    from image_ocr import ocr
    return ocr.PADDLE_VL_18_REPO


def _paddle_vl_18_patterns() -> list:
    from image_ocr import ocr
    return ocr.PADDLE_VL_18_PATTERNS


def _manga_ocr_ar_files():
    from image_ocr import ocr
    return ocr.MANGA_OCR_AR_FILES


def _qwen_ready() -> bool:
    return readiness.qwen_asr_ready() and readiness.aligner_ready()


def _manga_ocr_ready() -> bool:
    return readiness.ocr_ready("manga_ocr", "")


# SenseVoiceSmall's weights are about 0.9 GB; only used to show a fraction.
_SENSEVOICE_APPROX_BYTES = 0.94e9
# ModelScope gives snapshot_download no hook for progress or a timeout, so the bytes that
# landed in its cache are watched instead. Two idle minutes means a blocked or crawling
# server, which would otherwise show "Running" for ever.
_STALL_SECONDS = 120
_POLL_SECONDS = 2


def _bytes_under(root: str, needle: str) -> int:
    total = 0
    for folder, _dirs, files in os.walk(root):
        if needle not in folder:
            continue
        for name in files:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


def _modelscope_cache_root() -> str:
    return os.environ.get("MODELSCOPE_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "modelscope")


# The child is a separate process so a stalled ModelScope download can really be stopped:
# a thread inside snapshot_download cannot be cancelled and would keep running.
_MODELSCOPE_CHILD = ("import sys; from modelscope.hub.snapshot_download import snapshot_download; "
                     "snapshot_download(sys.argv[1])")
_DOWNLOAD_TIMEOUT_SECONDS = 60 * 60


def _fetch_modelscope(report, cancelled) -> None:
    import sys
    import time
    from jobs import job_process_kill
    import sensevoice_tags
    from lib.proc import stream_tree
    try:
        import modelscope.hub.snapshot_download  # noqa: F401  (checked here for a plain message)
    except ImportError as exc:
        raise ModelDownloadFailed(
            "SenseVoice needs its package first: install SenseVoice (FunASR) in "
            "Packages and installs.") from exc
    report(0.0, "Downloading SenseVoice…")
    root, needle = _modelscope_cache_root(), sensevoice_tags.MODEL_ID.split("/")[-1]
    state = {"bytes": -1, "changed": time.monotonic(), "checked": 0.0, "stalled": False}

    def watch() -> bool:
        if cancelled():
            return True
        now = time.monotonic()
        if now - state["checked"] < _POLL_SECONDS:
            return False
        state["checked"] = now
        got = _bytes_under(root, needle)
        if got != state["bytes"]:
            state["bytes"], state["changed"] = got, now
            report(min(got / _SENSEVOICE_APPROX_BYTES, 0.98), f"Downloading SenseVoice… {got / 1e6:.0f} MB so far")
        elif now - state["changed"] > _STALL_SECONDS:
            state["stalled"] = True
        return state["stalled"]

    end = {"returncode": None, "timed_out": False, "cancelled": False}
    last_line = ""
    for item in stream_tree([sys.executable, "-I", "-c", _MODELSCOPE_CHILD, sensevoice_tags.MODEL_ID],
                            _DOWNLOAD_TIMEOUT_SECONDS, cancel=watch, warn=job_process_kill._warn_via_jobs):
        if "line" in item:
            last_line = item["line"] or last_line
        else:
            end = item
    if state["stalled"]:
        raise ModelDownloadFailed(
            "SenseVoice downloads from ModelScope (not Hugging Face) and received nothing for "
            "2 minutes, so it was stopped. That server may be blocked or very slow from this "
            "network. Try again later or on another connection.")
    if end["cancelled"]:
        raise background_jobs.JobCancelled()
    if end["timed_out"] or end["returncode"] != 0:
        raise ModelDownloadFailed(f"SenseVoice download failed: {redact_for_support(last_line)[:200]}")


class ModelDownloadFailed(Exception):
    """A plain reason for the person; never carries a path or URL."""


def _bge_m3_ready() -> bool:
    from engine_backends import alignment_check, ollama_server
    from services import settings_service
    url = settings_service.ollama_url()
    # The cached reachability answer keeps a stopped or unreachable server from slowing every
    # Diagnostics and Settings load by a full request timeout.
    return ollama_server.check_ollama_reachable(url) and ollama_server.model_pulled(url, alignment_check.EMBED_MODEL)


def _fetch_bge_m3(report, cancelled) -> None:
    from engine_backends import alignment_check, ollama_server
    from services import settings_service
    url = settings_service.ollama_url()
    if not ollama_server.check_ollama_reachable(url):
        raise ModelDownloadFailed("Ollama isn't running. Start it, then try again.")
    report(0.0, "Downloading bge-m3 through Ollama (about 1.2 GB)…")

    def progress(done, total):
        report(done / total, f"Downloading bge-m3 through Ollama… {done / 1e6:.0f} of {total / 1e6:.0f} MB")

    try:
        finished = ollama_server.pull_model(url, alignment_check.EMBED_MODEL, progress, cancelled)
    except ValueError as exc:
        raise ModelDownloadFailed(f"Ollama could not pull bge-m3: {exc}") from exc
    if not finished:
        raise background_jobs.JobCancelled()


def _fetch_hub(repos, report, cancelled, allow_patterns=None) -> None:
    try:
        import huggingface_hub
        # Imported by name: the package resolves its submodules lazily, so `huggingface_hub.utils`
        # is not an attribute until something imports it (huggingface_hub 2.4 on the test PC).
        from huggingface_hub.utils import tqdm as hub_tqdm
    except ImportError as exc:
        raise ModelDownloadFailed(
            "The Hugging Face download library is not installed. Install the Qwen3-ASR "
            "or manga-ocr package in Packages and installs first.") from exc

    for step, repo_id in enumerate(repos):
        received, expected = [0], [0]

        class Bar(hub_tqdm):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                # Each file's bar starts with its size: the total grows as files begin, so the
                # fraction is of what is known so far (a single file is exact).
                if getattr(self, "unit", None) == "B" and getattr(self, "total", None):
                    expected[0] += self.total

            def update(self, n=1):
                # The file-count bar has no unit "B"; only bytes are reported. A bar
                # the library disables never sets `unit` at all.
                if getattr(self, "unit", None) == "B" and n:
                    received[0] += n
                    inside = min(received[0] / expected[0], 0.99) if expected[0] else 0.0
                    report((step + inside) / len(repos),
                           f"Downloading {repo_id}… {received[0] / 1e9:.1f} GB so far")
                    if cancelled():
                        raise background_jobs.JobCancelled()
                return super().update(n)

        report(step / len(repos), f"Downloading {repo_id}…")
        with model_pins.fetching(repo_id):
            huggingface_hub.snapshot_download(
                repo_id, revision=model_pins.revision(repo_id), etag_timeout=30, tqdm_class=Bar,
                allow_patterns=allow_patterns)


def _fetch_pyannote(report, cancelled) -> None:
    # Unpinned on purpose (model_pins): it is the owner's own gated download, the same files
    # pyannote's Pipeline.from_pretrained would fetch on the first run, but with the token
    # read from .env or the environment and a plain reason when Hugging Face refuses.
    from diarization import diarize
    from services import settings_service
    token = settings_service.resolve_key("hf_token")
    if not token:
        raise ModelDownloadFailed(diarize.NO_TOKEN_NOTICE)
    try:
        import huggingface_hub
    except ImportError as exc:
        raise ModelDownloadFailed(
            "The Hugging Face download library is not installed. Install pyannote.audio in "
            "Packages and installs first.") from exc
    repo_id = diarize.DIARIZATION_MODELS[0]
    report(0.0, f"Downloading {repo_id}…")
    try:
        huggingface_hub.snapshot_download(repo_id, token=token, etag_timeout=30)
    except Exception as exc:
        if diarize._hf_access_refused(exc):
            raise ModelDownloadFailed(
                f"Hugging Face refused access to {repo_id}. Sign in to the account that owns "
                f"your token, accept the terms at https://huggingface.co/{repo_id}, and make "
                "sure the token can read gated models. Then try again.") from exc
        raise


# Only what diarize_nemotron loads: the repo also holds a .nemo and a .gguf copy of the weights.
_NEMOTRON_FILES = ["config.json", "processor_config.json", "model.safetensors"]


def _fetch_nemotron(report, cancelled) -> None:
    from diarization import diarize_nemotron
    _fetch_hub([diarize_nemotron.MODEL_ID], report, cancelled, allow_patterns=_NEMOTRON_FILES)


def _lama_ready() -> bool:
    from scanlate import scanlate_lama
    return scanlate_lama.lama_ml_weights_cached()


def _fetch_lama(report, cancelled) -> None:
    # One checkpoint file, not the whole repo: scanlate_lama loads only this file.
    from scanlate import scanlate_lama
    try:
        scanlate_lama._load_lama_generator(allow_download=True)
    except ImportError as exc:
        raise ModelDownloadFailed(
            "LaMa-manga needs torch, safetensors and huggingface_hub. Install them in "
            "Packages and installs first.") from exc
    report(0.99, "Downloaded LaMa-manga")


def _bubble_detector_ready() -> bool:
    from scanlate import scanlate_detect
    return scanlate_detect.bubble_ml_weights_cached()


def _fetch_bubble_detector(report, cancelled) -> None:
    from scanlate import scanlate_detect
    _fetch_hub([scanlate_detect._BUBBLE_ML_REPO], report, cancelled)


def _hisam_ready() -> bool:
    from scanlate import scanlate_text_mask
    return scanlate_text_mask.weights_cached()


def _fetch_hisam(report, cancelled) -> None:
    # Only the weights file: the repo's inference script is not used, the model code ships in the app.
    from scanlate import scanlate_text_mask
    _fetch_hub([scanlate_text_mask.TEXT_MASK_REPO], report, cancelled,
               allow_patterns=[scanlate_text_mask.TEXT_MASK_FILE])


def _hayai_repo() -> str:
    from image_ocr import ocr
    return ocr.HAYAI_OCR_REPO


def _hayai_files() -> list:
    from image_ocr import ocr
    return list(ocr.HAYAI_OCR_FILES)


def _hayai_ready() -> bool:
    from image_ocr import ocr
    return ocr.hayai_weights_on_disk()


def _fusealign_ready() -> bool:
    import fuse_retime
    return fuse_retime.weights_cached()


def _fetch_fusealign(report, cancelled) -> None:
    import fuse_retime
    _fetch_hub([fuse_retime.REPO], report, cancelled, allow_patterns=[fuse_retime.WEIGHTS_FILE])


def _koharu_ready() -> bool:
    from scanlate import scanlate_koharu
    return scanlate_koharu.weights_cached()


def _fetch_koharu(report, cancelled) -> None:
    from scanlate import scanlate_koharu
    _fetch_hub([scanlate_koharu.KOHARU_REPO], report, cancelled,
               allow_patterns=list(scanlate_koharu.KOHARU_FILES))


def _layout_addon_ready() -> bool:
    from scanlate import scanlate_layout_addon
    return scanlate_layout_addon.weights_cached()


def _fetch_layout_addon(report, cancelled) -> None:
    from scanlate import scanlate_layout_addon
    _fetch_hub([scanlate_layout_addon.ADDON_REPO], report, cancelled,
               allow_patterns=list(scanlate_layout_addon.ADDON_FILES))


def _separation_fv4_ready() -> bool:
    return readiness.separation_ready("mel_roformer_fv4")


def _fetch_separation_fv4(report, cancelled) -> None:
    # A PC that only has the original model keeps using it (audio_preprocess.separation_model),
    # so without this button FV4 would only arrive with a run that chose it by name.
    import audio_preprocess
    report(0.0, "Downloading the FV4 vocal separation model (about 0.9 GB)…")
    try:
        audio_preprocess.download_separation_model(audio_preprocess.MEL_ROFORMER_FV4_MODEL,
                                                   cancel_check_cb=cancelled)
    except audio_preprocess.VocalSeparationCancelled:
        raise background_jobs.JobCancelled() from None
    report(0.99, "Downloaded the FV4 vocal separation model")


def _fetch_whisper(size: str):
    def fetch(report, cancelled) -> None:
        import whisper_models
        from services import settings_service
        report(0.0, f"Downloading {size}…")
        token = settings_service.resolve_key("hf_token")
        # The same fetch a first run uses, so the files land at the pinned revision a run checks for.
        if size == whisper_models.ANIME_WHISPER_KEY:
            whisper_models._fetch_anime_whisper(token)
        elif size in whisper_models.PINNED_CT2_REPOS:
            whisper_models._fetch_pinned_model(size, token)
        elif size in whisper_models.TEXT_ONLY_REPOS:
            whisper_models.fetch_text_only_model(size, token)
        else:
            whisper_models._download_model(size, token)
    return fetch


# The label names the model and its rough download size: Diagnostics lists these
# side by side, so a bare "Download" would not say which one it fetches.
# Whisper-family models need an entry because a run started from another device only
# loads what is already on disk, and a first-use download cannot happen there.
WHISPER_DOWNLOADS = {
    "whisper_large_v3": ("large-v3", "Whisper large-v3 (about 3 GB)"),
    "whisper_large_v3_turbo": ("large-v3-turbo", "Whisper large-v3-turbo (about 1.6 GB)"),
    "whisper_ja_1_5b": ("ja-1.5b", "Whisper Japanese 1.5B (about 3 GB)"),
    "whisper_medium": ("medium", "Whisper medium (about 1.5 GB)"),
    "whisper_anime": ("anime-whisper", "anime-whisper, Japanese (about 1.5 GB)"),
    "whisper_breeze_asr_25": ("breeze-asr-25", "Breeze-ASR-25, Chinese (about 3 GB)"),
    "whisper_thonburian": ("thonburian-large-v3", "Thonburian, Thai (about 3 GB)"),
}


CATALOG = {
    "qwen3_asr": {
        "label": "Qwen3-ASR and its aligner",
        "ready": _qwen_ready,
        "fetch": lambda report, cancelled: _fetch_hub(_qwen_repos(), report, cancelled),
    },
    "sensevoice": {
        "label": "SenseVoice",
        "ready": readiness.sensevoice_ready,
        "fetch": _fetch_modelscope,
    },
    "manga_ocr": {
        "label": "manga-ocr",
        "ready": _manga_ocr_ready,
        "fetch": lambda report, cancelled: _fetch_hub(_manga_ocr_repos(), report, cancelled),
    },
    "paddle_vl_18": {
        "label": "PaddleOCR-VL 1.8 manga (slow reader, best for Korean, about 1.6 GB)",
        "ready": lambda: readiness.ocr_ready("paddle_vl_18", ""),
        "fetch": lambda report, cancelled: _fetch_hub(
            [_paddle_vl_18_repo()], report, cancelled, allow_patterns=_paddle_vl_18_patterns()),
    },
    "manga_ocr_ar": {
        "label": "manga-ocr-ar (experimental Japanese reader, about 0.5 GB, personal use only)",
        "ready": lambda: readiness.ocr_ready("manga_ocr_ar", ""),
        "fetch": lambda report, cancelled: _fetch_hub(
            [_manga_ocr_ar_repo()], report, cancelled, allow_patterns=list(_manga_ocr_ar_files())),
    },
    "hayai_ocr": {
        "label": "Hayai text reader (comic balloons, Japanese and Korean, about 0.6 GB)",
        "ready": _hayai_ready,
        "fetch": lambda report, cancelled: _fetch_hub(
            [_hayai_repo()], report, cancelled, allow_patterns=_hayai_files()),
    },
    "fusealign": {
        "label": "FuseAlign (Chinese and Japanese line timing, about 1.3 GB)",
        "ready": _fusealign_ready,
        "fetch": _fetch_fusealign,
    },
    "nemotron_diarization": {
        "label": "Nemotron-3-Diarization (speaker detection)",
        "ready": readiness.nemotron_ready,
        "fetch": _fetch_nemotron,
    },
    "pyannote_diarization": {
        "label": "pyannote speaker model community-1 (needs your Hugging Face token)",
        "ready": readiness.diarization_ready,
        "fetch": _fetch_pyannote,
    },
    "bge_m3": {
        "label": "bge-m3 (Source match check, through Ollama)",
        "ready": _bge_m3_ready,
        "fetch": _fetch_bge_m3,
    },
    "comic_bubble_detector": {
        "label": "Comic text and bubble detector (Scanlate ML detector)",
        "ready": _bubble_detector_ready,
        "fetch": _fetch_bubble_detector,
    },
    "lama_manga": {
        "label": "LaMa-manga (Scanlate text cleanup)",
        "ready": _lama_ready,
        "fetch": _fetch_lama,
    },
    "hisam_text_mask": {
        "label": "Hi-SAM text mask (Scanlate lettering erase, about 1.4 GB)",
        "ready": _hisam_ready,
        "fetch": _fetch_hisam,
    },
    "koharu_highres": {
        "label": "Koharu high-res layout (experimental Scanlate detector, about 190 MB)",
        "ready": _koharu_ready,
        "fetch": _fetch_koharu,
    },
    "koharu_layout_addon": {
        "label": "Koharu layout 3 add-on (extra Korean and Chinese comic lettering, about 0.9 GB)",
        "ready": _layout_addon_ready,
        "fetch": _fetch_layout_addon,
    },
    "vocal_separation_fv4": {
        "label": "Mel-Band RoFormer FV4 (vocal separation)",
        "ready": _separation_fv4_ready,
        "fetch": _fetch_separation_fv4,
    },
    **{
        model_id: {
            "label": label,
            "ready": functools.partial(readiness.whisper_ready, size),
            "fetch": _fetch_whisper(size),
        }
        for model_id, (size, label) in WHISPER_DOWNLOADS.items()
    },
}


def job_id(model_id: str) -> str:
    return JOB_PREFIX + model_id


def get_downloads() -> dict:
    """Each downloadable model with whether it is on disk and its job id.
    A check that cannot tell counts as not downloaded."""
    models = []
    for model_id, entry in CATALOG.items():
        try:
            downloaded = bool(entry["ready"]())
        except Exception:
            downloaded = False
        models.append({"id": model_id, "label": entry["label"], "downloaded": downloaded,
                       "job_id": job_id(model_id)})
    return {"models": models}


def _running_other_than(model_id: str):
    for other in CATALOG:
        job = background_jobs.get_status(job_id(other))
        if other != model_id and job and job.get("status") in ("running", "queued"):
            return CATALOG[other]["label"]
    return None


def start_download(model_id: str) -> dict:
    entry = CATALOG.get(model_id)
    if entry is None:
        raise InvalidInputError("That model cannot be downloaded from here.")
    if entry["ready"]():
        raise ConflictError(f"{entry['label']} is already downloaded.")
    busy = _running_other_than(model_id)
    if busy:
        # Two multi-GB downloads at once would just slow each other down.
        raise ConflictError(f"{busy} is downloading. Wait for it to finish first.")
    jid = job_id(model_id)
    if not job_launch.start_job(jid, functools.partial(_download_job, model_id),
                                description=f"Downloading {entry['label']}", line_fields=()):
        raise ConflictError(f"{entry['label']} is already downloading.")
    return {"job_id": jid, "started": True}


def _download_job(model_id: str) -> None:
    entry = CATALOG[model_id]
    jid = job_id(model_id)

    def report(fraction, message):
        background_jobs.update_progress(jid, min(fraction, 0.99), message)

    def cancelled():
        return background_jobs.is_cancel_requested(jid)

    try:
        entry["fetch"](report, cancelled)
        if not entry["ready"]():
            raise ModelDownloadFailed(
                f"{entry['label']} finished downloading but its files are incomplete. "
                "Try again.")
    except background_jobs.JobCancelled:
        raise
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ModelDownloadFailed) else (
            f"Couldn't download {entry['label']}: {redact_for_support(exc)[:200]}")
        background_jobs.set_result(jid, {"status": "failed", "detail": detail})
        raise
    background_jobs.set_result(jid, {"status": "ok"})


# Models the installed version prefers over what an older copy used, fetched by themselves after an
# update because a run only uses one that is already on disk (audio_preprocess.separation_model).
PREFERRED_DEFAULTS = ("vocal_separation_fv4",)
_PREFERRED_VERSION_KEY = "models.preferred_fetched_version"
_PREFERRED_TRIED_KEY = "models.preferred_tried_on"
_PREFERRED_MIN_FREE_BYTES = 3 * 1024 ** 3  # the FV4 download is about 0.9 GB; leave room for its unpacking


def _free_bytes(folder: str) -> int:
    while folder and not os.path.isdir(folder):
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return shutil.disk_usage(folder or ".").free


def _preferred_model_dir() -> str:
    import audio_preprocess
    return audio_preprocess.MODEL_DIR


def preferred_models_tick(now=None) -> None:
    """After an app update, in the quiet hours, download a preferred default model the PC lacks.

    One try per night, and only when nothing else needs the PC: no job running, no update waiting
    to be applied (the restart would cut the download), and enough free disk. Never raises, so the
    rest of the poller's tick still runs. The
    version is recorded once every model is on disk, so a failed night is tried again the next."""
    try:
        _preferred_models_step(now)
    except Exception as exc:
        _log().warning("default model fetch not started: %s", type(exc).__name__)


def _preferred_models_step(now) -> None:
    import db
    from services import app_update_service as aus
    from services import update_service
    version = update_service.current_version()
    if version is None or db.get_app_setting(_PREFERRED_VERSION_KEY) == version:
        return
    if not aus.in_quiet_hours(now):
        return
    missing = [m for m in PREFERRED_DEFAULTS if not CATALOG[m]["ready"]()]
    if not missing:
        db.set_app_setting(_PREFERRED_VERSION_KEY, version)
        return
    if importlib.util.find_spec("audio_separator") is None:
        return  # a PC that never separates vocals has no use for it
    today = time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))
    if db.get_app_setting(_PREFERRED_TRIED_KEY) == today:
        return
    if background_jobs.active_job_ids() or aus.update_pending():
        return
    db.set_app_setting(_PREFERRED_TRIED_KEY, today)
    free = _free_bytes(_preferred_model_dir())
    if free < _PREFERRED_MIN_FREE_BYTES:
        _log().info("default model fetch skipped: %d MB free, need %d MB",
                    free // 1024 ** 2, _PREFERRED_MIN_FREE_BYTES // 1024 ** 2)
        return
    start_download(missing[0])
    _log().info("default model fetch started: %d model(s) missing", len(missing))


def _log():
    from applog import get_logger
    return get_logger()
