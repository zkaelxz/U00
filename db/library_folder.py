"""The library folder on disk: durable renames, putting back a library an
interrupted restore left renamed aside, and refusing to start an empty
library where a used one is missing."""

import contextlib
import os
import re
import shutil
import time

import db
from lib.errors import LibraryMissingError, UnfinishedRestoreError

# A restore renames the live library to <library><marker><time> before
# moving the restored one in, and deletes it only once that one checks out.
PRE_RESTORE_MARKER = ".pre_restore_"
# Every start of the server writes the browser extension here, beside the library
# (extension_service.synced_folder), so without a library it shows that one is missing
# and not that this data folder is new.
USED_BEFORE_DIRNAME = "browser-extension"
# How long to wait for another process's restore to put the library back in place. The two
# renames take a moment, but Windows can hold them up while a virus scanner reads the files.
SWAP_WAIT_SECONDS = 30.0
_SWAP_POLL_SECONDS = 0.1


def is_kept_copy_name(base: str, name: str, marker: str) -> bool:
    """Whether `name` is <base><marker><digits>, the time-stamped name Baihe
    gives a library it sets aside. A folder someone else named
    <base><marker>... is not one: it must never be renamed into the library
    or deleted with Baihe's own copies. Case follows the file system."""
    prefix = os.path.normcase(base + marker)
    name = os.path.normcase(name)
    return name.startswith(prefix) and re.fullmatch(r"[0-9]+", name[len(prefix):], re.ASCII) is not None


def fsync_dir(path: str):
    """Makes a rename into `path` durable; raises OSError. POSIX only:
    Windows can't open a directory and commits the rename with the file."""
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _lock_path(library_dir: str) -> str:
    return os.path.abspath(library_dir) + ".restore-lock"


def _still_named(fd: int, path: str) -> bool:
    """Whether `path` still names the file open as `fd` (a holder that just
    finished may have removed it after this process opened it)."""
    try:
        a, b = os.fstat(fd), os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def hold_restore_lock(library_dir: str):
    """Held by a restore across its renames, so another process's start-up
    check can't take a moment between them for a crash. The OS lets go when
    the holder dies, so a crashed restore never leaves it held. A holder for
    release_restore_lock, or None when another process holds it."""
    path = _lock_path(library_dir)
    for _attempt in range(2):
        fd = db._lock_file(path, create=True)
        if fd is None:
            return None
        # A lock on a file the last holder already removed guards nothing:
        # a third process would lock a new file at the same name.
        if os.name != "posix" or _still_named(fd, path):
            return [fd, path]
        db._release_lock([fd])
    return None


def release_restore_lock(holder) -> None:
    """Lets go and removes the lock file when no other process has it, so
    one stays only while a restore or recovery may be running (or after a
    crash, where the next holder removes it), or while it names a library
    still set aside."""
    if not holder:
        return
    path = holder[1] if len(holder) > 1 else None
    if path and holder[0] is not None and os.fstat(holder[0]).st_size:
        path = None   # names a library set aside and not put back (note_set_aside): the next start needs it
    if path and os.name == "posix" and holder[0] is not None and _still_named(holder[0], path):
        # Removed while still locked: a process that opened it meanwhile
        # sees the name gone (_still_named) and doesn't count its lock.
        with contextlib.suppress(OSError):
            os.remove(path)
    db._release_lock(holder)
    if path and os.name != "posix":
        # Windows refuses while another process has it open, which keeps it.
        with contextlib.suppress(OSError):
            os.remove(path)


def note_set_aside(holder, aside) -> None:
    """Writes into the held restore lock the folder name the library is
    about to be renamed to (None: clears it). The OS lets go of the lock when
    a restore dies but the file and this name stay, so only a copy named
    there is one a restore was swapping out; one kept after a finished
    restore is not. Raises OSError."""
    fd = holder[0]
    data = os.path.basename(aside).encode("utf-8") if aside else b""
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, data)
    os.ftruncate(fd, len(data))
    os.fsync(fd)
    # Windows unlocks from the file position (db._release_lock seeks too).
    os.lseek(fd, 0, os.SEEK_SET)


