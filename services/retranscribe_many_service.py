"""
services/retranscribe_many_service.py -- Review's "Re-transcribe selected": one
cancellable process job re-hears the ticked lines' own timing windows in order
(one model load, Fast mode off, the title's full-transcribe Whisper settings,
exactly as the one-line job) and proposes new source text for each. Also what
"Transcribe this gap" runs on the lines it just added.

It shares the one-line job's id (`retranscribe_<drama_id>`), so the two exclude
each other, Cancel and the GPU slot work the same, and jobs_service already
files it as a transcribe job. Its result tells them apart: a many-line result
holds `proposals`, a one-line one `line_id`.

The job writes nothing. Proposals live in its in-process result: GET /api/jobs
shows only counts (jobs_service's allow-list), and the text is read back with
get_retranscribe_many_result. apply_retranscribe_many writes `zh` for the
chosen lines only, each as a compare-and-set against the line as the run read
it, after a history snapshot. A translated line keeps its English and is
flagged `source_changed` (see source_change.py), so Review shows the mismatch
and the user retranslates or keeps it; clearing the English would lose it.
"""
import functools
from typing import Optional

import background_jobs
from jobs import job_launch
from translate import translation_finish
import whisper_models
import db
from core import SOURCE_LANGUAGES
import sensitivity_preset as presets
import source_change
import storage
from services import (compare_transcription_service as compare, difficult_audio_service, edit_log_service, settings_service, timing_settings_service,
                      transcribe_pipeline, transcribe_service, translate_service, retranscribe_line_service,
                      transcribe_options_service)
from services.retranscribe_worker import (apply_retranscribe_many_outcome, cpu_retry_args, MANY_USE_GPU_ARG,
                                          retranscribe_many_worker, retranscribe_timeout_s,
                                          SECOND_USE_GPU_ARG, second_engine_worker)
from services.transcribe_options_service import ensure_no_active_jobs, require_audio_pipeline
from lib.errors import (NoAudioError, ConflictError, InvalidInputError, NotFoundError,
                                     UnsupportedOperationError)

MAX_LINES = compare.MAX_LINES
_SNAPSHOT_LABEL = "before re-transcribing lines"


def _job_id(drama_id: int) -> str:
    return retranscribe_line_service.retranscribe_line_job_id(drama_id)


SECOND_ENGINE = "second"


def _second_engine_windows(picked, default_language: str, language: Optional[str]) -> list:
    """The windows for the second engine, or InvalidInputError. Only blank lines
    the gap helper added are accepted: this engine invents words as well as
    finding missed ones, so it may fill an empty line but never replace text."""
    import second_engine_asr
    from services import transcribe_gap_service
    if any((ln.zh or "").strip() or ln.flag != transcribe_gap_service.GAP_FLAG for ln in picked):
        raise InvalidInputError("The second engine only fills blank lines added for a gap "
                                "(use Transcribe this gap).")
    problem = second_engine_asr.transformers_problem()
    if problem:
        raise InvalidInputError(problem)
    windows = [(ln.id, float(ln.start), float(ln.end), language or ln.lang or default_language)
               for ln in picked]
    if any(w[3] not in second_engine_asr.LANGUAGES for w in windows):
        raise InvalidInputError("The second engine hears Chinese, Japanese and Korean only.")
    return windows


