"""
audio_preprocess.py -- optional audio preprocessing before transcription:
vocal separation (stripping background music) via a Mel-Band RoFormer vocal
model run through audio-separator, plus an optional loudness-levelling pass.

WHY THIS EXISTS: Whisper's accuracy on audio dramas/livestreams with a
music bed under the dialogue is meaningfully worse than on clean speech.
A generic noise-reduction filter (spectral gating, hiss/static removal)
doesn't solve this -- background music isn't noise in that sense, it's a
second, structured audio source mixed into the same track. A source
separation model splits the mix into stems; keeping only the vocals stem
is what gets the music bed out of Whisper's way.

Deliberately opt-in, not run automatically on every transcription: it is a
full neural network pass over the whole file, and it drops short fillers and
quiet speech on some titles (docs/asr-experiments.md has the measurements).
Clean dialogue-only audio gets no benefit from it.

Requires `pip install audio-separator` (MIT,
https://github.com/nomadkaraoke/python-audio-separator).
"""
import contextlib
import hashlib
import os
import shutil
import json
import tempfile
import threading
import time
import uuid
import zipfile
from typing import Any

import memory_headroom
from lib.pid import pid_alive

# Mel-Band RoFormer vocal models, as named in audio-separator's own model registry
# (models.json), which also says where it downloads them from. FV4 (Gabox's fine-tune) dropped
# fewer characters than Kimberley Jensen's original on every hand-corrected clip tried, so it is
# the default; the original stays selectable and is what a PC that only has it keeps using.
MEL_ROFORMER_VOCAL_MODEL = "vocals_mel_band_roformer.ckpt"
MEL_ROFORMER_FV4_MODEL = "mel_band_roformer_vocals_fv4_gabox.ckpt"
# A checkpoint is a pickle: loading a swapped file runs its code. The overnight download
# fetches FV4 unattended, and a run can fetch it too, so every path that fetches or
# loads it checks this pin first (_require_pinned).
PINNED_SHA256 = {MEL_ROFORMER_FV4_MODEL: "1a9657de5fd3ed87ad4fd1a9d2069743ecb33424836973ad0f3288e2a64e90bc"}
SEPARATION_MODELS = {"mel_roformer_fv4": MEL_ROFORMER_FV4_MODEL,
                     "mel_roformer_original": MEL_ROFORMER_VOCAL_MODEL}
# Names that mean "the default model": "auto", plus what older titles, series defaults and
# saved profiles can hold from before there was a choice.
DEFAULT_SEPARATION_NAMES = ("auto", "audio_separator", "demucs")
# BAIHE_AUDIO_SEP_MODEL_DIR: set by portable.py's activate_portable_mode()
# under portable mode, so a copied app folder's downloaded
# separator model comes with it -- audio-separator itself has no env var
# of its own for this, unlike huggingface_hub's HF_HOME.
MODEL_DIR = os.environ.get("BAIHE_AUDIO_SEP_MODEL_DIR") or os.path.join(
    os.path.expanduser("~"), ".cache", "audio-separator-models")

# audio-separator exposes no per-chunk callback (it is one opaque call over
# the whole file), so real progress and a genuine mid-run cancel are done
# outside it -- split the input into overlapping windows, run each one
# through it separately, and recombine with a short linear crossfade at each
# boundary so the seam isn't audible.
DEFAULT_CHUNK_SECONDS = 30.0
DEFAULT_CHUNK_OVERLAP_SECONDS = 1.0


# audio-separator downloads the checkpoint straight to its final name (no
# temp file, no size or hash check, skipped whenever the name exists) and
# gives us no hook to download elsewhere, so a cancel or kill mid-download
# leaves a truncated file that a later run would treat as present. A
# "<model>.part-<pid>-<uuid>" marker beside the model says "a download is in
# flight". A file is only ever deleted when it fails _checkpoint_ok, so a
# complete model survives a failed load (out of memory, wrong device) and a
# stale marker next to it.
_PART_MARK = ".part-"
# Far below the real size (~900 MB for the RoFormer vocal model); only
# catches a zero-length or obviously cut-off file.
MIN_CHECKPOINT_BYTES = 10 * 1024 * 1024
# A marker older than this is stale even if its pid is alive again.
MARKER_MAX_AGE_SECONDS = 6 * 3600
# How long to wait for another process's download of the same model.
DOWNLOAD_WAIT_SECONDS = 300.0

