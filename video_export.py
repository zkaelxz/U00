"""
video_export.py -- turns your reviewed lines + a source video into a
finished, fully-subtitled episode file. Two modes:

  - Hardsub (burn-in): subtitles are drawn permanently into the video
    frames. Always visible, works everywhere, can't be toggled off.
  - Softsub (mux): subtitles are added as a separate selectable track
    inside the video container. Toggleable in players that support it
    (VLC, most desktop players); less universally supported on mobile/
    some streaming apps than hardsub.

Requires ffmpeg on PATH (same requirement as the rest of the app).
"""

import os
import subprocess
import tempfile
from lib.no_window import NO_WINDOW

# What a stored source (an upload or a download with one of
# media_upload_service's AUDIO/VIDEO_EXTENSIONS) is read as, plus aac,
# mpegts and flv, which a mislabelled download often really is, and avi,
# asf, mpeg, aiff, w64 and caf, which a library from before the extension
# check can still hold. Not hls, dash, concat or any other format that
# names further files or URLs.
LOCAL_MEDIA_FORMATS = "mov,matroska,mp3,wav,flac,ogg,aac,mpegts,flv,avi,asf,mpeg,aiff,w64,caf"


def extract_audio_cmd(video_path: str, out_path: str) -> list:
    """ffmpeg command for the 16 kHz mono audio the transcribers read: lossless
    FLAC for a .flac out_path, otherwise PCM wav (the codec follows the name
    because ffmpeg rejects PCM in a FLAC container)."""
    flac = out_path.lower().endswith(".flac")
    # ffmpeg's FLAC encoder keeps a 24-bit source at 24 bits, doubling the file;
    # the transcribers read 16-bit, as the wav path writes.
    codec = ["-acodec", "flac", "-sample_fmt", "s16"] if flac else ["-acodec", "pcm_s16le"]
    return ["ffmpeg", "-y", *local_input(), "-i", video_path, "-vn",
            *codec, "-ar", "16000", "-ac", "1", out_path]


def local_input(formats: str = LOCAL_MEDIA_FORMATS) -> list:
    """Input options for the -i after them. A file named .mp4 could
    really be a playlist or manifest naming network URLs, so ffmpeg may
    open only local files, and only as `formats`: the protocol whitelist
    alone is not enough, since ffmpeg 6.1's DASH demuxer opens http
    fragment URLs even under `-protocol_whitelist file`."""
    return ["-protocol_whitelist", "file", "-format_whitelist", formats]


def burn_video_codec_args(ext: str) -> list:
    """Video encoder options for a burned-in export in container `ext`.
    8-bit yuv420p is pinned because a 10-bit source otherwise comes out as
    High 10, which phones, TVs and Chrome refuse to play. Not GPU-encoded:
    that would compete with Live for the GPU."""
    if ext == ".webm":
        # VP9's defaults are several times slower at the same quality.
        return ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-row-mt", "1",
                "-cpu-used", "4", "-pix_fmt", "yuv420p"]
    args = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
    # faststart lets a downloaded file play before it has fully loaded.
    return args + ["-movflags", "+faststart"] if ext in (".mp4", ".mov") else args


def burn_video_fps(fps: float | None) -> float:
    """The frame rate to draw a burned-in export at, for a source whose own is `fps` (None when it names none).
    A line can only be drawn on a picture that is there, and a still-picture video or a screen recording has few of
    them, so short lines would never show. A browser recording also counts as 1000 a second, which most phones
    and TVs refuse."""
    return 60 if not fps or fps > 60 else 25 if fps < 20 else fps


def burn_video_filter(fps: float | None, subtitles: str, *, from_start: bool = False) -> str:
    """The -vf chain every burned-in render uses. `subtitles` is the subtitles filter's file argument, already
    safe to put in a filter string. from_start is for a cut that begins part-way into the source."""
    # start_time holds the first picture from the start of the cut: a still-picture video can have none there for
    # seconds, and the lines before it would be missing.
    start = ":start_time=0" if from_start else ""
    # The crop only acts on an odd width or height, which the 4:2:0 H.264 encoder refuses; padding it instead
    # leaves a black line.
    return f"fps={burn_video_fps(fps)}{start},subtitles={subtitles},crop=trunc(iw/2)*2:trunc(ih/2)*2"


PREVIEW_CLIP_TIMEOUT_SECONDS = 120.0
# ffmpeg stops writing the preview clip at this size (-fs), so a
# pathological source can't fill the disk within the timeout.
PREVIEW_CLIP_MAX_BYTES = 200 * 1024 * 1024