def start_retranscribe_many(drama_id: int, line_ids: list, initial_prompt: str = "",
                            extra_names: str = "", whisper_size: Optional[str] = None,
                            language: Optional[str] = None, engine: str = "whisper") -> dict:
    """Starts the GPU-queued job over these lines. Returns {job_id, drama_id,
    line_count}; poll GET /api/jobs/{job_id} (it shows counts only), then read
    the proposals with get_retranscribe_many_result.

    NotFoundError for an unknown drama or any line id that isn't this
    drama's; UnsupportedOperationError with no audio pipeline, no stored audio
    or a line without a timing window; InvalidInputError for a bad or over-cap
    selection, a non-text prompt, a language the app doesn't transcribe, or a
    model that is unknown, not downloaded or excluded for the language; ConflictError while a re-transcription
    (one line or many), a full transcription, fix-flagged, a re-segment or a
    narration run is running or queued for this drama."""
    drama = compare._drama_or_404(drama_id)
    require_audio_pipeline(drama_id, drama)
    audio_path = transcribe_service._drama_audio_path(drama_id, drama)
    if audio_path is None:
        raise NoAudioError()
    if (not isinstance(line_ids, list) or not line_ids or len(line_ids) > MAX_LINES
            or any(isinstance(i, bool) or not isinstance(i, int) for i in line_ids)):
        raise InvalidInputError(f"Choose between 1 and {MAX_LINES} lines.")
    lines = db.load_line_objects(drama_id)
    wanted = set(line_ids)
    picked = [ln for ln in lines if ln.id in wanted]
    if len(picked) != len(wanted):
        raise NotFoundError("Some of those lines are not in this title any more.")
    if any(not float(ln.end) > float(ln.start) for ln in picked):
        raise UnsupportedOperationError("A chosen line has no timing window to re-transcribe.")
    if language is not None and language not in SOURCE_LANGUAGES:
        raise InvalidInputError("That language isn't one the app transcribes.")
    if engine == SECOND_ENGINE:
        return _start_second_engine(drama_id, drama, audio_path, picked, language)
    size = whisper_size or transcribe_options_service.stored_whisper_size(drama)
    if whisper_size:
        if whisper_size not in transcribe_options_service._allowed_whisper_sizes():
            raise InvalidInputError("That Whisper model isn't one the app offers.")
        # A model picked here must never start a multi-GB download mid-review.
        if not whisper_models.is_whisper_model_cached(whisper_size):
            raise InvalidInputError("That Whisper model isn't downloaded yet.")
    prompt = transcribe_service._resolve_initial_prompt(drama_id, initial_prompt, extra_names)
    ensure_no_active_jobs(drama_id, retranscribe_line_service._RETRANSCRIBE_BLOCKING_PREFIXES,
                          "Another job is changing this title's lines. Try again when it finishes.")
    job_id = _job_id(drama_id)
    default_language = drama.get("source_language") or "zh"
    windows = [(ln.id, float(ln.start), float(ln.end), language or ln.lang or default_language)
               for ln in picked]
    if whisper_size or language:
        for lang in {w[3] for w in windows}:
            transcribe_options_service.check_whisper_size_for_language(size, lang)
    bases = {ln.id: {"zh": ln.zh or "", "en": ln.en or "", "start": float(ln.start),
                     "end": float(ln.end), "number": ln.idx + 1} for ln in picked}
    heard_row = transcribe_options_service.rehear_row(drama)
    tuning = transcribe_options_service._DEFAULT_TUNING
    scratch_dir = storage.new_workdir(job_id)
    try:
        args = (transcribe_options_service.rehear_audio_path(drama, audio_path), windows, size,
                drama.get("beam_size") or tuning["beam_size"],
                drama.get("min_silence_ms") or tuning["min_silence_ms"],
                timing_settings_service.vad_threshold_for(heard_row), settings_service.get("use_gpu"), prompt,
                transcribe_options_service.stored_hallucination_silence_sec(drama),
                bool(drama.get("whisper_repeat_guard")),
                presets.normalize(heard_row.get("sensitivity_preset")),
                difficult_audio_service.rehear_kwargs(drama),
                transcribe_pipeline._model_loading_message(
                    size, whisper_models.is_whisper_model_cached(size)),
                retranscribe_timeout_s(sum(w[2] - w[1] for w in windows), len(windows)), scratch_dir)
        started = job_launch.start_process_job(
            job_id, retranscribe_many_worker, args=args,
            cpu_retry_args=cpu_retry_args(args, MANY_USE_GPU_ARG),
            gpu_touching=True,
            description=f"Re-transcribing {len(windows)} lines (title #{drama_id})",
            kill_whole_tree=True, initial_result={"line_count": len(windows)},
            start_method="spawn",
            on_done=functools.partial(apply_retranscribe_many_outcome, drama_id=drama_id,
                                      bases=bases),
            on_finish=functools.partial(transcribe_pipeline._remove_scratch_dir, scratch_dir),
            line_fields=())
    except BaseException:
        transcribe_pipeline._remove_scratch_dir(scratch_dir)
        raise
    if not started:
        transcribe_pipeline._remove_scratch_dir(scratch_dir)
        raise ConflictError("A re-transcription is already running for this title.")
    return {"job_id": job_id, "drama_id": drama_id, "line_count": len(windows)}


def _start_second_engine(drama_id: int, drama: dict, audio_path: str, picked, language) -> dict:
    import second_engine_asr
    windows = _second_engine_windows(picked, drama.get("source_language") or "zh", language)
    ensure_no_active_jobs(drama_id, retranscribe_line_service._RETRANSCRIBE_BLOCKING_PREFIXES,
                          "Another job is changing this title's lines. Try again when it finishes.")
    job_id = _job_id(drama_id)
    bases = {ln.id: {"zh": ln.zh or "", "en": ln.en or "", "start": float(ln.start),
                     "end": float(ln.end), "number": ln.idx + 1} for ln in picked}
    scratch_dir = storage.new_workdir(job_id)
    try:
        from services import model_readiness_service
        cached = model_readiness_service.second_engine_ready()
        loading = ("Loading the second engine" if cached else
                   f"Downloading the second engine (about {second_engine_asr.APPROX_DOWNLOAD_GB:g} GB, once)")
        args = (transcribe_options_service.rehear_audio_path(
                    drama, audio_path), windows, settings_service.get("use_gpu"), loading,
                retranscribe_timeout_s(sum(w[2] - w[1] for w in windows), len(windows)), scratch_dir)
        started = job_launch.start_process_job(
            job_id, second_engine_worker, args=args,
            cpu_retry_args=cpu_retry_args(args, SECOND_USE_GPU_ARG),
            gpu_touching=True,
            description=f"Hearing {len(windows)} gap lines with the second engine (title #{drama_id})",
            kill_whole_tree=True, initial_result={"line_count": len(windows)},
            start_method="spawn",
            on_done=functools.partial(apply_retranscribe_many_outcome, drama_id=drama_id,
                                      bases=bases),
            on_finish=functools.partial(transcribe_pipeline._remove_scratch_dir, scratch_dir),
            line_fields=())
    except BaseException:
        transcribe_pipeline._remove_scratch_dir(scratch_dir)
        raise
    if not started:
        transcribe_pipeline._remove_scratch_dir(scratch_dir)
        raise ConflictError("A re-transcription is already running for this title.")
    return {"job_id": job_id, "drama_id": drama_id, "line_count": len(windows)}


