"""
diarize.py -- speaker diarization: figures out WHO is speaking when, so
lines can be grouped by character. Uses pyannote.audio, which needs:

  1. `pip install pyannote.audio soundfile`
  2. A free Hugging Face account + token: https://huggingface.co/settings/tokens
  3. Accepting the model terms at:
     https://huggingface.co/pyannote/speaker-diarization-community-1
     (and, as a fallback if that can't load,
     https://huggingface.co/pyannote/speaker-diarization-3.1)

This requires internet access on YOUR machine (to download the model
the first time) and works better with a GPU, but runs on CPU too --
just slower.

pyannote.audio 4.x needs Python 3.10+. Its pipeline(audio) call also
returns a different result type than 3.x -- see the getattr() in
diarize() below for why that's handled rather than assumed away.

diarize() pre-loads the audio with soundfile.read() and passes pyannote
a {"waveform", "sample_rate"} dict rather than a bare file path -- a
bare path makes pyannote.audio 4.x decode it through torchcodec, which
this app never installs. soundfile (libsndfile-based) reads it instead:
audio_path is usually this app's own normalized audio.wav, but an uploaded
.m4a is stored as it came, so audio_extract.sndfile_readable decodes anything
that is not wav/flac first; soundfile then reads it with no
compiled-per-FFmpeg-version binary of its own -- unlike torchcodec, and
more robust on Windows than pinning torchaudio to an older release would
be, since torchaudio's own audio-loading path is being phased out
upstream. word_align.py's separate, legitimate use of torchaudio (for
Meta's MMS forced-alignment model, which needs the real thing) is
untouched.
"""

from lib import clock
import json
import os
import time
from typing import Literal, Optional, overload

SPEAKER_MODELS = ("pyannote", "nemotron")
DIARIZATION_MODELS = ("pyannote/speaker-diarization-community-1",
                      "pyannote/speaker-diarization-3.1")
# The 3.1 pipeline also loads this separate gated repo, whose terms are accepted on its own page: a token
# that opened 3.1 alone still fails the fallback run.
GATED_MODELS = DIARIZATION_MODELS + ("pyannote/segmentation-3.0",)
TURNS_FILE = "diarization_turns.json"
CONFIDENCE_BIN_SECONDS = 0.1
# A line whose speaker the model was less sure of than this is left blank: a blank
# label is quick to fill in, a wrong one is easy to miss. Tuned only on three
# hand-labelled titles that share the same two voices.
SPEAKER_CONFIDENCE_CUTOFF = 0.8


class NoPipelineReturned(RuntimeError):
    """pyannote 3.x catches Hugging Face's refusal (bad token, terms not
    accepted), prints it and returns None instead of raising."""


def _from_pretrained(Pipeline, model: str, hf_token: str):
    try:
        # pyannote.audio 3.1+ renamed this kwarg from use_auth_token to
        # token (following huggingface_hub's own rename) and newer
        # releases reject use_auth_token outright with a TypeError rather
        # than just deprecation-warning on it.
        return Pipeline.from_pretrained(model, token=hf_token)
    except TypeError:
        # Older pyannote.audio installs (pre-3.1) don't accept `token`
        # either -- fall back to the name they actually expect.
        return Pipeline.from_pretrained(model, use_auth_token=hf_token)


def load_pipeline(hf_token: str):
    """(pipeline, model_name): community-1 first, 3.1 if it can't load --
    e.g. an older pyannote.audio that predates it, or its terms not
    accepted on this Hugging Face account yet. Raises the last error if
    neither loads."""
    from pyannote.audio import Pipeline
    from lib import model_offline
    first_error: Exception | None = None
    last_error: Exception | None = None
    # Offline (a run started away from the PC) there is no fallback: 3.1
    # pulls in two more repos, which would be a download.
    for model in DIARIZATION_MODELS[:1] if model_offline.active() else DIARIZATION_MODELS:
        try:
            pipeline = _from_pretrained(Pipeline, model, hf_token)
            if pipeline is not None:  # 3.x returns None instead of raising on a gated model
                return pipeline, model
            last_error = NoPipelineReturned(f"{model} returned no pipeline (terms not accepted?)")
        except Exception as exc:
            last_error = exc
        first_error = first_error or last_error
    if model_offline.active():
        raise RuntimeError(model_offline.NOT_DOWNLOADED_MESSAGE) from last_error
    if last_error is None:
        raise RuntimeError("DIARIZATION_MODELS is empty")
    if first_error is not last_error and last_error.__cause__ is None:
        # The first model's failure is usually the one to fix (its terms not
        # accepted); chained, it reaches the server log with the traceback.
        raise last_error from first_error
    raise last_error