def render_preview_clip(video_path: str, ass_text: str, out_path: str, start: float, end: float,
                        timeout: float = PREVIEW_CLIP_TIMEOUT_SECONDS, *, fps: float | None = None):
    """A short [start, end) cut of the source with `ass_text`
    burned in -- for checking the current subtitle style over real video
    before a full export. `ass_text` must already be timed to the clip
    (subtitle_formats.lines_for_clip). `fps` is the source's own frame rate
    (see burn_video_fps). Re-encoded at a fast
    preset since it's thrown away after viewing. ffmpeg is killed after
    `timeout` seconds and TimeoutError (fixed text, no paths) is raised, so
    a hung ffmpeg can't keep a preview job running forever. The input is
    read with the file protocol only, and the output stops at
    PREVIEW_CLIP_MAX_BYTES."""
    fd, ass_path = tempfile.mkstemp(prefix="baihe_tmp_", suffix=".ass")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(ass_text)
    try:
        # -fs bounds the output size.
        cmd = ["ffmpeg", "-y", *local_input(),
               "-ss", str(max(start, 0.0)), "-i", video_path,
               "-t", str(max(end - start, 0.1)),
               "-vf", burn_video_filter(fps, f"'{_escape_filter_path(ass_path)}'", from_start=True),
               "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
               "-c:a", "aac",
               "-fs", str(PREVIEW_CLIP_MAX_BYTES), out_path]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            # subprocess.run has already killed ffmpeg; fixed text (no paths).
            raise TimeoutError("ffmpeg took too long rendering the preview clip and was "
                               "stopped.") from None
    finally:
        os.unlink(ass_path)
    return out_path


def _escape_filter_path(path: str) -> str:
    # ffmpeg's subtitles filter needs escaped colons/backslashes in the path.
    # Callers wrap the result in single quotes (subtitles='...'), where a
    # backslash can't escape a quote: close the quote, add \', reopen it.
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "'\\\\\\''")


def softsub_output_extension(video_path: str) -> str:
    """.mp4 and .mkv sources keep their container; everything else becomes
    .mkv, because MP4 refuses stream-copied VP8/VP9/Opus and the like while
    Matroska accepts whatever codec the source holds."""
    ext = os.path.splitext(video_path)[1].lower()
    return ext if ext in (".mp4", ".mkv") else ".mkv"


def mux_soft_subtitles_cmd(video_path: str, srt_path: str, out_path: str,
                           language: str = "eng", sub_format: str = "srt",
                           chapters_path: str | None = None) -> list:
    """The ffmpeg argument list the API's softsub export job runs
    (cancellably, with a timeout).
    sub_format "ass" keeps the ASS styling and needs a .mkv output: MP4's
    mov_text cannot hold it, and ffmpeg would silently drop the styling."""
    ext = os.path.splitext(out_path)[1].lower()
    if sub_format == "ass":
        if ext != ".mkv":
            raise ValueError("ASS soft subtitles need a .mkv output.")
        sub_codec = "ass"
    elif sub_format == "srt":
        sub_codec = "mov_text" if ext == ".mp4" else "srt"
    else:
        raise ValueError(f"Unknown subtitle format: {sub_format}")
    # An FFMETADATA file of chapters replaces the source's own: they are the ones the person sees in Baihe.
    chapters = ([*local_input("ffmetadata"), "-i", chapters_path, "-map_chapters", "2"]
                if chapters_path else [])
    return [
        "ffmpeg", "-y", *local_input(), "-i", video_path, *local_input(sub_format), "-i", srt_path,
        *chapters,
        # "?": a video with no audio track (a screen capture, a silent clip) is valid input.
        "-map", "0:v", "-map", "0:a?", "-map", "1:s",
        "-c:v", "copy", "-c:a", "copy", "-c:s", sub_codec,
        "-metadata:s:s:0", f"language={language}",
        out_path,
    ]


def replace_audio_with_dub_cmd(video_path: str, dub_audio_path: str, out_path: str,
                               keep_original_at_db: float | None = None) -> list:
    """The ffmpeg argument list the API's dubbed-video export job runs."""
    if keep_original_at_db is not None:
        return [
            "ffmpeg", "-y", *local_input(), "-i", video_path, *local_input("wav"),
            "-i", dub_audio_path,
            "-filter_complex",
            # normalize=0 stops amix scaling each input by 1/N (dub ~6 dB quiet); the
            # limiter guards the now-unscaled sum, and level=0 stops its auto makeup gain.
            f"[0:a]volume={float(keep_original_at_db)}dB[orig];[orig][1:a]amix=inputs=2:duration=first:normalize=0,"
            "alimiter=limit=0.977:level=0[aout]",
            "-map", "0:v", "-map", "[aout]", "-c:v", "copy", out_path,
        ]
    return [
        "ffmpeg", "-y", *local_input(), "-i", video_path, *local_input("wav"),
        "-i", dub_audio_path,
        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-shortest", out_path,
    ]