def _noted_set_aside(holder) -> str:
    fd = holder[0]
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        return os.read(fd, 4096).decode("utf-8", "replace")
    finally:
        os.lseek(fd, 0, os.SEEK_SET)


def _set_aside(library_dir: str) -> list:
    parent, base = os.path.split(os.path.abspath(library_dir))
    try:
        return sorted(n for n in os.listdir(parent)
                      if db.is_kept_copy_name(base, n, db.PRE_RESTORE_MARKER))
    except FileNotFoundError:
        return []


def library_is_missing(library_dir: str) -> bool:
    """No library: no folder, or one without library.db holding only what
    a start writes before its first database call (logs/, empty folders)."""
    if not os.path.isdir(library_dir) or os.path.islink(library_dir):
        return not os.path.lexists(library_dir)
    if os.path.lexists(os.path.join(library_dir, "library.db")):
        return False
    # Closed before returning: Windows can't remove a folder held open.
    with os.scandir(library_dir) as entries:
        return all(e.name == "logs" or (e.is_dir(follow_symlinks=False) and not os.listdir(e.path))
                   for e in entries)


def library_is_away(library_dir: str) -> bool:
    """No library folder, and one a restore set aside beside it: the restore
    is between its two renames, or died there. A folder made again now is in
    the way of the second, so whatever writes there all the time asks first."""
    return not os.path.lexists(library_dir) and bool(_set_aside(library_dir))


def recover_interrupted_restore(library_dir: str):
    """A crash between a restore's renames leaves no library and the
    previous one aside: renames that one back (returns its name) rather
    than starting on a new, empty library. Several aside, or one the lock
    doesn't name (note_set_aside: a copy kept after a finished restore, with
    the library moved away since): refuses, since which one is current
    can't be told from here."""
    if not db.library_is_missing(library_dir):
        return None
    aside = _set_aside(library_dir)
    base = os.path.basename(os.path.abspath(library_dir))
    if len(aside) > 1:
        raise UnfinishedRestoreError(
            f"The library folder '{base}' is missing and {len(aside)} folders left by "
            f"unfinished restores sit beside it ({', '.join(aside)}). Rename the one to "
            f"keep to '{base}' and start Baihe again.")
    if not aside:
        return None
    holder = db.hold_restore_lock(library_dir)
    if holder is None:
        return None   # a restore in another process is between its renames
    try:
        # Looked at again under the lock: the restore that held it a moment ago
        # may have finished, and what is there now is the restored library.
        if not db.library_is_missing(library_dir) or _set_aside(library_dir) != aside:
            return None
        if _noted_set_aside(holder) != aside[0]:
            # Also reached after a restore by an older build, which noted nothing, died between its renames.
            raise UnfinishedRestoreError(
                f"The library folder '{base}' is missing. '{aside[0]}' beside it is most likely the previous "
                f"library an earlier restore kept. If you moved or renamed '{base}', put it back. If you "
                f"didn't, '{aside[0]}' is your library: rename it to '{base}'. Then start Baihe again. "
                "Nothing was changed.")
        if os.path.lexists(library_dir):
            shutil.rmtree(library_dir)   # only logs and empty folders (library_is_missing)
        os.rename(os.path.join(os.path.dirname(os.path.abspath(library_dir)), aside[0]),
                  library_dir)
        # The library is back either way; a name left behind is cleared at the next start.
        with contextlib.suppress(OSError):
            db.note_set_aside(holder, None)
    finally:
        db.release_restore_lock(holder)
    return aside[0]


