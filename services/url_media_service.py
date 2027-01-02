"""
services/url_media_service.py -- download a drama's audio/video from a URL
with yt-dlp (the Workspace Source stage's "From a URL"; Sources S-5
video). The title's route needs media.import_url and jobs.start and works from any
device, as does One-click translate (quick_video_service); both leave out the
saved cookies when asked from away, except the one retry with the saved login that a
signed-in account's YouTube link gets after a bot-check refusal (docs/remote-access-permissions-core.md).

Checks in the request, before any job or fetch: the pasted URL is public
(sources_url_service.check_public_url: http(s), no userinfo, <=2000 chars,
every resolved address global), the drama exists and works from audio
(`content_mode` audio_drama or streamer_vod), replacing existing audio or
video needs `confirm_replace_audio` (media_upload_service.has_media, as an
upload), yt-dlp is installed (unless the link is a
direct media link), and no job runs for the drama. The same checks run again
when the download actually starts (it may have waited in line).

Downloads queue: up to MAX_PARALLEL_DOWNLOADS run at once, each starting at
least START_SPACING_SECONDS after the previous start; a request that finds
every slot busy waits in line (the job shows "Queued: 2nd in line", Cancel
works). Waiting is inside the job's own thread, so the queue is lost on a
restart like every other in-memory job.

Job `urlmedia_<drama_id>` downloads into a fresh `.urldl_*` temp folder in
the drama folder (removed in `finally`) with capped yt-dlp options (see
`services.ytdlp_child.ydl_options`): one item, no live streams, at most 6 h long
(12 h with "Download anyway") and 2 h of wall clock, after which one that is still receiving
bytes goes on until it stalls for 10 minutes or reaches 6 h (see _WallClock), no byte cap (a free-disk-space floor, polled on a
timer, stops it instead, see _SpaceWatch), native downloader only (except a chosen
part, and an HLS playlist the native downloader refuses (ytdlp_child.HLS_NATIVE_REFUSAL),
which yt-dlp hands to ffmpeg, so never with the login), no
cookie option in those caps (the saved Settings yt-dlp cookies, a browser
or a cookies.txt path, are passed separately: for a download asked for at the
PC only as one retry after a refusal the login can fix; from away only the
bot-check retry above), and
never yt-dlp's `generic` extractor (security review LOW-1: it
follows any embedded media URL and redirect without our address guard).
A plain direct media link (the URL path ends in an audio/video extension
the upload accepts) is fetched by `_direct_download` instead, without
yt-dlp: every hop re-validated and pinned (services.metadata_service,
the same rule as safe_fetch), streamed under the same byte, wall-clock and
cancel caps; its audio is converted with ffmpeg. Audio only: the extracted
FLAC becomes `source.flac`. Video: the
audio is extracted with ffmpeg inside the temp folder first, then the
video becomes `source<ext>` and the audio `audio.flac`. Files go in place
through media_upload_service.install_media, as an upload does: never over
an existing file (`-2`... while the old one is there), one field-scoped DB
write as the commit point (audio_filename, [source_video_filename] and,
only when both titles are empty (re-read just before writing), title_zh),
then the replaced files move to kept_media/ (or, when they are the same
link's earlier whole download as install_media recorded it, are deleted). A blank author and release
date are then filled from the video's own metadata
(link_details_service.fill_after_download), never over typed text. The link is recorded after
that like any import's (drama_service.set_source_url_once: cleaned form,
raw form kept apart, never over a link the title already has).
Audio-only clears an older source_video_filename and moves that video there too.

"Download again, keep the lines" (`keep_lines`): the same video at another
quality for a title that already has media. The link defaults to the title's
own (source_url_full, else source_url); a part can't be chosen. Before
anything is installed the new audio's length is compared with the current
media's, and a clearly different length (or one that can't be measured) fails
the job with the title unchanged. Lines are never touched by a download, so
they stay either way; this check is what makes them still fit.

Errors are fixed strings: never the URL, a path or yt-dlp's raw text.
"""

import contextlib
import importlib.util
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urljoin, urlsplit

import applog
import background_jobs
from jobs import job_launch
import db
import media_inspect
import storage
from engine_backends import shared
import video_export
from services import (
    cover_art_service,
    drama_service,
    egress_proxy,
    auth_service,
    link_details_service,
    media_upload_service,
    ownership_service,
    settings_service,
    site_captions_service,
    ytdlp_child,
)
from lib.errors import (ConflictError, DependencyUnavailableError, ForbiddenError,
                                     InvalidInputError, NotFoundError)
from services.sources_url_service import check_public_url

# Hold back the next start so a burst of links doesn't look like a scraper to
# YouTube and similar sites (their rate limits are per IP), and cap the
# parallelism because every download is its own yt-dlp child process.
MAX_PARALLEL_DOWNLOADS = 3
START_SPACING_SECONDS = 20.0
# YouTube flags an account that downloads many videos in a short time, and the saved login
# is used for these downloads, so YouTube links go one at a time with a pause after each
# one ends. Other sites keep the limits above and are never held up by a waiting YouTube link.
YOUTUBE_PAUSE_SECONDS = 120.0
_YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
# Sites that quietly hand a signed-out visitor lower quality instead of refusing, so there is no error
# for the login-free try to fail with: a login saved for them goes on the first try, and only their own
# extractors run with it (ytdlp_child.LOGIN_FIRST_EXTRACTORS), so no other site is handed the login unasked.
_LOGIN_FIRST_HOSTS = ("bilibili.com", "bilibili.tv")
_BILIBILI_NO_LOGIN = ("No Bilibili login is saved, so only the qualities it gives signed-out visitors were "
                      "offered. A cookies file from a signed-in browser, saved in Settings (Advanced, "
                      "Program locations), gets the higher ones.")
# Running plus waiting, so a pile of links can't pile up threads without limit.
MAX_QUEUED_DOWNLOADS = 20

JOB_PREFIX = "urlmedia_"
MAX_DURATION_SECONDS = ytdlp_child.MAX_DURATION_SECONDS
MAX_WALL_SECONDS = 4 * 60 * 60
SOCKET_TIMEOUT = ytdlp_child.SOCKET_TIMEOUT
_BUSY = "A job is running for this title. Wait for it to finish or cancel it."
_QUEUE_FULL = "The download queue is full. Wait for a download to finish or cancel one."
_NO_YTDLP = "Downloading from a URL needs yt-dlp, which isn't installed on this PC."
_FAILED = ("Couldn't download from that link. It may be private, region-locked or not "
           "supported, or yt-dlp may need an update (Diagnostics > Packages > Check for package updates).")
_SAVE_FAILED = ("Downloaded, but couldn't make it this title's audio. The title's audio and "
               "video are unchanged.")
_REJECTED = "That link can't be downloaded."
_REFUSALS = {
    "playlist": "That link is a playlist or channel, not one video. Paste the link of a single video.",
    "live": "That video is still live. Download it after the stream has ended.",
    "upcoming": "That video hasn't started yet (an upcoming stream or premiere). Try again after it has aired.",
    "not_public": ("That video can't be downloaded from here: it isn't a public one, or couldn't be "
                   "confirmed as public. Start it from the PC itself."),
}
_NO_ROOM = "There is not enough free disk space for this download."
_TOO_LARGE = "The download is larger than the upload limit, so it was stopped."
_DISK_NEARLY_FULL = "The drive is almost full, so the download was stopped."
MIN_FREE_BYTES = 2 * 1024 ** 3
FOLDER_ALLOWANCE = 3
SPACE_CHECK_SECONDS = 2.0
_SMALLER = "Audio only, or a lower picture quality, is much smaller and finishes sooner."
_TOO_SLOW = f"The download took longer than {MAX_WALL_SECONDS // 3600} hours, so it was stopped. {_SMALLER}"
_STALLED = f"The download made no progress for 10 minutes, so it was stopped. {_SMALLER}"
# Past the normal limit a download that is still receiving bytes keeps going (a slow site, a very
# long video); it is stopped when the bytes stop for this long, or at MAX_WALL_SECONDS_LONG.
STALL_SECONDS = 10 * 60
# A "Download anyway" video, or a re-encoded exact cut (about real time), can't
# finish inside the normal wall clock.
MAX_WALL_SECONDS_LONG = 12 * 60 * 60
_DNS_BLOCKED = ("Your network or a DNS filter (for example Pi-hole) is blocking YouTube's video "
                "servers (googlevideo.com).")
_DNS_BLOCKED_OTHER = ("Your network or a DNS filter (for example Pi-hole) is blocking a server "
                      "this download needs.")
_NOW_BUSY = "This title now has audio or video. Start again and confirm replacing it."
# ffmpeg, which yt-dlp uses for a section, takes the media link and the cookies
# on its command line, where other programs on the PC can read them.
_PART_NO_LOGIN = ("Downloading only part of a video can't use your saved login, and this video needs "
                  "it. Download the whole video instead.")
