"""
services/sources_save_service.py -- saving a comic source's chapters to a
folder on this PC as CBZ files, for reading elsewhere, without opening a
drama or Scanlate.

`start_chapter_save` takes chapter ids only, like a chapter import: the job
re-reads the series' chapter list (the adapter builds every URL) and keeps
the requested ids, matched by id. Each chapter becomes one file:

    <save folder>/<source>/<series title>/<NNNN> <chapter title>.cbz

A series moved from another source keeps saving into its old folder
(`moved_folder`); nothing there is renamed.

The save folder is `<data dir>/saved_comics` unless the owner picked another
one on the PC (`set_save_folder`, e.g. a folder a comic server watches). While a
picked folder is missing nothing is saved, and the reader shows the default's.

NNNN is the chapter's place in the series' reading order, so files sort in
reading order. Names come from the site, so they are reduced to safe file
names (no separators, reserved characters or Windows device names) and the
final path is checked to stay inside the save folder. A chapter the folder
already holds (with at least one image) is skipped, so saving again only adds
what's missing. It is recognised by its chapter key, not by NNNN: a chapter
the site inserts mid-list moves every later one's place. A file
is written to a `.part` beside it and renamed into place only when complete,
so a cancelled or failed chapter never leaves a half CBZ behind.

The CBZ holds the pages in order (`001.webp`, ...) stored uncompressed, plus
a ComicInfo.xml (series, chapter title, number, language) that comic readers
use. One save runs at a time in this process (`sources_save`, 409
otherwise). Results carry outcomes and counts only, never paths.

`save_series_chapters` is the save itself, shared with the tracked-series
check (services/chapter_check_service.py), which saves new chapters of a series whose
"Save new chapters as CBZ" is on. Two saves of the same chapter at once
each write their own `.part`, and the rename keeps one whole file.
"""

import logging
import os
import re
import threading
import zipfile
from xml.sax.saxutils import escape

import background_jobs
import db
import portable
from lib.atomic_write import flush_to_disk
from lib.file_manager import NoDesktopError, open_folder as _launch
from lib.safe_paths import contained, is_device_name, plain_name
from lib.errors import ConflictError, InvalidInputError, UnsupportedOperationError
from services.sources_import_service import parse_chapter_ids
from services.sources_registry_service import scrub, safe_url
from services.sources_search_service import (SAVE_JOB_ID, enabled_source, error_view,
                                             JobFailed, clean_series_id, start_job)
from sources import base, chapter_check, chapter_order, health, ladder, registry, store
from sources.http_transport import Cancelled
from sources.models import ChallengeDetected, FailureReason, SourceError, TermsProhibited

log = logging.getLogger(__name__)

# The reader refuses a chapter with more pages than this, so saving one would
# only produce a file that never opens.
MAX_CHAPTER_PAGES = 2000
# A chapter's pages are held in memory until the CBZ is written, and each
# page may be up to the transport's image cap, so the total needs its own cap.
MAX_CHAPTER_BYTES = 1024 * 1024 * 1024

SAVE_DIRNAME = "saved_comics"
SETTING = "comic_save"
MAX_FOLDER_LEN = 1000
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")
MAX_NAME = 120
MAX_NAME_LEN = 255   # any existing folder or file name; MAX_NAME is what a save writes
_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_SAVED_FILE = re.compile(r"\d{4,} (.+)\.cbz", re.I)
_NOT_ATTEMPTED = "Not attempted: the save stopped before this chapter."
_FOLDER_MISSING = ("The save folder on the PC is missing (its drive may be unplugged). Nothing is saved until it is "
                   "back or another folder is picked.")


def default_root() -> str:
    return os.path.join(portable.data_dir(), SAVE_DIRNAME)


def _picked_folder():
    saved = db.get_app_setting(SETTING) or {}
    folder = saved.get("folder") if isinstance(saved, dict) else None
    return folder if isinstance(folder, str) and folder else None


def save_root() -> str:
    """The folder saved chapters are read from."""
    folder = _picked_folder()
    return folder if folder and os.path.isdir(folder) else default_root()


def _save_into(root: str | None = None) -> str:
    """The folder chapters are saved into (`root`, or the current one). Refused while a picked one
    is missing: a chapter put in the default instead counts as saved, and nobody finds it there
    once the drive is back."""
    root = root or _picked_folder() or default_root()
    if root != default_root() and not os.path.isdir(root):
        raise ConflictError(_FOLDER_MISSING)
    return root


