"""
media_inspect.py -- a lightweight "what is this file?" probe for a
media file dropped before a drama/project even exists (the services call
into this). Pure ffprobe + filename/duration heuristics, no model
loading -- deliberately cheap enough to run on every file a user is just
considering, not only ones they've already committed to.

The content-type guess and suggested pipeline are advisory only, shown to the
user before anything is applied -- this module never writes to the database
or touches session state; the caller decides what, if anything, to do with
the result.
"""
import dataclasses
import json
import math
import os
import shutil
import subprocess
import tempfile
from typing import Optional

import video_export
from lib import proc
from lib.no_window import NO_WINDOW


class ProbeError(Exception):
    """ffprobe failed, isn't installed, or the file isn't one it can read.
    `reason` is "missing", "timeout" or "unreadable", for callers that show a
    fixed sentence instead of this message (which can hold the file's path)."""

    def __init__(self, message: str = "", reason: str = "unreadable"):
        super().__init__(message)
        self.reason = reason


@dataclasses.dataclass
class AudioTrack:
    index: int | None
    codec: str
    channels: int | None
    language: str | None


@dataclasses.dataclass
class SubtitleTrack:
    index: int | None
    codec: str
    language: str | None


# Text subtitle codecs ffmpeg can write back out as SRT or ASS. Picture codecs
# (PGS, DVD, DVB, XSUB) hold bitmaps, which need OCR, not a format conversion.
_ASS_CODECS = ("ass", "ssa")
_TEXT_CODECS = _ASS_CODECS + ("subrip", "srt", "webvtt", "mov_text", "text")
_PICTURE_CODECS = ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle")
MAX_SUBTITLE_BYTES = 2 * 1024 * 1024
EXTRACT_TIMEOUT_SECONDS = 120


def is_text_subtitle(codec: str) -> bool:
    return (codec or "").lower() in _TEXT_CODECS


def is_picture_subtitle(codec: str) -> bool:
    return (codec or "").lower() in _PICTURE_CODECS