_HLS_FFMPEG_FAILED = ("yt-dlp's own downloader can't join this stream's video pieces, and ffmpeg "
                      "couldn't fetch it either.")
_EXTRACT_FAILED = "Could not read audio from the downloaded video."
_NOTHING_TO_REDOWNLOAD = "This title has no audio or video yet, so there is nothing to download again."
_NO_LINK_TO_REDOWNLOAD = "This title has no link to download from. Paste the video's link."
_REDOWNLOAD_PART = "Download again keeps the lines for the whole video only, not a part."
_UNMEASURED = ("Couldn't measure the length of the current or the new file, so the lines were kept "
               "and the new file was not used.")
# The same video at another quality differs by container padding only; a
# different cut or upload is minutes off.
SAME_VIDEO_TOLERANCE_SECONDS = 2.0
SAME_VIDEO_TOLERANCE_RATIO = 0.002
_WEB_PAGE = "That link opens a web page, not an audio or video file."
_start_lock = threading.Lock()
_slots = threading.Condition()
_waiting = []        # job ids in line, oldest first; guarded by _slots
_running = set()     # job ids holding a slot; guarded by _slots
_last_start = float("-inf")
_youtube_jobs = set()   # job ids (waiting or running) for a YouTube link; guarded by _slots
_youtube_last_end = float("-inf")
_clock = time.monotonic
DIRECT_MEDIA_EXTENSIONS = (media_upload_service.AUDIO_EXTENSIONS
                           + media_upload_service.VIDEO_EXTENSIONS)
MAX_DIRECT_REDIRECTS = 5
_REDIRECT_CODES = (301, 302, 303, 307, 308)
_CHUNK = 65_536
_DIRECT_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BaiheStudio/1.0)",
                   "Accept-Encoding": "identity"}


def job_id_for(drama_id: int) -> str:
    return f"{JOB_PREFIX}{int(drama_id)}"


def yt_dlp_installed() -> bool:
    """Without importing it (yt-dlp is an optional dependency)."""
    try:
        return importlib.util.find_spec("yt_dlp") is not None
    except (ImportError, ValueError):  # ValueError: in sys.modules with no __spec__
        return "yt_dlp" in sys.modules


class _SpaceWatch:
    """Free-disk-space floor for one download, polled on a
    timer. A long video is allowed, but never to the point of
    filling the drive. `floor` is how much must stay free: the other running
    downloads are still writing to the same drive. `cap` (a member's own
    upload limit times FOLDER_ALLOWANCE; None for the PC owner and admins) also
    stops a download whose files in the folder grow past it; yt-dlp has no reliable size
    limit of its own for streams of unknown size."""

    def __init__(self, tmp_dir: str, clock=time.monotonic, floor=lambda: MIN_FREE_BYTES, cap=None):
        self.tmp_dir, self.clock, self.floor, self.cap = tmp_dir, clock, floor, cap
        self._checked = float("-inf")
        self._cap_checked = float("-inf")

    def over_cap(self) -> bool:
        if not self.cap:
            return False
        now = self.clock()
        if now - self._cap_checked < SPACE_CHECK_SECONDS:
            return False
        self._cap_checked = now
        total = 0
        for root, _dirs, files in os.walk(self.tmp_dir):
            for name in files:
                with contextlib.suppress(OSError):
                    total += os.path.getsize(os.path.join(root, name))
        return total > self.cap

    def nearly_full(self) -> bool:
        now = self.clock()
        if now - self._checked < SPACE_CHECK_SECONDS:
            return False
        self._checked = now
        try:
            return shutil.disk_usage(self.tmp_dir).free < self.floor()
        except OSError:
            return False


_extract_cmd = video_export.extract_audio_cmd