def validate_speaker_hints(num_speakers=None, min_speakers=None, max_speakers=None):
    """Checks the speaker-count hints and returns the cleaned
    (num_speakers, min_speakers, max_speakers), each None when unset.
    0/None means "not set" for all three (0 is the existing "auto-detect"
    value for the exact count). An exact count and a range are mutually
    exclusive -- pyannote lets num_speakers override the range, so
    accepting both would silently ignore half of what the user typed.
    Raises ValueError with a plain-English message on a bad combination."""
    num = int(num_speakers) if num_speakers else None
    lo = int(min_speakers) if min_speakers else None
    hi = int(max_speakers) if max_speakers else None
    for name, value in (("Exact speaker count", num), ("Minimum speakers", lo),
                        ("Maximum speakers", hi)):
        if value is not None and value < 1:
            raise ValueError(f"{name} must be at least 1.")
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("Minimum speakers can't be more than maximum speakers.")
    if num is not None and (lo is not None or hi is not None):
        raise ValueError("Use either an exact speaker count or a min/max range, not both.")
    return num, lo, hi


def _cuda_has_kernels() -> bool:
    """False when torch sees a CUDA card its build has no kernels for. A cu128
    torch 2.11 on a Volta card reports CUDA as available, but its cuDNN 9.19
    refuses SM < 7.5 and the first touch of cuDNN raises (the cu126 build keeps
    cuDNN 9.10 and works)."""
    import re
    import torch
    try:
        archs = torch.cuda.get_arch_list()
        ptx = [int(m.group(1)) for m in (re.match(r"compute_([0-9]+)", a) for a in archs) if m]
        for i in range(torch.cuda.device_count()):
            major, minor = torch.cuda.get_device_capability(i)
            if f"sm_{major}{minor}" not in archs and not any(p <= major * 10 + minor for p in ptx):
                return False
    except Exception:
        # Unknown is not "unsupported": the move's own fallback still covers a real failure.
        return True
    return True


def select_device(use_gpu: bool = False) -> str:
    """Returns "cuda" when use_gpu is on and torch sees a CUDA device its
    build can run on, else "cpu". Never raises -- a torch without CUDA
    support means CPU."""
    if not use_gpu:
        return "cpu"
    try:
        import torch
        return "cuda" if torch.cuda.is_available() and _cuda_has_kernels() else "cpu"
    except Exception:
        return "cpu"


def _place_pipeline(pipeline, use_gpu: bool) -> str:
    """Moves the loaded pyannote pipeline onto the GPU when
    use_gpu is on and CUDA is available. pyannote's own docs require an
    explicit pipeline.to(torch.device("cuda")); without it the pipeline
    stays on CPU even inside a job tagged gpu_touching. Returns the device
    actually used ("cuda" or "cpu"), falling back to "cpu" (logged) if the
    move itself fails."""
    device = select_device(use_gpu)
    if device == "cpu":
        if use_gpu:
            _log_gpu_without_kernels()
        return "cpu"
    try:
        import torch
        pipeline.to(torch.device(device))
    except Exception as exc:
        import applog
        applog.get_logger().error(f"diarization: moving pyannote to {device} failed, "
                                  f"running on CPU instead: {exc}")
        # A move that died part-way leaves some models on the GPU; the CPU run
        # would then mix devices.
        try:
            pipeline.to(torch.device("cpu"))
        except Exception:
            pass
        return "cpu"
    return device


def _log_gpu_without_kernels() -> None:
    try:
        import torch
        if not (torch.cuda.is_available() and not _cuda_has_kernels()):
            return
    except Exception:
        return
    import applog
    applog.get_logger().error("diarization: this PyTorch build has no kernels for your GPU, "
                              "running on CPU instead (Diagnostics > GPU PyTorch)")


# Auto detection on a long clip that finds this few speakers is usually an
# undercount: pyannote's clustering merges minor speakers, and loosening it
# enough to find them took 78x longer, so the cheap fix is typing the count.
FEW_SPEAKERS_MAX = 2
FEW_SPEAKERS_MIN_SECONDS = 180.0
FEW_SPEAKERS_NOTICE = "Found {found} speaker{plural}. If the audio has more, try raising the speaker count."


def clip_seconds(frames: int, sample_rate: int, segments) -> float:
    """Clip length from the decoded audio; the last turn's end only when the
    sample rate or frame count is unusable."""
    if frames and sample_rate and sample_rate > 0:
        return frames / sample_rate
    return max((g["end"] for g in segments), default=0.0)


def few_speakers_notice(segments, audio_seconds: float, hints: dict) -> Optional[str]:
    """The suggestion to type a speaker count, or None. Only automatic runs
    (no count or range typed) on audio of several minutes qualify."""
    if any(hints.get(k) for k in ("num_speakers", "min_speakers", "max_speakers")):
        return None
    if audio_seconds < FEW_SPEAKERS_MIN_SECONDS:
        return None
    found = len({seg["speaker"] for seg in segments})
    if found < 1 or found > FEW_SPEAKERS_MAX:
        return None
    return FEW_SPEAKERS_NOTICE.format(found=found, plural="" if found == 1 else "s")


