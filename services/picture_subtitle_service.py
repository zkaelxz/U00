"""
services/picture_subtitle_service.py -- reads a picture subtitle track (PGS, DVD) inside a title's own
video into lines: the track is drawn over black, read with the hard-sub OCR, and the cues are written
the way a subtitle file import writes them (history snapshot, undo). UI-free.
"""
import contextlib

import background_jobs
import db
import media_inspect
from image_ocr import ocr
from jobs import job_launch
from lib.errors import ConflictError, DependencyUnavailableError, InvalidInputError
from services import drama_service, metadata_service, ownership_service, settings_service
from services import subtitle_import_service

JOB_PREFIX = "picsub_"  # in background_jobs.DRAMA_JOB_PREFIXES
# A shorter step finds shorter captions; the hard-sub reader needs two samples to keep a cue.
SAMPLE_INTERVAL_SECONDS = 0.5
_WRITE_ATTEMPTS = 5
_FAILED = {
    "not_subtitle": "That isn't a subtitle track of this file.",
    "text": "That track is text, so import it with the Import button instead.",
    "missing": "Reading picture subtitles needs ffmpeg, which isn't installed or isn't on PATH.",
    "failed": "ffprobe couldn't read that subtitle track.",
}


def _srt(cues: list) -> bytes:
    def stamp(seconds: float) -> str:
        ms = int(round(seconds * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    blocks = [f"{n}\n{stamp(c['start'])} --> {stamp(c['end'])}\n{c['text'].strip()}\n"
              for n, c in enumerate((c for c in cues if c["text"].strip()), 1)]
    return "\n".join(blocks).encode("utf-8")


def start_read(drama_id: int, track_index: int, *, confirm_replace_lines: bool = False) -> dict:
    """Starts the `picsub_<id>` job. Raises InvalidInputError for a missing media file, a track that
    isn't a picture subtitle or a replace that wasn't confirmed (details.reason), ConflictError
    while another job works on the title."""
    drama = ownership_service.require_drama(drama_id)
    path = metadata_service.stored_media_path(drama_id, drama)
    if path is None:
        raise InvalidInputError("This title has no media file yet.")
    try:
        track = media_inspect.picture_track_info(path, track_index)
    except media_inspect.SubtitleExtractError as e:
        raise InvalidInputError(_FAILED.get(e.reason, _FAILED["failed"])) from None
    line_ids = db.load_line_ids(drama_id)
    if line_ids and not confirm_replace_lines:
        # Which lines the track matches is known only after the read, so this is the most it can cost.
        noted = len(db.line_ids_with_refs(drama_id, line_ids))
        warning = (f" {noted} line(s) have notes or emotion tags; those on lines the track doesn't match "
                   "are deleted and can't be restored by undo." if noted else "")
        raise InvalidInputError(
            f"This title already has {len(line_ids)} line(s); reading the track replaces them.{warning} "
            "Confirm to continue (the old lines are saved to history first).",
            details={"reason": "confirm_replace_lines", "existing_line_count": len(line_ids),
                     "lines_with_notes": noted})
    if drama_service.job_running_for_drama(drama_id):
        raise ConflictError("A background job is still running for this title -- wait for it "
                            "to finish or cancel it first.")
    language = drama.get("source_language") or "zh"
    backend = drama.get("hardsub_ocr_backend")
    # The paid Claude read is for captions in the picture; a subtitle track is read on this PC.
    if not backend or backend == ocr.CLAUDE_READ_BACKEND:
        backend = ocr.default_hardsub_backend(language)
    job_id = f"{JOB_PREFIX}{drama_id}"
    started = job_launch.start_job(
        job_id, _run_job, job_id, drama_id, path, track, language,
        backend,
        drama.get("chinese_script") or "simplified", settings_service.get("tesseract_cmd") or None,
        gpu_touching=True, description=f"Reading picture subtitles (title #{drama_id})",
        line_fields=db.FULL_SYNC)
    if not started:
        raise ConflictError("The picture subtitles are already being read for this title.")
    return {"job_id": job_id, "drama_id": drama_id}


def _cancel_check(job_id: str):
    def check():
        if background_jobs.is_cancel_requested(job_id):
            raise background_jobs.JobCancelled(job_id)
    return check


def _write_lines(drama_id: int, data: bytes, job_id: str) -> dict:
    """The import, tried again when an edit saved at that moment refused it: each try plans
    from the lines as they are now, and giving up would waste the whole OCR read."""
    for _ in range(_WRITE_ATTEMPTS - 1):
        with contextlib.suppress(ConflictError):
            return _import(drama_id, data, job_id)
    return _import(drama_id, data, job_id)


def _import(drama_id: int, data: bytes, job_id: str) -> dict:
    return subtitle_import_service.import_subtitle(
        drama_id, data, "picture-subtitles.srt", mode="source", confirm_replace_lines=True,
        own_job_id=job_id)


def _run_job(job_id, drama_id, path, track, language, backend, chinese_script, tesseract_cmd):
    # Imported here: hardsub_ocr needs OpenCV, which an install without the OCR extras lacks, and
    # the API must still start (the job then reports the missing package).
    try:
        from image_ocr import hardsub_ocr
    except ImportError:
        hardsub_ocr = None
    info = {}
    try:
        if hardsub_ocr is None:
            raise ImportError("opencv")
        cues = hardsub_ocr.extract_hardsub_subtitles(
            path, language=language, sample_interval=SAMPLE_INTERVAL_SECONDS, ocr_backend=backend,
            chinese_script=chinese_script, tesseract_cmd=tesseract_cmd, job_id=job_id, info=info,
            cancel_check=_cancel_check(job_id), picture_track=track,
            progress_cb=lambda frac: background_jobs.update_progress(
                job_id, min(0.95, frac * 0.95), f"Reading picture subtitles... {frac * 100:.0f}%"))
    except ImportError:
        background_jobs.set_result(job_id, {
            "failed_reason": "dependency_missing",
            "detail": "Reading picture subtitles needs an OCR package that isn't installed yet. "
                      "Open Diagnostics to install one."})
        return
    data = _srt(cues)
    if not data:
        background_jobs.set_result(job_id, {"failed_reason": "no_text"})
        return
    try:
        result = _write_lines(drama_id, data, job_id)
    except (ConflictError, InvalidInputError, DependencyUnavailableError) as exc:
        background_jobs.set_result(job_id, {"failed_reason": "not_applied", "detail": str(exc)})
        return
    background_jobs.set_result(job_id, {**result, "ocr_backend": info.get("backend"),
                                        "note": info.get("note")})
