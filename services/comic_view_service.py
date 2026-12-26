"""
services/comic_view_service.py -- read-only comic viewer data for one
drama's page images (Migration comic viewer slice; the read subset of
Scanlate S1): the page list, one page's image file, one page's text
regions, and the page-based resume point.

Security:
- A client never supplies a path. A page is looked up by id inside
  `db.list_pages(drama_id)`, so another drama's page id is a 404.
- The stored filename is joined to the drama folder and must resolve
  (realpath) to exactly the same path: no `..` escape, no symlink at any
  level below the drama folder. The file itself must be a regular file,
  png/jpg/jpeg by extension, at most MAX_IMAGE_BYTES, and start with a
  PNG or JPEG signature; the content type comes from those bytes.
- The image is never decoded (no PIL), and width/height come from the DB.
- Every image refusal is the same generic NotFoundError with no path.
Returns plain dicts; no FastAPI import.
"""
import json
import os
import stat

from comic import comic_chapters
import db
from lib import storage_errors
from services import ownership_service
from lib.errors import InvalidInputError, NotFoundError

MAX_IMAGE_BYTES = 50 * 1024 * 1024
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg")
VARIANTS = ("original", "rendered")
_VARIANT_FIELD = {"original": "filename", "rendered": "rendered_filename"}
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PAGED_MEDIA_TYPES = ("manga",)
_IMAGE_MISSING = "Page image not found."


def _find_page(drama_id: int, page_id: int, message: str = "No such page in this title."):
    """(ordinal, page row, page count). The page must belong to this drama."""
    pages = db.list_pages(drama_id)
    for i, page in enumerate(pages):
        if page["id"] == page_id:
            return i + 1, page, len(pages)
    raise NotFoundError(message)


def _visible(bubble: dict) -> bool:
    """Same rule as scanlate.region_excluded_from_auto, plus skipped
    bubbles (false positives). Copied to avoid importing scanlate's
    image stack here -- keep in sync by hand."""
    if bubble.get("skip"):
        return False
    return not (bubble.get("kind") == "sfx" and not bubble.get("include_sfx"))


def _left_text(bubble: dict) -> bool:
    """Text the page keeps as drawn that a reader may want explained. Latin letters are left out: on
    these pages they are a site's stamp, or already readable."""
    text = (bubble.get("source_text") or "").strip()
    return not _visible(bubble) and bool(text) and not text.isascii()


def safe_file(drama_id: int, name):
    """(real path, os.stat_result) for a stored page file, or None."""
    if not name or not isinstance(name, str) or "\x00" in name:
        return None
    if os.path.splitext(name)[1].lower() not in IMAGE_EXTENSIONS:
        return None
    base = os.path.realpath(db.drama_dir(drama_id))
    if os.path.isabs(name):
        return None
    joined = os.path.normpath(os.path.join(base, name))
    real = os.path.realpath(joined)
    try:
        inside = os.path.commonpath([base, real]) == base
    except ValueError:   # different Windows drives, or mixed absolute/relative
        inside = False
    # real != joined means a symlink somewhere below the drama folder.
    if not inside or real == base or real != joined:
        return None
    try:
        st = os.lstat(real)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    if st.st_size <= 0 or st.st_size > MAX_IMAGE_BYTES:
        return None
    return real, st


def _sniff(path: str):
    """Content type from the file's first bytes, or None."""
    try:
        with open(path, "rb") as f:
            head = f.read(len(_PNG_MAGIC))
    except OSError as e:
        # A refused or locked page is not a missing one: let it get its error.
        if storage_errors.classify(e) is not None:
            raise
        return None
    if head.startswith(_PNG_MAGIC):
        return "image/png"
    if head.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    return None


# Same kinds as scanlate.BALLOON_KINDS, copied for the same reason as _visible.
_BALLOON_KINDS = ("bubble", "thought", "narration")
_COVER_GUESS_PAGES = 3
_COVER_GUESS_MIN_CHAPTER = 2