def _run_pipeline(pipeline, audio, hints: dict, on_progress=None):
    """Calls the pipeline, passing pyannote's progress hook when on_progress
    is given. Progress is capped below 1.0 (the job isn't done until its
    result is applied) and never moves backwards across pyannote's steps. A
    pyannote without hook support is simply run without one."""
    if on_progress is None:
        return pipeline(audio, **hints)
    best = [0.08]

    def hook(step_name, step_artifact=None, file=None, total=None, completed=None, **_):
        try:
            label = str(step_name).replace("_", " ")
            if total and completed is not None and total > 0:
                frac = 0.08 + 0.87 * min(max(float(completed) / float(total), 0.0), 1.0)
                best[0] = max(best[0], frac)
                msg = f"Detecting speakers: {label} ({int(completed)} of {int(total)})"
            else:
                msg = f"Detecting speakers: {label}"
            on_progress(min(best[0], 0.95), msg)
        except Exception:
            pass  # progress is cosmetic; it must never fail the run

    try:
        return pipeline(audio, hook=hook, **hints)
    except TypeError as exc:
        if "hook" not in str(exc):
            raise
        return pipeline(audio, **hints)


NO_PYANNOTE_NOTICE = ("Speaker detection needs the pyannote.audio package. Install it in "
                      "Diagnostics > Packages.")
NO_TOKEN_NOTICE = ("Speaker detection needs a Hugging Face token. Add one in Settings (Which engine "
                   "does what > Hugging Face), and accept the speaker model's terms on the "
                   "Hugging Face page.")
# huggingface_hub's errors for a refused token or unaccepted terms; matched by
# name so this module needn't import huggingface_hub.
_HF_ACCESS_ERRORS = {"GatedRepoError", "RepositoryNotFoundError"}


def _hf_access_refused(exc) -> bool:
    """True when `exc` (or anything it was raised from or while handling) is
    Hugging Face refusing the token or the model's terms. Its own text names
    the model's URL."""
    seen, todo = set(), [exc]
    while todo:
        exc = todo.pop()
        if exc is None or id(exc) in seen:
            continue
        seen.add(id(exc))
        if isinstance(exc, NoPipelineReturned) or any(
                c.__name__ in _HF_ACCESS_ERRORS for c in type(exc).__mro__):
            return True
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if type(exc).__name__ == "HfHubHTTPError" and status in (401, 403):
            return True
        todo += [exc.__cause__, exc.__context__]
    return False
OOM_FALLBACK_MESSAGE = ("Speaker detection ran out of GPU memory and is running on CPU, "
                        "this will be slower")
# Past tense, fixed text: for a finished run's result.
OOM_FALLBACK_DONE_MESSAGE = ("Speaker detection ran out of GPU memory and ran on CPU, "
                             "which is slower.")
# The speaker model could not be moved onto the GPU at all (driver or CUDA
# build problem); the reason goes to the log, not into this fixed text.
PLACEMENT_FALLBACK_DONE_MESSAGE = ("Speaker detection ran on the CPU because the speaker "
                                   "model couldn't be moved to the GPU. This was slower than "
                                   "on the GPU.")


def is_cuda_oom(exc: BaseException) -> bool:
    """True for a CUDA out-of-memory failure: torch.cuda.OutOfMemoryError, or
    the plain RuntimeError older/other torch builds raise with the same text."""
    if type(exc).__name__ == "OutOfMemoryError":
        return True
    return isinstance(exc, RuntimeError) and "out of memory" in str(exc).lower()


def _free_gpu_memory() -> None:
    """Best effort: collect the dropped pipeline and hand cached CUDA blocks
    back so the CPU retry (and whatever else shares the card) can use them."""
    import gc
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


@overload
def diarize(audio_path: str, hf_token: str, num_speakers: int | None = None, *,
            return_model: Literal[True], return_embeddings: Literal[True], use_gpu: bool = False,
            min_speakers: int | None = None, max_speakers: int | None = None,
            run_info: dict | None = None, on_progress=None) -> tuple[list[dict], str, dict]: ...
@overload
def diarize(audio_path: str, hf_token: str, num_speakers: int | None = None, return_model: bool = False,
            return_embeddings: bool = False, use_gpu: bool = False,
            min_speakers: int | None = None, max_speakers: int | None = None,
            run_info: dict | None = None, on_progress=None) -> list[dict] | tuple: ...
