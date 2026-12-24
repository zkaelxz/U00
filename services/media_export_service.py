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

"Export video" (kind "export_video") puts the subtitles, as tracks or burned
in, and the dub in one MP4 or MKV; the three above each do one of those and
keep the options it leaves out (both languages in one track or burned in, the
source's own file type, the quiet mix).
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
import subtitle_ass
import video_export
from services import artifact_service, export_service, listen_service, ownership_service, topic_chapter_service
from services.media_upload_service import VIDEO_EXTENSIONS
from lib import proc
from lib.errors import (ConflictError, DependencyUnavailableError,
                                      InvalidInputError)

_FFMPEG_MISSING = "ffmpeg is not installed or not on PATH, which this export requires."
_FFPROBE_MISSING = "ffprobe is not installed or not on PATH, which this export requires."
_FFMPEG_TOO_LONG = "ffmpeg took too long and was stopped."
_FFMPEG_FAILED = "ffmpeg failed to produce the export."
# Stream-copy and audio-only re-encodes are fast; this only stops a hung ffmpeg.
_VIDEO_TIMEOUT_S = 4 * 3600
SOFTSUB_FORMATS = ("srt", "ass")
_VIDEO_JOB_PREFIXES = ("burned_video_", "softsub_video_", "dubbed_video_", "export_video_")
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


def _refuse_second_video_export(drama_id: int):
    for prefix in _VIDEO_JOB_PREFIXES:
        job = background_jobs.get_status(f"{prefix}{drama_id}")
        if job and job["status"] in ("running", "queued"):
            raise ConflictError(f"A video export is already running for title {drama_id}.")


def _start_video_job(drama_id: int, job_id: str, target, *args, description: str) -> dict:
    """One video export per drama at a time (each is a long ffmpeg run over
    the same source video). The check and the start happen under one lock,
    so two requests at once can't both pass the check."""
    with _video_start_lock:
        _refuse_second_video_export(drama_id)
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
        raise RuntimeError(_FFMPEG_TOO_LONG) from None
    except (subprocess.CalledProcessError, OSError):
        raise RuntimeError(_FFMPEG_FAILED) from None


def _run_ffmpeg_with_progress(job_id, cmd, cwd, duration_s, message):
    """As _run_video_ffmpeg, but the job's progress follows ffmpeg's own report
    of how much it has written, and it runs at a lower priority: burning in uses
    every core, and a Live session on this PC must not fall behind for it."""
    end = {"returncode": None, "timed_out": False, "cancelled": False}
    # The limit is for an ffmpeg that hangs, so it stays far above what burning in takes: on a slow PC, many times a 4K
    # video's own length.
    timeout = max(_VIDEO_TIMEOUT_S, 50 * duration_s)
    try:
        for event in proc.stream_tree(
                [cmd[0], "-nostats", "-progress", "pipe:1", *cmd[1:]], timeout, cwd=cwd,
                cancel=lambda: background_jobs.is_cancel_requested(job_id),
                on_start=lambda pid: background_jobs.note_child(job_id, pid), low_priority=True):
            if "line" not in event:
                end = event
                continue
            written = video_export.progress_seconds(event["line"])
            if written is not None:
                # With no known length (0) it stays at 0, but a report still shows the job isn't stuck.
                done = min(written / duration_s, 0.99) if duration_s > 0 else 0.0
                background_jobs.update_progress(job_id, done, message)
    except OSError:
        raise RuntimeError(_FFMPEG_FAILED) from None
    if end["cancelled"]:
        raise background_jobs.JobCancelled(job_id)
    if end["timed_out"]:
        raise RuntimeError(_FFMPEG_TOO_LONG)
    if end["returncode"] != 0:
        raise RuntimeError(_FFMPEG_FAILED)


def _audiobook_job(job_id, drama_id, lines, ddir, title, narrate_original, language):
    background_jobs.update_progress(job_id, 0.1, "Encoding audiobook...")
    with _fixed_write_errors(), storage.job_workdir(job_id) as tmp:
        tmp_out = os.path.join(tmp, "audiobook.m4b")
        try:
            dub_narration.export_narration_m4b(lines, ddir, title=title, out_path=tmp_out,
                                     narrate_original=narrate_original,
                                     cancel_job_id=job_id)
        except subprocess.TimeoutExpired:
            raise RuntimeError(_FFMPEG_TOO_LONG) from None
        except (subprocess.CalledProcessError, OSError):
            raise RuntimeError(_FFMPEG_FAILED) from None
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


def _burned_video_job(job_id, drama_id, video_path, ass_text, fps, ext, language):
    background_jobs.update_progress(job_id, 0.1, "Rendering video...")
    with _fixed_write_errors(), storage.job_workdir(job_id) as tmp:
        # A fixed, plain subtitle filename in the working folder means the
        # filter string needs no path escaping and holds nothing client-supplied.
        with open(os.path.join(tmp, "subs.ass"), "w", encoding="utf-8") as f:
            f.write(ass_text)
        out_name = f"out{ext}"
        cmd = ["ffmpeg", "-y", *video_export.local_input(), "-i", video_path,
               "-vf", f"fps={video_export.burn_video_fps(fps)},subtitles=subs.ass",
               *video_export.burn_video_codec_args(ext), "-c:a", "copy", out_name]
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
    lines, no source video or one with no picture, bad style),
    DependencyUnavailableError (ffmpeg or ffprobe missing), ConflictError
    (already running). Returns {"job_id": ...}."""
    drama = _get_drama(drama_id)
    if not db.load_line_objects(drama_id):
        raise InvalidInputError("This title has no lines to export.")
    video_path = _source_video(drama, drama_id)
    ass_text = export_service.generate_ass_text(
        drama_id, frame_aspect=export_service.video_frame_aspect(video_path), **ass_options)
    _require_ffmpeg()
    # This also refuses a sound file with cover art, on which ffmpeg's fps step never ends.
    fps = probe_source(video_path).fps
    job_id = f"burned_video_{drama_id}"
    ext = os.path.splitext(video_path)[1].lower()
    if ext not in VIDEO_EXTENSIONS:
        ext = ".mp4"
    return _start_video_job(drama_id, job_id, _burned_video_job, job_id, drama_id, video_path,
                            ass_text, fps, ext,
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


def _dub_track(drama_id: int) -> str:
    dub_path = os.path.join(db.drama_dir(drama_id), "dub_track.wav")
    if not os.path.isfile(dub_path):
        raise InvalidInputError("There is no dub track for this title.")
    return dub_path


def _refuse_while_narrating(drama_id: int):
    # The narration run rewrites the title's line timings and audio, so a video
    # exported mid-run would mix old and new.
    narration_job = background_jobs.get_status(listen_service.narration_job_id(drama_id))
    if narration_job and narration_job["status"] in ("running", "queued"):
        raise ConflictError("The dub is still being generated; export the video when it finishes.")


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
    dub_path = _dub_track(drama_id)
    if not isinstance(keep_original, bool):
        raise InvalidInputError("keep_original must be true or false.")
    _require_ffmpeg()
    _refuse_while_narrating(drama_id)
    job_id = f"dubbed_video_{drama_id}"
    ext = os.path.splitext(video_path)[1].lower()
    if ext not in VIDEO_EXTENSIONS:
        ext = ".mp4"
    return _start_video_job(drama_id, job_id, _dubbed_video_job, job_id, drama_id, video_path,
                            dub_path, ext, _DUB_ORIGINAL_DB if keep_original else None,
                            export_service.narration_language(drama),
                            description=f"Dubbed video export (title #{drama_id})")


# ---------------------------------------------------------------------------
# "Export video": subtitles and dub in one MP4 or MKV
# ---------------------------------------------------------------------------

# The line texts each language choice exports. The first is the track that is on by default.
_EXPORT_FIELDS = {"en": ("en",), "zh": ("zh",), "both": ("en", "zh")}


def probe_source(video_path: str) -> media_inspect.MediaAnalysis:
    """What ffprobe says of a title's video, for a run that needs its picture. A file without one, one that can't
    be read, or no ffprobe is a fixed-text error."""
    try:
        source = media_inspect.analysis_from_probe(media_inspect.run_ffprobe(video_path),
                                                   os.path.basename(video_path))
    except (media_inspect.ProbeError, OSError) as exc:
        if getattr(exc, "reason", None) == "missing":
            raise DependencyUnavailableError(_FFPROBE_MISSING) from None
        raise InvalidInputError("The source video could not be read.") from None
    if not source.has_video:
        raise InvalidInputError("The source file has no picture, only sound.")
    return source


def _video_seconds(drama_id: int, drama: dict, source: media_inspect.MediaAnalysis) -> float:
    """The source video's length, or 0 when nothing tells it. A browser
    recording doesn't say, but the sound the app took out of it does."""
    if source.duration_seconds:
        return source.duration_seconds
    audio_path = drama_file_path(drama_id, drama.get("audio_filename"))
    return (media_inspect.duration_seconds(audio_path) if audio_path else None) or 0.0