_download_locks = {}
_download_locks_guard = threading.Lock()
# Marker paths written by this process that are still downloading.
_active_markers = set()


def _windows_kernel32():
    import ctypes
    from ctypes import wintypes
    k32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetProcessTimes.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _process_start(pid: int):
    """An opaque start-time token for pid, or None where it can't be read
    (the marker's age limit then covers pid reuse)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = _windows_kernel32()
            handle = k32.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                    return None
                return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            return fh.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _read_marker(path: str):
    """(pid, start) from a marker file; pid falls back to the one in the name."""
    pid = start = None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        pid, start = int(data["pid"]), data.get("start")
    except (OSError, ValueError, KeyError, TypeError):
        try:
            pid = int(os.path.basename(path).rsplit(_PART_MARK, 1)[1].split("-", 1)[0])
        except (IndexError, ValueError):
            pass
    return pid, start


def _marker_alive(path: str) -> bool:
    """True if the process that wrote this marker is still downloading."""
    if path in _active_markers:
        return True
    pid, start = _read_marker(path)
    if pid is None or pid == os.getpid():
        return False  # ours but not registered: left by an earlier process
    try:
        if time.time() - os.path.getmtime(path) > MARKER_MAX_AGE_SECONDS:
            return False
    except OSError:
        return False
    if not pid_alive(pid):
        return False
    now_start = _process_start(pid)
    return not (start and now_start and start != now_start)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _file_sha256(path: str) -> str | None:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


_pin_verified: dict[str, tuple] = {}   # path -> (size, mtime_ns) of the bytes that matched


def _require_pinned(model: str) -> None:
    """Refuses a pinned checkpoint whose bytes differ from the pin, before anything
    loads it (a checkpoint is a pickle). Called inside the download guard, so a job
    waiting on the lock never sees the file before it has been checked."""
    pinned = PINNED_SHA256.get(model)
    final = os.path.join(MODEL_DIR, model)
    try:
        st = os.stat(final)
    except OSError:
        return
    if not pinned or _pin_verified.get(final) == (st.st_size, st.st_mtime_ns):
        return
    if _file_sha256(final) == pinned:
        _pin_verified[final] = (st.st_size, st.st_mtime_ns)
        return
    _remove(final)
    if os.path.exists(final):
        # A handle held open elsewhere (Windows) can block the delete; the name must not stay.
        with contextlib.suppress(OSError):
            os.replace(final, f"{final}.rejected-{uuid.uuid4().hex[:8]}")
    raise VocalSeparationError(
        f"audio-separator model '{model}' did not match its expected checksum and was not used.")


def _checkpoint_ok(path: str) -> bool:
    """Complete enough to trust: not tiny and, for torch checkpoints (zip
    archives whose central directory sits at the end, so a cut-off file
    lacks it), a readable zip. Other extensions get the size check only."""
    try:
        if os.path.getsize(path) < MIN_CHECKPOINT_BYTES:
            return False
        if path.lower().endswith((".ckpt", ".pt", ".pth")):
            return zipfile.is_zipfile(path)
        return True
    except OSError:
        return False


def sweep_interrupted_downloads(model_dir: str | None = None, model: str | None = None) -> int:
    """Removes the markers of downloads whose process is gone, and the
    checkpoint beside each one only if it fails _checkpoint_ok. Markers of
    live downloads are left alone. Returns the number of files removed."""
    model_dir = model_dir or MODEL_DIR
    removed = 0
    try:
        names = os.listdir(model_dir)
    except OSError:
        return 0
    for name in names:
        if _PART_MARK not in name:
            continue
        target = name.rsplit(_PART_MARK, 1)[0]
        marker = os.path.join(model_dir, name)
        if (model and target != model) or _marker_alive(marker):
            continue
        final = os.path.join(model_dir, target)
        if os.path.isfile(final) and not _checkpoint_ok(final):
            _remove(final)
            removed += 1
        _remove(marker)
    return removed


def _other_live_download(model_dir: str, model: str, own_marker: str = "") -> bool:
    try:
        names = os.listdir(model_dir)
    except OSError:
        return False
    return any(name.startswith(model + _PART_MARK)
               and os.path.join(model_dir, name) != own_marker
               and _marker_alive(os.path.join(model_dir, name))
               for name in names)


def _marker_key(path: str):
    pid, start = _read_marker(path)
    return (int(start) if start is not None and str(start).isdigit() else 0, pid or 0, path)


def _earlier_live_marker(model_dir: str, model: str, own_marker: str) -> bool:
    """True if another live download marker for `model` sorts before ours
    (start time, then pid): the later of two racing starters backs off."""
    own = _marker_key(own_marker)
    try:
        names = os.listdir(model_dir)
    except OSError:
        return False
    for name in names:
        path = os.path.join(model_dir, name)
        if name.startswith(model + _PART_MARK) and path != own_marker \
                and _marker_alive(path) and _marker_key(path) < own:
            return True
    return False


def _cancelled(cancel_check_cb) -> None:
    if cancel_check_cb and cancel_check_cb():
        raise VocalSeparationCancelled("Vocal separation cancelled.")


def _download_in_progress(model: str) -> "VocalSeparationError":
    return VocalSeparationError(
        f"Another download of the separation model '{model}' is in progress. "
        "Try again when it has finished.")


def _wait_for_other_downloads(model: str, cancel_check_cb) -> None:
    deadline = time.monotonic() + DOWNLOAD_WAIT_SECONDS
    while _other_live_download(MODEL_DIR, model):
        _cancelled(cancel_check_cb)
        if time.monotonic() >= deadline:
            raise _download_in_progress(model)
        time.sleep(1.0)


def _load_with_download_guard(model: str, load, cancel_check_cb=None, fetch=None) -> None:
    """Runs load() (which may download `model` into MODEL_DIR), keeping a
    truncated file from ever surviving under the final name and never
    deleting a complete one. One download per model at a time, across
    threads (a lock) and processes (markers). `fetch`, if given, only downloads: a
    pinned model is checked after it and before load() unpickles anything."""
    with _download_locks_guard:
        lock = _download_locks.setdefault(model, threading.Lock())
    deadline = time.monotonic() + DOWNLOAD_WAIT_SECONDS
    while not lock.acquire(timeout=1.0):
        _cancelled(cancel_check_cb)
        if time.monotonic() >= deadline:
            raise _download_in_progress(model)
    try:
        final = os.path.join(MODEL_DIR, model)
        while True:
            _wait_for_other_downloads(model, cancel_check_cb)
            sweep_interrupted_downloads(MODEL_DIR, model)
            if os.path.isfile(final) and not _checkpoint_ok(final):
                _remove(final)  # left by an older cancelled download, no marker
            if os.path.isfile(final):
                _require_pinned(model)
                load()
                return
            os.makedirs(MODEL_DIR, exist_ok=True)
            marker = os.path.join(
                MODEL_DIR, f"{model}{_PART_MARK}{os.getpid()}-{uuid.uuid4().hex[:8]}")
            _active_markers.add(marker)
            try:
                with open(marker, "w", encoding="utf-8") as fh:
                    json.dump({"pid": os.getpid(), "start": _process_start(os.getpid())}, fh)
                if _earlier_live_marker(MODEL_DIR, model, marker):
                    continue  # two processes raced to start; the earlier one downloads
                try:
                    if fetch is not None:
                        fetch()
                        if os.path.isfile(final) and _checkpoint_ok(final):
                            _require_pinned(model)
                    load()
                    _require_pinned(model)
                    if os.path.isfile(final) and not _checkpoint_ok(final):
                        raise VocalSeparationError(
                            f"audio-separator model '{model}' downloaded incompletely; try again.")
                except BaseException:
                    if os.path.isfile(final) and not _checkpoint_ok(final) \
                            and not _other_live_download(MODEL_DIR, model, marker):
                        _remove(final)
                    raise
                return
            finally:
                _active_markers.discard(marker)
                _remove(marker)
    finally:
        lock.release()


# dynaudnorm, not loudnorm: it levels frame by frame (150 ms frames, gain smoothed over
# five of them, so a whisper after a scream is lifted within a second) and caps the gain
# at 8x, so a silent stretch is not pumped up into something the speech detector takes
# for speech. loudnorm's single-pass mode also levels but has no gain cap, resamples to
# 192 kHz internally and is the slower of the two; its accurate mode is one linear gain
# for the whole file, which cannot bring a whisper up to a scream.
LEVEL_FILTER = "dynaudnorm=f=150:g=5:p=0.9:m=8"
# A multi-hour episode decodes in minutes; this only stops a hung ffmpeg.
LEVEL_TIMEOUT_SECONDS = 2 * 3600


class AudioLevelingUnavailable(RuntimeError):
    """ffmpeg is missing or failed; the message is a plain note for the job result."""


class AudioLevelingCancelled(RuntimeError):
    pass


# 16 kHz mono 16-bit PCM, with a tenth extra and room for the WAV header.
_LEVELLED_BYTES_PER_SECOND = 16000 * 2 * 1.1
_LEVELLED_SLACK_BYTES = 64 * 1024 * 1024


def _space_problem(src_path: str, out_path: str):
    """A plain note when the folder `out_path` goes in is short of room for the copy
    (about 115 MB per hour of audio), else None. A length ffprobe cannot read is not a
    reason to skip: only the slack is then required."""
    import media_inspect
    try:
        seconds = float((media_inspect.run_ffprobe(src_path, timeout=30).get("format") or {})
                        .get("duration") or 0.0)
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(out_path))).free
    except Exception:
        return None
    if free < seconds * _LEVELLED_BYTES_PER_SECOND + _LEVELLED_SLACK_BYTES:
        return "There was not enough free disk space for the levelled copy, so the original audio was used."
    return None


def level_audio(src_path: str, out_path: str, cancel=None,
                timeout: float = LEVEL_TIMEOUT_SECONDS, own_group: bool = True) -> str:
    """Writes a levelled 16 kHz mono copy of `src_path` at `out_path` (the stored audio is
    never touched) and returns `out_path`. Raises AudioLevelingUnavailable when ffmpeg is
    missing, cannot start, fails, or the disk is short of room, and AudioLevelingCancelled
    when `cancel()` turns true; either way no partial file is left behind.

    `own_group=False` for a caller that is a kill_whole_tree job worker: ffmpeg then stays
    in the worker's process group, so a cancel or kill of the worker takes it too (see
    lib.proc.run_captured). Anywhere else it runs in a group of its own and is killed on
    `cancel`/timeout."""
    import video_export
    from lib import proc
    if shutil.which("ffmpeg") is None:
        raise AudioLevelingUnavailable("ffmpeg was not found, so the audio was not levelled.")
    problem = _space_problem(src_path, out_path)
    if problem:
        raise AudioLevelingUnavailable(problem)
    cmd = ["ffmpeg", "-y", *video_export.local_input(), "-i", src_path, "-vn",
           "-af", LEVEL_FILTER, "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", out_path]
    try:
        run = proc.run_captured(cmd, timeout=timeout, cancel=cancel, own_group=own_group)
    except OSError:
        # On PATH but not startable (not executable, a broken install).
        _remove(out_path)
        raise AudioLevelingUnavailable(
            "ffmpeg could not be started, so the audio was not levelled.") from None
    except BaseException:
        _remove(out_path)
        raise
    if run.cancelled:
        _remove(out_path)
        raise AudioLevelingCancelled()
    if run.timed_out or run.returncode != 0 or not os.path.exists(out_path):
        _remove(out_path)
        raise AudioLevelingUnavailable("ffmpeg could not level the audio, so the original was used.")
    return out_path


class VocalSeparationError(RuntimeError):
    """Raised when a separation backend isn't installed, or separation
    itself fails, so callers can show a clear message instead of a raw
    import error or an unrelated-looking traceback from deep inside it."""


class VocalSeparationCancelled(VocalSeparationError):
    """Raised by _separate_vocals_chunked when cancel_check_cb() returns
    True before a chunk starts -- a distinct type from a real failure,
    so a caller can report a clean "cancelled" outcome instead of
    "vocal separation failed", and so separate_vocals() below never
    treats a cancel as a reason to try the next backend."""


def _device_kind(device) -> str:
    """"gpu" or "cpu" from a torch device (or its string); "" if unknown."""
    text = str(device or "").lower()
    if not text:
        return ""
    return "gpu" if text.startswith(("cuda", "mps")) else "cpu"


def separate_vocals(audio_path: str, out_path: str, backend: str = "auto",
                    progress_cb=None, cancel_check_cb=None,
                    use_gpu=None, event_cb=None) -> str:
    """Writes just the vocals of audio_path to out_path and returns
    out_path, using Mel-Band RoFormer through audio-separator.

    backend: a SEPARATION_MODELS key, or one of DEFAULT_SEPARATION_NAMES for
    separation_model()'s choice. "demucs" is among those: a title, series
    default or saved profile written while Demucs existed can still hold it,
    and must keep running.

    progress_cb, if given, is called with a 0..1 fraction as separation
    proceeds chunk by chunk. cancel_check_cb, if given, is checked
    before each chunk starts; a True result raises VocalSeparationCancelled.

    use_gpu=False makes audio-separator refuse (None leaves the library's own
    choice). event_cb(event, value), if given, reports "loading" (the
    backend name, before the model is downloaded/loaded, which cannot report
    progress) and "device" ("gpu" or "cpu", once the model is loaded)."""
    model = separation_model(backend)  # an unknown name fails before anything else
    run = _BACKENDS["audio_separator"]
    if _kept_separator is None or _kept_separator[0] != model:   # a kept one is already on the card
        memory_headroom.check_separation(use_gpu)
    return run(audio_path, out_path, model=model, progress_cb=progress_cb,
               cancel_check_cb=cancel_check_cb, use_gpu=use_gpu, event_cb=event_cb)


def separation_model(backend: str = "auto") -> str:
    """The checkpoint a run with this backend name loads. A default name picks FV4 when it is
    on disk, else the original when that is (a PC that separated before keeps working with no
    download, offline too), else FV4, which the run then downloads. KeyError for an unknown name."""
    if backend not in DEFAULT_SEPARATION_NAMES:
        return SEPARATION_MODELS[backend]
    for model in (MEL_ROFORMER_FV4_MODEL, MEL_ROFORMER_VOCAL_MODEL):
        if _checkpoint_ok(os.path.join(MODEL_DIR, model)):
            return model
    return MEL_ROFORMER_FV4_MODEL


def download_separation_model(model: str, cancel_check_cb=None) -> None:
    """Fetches `model` (and its config) into MODEL_DIR without loading it, under the same
    guard as a run's first-use download."""
    try:
        from audio_separator.separator import Separator
    except ImportError as exc:
        raise VocalSeparationError(
            "Mel-Band RoFormer vocal separation needs: pip install audio-separator") from exc
    separator = Separator(model_file_dir=MODEL_DIR)
    _load_with_download_guard(model, lambda: separator.download_model_and_data(model),
                              cancel_check_cb=cancel_check_cb)


