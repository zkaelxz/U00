"""fuse_retime.py -- moves Chinese and Japanese line starts onto the speech with FuseAlign, after the Whisper step has written its lines.

WHY THIS EXISTS: Whisper often starts a line seconds before the voice does (a breath, the tail of the
line before, music). The owner's blind listening test chose FuseAlign's start over Whisper's on
most lines where the two differed, so each line's text is aligned again on its own short window of
audio and the line starts where its first character is placed. Ends stay Whisper's: the aligner's
ends were worse than Whisper's on the reference title.

Every guard falls back to the line's own start, so a bad placement can only leave a line as it was.
"""

import os
import time

import memory_headroom
import model_activity
import model_pins
from whisper_models import ModelDownloadError, diagnose_hostname, is_gpu_error, is_network_error

REPO = "Zyphra/fusealign"
# The checkpoint the listening test used; Hugging Face serves it with the repo's pinned revision.
WEIGHTS_FILE = "fusealign-multilingual-ns4-step60000.safetensors"
WEIGHTS_SIZE = "1.3 GB"

ALL_LINES = "all_lines"
LATER_ONLY = "later_only"
# The one place that says which starts may move: every line, or only those it would move later.
# A "later only" version exists because the listener's picks favoured later starts and not earlier ones.
RETIME_MODE = ALL_LINES

# Japanese joined after its start-time check against official captions; Korean has no human-made reference yet.
LANGUAGES = ("zh", "ja")
# Whisper's own lead before a first word (segment_splitting.WORD_EDGE_PAD_START), kept so a line
# still appears slightly before the voice.
LEAD_S = 0.1
# A line this short is not worth showing; the start that would shrink it that far is not used.
MIN_LINE_S = 0.3
LATER_ONLY_MIN_SHIFT_S = 0.3
# Where the line's own words are looked for: its span plus this much on each side. The aligner
# places nothing outside a window it cannot hold, so longer spans are left alone.
WINDOW_PAD_S = 1.0
MAX_WINDOW_S = 30.0
SAMPLE_RATE = 16000
_BATCH_SIZE = 8

# Loaded models stay cached across calls; whisper_models.release_gpu_models() clears this dict by
# name (it never imports this module), so keep the name.
_model_cache = {}


def guarded_start(today_start, today_end, aligned_start, previous_end, mode=None):
    """The start a line gets: the aligner's, less the lead, unless a guard keeps today's.
    Never inside the line before, never leaving under MIN_LINE_S, and in "later only" mode only
    when it is more than LATER_ONLY_MIN_SHIFT_S later than today's."""
    start = aligned_start - LEAD_S
    if (mode or RETIME_MODE) == LATER_ONLY and start - today_start <= LATER_ONLY_MIN_SHIFT_S:
        return today_start
    start = max(start, previous_end)
    if today_end - start < MIN_LINE_S:
        return today_start
    return start


def aligned_starts(segments, audio, aligner, cancel_check=None, progress_cb=None):
    """Per segment, the time where its first character is placed, or None (no text, a window
    too long for the aligner, or nothing placed). `audio` is 16 kHz mono float32 samples."""
    import torch
    found = []
    total = len(segments)
    for i, seg in enumerate(segments):
        if cancel_check:
            cancel_check()
        tokens = [ch for ch in seg["text"] if not ch.isspace()]
        begin = max(0.0, seg["start"] - WINDOW_PAD_S)
        end = min(len(audio) / SAMPLE_RATE, seg["end"] + WINDOW_PAD_S)
        start = None
        if tokens and 0 < end - begin <= MAX_WINDOW_S:
            window = torch.from_numpy(audio[int(begin * SAMPLE_RATE):int(end * SAMPLE_RATE)])
            placed = [w for w in aligner.align(window, SAMPLE_RATE, tokens) if w.placed]
            if placed:
                start = begin + placed[0].start
        found.append(start)
        if progress_cb and (i % 20 == 0 or i == total - 1):
            progress_cb((i + 1) / total)
    return found


def retimed(segments, starts, mode=None):
    """(new segments, how many starts moved). Input is left as it was; only "start" changes."""
    out, moved, previous_end = [], 0, 0.0
    for seg, found in zip(segments, starts):
        start = seg["start"]
        if found is not None:
            start = guarded_start(seg["start"], seg["end"], found, previous_end, mode)
        moved += abs(start - seg["start"]) > 1e-6
        out.append({**seg, "start": start} if start != seg["start"] else seg)
        previous_end = seg["end"]
    return out, moved


def weights_cached() -> bool:
    """Whether the pinned weights are already on disk, so a first run can say it is downloading."""
    import huggingface_hub
    try:
        found = huggingface_hub.try_to_load_from_cache(REPO, WEIGHTS_FILE, revision=model_pins.revision(REPO))
    except Exception:
        return False
    return isinstance(found, str) and os.path.exists(found)


def missing_packages() -> list:
    """The packages FuseAlign imports that this PC lacks, by the names people know them by."""
    import importlib.util
    return [name for module, name in (("torch", "PyTorch"), ("transformers", "transformers"),
                                      ("safetensors", "safetensors"))
            if importlib.util.find_spec(module) is None]