def direct_media_ext(url: str):
    """The extension when the URL's path ends in an accepted audio/video
    extension (a plain direct link), else None."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    ext = os.path.splitext(path)[1].lower()
    return ext if ext in DIRECT_MEDIA_EXTENSIONS else None


def _direct_download(job_id: str, url: str, tmp: str, ext: str, clock=time.monotonic, limit: int | None = None) -> str:
    """A direct media link, without yt-dlp: each hop (first included) must
    be http(s) with only public addresses and is connected to the checked
    address; at most MAX_DIRECT_REDIRECTS hops. The body is streamed into
    `tmp` under the upload byte cap and the 2 h wall clock, cancel checked
    between chunks. Raw bytes are read and decoded here (a server may still
    gzip/deflate the body despite `identity`; any other encoding is
    refused), so the cancel and wall-clock checks run after every raw chunk
    and every decode step, and both raw and decoded bytes count against the
    cap (security review M-1). Fixed-text errors only."""
    from lib import http
    from services import metadata_service as ms
    from sources import http_transport as shttp
    limit = limit or media_upload_service.max_upload_bytes()
    started = clock()
    current = url
    for _ in range(MAX_DIRECT_REDIRECTS + 1):
        try:
            ip = ms.check_public_url(current)
            resp = http.pinned_get(current, ip, _DIRECT_HEADERS)
        except Exception as exc:
            _log_fetch_failure(job_id, exc)
            raise RuntimeError(_FAILED) from None
        try:
            if resp.status_code in _REDIRECT_CODES:
                location = resp.headers.get("Location")
                if not location:
                    raise RuntimeError(_FAILED)
                current = urljoin(current, location)
                continue
            if resp.status_code != 200:
                raise RuntimeError(_direct_status_text(resp.status_code))
            # A share link (Dropbox, Drive) whose path ends in .mp4 can still
            # answer with its preview page; saved, it would fail later as unreadable media.
            if str(resp.headers.get("Content-Type") or "").lower().startswith(
                    ("text/html", "application/xhtml")):
                raise RuntimeError(_WEB_PAGE)
            length = str(resp.headers.get("Content-Length") or "").strip()
            if length.isdigit() and int(length) > limit:
                raise RuntimeError(_TOO_LARGE)
            if length.isdigit():
                try:
                    media_upload_service.check_room_for(tmp, int(length))
                except InvalidInputError:
                    raise RuntimeError(_NO_ROOM) from None

            def check():
                if background_jobs.is_cancel_requested(job_id):
                    raise background_jobs.JobCancelled(job_id)
                if clock() - started > MAX_WALL_SECONDS:
                    raise RuntimeError(_TOO_SLOW)

            try:
                decoder = shttp.BodyDecoder(resp.headers.get("Content-Encoding") or "", limit, check)
            except shttp.ResponseRefused:
                raise RuntimeError(_FAILED) from None
            path = os.path.join(tmp, "downloaded" + ext)
            raw_got = got = 0
            total = int(length) if length.isdigit() else 0
            with open(path, "xb") as out:
                while True:
                    check()
                    try:
                        chunk = shttp.read_raw_chunk(resp.raw, _CHUNK)
                    except Exception as exc:
                        _log_fetch_failure(job_id, exc)
                        raise RuntimeError(_FAILED) from None
                    last = not chunk
                    raw_got += len(chunk)
                    if raw_got > limit:
                        raise RuntimeError(_TOO_LARGE)
                    try:
                        data = decoder.finish() if last else decoder.feed(chunk)
                    except shttp.ResponseTooLarge:
                        raise RuntimeError(_TOO_LARGE) from None
                    except shttp.FetchFailed:
                        raise RuntimeError(_FAILED) from None
                    got += len(data)
                    out.write(data)
                    if last:
                        break
                    background_jobs.update_progress(
                        job_id, 0.05 + 0.8 * (min(raw_got / total, 1.0) if total else 0.0),
                        "Downloading...")
            if got == 0:
                raise RuntimeError(_FAILED)
            return path
        finally:
            resp.close()
    raise RuntimeError(_FAILED)  # too many redirects


def _direct_status_text(status: int) -> str:
    reason = _PRIVATE if status in (404, 410) else _failure_reason(
        RuntimeError(f"HTTP Error {status}"))
    return f"{reason} {_FAILED}" if reason else _FAILED


def _log_fetch_failure(job_id: str, exc: Exception) -> None:
    """Server-log why a direct download failed behind its fixed sentence. The
    text goes through _error_snippet, since it can name the link or a token."""
    import applog
    applog.get_logger().warning(
        f"job {job_id}: download failed: {type(exc).__name__}: {_error_snippet(str(exc))}")


def _extract_audio(job_id: str, src: str, out: str, cwd: str):
    cmd = _extract_cmd(src, out)
    try:
        background_jobs.run_cancellable(
            job_id, cmd, cwd=cwd, timeout=media_upload_service.EXTRACT_TIMEOUT_SECONDS)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        import applog
        applog.get_logger().error(f"job {job_id}: audio extraction failed: "
                                  f"{type(exc).__name__}: "
                                  f"{_error_snippet(_ffmpeg_text(exc), keep_end=True)}")
        if media_upload_service.ffmpeg_missing(exc, cmd):
            raise RuntimeError(media_upload_service.FFMPEG_MISSING) from None
        raise RuntimeError(_EXTRACT_FAILED) from None


def _remux_to_mkv(job_id: str, src: str, tmp: str) -> str:
    """Copies the streams of a download in a container the app doesn't accept
    (.ogv, .flv, .avi ...) into a .mkv, which holds any codec yt-dlp can
    return without re-encoding."""
    out = os.path.join(tmp, "remuxed.mkv")
    cmd = ["ffmpeg", "-y", *video_export.local_input(), "-i", src, "-map", "0",
           "-c", "copy", out]
    try:
        background_jobs.run_cancellable(
            job_id, cmd, cwd=tmp, timeout=media_upload_service.EXTRACT_TIMEOUT_SECONDS)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        applog.get_logger().error(f"job {job_id}: remux failed: {type(exc).__name__}: "
                                  f"{_error_snippet(_ffmpeg_text(exc), keep_end=True)}")
        if media_upload_service.ffmpeg_missing(exc, cmd):
            raise RuntimeError(media_upload_service.FFMPEG_MISSING) from None
        raise RuntimeError(_FAILED) from None
    return out


def _ffmpeg_text(exc) -> str:
    stderr = getattr(exc, "stderr", None)
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    # The end of ffmpeg's stderr names the failure; its start is the banner.
    return (stderr or "").strip()[-1500:] or str(exc)


# yt-dlp's message pattern -> a fixed sentence. Only these sentences make up the
# error line; the raw text appears only as a scrubbed, capped Details snippet
# (_error_snippet), so no link, token or local path can reach the screen.
_DNS_RE = re.compile(r"failed to resolve|getaddrinfo|name or service not known|"
                     r"temporary failure in name resolution|nodename nor servname|"
                     r"no address associated with hostname", re.I)
_PRIVATE = "The video is private or unavailable."
_MEMBERS_ONLY = "The video is members-only."
_AGE_RESTRICTED = "The video is age-restricted."
_SIGN_IN = "The site asked to sign in, or is treating this PC as a bot."
_SIGN_IN_USED_COOKIES = ("Your saved login was used and refused, so it may have expired. Save a fresh "
                         "cookies file in Settings (Advanced, Program locations).")
_SIGN_IN_AWAY = ("This download started away from the PC, so your saved login wasn't used. Start it "
                 "from the PC's own window.")
_SIGN_IN_NO_COOKIES = ("No login is saved. A cookies file from a signed-in browser, saved in "
                       "Settings (Advanced, Program locations), can get past this.")
# First match wins, so the specific causes come before "sign in": YouTube's
# private, age-gated and members-only messages also ask to sign in.
_FAILURE_REASONS = (
    (r"members[- ]only|join this channel|premium",
     _MEMBERS_ONLY),
    (r"age[- ]restrict|confirm your age|inappropriate for some users",
     _AGE_RESTRICTED),
    (r"not available in your country|geo[- ]?restrict|blocked it in your country|region",
     "The video isn't available in this region."),
    (r"private video", _PRIVATE),
    (r"sign in|confirm you.re not a bot|login required|log in",
     _SIGN_IN),
    (r"requested format is not available|no video formats|no formats|javascript runtime|"
     r"challenge solving|n.?sig",
     "No downloadable format was found: yt-dlp may need an update (Diagnostics > Packages > Check for package updates) or a JavaScript runtime."),
    (r"http error 429|too many requests|rate[- ]?limit",
     "The site is rate-limiting this PC. Wait a while and try again."),
    (r"http error 40[13]|forbidden",
     "The site refused the download. This is often temporary, so try again."),
    (r"unsupported url|no suitable extractor",
     "yt-dlp doesn't support that site."),
    (r"video unavailable|removed|has been terminated|copyright|"
     r"no longer available|does not exist",
     _PRIVATE),
)
_FAILURE_RES = tuple((re.compile(pattern, re.I), text) for pattern, text in _FAILURE_REASONS)
# What the saved login can fix: a bot check, or a video that needs an account. Region, rate
# limits and missing videos are not, so they never spend a second try with the login.
_LOGIN_REASONS = frozenset({_SIGN_IN, _MEMBERS_ONLY, _AGE_RESTRICTED, _PRIVATE})
_LOGIN_HELPS_RE = re.compile(
    r"confirm you.re not a bot|sign in|log in|login required|members[- ]only|join this channel|"
    r"premium|age[- ]restrict|confirm your age|inappropriate for some users|private video", re.I)


def _failure_reason(exc: BaseException) -> str:
    """A fixed sentence for a recognised yt-dlp failure, else ''."""
    haystack = " ".join(str(e) for e in (exc.__cause__, exc) if e is not None)
    if _DNS_RE.search(haystack):
        return _DNS_BLOCKED if "googlevideo.com" in haystack.lower() else _DNS_BLOCKED_OTHER
    for rx, text in _FAILURE_RES:
        if rx.search(haystack):
            return text
    return ""


def is_signed_in_account(principal) -> bool:
    """A real account (a member or an admin), not the PC owner's own session or anyone without one."""
    return bool(principal) and principal.get("user_id") is not None


_BOT_CHECK_RE = re.compile(r"confirm you.re not a bot", re.I)
# After YouTube answers a login-free try with its bot check, every such try from this connection
# is bound to fail and only prolongs the block, so later YouTube links skip it for this long.
BOT_MEMORY_SECONDS = 60 * 60
_BOT_BLOCKED = ("YouTube is asking this connection to sign in, so it is not giving videos to it "
                "right now. Try again later.")
_bot_blocked_until = float("-inf")


def _bot_block_active(url: str) -> bool:
    return _is_youtube(url) and youtube_bot_check_remembered()


def youtube_bot_check_remembered() -> bool:
    """Whether YouTube answered a login-free try with its bot check within BOT_MEMORY_SECONDS.
    Downloads and followed-channel checks share it: one refusal means the connection is blocked for both."""
    return _clock() < _bot_blocked_until


def remember_youtube_bot_check() -> None:
    global _bot_blocked_until
    _bot_blocked_until = _clock() + BOT_MEMORY_SECONDS


def forget_youtube_bot_check() -> None:
    """After a login-free try that YouTube answered normally."""
    global _bot_blocked_until
    _bot_blocked_until = float("-inf")


def _note_bot_check(url: str, result: dict) -> None:
    """Remembers a bot check on a login-free YouTube try, and forgets it after a login-free success."""
    global _bot_blocked_until
    video_id = _youtube_video_id(url)
    if video_id is None:
        return
    if "path" in result:
        _bot_blocked_until = float("-inf")
        return
    # Only yt-dlp's own message for this very video counts: other errors quote the pasted link
    # (a clip or channel link can even put the phrase in the id), so anyone who may paste a link
    # could fake the phrase.
    own = re.compile(rf"(?:ERROR: )?\[youtube\] {re.escape(video_id)}: Sign in to confirm you.re not a bot")
    if own.match(str(result.get("error") or "")):
        _bot_blocked_until = _clock() + BOT_MEMORY_SECONDS


def _apply_remembered_bot_check(job_id: str, url: str, options: dict, spec: dict) -> dict:
    """While a bot check is remembered for a YouTube link, puts the saved login into `spec` for the
    first try, where the rules allow it (same login and rules as the retry, without the wasted
    request), and returns the login given; else raises the clear message. {} when nothing is remembered."""
    if not _bot_block_active(url):
        return {}
    lent_first = _login_first(url, options, settings_service.get_cookie_settings())
    if lent_first is None:
        applog.get_logger().info("URL download %s: a bot check is remembered and no login may be used.", job_id)
        raise RuntimeError(_BOT_BLOCKED)
    applog.get_logger().info("URL download %s: a bot check is remembered; starting with the saved login.", job_id)
    spec.update(lent_first)
    return {k: lent_first[k] for k in ("cookies_browser", "cookies_file")}


def _quality_needs_login(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _LOGIN_FIRST_HOSTS)


def _login_from_the_start(url: str, options: dict, saved: dict) -> bool:
    """Whether a download at the PC from a site in _LOGIN_FIRST_HOSTS takes the saved login on its
    first try. Never for a part, which ffmpeg fetches and would show the cookies on its command line."""
    return bool(_quality_needs_login(url) and options.get("use_saved_cookies", True)
                and (saved.get("cookies_browser") or saved.get("cookies_file"))
                and options.get("part_start") is None and options.get("part_end") is None)