def get_save_folder() -> dict:
    """PC only (it is a path on this PC): the folder saves go to, whether
    the owner picked it, and whether a picked folder is missing."""
    picked = _picked_folder()
    return {"folder": picked or default_root(), "custom": bool(picked),
            "picked_missing": bool(picked and not os.path.isdir(picked))}


def set_save_folder(folder) -> dict:
    """An existing folder given as a full path; "" goes back to the default."""
    if not isinstance(folder, str):
        raise InvalidInputError("Enter a folder.")
    folder = folder.strip()
    if not folder:
        db.set_app_setting(SETTING, {})
        return get_save_folder()
    if len(folder) > MAX_FOLDER_LEN or any(ord(c) < 32 for c in folder):
        raise InvalidInputError("That folder path is not valid.")
    if not os.path.isabs(folder):
        raise InvalidInputError("Use the full path of the folder, starting with its drive.")
    if not os.path.isdir(folder):
        raise InvalidInputError("That folder does not exist on this PC.")
    db.set_app_setting(SETTING, {"folder": os.path.realpath(folder)})
    return get_save_folder()


def open_save_folder() -> dict:
    """Opens the save folder in the PC's file manager (the default is created if needed)."""
    folder = _save_into()
    os.makedirs(folder, exist_ok=True)
    try:
        _launch(folder)
    except NoDesktopError:
        raise UnsupportedOperationError("Baihe is running as a background service on this PC, so it "
                                        "can't open a window. Open the folder yourself in File Explorer.") from None
    except OSError:
        raise UnsupportedOperationError("This PC has no file manager the app can open.") from None
    return {"opened": True}


def safe_name(text, fallback: str) -> str:
    """One path component from site text: reserved characters become spaces,
    whitespace collapses, leading and trailing dots/spaces go (hidden files;
    Windows drops trailing ones), a device name gets "_" after its device part, and the
    result is at most MAX_NAME chars."""
    name = " ".join(_UNSAFE_CHARS.sub(" ", str(text or "")).split())[:MAX_NAME].strip(" .")
    if not name:
        name = fallback
    if is_device_name(name):
        # After the device part, not at the end: Windows reads "CON.Air_" as CON.
        base, dot, rest = name.partition(".")
        name = f"{base}_{dot}{rest}"
    return name


def series_folder_name(series_title, series_id) -> str:
    """"Title [id]": the title is for people and Jellyfin, the id keeps two
    series whose titles clean up to the same name in separate folders."""
    return f"{safe_name(series_title, 'series')} [{safe_name(series_id, 'id')}]"


def record_saved_by(source_dir: str, series_dir: str, owner_user_id) -> None:
    """Notes that a signed-in user saved into this series folder, so the
    reader shows it to them (saved_comics_service). The PC owner (None)
    needs no row: they see every folder."""
    if owner_user_id is None:
        return
    with store.connect() as conn:
        conn.execute("INSERT INTO saved_series_owners(source_dir, series_dir, owner_user_id) "
                     "SELECT ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM saved_series_owners "
                     "WHERE source_dir=? AND series_dir=? AND owner_user_id=?)",
                     (source_dir, series_dir, owner_user_id) * 2)


def series_saved_by(owner_user_id) -> set:
    """(source folder, series folder) names this user saved into."""
    with store.connect() as conn:
        return {(r["source_dir"], r["series_dir"]) for r in conn.execute(
            "SELECT source_dir, series_dir FROM saved_series_owners WHERE owner_user_id = ?",
            (owner_user_id,))}


def saved_component(value, what: str) -> str:
    """`value` when it can be one saved source, series or chapter name; 422 otherwise."""
    text = value if isinstance(value, str) else ""
    if (not text or len(text) > MAX_NAME_LEN or text in (".", "..") or text.startswith(".")
            or any(c in text for c in "/\\:\0") or any(ord(c) < 32 for c in text)):
        raise InvalidInputError(f"{what} is not a saved {what}.")
    return text


