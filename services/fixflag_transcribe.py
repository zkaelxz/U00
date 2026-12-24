"""
services/fixflag_transcribe.py -- the Whisper pass behind "fix flagged lines".

Each flagged line's slice is heard with the title's saved Transcribe settings,
as the single-line re-transcribe and a full run hear it, so a line is not
re-decoded with different beam size, prompt, VAD, repeat guard or preset than
the rest of the title. The hearing runs in a spawned child (gpu_process_job)
so Cancel can kill it; the child gets plain settings resolved here, in the
parent, because it must not read the database. Also how the job's heard text
and fixes go back onto the lines.
"""
import os
import subprocess

import background_jobs
from jobs import process_worker
import audio_extract
import whisper_transcribe
import db
import sensitivity_preset as presets
import source_change
from services import difficult_audio_service, gpu_process_job, retranscribe_worker, timing_settings_service, transcribe_options_service
from services import transcribe_service as ts
from engine_backends.shared import redact_secrets


def use_heard_text(ln, text) -> bool:
    """The heard text becomes the line's source; a translated line is
    flagged source_changed until new English lands, if it does. True when
    it flagged the line."""
    return source_change.set_source(ln, text)


def save_fixed(drama_id, lines) -> dict:
    """Writes the job's zh/en/flag, keeping the lines as they were in history
    first when there is anything to write (history holds few snapshots, so a
    run that changed nothing must not push older ones out). Hearing and translating take minutes, so a line the user edited,
    re-timed, unflagged or ticked Checked meanwhile keeps the edit instead of this job's text:
    new English translates the old source, and a new source would sit under
    English the run never saw. Returns the job-result entry naming those
    lines ({} if none)."""
    fields = ("zh", "en", "flag", "flag_note")
    if any(ln.orig is None or db.line_value(ln, f) != ln.orig.get(f) for ln in lines for f in fields):
        db.save_line_history_snapshot(drama_id, db.load_line_objects(drama_id),
                                      "before Fix flagged")
    kept = db.save_lines(drama_id, lines, fields=fields,
                         only_if_unchanged=True,
                         guard_fields=("zh", "en", "flag", "start", "end", "reviewed"))
    return {"kept_your_edit": sorted(kept)} if kept else {}


def hearing_settings(drama_id, drama, whisper_size, source_language, use_gpu) -> dict:
    row = transcribe_options_service.rehear_row(drama)
    return {
        "model_size": whisper_size, "language": source_language, "use_gpu": use_gpu,
        "initial_prompt": ts._resolve_initial_prompt(drama_id, "", ""),
        "beam_size": drama.get("beam_size") or ts._DEFAULT_TUNING["beam_size"],
        "min_silence_duration_ms": drama.get("min_silence_ms")
        or ts._DEFAULT_TUNING["min_silence_ms"],
        "vad_threshold": timing_settings_service.vad_threshold_for(row),
        "fast_mode": bool(drama.get("whisper_fast_mode")),
        "hallucination_silence_sec": ts.stored_hallucination_silence_sec(drama),
        "repeat_guard": bool(drama.get("whisper_repeat_guard")),
        "sensitivity_preset": presets.normalize(row.get("sensitivity_preset")),
        **difficult_audio_service.rehear_kwargs(drama)}


def hear_flagged_worker(audio_path, windows, settings, scratch_dir, result_queue):
    """gpu_process_job body. `windows` is [(line_idx, start, end)]. Puts ("ok",
    {}) after putting each line as ("item", {"idx", "text"} or {"idx",
    "error"}) when it is heard, so a cancel or timeout keeps the earlier ones;
    a line that fails keeps going. Writes nothing to the database."""
    slice_path = os.path.join(scratch_dir, "line.wav")
    for n, (idx, start, end) in enumerate(windows):
        process_worker.report_progress(
            result_queue, n / len(windows), f"Hearing flagged line {n + 1} of {len(windows)}")
        try:
            audio_extract.extract_audio_slice(audio_path, start, end, slice_path)
            segments = whisper_transcribe.transcribe_for_timing(slice_path, standalone_extra_speech=False, **settings)
            entry = {"idx": idx, "text": " ".join(s["text"] for s in segments).strip()}
        except subprocess.CalledProcessError:
            # str() of it carries the ffmpeg command line, i.e. absolute paths.
            entry = {"idx": idx, "error": f"line {idx + 1}: couldn't cut this line's audio"}
        except Exception as exc:
            entry = {"idx": idx, "error": redact_secrets(
                f"line {idx + 1} re-transcription: {exc}")}
        finally:
            if os.path.exists(slice_path):
                os.remove(slice_path)
        result_queue.put(("item", entry))
    result_queue.put(("ok", {}))



def hear_flagged(job_id, flagged, audio_path, settings):
    """Hears the flagged lines in a killable child. Returns (entries heard,
    cancelled, plain error text or None); a cancel or timeout keeps the
    entries heard so far, and a timeout with none heard raises."""
    entries = []
    try:
        gpu_process_job.run_with_cpu_retry(
            job_id, hear_flagged_worker, [(ln.idx, ln.start, ln.end) for ln in flagged],
            lambda windows, use_gpu: (audio_path, windows, {**settings, "use_gpu": use_gpu}),
            lambda windows: retranscribe_worker.retranscribe_timeout_s(
                sum(max(0.0, end - start) for _, start, end in windows), len(windows)),
            use_gpu=bool(settings.get("use_gpu")), entry_key="idx", on_item=entries.append)
    except background_jobs.JobCancelled:
        return entries, True, None
    except gpu_process_job.ChildFailed as exc:
        if not entries:
            raise
        return entries, False, str(exc)
    return entries, False, None
