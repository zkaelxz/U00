"""
services/media_export_service.py -- audiobook and burned-in-video export as
background jobs.

Each start function validates everything up front (fixed-text errors), then
starts a thread job that does the whole export: ffmpeg runs through
subprocess with fixed argument lists (no shell, no client-supplied path or
filter string) and the result is moved into the artifact folder
(`artifact_service.output_path`), so it downloads via
GET /api/artifacts/dramas/{id}/{kind}. Output is built in a temp folder
first, so a failed run never leaves a truncated file for the download
endpoint to serve. Job errors carry fixed text only (no paths). Real ffmpeg
is not exercised by the tests.

Parity E17/E19 add the soft-subtitle video (a toggleable subtitle track
muxed in, video_export.mux_soft_subtitles_cmd) and the dubbed video (the
dub track replacing the audio, or mixed over the original at -20 dB,
video_export.replace_audio_with_dub_cmd), written to their own artifact
kinds ("softsub_video", "dubbed_video"; the burned-in video stays "video")
so each download serves its own file. Only one video job runs per drama at
a time; their ffmpeg runs are cancellable and time-limited.
"""
import contextlib
import os
import shutil
import subprocess
import threading

import background_jobs
from core import ISO_639_2
from jobs import job_launch
import db
import media_inspect
from services.source_service import drama_file_path
from voice import dub_narration
from novel import novel_text
import storage
import video_export
from services import artifact_service, export_service, listen_service, ownership_service, topic_chapter_service
from services.media_upload_service import VIDEO_EXTENSIONS
from lib.errors import (ConflictError, DependencyUnavailableError,
                                      InvalidInputError)

_FFMPEG_MISSING = "ffmpeg is not installed or not on PATH, which this export requires."
# Stream-copy and audio-only re-encodes are fast; this only stops a hung ffmpeg.
_VIDEO_TIMEOUT_S = 4 * 3600
SOFTSUB_FORMATS = ("srt", "ass")
_VIDEO_JOB_PREFIXES = ("burned_video_", "softsub_video_", "dubbed_video_")
_DUB_ORIGINAL_DB = -20.0   # "mix original audio in quietly"


def _get_drama(drama_id: int) -> dict:
    drama = ownership_service.require_drama(drama_id)
    return drama


def _require_ffmpeg():
    if shutil.which("ffmpeg") is None:
        raise DependencyUnavailableError(_FFMPEG_MISSING)


def _refuse_duplicate(job_id: str, label: str, drama_id: int):
    job = background_jobs.get_status(job_id)
    if job and job["status"] in ("running", "queued"):
        raise ConflictError(f"The {label} export is already running for title {drama_id}.")


_video_start_lock = threading.Lock()


def _start_video_job(drama_id: int, job_id: str, target, *args, description: str) -> dict:
    """One video export per drama at a time (each is a long ffmpeg run over
    the same source video). The check and the start happen under one lock,
    so two requests at once can't both pass the check."""
    with _video_start_lock:
        for prefix in _VIDEO_JOB_PREFIXES:
            job = background_jobs.get_status(f"{prefix}{drama_id}")
            if job and job["status"] in ("running", "queued"):
                raise ConflictError(f"A video export is already running for title {drama_id}.")
        if not job_launch.start_job(job_id, target, *args, description=description, line_fields=()):
            raise ConflictError(f"A video export is already running for title {drama_id}.")
    return {"job_id": job_id}


def _source_video(drama: dict, drama_id: int) -> str:
    video_path = drama_file_path(drama_id, drama.get("source_video_filename"))
    if video_path is None:
        raise InvalidInputError("No source video uploaded for this title.")
    return video_path


@contextlib.contextmanager
def _fixed_write_errors():
    """Job errors are served on GET /api/jobs, so an OSError from writing the
    temp files or moving the output (which names absolute paths) becomes
    fixed text."""
    try:
        yield
    except OSError:
        raise RuntimeError("Could not write the export file.") from None


