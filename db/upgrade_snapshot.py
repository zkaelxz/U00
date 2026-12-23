"""The library.db and sources.db copies taken before init_db migrates a library to a new version."""

import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timezone

import db
from lib import sqlite_check

log = logging.getLogger(__name__)

SUBDIR = ("backups", "pre-upgrade")
KEEP = 3
# Left free after the copy, so the migration itself still has room to work.
SPARE_BYTES = 512 * 1024 * 1024
PARTIAL_SUFFIX = ".partial"
STALE_PARTIAL_SECONDS = 3600
BUSY_SECONDS = 10.0
# library.db last: its version stamp is what lets a restore cut short between
# the two files be tried again.
FILES = ("sources.db", "library.db")
_FOLDER_RE = re.compile(r"\d{8}T\d{6}\.\d{3}Z-from-[\w.+-]+-to-[\w.+-]+", re.ASCII)

# The folder this process took, for a restore when its own migration fails.
_taken: str | None = None


def folder() -> str:
    return os.path.join(db.LIBRARY_DIR, *SUBDIR)


def _names() -> list:
    """Finished copies, newest first."""
    try:
        names = os.listdir(folder())
    except OSError:
        return []
    return sorted((n for n in names if _FOLDER_RE.fullmatch(n)
                   and not os.path.islink(os.path.join(folder(), n))), reverse=True)