def _finished_run(drama_id: int) -> dict:
    compare._drama_or_404(drama_id)
    job = background_jobs.get_status(_job_id(drama_id)) or {}
    result = job.get("result") if job.get("status") == "done" else None
    if not isinstance(result, dict) or not isinstance(result.get("proposals"), list):
        raise NotFoundError("No finished re-transcription of several lines for this title.")
    return job


def get_retranscribe_many_result(drama_id: int) -> dict:
    """The finished run's proposals, raw (the same line text lines.read
    returns), for lines still in the drama, plus the lines that heard nothing
    ({line_id, reason}). A proposal says whether applying it would clear an
    English line (`had_english`) without carrying that text. NotFoundError when
    there is none (not run, running, failed, one-line run, or the API restarted
    since)."""
    result = _finished_run(drama_id)["result"]
    return {
        "job_id": _job_id(drama_id), "line_count": result.get("line_count", 0),
        "proposals": [{"line_id": p["line_id"], "number": p["number"],
                       "base_zh": p["base_zh"], "proposed_zh": p["proposed_zh"],
                       "had_english": bool(p["base_en"].strip())}
                      for p in result["proposals"]],
        "failures": result.get("failures") or [],
        "unchanged_count": result.get("skipped_count", 0),
        "truncated": bool(result.get("truncated")),
        "device_notice": result.get("device_notice"),
        "engine": result.get("engine") or "whisper",
    }


def apply_retranscribe_many(drama_id: int, job_id, items) -> dict:
    """Writes the chosen proposals. Each item is {line_id, expected_zh,
    expected_proposed}: it must equal what this run proposed (what
    get_retranscribe_many_result showed), and the line must still hold its
    zh, en, start and end from when the run read it -- one compare-and-set per
    line inside one transaction -- so a line edited, re-timed or translated
    since is skipped and reported, never overwritten. Writes `zh` on the
    applied lines only, keeping `en` (a translated line whose text changes is
    flagged `source_changed`; speaker and the rest stay), then brings the
    title status in line with the lines. A history snapshot is
    taken first when at least one item still matches, unless this run's
    earlier apply already took the latest one. Returns {applied: [line_id],
    skipped: [line_id], untranslated_count}.

    InvalidInputError for malformed items or another drama's job id;
    NotFoundError with no finished run; ConflictError when an item isn't a
    proposal of this run (nothing written)."""
    if not isinstance(job_id, str) or job_id != _job_id(drama_id):
        raise InvalidInputError("job_id is not this title's re-transcription.")
    if not isinstance(items, list) or not items or len(items) > MAX_LINES:
        raise InvalidInputError(f"Choose between 1 and {MAX_LINES} lines to apply.")
    job = _finished_run(drama_id)
    by_id = {p["line_id"]: p for p in job["result"]["proposals"]}
    writes, order = [], []
    for item in items:
        line_id = item.get("line_id") if isinstance(item, dict) else None
        if line_id in order:
            raise InvalidInputError("Each line can be applied once.")
        p = by_id.get(line_id)
        if (p is None or item.get("expected_zh") != p["base_zh"]
                or item.get("expected_proposed") != p["proposed_zh"]):
            raise ConflictError("These aren't the proposals you were shown. "
                                "Re-transcribe again.")
        order.append(line_id)
        writes.append((line_id, {"zh": p["proposed_zh"],
                                 **source_change.flag_values(p["base_zh"], p["proposed_zh"],
                                                             p["base_en"])},
                       {"zh": p["base_zh"], "en": p["base_en"],
                        "start": p["base_start"], "end": p["base_end"]}))
    with compare._apply_lock:
        lines = db.load_line_objects(drama_id)
        current = {ln.id: ln for ln in lines}
        if any(compare._still_matches(current.get(lid), expected)
               for lid, _values, expected in writes):
            compare._snapshot_once_per_run(
                drama_id, (job_id, job.get("finished_at")), lines, _SNAPSHOT_LABEL)
        skipped = set(db.update_lines_fields_if_many(drama_id, writes))
    applied = [lid for lid in order if lid not in skipped]
    if applied:
        translate_service.sync_translation_status(drama_id)
        new_zh = {lid: values["zh"] for lid, values, _e in writes}
        edit_log_service.record_source_edits(
            drama_id, [(current[lid], new_zh[lid]) for lid in applied],
            edit_log_service.RETRANSCRIBE_MANY)
    return {"applied": applied, "skipped": [lid for lid in order if lid in skipped],
            "untranslated_count": translation_finish.untranslated_line_count(drama_id)}