def _first_try_login(job_id: str, url: str, options: dict, saved: dict, spec: dict) -> tuple:
    """(login given to the first try, whether it may go to the site only once), putting it into `spec`.
    The login goes once per download, except where it goes from the start anyway (_LOGIN_FIRST_HOSTS)."""
    cookies = _apply_remembered_bot_check(job_id, url, options, spec)
    if cookies:
        options["login_used"] = True
    if cookies or not _login_from_the_start(url, options, saved):
        return cookies, bool(cookies)
    applog.get_logger().info("URL download %s: this site gives lower quality without a login; "
                             "starting with the saved login.", job_id)
    spec.update(saved, login_first=True)
    options["login_used"] = True
    return {k: saved[k] for k in ("cookies_browser", "cookies_file") if k in saved}, False


def _login_first(url: str, options: dict, saved: dict) -> dict | None:
    """The spec changes that send the saved login on the first try while a bot check is
    remembered, where the rules allow the login at all, else None: a download at the PC
    (never a part, which ffmpeg fetches), or one started from a signed-in account away from
    the PC, for a plain public YouTube video only."""
    if not (saved.get("cookies_browser") or saved.get("cookies_file")):
        return None
    if options.get("part_start") is not None or options.get("part_end") is not None:
        return None
    if options.get("use_saved_cookies", True):
        return dict(saved)
    video_id = _youtube_video_id(url)
    if options.get("login_after_bot_check") and video_id:
        return {**saved, "public_only": True, "url": f"https://www.youtube.com/watch?v={video_id}"}
    return None
_VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
_YOUTUBE_PAGES = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com")


def _youtube_video_id(url: str) -> str | None:
    """The video id of a plain YouTube watch, short, shorts, live or embed link, else None. Only an id
    is kept, so the run that lends the saved login never follows an address the member wrote."""
    try:
        parts = urlsplit(url)
        host, path = (parts.hostname or "").lower(), parts.path
        if host == "youtu.be":
            found = path.lstrip("/").split("/")[0]
        elif host in _YOUTUBE_PAGES and path == "/watch":
            found = (parse_qs(parts.query).get("v") or [""])[0]
        elif host in _YOUTUBE_PAGES and path.split("/")[1:2] in (["shorts"], ["live"], ["embed"]):
            found = path.split("/")[2] if path.count("/") >= 2 else ""
        else:
            return None
    except ValueError:
        return None
    return found if _VIDEO_ID_RE.fullmatch(found) else None


def youtube_video_id(url: str) -> str | None:
    """The id of one YouTube video link, else None (for callers outside this module)."""
    return _youtube_video_id(url or "")


def is_youtube_video_link(url: str) -> bool:
    return youtube_video_id(url) is not None


def _login_retry_wanted(url: str, spec: dict, result: dict, end: dict, state: dict, job_id: str,
                        options: dict, cookies: dict) -> bool:
    """True when a download started away from the PC was refused as a bot check and may try again
    with the PC owner's saved login. Only a plain YouTube video, only after the refusal, and never
    for a part or an ffmpeg fetch: ffmpeg would show the cookies on its command line."""
    if not options.get("login_after_bot_check") or cookies or spec.get("hls_ffmpeg") \
            or options.get("part_start") is not None or options.get("part_end") is not None \
            or _youtube_video_id(url) is None:
        return False
    if "path" in result or "rejected" in result or background_jobs.is_cancel_requested(job_id):
        return False
    if state["out_of_space"] or state["too_slow"] or end.get("timed_out") or end.get("cancelled"):
        return False
    return bool(_BOT_CHECK_RE.search(str(result.get("error") or "")))


def _owner_login_wanted(spec: dict, result: dict, end: dict, state: dict, job_id: str, options: dict) -> bool:
    """True when a download started at the PC, which went without the saved login, was refused
    for a reason the login can fix (a bot check, or a video that needs an account). Never for a
    part or an ffmpeg fetch: ffmpeg would show the cookies on its command line."""
    if not options.get("use_saved_cookies", True) or spec.get("hls_ffmpeg") \
            or options.get("part_start") is not None or options.get("part_end") is not None:
        return False
    if "path" in result or "rejected" in result or background_jobs.is_cancel_requested(job_id):
        return False
    if state["out_of_space"] or state["too_slow"] or end.get("timed_out") or end.get("cancelled"):
        return False
    return bool(_LOGIN_HELPS_RE.search(str(result.get("error") or "")))


def _login_run(job_id: str, url: str, tmp: str, spec: dict, options: dict, cookies: dict,
               last: tuple, wall, watch):
    """The one run with the PC owner's saved login, as (login, (result, end, state)), or None
    when it does not apply. At the PC it follows a refusal the login can fix, for any site, with
    the same address. For a download started away it follows a bot check only, asks for the
    canonical address of the video and only public videos (the child refuses the rest)."""
    result, end, state = last
    saved = settings_service.get_cookie_settings()
    if not (saved.get("cookies_browser") or saved.get("cookies_file")) or cookies:
        return None
    if options.get("use_saved_cookies", True):
        if not _owner_login_wanted(spec, result, end, state, job_id, options):
            return None
        applog.get_logger().info("URL download %s: refused without the login; retrying once with the "
                                 "saved login.", job_id)
        options["login_used"] = True  # _run_download_job says so in the finished job's text
        background_jobs.update_progress(job_id, 0.02, "The site asked to sign in. Trying once with your saved login...")
        return saved, _run_child(job_id, tmp, {**spec, **saved}, wall, watch)
    if not _login_retry_wanted(url, spec, result, end, state, job_id, options, cookies):
        return None
    applog.get_logger().info("URL download %s: refused as a bot check; retrying with the saved login "
                             "for a public video.", job_id)
    lent = {**spec, **saved, "public_only": True,
            "url": f"https://www.youtube.com/watch?v={_youtube_video_id(url)}"}
    return saved, _run_child(job_id, tmp, lent, wall, watch)


def _failure_text(reason: str, cookies: dict, options: dict) -> str:
    """The error line for a failed download. A sign-in refusal names what the saved login did,
    because the generic "may be private or need an update" advice sends people the wrong way."""
    part = options.get("part_start") is not None or options.get("part_end") is not None
    if part and reason in _LOGIN_REASONS and options.get("use_saved_cookies", True) \
            and any(settings_service.get_cookie_settings().values()):
        return f"{reason} {_PART_NO_LOGIN}"
    if reason != _SIGN_IN:
        return f"{reason} {_FAILED}" if reason else _FAILED
    if cookies.get("cookies_browser") or cookies.get("cookies_file"):
        return f"{reason} {_SIGN_IN_USED_COOKIES}"
    if not options.get("use_saved_cookies", True) and any(settings_service.get_cookie_settings().values()):
        return f"{reason} {_SIGN_IN_AWAY}"
    return f"{reason} {_SIGN_IN_NO_COOKIES}"


def _log_cookie_use(job_id: str, cookies: dict, options: dict, from_the_start: bool = False) -> None:
    """One log line saying whether the saved login is going to yt-dlp, for a refusal that asks for a sign-in."""
    if from_the_start:
        state = "used from the first try (the site gives lower quality without it)"
    elif cookies.get("cookies_browser") or cookies.get("cookies_file"):
        state = "held back for the first try (used only if the site refuses without it)"
    elif not options.get("use_saved_cookies", True):
        state = "not used (started away from the PC)"
    else:
        state = "not used (none saved)"
    applog.get_logger().info("URL download %s: saved cookies %s.", job_id, state)


ERROR_SNIPPET_MAX = 200
_CONTROL_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|[\x00-\x1f\x7f]+")


def _error_snippet(raw, keep_end: bool = False) -> str:
    """yt-dlp's own error text for the Details panel: the child's text can hold
    the link, a local path or a token, so it goes through the support-report
    scrubber (URLs, secrets, paths, user name) and is capped to one short line."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    from jobs import job_results
    text = _CONTROL_RE.sub(" ", job_results.scrub_text(shared.redact_secrets(raw)))
    text = re.sub(r"^\s*ERROR:\s*", "", " ".join(text.split()))
    # ffmpeg names the failure on its last line (keep_end); yt-dlp on its first.
    return text[-ERROR_SNIPPET_MAX:] if keep_end else text[:ERROR_SNIPPET_MAX]


def _hm(seconds) -> str:
    seconds = int(seconds)
    h, m = seconds // 3600, seconds % 3600 // 60
    if h:
        return f"{h} h" if not m else f"{h} h {m} m"
    return f"{m} m" if seconds >= 60 else f"{seconds} s"


def _clock_text(seconds) -> str:
    seconds = int(round(seconds))
    h, m, sec = seconds // 3600, seconds % 3600 // 60, seconds % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _current_media_path(drama: dict, drama_id: int):
    ddir = db.drama_dir(drama_id)
    for field in ("audio_filename", "source_video_filename"):
        name = drama.get(field)
        if name and os.path.isfile(os.path.join(ddir, name)):
            return os.path.join(ddir, name)
    return None


def _check_same_video(drama_id: int, new_path: str) -> None:
    """Refuses a download again whose length doesn't match the title's
    current media: the lines' times would no longer fit it."""
    old_path = _current_media_path(db.get_drama(drama_id) or {}, drama_id)
    old = media_inspect.duration_seconds(old_path) if old_path else None
    new = media_inspect.duration_seconds(new_path)
    if old is None or new is None:
        raise RuntimeError(_UNMEASURED)
    if abs(new - old) > max(SAME_VIDEO_TOLERANCE_SECONDS, SAME_VIDEO_TOLERANCE_RATIO * old):
        raise RuntimeError(f"This looks like a different video ({_clock_text(new)} vs "
                           f"{_clock_text(old)}), so the lines were kept and the new file "
                           "was not used.")