def _move_labelled(drama_id, kind, src, final, language):
    # Label first: a download landing between the move and a later label write
    # would name the new file with the old file's language.
    name = os.path.basename(final)
    previous = artifact_service.read_download_label(drama_id, kind, name)
    artifact_service.set_download_language(drama_id, kind, name, language, source=src)
    try:
        storage.move_into_place(src, final)
    except BaseException:
        artifact_service.restore_download_label(drama_id, kind, name, previous)
        raise
    artifact_service.remove_other_files(drama_id, kind, name)


def _run_video_ffmpeg(job_id, cmd, cwd):
    try:
        background_jobs.run_cancellable(job_id, cmd, cwd=cwd, timeout=_VIDEO_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise RuntimeError("ffmpeg took too long and was stopped.") from None
    except (subprocess.CalledProcessError, OSError):
        raise RuntimeError("ffmpeg failed to produce the export.") from None


def _audiobook_job(job_id, drama_id, lines, ddir, title, narrate_original, language):
    background_jobs.update_progress(job_id, 0.1, "Encoding audiobook...")
    with _fixed_write_errors(), storage.job_workdir(job_id) as tmp:
        tmp_out = os.path.join(tmp, "audiobook.m4b")
        try:
            dub_narration.export_narration_m4b(lines, ddir, title=title, out_path=tmp_out,
                                     narrate_original=narrate_original,
                                     cancel_job_id=job_id)
        except subprocess.TimeoutExpired:
            raise RuntimeError("ffmpeg took too long and was stopped.") from None
        except (subprocess.CalledProcessError, OSError):
            raise RuntimeError("ffmpeg failed to produce the export.") from None
        final = artifact_service.output_path(drama_id, "audio", f"audiobook_{drama_id}.m4b")
        _move_labelled(drama_id, "audio", tmp_out, final, language)
    background_jobs.update_progress(job_id, 1.0, "Audiobook ready.")


def start_audiobook_export(drama_id: int) -> dict:
    """Starts the Export stage's "Generate audiobook (.m4b)" as thread job
    `audiobook_<drama_id>` (narration track -> AAC m4b with chapter markers,
    output kind "audio"). Raises NotFoundError (unknown drama),
    InvalidInputError (no lines / no narration track yet),
    DependencyUnavailableError (ffmpeg missing), ConflictError (already
    running). Returns {"job_id": ...}."""
    drama = _get_drama(drama_id)
    lines = db.load_line_objects(drama_id)
    if not lines:
        raise InvalidInputError("This title has no lines to export.")
    ddir = db.drama_dir(drama_id)
    if not novel_text.find_narration_track(ddir):
        raise InvalidInputError("There is no narration yet. Create it with Listen in the Reader first.")
    _require_ffmpeg()
    job_id = f"audiobook_{drama_id}"
    _refuse_duplicate(job_id, "audiobook", drama_id)
    narrate_original = drama.get("narration_language") == "original"
    title = drama.get("title_en") or drama.get("title_zh") or None
    started = job_launch.start_job(
        job_id, _audiobook_job, job_id, drama_id, lines, ddir, title, narrate_original,
        export_service.narration_language(drama),
        description=f"Audiobook export (title #{drama_id})", line_fields=())
    if not started:
        raise ConflictError(f"The audiobook export is already running for title {drama_id}.")
    return {"job_id": job_id}


def _burned_video_job(job_id, drama_id, video_path, ass_text, ext, language):
    background_jobs.update_progress(job_id, 0.1, "Rendering video...")
    with _fixed_write_errors(), storage.job_workdir(job_id) as tmp:
        # A fixed, plain subtitle filename in the working folder means the
        # filter string needs no path escaping and holds nothing client-supplied.
        with open(os.path.join(tmp, "subs.ass"), "w", encoding="utf-8") as f:
            f.write(ass_text)
        out_name = f"out{ext}"
        cmd = ["ffmpeg", "-y", *video_export.local_input(), "-i", video_path,
               "-vf", "subtitles=subs.ass", *video_export.burn_video_codec_args(ext),
               "-c:a", "copy", out_name]
        _run_video_ffmpeg(job_id, cmd, tmp)
        final = artifact_service.output_path(drama_id, "video", f"burned_video_{drama_id}{ext}")
        _move_labelled(drama_id, "video", os.path.join(tmp, out_name), final, language)
    background_jobs.update_progress(job_id, 1.0, "Video ready.")


def start_burned_video_export(drama_id: int, **ass_options) -> dict:
    """Starts the Export stage's hardsub "Generate subtitled episode" (ASS,
    burned in with libass) as thread job `burned_video_<drama_id>`, output
    kind "video". ass_options are export_service.generate_ass_text's
    keyword arguments (field, style, preset, speaker_colors, ...), validated
    there. Raises NotFoundError (unknown drama), InvalidInputError (no
    lines, no source video, bad style), DependencyUnavailableError (ffmpeg
    missing), ConflictError (already running). Returns {"job_id": ...}."""
    drama = _get_drama(drama_id)
    if not db.load_line_objects(drama_id):
        raise InvalidInputError("This title has no lines to export.")
    video_path = _source_video(drama, drama_id)
    ass_text = export_service.generate_ass_text(
        drama_id, frame_aspect=export_service.video_frame_aspect(video_path), **ass_options)
    _require_ffmpeg()
    job_id = f"burned_video_{drama_id}"
    ext = os.path.splitext(video_path)[1].lower()
    if ext not in VIDEO_EXTENSIONS:
        ext = ".mp4"
    return _start_video_job(drama_id, job_id, _burned_video_job, job_id, drama_id, video_path,
                            ass_text, ext,
                            export_service.field_language(drama, ass_options.get("field", "en")),
                            description=f"Burned-in video export (title #{drama_id})")


# ---------------------------------------------------------------------------
# Parity E17: soft subtitle track muxed into the video
# ---------------------------------------------------------------------------

def _write_chapters_file(drama_id, video_path, tmp) -> str | None:
    """FFMETADATA of the title's topic chapters in `tmp`, or None when it has none."""
    chapters = topic_chapter_service.chapters_for(drama_id)
    if not chapters:
        return None
    total_s = media_inspect.duration_seconds(video_path) or (chapters[-1]["start"] + 1)
    name = "chapters.ffmeta"
    with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
        f.write(dub_narration.narration_ffmetadata(
            [(c["start"], c["title"]) for c in chapters], int(total_s * 1000)))
    return name


def _softsub_video_job(job_id, drama_id, video_path, sub_text, ext, language, label,
                       sub_format="srt"):
    background_jobs.update_progress(job_id, 0.1, "Adding the subtitle track...")
    with _fixed_write_errors(), storage.job_workdir(job_id) as tmp:
        sub_name = f"subs.{sub_format}"
        with open(os.path.join(tmp, sub_name), "w", encoding="utf-8") as f:
            f.write(sub_text)
        out_name = f"out{ext}"
        cmd = video_export.mux_soft_subtitles_cmd(video_path, sub_name, out_name, language,
                                                  sub_format, _write_chapters_file(drama_id, video_path, tmp))
        _run_video_ffmpeg(job_id, cmd, tmp)
        final = artifact_service.output_path(drama_id, "softsub_video",
                                             f"softsub_video_{drama_id}{ext}")
        _move_labelled(drama_id, "softsub_video", os.path.join(tmp, out_name), final, label)
    background_jobs.update_progress(job_id, 1.0, "Video ready.")


def start_softsub_video_export(drama_id: int, field: str = "en",
                               include_notes: bool = False,
                               subtitle_format: str = "srt") -> dict:
    """Starts the Export stage's softsub "Generate subtitled episode" as
    thread job `softsub_video_<drama_id>`: the SRT for `field` (en, zh or
    bilingual) is added as a selectable subtitle track, video and audio
    are stream-copied. .mp4/.mkv sources keep their container, anything
    else (.webm, .mov, ...) becomes .mkv (srt). subtitle_format "ass" muxes
    the burned-in export's ASS (overlapping cues and speaker colours kept)
    and always writes .mkv. Output kind "softsub_video".
    Raises NotFoundError, InvalidInputError (no lines, no source video,
    bad field or subtitle_format), DependencyUnavailableError (ffmpeg missing), ConflictError
    (a video export already running). Returns {"job_id": ...}."""
    drama = _get_drama(drama_id)
    if not db.load_line_objects(drama_id):
        raise InvalidInputError("This title has no lines to export.")
    video_path = _source_video(drama, drama_id)
    if subtitle_format not in SOFTSUB_FORMATS:
        raise InvalidInputError("Unknown subtitle format.")
    if subtitle_format == "ass":
        sub_text = export_service.generate_ass_text(
            drama_id, field=field, include_notes=include_notes,
            frame_aspect=export_service.video_frame_aspect(video_path))
        ext = ".mkv"
    else:
        sub_text = export_service.generate_subtitle_text(drama_id, "srt", field,
                                                         include_notes=include_notes)
        ext = video_export.softsub_output_extension(video_path)
    _require_ffmpeg()
    job_id = f"softsub_video_{drama_id}"
    # A bilingual track has no single language.
    language = ISO_639_2.get(export_service.field_language(drama, field), "und")
    return _start_video_job(drama_id, job_id, _softsub_video_job, job_id, drama_id, video_path,
                            sub_text, ext, language, export_service.field_language(drama, field),
                            subtitle_format,
                            description=f"Soft-subtitle video export (title #{drama_id})")


# ---------------------------------------------------------------------------
# Parity E19: the video with the dub audio
# ---------------------------------------------------------------------------

def _dubbed_video_job(job_id, drama_id, video_path, dub_path, ext, keep_original_at_db, label):
    background_jobs.update_progress(job_id, 0.1, "Rendering dubbed video...")
    with _fixed_write_errors(), storage.job_workdir(job_id) as tmp:
        out_name = f"out{ext}"
        cmd = video_export.replace_audio_with_dub_cmd(video_path, dub_path, out_name,
                                                      keep_original_at_db)
        _run_video_ffmpeg(job_id, cmd, tmp)
        final = artifact_service.output_path(drama_id, "dubbed_video",
                                             f"dubbed_video_{drama_id}{ext}")
        _move_labelled(drama_id, "dubbed_video", os.path.join(tmp, out_name), final, label)
    background_jobs.update_progress(job_id, 1.0, "Video ready.")


def start_dubbed_video_export(drama_id: int, keep_original: bool = False) -> dict:
    """Starts the Export stage's "Export video with dub audio" as thread job
    `dubbed_video_<drama_id>`: the drama's dub track replaces the video's
    audio, or with keep_original the original audio is mixed in quietly
    underneath (-20 dB). Output kind "dubbed_video", same container as the
    source. Raises NotFoundError, InvalidInputError (no source video, no
    dub track yet), DependencyUnavailableError (ffmpeg missing),
    ConflictError (a video export or the drama's dub job already running).
    Returns {"job_id": ...}."""
    drama = _get_drama(drama_id)
    video_path = _source_video(drama, drama_id)
    dub_path = os.path.join(db.drama_dir(drama_id), "dub_track.wav")
    if not os.path.isfile(dub_path):
        raise InvalidInputError("There is no dub track for this title.")
    if not isinstance(keep_original, bool):
        raise InvalidInputError("keep_original must be true or false.")
    _require_ffmpeg()
    # The narration run rewrites the title's line timings and audio, so a video
    # exported mid-run would mix old and new.
    narration_job = background_jobs.get_status(listen_service.narration_job_id(drama_id))
    if narration_job and narration_job["status"] in ("running", "queued"):
        raise ConflictError("The dub is still being generated; export the video when it finishes.")
    job_id = f"dubbed_video_{drama_id}"
    ext = os.path.splitext(video_path)[1].lower()
    if ext not in VIDEO_EXTENSIONS:
        ext = ".mp4"
    return _start_video_job(drama_id, job_id, _dubbed_video_job, job_id, drama_id, video_path,
                            dub_path, ext, _DUB_ORIGINAL_DB if keep_original else None,
                            export_service.narration_language(drama),
                            description=f"Dubbed video export (title #{drama_id})")
