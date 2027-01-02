"""
services/comic_chapter_edit_service.py -- putting a comic title's chapters in a different order
and deleting single chapters. No FastAPI import.

Reading order is the pages' idx, so reordering rewrites idx only; page files, labels, marks and
typeset pictures are untouched. Deleting removes the chapter's pages and their regions, every
account's read and bookmark marks on it, and its chapter label; the page pictures are moved (not
erased) into a snapshot folder beside the database copy that title_restructure_service also keeps,
so the chapter can be put back by hand. Source import records stay, so update checks don't bring
a deleted chapter back on their own; importing its link by hand adds it again.
Deleted-chapter copies live in backups/deleted-chapters and are never pruned, so a chapter can
be put back at any time; the owner clears the folder when the space is wanted.

Both refuse while a job runs on the title, and hold the same title lock and page locks a
chapter move does, so an import or a move can't interleave.
"""
import logging
import os
import shutil
import time

from comic import comic_chapters
import db
from lib.errors import ConflictError, InvalidInputError, NotFoundError
from services import drama_service, ownership_service, title_restructure_service as restructure
from services import scanlate_pages_service as pages_svc
from sources import chapter_manifest, pipeline

log = logging.getLogger(__name__)

MAX_CHAPTERS = 5000
_LEFTOVER_PICTURES = ("Some of the deleted pages' picture files could not be moved out of the "
                      "title (a file may be in use). The pages are gone from the title; the "
                      "leftovers are spare files.")
_LABELS_KEPT = ("The chapter's name could not be removed from the chapter data, so its picture "
                "files were left in the title (their names must not be reused).")
SNAPSHOT_SUBDIR = ("backups", "deleted-chapters")


def _root() -> str:
    return os.path.join(db.LIBRARY_DIR, *SNAPSHOT_SUBDIR)


def _shifting_marks(groups) -> list:
    """Group ids are numbered by position within a chapter that was cut into runs ('key', 'key~2'),
    so a reorder or delete can hand one run's id to another; marks on those ids would then attach to
    the wrong run, and are cleared instead."""
    multi = {g["id"].split("~")[0] for g in groups if "~" in g["id"]}
    return [g["id"] for g in groups if g["id"].split("~")[0] in multi]


def _prepare(drama_id, principal) -> dict:
    drama = restructure._require(drama_id, principal)
    if restructure._media(drama) != "comic":
        raise InvalidInputError("Only comic titles can be edited here.")
    if drama_service.job_running_for_drama(drama_id, exclude_job_id=restructure._hold_id(drama_id)):
        raise ConflictError("A job is running on this title. Wait for it to finish or cancel it "
                            "first.")
    pages_svc.refuse_while_replaced(drama_id)
    return drama


def _groups(drama_id: int):
    manifest, readable = comic_chapters.load_checked(drama_id)
    if not readable:
        raise ConflictError("The chapter data of this title could not be read, so nothing was "
                            "changed.")
    pages = db.list_pages(drama_id)
    return pages, comic_chapters.group_pages(pages, manifest)


def _ids(value) -> list:
    if (not isinstance(value, (list, tuple)) or not value or len(value) > MAX_CHAPTERS
            or not all(isinstance(c, str) for c in value)):
        raise InvalidInputError("Send the chapter ids as a list of text.")
    if len(set(value)) != len(value):
        raise InvalidInputError("A chapter is listed twice.")
    return list(value)


def reorder(drama_id, order, principal=None) -> dict:
    """`order`: every chapter id of the title, in the order wanted."""
    order = _ids(order)
    _prepare(drama_id, principal)
    with restructure._job_holds(drama_id), restructure._page_locks(drama_id):
        pages, groups = _groups(drama_id)
        if sorted(order) != sorted(g["id"] for g in groups):
            raise ConflictError("The chapters changed since this list was loaded. Reload and try "
                                "again.")
        by_id = {g["id"]: g for g in groups}
        page_of = {p["filename"]: p["id"] for p in pages}
        new_order = [page_of[f] for cid in order for f in by_id[cid]["filenames"]]
        current = [p["id"] for p in pages]
        if new_order != current and not db.reorder_pages(drama_id, current, new_order,
                                                         _shifting_marks(groups)):
            raise ConflictError("The pages changed while they were being reordered. Nothing "
                                "was changed; reload and try again.")
    return {"chapters": len(order), "changed": new_order != current}


def _snapshot(drama_id: int) -> str:
    root = _root()
    os.makedirs(root, exist_ok=True)
    now_ns = time.time_ns()
    name = (f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime(now_ns // 10**9))}-"
            f"{now_ns % 10**9:09d}-delete-{drama_id}")
    folder = os.path.join(root, name)
    os.makedirs(folder)
    db.snapshot_database(os.path.join(folder, "library.db"))
    for filename in (comic_chapters.MANIFEST_NAME, comic_chapters.BACKUP_NAME):
        found = chapter_manifest.safe_file(drama_id, filename)
        if found is not None:
            os.makedirs(os.path.join(folder, str(drama_id)), exist_ok=True)
            shutil.copy2(found[0], os.path.join(folder, str(drama_id), filename))
    return name


def _shelve_pictures(drama_id: int, pages: list, snapshot: str) -> int:
    """Moves each page's picture (and typeset picture) into the snapshot; returns how many
    could not be moved."""
    stuck = 0
    folder = os.path.join(_root(), snapshot, str(drama_id))
    for page in pages:
        for name in (page["filename"], page.get("rendered_filename")):
            if not name:
                continue
            found = chapter_manifest.safe_file(drama_id, name)
            if found is None:
                continue
            dest = os.path.join(folder, name)
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(found[0], dest)
            except OSError:
                log.warning("Could not shelve a deleted page's picture of title %s", drama_id,
                            exc_info=True)
                stuck += 1
    return stuck


def delete(drama_id, chapter_ids, confirm=False, principal=None) -> dict:
    """Deletes whole chapters, as listed by `title_restructure_service.list_chapters`."""
    if confirm is not True:
        raise InvalidInputError("Deleting chapters needs confirm=true.")
    chapter_ids = _ids(chapter_ids)
    _prepare(drama_id, principal)
    with restructure._job_holds(drama_id), restructure._page_locks(drama_id):
        pages, groups = _groups(drama_id)
        by_id = {g["id"]: g for g in groups}
        if any(c not in by_id for c in chapter_ids):
            raise NotFoundError("A chapter you picked is no longer in this title. Reload and "
                                "try again.")
        gone = {f for c in chapter_ids for f in by_id[c]["filenames"]}
        doomed = [p for p in pages if p["filename"] in gone]
        snapshot = _snapshot(drama_id)
        if not db.delete_pages(drama_id, [p["id"] for p in doomed],
                           sorted(set(chapter_ids) | set(_shifting_marks(groups)))):
            shutil.rmtree(os.path.join(_root(), snapshot), ignore_errors=True)
            raise ConflictError("The pages changed while they were being deleted. Nothing was "
                                "deleted; reload and try again.")
        # After the commit: a failure below leaves spare files or a stale label, never a
        # page row without its picture.
        warnings = []
        try:
            comic_chapters.forget_pages(drama_id, list(gone))
        except OSError:
            log.warning("Could not drop deleted chapters' labels of title %s", drama_id,
                        exc_info=True)
            warnings.append(_LABELS_KEPT)
        else:
            if _shelve_pictures(drama_id, doomed, snapshot):
                warnings.append(_LEFTOVER_PICTURES)
    return {"deleted_chapters": len(chapter_ids), "deleted_pages": len(doomed),
            "snapshot": snapshot, "warnings": warnings}
