"""Covers for Sources search results: remembered from a search, fetched lazily at the source's pace, kept on the PC and served by the app itself."""

import hashlib
import os
import threading
import time
from collections import OrderedDict

from lib.errors import InvalidInputError, NotFoundError, UnsupportedOperationError
from services import cover_art_service
from services.sources_extension_service import require_not_extension_only
from services.sources_registry_service import require_source
from sources import registry, store

# A picture address is only ever one a source's own adapter returned in a search, never one the client sends,
# so this route cannot be pointed at an address of the caller's choosing.
_MAX_REMEMBERED = 2000
_MAX_COVER_BYTES = 2 * 1024 * 1024
_KEEP_SECONDS = 30 * 86400
_RETRY_AFTER_FAILURE = 3600
_CACHE_CEILING_BYTES = 150 * 1024 * 1024
# Slower than a page fetch: a grid asks for a dozen covers at once and a site should see them trickle in.
COVER_PACE = (1.0, 2.5)

_remembered: "OrderedDict[tuple[str, str], tuple[str, str]]" = OrderedDict()
_failed: dict[tuple[str, str], float] = {}
_lock = threading.Lock()
# One cover at a time: the per-site gap then holds however many the page asks for together.
_fetch_lock = threading.Lock()


def covers_dir() -> str:
    return os.path.join(store.cache_dir(), "covers")


def remember(source: str, series_id: str, cover_url: str, page_url: str = "") -> None:
    """Notes the picture address a search result carried, so the page can ask for it by source and series id."""
    if not str(cover_url or "").lower().startswith(("http://", "https://")):
        return
    key = (str(source), str(series_id))
    with _lock:
        _remembered[key] = (cover_url, page_url or "")
        _remembered.move_to_end(key)
        while len(_remembered) > _MAX_REMEMBERED:
            _remembered.popitem(last=False)


def _stem(source: str, series_id: str) -> str:
    return hashlib.sha256(f"{source}\0{series_id}".encode()).hexdigest()[:40]


def _cached(source: str, series_id: str):
    folder, stem = covers_dir(), _stem(source, series_id)
    for ext, media_type in (("jpg", "image/jpeg"), ("png", "image/png"), ("webp", "image/webp")):
        path = os.path.join(folder, f"{stem}.{ext}")
        try:
            if time.time() - os.stat(path).st_mtime < _KEEP_SECONDS:
                return path, media_type
        except FileNotFoundError:
            continue
    return None


def _trim(folder: str) -> None:
    """Drops the least recently written covers once the folder passes its ceiling."""
    try:
        files = [(e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(folder) if e.is_file()]
    except OSError:
        return
    total = sum(size for _, size, _ in files)
    for _, size, path in sorted(files):
        if total <= _CACHE_CEILING_BYTES:
            break
        try:
            os.remove(path)
            total -= size
        except OSError:
            pass


def _download(source: str, series_id: str, cover_url: str, page_url: str):
    client = registry.get_adapter(source).client
    client.max_image_bytes = _MAX_COVER_BYTES
    referer = cover_art_service.cover_referer(cover_url, page_url)
    data = client.get(cover_url, classify_body=False, headers={"Referer": referer} if referer else {},
                      action="Loading a cover", image_pace=COVER_PACE).content
    if not data or len(data) > _MAX_COVER_BYTES:
        raise InvalidInputError("No usable cover.")
    clean, ext, _, _ = cover_art_service._clean_image(data)
    folder = covers_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{_stem(source, series_id)}.{ext}")
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(clean)
    os.replace(tmp, path)
    _trim(folder)
    return path, cover_art_service._FORMATS[{"jpg": "JPEG", "png": "PNG", "webp": "WEBP"}[ext]][1]


def _enabled(source: str) -> None:
    require_source(source)
    if not registry.is_enabled(source):
        raise UnsupportedOperationError("That source is switched off.")
    require_not_extension_only(source)


def cover_file(source: str, series_id: str):
    """(path, media type) of a search result's cover, fetching it first when it is not kept yet.
    NotFoundError when the source has none or it could not be loaded; a failure is not retried for an hour."""
    _enabled(source)
    series_id = str(series_id)
    kept = _cached(source, series_id)
    if kept:
        return kept
    key = (source, series_id)
    with _lock:
        address = _remembered.get(key)
        failed_at = _failed.get(key)
    if address is None or (failed_at and time.time() - failed_at < _RETRY_AFTER_FAILURE):
        raise NotFoundError("No cover.")
    with _fetch_lock:
        kept = _cached(source, series_id)
        if kept:
            return kept
        try:
            return _download(source, series_id, *address)
        except Exception:
            with _lock:
                _failed[key] = time.time()
            raise NotFoundError("No cover.") from None