def _size(nbytes) -> str:
    gb = nbytes / 1024 ** 3
    return f"{gb:.1f} GB" if gb >= 1 else f"{max(nbytes // 1024 ** 2, 1)} MB"


def _refusal_text(detail: dict, part: bool, allow_long: bool) -> str:
    """The sentence for a refusal from the child. Only whitelisted numbers go
    in (the child's event is shape-checked), never page text."""
    reason = detail.get("reason")
    what = "This part" if part else "This video"
    if reason == "too_long":
        limit = ytdlp_child.HARD_MAX_DURATION_SECONDS if allow_long else ytdlp_child.MAX_DURATION_SECONDS
        text = f"{what} is {_hm(detail['duration'])}; the limit is {_hm(limit)}."
        if allow_long:
            return f"{text} Download only part of it instead."
        guess = detail.get("estimated_bytes")
        need = f" It needs about {_size(guess)} of free disk." if guess else ""
        return f"{text}{need} Download only part of it, or all of it anyway."
    if reason == "part_outside":
        return f"The part starts after the end of the video, which is {_hm(detail['duration'])} long."
    return _REFUSALS.get(reason or "", _REJECTED)


def _progress_text(event: dict) -> str:
    """"Downloading... 0.8 MB/s, 3 h 12 min left": the speed and time left yt-dlp reports, when it does."""
    text = "Downloading..."
    speed, eta = event.get("speed"), event.get("eta")
    if speed:
        text += f" {speed / 1024 ** 2:.1f} MB/s"
        if eta:
            hours, rest = divmod(int(eta), 3600)
            text += ", " + (f"{hours} h {rest // 60} min" if hours else f"{max(rest // 60, 1)} min") + " left"
    return text


def _too_slow(wall, end: dict | None = None) -> str:
    if wall.stop_reason == "stalled":
        return _STALLED
    # With no reason of the parent's own, the child stopped itself at the hard cap it was given.
    hard = wall.stop_reason == "hard" or (wall.stop_reason is None and (end or {}).get("timed_out"))
    limit = wall.long if hard else wall.allowed
    return _TOO_SLOW if limit == MAX_WALL_SECONDS else (
        f"The download took longer than {int(limit // 3600)} hours, so it was stopped. {_SMALLER}")


class _WallClock:
    """The time a yt-dlp download may take. The child process gets the
    ceiling as its hard cap; this decides when the parent stops earlier. The
    long clock is only for work that really is long: a re-encoded section
    with an explicit end (about real time), or a clip the child reports as
    past the normal length cap. A request that merely asks for a long clock
    (exact cuts with no end, "Download anyway" on a short video) keeps the
    normal one."""

    def __init__(self, extended: bool, may_extend: bool, clock=time.monotonic):
        self.clock, self.started = clock, clock()
        self.base, self.long = MAX_WALL_SECONDS, MAX_WALL_SECONDS_LONG
        self.extended = extended
        self.stop_reason = None
        self._bytes, self._moved_at, self._receiving = None, None, False

    @property
    def allowed(self) -> float:
        return self.long if self.extended else self.base

    def extend(self) -> None:
        self.extended = True

    def note_bytes(self, count: int) -> None:
        """The child reports bytes received; a changed count is progress (it restarts per file)."""
        if count != self._bytes:
            self._bytes, self._moved_at = count, self.clock()
        self._receiving = True

    def note_finished(self) -> None:
        self._receiving = False

    def expired(self) -> bool:
        now = self.clock()
        elapsed = now - self.started
        if elapsed <= self.allowed:
            return False
        if elapsed > self.long:
            self.stop_reason = "hard"
            return True
        if self._moved_at is not None:
            # Between files and while ffmpeg joins them no bytes arrive, which is not a stall.
            if not self._receiving or now - self._moved_at <= STALL_SECONDS:
                return False
            self.stop_reason = "stalled"
            return True
        self.stop_reason = "limit"
        return True


def _free_floor() -> int:
    """Other running downloads are still writing to the same drive, so each
    one raises the amount that must stay free."""
    with _slots:
        others = max(len(_running) - 1, 0)
    return MIN_FREE_BYTES * (1 + others)


# Failures YouTube and similar sites often clear on their own within seconds
# (a refused or throttled request, a dropped connection, a server error). A
# sign-in prompt, format or availability error is not in this list: a retry
# can't fix those.
_TRANSIENT_RE = re.compile(r"http error (403|429|5\d\d)|too many requests|forbidden|rate[- ]?limit|"
                           r"timed out|connection (reset|aborted|refused)|remote end closed|"
                           r"unable to download (video data|webpage)|incompleteread", re.I)
RETRY_BACKOFF_SECONDS = 8.0


def _hls_refused(result: dict, end: dict, state: dict, job_id: str) -> bool:
    if "path" in result or "rejected" in result or background_jobs.is_cancel_requested(job_id):
        return False
    if state["out_of_space"] or state["too_slow"] or end.get("timed_out") or end.get("cancelled"):
        return False
    return ytdlp_child.HLS_NATIVE_REFUSAL in str(result.get("error") or "")


def _retryable(result: dict, end: dict, state: dict) -> bool:
    if result.get("path") or result.get("rejected") or result.get("missing") or result.get("no_room"):
        return False
    if state["out_of_space"] or state["too_slow"] or end.get("timed_out") or end.get("cancelled"):
        return False
    error = result.get("error")
    return isinstance(error, str) and not _DNS_RE.search(error) and bool(_TRANSIENT_RE.search(error))


