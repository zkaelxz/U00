"""Reading a source's chapter in the app without importing it: lists the pages, then serves each picture from a kept copy fetched at the reader's pace."""

import hashlib
import os
import threading
import time
from collections import OrderedDict

from lib.errors import DependencyUnavailableError, NotFoundError, UnsupportedOperationError
from services import sources_search_service as search
from services.sources_extension_service import require_not_extension_only
from sources import health, ladder, registry, store
from sources.models import ChapterInfo, FailureReason, SourceError

# Only sites whose picture host answers a plain GET with the site's Referer; a source joins this list once it has been checked to.
READER_SOURCES = ("mangak", "rawkuma")
# A reader loads a chapter's pictures in a row, so it asks for a shorter gap than the person's page pace; the host's
# declared interval, Retry-After and the automatic slowdown still lengthen it (sources.http._wait_turn).
READER_IMAGE_PACE = (0.3, 0.9)
MAX_PAGE_BYTES = 12 * 1024 * 1024
MAX_PAGES_PER_CHAPTER = 400
_KEEP_SECONDS = 3 * 86400
_CACHE_CEILING_BYTES = 400 * 1024 * 1024
# Short, because each waiting request holds one of the app's worker threads.
_WAIT_FOR_TURN_SECONDS = 15
# Per member, so one account's burst of page requests cannot fill the worker threads.
_MAX_WAITING_PER_OWNER = 8
_RETRY_AFTER_FAILURE = 120
_MAX_CHAPTERS_PER_OWNER = 10

# Picture addresses are only ever ones the adapter read from the site's own chapter page, never one the client
# sends, so this cannot be pointed at an address of the caller's choosing. Keyed by who opened the chapter too.
_chapters: "OrderedDict[tuple, list]" = OrderedDict()
_failed: dict[tuple, float] = {}
_lock = threading.Lock()
_fetch_locks: dict[str, threading.Lock] = {}
_waiting: dict[str, int] = {}

