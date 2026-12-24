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
from lib import sqlite_check, url_guard

log = logging.getLogger(__name__)

SUBDIR = ("backups", "pre-upgrade")
KEEP = 3
# Left free after the copy, so the migration itself still has room to work.
SPARE_BYTES = 512 * 1024 * 1024
PARTIAL_SUFFIX = ".partial"
STALE_PARTIAL_SECONDS = 3600
BUSY_SECONDS = 10.0
LOCK_SECONDS = 5.0   # for each file, before a step back gives up on another program
# library.db last: its version stamp is what lets a restore cut short between
# the two files be tried again.
FILES = ("sources.db", "library.db")
PROXY_SETTING = "http_proxy_url"
RENAME_TRIES = 20
RENAME_WAIT_SECONDS = 0.5
_STAMP = r"\d{8}T\d{6}\.\d{3}Z"
_FOLDER_RE = re.compile(_STAMP + r"-from-[\w.+-]+-to-[\w.+-]+", re.ASCII)
_REPLACED_RE = re.compile(_STAMP + r"-replaced-[\w.+-]+", re.ASCII)

# The folder this process took, for a restore when its own migration fails.
_taken: str | None = None
# Another process had the library open when this one started: it may go on
# writing after the copy, so the copy must never replace the library.
_shared = False
# Why this process made no copy: skipped_note() hands it to the start, once.
_skipped: str | None = None


def folder() -> str:
    return os.path.join(db.LIBRARY_DIR, *SUBDIR)


def _names(pattern=_FOLDER_RE) -> list:
    """Finished copies, newest first. Raises OSError when they can't be listed."""
    try:
        names = os.listdir(folder())
    except FileNotFoundError:
        return []
    return sorted((n for n in names if pattern.fullmatch(n)
                   and not os.path.islink(os.path.join(folder(), n))), reverse=True)


