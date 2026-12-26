"""
services/previous_library_service.py -- the copies of the library kept beside
the library folder: the previous library a restore left
(<library>.pre_restore_*: titles and files the backup did not have, and
anything it could not carry across), a restore's unfinished staging folder
(.restore_staging_*), and the copy kept before a Reset library
(<library>.pre_reset_*). Disk usage lists them as one entry and deletes them
together after a typed confirm, but not while a title still needs a file that
is only in one of them.

Routes: api/routers/disk_usage_routes.py. Every response is sizes and counts,
never a path.
"""

import os
import re
import shutil
import sqlite3
import time

from jobs import job_launch
import db
from services import disk_usage_measure as measure
from services import disk_usage_trash_service as trash_svc
from services import library_copy_media
from lib.errors import ConflictError, InvalidInputError, ServiceError

LABEL = "Previous library kept after a restore or reset"
DELETE_WORD = "DELETE"
PRE_RESET_MARKER = ".pre_reset_"
STAGING_PREFIX = ".restore_staging_"
# What a reset copy holds beside its media that says nothing on its own (only_in reads the titles from it).
_RESET_COPY_DATABASES = ("library.db", "library.db-wal", "library.db-shm", "library.db-journal")
# The restore's random suffix; before 0.3.4 it was tempfile.mkdtemp's, which adds "_".
_STAGING_RE = re.compile(re.escape(STAGING_PREFIX) + r"[a-z0-9_]+", re.ASCII)
# A restore writes into its staging folder throughout; one quiet this long died.
STAGING_STALE_SECONDS = 6 * 3600
BUSY = "A job, restore or other library task is running. Wait for it to finish, then try again."
NO_LIBRARY = ("The library is missing or fails a check, so the previous library may be the "
              "only good copy. Restart Baihe; if that doesn't bring the library back, close it "
              "and rename that folder to the library folder's name.")
CHANGED = "The previous library changed since you looked. Check again."
NEEDED = ("Nothing was deleted: only the previous library still has files of {users}. To bring them back, make a "
          "Database only backup now and restore it. If you don't need them, delete them from your library first.")
RESET_COPY_FAILED = ("A copy of the library could not be kept before the reset (the disk may be "
                     "full, or a file is in use); nothing was reset.")


def _parent_and_base():
    parent, base = os.path.split(os.path.abspath(db.LIBRARY_DIR))
    return parent, base


def is_previous_library_name(name: str) -> bool:
    _parent, base = _parent_and_base()
    return (db.is_kept_copy_name(base, name, db.PRE_RESTORE_MARKER)
            or db.is_kept_copy_name(base, name, PRE_RESET_MARKER) or _is_staging(name))


def _is_staging(name: str) -> bool:
    return _STAGING_RE.fullmatch(os.path.normcase(name)) is not None


def copies(library_dir: str) -> list:
    """The paths of the libraries a restore or reset set aside beside `library_dir`, newest first."""
    parent, base = os.path.split(os.path.abspath(library_dir))
    found = []
    for marker in (db.PRE_RESTORE_MARKER, PRE_RESET_MARKER):
        for name in os.listdir(parent):
            path = os.path.join(parent, name)
            if db.is_kept_copy_name(base, name, marker) and os.path.isdir(path) and not os.path.islink(path):
                stamp = int(name[len(base + marker):])
                # A restore stamps its copy in seconds, a reset in milliseconds.
                found.append((stamp if marker == db.PRE_RESTORE_MARKER else stamp / 1000, path))
    return [path for _stamp, path in sorted(found, reverse=True)]


def _folders() -> list:
    """(name, path) of each kept copy: ordinary folders only, never a link."""
    parent, _base = _parent_and_base()
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(parent, name)
        if is_previous_library_name(name) and os.path.isdir(path) and not os.path.islink(path):
            out.append((name, path))
    return out