# Set only inside a warm transcription worker (jobs/warm_worker.py): the
# separator stays loaded after a call that succeeded, for the
# worker's next job, instead of being built and freed per call.
keep_separator_loaded = False
_kept_separator: tuple[str, Any] | None = None   # (model file name, Separator)


def _take_kept_separator(model: str, work_dir: str):
    """The kept separator for `model`, now writing into work_dir, or None.
    Taken out of the slot: only a call that succeeds puts it back."""
    global _kept_separator
    kept, _kept_separator = _kept_separator, None
    if kept is None or kept[0] != model:
        return None
    separator = kept[1]
    # The model instance copies the Separator's output folder at load and writes its stems
    # there; audio-separator moves both itself when it separates into a temporary folder.
    separator.output_dir = work_dir
    separator.model_instance.output_dir = work_dir
    return separator


def _free_cached_gpu_memory() -> None:
    import gc
    import sys
    gc.collect()
    torch = sys.modules.get("torch")
    try:
        if torch is not None and torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass  # a broken CUDA install must not fail the separation that just finished


def separate_vocals_audio_separator(audio_path: str, out_path: str,
                                     model: str = MEL_ROFORMER_VOCAL_MODEL,
                                     progress_cb=None, cancel_check_cb=None,
                                     use_gpu=None, event_cb=None) -> str:
    """Mel-Band RoFormer via audio-separator. Downloads the model once
    (to MODEL_DIR) on first use. The model is
    loaded once and reused across every chunk, not reloaded per chunk.
    use_gpu=False is refused: the library cannot be told to stay on the CPU."""
    try:
        from audio_separator.separator import Separator
    except ImportError as exc:
        raise VocalSeparationError(
            "Mel-Band RoFormer vocal separation needs: pip install audio-separator") from exc
    if use_gpu is False:
        # Separator picks CUDA/MPS itself whenever torch reports one and has no
        # constructor argument to stay on the CPU, so refuse rather than use the GPU.
        raise VocalSeparationError(
            "audio-separator can't be limited to the CPU here. Turn GPU on to separate vocals.")

    global _kept_separator
    work_dir = tempfile.mkdtemp(prefix="baihe_separator_", dir=os.path.dirname(out_path) or None)
    separator: Any = None  # reassigned in finally so the model can be freed
    keep = False
    try:
        separator = _take_kept_separator(model, work_dir)
        if separator is None and event_cb:
            event_cb("loading", "audio_separator")
        try:
            if separator is None:
                separator = Separator(output_dir=work_dir, model_file_dir=MODEL_DIR,
                                      output_single_stem="Vocals",
                                      # Half precision on a GPU halves the time at the same
                                      # overlap and scored the same as float32 against the
                                      # reference on the V100; audio-separator ignores it on a CPU.
                                      use_autocast=True)
                _load_with_download_guard(
                    model, lambda: separator.load_model(model_filename=model),
                    cancel_check_cb=cancel_check_cb,
                    fetch=lambda: separator.download_model_and_data(model))
        except VocalSeparationError:
            raise  # a cancel or the guard's own message: not a model-load failure
        except Exception as exc:
            from engine_backends import shared
            raise VocalSeparationError(
                f"audio-separator failed to load model '{model}': "
                f"{shared.redact_secrets(str(exc))}") from exc
        if event_cb:
            event_cb("device", _device_kind(getattr(separator, "torch_device", None)))

        def _process_chunk(chunk_path, chunk_out_path):
            try:
                outputs = separator.separate(chunk_path)
            except Exception as exc:
                raise VocalSeparationError(
                    f"audio-separator failed to separate '{chunk_path}': {exc}") from exc
            vocals = [f for f in outputs if "vocal" in os.path.basename(f).lower()] or list(outputs)
            if not vocals:
                raise VocalSeparationError(f"audio-separator model '{model}' wrote no vocals stem.")
            # Newer audio-separator returns full paths, older ones names in output_dir.
            produced = vocals[0] if os.path.isabs(vocals[0]) else os.path.join(work_dir, vocals[0])
            shutil.move(produced, chunk_out_path)

        _separate_vocals_chunked(audio_path, out_path, _process_chunk,
                                 progress_cb=progress_cb, cancel_check_cb=cancel_check_cb)
        keep = keep_separator_loaded
        return out_path
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        if keep:
            _kept_separator = (model, separator)
        # Torch keeps the separator's blocks cached after it is gone, and the Whisper load that
        # follows in this process does not share that cache, so both would sit on the card.
        separator = None
        _free_cached_gpu_memory()