def _export_video_job(job_id, drama_id, video_path, ext, duration_s, subtitles, sub_format,
                      cmd_options, label):
    message = "Burning in the subtitles..." if cmd_options["burn"] else "Adding the subtitles..."
    background_jobs.update_progress(job_id, 0.0, message)
    with _fixed_write_errors(), storage.job_workdir(job_id) as tmp:
        files = []
        for i, (text, language) in enumerate(subtitles):
            name = f"subs{i}.{sub_format}"
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                f.write(text)
            files.append((name, language))
        out_name = f"out{ext}"
        cmd = video_export.export_video_cmd(
            video_path, out_name, subtitles=files,
            chapters_path=_write_chapters_file(drama_id, video_path, tmp), **cmd_options)
        _run_ffmpeg_with_progress(job_id, cmd, tmp, duration_s, message)
        out = os.path.join(tmp, out_name)
        final = artifact_service.output_path(drama_id, "export_video", f"export_video_{drama_id}{ext}")
        try:
            _move_labelled(drama_id, "export_video", out, final, label)
        except PermissionError:
            # Windows won't replace a file that a player or a download has open, and the encode may have taken an
            # hour. Beside it the new one is still the one offered (the newest is), and the next export clears both.
            final = artifact_service.output_path(drama_id, "export_video", f"export_video_{drama_id}_2{ext}")
            _move_labelled(drama_id, "export_video", out, final, label)
    background_jobs.update_progress(job_id, 1.0, "Video ready.")