def _title_count(db_path: str):
    """Titles in a library database, read-only; None when it can't be read."""
    from services.library_restore_sql import _ro_uri
    if not os.path.isfile(db_path) or os.path.islink(db_path):
        return None
    try:
        conn = sqlite3.connect(_ro_uri(db_path), uri=True)
        try:
            return conn.execute("SELECT COUNT(*) FROM dramas").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _library_checks_out() -> bool:
    """The live library.db is there and passes quick_check, and is not an
    empty library standing where a restore set a library with titles aside.
    A restore whose put-back failed leaves a failed one in place; a start
    during a restore can create a fresh, empty one (the real library then
    sits in .pre_restore_*, and deleting it would lose it). An empty library
    beside only a reset copy is the normal state after a reset."""
    from services import library_restore_service
    if not os.path.isfile(db.DB_PATH) or os.path.islink(db.DB_PATH):
        return False    # checked first: the check below would create an empty one
    try:
        library_restore_service._require_quick_check(db.DB_PATH, NO_LIBRARY)
    except ValueError:
        return False
    if _title_count(db.DB_PATH):
        return True
    _parent, base = _parent_and_base()
    for name, path in _folders():
        if db.is_kept_copy_name(base, name, db.PRE_RESTORE_MARKER):
            if _title_count(os.path.join(path, "library.db")) != 0:
                return False    # titles there, or unreadable: assume they matter
    return True


def _stale(name: str, path: str) -> bool:
    """A staging folder nothing has written to for STAGING_STALE_SECONDS: no
    restore is still preparing it (one in another process holds no lock
    while it extracts). Every other kept copy always counts."""
    if not _is_staging(name):
        return True
    newest = 0.0
    for root, dirs, files in os.walk(path):
        for entry in (root, *(os.path.join(root, n) for n in dirs + files)):
            try:
                newest = max(newest, os.lstat(entry).st_mtime)
            except OSError:
                return False
    return time.time() - newest > STAGING_STALE_SECONDS


def summary() -> dict:
    """{present, size_bytes, file_count, folder_count, partial, label}."""
    size = files = 0
    budget = measure._Budget()
    folders = _folders()
    for name, path in folders:
        m = measure._measure(path, (name,), budget)
        size += m.size
        files += m.files
    return {"present": bool(folders), "label": LABEL, "size_bytes": size, "file_count": files,
            "folder_count": len(folders), "partial": bool(budget.hit)}


def _refuse_if_needed() -> None:
    """ConflictError while a live title names a file that only a kept copy has: a restore cut short, or one whose
    media Baihe could not match, leaves the media there and nowhere else."""
    titles, clips = library_copy_media.still_needed(db.LIBRARY_DIR, copies(db.LIBRARY_DIR))
    users = []
    if titles:
        row = db.get_drama(int(titles[0])) or {}
        users.append(library_copy_media.in_words(
            [row.get("title_en") or row.get("title_zh") or "Untitled", *titles[1:]]))
    if clips:
        users.append(f"{clips} saved voice or test clip{'' if clips == 1 else 's'}")
    if users:
        raise ConflictError(NEEDED.format(users=" and ".join(users)))


def delete(confirm_text=None, expected_size_bytes=None) -> dict:
    """PERMANENT DELETE of every kept copy, except a staging folder another
    process's restore may still be writing (_stale). Needs the typed word and
    the size the owner saw; refused while anything holds the library, while a
    restore may be between its renames, while the live library is missing,
    damaged or an empty one standing in for a set-aside library
    (_library_checks_out), and while a title needs a file only a copy has
    (_refuse_if_needed)."""
    if confirm_text != DELETE_WORD:
        raise InvalidInputError(f'Type {DELETE_WORD} to delete the previous library.')
    if not job_launch.acquire_exclusive("Previous library delete"):
        raise ConflictError(BUSY)
    try:
        holder = db.hold_restore_lock(db.LIBRARY_DIR)
        if holder is None:
            raise ConflictError(BUSY)
        try:
            if not _library_checks_out():
                raise ConflictError(NO_LIBRARY)
            _refuse_if_needed()
            seen = summary()
            if expected_size_bytes is not None and seen["size_bytes"] != expected_size_bytes:
                raise ConflictError(CHANGED)
            removed = freed = 0
            budget = measure._Budget()
            for name, path in _folders():
                if not _stale(name, path):
                    continue
                size = measure._measure(path, (name,), budget).size
                try:
                    trash_svc._remove_tree(path)
                except OSError:
                    raise ConflictError("Part of the previous library could not be deleted "
                                        "(something may be in use). What is left is still "
                                        "there.") from None
                removed += 1
                freed += size
        finally:
            db.release_restore_lock(holder)
    finally:
        job_launch.release_exclusive()
    return {"deleted": removed, "freed_bytes": freed}