def diarize(audio_path: str, hf_token: str, num_speakers: int | None = None, return_model: bool = False,
           return_embeddings: bool = False, use_gpu: bool = False,
           min_speakers: int | None = None, max_speakers: int | None = None, run_info: dict | None = None,
           on_progress=None) -> list[dict] | tuple:
    """
    Returns a list of {"start": float, "end": float, "speaker": str}
    covering who spoke when, e.g. "SPEAKER_00", "SPEAKER_01", ... --
    or (segments, model_name) with return_model=True, or additionally
    (..., embeddings) with return_embeddings=True too -- see
    extract_speaker_embeddings() below. Both extra flags default off, so
    every existing call keeps its exact current return shape.

    use_gpu: place the pipeline on CUDA when available.
    min_speakers/max_speakers: a speaker-count range passed to
    pyannote's own min_speakers/max_speakers; mutually exclusive with
    num_speakers (validate_speaker_hints). run_info: an optional dict this
    fills with {"device": "cuda"|"cpu"}, the device actually used, plus
    "fell_back_to_cpu": True, "fallback_kind" ("oom" or "placement") and
    "fallback_reason" (short, only after a fallback; secrets redacted). A CUDA
    out-of-memory during the run is retried once on CPU (loudly, via on_progress and the log); the device selection is
    otherwise unchanged. If the CPU retry fails too, RuntimeError.
    on_progress: optional on_progress(fraction 0-1, message), called as the
    stages change and (where pyannote's hook reports it) as each step advances.
    """
    _say = on_progress or (lambda frac, message: None)
    num_speakers, min_speakers, max_speakers = validate_speaker_hints(
        num_speakers, min_speakers, max_speakers)
    _say(0.02, "Loading speaker model...")
    pipeline, model = load_pipeline(hf_token)
    device = _place_pipeline(pipeline, use_gpu)
    if run_info is not None:
        run_info["device"] = device
        if device == "cpu" and use_gpu and select_device(use_gpu) == "cuda":
            run_info.update(fell_back_to_cpu=True, fallback_kind="placement",
                            fallback_reason="Couldn't move the speaker model to the GPU")
    import applog
    applog.get_logger().info(f"diarization: running {model} on {device}")
    import torch
    waveform, sample_rate = _read_waveform(audio_path)
    frame_count = (getattr(waveform, "shape", None) or (0,))[0]
    waveform = torch.from_numpy(waveform.T)  # (frames, channels) -> (channels, frames)
    hints = {"num_speakers": num_speakers}
    if min_speakers is not None:
        hints["min_speakers"] = min_speakers
    if max_speakers is not None:
        hints["max_speakers"] = max_speakers
    audio = {"waveform": waveform, "sample_rate": sample_rate}
    _say(0.08, "Detecting speakers...")
    oom_reason = None
    try:
        result = _run_pipeline(pipeline, audio, hints, on_progress)
    except Exception as exc:
        if device != "cuda" or not is_cuda_oom(exc):
            raise
        from engine_backends.shared import redact_secrets
        oom_reason = redact_secrets(f"{type(exc).__name__}: {exc}")[:200]
    if oom_reason is not None:
        # Retried outside the except block so the failed run's traceback no
        # longer pins the GPU pipeline in memory.
        pipeline = None
        _free_gpu_memory()
        applog.get_logger().error(f"diarization: {OOM_FALLBACK_MESSAGE} ({oom_reason})")
        if run_info is not None:
            run_info.update(device="cpu", fell_back_to_cpu=True, fallback_kind="oom",
                            fallback_reason=oom_reason)
        _say(0.08, OOM_FALLBACK_MESSAGE)

        def cpu_progress(frac, message):
            _say(frac, f"Running on CPU (out of GPU memory, slower). {message}")
        try:
            pipeline, model = load_pipeline(hf_token)  # loads on CPU; never moved to the GPU
            result = _run_pipeline(pipeline, audio, hints, cpu_progress if on_progress else None)
        except Exception as cpu_exc:
            raise RuntimeError(
                "Speaker detection ran out of GPU memory and the retry on CPU failed too: "
                + redact_secrets(f"{type(cpu_exc).__name__}: {cpu_exc}")[:200]) from cpu_exc
    # pyannote.audio 4.x's pipeline(audio) returns a DiarizeOutput dataclass
    # (its .speaker_diarization attribute holds the actual Annotation)
    # instead of an Annotation directly, so .itertracks() would otherwise
    # break on 4.x with an AttributeError. 3.x's plain Annotation has no
    # such attribute, so this falls through to using it directly.
    annotation = result.speaker_diarization if hasattr(result, "speaker_diarization") else result

    segments = []
    for turn, _, speaker in annotation.itertracks(yield_label=True):
        segments.append({"start": turn.start, "end": turn.end, "speaker": speaker})

    if run_info is not None:
        # The decoded waveform is the real length; the last turn's end undercounts a clip
        # that ends in silence, which could drop it below the notice's minimum.
        notice = few_speakers_notice(segments, clip_seconds(frame_count, sample_rate, segments), hints)
        if notice:
            run_info["few_speakers_notice"] = notice

    if not return_embeddings:
        return (segments, model) if return_model else segments
    embeddings = extract_speaker_embeddings(result, annotation)
    return (segments, model, embeddings) if return_model else (segments, embeddings)