def _cancel_aware_sleep(job_id: str, seconds: float) -> bool:
    """False if Cancel was requested during the wait."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if background_jobs.is_cancel_requested(job_id):
            return False
        time.sleep(min(0.25, max(deadline - time.monotonic(), 0)))
    return not background_jobs.is_cancel_requested(job_id)


def _run_child(job_id: str, tmp: str, spec: dict, wall, watch) -> tuple:
    """One yt-dlp child run: (result, end, state) as collected from its events."""
    result, end = {}, {}
    state = {"out_of_space": False, "too_slow": False, "too_large": False}

    def stop_now() -> bool:
        # Polled by the process reader on a timer, not per progress event: a
        # section is fetched by ffmpeg, which prints no progress yt-dlp can
        # report, and it must still stop at the free-disk floor.
        if background_jobs.is_cancel_requested(job_id):
            return True
        if wall.expired():
            state["too_slow"] = True
            return True
        if watch.nearly_full():
            state["out_of_space"] = True
            return True
        if watch.over_cap():
            state["too_large"] = True
            return True
        return False
    path_ignored_logged = False
    events = ytdlp_child.run_download(tmp, spec, wall.long, stop_now,
                                      on_start=lambda pid: background_jobs.note_child(job_id, pid))
    try:
        for item in events:
            event = item.get("event")
            if not isinstance(event, dict):
                end = item
            elif "estimate" in event:
                if event.get("seconds", 0) > ytdlp_child.MAX_DURATION_SECONDS:
                    wall.extend()
                try:
                    free = shutil.disk_usage(tmp).free
                except OSError:
                    free = None
                if event["estimate"] and free is not None and free < event["estimate"] + _free_floor():
                    state["out_of_space"] = result["no_room"] = True
                    break
            elif "finished" in event:
                wall.note_finished()
            elif "progress" in event:
                if "bytes" in event:
                    wall.note_bytes(event["bytes"])
                background_jobs.update_progress(
                    job_id, 0.05 + 0.8 * min(max(float(event["progress"]), 0.0), 1.0),
                    _progress_text(event))
            elif "path" in event and "path" in result:
                if not path_ignored_logged:
                    path_ignored_logged = True
                    applog.get_logger().warning("The download child reported a second file; keeping the first.")
            else:
                result.update(event)
    finally:
        events.close()  # kills the child tree if we stopped early
    return result, end, state


def _download(job_id: str, url: str, tmp: str, audio_only: bool, options: dict | None = None) -> tuple:
    """Runs yt-dlp in a child process (services.ytdlp_child) that Cancel, the
    wall-clock cap and a nearly full drive kill, then returns (path, title,
    link), link being the video's ytdlp_child.link_fields or None."""
    options = options or {}
    ranged = options.get("part_start") is not None or options.get("part_end") is not None
    # The saved login is the PC owner's: a link someone gave from another device is fetched without it, as Live does.
    # At the PC it goes only to the retry after a refusal it can fix (_login_run), as a login on every
    # download gets an account flagged, or from the start to a site that needs it (_first_try_login).
    saved = settings_service.get_cookie_settings() if options.get("use_saved_cookies", True) else {}
    _log_cookie_use(job_id, saved, options, _login_from_the_start(url, options, saved))
    section = ranged and options.get("part_end") is not None
    wall = _WallClock(extended=bool(options.get("exact_cuts") and section),
                      may_extend=bool(options.get("allow_long")))
    spec = {"url": url, "audio_only": audio_only}
    cookies, once = _first_try_login(job_id, url, options, saved, spec)
    if options.get("allow_long"):
        spec["max_seconds"] = ytdlp_child.HARD_MAX_DURATION_SECONDS
    for key in ("part_start", "part_end", "exact_cuts", "max_height"):
        if options.get(key) is not None:
            spec[key] = options[key]
    # No captions on a first try that carries the login (only while a bot check is remembered): a
    # caption failure would repeat the run, and the login goes once.
    if options.get("captions") and not once:
        spec["captions"] = list(options["captions"])
    watch = _SpaceWatch(tmp, floor=_free_floor, cap=options.get("member_cap"))
    lent = None
    with egress_proxy.GuardedProxy() as proxy:
        spec["proxy"] = proxy.url
        result, end, state = _run_child(job_id, tmp, spec, wall, watch)
        if (spec.get("captions") and not once and "path" not in result and "rejected" not in result
                and "subtitle" in str(result.get("error") or "").lower()
                and not (state["out_of_space"] or state["too_slow"] or end.get("timed_out")
                         or end.get("cancelled") or background_jobs.is_cancel_requested(job_id))):
            # yt-dlp can fail a whole download over one caption track (a rate limit on
            # the captions address); the media matters more, so ask again without them.
            spec.pop("captions")
            applog.get_logger().info("URL download failed with captions requested; trying without them.")
            result, end, state = _run_child(job_id, tmp, spec, wall, watch)
        if _hls_refused(result, end, state, job_id):
            applog.get_logger().info("yt-dlp's HLS downloader refused the playlist; trying ffmpeg.")
            spec["hls_ffmpeg"] = True
            # ffmpeg shows cookies on its command line, so it never gets the login.
            spec.pop("cookies_browser", None)
            spec.pop("cookies_file", None)
            cookies = {}
            background_jobs.update_progress(job_id, 0.02, "Downloading with ffmpeg...")
            result, end, state = _run_child(job_id, tmp, spec, wall, watch)
        # A run that carries the login is not repeated: the login goes to the site once per download.
        if not once and _retryable(result, end, state):
            applog.get_logger().info("URL download failed with a likely temporary error; retrying once.")
            if _cancel_aware_sleep(job_id, RETRY_BACKOFF_SECONDS):
                background_jobs.update_progress(job_id, 0.02, "Retrying the download...")
                result, end, state = _run_child(job_id, tmp, spec, wall, watch)
        if not cookies:
            _note_bot_check(url, result)
        lent = _login_run(job_id, url, tmp, spec, options, cookies, (result, end, state), wall, watch)
        if lent:
            cookies, (result, end, state) = lent
    if background_jobs.is_cancel_requested(job_id):
        raise background_jobs.JobCancelled(job_id)
    if state["too_large"]:
        raise RuntimeError(_TOO_LARGE)
    if state["out_of_space"]:
        raise RuntimeError(_NO_ROOM if result.get("no_room") else _DISK_NEARLY_FULL)
    if state["too_slow"] or end.get("timed_out"):
        raise RuntimeError(_too_slow(wall, end))
    if end.get("cancelled"):
        raise background_jobs.JobCancelled(job_id)
    path = result.get("path")
    if not isinstance(path, str):
        detail = result.get("rejected")
        if detail:
            code = detail["reason"]
            if code == "too_long" and options.get("allow_long"):
                code = "too_long_max"
            background_jobs.set_result(job_id, {"kind": "url_media", "failed_reason": code})
            raise RuntimeError(_refusal_text(
                detail, options.get("part_start") is not None or options.get("part_end") is not None,
                bool(options.get("allow_long"))))
        if result.get("missing"):
            raise RuntimeError(_NO_YTDLP)
        reason = _failure_reason(RuntimeError(shared.redact_secrets(
            str(result.get("error") or "")))) or (_HLS_FFMPEG_FAILED if spec.get("hls_ffmpeg") else "")
        if reason in (_DNS_BLOCKED, _DNS_BLOCKED_OTHER):
            raise RuntimeError(reason)
        if cookies and not options.get("use_saved_cookies", True) and reason and reason != _SIGN_IN:
            # A private or members-only answer would tell the member what the owner's account can open.
            raise RuntimeError(_REFUSALS["not_public"])
        # Not kept after a run that carried the login: a cookie file yt-dlp cannot parse can be quoted in its error.
        snippet = "" if cookies else _error_snippet(result.get("error"))
        if snippet:
            # Shown only in the Jobs page's Details panel, never in the error line.
            background_jobs.set_result(job_id, {"kind": "url_media", "error_detail": snippet})
        raise RuntimeError(_failure_text(reason, cookies, options))
    real = os.path.realpath(path)
    if not real.startswith(os.path.realpath(tmp) + os.sep) or not os.path.isfile(real):
        raise RuntimeError(_FAILED)
    title = result.get("title")
    return real, title if isinstance(title, str) else None, result.get("link")


def _ordinal(n: int) -> str:
    if n % 100 in (11, 12, 13):
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _is_youtube(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _YOUTUBE_HOSTS)


def _enqueue(job_id: str, youtube: bool = False) -> None:
    with _slots:
        _waiting.append(job_id)
        if youtube:
            _youtube_jobs.add(job_id)


def _leave_queue(job_id: str) -> None:
    global _youtube_last_end
    with _slots:
        if job_id in _waiting:
            _waiting.remove(job_id)
        if job_id in _running and job_id in _youtube_jobs:
            _youtube_last_end = _clock()
        _running.discard(job_id)
        _youtube_jobs.discard(job_id)
        _slots.notify_all()


def _queued_total() -> int:
    with _slots:
        return len(_waiting) + len(_running)


def _wait_for_slot(job_id: str, recheck) -> None:
    """Blocks until this job is first in line among its own kind, a slot is free and the
    spacing has passed; then takes the slot. First in, first out within a kind: a later
    request never overtakes an earlier one of the same kind, but a waiting YouTube link
    does not hold other sites back. YouTube links run one at a time, YOUTUBE_PAUSE_SECONDS
    after the last one ended; other sites MAX_PARALLEL_DOWNLOADS at once, START_SPACING_SECONDS
    apart. `recheck` runs once the slot is taken, outside the lock (it resolves DNS); if it
    raises, the job fails and its `finally` gives the slot back. Cancel is polled, so a
    waiting job stops within half a second."""
    global _last_start
    shown = None
    try:
        while True:
            if background_jobs.is_cancel_requested(job_id):
                raise background_jobs.JobCancelled(job_id)
            with _slots:
                youtube = job_id in _youtube_jobs
                line = [j for j in _waiting if (j in _youtube_jobs) == youtube]
                position = line.index(job_id) + 1
                if youtube:
                    free = not (_running & _youtube_jobs)
                    wait_left = YOUTUBE_PAUSE_SECONDS - (_clock() - _youtube_last_end)
                else:
                    free = len(_running - _youtube_jobs) < MAX_PARALLEL_DOWNLOADS
                    wait_left = START_SPACING_SECONDS - (_clock() - _last_start)
                if position == 1 and free and wait_left <= 0:
                    _waiting.remove(job_id)
                    _running.add(job_id)
                    if not youtube:
                        _last_start = _clock()
                    _slots.notify_all()
                    break
            text = f"Queued: {_ordinal(position)} in line"
            if youtube:
                text = f"Waiting for its turn: YouTube videos download one at a time, with a pause between them ({_ordinal(position)} in line)"
            if text != shown:
                shown = text
                background_jobs.update_progress(job_id, 0.0, text)
            with _slots:
                _slots.wait(min(0.5, max(wait_left, 0.05)) if position == 1 and free else 0.5)
    except BaseException:
        _leave_queue(job_id)
        raise
    recheck()


