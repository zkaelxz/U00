"""services/library_copy_media.py -- compares a copy of the library kept beside it (previous_library_service) with the
live one: brings back the media live titles lack, says which titles still need the copy, and counts what only it holds.

A title is the same one in two libraries when its id and its creation time both match. Ids alone repeat: every library
counts from 1. Where a copy's database is lost, empty or older than its folders, see _own_folders.
"""

import contextlib
import errno
import filecmp
import glob
import logging
import os
import shutil
import sqlite3
import time
import zlib

from lib.folder_junk import is_junk
from lib.safe_paths import stored_file_ref
from services.library_restore_sql import (FILE_COLUMNS, SHARED_FILE_COLUMNS, _columns, _fsync_dir, _ro_uri,
                                          flush_tree, titles_in, untouched_uri)

log = logging.getLogger(__name__)

# The files a title was made from, as opposed to what Baihe made for it.
_SOURCE_COLUMNS = {("dramas", "audio_filename"), ("dramas", "source_video_filename"),
                   ("dramas", "novel_reference_filename"), ("pages", "filename")}
# Clean storage removes these (storage.CLEANABLE_CATEGORIES) and the rows go on naming them.
_CLEANED_COLUMNS = {("lines", "dub_filename"), ("pages", "rendered_filename")}
_HASHED_SAMPLES = 3
# In a title's folder, made again whenever a cover or page is viewed.
_VIEW_CACHE = "reader_cache"


class _Library:
    """What a library folder's database says about its media. `titles` maps id to creation time: empty without a
    database, None when it can't be read. `live`: the app has it open, unlike a copy, which reading must not change
    (its size is what the owner confirms a delete with)."""

    def __init__(self, folder: str, live: bool = False):
        self.folder = folder
        self.titles: dict | None = {}
        self.names: dict = {}      # id -> files in the title's folder that its rows name
        self.sources: dict = {}    # id -> those of them it was made from
        self.cleaned: dict = {}    # id -> those of them Clean storage may have removed
        self.aside: dict = {}      # id -> folder a new title that was given the same id moved aside
        self.hashes: dict = {}     # id -> (file, its SHA-256)
        self.clips: dict = {}      # shared folder -> files its rows name
        path = os.path.join(folder, "library.db")
        if not os.path.isfile(path) or os.path.islink(path):
            return
        try:
            with contextlib.closing(sqlite3.connect(_ro_uri(path) if live else untouched_uri(path), uri=True)) as conn:
                self._read(conn)
        except sqlite3.Error:
            self.titles = None

    def _read(self, conn) -> None:
        self.titles = {str(i): str(made or "") for i, made in conn.execute("SELECT id, created_at FROM dramas")}
        for table, columns in FILE_COLUMNS.items():
            key, have = "id" if table == "dramas" else "drama_id", _columns(conn, table)
            for column, subdir in columns.items():
                if not {key, column} <= have:
                    continue
                for title, value in conn.execute(
                        f'SELECT DISTINCT "{key}", "{column}" FROM main."{table}" WHERE "{column}" > \'\''):
                    ref = stored_file_ref(value, subdir)
                    if ref:
                        self.names.setdefault(str(title), set()).add(ref)
                        if (table, column) in _SOURCE_COLUMNS:
                            self.sources.setdefault(str(title), set()).add(ref)
                        if (table, column) in _CLEANED_COLUMNS:
                            self.cleaned.setdefault(str(title), set()).add(ref)
        if "media_hash" in _columns(conn, "dramas"):
            for title, digest, video, audio in conn.execute(
                    "SELECT id, media_hash, source_video_filename, audio_filename FROM dramas WHERE media_hash > ''"):
                name = stored_file_ref(video or audio)
                if name:
                    self.hashes[str(title)] = (name, digest)
        for folder, column in SHARED_FILE_COLUMNS.items():
            if column in _columns(conn, folder):
                self.clips[folder] = {ref for (value,) in conn.execute(
                    f'SELECT "{column}" FROM main."{folder}" WHERE "{column}" > \'\'') if (ref := stored_file_ref(value))}

    def folder_of(self, title: str) -> str:
        return self.aside.get(title) or os.path.join(self.folder, "dramas", title)

    def look_aside(self, title: str) -> None:
        """Takes the folder db.claim_new_drama_folder renamed for the title's own, if there is one."""
        found = sorted(glob.glob(os.path.join(glob.escape(self.folder), "dramas", f"{title}.orphan-*")))
        if found:
            self.aside[title] = found[0]