def _try_nemotron(audio_path, num_speakers, options, result_queue, run_info):
    """The worker result for a Nemotron run, or None to use pyannote. The owner's rule:
    pyannote runs only when Nemotron isn't available on this PC (a package or the
    model is missing), with the reason in run_info. A typed speaker count or range
    doesn't switch to pyannote: Nemotron can't take one, so an exact count is applied
    when the result is saved (apply_diarization_result, which knows the series) and a
    range is reported as not used. Any other Nemotron failure fails the run."""
    if options.get("backend") != "nemotron":
        return None
    from engine_backends.shared import redact_secrets
    from jobs import process_worker
    from diarization import diarize_nemotron
    use_gpu = bool(options.get("use_gpu"))
    progress = lambda frac, message: process_worker.report_progress(result_queue, frac, message)
    cpu_fallback, oom_reason = {}, None
    try:
        turns, prints = diarize_nemotron.diarize(audio_path, use_gpu=use_gpu, on_progress=progress)
    except diarize_nemotron.NemotronUnavailable as exc:
        run_info["backend_fallback_reason"] = redact_secrets(str(exc))[:200]
        return None
    except Exception as exc:
        if not (use_gpu and is_cuda_oom(exc)):
            raise
        oom_reason = redact_secrets(f"{type(exc).__name__}: {exc}")[:200]
    if oom_reason is not None:
        # Retried outside the except block so the failed run's traceback no longer
        # pins the GPU model in memory. Nemotron reads the whole file in one pass,
        # so a long file can outgrow a small card where the CPU still copes.
        import applog
        _free_gpu_memory()
        applog.get_logger().error(f"diarization: {OOM_FALLBACK_MESSAGE} ({oom_reason})")
        progress(0.08, OOM_FALLBACK_MESSAGE)
        turns, prints = diarize_nemotron.diarize(audio_path, use_gpu=False, on_progress=progress)
        use_gpu = False
        cpu_fallback = {"fell_back_to_cpu": True, "fallback_kind": "oom", "fallback_reason": oom_reason}
    hint = None
    if not num_speakers and (options.get("min_speakers") or options.get("max_speakers")):
        found = len({t["speaker"] for t in turns})
        hint = (f"Nemotron doesn't use a speaker range, so it was ignored; "
                f"Nemotron found {found} speaker{'' if found == 1 else 's'}.")
    # No turns is passed on as they are: applying them reports "no speech" and
    # leaves the lines' speakers alone.
    return {"segments": turns, "model": diarize_nemotron.MODEL_LABEL, "embeddings": prints,
            "device": "cuda" if use_gpu else "cpu", "speaker_count_hint": hint, **cpu_fallback}


def _read_waveform(audio_path: str):
    import audio_extract
    import soundfile as sf
    with audio_extract.sndfile_readable(audio_path) as readable:
        return sf.read(readable, dtype="float32", always_2d=True)