_MAGIC = ((b"\xff\xd8\xff", "jpg", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
          (b"GIF8", "gif", "image/gif"))


def _sniff(data: bytes):
    for magic, ext, media_type in _MAGIC:
        if data.startswith(magic):
            return ext, media_type
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def reader_dir() -> str:
    return os.path.join(store.cache_dir(), "reader")


def _enabled(source: str) -> None:
    search.enabled_source(source)
    if source not in READER_SOURCES:
        raise UnsupportedOperationError("This source can't be read in the app yet.")
    require_not_extension_only(source)


def _take_turn(owner: str, source: str) -> threading.Lock:
    """The source's lock, held by the caller; DependencyUnavailableError (503) when the site is busy, so a client can tell busy from missing."""
    with _lock:
        if _waiting.get(owner, 0) >= _MAX_WAITING_PER_OWNER:
            raise DependencyUnavailableError("Too many pages are loading at once. Try again in a moment.")
        _waiting[owner] = _waiting.get(owner, 0) + 1
        lock = _fetch_locks.setdefault(source, threading.Lock())
    try:
        got = lock.acquire(timeout=_WAIT_FOR_TURN_SECONDS)
    finally:
        with _lock:
            _waiting[owner] -= 1
    if not got:
        raise DependencyUnavailableError("The site is busy. Try again in a moment.")
    return lock


def _key(owner: str, source: str, series_id: str, chapter_id: str) -> tuple:
    return (owner, source, series_id, chapter_id)


def chapter_pages(owner: str, source: str, series_id: str, chapter_id: str) -> int:
    """How many pages the chapter has; opens the site's chapter page at the person's page pace the first time."""
    source = str(source or "")
    _enabled(source)
    series_id = search.clean_series_id(series_id)
    chapter_id = search.clean_series_id(chapter_id)
    key = _key(owner, source, series_id, chapter_id)
    with _lock:
        known = _chapters.get(key)
        if known is not None:
            _chapters.move_to_end(key)
            return len(known)
    lock = _take_turn(owner, source)
    try:
        adapter = registry.get_adapter(source)
        ladder.check_terms(source, adapter.capabilities())
        refs = adapter.get_pages(ChapterInfo(source, series_id, chapter_id, chapter_id))
    except Exception as e:
        search._raise_error_view(search.error_view(e, source))
    finally:
        lock.release()
    refs = list(refs or [])[:MAX_PAGES_PER_CHAPTER]
    if not refs:
        raise NotFoundError("No pages were found in this chapter.")
    with _lock:
        _chapters[key] = refs
        # Per member: one account opening many chapters must not push another's open chapter out.
        mine = [k for k in _chapters if k[0] == owner]
        for old in mine[:max(0, len(mine) - _MAX_CHAPTERS_PER_OWNER)]:
            del _chapters[old]
            for k in [k for k in _failed if k[:4] == old]:
                _failed.pop(k, None)
    return len(refs)


def _path(owner: str, source: str, series_id: str, chapter_id: str, index: int, ext: str) -> str:
    stem = hashlib.sha256(f"{owner}\0{source}\0{series_id}\0{chapter_id}\0{index}".encode()).hexdigest()[:40]
    return os.path.join(reader_dir(), f"{stem}.{ext}")


def _kept(owner: str, source: str, series_id: str, chapter_id: str, index: int):
    for ext, media_type in (("jpg", "image/jpeg"), ("png", "image/png"), ("webp", "image/webp"), ("gif", "image/gif")):
        path = _path(owner, source, series_id, chapter_id, index, ext)
        try:
            if time.time() - os.stat(path).st_mtime < _KEEP_SECONDS:
                return path, media_type
        except FileNotFoundError:
            continue
    return None


def _trim(folder: str) -> None:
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


def _download(adapter, ref, owner: str, source: str, series_id: str, chapter_id: str, index: int):
    client = adapter.client
    client.max_image_bytes = MAX_PAGE_BYTES
    # A block page answered with 200 is otherwise read up to the larger page cap before it is refused.
    client.max_page_bytes = MAX_PAGE_BYTES
    try:
        data = client.get(ref.url, classify_body=False, headers=ref.headers, action=f"Loading page {index + 1}",
                          image_pace=READER_IMAGE_PACE).content
        kind = _sniff(data or b"")
        if kind is None or len(data) > MAX_PAGE_BYTES:
            raise SourceError("The page did not come back as a picture.", FailureReason.HTTP_ERROR)
    except SourceError as e:
        health.record_stage_error(source, health.IMAGES, e)
        raise
    # Not through the adapter's download_page, which would note this itself.
    health.record_stage(source, health.IMAGES)
    ext, media_type = kind
    folder = reader_dir()
    os.makedirs(folder, exist_ok=True)
    path = _path(owner, source, series_id, chapter_id, index, ext)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    _trim(folder)
    return path, media_type


def _refuse_recent_failure(failed_key: tuple) -> None:
    with _lock:
        failed_at = _failed.get(failed_key)
    if failed_at and time.time() - failed_at < _RETRY_AFTER_FAILURE:
        raise NotFoundError("No such page.")


def page_file(owner: str, source: str, series_id: str, chapter_id: str, index: int):
    """(path, media type) of one page. NotFoundError when the chapter was not opened here first, the page does not
    exist or the site would not give it; a failure is not retried for two minutes."""
    source = str(source or "")
    _enabled(source)
    series_id = search.clean_series_id(series_id)
    chapter_id = search.clean_series_id(chapter_id)
    key = _key(owner, source, series_id, chapter_id)
    with _lock:
        refs = _chapters.get(key)
    if refs is None or not 0 <= index < len(refs):
        raise NotFoundError("No such page.")
    kept = _kept(owner, source, series_id, chapter_id, index)
    if kept:
        return kept
    failed_key = key + (index,)
    # Before queueing, so a page that is known to be missing is never answered as busy.
    _refuse_recent_failure(failed_key)
    lock = _take_turn(owner, source)
    try:
        # And again: the request ahead in the queue may have just failed on this page.
        _refuse_recent_failure(failed_key)
        kept = _kept(owner, source, series_id, chapter_id, index)
        if kept:
            return kept
        try:
            return _download(registry.get_adapter(source), refs[index], owner, source, series_id, chapter_id, index)
        except store.SourcesDatabaseBusy:
            raise  # answered 503: the PC was busy, which says nothing about the page
        except Exception:
            with _lock:
                _failed[failed_key] = time.time()
            raise NotFoundError("No such page.") from None
    finally:
        lock.release()