def is_link(path: str) -> bool:
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda _p: False)(path)


def _has_files(folder: str, but=()) -> bool:
    for _root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != _VIEW_CACHE and d not in but and not is_junk(d)]
        if any(not is_junk(name) for name in files):
            return True
    return False


def _may_hold_files(folder: str, but=()) -> bool:
    """A link into a drive that isn't connected now counts: what is there can't be seen."""
    return _has_files(folder, but) or (is_link(folder) and not os.path.isdir(folder))


def _lacking(live: _Library, copy: _Library, title: str, whole: bool) -> tuple:
    """(everything, names): whether all of the title's folder in `copy` should come back, else which of its files.
    A live title without any file lacks everything there, unless the copy's rows name a file the live ones don't: the
    copy's title then went on after the live one's state (an older backup was restored), and nothing is missing here."""
    here, there = live.folder_of(title), copy.folder_of(title)
    if not _has_files(here) and _may_hold_files(there) and (
            whole or copy.names.get(title, set()) <= live.names.get(title, set())):
        return True, []
    return False, [n for n in sorted(live.names.get(title, ()))
                   if not os.path.lexists(os.path.join(here, n)) and os.path.isfile(os.path.join(there, n))]


def _titles_lacking(live: _Library, copy: _Library, whole: bool) -> dict:
    """{id: _lacking} of the live titles with something to bring back from `copy`. For a title the copy's database
    knows as another one, only a folder that one moved aside is looked at; one it doesn't know at all is still in
    (_own_folders)."""
    known = copy.titles or {}
    found = {}
    for title, made in (live.titles or {}).items():
        if title in known and (not made or known[title] != made):
            copy.look_aside(title)
            if title not in copy.aside:
                continue
        folder = copy.folder_of(title)
        if not (os.path.isdir(folder) or is_link(folder)):
            continue
        everything, names = _lacking(live, copy, title, whole)
        if everything or names:
            found[title] = (everything, names)
    return found


def _numbered_alike(live: _Library, copy: _Library, titles) -> bool | None:
    """Whether the copy's folders carry the live titles' own numbers, by the smallest few files whose hash the live
    library recorded. None when it recorded none of theirs."""
    from services.media_fingerprint_service import hash_file
    samples = []
    for title in titles:
        name, digest = live.hashes.get(title, ("", ""))
        path = os.path.join(copy.folder_of(title), name)
        if name and os.path.isfile(path):
            samples.append((os.path.getsize(path), path, digest))
    results = []
    for _size, path, digest in sorted(samples)[:_HASHED_SAMPLES]:
        with contextlib.suppress(OSError):
            results.append(hash_file(path) == digest)
    return results.count(True) > results.count(False) if results else None


def _own_folders(live: _Library, copy: _Library, titles) -> set:
    """Which of `titles` really have their own folder in `copy`. Its database decides where it knows the id. Where it
    doesn't (an empty database was put in place of a lost one), a file name proves little, since every library has a
    source.mp3: recorded hashes decide for the whole copy, and without any, a title's folder must hold every file the
    title was made from."""
    known = (copy.titles or {}).keys() - copy.aside.keys()
    own = {t for t in titles if t in known}
    unknown = [t for t in titles if t not in known]
    alike = _numbered_alike(live, copy, unknown) if unknown else None
    if alike is None:
        unknown = [t for t in unknown if live.sources.get(t) and all(
            os.path.isfile(os.path.join(copy.folder_of(t), name)) for name in live.sources[t])]
    return own | set(unknown if alike is not False else ())


