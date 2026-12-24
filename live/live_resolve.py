"""
live_resolve.py -- turns a Live stream's page link into the direct media URL
the capture fetches, through yt-dlp, without downloading anything; and the
error Live capture raises with a message meant for the owner.
"""
import re
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from yt_dlp import _Params


class LiveCaptureError(RuntimeError):
    """Raised when the stream URL can't be resolved or capture can't
    start, so callers can show a clear message instead of a raw
    yt-dlp/subprocess traceback."""


class StreamEnded(LiveCaptureError):
    """resolve_stream_url(live_only=True) found the page no longer live."""


# A LiveCaptureError, not a subclass: the status strips only that class's name from the stored error.
OFFLINE_MESSAGE = "This stream is offline right now. Start again when it is live."

# yt-dlp's live_status values for a page whose broadcast is over.
_ENDED_LIVE_STATUSES = ("was_live", "post_live", "not_live")

# Attempted in order until one returns a usable format. "No video formats
# found" on a confirmed-live, confirmed-up-to-date-yt-dlp stream is a real,
# widely-reported YouTube-side issue, not a bug specific to this app: since
# 2024 YouTube has increasingly required a proof-of-origin ("PO") token for
# the default web player client, and yt-dlp's own maintainers' documented
# workaround is to request formats through a different player client that
# doesn't need one -- which one currently works shifts over time as YouTube
# and yt-dlp keep adjusting, so several are tried rather than betting on one.
_YOUTUBE_CLIENT_FALLBACKS = ["android", "tv", "web_safari"]

# Deliberately small: these fail identically on every attempt (wrong link,
# no access, gone), so retrying would just waste time. Everything else --
# including yt-dlp/YouTube error strings not seen before, like "no video
# formats found" or "the page needs to be reloaded" -- is assumed to be a
# transient/format-availability issue worth retrying through the
# player-client fallbacks below, rather than hardcoding each new error
# string as it's discovered.
_NON_RETRYABLE_STREAM_ERROR_PHRASES = (
    "private video",
    "video unavailable",
    "video has been removed",
    "this video is no longer available",
    "not available in your country",
)


# YouTube answers this for the whole PC's address, not per player client, so
# every further client only adds requests to a PC already being refused.
_SIGN_IN_CHECK_PHRASES = ("sign in to confirm you",)
SIGN_IN_CHECK_MESSAGE = (
    "YouTube is asking this PC to prove it isn't a bot, so the stream can't be opened. "
    "Stop using YouTube from this PC for a while and try again later, or save a cookies "
    "file from a signed-in browser in Settings (Advanced, Program locations).")


# Retrying through other player clients cannot make a channel go live, so these end the lookup at once.
_OFFLINE_PHRASES = (
    "is not currently live",
    "is offline",
    "live event will begin",
    "premieres in",
)


def _reason(exc) -> str:
    """yt-dlp's own first line, for the first line of the error: the job status
    shows only that line, and "Couldn't resolve" alone does not say why."""
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    text = re.sub(r"^ERROR:\s*", "", lines[0]) if lines else ""
    return text or type(exc).__name__


# A script only one of the languages writes. A title in Han characters alone says
# nothing: Chinese and Japanese both write them. Chinese titles borrow the odd の,
# so kana must be a fair share of the title. The middle dot and long-vowel mark
# sit in the katakana block but Chinese titles use the dot as a separator.
_KANA_RE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff]")
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
_MIN_SCRIPT_CHARS = 2


def title_language(title: str) -> str | None:
    """The language a stream title's script gives away, else None."""
    title = title or ""
    kana, hangul = len(_KANA_RE.findall(title)), len(_HANGUL_RE.findall(title))
    han, thai = len(_HAN_RE.findall(title)), len(_THAI_RE.findall(title))
    if hangul >= _MIN_SCRIPT_CHARS and hangul > kana:
        return "ko"
    if kana >= _MIN_SCRIPT_CHARS and kana * 10 >= kana + han:
        return "ja"
    if thai >= _MIN_SCRIPT_CHARS:
        return "th"
    return None


def title_language_notice(title: str, source_language: str) -> str | None:
    """One sentence when the stream's title is plainly in another language than
    the captions are set to, as file titles get from the audio check
    (whisper_transcribe.language_mismatch_notice), else None."""
    from whisper_transcribe import CHECKED_LANGUAGE_NAMES
    seen = title_language(title)
    chosen = CHECKED_LANGUAGE_NAMES.get(source_language)
    if seen is None or chosen is None or seen == source_language:
        return None
    return (f"This stream's title looks {CHECKED_LANGUAGE_NAMES[seen]}, but captions are set to "
            f"{chosen}. If the speech is {CHECKED_LANGUAGE_NAMES[seen]}, stop and start again with that language.")