def _separate_vocals_chunked(audio_path: str, out_path: str, process_chunk_fn,
                             chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
                             overlap_seconds: float = DEFAULT_CHUNK_OVERLAP_SECONDS,
                             progress_cb=None, cancel_check_cb=None):
    """Splits audio_path into overlapping windows, runs process_chunk_fn
    (a backend-specific "separate this one chunk file" call) on each in
    turn, and recombines the results into out_path with a short linear
    crossfade at each boundary.

    process_chunk_fn(chunk_in_path, chunk_out_path) must write that
    chunk's separated vocals to chunk_out_path; its own exceptions (a
    real separation failure) propagate up unchanged.

    A short file (<= chunk_seconds) still goes through this same path as
    a single chunk, so progress/cancel behave uniformly regardless of
    length rather than needing a separate no-chunking branch.

    Uses soundfile (not torchaudio) for the plain-WAV reads/writes here,
    same reasoning as diarize()'s torchaudio workaround: no compiled-per-FFmpeg-version DLLs.
    """
    import audio_extract
    with audio_extract.sndfile_readable(audio_path) as readable:
        return _separate_readable(readable, out_path, process_chunk_fn, chunk_seconds,
                                  overlap_seconds, progress_cb, cancel_check_cb)


def _separate_readable(audio_path, out_path, process_chunk_fn, chunk_seconds, overlap_seconds,
                       progress_cb, cancel_check_cb):
    import soundfile as sf

    info = sf.info(audio_path)
    total_samples, in_sr = info.frames, info.samplerate
    window = max(1, int(chunk_seconds * in_sr))
    overlap = max(0, min(int(overlap_seconds * in_sr), window - 1))
    step = window - overlap

    starts = [s for s in range(0, max(total_samples, 1), step) if s < total_samples] or [0]

    work_dir = tempfile.mkdtemp(prefix="baihe_vocalsep_chunks_")
    # Written beside out_path and renamed at the end, so a cancel or failure
    # never leaves a partial vocals file where a later read would take it as done.
    part_path = os.path.join(os.path.dirname(out_path) or ".", ".part-" + os.path.basename(out_path))
    out = None
    try:
        waveform, _ = sf.read(audio_path, dtype="float32", always_2d=True)
        # Only the last chunk is held back for the next crossfade; everything
        # before it is written out as it finishes. Growing one array chunk by
        # chunk recopied all of it each time: hundreds of copies of a 2 GB
        # array on a two-hour stream.
        tail, out_sr = None, None
        n_chunks = len(starts)
        for i, start in enumerate(starts):
            if cancel_check_cb and cancel_check_cb():
                raise VocalSeparationCancelled("Vocal separation was cancelled.")
            end = min(start + window, total_samples)
            chunk_in = os.path.join(work_dir, f"chunk_{i:04d}_in.wav")
            chunk_out = os.path.join(work_dir, f"chunk_{i:04d}_out.wav")
            sf.write(chunk_in, waveform[start:end], in_sr)
            process_chunk_fn(chunk_in, chunk_out)
            chunk_vocals, chunk_sr = sf.read(chunk_out, dtype="float32", always_2d=True)
            if out is None or tail is None or out_sr is None:
                tail, out_sr = chunk_vocals, chunk_sr
                out = sf.SoundFile(part_path, "w", samplerate=out_sr, channels=tail.shape[1])
            else:
                joined = _crossfade_append(tail, chunk_vocals, int(overlap_seconds * out_sr))
                done = len(joined) - len(chunk_vocals)
                out.write(joined[:done])
                tail = joined[done:]
            if progress_cb:
                progress_cb((i + 1) / n_chunks)
        if out is None or tail is None:
            raise VocalSeparationError("Vocal separation produced no audio.")
        out.write(tail)
        out.close()
        out = None
        os.replace(part_path, out_path)
    finally:
        if out is not None:
            out.close()
        if os.path.exists(part_path):
            os.remove(part_path)
        shutil.rmtree(work_dir, ignore_errors=True)


def _crossfade_append(prev, nxt, overlap_samples: int):
    """Appends nxt onto prev, linearly crossfading the last
    overlap_samples of prev with the first overlap_samples of nxt so a
    chunk boundary isn't an audible seam. overlap_samples is clamped to
    what both arrays can actually provide (e.g. a short final chunk)."""
    import numpy as np
    overlap_samples = max(0, min(overlap_samples, len(prev), len(nxt)))
    if overlap_samples == 0:
        return np.concatenate([prev, nxt], axis=0)
    fade_out = np.linspace(1.0, 0.0, overlap_samples, dtype=np.float32).reshape(-1, 1)
    fade_in = 1.0 - fade_out
    blended = prev[-overlap_samples:] * fade_out + nxt[:overlap_samples] * fade_in
    return np.concatenate([prev[:-overlap_samples], blended, nxt[overlap_samples:]], axis=0)


_BACKENDS = {"audio_separator": separate_vocals_audio_separator}