def _rename(src: str, dst: str) -> None:
    """os.rename, or a copy and then a delete where `src` is on another drive: a copy's dramas folder can be a
    link to one (the media was moved there) while the live library's is not, as after a Reset."""
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    if is_link(src):
        shutil.move(src, dst)
        return
    try:
        # Flushed before `src` is deleted: until then it is the only copy that surely reached the disk.
        if os.path.isdir(src):
            shutil.copytree(src, dst, symlinks=True)
            flush_tree(dst)
        else:
            shutil.copy2(src, dst)
            with open(dst, "r+b") as fh:
                os.fsync(fh.fileno())
    except BaseException:
        # Half a copy must not pass for the title's media; the whole of it is still at `src`.
        if os.path.isdir(dst) and not is_link(dst):
            shutil.rmtree(dst, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.remove(dst)
        raise
    if os.path.isdir(src):
        shutil.rmtree(src)
    else:
        os.remove(src)


def _merge(src: str, dst: str) -> None:
    """Moves what is in `src` into `dst`, never over anything already there."""
    if not os.path.lexists(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        _rename(src, dst)
        return
    for name in os.listdir(src):
        a, b = os.path.join(src, name), os.path.join(dst, name)
        if os.path.isdir(a) and not is_link(a):
            _merge(a, b)
        elif not os.path.lexists(b):
            _rename(a, b)
    with contextlib.suppress(OSError):
        os.rmdir(src)


def _move(src: str, dst: str, everything: bool, names) -> None:
    if everything:
        if is_link(src) and os.path.isdir(dst):
            # Moved as it is, not entered: it often points to another drive. `dst` holds no file (_lacking).
            shutil.rmtree(dst)
        _merge(src, dst)
    for name in names:
        os.makedirs(os.path.dirname(os.path.join(dst, name)), exist_ok=True)
        _rename(os.path.join(src, name), os.path.join(dst, name))


def _clips_lacking(live: _Library, copy: _Library, folder: str) -> list:
    here, there = os.path.join(live.folder, folder), os.path.join(copy.folder, folder)
    return [n for n in sorted(live.clips.get(folder, ()))
            if not os.path.lexists(os.path.join(here, n)) and os.path.isfile(os.path.join(there, n))]


def bring_back(library_dir: str, copies, whole: bool) -> bool:
    """Moves into the library at `library_dir` the media its titles lack, from the first folder in `copies` that has
    it. `whole`: the backup just restored held no media, so a title without files gets everything its folder holds.
    A file that can't be moved stays in the copy. Returns whether anything moved."""
    live = _Library(library_dir, live=True)
    moved = False
    for folder in copies:
        copy = _Library(folder)
        lacking = _titles_lacking(live, copy, whole)
        own = _own_folders(live, copy, lacking)
        jobs = [(copy.folder_of(t), live.folder_of(t), *lacking[t]) for t in sorted(own, key=int)]
        for shared in SHARED_FILE_COLUMNS:
            names = _clips_lacking(live, copy, shared)
            here, there = os.path.join(library_dir, shared), os.path.join(folder, shared)
            # Clip names are random, so a folder that is missing altogether can come back as it was.
            if names:
                jobs.append((there, here, True, []) if not _has_files(here) else (there, here, False, names))
        for there, here, everything, names in jobs:
            try:
                _move(there, here, everything, names)
                moved = True
            except OSError:
                log.warning("Restore: some media could not be brought back from a copy of the library.", exc_info=True)
    if moved:
        for name in ("dramas", *SHARED_FILE_COLUMNS):
            _fsync_dir(os.path.join(library_dir, name))
    return moved


def still_needed(library_dir: str, copies) -> tuple:
    """(ids of live titles, how many voice and benchmark clips) with files that are only in `copies`. A folder under a
    title's number that a copy can't vouch for counts: deleting it can't be undone."""
    live = _Library(library_dir, live=True)
    titles, clips = set(), set()
    for folder in copies:
        copy = _Library(folder)
        for title, (everything, names) in _titles_lacking(live, copy, whole=False).items():
            if (_may_hold_files(copy.folder_of(title), but=("dub_clips",)) if everything
                    else set(names) - live.cleaned.get(title, set())):
                titles.add(title)
        for shared in SHARED_FILE_COLUMNS:
            clips |= {(shared, n) for n in _clips_lacking(live, copy, shared)}
    return sorted(titles, key=int), len(clips)


def count_titles(db_path: str, live: bool = False) -> int:
    """How many titles a library.db holds; 0 when it can't be read."""
    try:
        with contextlib.closing(sqlite3.connect(_ro_uri(db_path) if live else untouched_uri(db_path), uri=True)) as conn:
            return conn.execute("SELECT COUNT(*) FROM dramas").fetchone()[0]
    except sqlite3.Error:
        return 0


def titles_lacked_by(db_path: str, library_dir: str) -> list:
    """Names of the titles in the library at `library_dir` that the library.db at `db_path` (a backup's, already
    checked) doesn't hold, newest first: all of them when its titles can't be read."""
    there = {}
    with contextlib.suppress(sqlite3.Error):
        there = titles_in(untouched_uri(db_path))
    try:
        with contextlib.closing(sqlite3.connect(_ro_uri(os.path.join(library_dir, "library.db")), uri=True)) as conn:
            rows = conn.execute("SELECT id, created_at, title_en, title_zh FROM dramas ORDER BY id DESC").fetchall()
    except sqlite3.Error:
        return []
    return [str(en or zh or "Untitled") for i, made, en, zh in rows if not made or there.get(str(i)) != made]


def in_words(titles) -> str:
    """“First” and 3 more titles. Cut short: the page shows no server sentence over 300 characters."""
    first, more = titles[0], len(titles) - 1
    if len(first) > 40:
        first = first[:39] + "…"
    return f"“{first}”" + (f" and {more} more title{'' if more == 1 else 's'}" if more else "")


def _crc(path: str) -> int:
    crc = 0
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            crc = zlib.crc32(chunk, crc)
    return crc


def _unchanged(path: str, twin: str, entry) -> bool:
    """Whether `twin`, a file of the restored library, is `path`. `entry`: the backup's zip entry it came from, None
    for one that came another way. The size alone doesn't say: a dub made again is as long as the first. A file that
    is as old as the backup's isn't read; the zip rounds times to 2 seconds."""
    try:
        if not os.path.isfile(twin) or os.path.getsize(twin) != os.path.getsize(path):
            return False
        if entry is None:
            return filecmp.cmp(path, twin, shallow=False)
        with contextlib.suppress(ValueError, OverflowError):
            if abs(os.path.getmtime(path) - time.mktime((*entry.date_time, 0, 0, -1))) <= 2:
                return True
        return _crc(path) == entry.CRC
    except OSError:
        return False


def only_in(copy_dir: str, library_dir: str, skip, entries) -> tuple:
    """(titles, files) that `copy_dir` holds and the library at `library_dir`, just restored from a backup, lacks.
    titles is None when the copy's database can't be read. A file counts when it is missing or differs. `skip` names
    the entries at the top of the folder that say nothing (databases, what the app fetches again), and `entries` maps
    the backup's file names to their zip entries."""
    live, copy = _Library(library_dir, live=True), _Library(copy_dir)
    titles = None if copy.titles is None else sum(
        1 for title, made in copy.titles.items() if not made or (live.titles or {}).get(title) != made)
    files = 0
    for root, dirs, names in os.walk(copy_dir):
        skipped = (_VIEW_CACHE, *(skip if root == copy_dir else ()))
        dirs[:] = [d for d in dirs if d not in skipped and not is_junk(d)]
        links = [d for d in dirs if is_link(os.path.join(root, d))]
        # A link is the only way back to what it points to, so it counts as one file whatever that is.
        files += sum(_may_hold_files(os.path.join(root, d)) for d in links)
        dirs[:] = [d for d in dirs if d not in links]
        for name in names:
            path = os.path.join(root, name)
            if name in skipped or is_junk(name):
                continue
            name = os.path.relpath(path, copy_dir)
            files += not _unchanged(path, os.path.join(library_dir, name), entries.get(name.replace("\\", "/")))
    # A saved voice whose clip was carried along with its folder: only the copy's rows name it now.
    for folder, names in copy.clips.items():
        files += sum(not os.path.lexists(os.path.join(copy_dir, folder, name))
                     for name in names - live.clips.get(folder, set()))
    return titles, files