def diarize_subprocess_worker(audio_path: str, hf_token: str, num_speakers, *rest):
    """Entry point for running diarize() in its own OS process,
    via job_launch.start_process_job() -- pyannote's pipeline(...)
    call is one opaque call with no cooperative-cancellation checkpoint
    of its own (unlike every other job type in this app, which checks
    is_cancel_requested() between discrete units of work), so a genuine
    stop needs a real OS process to terminate() rather than a thread.

    Must stay a plain, top-level, picklable function (multiprocessing
    has to pickle the target to hand it to the child process) and must
    only ever put plain-Python, already-JSON-safe values onto
    result_queue -- segments/model/embeddings are exactly what diarize()
    already returns, never a torch tensor or pyannote object, which
    couldn't cross the process boundary at all.

    Called as (audio_path, hf_token, num_speakers, result_queue) -- the
    original shape, still accepted -- or as
    (audio_path, hf_token, num_speakers, options, result_queue), where
    options is a plain dict with any of use_gpu/min_speakers/max_speakers.
    The result also carries "device", the device the
    pipeline actually ran on.
    """
    result_queue = rest[-1]
    options = rest[0] if len(rest) > 1 and isinstance(rest[0], dict) else {}
    try:
        from jobs import process_worker
        process_worker.start_own_process_group()
        run_info = {}
        started = time.monotonic()
        nemotron = _try_nemotron(audio_path, num_speakers, options, result_queue, run_info)
        if nemotron is not None:
            result_queue.put(("ok", {"fell_back_to_cpu": False, "fallback_reason": None,
                                     "fallback_kind": None, **nemotron,
                                     "seconds": time.monotonic() - started}))
            return
        if not hf_token:
            # Only a Nemotron run starts without a token; its fallback can't run.
            result_queue.put(("ok", {"failed_reason": "dependency_missing", "detail": (
                f"Nemotron speaker detection didn't run "
                f"({run_info.get('backend_fallback_reason') or 'no reason given'}), and pyannote "
                f"was skipped because no Hugging Face token is configured.")}))
            return
        segments, model, embeddings = diarize(
            audio_path, hf_token, num_speakers=num_speakers,
            return_model=True, return_embeddings=True,
            use_gpu=bool(options.get("use_gpu")), min_speakers=options.get("min_speakers"),
            max_speakers=options.get("max_speakers"), run_info=run_info,
            on_progress=lambda frac, message: process_worker.report_progress(
                result_queue, frac, message))
        result_queue.put(("ok", {"segments": segments, "model": model, "embeddings": embeddings,
                                 "device": run_info.get("device", "cpu"),
                                 "seconds": time.monotonic() - started,
                                 "fell_back_to_cpu": bool(run_info.get("fell_back_to_cpu")),
                                 "fallback_reason": run_info.get("fallback_reason"),
                                 "fallback_kind": run_info.get("fallback_kind"),
                                 "speaker_count_hint": run_info.get("few_speakers_notice"),
                                 "backend_fallback_reason": run_info.get("backend_fallback_reason")}))
    except ImportError as exc:
        from jobs import process_worker
        # Only a missing package: a mismatched install ("cannot import name X
        # from pyannote.core") must not tell the user to install it again.
        if not (isinstance(exc, ModuleNotFoundError)
                and exc.name in ("pyannote", "pyannote.audio")):
            result_queue.put(process_worker.error_item(exc))
            return
        # The plain sentence, not "No module named 'pyannote'"; the import
        # error still goes to the server log with the result.
        from engine_backends.shared import redact_secrets
        result_queue.put(("ok", {"failed_reason": "dependency_missing",
                                 "detail": NO_PYANNOTE_NOTICE,
                                 "import_error": redact_secrets(f"{type(exc).__name__}: {exc}")}))
    except Exception as exc:
        from jobs import process_worker
        if _hf_access_refused(exc):
            # The plain sentence, not huggingface_hub's text with the model's
            # URL in it; the error itself still goes to the server log.
            from engine_backends.shared import redact_secrets
            result_queue.put(("ok", {"failed_reason": "dependency_missing",
                                     "detail": NO_TOKEN_NOTICE,
                                     "access_error": redact_secrets(f"{type(exc).__name__}: {exc}")}))
            return
        result_queue.put(process_worker.error_item(exc))


def extract_speaker_embeddings(result, annotation) -> dict:
    """{speaker_label: [float, ...]} one voice fingerprint per
    detected speaker, from pyannote.audio 4.x's DiarizeOutput.speaker_embeddings
    -- {} on pyannote 3.x (no such attribute there) or if extraction fails
    for any reason, since this is a bonus signal for voice-match
    suggestions, never something a diarization run itself should fail
    over just because embeddings couldn't be read out.

    Written directly against pyannote's documented DiarizeOutput shape
    rather than checked against a real pyannote 4 install:
    speaker_embeddings is one row per speaker, in the same order
    annotation.labels() returns them in. Confirm this against a real run
    before relying on it.
    """
    raw = getattr(result, "speaker_embeddings", None)
    if raw is None:
        return {}
    try:
        labels = annotation.labels()
        return {label: [float(x) for x in raw[i]] for i, label in enumerate(labels)}
    except Exception:
        return {}


def assign_speaker_to_line(line_start: float, line_end: float, speaker_segments):
    """Pick the speaker with the most time in this line's range, summed over all
    of their turns: a speaker heard in three short turns can hold more of the line
    than another speaker's one longer turn. A tie goes to the speaker seen first."""
    totals = {}
    for seg in speaker_segments:
        overlap = min(line_end, seg["end"]) - max(line_start, seg["start"])
        if overlap > 0:
            totals[seg["speaker"]] = totals.get(seg["speaker"], 0.0) + overlap
    best_speaker, best_total = None, 0.0
    for speaker, total in totals.items():
        if total > best_total:
            best_speaker, best_total = speaker, total
    return best_speaker


