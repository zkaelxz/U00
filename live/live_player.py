"""
live_player.py -- the rolling copy of a Live stream that the page plays
instead of the YouTube embed, so the picture can be held back to match the
captions on a stream the embed cannot rewind.

One recorder for a stream that carries picture and sound together (Twitch), else two, each a live_fetch.StreamPump feeding one ffmpeg that copies
(video) or re-encodes (audio, a few kbit/s) into a rolling HLS playlist in
the session folder: video.m3u8 and audio.m3u8. The page's player joins them
through the master.m3u8 written here. They are separate from the caption
capture, which stays exactly as it was, and, like it, ffmpeg opens nothing
itself (`-protocol_whitelist pipe`): every fetch goes through the pump and the
guarded proxy.

The two source streams stamp their packets on different clocks (a video
stream's first packet can read 2527 s where the audio's reads 1.4 s), so their
own timestamps cannot be used to line them up. Each ffmpeg instead restarts its
clock at its first packet, and live_fetch.SequenceAlign makes both pumps begin
at the same media sequence number, which on a broadcast's playlists is the same moment.
"""
import os
import re
import subprocess
from typing import Any
from urllib.parse import urlsplit

import background_jobs
from lib.no_window import NO_WINDOW
from live import live_fetch
from live.live_resolve import LiveCaptureError

SEGMENT_SECONDS = 4
# The page can delay up to 90 s; the rest is slack for the player to start behind.
LIST_SIZE = 40
DEFAULT_HEIGHT = 480
HEIGHTS = (360, 480, 720, 1080)


def video_ladder(height: int) -> list:
    """yt-dlp's format ladder for the picture: the best H.264 up to `height` (MPEG-TS holds
    H.264 but not the VP9 or AV1 a plain "best video" may pick), else the smallest, never the largest."""
    return [(f"bestvideo[height<={int(height)}][vcodec^=avc1]/worstvideo[vcodec^=avc1]", None)]


def muxed_ladder(height: int) -> list:
    """A stream that carries picture and sound together (Twitch) has no video-only formats: the
    best combined H.264 rendition up to `height` (MPEG-TS and browsers need H.264, and Twitch may
    also list HEVC or AV1), else any up to `height`, else the smallest."""
    return [(f"best[height<={int(height)}][vcodec^=avc1]/best[height<={int(height)}]/worst", None)]


def is_format_missing(exc: Exception) -> bool:
    """True when yt-dlp found the page but not the picture format asked for (as opposed to a
    stream that is offline, private or behind YouTube's sign-in check, which another format
    cannot cure)."""
    from live.live_resolve import OFFLINE_MESSAGE, SIGN_IN_CHECK_MESSAGE
    text = str(exc)
    return "requested format is not available" in text.lower() and not (
        text.startswith(SIGN_IN_CHECK_MESSAGE) or text.startswith(OFFLINE_MESSAGE))


def is_muxed_site(url: str) -> bool:
    """True for sites whose renditions are muxed, so one recorder keeps picture and sound together."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "twitch.tv" or host.endswith(".twitch.tv")


PLAYER_DIR = "player"

MASTER = "master.m3u8"
VIDEO_PLAYLIST = "video.m3u8"
AUDIO_PLAYLIST = "audio.m3u8"
# The only names the route serves: fixed playlists and numbered segments.
SERVED_NAME = re.compile(r"^(?:master|video|audio)\.m3u8$|^[va]_\d{6}\.ts$")

_MASTER_TEXT = (
    "#EXTM3U\n"
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="audio",DEFAULT=YES,AUTOSELECT=YES,URI="%s"\n'
    '#EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO="a"\n'
    "%s\n") % (AUDIO_PLAYLIST, VIDEO_PLAYLIST)


class Recorder:
    """One ffmpeg and the pump feeding it; stop it with live_translate.stop_capture,
    which reads these two attributes."""

    def __init__(self, proc: subprocess.Popen, pump: live_fetch.StreamPump):
        self.proc = proc
        self.pump = pump

    @property
    def error(self):
        return self.pump.error


def player_dir(out_dir: str) -> str:
    return os.path.join(out_dir, PLAYER_DIR)


def ffmpeg_cmd(kind: str, folder: str, whitelist: str) -> list:
    """The ffmpeg command for "video", "audio" or "muxed" (both together) writing into `folder`."""
    tracks = {"video": ["-an", "-c:v", "copy"], "audio": ["-vn", "-c:a", "aac", "-b:a", "128k"],
              "muxed": ["-c:v", "copy", "-c:a", "aac", "-b:a", "128k"]}[kind]
    prefix = "a" if kind == "audio" else "v"
    playlist = AUDIO_PLAYLIST if kind == "audio" else VIDEO_PLAYLIST
    return ["ffmpeg", "-y", "-loglevel", "error", "-protocol_whitelist", "pipe",
            "-format_whitelist", whitelist, "-i", "pipe:0", *tracks,
            "-f", "hls", "-hls_time", str(SEGMENT_SECONDS), "-hls_list_size", str(LIST_SIZE),
            "-hls_flags", "delete_segments",
            "-hls_segment_filename", os.path.join(folder, f"{prefix}_%06d.ts"),
            os.path.join(folder, playlist)]


def start_recorder(kind: str, source_url: str, folder: str, proxy: str | None = None,
                   align: live_fetch.SequenceAlign | None = None) -> Recorder:
    from live.live_translate import FFMPEG_FORMAT_WHITELIST
    group: dict[str, Any]
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW} if os.name == "nt"
             else {"start_new_session": True})
    proc = subprocess.Popen(ffmpeg_cmd(kind, folder, FFMPEG_FORMAT_WHITELIST), stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **group)
    try:
        pump = live_fetch.StreamPump(source_url, proc.stdin, proxy=proxy, align=align).start()
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    return Recorder(proc, pump)


class PlayerRecorders:
    """The video and audio recorders of one session."""

    def __init__(self, folder: str, recorders: list):
        self.folder = folder
        self.recorders = recorders

    def failure(self):
        """A fixed message once either recorder has failed, else None."""
        for rec in self.recorders:
            if rec.error:
                return rec.error
            if rec.proc.poll() not in (None, 0):
                return "The delayed player's recorder stopped."
        return None

    def stop(self, kill: bool = False):
        from live.live_translate import stop_capture
        for rec in self.recorders:
            stop_capture(rec, kill=kill)


_MUXED_MASTER_TEXT = (
    "#EXTM3U\n"
    "#EXT-X-STREAM-INF:BANDWIDTH=2000000\n"
    "%s\n") % VIDEO_PLAYLIST


def start_muxed_player(url: str, out_dir: str, proxy: str | None = None) -> PlayerRecorders:
    """One recorder for a stream whose picture and sound come in one rendition: nothing to line up."""
    folder = player_dir(out_dir)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, MASTER), "w", encoding="ascii") as fh:
        fh.write(_MUXED_MASTER_TEXT)
    return PlayerRecorders(folder, [start_recorder("muxed", url, folder, proxy)])


def start_player(video_url: str, audio_url: str, out_dir: str, proxy: str | None = None) -> PlayerRecorders:
    folder = player_dir(out_dir)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, MASTER), "w", encoding="ascii") as fh:
        fh.write(_MASTER_TEXT)
    started = []
    align = live_fetch.SequenceAlign()
    try:
        started.append(start_recorder("video", video_url, folder, proxy, align))
        started.append(start_recorder("audio", audio_url, folder, proxy, align))
    except BaseException:
        PlayerRecorders(folder, started).stop(kill=True)
        raise
    return PlayerRecorders(folder, started)


def served_file(out_dir: str, name: str):
    """The path of a file the player may fetch, or None: a fixed playlist or a
    numbered segment inside this session's player folder, and nothing else."""
    if not isinstance(name, str) or not SERVED_NAME.fullmatch(name):
        return None
    folder = os.path.realpath(player_dir(out_dir))
    path = os.path.realpath(os.path.join(folder, name))
    if os.path.dirname(path) != folder or not os.path.isfile(path):
        return None
    return path


