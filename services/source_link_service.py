"""
services/source_link_service.py -- a title's "where it came from" link in
its two stored forms.

`dramas.source_url` holds the display-safe form (scheme, host, path; see
shared.display_url), which every API response, page and report
may show. Cleaning can break a link that needs its query (a video id in
`?v=`), so when cleaning changes the link the raw one is also kept in
`dramas.source_url_full`, empty otherwise. That column can hold a signed
token, so it is read only by `source_link` for the PC-only route
GET /api/dramas/{id}/source-link and, server side only, by the comic
chapter list (to find the adapter and series; it is never returned). Nothing
logs it and no other response model, report, page or manifest carries it.
"""

import re
from urllib.parse import urlsplit

import db
from engine_backends import shared
from lib.errors import NotFoundError


def split_source_url(raw) -> tuple:
    """(clean, full) for storing a link: full is the raw link only when
    cleaning changed it and left something usable, else ""."""
    raw = str(raw or "").strip()
    clean = shared.display_url(raw)
    return clean, (raw if clean and raw != clean else "")


_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com")


def _rebuilt_watch_link(drama: dict) -> str:
    """The watch link of a title kept on YouTube whose saved link was cut to a bare "/watch", else "". The id is the
    one the Watch page already hands to anyone who can watch the title, so showing it adds nothing."""
    video_id = drama.get("external_video_id")
    if not isinstance(video_id, str) or not _YOUTUBE_ID.fullmatch(video_id):
        return ""
    try:
        parts = urlsplit(drama.get("source_url") or "")
    except ValueError:
        return ""
    if (parts.hostname or "").lower() in _YOUTUBE_HOSTS and parts.path == "/watch" and not parts.query:
        return f"https://www.youtube.com/watch?v={video_id}"
    return ""


def best_link(drama: dict) -> str:
    """The link to act on (open, fill details from, download): the raw one when kept, else the video link rebuilt from
    the kept YouTube id, else the cleaned one."""
    full = (drama.get("source_url_full") or "").strip()
    return full or _rebuilt_watch_link(drama) or (drama.get("source_url") or "").strip()


def shown_link(drama: dict) -> str:
    """The link every viewer may see: the cleaned one, or the rebuilt YouTube watch link where cleaning cut the id."""
    return _rebuilt_watch_link(drama) or shared.display_url(drama.get("source_url"))


def _is_http(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def source_link(drama_id) -> dict:
    """{"url": the raw link when one was kept, else the cleaned one}. A
    title saved before the raw form had its own column may still hold the
    typed link in source_url, which is the owner's original too."""
    drama = db.get_drama(drama_id)
    if drama is None:
        raise NotFoundError(f"No drama with id {drama_id}.")
    full = best_link(drama)
    if _is_http(full):
        return {"url": full}
    return {"url": shared.display_url(drama.get("source_url"))}