def load_aligner(use_gpu: bool = False, on_device=None, on_gpu_fallback=None):
    """Loads (and caches) FuseAlign at the pinned revision. Raises ModelDownloadError on a
    network failure, like the other aligners; a GPU load error falls back to the processor
    (on_gpu_fallback(exc) says so first), anything else propagates."""
    cache_key = "gpu" if use_gpu else "cpu"
    memory_headroom.before_load("aligner", "fusealign", use_gpu, cache_key in _model_cache)
    if cache_key in _model_cache:
        if on_device:
            on_device("GPU" if use_gpu else "CPU")
        model_activity.used(_model_cache[cache_key])
        return _model_cache[cache_key]
    import huggingface_hub
    revision = model_pins.revision(REPO)
    try:
        with model_pins.fetching(REPO):
            checkpoint = huggingface_hub.hf_hub_download(REPO, WEIGHTS_FILE, revision=revision)
    except model_pins.RevisionGone:
        raise
    except Exception as exc:
        if is_network_error(exc):
            diag = diagnose_hostname("huggingface.co")
            blocked = f" huggingface.co is being blocked by a DNS blocker on your network. {diag['detail']}" if diag["status"] == "blocked" else ""
            raise ModelDownloadError(f"Couldn't download the FuseAlign timing model ({WEIGHTS_SIZE}).{blocked} "
                                     "It is fetched from Hugging Face the first time it is used.") from exc
        raise
    import fusealign
    device = "cuda:0" if use_gpu else "cpu"
    try:
        aligner = fusealign.load_aligner(checkpoint, device=device, batch_size=_BATCH_SIZE)
    except Exception as exc:
        if not (use_gpu and is_gpu_error(exc)):
            raise
        aligner = fusealign.load_aligner(checkpoint, device="cpu", batch_size=_BATCH_SIZE)
        cache_key, use_gpu = "cpu", False
        if on_gpu_fallback:
            on_gpu_fallback(exc)
    _model_cache[cache_key] = aligner
    model_activity.loaded(aligner)
    if on_device:
        on_device("GPU" if use_gpu else "CPU")
    return aligner


def retime_segments(segments, audio, aligner, cancel_check=None, progress_cb=None, mode=None):
    """(new segments, stats) for Whisper segments with text, start and end in seconds."""
    started = time.monotonic()
    starts = aligned_starts(segments, audio, aligner, cancel_check, progress_cb)
    out, moved = retimed(segments, starts, mode)
    return out, {"lines": len(segments), "placed": sum(s is not None for s in starts), "moved": moved,
                 "seconds": round(time.monotonic() - started, 1)}


def run(segments, audio_path, *, use_gpu, cancel_check, stage, progress, on_device=None,
        on_gpu_fallback=None, release=None):
    """The whole step for one transcription: (segments, note, stats). `note` says why the
    lines keep Whisper's starts, None when the step ran; it never raises for a model, memory
    or audio problem, because a finished transcription must not be lost to timing polish.
    stage(text) starts a progress ticker with .stop(); progress(fraction, text) reports real
    progress; release() hands the GPU back before the load (Whisper is finished by now)."""
    import background_jobs
    from engine_backends.redaction import redact_secrets
    try:
        from faster_whisper import decode_audio
    except ImportError:
        return segments, "the audio decoder is not installed", None
    problem_prefix = "Line starts were not re-timed with FuseAlign"
    missing = missing_packages()
    if missing:
        # Checked before the 1.3 GB download, which would be wasted on a PC that cannot run the model.
        return segments, (f"{problem_prefix}: it needs {', '.join(missing)}. Install them in "
                          "Diagnostics > Packages > Install by task > Transcribe speech (Whisper)."), None
    from lib import model_offline
    if model_offline.active() and not weights_cached():
        # A run started away from the PC must not download: say what is missing instead of failing or waiting.
        return segments, (f"{problem_prefix}: its {WEIGHTS_SIZE} timing model is not downloaded. Ask the PC owner to "
                          "download it in Diagnostics > Models."), None
    if release:
        release()
    ticker = None
    try:
        if not weights_cached():
            ticker = stage(f"Downloading the FuseAlign timing model ({WEIGHTS_SIZE}, first use only)")
        else:
            ticker = stage("Loading the FuseAlign timing model")
        aligner = load_aligner(use_gpu, on_device=on_device, on_gpu_fallback=on_gpu_fallback)
        ticker.stop()
        ticker = stage("Re-timing line starts with FuseAlign")
        audio = decode_audio(audio_path, sampling_rate=SAMPLE_RATE)

        def report(fraction):
            ticker.stop()
            progress(fraction, f"Re-timing line starts with FuseAlign... {fraction * 100:.0f}%")

        out, stats = retime_segments(segments, audio, aligner, cancel_check, report)
        return out, None, stats
    except background_jobs.JobCancelled:
        raise
    except ImportError as exc:
        return segments, f"{problem_prefix} ({redact_secrets(str(exc))[:200]})", None
    except Exception as exc:
        # These carry a sentence written for the user; anything else is named by its type.
        plain = isinstance(exc, (ModelDownloadError, memory_headroom.HeadroomError, model_pins.RevisionGone))
        reason = str(exc) if plain else f"{type(exc).__name__}: {exc}"
        return segments, f"{problem_prefix} ({redact_secrets(reason)[:300]})", None
    finally:
        if ticker is not None:
            ticker.stop()
        # The model is needed only for this step; later steps (speakers, word timing) want the card.
        if release:
            release()