UNAVAILABLE_NOTE = "Delayed player unavailable: the stream could not be recorded."
STOPPED_NOTE = "The delayed player stopped; captions continue."
RESTARTED_NOTE = "The delayed player started again after the reconnect."


def start_if_possible(height, url, audio_url, out_dir, note, should_stop, stream_url_check=None, proxy=None,
                      cookies_browser=None, cookies_file=None):
    """The recorders for this session, with a picture of at most `height` pixels. None when `height`
    is 0 or False (the option is off), or, with a fixed note, when the
    video stream can't be resolved or started. Never raises: the captions do not depend on it.
    A Stop interrupts the lookup (`should_stop`)."""
    if not height:
        return None
    from live.live_translate import _run_abortable, resolve_stream_url
    from live.live_whisper import log_failure

    def resolve(ladder):
        return _run_abortable(lambda: resolve_stream_url(
            url, cookies_browser=cookies_browser, cookies_file=cookies_file, proxy=proxy, ladder=ladder,
            on_failure=lambda fmt, client, exc: log_failure(
                f"delayed player lookup ({fmt}, {client or 'default'} client)", exc)), should_stop)

    try:
        muxed = is_muxed_site(url)
        try:
            video_url = resolve(muxed_ladder(height) if muxed else video_ladder(height))
        except LiveCaptureError as exc:
            # A YouTube live offers only combined picture-and-sound renditions to some
            # lookups (a signed-in one, for instance), with no video-only format to pick.
            if muxed or not is_format_missing(exc):
                raise
            muxed = True
            video_url = resolve(muxed_ladder(height))
        if stream_url_check is not None:
            stream_url_check(video_url)
        if muxed:
            return start_muxed_player(video_url, out_dir, proxy=proxy)
        return start_player(video_url, audio_url, out_dir, proxy=proxy)
    except background_jobs.JobCancelled:
        raise
    except Exception as exc:
        log_failure("delayed player not started", exc)
        note(UNAVAILABLE_NOTE, "player")
        return None


def ready(out_dir) -> bool:
    """True once every playlist the master lists has at least one segment, so the page can start playing."""
    if not out_dir:
        return False
    master = served_file(out_dir, MASTER)
    wants_audio = True
    if master is not None:
        try:
            with open(master, encoding="ascii", errors="replace") as fh:
                wants_audio = AUDIO_PLAYLIST in fh.read(4096)
        except OSError:
            pass
    for name in (VIDEO_PLAYLIST, AUDIO_PLAYLIST) if wants_audio else (VIDEO_PLAYLIST,):
        path = served_file(out_dir, name)
        if path is None:
            return False
        try:
            with open(path, encoding="ascii", errors="replace") as fh:
                if "#EXTINF" not in fh.read(65536):
                    return False
        except OSError:
            return False
    return True


def clear(out_dir) -> None:
    """Removes the recorded copy, so ready() is False until a new recording has segments."""
    folder = player_dir(out_dir)
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if SERVED_NAME.fullmatch(name):
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


def watch(player, note, out_dir=None):
    """`player` while its recorders run; after one fails, stops both, says so and
    returns None. With `out_dir` the stale copy is cleared too: its playlists
    would otherwise keep reading as ready while nothing is added to them."""
    if player is not None and player.failure():
        player.stop(kill=True)
        if out_dir:
            clear(out_dir)
        note(STOPPED_NOTE, "player")
        return None
    return player