def line_confidence(line_start: float, line_end: float, speaker, turns):
    """How sure the model was that `speaker` speaks in this line: the speaker's
    probability averaged over the part of the line its turns cover (each turn's
    "confidence" holds one mean per CONFIDENCE_BIN_SECONDS). None when those turns
    carry no confidence: pyannote's, and Nemotron turns saved before it was kept.
    Turns merged in from an extra speaker can raise the result but never lower it."""
    own = _covered_confidence(line_start, line_end, speaker,
                              [t for t in turns if not t.get("merged")])
    both = _covered_confidence(line_start, line_end, speaker, turns)
    return both if own is None or both is None else max(own, both)


def _covered_confidence(line_start: float, line_end: float, speaker, turns):
    weighted = covered = 0.0
    for t in turns:
        bins = t.get("confidence")
        if t["speaker"] != speaker or not bins:
            continue
        lo, hi = max(line_start, t["start"]), min(line_end, t["end"])
        if hi <= lo:
            continue
        first = max(0, int((lo - t["start"]) // CONFIDENCE_BIN_SECONDS) - 1)
        for i in range(first, len(bins)):
            bin_start = t["start"] + i * CONFIDENCE_BIN_SECONDS
            if bin_start >= hi:
                break
            overlap = min(hi, bin_start + CONFIDENCE_BIN_SECONDS, t["end"]) - max(lo, bin_start)
            if overlap > 0:
                weighted += overlap * float(bins[i])
                covered += overlap
    # Rounded so a line whose bins all sit at the cutoff isn't blanked by float error.
    return round(weighted / covered, 6) if covered > 0 else None


def confident_speaker(line_start: float, line_end: float, turns):
    """assign_speaker_to_line's pick, or None when its confidence is below
    SPEAKER_CONFIDENCE_CUTOFF. Turns without confidence keep the plain pick."""
    speaker = assign_speaker_to_line(line_start, line_end, turns)
    if speaker is None:
        return None
    confidence = line_confidence(line_start, line_end, speaker, turns)
    return None if confidence is not None and confidence < SPEAKER_CONFIDENCE_CUTOFF else speaker


def merge_speakers(lines, turns, overwrite_manual: bool = False) -> dict:
    """Relabels existing lines from diarization turns, in place, without
    touching their text or timing (no ASR involved). A line whose speaker
    was corrected by hand is left alone unless overwrite_manual is True --
    re-running detection must never silently undo a correction. A line the
    model was unsure of gets no speaker (confident_speaker). Returns
    {"changed": n, "kept_manual": n}."""
    changed = kept = 0
    for ln in lines:
        new = confident_speaker(ln.start, ln.end, turns)
        if getattr(ln, "speaker_manual", False) and not overwrite_manual:
            if new != ln.speaker:
                kept += 1
            continue
        if new != ln.speaker:
            changed += 1
        ln.speaker = new
        ln.speaker_manual = False
    return {"changed": changed, "kept_manual": kept}


def _seconds_together(turns, spans) -> dict:
    """{turn label: {span label: seconds both are heard}}; spans are (start, end, label)."""
    spans, shared, first = sorted(spans), {}, 0
    for t in sorted(turns, key=lambda t: t["start"]):
        while first < len(spans) and spans[first][1] <= t["start"]:
            first += 1
        for i in range(first, len(spans)):
            start, end, label = spans[i]
            if start >= t["end"]:
                break
            overlap = min(end, t["end"]) - max(start, t["start"])
            if overlap > 0:
                heard = shared.setdefault(t["speaker"], {})
                heard[label] = heard.get(label, 0.0) + overlap
    return shared


def labels_as_before(turns, earlier, taken) -> dict:
    """{label in turns: the label to keep that voice under}. Every run numbers the voices afresh, but
    a speaker's name and voice are stored under the label, so a voice takes back the one it had: the
    label it shares the most time with, when no other voice shares more with that label (so the
    smaller part of a split voice takes nobody's name). earlier: lists of (start, end, label), the
    better evidence first; a blank label is speech known to be nobody's yet. A voice with no match
    never takes a label in `taken`: it is someone else's."""
    kept: dict = {}
    for spans in earlier:
        shared = _seconds_together(turns, spans)
        for voice, heard in shared.items():
            label = max(heard, key=lambda name: heard[name])
            closest = max(shared, key=lambda v: shared[v].get(label, 0.0))
            if label and voice == closest and voice not in kept and label not in kept.values():
                kept[voice] = label
    used = {*taken, *kept.values()}
    for voice in sorted({t["speaker"] for t in turns} - kept.keys()):
        label, n = voice, 0
        while label in used:
            label, n = f"SPEAKER_{n:02d}", n + 1
        kept[voice] = label
        used.add(label)
    return kept


def save_turns(drama_dir: str, turns, num_speakers: int | None = None, model: str | None = "",
              embeddings: dict | None = None, min_speakers: int | None = None,
              max_speakers: int | None = None, device: str | None = None) -> str:
    """Stores pyannote's output next to the drama, so speakers can be
    re-merged (or voice clips extracted) later without re-running it.
    Replaced on each detection run; it's the current result, not history.

    embeddings: optional {speaker_label: [float, ...]} voice
    fingerprints (extract_speaker_embeddings()), saved alongside the
    turns -- {} (not None) when there's nothing to save, so load_embeddings
    always gets a dict back, never needing a None check of its own."""
    path = os.path.join(drama_dir, TURNS_FILE)
    os.makedirs(drama_dir, exist_ok=True)
    from core import atomic_write
    atomic_write(path, json.dumps(
        {"created_at": clock.utcnow().isoformat(), "model": model,
         "num_speakers": num_speakers, "min_speakers": min_speakers,
         "max_speakers": max_speakers, "device": device, "turns": list(turns),
         "embeddings": embeddings or {}}, indent=2))
    return path


def _read_turns_file(drama_dir: str) -> dict:
    """The parsed turns file, or {} if it is missing or corrupt."""
    path = os.path.join(drama_dir, TURNS_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_turns(drama_dir: str):
    """The stored turns list, or None if detection hasn't run for this drama."""
    return _read_turns_file(drama_dir).get("turns")


def turns_saved_at(drama_dir: str) -> str:
    """When the stored turns were saved (naive UTC ISO), or "" if detection hasn't run."""
    return _read_turns_file(drama_dir).get("created_at") or ""


def load_last_speaker_count(drama_dir: str):
    """The `num_speakers` used for the last real detection run on this
    drama, or None if detection hasn't run yet (or that run used
    auto-detect, which is also stored as None) -- lets the UI default
    "Expected number of speakers" to whatever was actually used last
    time instead of always resetting to 0."""
    return _read_turns_file(drama_dir).get("num_speakers")


def load_last_run_info(drama_dir: str) -> dict:
    """{"min_speakers", "max_speakers", "device"} from the last detection
    run, each None if unset, no run yet, or an older file."""
    data = _read_turns_file(drama_dir)
    return {k: data.get(k) for k in ("min_speakers", "max_speakers", "device")}


def load_embeddings(drama_dir: str) -> dict:
    """The stored {speaker_label: [float, ...]} voice fingerprints from
    the last detection run, or {} if there are none (no run yet, an
    older save from before embeddings were stored, or pyannote 3.x with nothing to save)."""
    return _read_turns_file(drama_dir).get("embeddings") or {}


def embedding_from_lines(drama_dir: str, label: str, lines, *, min_purity: float = 0.9,
                         min_seconds: float = 10.0):
    """A voice fingerprint for a speaker that was renamed or merged after detection.

    The saved embeddings stay keyed by the detector's own labels, so a speaker
    named by hand finds none under its name. This rebuilds one from the saved
    turns: each detector label whose speech falls at least `min_purity` on
    this speaker's lines is averaged in, weighted by the seconds it covers.
    A detector label shared with another speaker is left out because blending
    it would smear two voices into one print. None unless the clean speech
    adds up to `min_seconds`, since a few seconds is not a usable voice."""
    data = _read_turns_file(drama_dir)
    embeddings, turns = data.get("embeddings") or {}, data.get("turns") or []
    if not isinstance(embeddings, dict) or not isinstance(turns, list):
        return None
    # A line with no speaker is not another voice: detection leaves the lines it was
    # unsure of blank inside its own turns, and counting them would fail the purity test.
    spans = sorted((ln.start, ln.end, ln.speaker == label) for ln in lines if ln.speaker)
    mine: dict = {}
    total: dict = {}
    for turn in turns:
        try:
            detector, t0, t1 = turn["speaker"], float(turn["start"]), float(turn["end"])
        except (KeyError, TypeError, ValueError):
            continue
        vec = embeddings.get(detector)
        if not isinstance(vec, list) or not vec:
            continue
        for start, end, is_mine in spans:
            if start >= t1:
                break
            overlap = min(end, t1) - max(start, t0)
            if overlap > 0:
                total[detector] = total.get(detector, 0.0) + overlap
                if is_mine:
                    mine[detector] = mine.get(detector, 0.0) + overlap
    clean = [d for d, secs in mine.items() if secs / total[d] >= min_purity]
    if sum(mine[d] for d in clean) < min_seconds:
        return None
    sizes = [len(embeddings[d]) for d in clean]
    size = max(set(sizes), key=sizes.count)
    clean = [d for d in clean if len(embeddings[d]) == size]
    weight = sum(mine[d] for d in clean)
    return [sum(embeddings[d][i] * mine[d] for d in clean) / weight for i in range(size)]


def fallback_done_message(kind) -> str:
    """The past-tense sentence for a finished run that fell back to CPU."""
    return PLACEMENT_FALLBACK_DONE_MESSAGE if kind == "placement" else OOM_FALLBACK_DONE_MESSAGE