class SubtitleExtractError(Exception):
    """`reason` is "not_subtitle", "image" (a picture track), "text" (not a picture track), "missing", "timeout", "failed" or "too_large"."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def picture_track_info(path: str, stream_index: int) -> dict:
    """{"index", "size": (width, height), "duration"} of a picture subtitle track, for drawing it over a
    canvas. The stream is looked up in the file's own probe, as extract_text_subtitle does."""
    try:
        probe = run_ffprobe(path)
    except ProbeError as exc:
        raise SubtitleExtractError("missing" if exc.reason == "missing" else "failed") from exc
    streams = [s for s in probe.get("streams") or [] if isinstance(s, dict)]
    stream = next((s for s in streams if s.get("index") == stream_index), None)
    if stream is None or stream.get("codec_type") != "subtitle":
        raise SubtitleExtractError("not_subtitle")
    if not is_picture_subtitle(str(stream.get("codec_name") or "")):
        raise SubtitleExtractError("text")
    # The track's own size is what its caption positions are written in; a file that omits it
    # falls back to the picture's size, then to full HD.
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    width = _pixels(stream.get("width")) or _pixels(video.get("width")) or 1920
    height = _pixels(stream.get("height")) or _pixels(video.get("height")) or 1080
    try:
        duration = float((probe.get("format") or {}).get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration <= 0:
        raise SubtitleExtractError("failed")
    return {"index": stream_index, "size": (width, height), "duration": duration}


def _pixels(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def extract_text_subtitle(path: str, stream_index: int) -> tuple[bytes, str]:
    """(file bytes, a filename ending .ass or .srt) for one embedded text track.
    The stream is looked up in the file's own probe, never taken on trust, so a
    client can't point ffmpeg at a video or audio stream."""
    try:
        probe = run_ffprobe(path)
    except ProbeError as exc:
        raise SubtitleExtractError("missing" if exc.reason == "missing" else "failed") from exc
    stream = next((s for s in probe.get("streams") or []
                   if isinstance(s, dict) and s.get("index") == stream_index), None)
    if stream is None or stream.get("codec_type") != "subtitle":
        raise SubtitleExtractError("not_subtitle")
    codec = str(stream.get("codec_name") or "").lower()
    if not is_text_subtitle(codec):
        raise SubtitleExtractError("image")
    # ASS keeps its styles and positions; everything else becomes plain SRT.
    fmt, name = ("ass", "track.ass") if codec in _ASS_CODECS else ("srt", "track.srt")
    if shutil.which("ffmpeg") is None:
        raise SubtitleExtractError("missing")
    # Written to a file, not piped: lib.proc.run_captured decodes stdout as text.
    with tempfile.TemporaryDirectory() as folder:
        out_path = os.path.join(folder, name)
        cmd = ["ffmpeg", "-y", "-v", "error", *video_export.local_input(), "-i", path,
               "-map", f"0:{stream_index}", "-fs", str(MAX_SUBTITLE_BYTES + 1), out_path]
        try:
            run = proc.run_captured(cmd, timeout=EXTRACT_TIMEOUT_SECONDS)
        except OSError as exc:
            raise SubtitleExtractError("missing") from exc
        if run.timed_out:
            raise SubtitleExtractError("timeout")
        if run.returncode != 0 or not os.path.exists(out_path):
            raise SubtitleExtractError("failed")
        if os.path.getsize(out_path) > MAX_SUBTITLE_BYTES:
            raise SubtitleExtractError("too_large")
        with open(out_path, "rb") as f:
            return f.read(), name


@dataclasses.dataclass
class MediaAnalysis:
    duration_seconds: float
    has_video: bool
    width: int | None
    height: int | None
    fps: float | None
    audio_tracks: list
    subtitle_tracks: list
    content_type_guess: str
    content_type_reason: str
    suggested_pipeline: list
    video_codec: str | None = None


# Keyword heuristics only -- no visual/audio content analysis. Values must
# stay in sync with services/drama_service.py's MEDIA_TYPE_OPTIONS; a root
# module doesn't import from services/ (services sit above it), so the
# overlap is duplicated rather than shared.
_STREAMER_KEYWORDS = ("vtuber", "stream", "live", "vod", "broadcast")
_ASMR_KEYWORDS = ("asmr", "binaural", "roleplay", " rp ", "-rp-")


def duration_seconds(path: str, timeout: int = 30) -> Optional[float]:
    """Best-effort media length via ffprobe; None when it can't be read, with
    the reason in the server log (callers carry on without a length)."""
    try:
        info = run_ffprobe(path, timeout=timeout)
        raw = (info.get("format") or {}).get("duration")
        seconds = float(raw or 0.0)
    except Exception as exc:
        _log_unreadable_length(path, exc)
        return None
    if not seconds or seconds != seconds or seconds in (float("inf"), float("-inf")):
        _log_unreadable_length(path, f"ffprobe reported no usable duration ({raw!r})")
        return None
    return seconds


# The length is probed again by every stage of a run (and every page that
# shows it), so one unreadable file would otherwise log the same line each time.
_LOGGED_UNREADABLE: set = set()
_LOGGED_UNREADABLE_MAX = 256


def _log_unreadable_length(path: str, reason) -> None:
    import sys
    # A job worker (it called process_worker.start_own_process_group) reads the
    # default library folder, not one the server was pointed at (tests, the
    # seeded e2e server), so its log could land in the wrong library; the
    # server logs that job's own failure.
    worker = sys.modules.get("jobs.process_worker")
    if worker is not None and worker.in_job_worker():
        return
    import applog
    from engine_backends.redaction import redact_secrets
    text = reason if isinstance(reason, str) else f"{type(reason).__name__}: {reason}"
    # ffprobe's own error starts with the input path; log lines never carry filesystem paths.
    text = text.replace(path, os.path.basename(path))
    key = (path, text)
    if key in _LOGGED_UNREADABLE:
        return
    if len(_LOGGED_UNREADABLE) >= _LOGGED_UNREADABLE_MAX:
        _LOGGED_UNREADABLE.clear()
    _LOGGED_UNREADABLE.add(key)
    applog.get_logger().warning(
        f"media length unknown for {os.path.basename(path)}: {redact_secrets(text)}")


def run_ffprobe(path: str, timeout: int = 30) -> dict:
    cmd = ["ffprobe", "-v", "error", *video_export.local_input(), "-print_format", "json",
           "-show_format", "-show_streams", path]
    try:
        # ffprobe writes UTF-8 JSON; text=True would decode with the locale code page (cp932,
        # cp1252), and a decode error in the reader thread leaves stdout as None.
        out = subprocess.run(cmd, check=True, capture_output=True, encoding="utf-8",
                             errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    except FileNotFoundError as exc:
        raise ProbeError("ffprobe isn't installed, or isn't on PATH.", "missing") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"ffprobe timed out after {timeout}s.", "timeout") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or str(exc)
        raise ProbeError(f"ffprobe couldn't read this file: {detail}") from exc
    if not out.stdout:
        raise ProbeError("ffprobe returned no output for this file.")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError("ffprobe returned output that isn't valid JSON.") from exc


def _parse_fps(rate: str | None):
    # ffprobe always reports r_frame_rate as "num/den" (e.g. "30000/1001"),
    # never a plain float.
    if not rate or rate == "0/0":
        return None
    try:
        num, den = rate.split("/")
        den = float(den)
        return float(num) / den if den else None
    except ValueError:
        return None


def analysis_from_probe(probe: dict, filename: str) -> MediaAnalysis:
    """Analyze `probe` (run_ffprobe output) for the file called `filename`: duration,
    resolution, fps and tracks, plus an advisory content-type guess and
    suggested pipeline. `filename` must be the user's original name, not a temp
    path, since the content-type guess reads keywords from it."""
    fmt = probe.get("format", {}) or {}
    try:
        duration = float(fmt.get("duration", 0.0) or 0.0)
    except (TypeError, ValueError):  # "N/A" for a stream with no known length
        duration = 0.0
    if not math.isfinite(duration):
        duration = 0.0

    has_video = False
    width = height = fps = video_codec = None
    audio_tracks = []
    subtitle_tracks = []
    for stream in probe.get("streams") or []:
        if not isinstance(stream, dict):
            continue
        codec_type = stream.get("codec_type")
        tags = stream.get("tags", {}) or {}
        language = tags.get("language")
        if language in ("und", "unk", ""):
            language = None
        if codec_type == "video":
            # A single embedded cover-art image (common in .mp3/.m4a files)
            # shows up as its own "video" stream -- exclude it, or an
            # audio-only file would get wrongly reported as having video.
            if (stream.get("disposition") or {}).get("attached_pic"):
                continue
            has_video = True
            video_codec = video_codec or stream.get("codec_name")
            width = stream.get("width")
            height = stream.get("height")
            fps = _parse_fps(stream.get("r_frame_rate"))
        elif codec_type == "audio":
            audio_tracks.append(AudioTrack(
                index=stream.get("index"), codec=stream.get("codec_name", "?"),
                channels=stream.get("channels"), language=language,
            ))
        elif codec_type == "subtitle":
            subtitle_tracks.append(SubtitleTrack(
                index=stream.get("index"), codec=stream.get("codec_name", "?"),
                language=language,
            ))

    content_type_guess, content_type_reason = _guess_content_type(
        filename, has_video, duration, audio_tracks)
    suggested_pipeline = _suggest_pipeline(content_type_guess, subtitle_tracks)

    return MediaAnalysis(
        duration_seconds=duration, has_video=has_video, width=width, height=height, fps=fps,
        audio_tracks=audio_tracks, subtitle_tracks=subtitle_tracks,
        content_type_guess=content_type_guess, content_type_reason=content_type_reason,
        suggested_pipeline=suggested_pipeline, video_codec=video_codec,
    )


def _guess_content_type(filename: str, has_video: bool, duration: float, audio_tracks: list) -> tuple:
    """Best-effort only -- filename keywords and coarse duration/track shape,
    never visual/audio content analysis. Returns one of
    services/drama_service.py's MEDIA_TYPE_OPTIONS values, plus a one-line
    reason to show the user (never applied silently)."""
    name = f" {filename.lower()} "
    if any(kw in name for kw in _STREAMER_KEYWORDS):
        return "streamer_vod", "filename suggests a stream recording/VOD"
    if not has_video:
        if any(kw in name for kw in _ASMR_KEYWORDS):
            return "asmr", "audio-only file with an ASMR-style filename"
        if len(audio_tracks) <= 1 and duration > 20 * 60:
            return "audio_drama", "long, single-track audio file"
        return "audio_drama", "audio-only file"
    return "video_drama", "has a video track"


def _suggest_pipeline(content_type_guess: str, subtitle_tracks: list) -> list:
    """A suggested, not applied, pipeline -- matches this app's existing
    'show the plan before executing' pattern."""
    steps = []
    if subtitle_tracks:
        langs = ", ".join(t.language or "unknown" for t in subtitle_tracks)
        steps.append(f"Import existing subtitle track ({langs}) instead of transcribing")
    else:
        steps.append("Transcribe (Whisper)")
        if content_type_guess != "asmr":
            steps.append("Diarize speakers")
    steps.append("Translate")
    steps.append("Export subtitles (ASS/VTT/SRT)")
    return steps