def start_export_video(drama_id: int, container: str = "mp4", subtitles: str = "soft", field: str = "en",
                       subtitle_format: str = "srt", dub: str = "none", default_audio: str = "original",
                       ass: dict | None = None) -> dict:
    """Starts the Export stage's "Export video" as thread job
    `export_video_<drama_id>`, output kind "export_video": the source video as
    `container` ("mp4" or "mkv") with

    - its subtitles in `field` ("en", "zh" or "both"), either "soft" (a track
      per language; the picture is copied) or "burned" (one language drawn in,
      which re-encodes the picture on the CPU). subtitle_format "ass" is for
      soft tracks in an MKV. `ass` is generate_ass_text's options, for both
      ways ASS is used here;
    - its dub: "none", "add" (another audio track, with default_audio,
      "original" or "dub", the one that plays) or "replace".

    The caller has checked each choice against its list. Raises NotFoundError,
    InvalidInputError (no source video or dub, choices that don't go together,
    a picture an MP4 can't hold), DependencyUnavailableError (ffmpeg or ffprobe
    missing) and ConflictError (no text in a chosen language, a video export or
    the dub already running). Returns {"job_id": ...}."""
    drama = _get_drama(drama_id)
    burn = subtitles == "burned"
    if burn and field == "both":
        raise InvalidInputError("Only one language can be burned in here. Pick one, or keep both as subtitle tracks.")
    if not burn and subtitle_format == "ass" and container == "mp4":
        raise InvalidInputError("An MP4 can't hold ASS subtitles. Pick SRT, or export an MKV.")
    video_path = _source_video(drama, drama_id)
    dub_path = None if dub == "none" else _dub_track(drama_id)
    _require_ffmpeg()
    if dub_path:
        _refuse_while_narrating(drama_id)
    # _start_video_job checks again under its lock; here it saves the reads below, and their errors, for a run
    # that can't start.
    _refuse_second_video_export(drama_id)
    source = probe_source(video_path)
    if not burn and container == "mp4" and source.video_codec not in video_export.MP4_VIDEO_CODECS:
        raise InvalidInputError("This video won't work in an MP4 as it is. Export an MKV, or burn the subtitles in.")
    sub_format = "ass" if burn else subtitle_format
    if sub_format == "ass":
        aspect = export_service.video_frame_aspect(video_path)
        texts = [export_service.generate_ass_text(drama_id, field=f, frame_aspect=aspect, **(ass or {}))
                 for f in _EXPORT_FIELDS[field]]
    else:
        texts = [export_service.generate_subtitle_text(drama_id, "srt", f) for f in _EXPORT_FIELDS[field]]
        if container == "mp4":
            # ffmpeg makes an MP4's track from the SRT by way of ASS, where a line's "C:\new" would break after "C:".
            texts = [subtitle_ass.plain_backslashes(text) for text in texts]
    languages = [ISO_639_2.get(export_service.field_language(drama, f), "und") for f in _EXPORT_FIELDS[field]]
    job_id = f"export_video_{drama_id}"
    return _start_video_job(
        drama_id, job_id, _export_video_job, job_id, drama_id, video_path, f".{container}",
        _video_seconds(drama_id, drama, source), list(zip(texts, languages)), sub_format,
        {"video_codec": source.video_codec, "fps": source.fps,
         "audio_codecs": [t.codec for t in source.audio_tracks], "burn": burn, "dub_path": dub_path,
         "dub_language": ISO_639_2.get(export_service.narration_language(drama), "und"),
         "keep_original": dub != "replace", "dub_first": default_audio == "dub"},
        export_service.field_language(drama, "bilingual" if field == "both" else field),
        description=f"Video export (title #{drama_id})")