def _cover_guess_ids(rows, groups, bubbles_by_page, hidden, covers) -> set:
    """Pages a chapter's opening looks like a cover for. The leading run (at most three) of pages
    whose detected text is at most two regions and none a spoken balloon; the run never takes the
    whole chapter. A first page with no region at all is guessed alone, and only once another page of
    the chapter has regions, since a plain picture cannot be told from a page nothing was read on.
    Only a hint: nothing is marked until the person confirms."""
    by_name = {r.get("filename"): r for r in rows}
    guessed = set()
    for g in groups:
        names = g["filenames"]
        if len(names) < _COVER_GUESS_MIN_CHAPTER:
            continue
        read = any(bubbles_by_page.get((by_name.get(n) or {}).get("id")) for n in names)
        for at, name in enumerate(names[:min(_COVER_GUESS_PAGES, len(names) - 1)]):
            page = by_name.get(name)
            found = bubbles_by_page.get(page["id"], []) if page else []
            if (not page or name in hidden or name in covers or len(found) > 2 or (not found and not read)
                    or any((b.get("kind") or "bubble") in _BALLOON_KINDS and (b.get("source_text") or "").strip()
                           for b in found)):
                break
            guessed.add(page["id"])
            if at == 0 and not found:
                break
    return guessed


def list_pages(drama_id: int, user_id: int = 0) -> dict:
    """C1: the page list. No filenames or paths; `image_version` is the
    newest file mtime (ms) and busts caches when typeset output is
    overwritten in place. The chapters carry `user_id`'s read marks (0: the PC itself)."""
    drama = ownership_service.require_drama(drama_id)
    visible_counts = {}
    left_text = set()
    bubbles_by_page = {}
    for b in db.list_bubbles_for_drama(drama_id):
        bubbles_by_page.setdefault(b["page_id"], []).append(b)
        if _visible(b):
            visible_counts[b["page_id"]] = visible_counts.get(b["page_id"], 0) + 1
        elif _left_text(b):
            left_text.add(b["page_id"])
    pages = []
    rows = db.list_pages(drama_id)
    manifest = comic_chapters.load(drama_id)
    groups = comic_chapters.group_pages(rows, manifest)
    owner = {name: (g["id"], g["first_page"]) for g in groups for name in g["filenames"]}
    hidden = set(manifest["hidden"])
    covers = set(manifest["covers"])
    guessed = _cover_guess_ids(rows, groups, bubbles_by_page, hidden, covers)
    for i, page in enumerate(rows):
        gid, first = owner.get(page.get("filename"), (None, 1))
        original = safe_file(drama_id, page.get("filename"))
        rendered = safe_file(drama_id, page.get("rendered_filename"))
        mtimes = [int(f[1].st_mtime * 1000) for f in (original, rendered) if f]
        pages.append({
            "id": page["id"], "ordinal": i + 1,
            "width": int(page.get("width") or 0), "height": int(page.get("height") or 0),
            "has_rendered": rendered is not None,
            "has_regions": visible_counts.get(page["id"], 0) > 0,
            "has_left_text": page["id"] in left_text,
            "image_version": max(mtimes) if mtimes else 0,
            "chapter_id": gid, "chapter_page": i + 2 - first if gid else i + 1,
            "hidden": page.get("filename") in hidden,
            "cover": page.get("filename") in covers,
            "cover_guess": page["id"] in guessed,
            "checked": bool(page.get("checked")),
        })
    media_type = drama.get("media_type") or "other"
    marks = db.get_chapter_marks(drama_id, user_id)
    for g in groups:
        g.update(marks.get(g["id"], {"read": False, "bookmarked": False}))
    return {"drama_id": drama_id, "media_type": media_type,
            "reading_mode_default": "paged" if media_type in _PAGED_MEDIA_TYPES else "vertical",
            "page_count": len(pages), "pages": pages,
            "hidden_count": sum(1 for p in pages if p["hidden"]),
            "source_language": drama.get("source_language") or "",
            "chapters": [{k: v for k, v in g.items() if k not in ("filenames", "chapter_id")}
                         for g in groups]}


def resolve_page_image(drama_id: int, page_id: int, variant: str = "original") -> dict:
    """C2: {path, content_type, ordinal, stat} for the router's
    FileResponse, or a generic NotFoundError. The path never reaches a
    response body."""
    if variant not in VARIANTS:
        raise InvalidInputError("variant must be 'original' or 'rendered'.")
    if db.get_drama(drama_id) is None:
        raise NotFoundError(_IMAGE_MISSING)
    ordinal, page, _count = _find_page(drama_id, page_id, _IMAGE_MISSING)
    found = safe_file(drama_id, page.get(_VARIANT_FIELD[variant]))
    if found is None:
        raise NotFoundError(_IMAGE_MISSING)
    path, st = found
    ctype = _sniff(path)
    if ctype is None:
        raise NotFoundError(_IMAGE_MISSING)
    return {"path": path, "content_type": ctype, "ordinal": ordinal, "stat": st}