def _unresolved_error(last_exc, rung_count: int, custom_ladder: bool) -> LiveCaptureError:
    head = (f"Couldn't resolve that stream URL: {_reason(last_exc)}\n\n"
            f"{type(last_exc).__name__}: {last_exc}\n\n")
    if custom_ladder:
        # A caller's own ladder never tried the player-client workarounds below, so the
        # advice about them would misdescribe what happened.
        return LiveCaptureError(
            head + f"Tried {rung_count} format choice{'s' if rung_count != 1 else ''} with the default player client.")
    return LiveCaptureError(
        head +
        "Still failed after trying every known player-client workaround "
        f"({', '.join(_YOUTUBE_CLIENT_FALLBACKS)}). This usually means either YouTube's "
        "proof-of-origin token requirement, or that yt-dlp has no JavaScript runtime to "
        "use (Deno, Node, Bun or QuickJS; check the Diagnostics tab). If you don't have "
        "one, install Deno (https://deno.land) and run `pip install -U yt-dlp`. Otherwise "
        "this is a known, actively-shifting YouTube/yt-dlp issue, not specific to this "
        "app -- check https://github.com/yt-dlp/yt-dlp/issues for the current recommended "
        "workaround (often a specific --extractor-args player_client value, or supplying "
        "browser cookies via --cookies-from-browser), since which client currently works "
        "changes as both sides keep adjusting.")


def resolve_stream_url(url: str, cookies_browser: str | None = None, cookies_file: str | None = None,
                       proxy: str | None = None, ladder=None, live_only: bool = False,
                       on_title=None, on_failure=None) -> str:
    """
    Resolves a page URL (YouTube live, or anything yt-dlp supports) to a
    direct, ffmpeg-playable media URL WITHOUT downloading anything -- the
    piece that lets ffmpeg read an ongoing live broadcast the same way it
    reads a file.

    cookies_browser/cookies_file: pass yt-dlp the person's own login (see
    video_download.cookie_options()) for a stream page that needs it.
    proxy: when given, every request yt-dlp makes (redirects included) goes
    through this proxy URL (yt-dlp's `proxy` option).
    live_only: raise StreamEnded when the page is no longer live, rather than
    hand back the recording that replaces a broadcast once it ends.
    on_title(title): called with the page's title ("" without one) once resolved.
    on_failure(fmt, player_client, exc): called for each attempt that failed, so a caller that
    only keeps the last error can still say why every earlier one failed.
    """
    try:
        import yt_dlp
    except ImportError as exc:
        raise ImportError("Live capture needs yt-dlp: pip install yt-dlp") from exc

    import video_download
    cookie_opts = video_download.cookie_options(cookies_browser, cookies_file)

    def _try(fmt, player_client=None):
        opts = {"format": fmt, "quiet": True, "no_warnings": True,
                # Since late 2025, YouTube downloads need an external JS
                # runtime through yt-dlp's EJS system, or formats silently
                # go missing -- likely the real cause behind at least some
                # of the "no video formats found" failures this already
                # works around below. Deno is yt-dlp's own default; listing
                # the others too means it still works if only one of them
                # happens to be installed.
                "js_runtimes": {"deno": {}, "node": {}, "bun": {}, "quickjs": {}},
                **cookie_opts}
        if proxy:
            opts["proxy"] = proxy
        if player_client:
            opts["extractor_args"] = {"youtube": {"player_client": [player_client]}}
        # yt-dlp's _Params TypedDict is narrower than the options this builds from settings.
        with yt_dlp.YoutubeDL(cast("_Params", opts)) as ydl:
            return video_download.strip_session_fields(ydl.extract_info(url, download=False))

    last_exc = None
    rungs = ladder or [("bestaudio/best", None), ("best", None),
                       *(("best", c) for c in _YOUTUBE_CLIENT_FALLBACKS)]
    for fmt, player_client in rungs:
        try:
            info = _try(fmt, player_client)
            break
        except Exception as exc:
            last_exc = exc
            if on_failure is not None:
                on_failure(fmt, player_client, exc)
            if any(phrase in str(exc).lower() for phrase in _OFFLINE_PHRASES):
                raise LiveCaptureError(f"{OFFLINE_MESSAGE}\n\n{_reason(exc)}") from exc
            if any(phrase in str(exc).lower() for phrase in _SIGN_IN_CHECK_PHRASES):
                raise LiveCaptureError(f"{SIGN_IN_CHECK_MESSAGE}\n\n{_reason(exc)}") from exc
            if any(phrase in str(exc).lower() for phrase in _NON_RETRYABLE_STREAM_ERROR_PHRASES):
                raise LiveCaptureError(
                    f"Couldn't resolve that stream URL: {_reason(exc)}\n\n{type(exc).__name__}: {exc}\n\n"
                    "Common causes: the link is wrong/private/region-locked, the stream "
                    "hasn't started yet, or it's already ended."
                ) from exc
    else:
        raise _unresolved_error(last_exc, len(rungs), custom_ladder=bool(ladder)) from last_exc

    if live_only and info.get("live_status") in _ENDED_LIVE_STATUSES:
        raise StreamEnded("The stream is no longer live.")
    if on_title is not None:
        on_title(str(info.get("title") or ""))
    stream_url = info.get("url")
    if not stream_url:
        raise LiveCaptureError(
            "yt-dlp resolved the page but didn't return a direct stream URL -- "
            "this can happen for a stream that hasn't gone live yet."
        )
    return stream_url