def _check_request(drama_id, url, audio_only, confirm_replace_audio, own_job_id=None):
    """The per-request checks, run when the request arrives and again when the
    download starts. Returns the cleaned URL and the drama."""
    url = check_public_url(url)
    drama = ownership_service.require_drama(drama_id)
    if (drama.get("content_mode") or "audio_drama") not in media_upload_service.UPLOAD_CONTENT_MODES:
        raise InvalidInputError(media_upload_service.NO_UPLOAD_MODE)
    if media_upload_service.has_media(drama, drama_id) and not confirm_replace_audio:
        if own_job_id:
            raise InvalidInputError(_NOW_BUSY)
        raise InvalidInputError("This title already has audio. Confirm replacing it first.",
                                details={"reason": "confirm_replace_audio"})
    if direct_media_ext(url) is None and not yt_dlp_installed():
        raise DependencyUnavailableError(_NO_YTDLP)
    if drama_service.job_running_for_drama(drama_id, exclude_job_id=own_job_id):
        raise ConflictError(_BUSY)
    return url, drama


def check_link(url) -> str:
    """The cleaned URL, or the refusal a download request would give, checked before any title exists."""
    url = check_public_url(url)
    if direct_media_ext(url) is None and not yt_dlp_installed():
        raise DependencyUnavailableError(_NO_YTDLP)
    return url


def _recheck_starter(drama_id, starter_id) -> None:
    """The member who queued the download, as they are now: a download may wait a long
    time, so a revoked right, a deactivated account or a title that stopped being theirs
    ends it. None (the PC owner, or a job started by another feature) is not checked."""
    if starter_id is None:
        return
    row = db.auth_get_user(starter_id)
    if not row or not row["is_active"]:
        raise ForbiddenError("The account that queued this download can no longer start jobs.")
    held = auth_service.working_permissions(starter_id)
    if not all(p in held for p in ("jobs.start", "media.import_url")):
        raise ForbiddenError("The account that queued this download can no longer do this.")
    ownership_service.require_own_drama({"user_id": starter_id, "is_admin": bool(row["is_admin"])}, drama_id)


def _starter_limits(starter_id) -> tuple:
    """(direct-link byte limit, video-site folder cap) for the member who queued the
    download, read when it runs so a role changed while it waited counts. The
    folder holds more than the stream (a merge, a FLAC conversion), hence the
    allowance. Admins, the PC owner and other features' downloads: the PC's limit
    and no folder cap."""
    row = db.auth_get_user(starter_id) if starter_id is not None else None
    # A starter whose row is gone is held as a member, not let through as the PC.
    member = starter_id is not None and not (row is not None and row["is_admin"])
    limit = media_upload_service.upload_limit_bytes({"user_id": starter_id, "is_admin": False} if member else None)
    return limit, limit * FOLDER_ALLOWANCE if member else None


def _recheck_at_start(job_id, drama_id, url, audio_only, confirm_replace_audio, starter_id=None):
    """A queued download may start long after it was asked for: the title may
    have got a job or an upload, new audio, or been deleted since. Fails the
    job with the same plain text the request would have got. Also the free-disk
    floor, which counts the downloads already running."""
    try:
        _recheck_starter(drama_id, starter_id)
        _check_request(drama_id, url, audio_only, confirm_replace_audio, own_job_id=job_id)
    except (ConflictError, InvalidInputError, NotFoundError, DependencyUnavailableError, ForbiddenError) as exc:
        raise RuntimeError(str(exc)) from None
    try:
        free = shutil.disk_usage(storage.temp_root()).free
    except OSError:
        return
    if free < _free_floor():
        raise RuntimeError(_NO_ROOM)


def _download_job(job_id: str, drama_id: int, url: str, audio_only: bool,
                  confirm_replace_audio: bool = False, options: dict | None = None):
    try:
        _wait_for_slot(job_id, lambda: _recheck_at_start(
            job_id, drama_id, url, audio_only, confirm_replace_audio, (options or {}).get("starter_id")))
        _run_download_job(job_id, drama_id, url, audio_only, options)
    finally:
        _leave_queue(job_id)


def _keep_site_captions(drama_id: int, path: str | None, use: bool) -> dict:
    """Saves the site's captions as hints, and as the lines when asked. Never fails the download: the
    media is already installed, so a problem here only means the captions are not used."""
    result = {"site_captions": False, "site_captions_used": False}
    if path is None:
        return result
    try:
        result["site_captions"] = site_captions_service.save(drama_id, path)
        if use and result["site_captions"]:
            result["site_captions_used"] = site_captions_service.use_as_lines(drama_id) > 0
    except (OSError, sqlite3.Error, InvalidInputError, ConflictError):
        applog.get_logger().warning("The site's captions could not be kept for title %s.", drama_id)
    return result


def _run_download_job(job_id: str, drama_id: int, url: str, audio_only: bool, options: dict | None = None):
    with storage.job_workdir(job_id) as tmp:
        background_jobs.update_progress(job_id, 0.02, "Starting the download...")
        direct_ext = direct_media_ext(url)
        options = dict(options or {})
        options["max_bytes"], options["member_cap"] = _starter_limits(options.get("starter_id"))
        if direct_ext:
            path, title, link = _direct_download(job_id, url, tmp, direct_ext, limit=options["max_bytes"]), None, None
        else:
            path, title, link = _download(job_id, url, tmp, audio_only, options)
        ext = os.path.splitext(path)[1].lower()
        if audio_only and not direct_ext:
            new_files = {"audio_filename": (path, "source", ".flac")}
        elif direct_ext and (audio_only or ext in media_upload_service.AUDIO_EXTENSIONS):
            background_jobs.update_progress(job_id, 0.88, "Converting the audio...")
            converted = os.path.join(tmp, "converted.flac")
            _extract_audio(job_id, path, converted, tmp)
            new_files = {"audio_filename": (converted, "source", ".flac")}
        else:
            if ext not in media_upload_service.VIDEO_EXTENSIONS:
                if direct_ext or not ext:
                    raise RuntimeError(_FAILED)
                background_jobs.update_progress(job_id, 0.85, "Converting the video...")
                path = _remux_to_mkv(job_id, path, tmp)
                ext = ".mkv"
            background_jobs.update_progress(job_id, 0.88, "Extracting audio from the video...")
            audio = os.path.join(tmp, "audio.flac")
            _extract_audio(job_id, path, audio, tmp)
            new_files = {"source_video_filename": (path, "source", ext),
                         "audio_filename": (audio, "audio", ".flac")}
        captions_file = None if direct_ext else site_captions_service.pick(tmp, options.get("captions") or ())
        if options.get("keep_lines"):
            background_jobs.update_progress(job_id, 0.9, "Checking it is the same video...")
            _check_same_video(drama_id, new_files["audio_filename"][0])
        fields = {}
        drama = db.get_drama(drama_id) or {}  # re-read just before writing
        # A part is not recorded as this link's download: the same link
        # later may be another part, and the cut can't be fetched again as it was.
        whole = options.get("part_start") is None and options.get("part_end") is None
        origin = url if not direct_ext and whole else None
        if title and not (drama.get("title_en") or drama.get("title_zh")):
            fields["title_zh"] = str(title).strip()[:300]
        # Before install_media, so its own frame-grab cover finds one and leaves it.
        site_cover = not direct_ext and cover_art_service.use_site_thumbnail(
            drama_id, os.path.join(tmp, ytdlp_child.THUMBNAIL_NAME))
        site_cover_stamp = cover_art_service.cover_stamp(drama_id) if site_cover else None
        try:
            media_upload_service.install_media(drama_id, new_files, transcribe_new_audio=True,
                                                origin_link=origin,
                                                discard_replaced=not drama.get("keep_original"),
                                                **fields)
        except BaseException as exc:
            if site_cover_stamp:  # a title that got no media must not keep this job's picture
                with contextlib.suppress(Exception):
                    cover_art_service.remove_cover(drama_id, only_if_stamp=site_cover_stamp)
            if isinstance(exc, (OSError, sqlite3.Error)):
                raise RuntimeError(_SAVE_FAILED) from None
            raise
        drama_service.set_source_url_once(drama_id, url)
        # Every download states it: a later normal download brings its own picture back, and a
        # part is never a picture that YouTube's player could show.
        if (drama.get("external_video_id") or None) != options.get("external_video_id"):
            db.update_drama(drama_id, external_video_id=options.get("external_video_id"))
        filled = link_details_service.fill_after_download(drama_id, link) if link is not None else []
        captions = _keep_site_captions(drama_id, captions_file, bool(options.get("use_site_captions")))
        background_jobs.set_result(job_id, {"kind": "url_media", "audio_only": bool(audio_only),
                                            "title_filled": "title_zh" in fields,
                                            "details_filled": filled,
                                            "kept_lines": bool(options.get("keep_lines")), **captions})
        done = "Downloaded again. The lines were kept." if options.get("keep_lines") else "Downloaded."
        # Only at the PC: away from it no login is used anyway, and Settings is the owner's.
        if (options.get("use_saved_cookies", True) and _quality_needs_login(url)
                and not any(settings_service.get_cookie_settings().values())):
            done = f"{done} {_BILIBILI_NO_LOGIN}"
        # Away from the PC the owner's login is never named to the member it may have been lent to.
        if options.get("login_used") and options.get("use_saved_cookies", True):
            done = f"{done} Your saved login was used."
        background_jobs.update_progress(job_id, 1.0, done)