def _has_database(library_dir: str) -> bool:
    """An empty file doesn't count: SQLite leaves one where a program only
    connected, and every library has its schema in the first page."""
    try:
        return os.path.getsize(os.path.join(library_dir, "library.db")) > 0
    except FileNotFoundError:
        return False
    except OSError:
        return True   # there, but can't be looked at: opening it says why


def _title_folders_with_files(library_dir: str) -> int:
    dramas = os.path.join(library_dir, "dramas")
    try:
        names = [n for n in os.listdir(dramas) if n.isascii() and n.isdigit()]
    except OSError:
        return 0
    return sum(1 for n in names if any(files for _root, _dirs, files in os.walk(os.path.join(dramas, n))))


def _refuse_missing_library(library_dir: str) -> None:
    base = os.path.basename(os.path.abspath(library_dir))
    if not os.path.isdir(library_dir):
        used = os.path.join(os.path.dirname(os.path.abspath(library_dir)), USED_BEFORE_DIRNAME)
        if os.path.lexists(library_dir) or os.path.isdir(used):   # a link whose target is gone also counts
            raise LibraryMissingError(
                f"The '{base}' folder, which holds all your titles, can't be found in Baihe's data folder. If you "
                "moved or renamed it, put it back; if it is on another drive, connect that drive. Then start "
                f"Baihe again. To start with an empty library instead, make an empty folder named '{base}' there "
                "first. Nothing was created or changed.")
        return
    if _has_database(library_dir):
        return
    left = _title_folders_with_files(library_dir)
    if left:
        raise LibraryMissingError(
            f"library.db, the database with all your titles and translations, is missing from the '{base}' folder, "
            f"but the files of {left} {'title' if left == 1 else 'titles'} are still there. Put library.db back where "
            "it was. If it is lost or damaged, move library.db-wal and library.db-shm out of the folder if they are "
            "there (a backup can't be opened beside them), then take the library.db out of your newest backup "
            "(automatic ones are zip files in the library folder, under backups, then auto) and put it there. Then "
            "start Baihe again. To start with an empty library instead, first move the 'dramas' folder out of the "
            "library folder. Nothing was created or changed.")


def settle_library_folder(library_dir: str):
    """Before the library is opened, or made for the first time: runs the
    recovery (returns what it put back), waits while another process's restore
    has the folder renamed aside, and refuses to make an empty library where a
    used one is missing. Raises UnfinishedRestoreError or LibraryMissingError."""
    deadline = time.monotonic() + SWAP_WAIT_SECONDS
    while True:
        back = db.recover_interrupted_restore(library_dir)
        if not db.library_is_away(library_dir):
            break
        if time.monotonic() >= deadline:
            raise LibraryMissingError("A library restore is still running in another Baihe window. Wait until it is "
                                      "done, then start Baihe again. Nothing was created or changed.")
        time.sleep(_SWAP_POLL_SECONDS)
    _refuse_missing_library(library_dir)
    return back


def library_startup_notes(library_dir: str) -> list:
    """Settles the folder (settle_library_folder, and its errors); console
    lines for the owner. Call before anything writes into the library folder
    (the log lives there)."""
    notes = []
    back = db.settle_library_folder(library_dir)
    if back:
        notes.append(f"Put back the library an interrupted restore had set aside in '{back}'.")
    holder = db.hold_restore_lock(library_dir)
    if holder is None:
        return notes   # a restore is running: its folder set aside is expected
    try:
        # Put back by hand: the name no longer means anything. Not worth stopping the start over.
        if not db.library_is_missing(library_dir) and os.fstat(holder[0]).st_size:
            with contextlib.suppress(OSError):
                db.note_set_aside(holder, None)
    finally:
        db.release_restore_lock(holder)
    left = _set_aside(library_dir)
    if left:
        notes.append(f"{', '.join(repr(n) for n in left)} beside the library folder holds the "
                     "previous library a restore set aside: its database and possibly media, "
                     "saved backups, site sign-ins and the browser extension token. Don't delete "
                     "it until you have checked the library; move back what you need first.")
    return notes