def checked_folder(root: str, folder) -> tuple | None:
    """(source folder, series folder) when both names are safe to join onto the save folder and
    stay inside it, else None. A restored database can hold any string."""
    try:
        source_dir, series_dir = (saved_component(folder[0], "source"),
                                  saved_component(folder[1], "series"))
    except InvalidInputError:
        return None
    if not plain_name(source_dir) or not plain_name(series_dir):
        return None
    return (source_dir, series_dir) if contained(root, os.path.join(root, source_dir, series_dir)) else None


def moved_folder(root: str, source: str, series_id, owner_user_id) -> tuple | None:
    """The folder a moved series keeps saving into for this account (None: the PC owner), or None
    for its own. A choice made at the PC also holds for a member who can read that folder already;
    nobody gets to read a folder because a series was pointed at it."""
    folder = store.save_folder(source, series_id, owner_user_id)
    if folder is None and owner_user_id is not None:
        folder = store.save_folder(source, series_id)
    if folder is None or (owner_user_id is not None and folder not in series_saved_by(owner_user_id)):
        return None
    return checked_folder(root, folder)


def chapter_path(root: str, source_label: str, series_title: str, series_id, number: int,
                 chapter_title: str, folder_names: tuple | None = None) -> str:
    """`folder_names`: moved_folder's, in place of the folder named after the series."""
    folder = os.path.join(root, *(folder_names or (safe_name(source_label, "source"),
                                                   series_folder_name(series_title, series_id))))
    path = os.path.join(folder, f"{number:04d} {safe_name(chapter_title, 'chapter')}.cbz")
    real_root = os.path.realpath(root)
    if os.path.commonpath([real_root, os.path.realpath(path)]) != real_root:
        raise SourceError("A chapter's file name would leave the save folder.")
    return path


def comic_info(series: str, title: str, number, language: str, note: str = "") -> str:
    """`number` may be None for a chapter with no known order: the tag is left out
    rather than guessed."""
    notes = f"  <Notes>{escape(note)}</Notes>\n" if note else ""
    number_tag = f"  <Number>{number}</Number>\n" if number is not None else ""
    lang = f"  <LanguageISO>{escape(language)}</LanguageISO>\n" if language else ""
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<ComicInfo xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
            f"  <Series>{escape(series)}</Series>\n"
            f"  <Title>{escape(title)}</Title>\n"
            f"{number_tag}"
            f"{lang}"
            f"{notes}"
            "</ComicInfo>\n")


def image_ext(data) -> str:
    """The extension for image bytes, from their signature; "" when the
    bytes aren't a page image (an HTML error page sent with a 200, say)."""
    head = bytes(data[:16]) if isinstance(data, (bytes, bytearray)) else b""
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return ".avif"
    return ""