_CLOCK_RE = re.compile(r"^\d{1,3}(:\d{1,2}){0,2}$")


def parse_clock(text, label: str):
    """Seconds from "h:mm:ss", "m:ss" or plain seconds; None for empty."""
    if text is None or not str(text).strip():
        return None
    text = str(text).strip()
    if not _CLOCK_RE.match(text):
        raise InvalidInputError(f"The {label} time must look like 1:02:30 (hours:minutes:seconds).")
    parts = [int(p) for p in text.split(":")]
    if any(p >= 60 for p in parts[1:]):
        raise InvalidInputError(f"The {label} time must look like 1:02:30 (minutes and seconds under 60).")
    seconds = 0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


_KEEP_ON_SITE_WHOLE = "Keeping the video on YouTube works for a whole video, not a part or a download again."
_KEEP_ON_SITE_YOUTUBE = "Keeping the video on YouTube needs a link to one YouTube video."


def _redownload_link(drama_id, url, part_start, part_end, exact_cuts) -> str:
    """The link to fetch the title's video again from: the one given, else the title's own."""
    drama = ownership_service.require_drama(drama_id)
    if not media_upload_service.has_media(drama, drama_id):
        raise InvalidInputError(_NOTHING_TO_REDOWNLOAD)
    if part_start is not None or part_end is not None or exact_cuts:
        raise InvalidInputError(_REDOWNLOAD_PART)
    if not (url or "").strip():
        url = _title_link(drama_id)
        if not url:
            raise InvalidInputError(_NO_LINK_TO_REDOWNLOAD)
    return url


def _keep_on_site_id(url, keep_video_on_site, keep_lines, part_start, part_end, exact_cuts):
    """The YouTube id to keep the picture of, or None when it isn't asked for; refuses what can't play from YouTube."""
    if not keep_video_on_site:
        return None
    # A part or a re-download would put the lines on another clock than the YouTube player's.
    if keep_lines or part_start is not None or part_end is not None or exact_cuts:
        raise InvalidInputError(_KEEP_ON_SITE_WHOLE)
    found = _youtube_video_id(url or "")
    if found is None:
        raise InvalidInputError(_KEEP_ON_SITE_YOUTUBE)
    return found


def _title_link(drama_id) -> str:
    drama = ownership_service.require_drama(drama_id)
    return (drama.get("source_url_full") or drama.get("source_url") or "").strip()


def start_url_download(drama_id, url, audio_only, confirm_replace_audio=False, allow_long=False,
                       part_start=None, part_end=None, exact_cuts=False, max_height=None,
                       keep_lines=False, use_saved_cookies=True, use_site_captions=False, principal=None,
                       login_after_bot_check=False, keep_video_on_site=False) -> dict:
    """Starts `urlmedia_<drama_id>`; poll GET /api/jobs/{job_id}. The job
    waits in line when MAX_PARALLEL_DOWNLOADS are running or the last start
    was under START_SPACING_SECONDS ago. 422 bad or private URL, wrong
    content_mode, bad part times, or audio or video exists without
    confirm_replace_audio (details.reason "confirm_replace_audio"); 503 the
    host doesn't resolve or yt-dlp is missing; 404 no drama; 409 while a
    job or upload runs for the drama, or the queue is full.
    allow_long raises the 6 h cap to 12 h for this download only;
    part_start/part_end (h:mm:ss) download just that section. max_height
    (one of ytdlp_child.VIDEO_HEIGHTS) keeps a video no taller than that;
    it means nothing for audio only or a direct file link. keep_lines
    downloads the title's video again (module docstring): it replaces the
    media without confirm_replace_audio, and an empty url means the title's
    own link. use_saved_cookies False leaves out the Settings yt-dlp cookies
    (a link given from away from the PC); login_after_bot_check lets a signed-in account's
    YouTube link retry with them, for a public video, once refused as a bot check. The site's own captions come with every
    video-site download of a whole video and are kept as hints for recognition and
    translation; use_site_captions also makes them the lines of a title that has none,
    which skips recognition. principal is the request's: a member's own upload size limit
    holds for a direct file link (three times it for a video-site download's folder),
    read when the download runs, and their rights are checked again when a queued
    download starts. keep_video_on_site (a plain YouTube video link only) downloads just the
    sound and records the video's id, so the Watch page plays the picture from YouTube."""
    flags = (audio_only, confirm_replace_audio, allow_long, exact_cuts, keep_lines, use_site_captions,
             keep_video_on_site)
    if not all(isinstance(f, bool) for f in flags):
        raise InvalidInputError("audio_only, confirm_replace_audio, allow_long, exact_cuts, "
                                "keep_lines, use_site_captions and keep_video_on_site must be true or false.")
    external_id = _keep_on_site_id(url, keep_video_on_site, keep_lines, part_start, part_end, exact_cuts)
    audio_only = audio_only or external_id is not None
    if use_site_captions and keep_lines:
        raise InvalidInputError("Downloading again keeps the lines, so it can't also take them from the site's captions.")
    if keep_lines:
        url, confirm_replace_audio = _redownload_link(drama_id, url, part_start, part_end, exact_cuts), True
    if max_height is not None and (isinstance(max_height, bool)
                                   or max_height not in ytdlp_child.VIDEO_HEIGHTS):
        raise InvalidInputError("Unknown video quality.",
                                details={"allowed": list(ytdlp_child.VIDEO_HEIGHTS)})
    start, end = parse_clock(part_start, "start"), parse_clock(part_end, "end")
    if end is not None and end <= (start or 0):
        raise InvalidInputError("The end of the part must be after its start.")
    if end is not None and end - (start or 0) > ytdlp_child.HARD_MAX_DURATION_SECONDS:
        raise InvalidInputError("The part is longer than 12 hours. Choose a shorter part.")
    ranged = start is not None or end is not None
    if exact_cuts and not ranged:
        raise InvalidInputError("Exact cuts only apply when you choose a part.")
    url, _ = _check_request(drama_id, url, audio_only, confirm_replace_audio)
    if direct_media_ext(url) is not None and (ranged or exact_cuts):
        raise InvalidInputError("Choosing a part works for video-site links, not direct file links.")
    options = {"allow_long": allow_long, "part_start": start if ranged else None,
               "part_end": end, "exact_cuts": exact_cuts if ranged else None,
               "max_height": None if audio_only else max_height, "keep_lines": keep_lines,
               "starter_id": (principal or {}).get("user_id"),
               "external_video_id": external_id,
               "use_saved_cookies": use_saved_cookies is True, "use_site_captions": use_site_captions,
               "login_after_bot_check": login_after_bot_check is True and use_saved_cookies is not True,
               # A part's cues would start at the part's zero, and a direct file has no site.
               "captions": () if ranged or direct_media_ext(url) is not None else ytdlp_child.caption_languages(
                   (db.get_drama(drama_id) or {}).get("source_language"))}
    with media_upload_service.claims_lock:
        if drama_id in media_upload_service.claimed:
            raise ConflictError("Another upload is in progress for this title.")
        media_upload_service.claimed.add(drama_id)
    try:
        with _start_lock:
            if drama_service.job_running_for_drama(drama_id):
                raise ConflictError(_BUSY)
            if _queued_total() >= MAX_QUEUED_DOWNLOADS:
                raise ConflictError(_QUEUE_FULL)
            job_id = job_id_for(drama_id)
            background_jobs.clear_finished_job(job_id)
            _enqueue(job_id, youtube=_is_youtube(url))
            try:
                started = job_launch.start_job(
                    job_id, _download_job, job_id, drama_id, url, audio_only,
                    confirm_replace_audio, options, description=f"URL download (title #{drama_id})",
                    line_fields=db.FULL_SYNC if use_site_captions else ())
            except BaseException:
                _leave_queue(job_id)
                raise
            if not started:
                _leave_queue(job_id)
                raise ConflictError(_BUSY)
        return {"job_id": job_id}
    finally:
        with media_upload_service.claims_lock:
            media_upload_service.claimed.discard(drama_id)