def snapshot_before_reset() -> str:
    """Call under the library's exclusive hold: makes <library>.pre_reset_<time>
    holding a consistent snapshot of the database. Only that: the titles' media
    stay where they are until move_media_before_reset, so a caller that still
    has something to lock can refuse with nothing displaced. Returns the folder.
    Raises ServiceError, leaving nothing behind, when the copy can't be made."""
    parent, base = _parent_and_base()
    dest = os.path.join(parent, f"{base}{PRE_RESET_MARKER}{int(time.time() * 1000)}")
    try:
        os.mkdir(dest)
        if os.path.isfile(db.DB_PATH):
            db.snapshot_database(os.path.join(dest, "library.db"))
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise ServiceError(RESET_COPY_FAILED) from None
    return dest


def move_media_before_reset(dest: str) -> None:
    """Moves the titles' media into `dest`, right before db.reset_library. Same
    volume (a sibling folder): one rename, nothing copied. On failure `dest` is
    removed and ServiceError raised, with the media where it was."""
    try:
        if os.path.isdir(db.DRAMAS_DIR):
            os.rename(db.DRAMAS_DIR, os.path.join(dest, "dramas"))
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise ServiceError(RESET_COPY_FAILED) from None


def discard_snapshot(dest: str) -> None:
    """Drops a snapshot made by snapshot_before_reset whose media was never moved."""
    shutil.rmtree(dest, ignore_errors=True)


def _reset_copy_adds_nothing(older: str, newer: str) -> bool:
    """Whether every title and file of the reset copy `older` is in `newer`.
    Each reset moves the media into its copy, so an older copy is often the
    only place a library's files are."""
    try:
        titles, files = library_copy_media.only_in(older, newer, _RESET_COPY_DATABASES, {}, library_is_live=False)
    except Exception:
        return False
    return titles == 0 and files == 0


def after_reset(dest: str, ok: bool) -> None:
    """ok: the reset went through, so older reset copies go, but only those
    with no title or file the new copy lacks (_reset_copy_adds_nothing): a
    second Reset must not delete the only copy of the first one's library.
    Otherwise, while the live database still holds every title the
    copy does (the reset failed before deleting it), the media goes back and
    this copy is dropped; if it was already deleted or emptied, the copy is
    the only whole one and stays as it is."""
    _parent, base = _parent_and_base()
    if not ok:
        live, kept = _title_count(db.DB_PATH), _title_count(os.path.join(dest, "library.db"))
        if live is None or (kept or 0) > live:
            return
        moved = os.path.join(dest, "dramas")
        # A request during the reset can recreate an empty dramas/ (a new title's
        # folder, an upload); the media must still go back over it.
        if os.path.isdir(db.DRAMAS_DIR) and not os.path.islink(db.DRAMAS_DIR) \
                and not os.listdir(db.DRAMAS_DIR) and os.path.isdir(moved):
            os.rmdir(db.DRAMAS_DIR)
        if os.path.isdir(moved) and not os.path.lexists(db.DRAMAS_DIR):
            os.rename(moved, db.DRAMAS_DIR)
        if not os.path.lexists(moved):
            shutil.rmtree(dest, ignore_errors=True)
        return
    for name, path in _folders():
        if db.is_kept_copy_name(base, name, PRE_RESET_MARKER) and path != dest \
                and _reset_copy_adds_nothing(path, dest):
            shutil.rmtree(path, ignore_errors=True)