def write_cbz(path: str, images, series: str, title: str, number: int, language: str = "",
              note: str = ""):
    """`images` are (bytes, ext) in reading order. Written to `<path>.part`
    and renamed into place, so `path` only ever holds a whole CBZ."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = f"{path}.{os.getpid()}-{threading.get_ident()}.part"
    width = max(3, len(str(len(images))))
    try:
        with open(part, "wb") as f:
            with zipfile.ZipFile(f, "w", zipfile.ZIP_STORED) as zf:
                for i, (data, ext) in enumerate(images, start=1):
                    ext = str(ext or "").lower()
                    zf.writestr(f"{i:0{width}d}{ext if ext in IMAGE_EXTS else '.jpg'}", data)
                zf.writestr("ComicInfo.xml", comic_info(series, title, number, language, note),
                            compress_type=zipfile.ZIP_DEFLATED)
            flush_to_disk(f)
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise


def _without_site_stamp(images, language: str, wanted: bool | None, source: str = ""):
    """The chapter's pages with the site's repeating stamp erased where it can be proven;
    a failure here never costs the chapter its pages. Japanese chapters are left alone: the
    repeating marks on Japanese scans are publisher headers and ads, which are not stamps."""
    if wanted is None:
        wanted = store.watermark_auto(source)
    if not wanted or language.lower().startswith("ja") or language.lower() == "japanese":
        return images
    try:
        from scanlate import scanlate_stamp
        return scanlate_stamp.clean_images(images)
    except Exception:
        return images


def _has_images(path: str) -> bool:
    """True when the CBZ at `path` holds at least one image. A leftover file
    with none (or an unreadable one) counts as missing so it is fetched again."""
    try:
        with zipfile.ZipFile(path) as zf:
            return any(n.lower().endswith(IMAGE_EXTS) for n in zf.namelist())
    except (OSError, zipfile.BadZipFile, ValueError):
        return False


def _file_title(ch) -> str:
    return safe_name(ch.title or ch.chapter_id, "chapter")


class _SavedChapters:
    """Which file in a series folder already holds a listed chapter."""

    def __init__(self, listed):
        titles = [(_file_title(ch), None) for ch in listed]
        self._listed = self._index(titles, chapter_order.chapter_key)
        self._named = self._index(titles, chapter_order.own_name)
        self._files: dict | None = None

    def find(self, ch, path: str) -> str | None:
        """`path` (the chapter's own file name), or the one file with its title, or the one with its
        key. A key listed or saved twice (Chapter 1 of two seasons, the parts of one chapter) can't
        say which chapter a file is."""
        if os.path.exists(path) and _has_images(path):
            return path
        if self._files is None:
            self._files = self._index(self._saved_in(os.path.dirname(path)), chapter_order.chapter_key)
        title = _file_title(ch)
        key = chapter_order.chapter_key(title)
        listed, files = self._listed.get(key, []), self._files.get(key, [])
        for ours, theirs in (([x for x in listed if x[0] == title], [x for x in files if x[0] == title]),
                             (listed, files)):
            if (len(ours) == 1 and len(theirs) == 1 and _has_images(theirs[0][1])
                    and not chapter_order.other_part(title, theirs[0][0])
                    and not self._renumbered(title, theirs[0][0])):
                return theirs[0][1]
        return None

    def _renumbered(self, title: str, saved: str) -> bool:
        """Whether a saved file with a listed chapter's number is another one's, from before the site
        put a chapter in between: just one other has its name. That one is not taken for saved by its
        name, as a site can call whichever chapter is newest "RAW"."""
        ours, theirs = chapter_order.own_name(title), chapter_order.own_name(saved)
        return ours not in (None, theirs) and len(self._named.get(theirs, [])) == 1

    @staticmethod
    def _index(titles, key_of) -> dict:
        found: dict = {}
        for title, file in titles:
            key = key_of(title)
            if key is not None:
                found.setdefault(key, []).append((title, file))
        return found

    @staticmethod
    def _saved_in(folder: str) -> list:
        try:
            names = os.listdir(folder)
        except OSError:
            return []
        return [(m.group(1), os.path.join(folder, name)) for name in names
                if (m := _SAVED_FILE.fullmatch(name))]


def _row(ch, outcome: str, **extra) -> dict:
    return {"chapter_id": str(ch.chapter_id), "title": scrub(ch.title or ""),
            "outcome": outcome, **extra}


def _save_result(chapters: list, cancelled: bool, handoff) -> dict:
    counts = {k: sum(1 for c in chapters if c["outcome"] == k)
              for k in ("saved", "skipped", "failed", "not_attempted", "not_found")}
    return {"kind": "chapter_save", "chapters": chapters,
            "saved_count": counts["saved"], "skipped_count": counts["skipped"],
            "failed_count": counts["failed"], "not_attempted_count": counts["not_attempted"],
            "not_found_count": counts["not_found"],
            "partial": bool(counts["failed"] or counts["not_attempted"] or counts["not_found"]),
            "cancelled": bool(cancelled), "handoff": handoff}


def _download_pages(adapter, ch, on_page) -> list:
    """A chapter's pages as (bytes, ext) in reading order; `on_page(number, count)` is told
    before each one."""
    with base.parse_errors_as_layout_change():
        pages = adapter.get_pages(ch)
    if not pages:
        raise SourceError("The site returned no pages for this chapter.",
                          FailureReason.LAYOUT_CHANGED)
    if len(pages) > MAX_CHAPTER_PAGES:
        raise SourceError("This chapter has too many pages to save.")
    images, total_bytes = [], 0
    for j, page in enumerate(pages, start=1):
        on_page(j, len(pages))
        data, _ = adapter.download_page(page)
        ext = image_ext(data)
        if not ext:
            # Checked before writing: a saved chapter is never re-fetched.
            raise SourceError(f"Page {j} isn't an image (the site sent something else, "
                              "such as an error page).", FailureReason.HTTP_ERROR)
        total_bytes += len(data)
        if total_bytes > MAX_CHAPTER_BYTES:
            raise SourceError("This chapter is too large to save (its pages come to "
                              f"over {MAX_CHAPTER_BYTES // (1024 ** 3)} GB).")
        images.append((data, ext))
    return images


def save_series_chapters(adapter, name: str, series_id: str, chapter_ids, root: str | None = None,
                         progress=None, owner_user_id=None, remove_watermark: bool | None = None):
    """Saves the chapters of one series whose ids are in `chapter_ids`.
    Returns (rows, cancelled): one outcome row per id (reading order, then
    ids the list doesn't have as "not_found", or "not_attempted" when the list is short).
    A row carries the id asked for, also when the list now has another copy of that chapter
    (chapter_check.owed_in_list). `progress(fraction, message)`
    is told as it goes. Errors before any chapter (a missing save folder, terms, the chapter
    list, a cancel) raise; a chapter's own error is its row. A browser check, the
    terms, a save folder gone missing or a cancel stop the run: the chapters after it are
    "not_attempted", and a browser check's row carries `handoff`. A chapter the site itself
    failed to give carries `error_kind` (health.error_kind).
    `owner_user_id` is who the series is saved for (None: the PC owner);
    they get to read it once one of their chapters is saved or found saved."""
    root = _save_into(root)
    progress = progress or (lambda fraction, message: None)
    ladder.check_terms(name, adapter.capabilities())
    series_title, language = series_id, ""
    if adapter.supports("get_series"):
        info = adapter.get_series(series_id)
        series_title, language = info.title or series_id, info.language or ""
    listed = chapter_order.reading_order(adapter, adapter.get_chapters(series_id))
    numbers, by_id = {}, {}
    for i, ch in enumerate(listed, start=1):
        numbers.setdefault(str(ch.chapter_id), i)
        by_id.setdefault(str(ch.chapter_id), ch)
    asked = chapter_check.owed_in_list(adapter, name, series_id, chapter_ids, by_id.values())
    wanted = [ch for ch in by_id.values() if str(ch.chapter_id) in asked]
    saved_chapters = _SavedChapters(by_id.values())
    label = adapter.display_name or name
    folder_names = moved_folder(root, name, series_id, owner_user_id)
    rows, total = [], len(wanted)
    stopped = cancelled = recorded = False

    def mark_saved(path):
        nonlocal recorded
        if not recorded:
            folder = os.path.dirname(path)
            record_saved_by(os.path.basename(os.path.dirname(folder)), os.path.basename(folder),
                            owner_user_id)
            recorded = True

    for i, ch in enumerate(wanted, start=1):
        number = numbers[str(ch.chapter_id)]
        try:
            path = chapter_path(root, label, series_title, series_id, number,
                                ch.title or ch.chapter_id, folder_names)
            if saved := saved_chapters.find(ch, path):
                rows.append(_row(ch, "skipped"))
                mark_saved(saved)
                continue
            ladder.check_terms(name, adapter.capabilities())
            progress((i - 1) / total, f"Chapter {i} / {total} -- loading pages")
            images = _download_pages(adapter, ch, lambda j, n: progress(
                ((i - 1) + j / n) / total, f"Chapter {i} / {total} -- page {j} / {n}"))
            images = _without_site_stamp(images, language, remove_watermark, name)
            _save_into(root)
            write_cbz(path, images, series_title, ch.title or ch.chapter_id, number, language,
                      note=f"{label} series {series_id}")
            rows.append(_row(ch, "saved", pages=len(images)))
            mark_saved(path)
        except ChallengeDetected as e:
            rows.append(_row(ch, "failed", error=scrub(str(e)), error_kind=health.error_kind(e),
                             handoff={"reason": e.reason.value, "handoff": True,
                                      "open_url": safe_url(e.url),
                                      "chapter_id": str(ch.chapter_id)}))
            stopped = True
            break
        except TermsProhibited as e:
            rows.append(_row(ch, "failed", error=scrub(str(e)), error_kind=health.error_kind(e)))
            stopped = True
            break
        except Cancelled:
            stopped = cancelled = True
            break
        except ConflictError as e:
            rows.append(_row(ch, "failed", error=e.message))
            stopped = True
            break
        except SourceError as e:
            rows.append(_row(ch, "failed", error=scrub(str(e)) or "Save failed.",
                             error_kind=health.error_kind(e, adapter.allow_browser)))
        except OSError as e:
            # str(e) carries the full file path; only the OS reason is safe to show.
            rows.append(_row(ch, "failed", error=scrub(e.strerror or "") or "Save failed."))
    done = {r["chapter_id"] for r in rows}
    if stopped:
        rows += [_row(ch, "not_attempted", error=_NOT_ATTEMPTED) for ch in wanted
                 if str(ch.chapter_id) not in done]
    for r in rows:
        r["chapter_id"] = asked.get(r["chapter_id"], r["chapter_id"])
    found = set(asked.values())
    # A list that had to leave chapters out (chapter_notice) can't tell that one is gone from the
    # site: settled as "not_found", an owed chapter would never be tried again.
    short = scrub(getattr(adapter, "chapter_notice", "") or "")
    rows += [{"chapter_id": c, "title": "", "outcome": "not_attempted", "error": short} if short
             else {"chapter_id": c, "title": "", "outcome": "not_found"}
             for c in chapter_ids if str(c) not in found]
    return rows, cancelled


def settle_owed(name: str, series_id: str, owner_user_id, rows, asked_for: bool = False) -> None:
    """Tells a tracked series' auto-save what became of these chapters. Best effort: a chapter it
    still owes by mistake is found saved the next time it is tried."""
    try:
        store.settle_saves(name, series_id, owner_user_id,
                           [r["chapter_id"] for r in rows if r["outcome"] in ("saved", "skipped", "not_found")],
                           [(r["chapter_id"], r["error"], r["error_kind"]) for r in rows if r.get("error_kind")],
                           asked_for)
    except Exception:
        log.warning("Could not record what a CBZ save came to", exc_info=True)


def _chapter_save_job(job_id: str, name: str, series_id: str, chapter_ids: list,
                      owner_user_id=None, root: str | None = None, local: bool = True,
                      remove_watermark: bool | None = None):
    cancel_check = lambda: background_jobs.is_cancel_requested(job_id)  # noqa: E731
    adapter = registry.get_adapter(name, cancel_check=cancel_check)
    adapter.allow_browser = local
    background_jobs.update_progress(job_id, 0.01, "Loading the chapter list...")

    def progress(fraction, message):
        background_jobs.update_progress(job_id, max(0.01, min(fraction, 0.999)), message)

    try:
        rows, cancelled = save_series_chapters(adapter, name, series_id, chapter_ids, root,
                                               progress, owner_user_id=owner_user_id,
                                               remove_watermark=remove_watermark)
    except Cancelled:
        background_jobs.set_result(job_id, _save_result(
            [{"chapter_id": c, "title": "", "outcome": "not_attempted", "error": _NOT_ATTEMPTED}
             for c in chapter_ids], True, None))
        return
    except Exception as e:
        err = error_view(e, name)
        background_jobs.set_result(job_id, {"kind": "chapter_save", "error": err})
        raise JobFailed(err["message"]) from None
    settle_owed(name, series_id, owner_user_id, rows, asked_for=True)
    for r in rows:
        r.pop("error_kind", None)
    handoff = next((r.pop("handoff") for r in rows if "handoff" in r), None)
    background_jobs.set_result(job_id, _save_result(rows, cancelled, handoff))


def start_chapter_save(name, series_id, chapter_ids, principal=None, local: bool = True,
                       remove_watermark: bool | None = None) -> dict:
    """Starts `sources_save`, saving for `principal` (the reader shows a
    member only what they saved); `local` False (not from this PC) means
    the adapter may not open a browser. 404 unknown source; 400 source off or not
    a comic source; 422 bad ids; 409 while another save runs or the save folder is missing."""
    name = str(name or "")
    cls = enabled_source(name)
    series_id = clean_series_id(series_id)
    ids = parse_chapter_ids(chapter_ids)
    adapter = cls()
    if not adapter.supports("get_pages") or not adapter.supports("get_chapters"):
        raise UnsupportedOperationError("Only comic sources can save chapters as CBZ files.",
                                        details={"reason": "NOT_SUPPORTED"})
    _save_into()
    return start_job(SAVE_JOB_ID, _chapter_save_job, SAVE_JOB_ID, name, series_id, ids,
                     (principal or {}).get("user_id"), None, bool(local), remove_watermark,
                  description=f"Save {len(ids)} chapter(s) from {name} as CBZ")