def _read_info(name: str) -> dict | None:
    try:
        with open(os.path.join(folder(), name, "info.json"), encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def _write_info(path: str, info: dict) -> None:
    target = os.path.join(path, "info.json")
    with open(target + ".tmp", "w", encoding="utf-8") as f:
        json.dump(info, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(target + ".tmp", target)


def _copy(source: str, dest: str) -> None:
    """SQLite's backup API: one transaction on `dest`, so a copy that is cut
    short leaves it as it was, and changes still in a -wal file are included."""
    if not os.path.isfile(source):   # connecting would create it, and copy an empty database
        raise FileNotFoundError(f"{os.path.basename(source)} is missing from the copy")
    deadline = time.monotonic() + BUSY_SECONDS

    def give_up(status, _remaining, _total):
        # backup() itself retries a locked file for ever.
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > deadline:
            raise sqlite3.OperationalError("database is locked")

    with contextlib.closing(sqlite3.connect(source)) as src, contextlib.closing(sqlite3.connect(dest)) as dst:
        src.backup(dst, progress=give_up)


def _size(path: str) -> int:
    total = 0
    for suffix in ("", "-wal"):
        with contextlib.suppress(OSError):
            total += os.path.getsize(path + suffix)
    return total


def _skip(reason: str) -> None:
    message = f"No copy of the library was made before this update: {reason}. The update goes ahead."
    print(f"NOTE: {message}", file=sys.stderr, flush=True)
    log.warning(message)


def take(old: str | None, new: str) -> bool:
    """Copies both databases aside before `old` is migrated to `new`. False,
    with a note, when there is no room or the copy can't be written: that must
    not lock anyone out of their library. A damaged library.db raises."""
    global _taken
    _taken = None
    sizes = sum(_size(os.path.join(db.LIBRARY_DIR, name)) for name in FILES)
    partial = None
    try:
        if shutil.disk_usage(db.LIBRARY_DIR).free < 2 * sizes + SPARE_BYTES:
            _skip("the disk is too full")
            return False
        os.makedirs(folder(), exist_ok=True)
        _remove_stale_partials()
        partial, name = _new_partial(old, new)
        _copy_databases_to(partial)
        _write_info(partial, {"from": old, "to": new, "confirmed": False,
                              "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        os.rename(partial, os.path.join(folder(), name))
        db.fsync_dir(folder())
    except (OSError, sqlite3.OperationalError) as e:
        if partial:
            shutil.rmtree(partial, ignore_errors=True)
        _skip(f"it could not be written ({type(e).__name__})")
        return False
    _taken = name
    _drop_repeated_attempts(old, new)
    return True


def _new_partial(old, new) -> tuple[str, str]:
    def label(version):
        return re.sub(r"[^\w.+-]", "_", version, flags=re.ASCII)[:40] if version else "unknown"
    while True:
        now = datetime.now(timezone.utc)
        name = f"{now:%Y%m%dT%H%M%S}.{now.microsecond // 1000:03d}Z-from-{label(old)}-to-{label(new)}"
        partial = os.path.join(folder(), name + PARTIAL_SUFFIX)
        if not os.path.exists(os.path.join(folder(), name)):
            with contextlib.suppress(FileExistsError):
                os.mkdir(partial)
                return partial, name
        time.sleep(0.001)


def _copy_databases_to(partial: str) -> None:
    for name in FILES:
        source, dest = os.path.join(db.LIBRARY_DIR, name), os.path.join(partial, name)
        if name == "sources.db" and not os.path.isfile(source):
            continue
        try:
            _copy(source, dest)
            with contextlib.closing(sqlite3.connect(dest)) as conn:
                conn.execute("PRAGMA journal_mode = DELETE")   # one file, no -wal beside it
        except sqlite3.DatabaseError:
            if name != "sources.db":
                raise
            # The app runs with a damaged sources.db, so an update must too.
            log.warning("sources.db could not be copied before the update", exc_info=True)
            with contextlib.suppress(OSError):
                os.remove(dest)


def _remove_stale_partials() -> None:
    for name in os.listdir(folder()):
        path = os.path.join(folder(), name)
        if name.endswith(PARTIAL_SUFFIX) and _FOLDER_RE.fullmatch(name[:-len(PARTIAL_SUFFIX)]):
            with contextlib.suppress(OSError):
                if time.time() - os.path.getmtime(path) > STALE_PARTIAL_SECONDS:
                    shutil.rmtree(path, ignore_errors=True)


def _drop_repeated_attempts(old, new) -> None:
    """An update that fails on every start would otherwise fill the disk with
    copies. The first is kept (the library before any attempt) and the newest."""
    same = [n for n in _names() if (info := _read_info(n)) and not info.get("confirmed")
            and (info.get("from"), info.get("to")) == (old, new)]
    for name in same[1:-1]:
        shutil.rmtree(os.path.join(folder(), name), ignore_errors=True)


def prune() -> None:
    """Keeps the newest KEEP copies. Only after a migration that finished."""
    for name in _names()[KEEP:]:
        shutil.rmtree(os.path.join(folder(), name), ignore_errors=True)


def confirm_upgrade() -> bool:
    """Marks every copy as one the library has been used since, so none is
    ever put back on its own. False when one couldn't be marked."""
    done = True
    for name in _names():
        info = _read_info(name)
        if info is None or info.get("confirmed") is True:
            continue
        try:
            _write_info(os.path.join(folder(), name), info | {"confirmed": True})
        except OSError:
            log.warning("A pre-upgrade copy could not be marked as used", exc_info=True)
            done = False
    return done


def _stamp_in(path: str) -> str | None:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return db.stored_app_version(conn)


def _restore(name: str, info: dict) -> None:
    source = os.path.join(folder(), name)
    library = os.path.join(source, "library.db")
    if (not os.path.isfile(library) or sqlite_check.damaged(library)
            or _stamp_in(library) != info.get("from")):
        raise sqlite3.DatabaseError("the pre-upgrade copy is not usable")
    db.close_idle_connections()
    for file in FILES:
        if file == "library.db" or os.path.isfile(os.path.join(source, file)):
            _copy(os.path.join(source, file), os.path.join(db.LIBRARY_DIR, file))


def restore_taken() -> dict | None:
    """Puts back the copy this process took, after its migration failed. The
    copy's info, or None when it took none. Raises when it can't."""
    info = _read_info(_taken) if _taken else None
    if not _taken or info is None:
        return None
    _restore(_taken, info)
    return info


def restore_latest(running: str | None) -> dict | None:
    """For a library a newer version migrated: puts back the newest copy when
    that version never came up and the copy is from `running`. Its info, or
    None when that isn't so. Raises when the copy can't be put back."""
    names = _names()
    info = _read_info(names[0]) if names else None
    if (not running or info is None or info.get("confirmed") is not False or info.get("from") != running
            or info.get("to") != _stamp_in(db.DB_PATH)):
        return None
    _restore(names[0], info)
    return info


def copy_for(running: str | None) -> tuple[str, str] | None:
    """(folder name, when it was taken) of the copy to put back by hand: the
    newest one from `running`, else the newest."""
    copies = [(n, i) for n in _names() if (i := _read_info(n))]
    copies = [c for c in copies if c[1].get("from") == running] or copies
    return (copies[0][0], str(copies[0][1].get("taken_at") or "")[:10]) if copies else None