# The pictures copied into an MP4 as they are. Any other either can't go in one (VP8) or plays almost nowhere from one.
MP4_VIDEO_CODECS = frozenset(("h264", "hevc", "av1", "vp9", "mpeg4"))
# The sound each file type keeps as it is; any other becomes AAC. ffmpeg would also copy Opus, FLAC or PCM into an
# MP4, but many phones and TVs then play the picture in silence, and it refuses low-rate MP3 there and some
# QuickTime formats in an MKV.
KEPT_AUDIO_CODECS = {
    ".mp4": frozenset(("aac", "ac3", "eac3")),
    ".mkv": frozenset(("aac", "ac3", "eac3", "mp3", "mp2", "opus", "vorbis", "flac", "alac", "dts", "truehd",
                       "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be")),
}


def export_video_cmd(video_path: str, out_path: str, *, video_codec: str | None, fps: float | None,
                     audio_codecs: list, subtitles: list, burn: bool = False, dub_path: str | None = None,
                     dub_language: str = "und", keep_original: bool = True, dub_first: bool = False,
                     chapters_path: str | None = None) -> list:
    """The ffmpeg argument list the API's "Export video" job runs, for a .mp4 or .mkv `out_path`.

    video_codec, fps and audio_codecs are the source's, as ffprobe gives them. subtitles is a list of
    (.srt or .ass file, ISO 639-2 language): a track each with the first one on, or with `burn` one .ass
    file drawn into the picture. That file's name goes into a filter string unescaped, so it must be a plain
    name in ffmpeg's working folder. The dub joins the source's sound, or stands in for it when keep_original
    is off; dub_first makes it the track that plays by default."""
    ext = os.path.splitext(out_path)[1].lower()
    mp4 = ext == ".mp4"
    files = [(LOCAL_MEDIA_FORMATS, video_path)]
    # V rather than v: cover art counts as a video stream too.
    maps = ["-map", "0:V:0"]

    # "?" is a track ffprobe can't name (a phone's spatial audio): ffmpeg fails the whole run over one.
    tracks = [(f"0:a:{i}", "copy" if codec in KEPT_AUDIO_CODECS[ext] else "aac")
              for i, codec in enumerate(audio_codecs) if codec != "?"]
    dub = None
    if dub_path:
        dub = (f"{len(files)}:a:0", "aac")
        files.append(("wav", dub_path))
        original = tracks if keep_original else []
        dub_first = dub_first or not original
        tracks = [dub, *original] if dub_first else [*original, dub]
    sound = []
    for i, track in enumerate(tracks):
        maps += ["-map", track[0]]
        sound += [f"-c:a:{i}", track[1]]
        if track is dub or (dub and dub_first):
            # A dub that plays first is also first in the file, for players that ignore the flag. Otherwise the source's
            # own flags stand: its main track need not be its first.
            sound += [f"-disposition:a:{i}", "default" if track is dub and dub_first else "-default"]
        if track is dub:
            # In an MP4 many players show a track's handler name and not its title.
            sound += [f"-metadata:s:a:{i}", f"language={dub_language}",
                      f"-metadata:s:a:{i}", "handler_name=Dub" if mp4 else "title=Dub"]

    if burn:
        picture = ["-vf", burn_video_filter(fps, subtitles[0][0]),
                   *burn_video_codec_args(ext)]
        text = []
    else:
        picture = ["-c:v", "copy"]
        if mp4:
            # ffmpeg tags HEVC hev1 in an MP4, which Apple's players refuse.
            picture += [*(["-tag:v", "hvc1"] if video_codec == "hevc" else []), "-movflags", "+faststart"]
        text = ["-c:s", "mov_text" if mp4 else "copy"]
        for i, (path, language) in enumerate(subtitles):
            maps += ["-map", f"{len(files)}:s:0"]
            files.append((os.path.splitext(path)[1].lstrip("."), path))
            text += [f"-metadata:s:s:{i}", f"language={language}", f"-disposition:s:{i}", "0" if i else "default"]

    if chapters_path:
        # As in mux_soft_subtitles_cmd: these are the chapters the person sees in Baihe.
        maps += ["-map_chapters", str(len(files))]
        files.append(("ffmetadata", chapters_path))
    inputs = [arg for formats, path in files for arg in (*local_input(formats), "-i", path)]
    # Old AVI-style videos leave out when some pictures are shown. An MKV can't be written without those times and an
    # MP4 gets wrong ones, so ffmpeg works them out as it reads the source, the first input. Not for H.264 and HEVC:
    # there its answer is one picture late.
    times = [] if video_codec in ("h264", "hevc") else ["-fflags", "+genpts"]
    return ["ffmpeg", "-y", *times, *inputs, *maps, *picture, *sound, *text, out_path]


def progress_seconds(line: str) -> float | None:
    """How much of the output one line of ffmpeg's `-progress` report says is written, or None for any other
    line. out_time_ms is skipped on purpose: it holds microseconds as well, whatever its name says."""
    key, _, value = line.strip().partition("=")
    if key != "out_time_us":
        return None
    try:
        return max(int(value) / 1_000_000, 0.0)
    except ValueError:      # "N/A" until the first frame is out
        return None
