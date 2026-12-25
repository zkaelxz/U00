"""
services/comic_chapters_service.py -- marking comic pages "not part of the
story" (credit and promo pages) and resolving which pages a Translate or
Scanlate run covers. The data lives in comic_chapters' manifest; this module
only decides which pages a request means. No FastAPI import.

Hidden pages stay on disk and in the page list (flagged `hidden`), so older
clients still see every page and a hide is always reversible. Automatic runs
skip them.
"""
from comic import comic_chapters
import db
from services import ownership_service
from services import scanlate_pages_service as pages_svc
from lib.errors import ConflictError, InvalidInputError, NotFoundError


def _groups(drama_id: int):
    ownership_service.require_drama(drama_id)
    pages = db.list_pages(drama_id)
    return pages, comic_chapters.group_pages(pages, comic_chapters.load(drama_id))


def _chapter(groups, chapter_id: str | None) -> dict:
    for g in groups:
        if g["id"] == chapter_id:
            return g
    raise NotFoundError("No such chapter in this title.")


def set_visibility(drama_id: int, hidden: bool, page_ids=None, chapter_id=None, edge=None,
                   count: int = 1) -> dict:
    """Hides or restores pages. Either `page_ids` (each must belong to this
    drama) or `chapter_id` with `edge` "first"/"last" (that many pages from
    that end of the chapter) or "all"."""
    if (page_ids is None) == (chapter_id is None):
        raise InvalidInputError("Send page_ids, or chapter_id with edge.")
    pages, groups = _groups(drama_id)
    pages_svc.refuse_while_replaced(drama_id)
    if page_ids is not None:
        by_id = {p["id"]: p["filename"] for p in pages}
        if any(pid not in by_id for pid in page_ids):
            raise NotFoundError("No such page in this title.")
        names = [by_id[pid] for pid in page_ids]
    else:
        if edge not in ("first", "last", "all"):
            raise InvalidInputError("edge must be 'first', 'last' or 'all'.")
        files = _chapter(groups, chapter_id)["filenames"]
        names = files if edge == "all" else files[:count] if edge == "first" else files[-count:]
    try:
        comic_chapters.set_hidden(drama_id, names, hidden)
    except comic_chapters.ManifestUnreadable:
        raise ConflictError("The chapter data could not be updated, so no pages were changed.")
    now_hidden = set(comic_chapters.load(drama_id)["hidden"])
    live = {p["filename"] for p in pages}
    return {"changed": len(set(names)), "hidden_count": len(now_hidden & live)}


def set_covers(drama_id: int, page_ids, cover: bool) -> dict:
    """Marks or unmarks cover pages. A cover stays visible, and automatic runs leave it as drawn."""
    pages, _ = _groups(drama_id)
    pages_svc.refuse_while_replaced(drama_id)
    by_id = {p["id"]: p["filename"] for p in pages}
    if any(pid not in by_id for pid in page_ids):
        raise NotFoundError("No such page in this title.")
    names = [by_id[pid] for pid in page_ids]
    try:
        comic_chapters.set_covers(drama_id, names, cover)
    except comic_chapters.ManifestUnreadable:
        raise ConflictError("The chapter data could not be updated, so no pages were changed.")
    if cover:
        # A page translated before it was marked would otherwise keep showing its English, erase patches included.
        for pid in set(page_ids):
            db.update_page(pid, rendered_filename=None)
    live = {p["filename"] for p in pages}
    return {"changed": len(set(names)), "cover_count": len(set(comic_chapters.load(drama_id)["covers"]) & live)}


def start_chapter(drama_id: int, page_id: int, title: str = "") -> dict:
    """Starts a new chapter at `page_id`: that page and the rest of the chapter it is in.
    Titles imported before chapters were recorded have none, and this is how a reader
    cuts them up by hand. A page that already opens a named chapter is refused; one that
    opens the unnamed run may name it."""
    pages, groups = _groups(drama_id)
    pages_svc.refuse_while_replaced(drama_id)
    ordinal = next((i for i, p in enumerate(pages, start=1) if p["id"] == page_id), None)
    if ordinal is None:
        raise NotFoundError("No such page in this title.")
    group = next(g for g in groups if g["first_page"] <= ordinal < g["first_page"] + g["page_count"])
    at = ordinal - group["first_page"]
    if at == 0 and group["known"]:
        raise ConflictError("This page already starts a chapter.")
    try:
        comic_chapters.start_chapter(drama_id, group["filenames"][at:], title)
    except comic_chapters.ManifestUnreadable:
        raise ConflictError("The chapter data could not be updated, so nothing was changed.")
    return {"changed": group["page_count"] - at}


def set_marks(drama_id: int, chapter_ids, read=None, bookmarked=None, user_id: int = 0) -> dict:
    """Marks chapters read or unread, and bookmarks them, for one account (0: the PC
    itself). Every id must be a chapter of this title, so a stale page list can't leave
    marks nothing will ever show."""
    if read is None and bookmarked is None:
        raise InvalidInputError("Send read or bookmarked.")
    _, groups = _groups(drama_id)
    known = {g["id"] for g in groups}
    wanted = list(dict.fromkeys(chapter_ids))
    if any(c not in known for c in wanted):
        raise NotFoundError("No such chapter in this title.")
    db.set_chapter_marks(drama_id, wanted, read=read, bookmarked=bookmarked, user_id=user_id)
    marks = db.get_chapter_marks(drama_id, user_id)
    return {"chapters": [dict(id=g["id"], **marks.get(g["id"], {"read": False, "bookmarked": False}))
                         for g in groups]}


def run_page_ids(drama_id: int, chapter_id=None, with_covers: bool = False) -> list:
    """Ids of the pages an automatic run covers, in reading order: every
    visible page that is not a cover (unless `with_covers`: pages the person
    picked by hand), or only those of `chapter_id`."""
    pages, groups = _groups(drama_id)
    manifest = comic_chapters.load(drama_id)
    hidden = set(manifest["hidden"]) | (set() if with_covers else set(manifest["covers"]))
    wanted = None if chapter_id is None else set(_chapter(groups, chapter_id)["filenames"])
    return [p["id"] for p in pages
            if p["filename"] not in hidden and (wanted is None or p["filename"] in wanted)]