def get_page_regions(drama_id: int, page_id: int) -> dict:
    """C3: the page's visible text regions in reading order. Keyed by
    reading-order idx, not bubble id (ids change on every save)."""
    ownership_service.require_drama(drama_id)
    _ordinal, page, _count = _find_page(drama_id, page_id)
    bubbles = db.load_bubbles(page["id"])
    return {"page_id": page["id"], "width": int(page.get("width") or 0),
            "height": int(page.get("height") or 0),
            "regions": [_region_view(b) for b in bubbles if _visible(b)],
            "left_as_drawn": [_region_view(b) for b in bubbles if _left_text(b)]}


def _region_view(b: dict) -> dict:
    return {"idx": int(b.get("idx") or 0),
            "x": int(b.get("x") or 0), "y": int(b.get("y") or 0),
            "w": int(b.get("w") or 0), "h": int(b.get("h") or 0),
            "translated_text": b.get("translated_text") or "",
            "source_text": b.get("source_text") or "",
            "kind": b.get("kind") or "bubble"}


_PREF_CHOICES = {"mode": ("vertical", "paged"), "fit": ("width", "height", "original")}
_PREF_FLAGS = ("rtl", "typeset", "text")
# Added after prefs were already stored, so a row without them is still valid and gets the default.
_PREF_NEWER_CHOICES = {"spread": ("auto", "single", "double")}
_PREF_NEWER_FLAGS = {"coverAlone": True}
_PREF_NEWER_DEFAULTS = {"spread": "auto", **_PREF_NEWER_FLAGS}


def _clean_view_prefs(raw) -> dict | None:
    """Only the known keys with allowed values; anything else means "no saved prefs",
    so a stale or hand-edited row can never reach the viewer as a half-valid object."""
    if not isinstance(raw, dict):
        return None
    out = {k: raw.get(k) for k in (*_PREF_CHOICES, *_PREF_FLAGS)}
    if any(out[k] not in allowed for k, allowed in _PREF_CHOICES.items()):
        return None
    if any(not isinstance(out[k], bool) for k in _PREF_FLAGS):
        return None
    for k, default in _PREF_NEWER_DEFAULTS.items():
        out[k] = raw.get(k, default)
    if any(out[k] not in allowed for k, allowed in _PREF_NEWER_CHOICES.items()):
        return None
    if any(not isinstance(out[k], bool) for k in _PREF_NEWER_FLAGS):
        return None
    return out


def _stored_view_prefs(drama_id: int, user_id: int = 0) -> dict | None:
    try:
        return _clean_view_prefs(json.loads(db.get_view_prefs(drama_id, user_id=user_id) or "null"))
    except ValueError:
        return None


def _progress_view(drama_id: int, user_id: int = 0) -> dict:
    row = db.get_progress(drama_id, user_id=user_id) or {}
    return {"last_page": int(row.get("last_page") or 1),
            "percent_complete": float(row.get("percent_complete") or 0.0)}


def get_progress(drama_id: int, user_id: int = 0) -> dict:
    """C4: the page resume point of this account (0: the PC itself)."""
    ownership_service.require_drama(drama_id)
    return _progress_view(drama_id, user_id)


def save_progress(drama_id: int, page: int, user_id: int = 0, at_ms: int | None = None) -> dict:
    """C5: writes only last_page and percent_complete (never
    last_line_idx or the audio position). Answers with the stored place, which is
    a newer one when this save was too old."""
    ownership_service.require_drama(drama_id)
    count = len(db.list_pages(drama_id))
    if not isinstance(page, int) or page < 1 or page > count:
        raise InvalidInputError("page is past the last page." if count else
                                "This title has no pages.")
    db.save_progress(drama_id, last_page=page,
                     percent_complete=round(page / count * 100, 2), user_id=user_id, at_ms=at_ms)
    return _progress_view(drama_id, user_id)


def get_view_prefs(drama_id: int, user_id: int = 0) -> dict:
    ownership_service.require_drama(drama_id)
    return {"view_prefs": _stored_view_prefs(drama_id, user_id)}


def save_view_prefs(drama_id: int, prefs: dict, user_id: int = 0) -> dict:
    """Stores how this title is shown (mode, direction, fit, typeset, text), so the
    choice follows the reader to another device. Kept per account, like the
    resume page."""
    ownership_service.require_drama(drama_id)
    clean = _clean_view_prefs(prefs)
    if clean is None:
        raise InvalidInputError("Those reader settings are not valid.")
    db.save_view_prefs(drama_id, json.dumps(clean), user_id=user_id)
    return clean