def _read_info(name: str) -> dict | None:
    """None for a copy whose info.json is missing or not ours, which is never
    put back. Raises OSError when it is there but can't be read right now."""
    try:
        with open(os.path.join(folder(), name, "info.json"), encoding="utf-8") as f:
            info = json.load(f)
    except (FileNotFoundError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def _write_info(path: str, info: dict) -> None:
    target = os.path.join(path, "info.json")
    with open(target + ".tmp", "w", encoding="utf-8") as f:
        json.dump(info, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(target + ".tmp", target)


def _hold_alone(conn) -> None:
    """Raises sqlite3.OperationalError when another connection has the file open."""
    conn.execute("PRAGMA locking_mode = EXCLUSIVE")
    conn.execute("BEGIN EXCLUSIVE")
    conn.execute("ROLLBACK")


def look_for_other_users() -> None:
    """Notes whether another process has the library open. Called before this
    process opens it."""
    global _shared
    _shared = False
    db.close_idle_connections()   # this process's own are not another user
    if not os.path.isfile(db.DB_PATH):
        return
    try:
        with contextlib.closing(sqlite3.connect(db.DB_PATH, isolation_level=None, timeout=1.0)) as conn:
            _hold_alone(conn)
    except sqlite3.OperationalError:
        _shared = True
    except sqlite3.DatabaseError:
        pass   # damaged: opening it says so


@contextlib.contextmanager
def _hold_library_alone(files):
    """{path: connection} for `files` of the library, with every other process
    kept out of all of them until the end. sqlite3.OperationalError when one is
    in use, before anything is replaced: one file put back and the other not
    would be a library neither version made."""
    held = {}
    with contextlib.ExitStack() as opened:
        for name in files:
            path = os.path.join(db.LIBRARY_DIR, name)
            conn = opened.enter_context(contextlib.closing(sqlite3.connect(path, timeout=LOCK_SECONDS)))
            try:
                _hold_alone(conn)
            except sqlite3.DatabaseError as e:
                if name != "sources.db" or isinstance(e, sqlite3.OperationalError):
                    raise
                # The app runs with a damaged sources.db, so library.db still goes back.
                log.warning("sources.db is damaged, so its copy was not put back", exc_info=True)
                continue
            held[path] = conn
        yield held


def _copy(source: str, dest: str, held=None) -> None:
    """SQLite's backup API: one transaction on `dest`, so a copy that is cut
    short leaves it as it was, and changes still in a -wal file are included.
    `held`: _hold_library_alone's, for the files no second connection can open."""
    held = held or {}
    if not os.path.isfile(source):   # connecting would create it, and copy an empty database
        raise FileNotFoundError(f"{os.path.basename(source)} is missing from the copy")
    deadline = time.monotonic() + BUSY_SECONDS

    def give_up(status, _remaining, _total):
        # backup() itself retries a locked file for ever.
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > deadline:
            raise sqlite3.OperationalError("database is locked")

    with contextlib.ExitStack() as opened:
        src, dst = (held[path] if path in held else opened.enter_context(contextlib.closing(sqlite3.connect(path)))
                    for path in (source, dest))
        src.backup(dst, progress=give_up)


def _size(path: str) -> int:
    total = 0
    for suffix in ("", "-wal"):
        with contextlib.suppress(OSError):
            total += os.path.getsize(path + suffix)
    return total


def _skip(reason: str) -> None:
    global _skipped
    _skipped = (f"No copy of the library was made before this update: {reason}. The update goes ahead, so only an "
                "earlier backup can bring back the library as it was before it.")
    print(f"NOTE: {_skipped}", file=sys.stderr, flush=True)
    log.warning(_skipped)


def skipped_note() -> str | None:
    """What to tell the person when this start updated the library without a copy."""
    global _skipped
    note, _skipped = _skipped, None
    return note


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
        partial, name = _new_partial(f"from-{_label(old)}-to-{_label(new)}")
        _copy_databases_to(partial)
        _write_info(partial, {"from": old, "to": new,
                              # Only a server's start looked for other users first.
                              "confirmed": _shared or not db.opening_for_server(),
                              "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        _finish_partial(partial, name)
        _drop_repeated_attempts(old, new, name)
    except (OSError, sqlite3.OperationalError) as e:
        if partial:
            shutil.rmtree(partial, ignore_errors=True)
        _skip(f"it could not be written ({type(e).__name__})")
        return False
    _keep_proxy_address_only_in_kept_copies(name)
    _taken = name
    return True


def _label(version) -> str:
    return re.sub(r"[^\w.+-]", "_", version, flags=re.ASCII)[:40] if version else "unknown"


def _finish_partial(partial: str, name: str) -> None:
    for left in range(RENAME_TRIES - 1, -1, -1):
        try:
            os.rename(partial, os.path.join(folder(), name))
            break
        except PermissionError:   # Windows: a virus scanner is still reading the new files
            if not left:
                raise
            time.sleep(RENAME_WAIT_SECONDS)
    db.fsync_dir(folder())


def _new_partial(what: str) -> tuple[str, str]:
    while True:
        now = datetime.now(timezone.utc)
        name = f"{now:%Y%m%dT%H%M%S}.{now.microsecond // 1000:03d}Z-{what}"
        partial = os.path.join(folder(), name + PARTIAL_SUFFIX)
        if not os.path.exists(os.path.join(folder(), name)):
            with contextlib.suppress(FileExistsError):
                os.mkdir(partial)
                return partial, name
        time.sleep(0.001)


def _copy_databases_to(partial: str, held=None) -> bool:
    """Whether a proxy sign-in was cut from the sources.db copy."""
    cut = False
    for name in FILES:
        source, dest = os.path.join(db.LIBRARY_DIR, name), os.path.join(partial, name)
        if name == "sources.db" and not os.path.isfile(source):
            continue
        try:
            _copy(source, dest, held)
            with contextlib.closing(sqlite3.connect(dest)) as conn:
                conn.execute("PRAGMA journal_mode = DELETE")   # one file, no -wal beside it
            if name == "sources.db":
                cut = _keep_proxy_address_only(dest)
        except sqlite3.DatabaseError:
            if name != "sources.db":
                raise
            # The app runs with a damaged sources.db, so an update must too.
            log.warning("sources.db could not be copied before the update", exc_info=True)
            with contextlib.suppress(OSError):
                os.remove(dest)
    return cut


def _keep_proxy_address_only(path: str) -> bool:
    """A sources.db copy holds the source proxy's address without its
    sign-in. An older version kept `http://user:password@host:port` whole in
    the setting; the running version moves the sign-in to .env at its start,
    after this copy is taken, so without this the copy would hold the
    password until it rotates, and putting the copy back would bring it
    into the library again. The address alone is kept, so a library put
    back still points at the proxy. secure_delete for the cut, and a VACUUM
    whatever the row holds now: a value the old version overwrote or cleared
    without secure_delete is still in the page's free space, which the
    backup API copies whole. A value urlsplit refuses is blanked, since its
    text cannot be told apart from a sign-in. Returns whether the row was
    cut."""
    cut = False
    with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("PRAGMA secure_delete = ON")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'settings'").fetchone():
            return cut
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (PROXY_SETTING,)).fetchone()
        try:
            url = json.loads(row[0]) if row else None
        except ValueError:
            url = None
        if isinstance(url, str):
            try:
                address, user, password = url_guard.split_proxy_signin(url)
            except ValueError:
                address, user, password = "", url, None
            if user is not None or password is not None:
                conn.execute("UPDATE settings SET value = ? WHERE key = ?", (json.dumps(address), PROXY_SETTING))
                cut = True
        try:
            conn.execute("VACUUM")
        except sqlite3.DatabaseError:   # the row itself is cut; a full disk must not cost the copy
            log.warning("The copied sources.db could not be vacuumed after its proxy sign-in was cut",
                        exc_info=True)
    return cut


def _keep_proxy_address_only_in_kept_copies(taken: str) -> None:
    """Copies made before copies were written this way get the same cut, at
    the next snapshot. Best effort: tidying must not fail an upgrade."""
    with contextlib.suppress(OSError):
        for name in _names() + _names(_REPLACED_RE):
            path = os.path.join(folder(), name, "sources.db")
            if name == taken or not os.path.isfile(path):
                continue
            try:
                _keep_proxy_address_only(path)
            except (OSError, sqlite3.DatabaseError):
                log.warning("A pre-upgrade copy of sources.db could not be checked for a proxy sign-in",
                            exc_info=True)


def _remove_stale_partials() -> None:
    for name in os.listdir(folder()):
        path = os.path.join(folder(), name)
        finished = name.removesuffix(PARTIAL_SUFFIX)
        if finished != name and (_FOLDER_RE.fullmatch(finished) or _REPLACED_RE.fullmatch(finished)):
            with contextlib.suppress(OSError):
                if time.time() - os.path.getmtime(path) > STALE_PARTIAL_SECONDS:
                    shutil.rmtree(path, ignore_errors=True)


def _remove_copies(names) -> None:
    for name in names:
        shutil.rmtree(os.path.join(folder(), name), ignore_errors=True)


def _drop_repeated_attempts(old, new, taken) -> None:
    """An update that fails every time it is tried would otherwise fill the
    disk with copies: the newest KEEP and the very first of them stay. None of
    them may be put back any more: the library went on since, and by name alone
    a clock that was ahead would make one look newer than `taken`."""
    with contextlib.suppress(OSError):   # tidying must not fail an upgrade
        same = {n: info for n in _names() if n != taken and (info := _read_info(n))
                and (info.get("from"), info.get("to")) == (old, new)}
        for name, info in same.items():
            if info.get("confirmed") is not True:
                _write_info(os.path.join(folder(), name), info | {"confirmed": True})
        _remove_copies(list(same)[KEEP - 1:-1])


def prune() -> None:
    """Keeps the newest KEEP copies, this start's own among them whatever the
    clock said when the others were taken. Only after a migration that finished."""
    with contextlib.suppress(OSError):
        others = [n for n in _names() if n != _taken]
        _remove_copies(others[KEEP - 1 if _taken else KEEP:])


def confirm_upgrade(tries: int = 1) -> bool:
    """Marks every copy as one the library has been used since, so none is
    ever put back on its own. False when one couldn't be read or marked."""
    for left in range(tries - 1, -1, -1):
        try:
            for name in _names():
                info = _read_info(name)
                if info is not None and info.get("confirmed") is not True:
                    _write_info(os.path.join(folder(), name), info | {"confirmed": True})
            return True
        except OSError:
            if left:
                time.sleep(0.2)
    log.warning("The pre-upgrade copies could not be marked as used")
    return False


def _changed_by(path: str) -> str | None:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return db.library_changed_by(conn)


def _holds_library_of(path: str, version) -> bool:
    """False for a copy that can't be read, too: a start that waited for it
    could keep the person out for good."""
    if not os.path.isfile(path) or sqlite_check.damaged(path):
        return False
    try:
        return _changed_by(path) == version
    except sqlite3.Error:
        return False


def _restore(name: str, info: dict) -> None:
    source = os.path.join(folder(), name)
    if not _holds_library_of(os.path.join(source, "library.db"), info.get("from")):
        raise sqlite3.DatabaseError("the pre-upgrade copy is not usable")
    db.close_this_threads_connections()
    with _hold_library_alone([f for f in FILES if f == "library.db" or os.path.isfile(os.path.join(source, f))]) as held:
        # The library being replaced held the sign-in whole and the copies keep
        # the address alone, so it is now nowhere on disk: the start-up message says so.
        info["proxy_signin_cut"], info["replaced"] = _keep_what_is_replaced(info, held)
        for path in held:
            _copy(os.path.join(source, os.path.basename(path)), path, held)


def _keep_what_is_replaced(info: dict, held) -> tuple[bool, str]:
    """The last safety net: if the library was used after all, that work is in
    this copy. Raises when it can't be made, and then nothing is replaced.
    Returns whether a proxy sign-in was cut from the copy, and its folder name."""
    partial, name = _new_partial(f"replaced-{_label(info.get('to'))}")
    try:
        cut = _copy_databases_to(partial, held)
        _finish_partial(partial, name)
    except (OSError, sqlite3.Error):
        shutil.rmtree(partial, ignore_errors=True)
        raise
    with contextlib.suppress(OSError):
        _remove_copies([n for n in _names(_REPLACED_RE) if n != name][KEEP - 1:])
    return cut, name


def restore_taken() -> dict | None:
    """Puts back the copy this process took, after its migration failed. The
    copy's info, or None when it took none or another process has used the
    library since. Raises when it can't."""
    info = _read_info(_taken) if _taken else None
    if not _taken or info is None or info.get("confirmed") is not False:
        return None
    _restore(_taken, info)
    return info


def restore_latest(running: str | None) -> dict | None:
    """Puts back the copy from `running` when another version began to change
    the library but never came up. Its info, or None when that isn't so.
    OSError or sqlite3.OperationalError when it can't be done now but a later
    start still can; another sqlite3.DatabaseError when the copy is no use."""
    unused = _unused_copies(running) if running and os.path.isfile(db.DB_PATH) else {}
    if not unused:
        return None
    changed_by = _changed_by(db.DB_PATH)
    for name, info in unused.items():
        if info.get("to") == changed_by:
            _restore(name, info)
            return info
    return None


def _unused_copies(running: str) -> dict:
    """{name: info} of the copies from `running` that the library was never used
    after. Not only the newest: a clock that was wrong names a copy out of order."""
    unused = {}
    try:
        for name in _names():
            info = _read_info(name)
            if (info is not None and info.get("confirmed") is False
                    and info.get("from") == running and info.get("to") != running):
                unused[name] = info
    except OSError:
        # Nothing says the unread ones are due, so they must not keep the person out.
        log.warning("Not every pre-upgrade copy could be read", exc_info=True)
    return unused


def copy_for(running: str | None) -> tuple[str, str] | None:
    """(folder name, when it was taken) of the copy to put back by hand: the
    newest one from `running`, else the newest."""
    try:
        copies = [(n, i) for n in _names() if (i := _read_info(n))]
    except OSError:
        return None
    copies = [c for c in copies if c[1].get("from") == running] or copies
    return (copies[0][0], str(copies[0][1].get("taken_at") or "")[:10]) if copies else None
