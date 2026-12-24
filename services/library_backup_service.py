"""
services/library_backup_service.py -- the export-all zip, the full library
backup and the database-only backup jobs, plus the sanitized database snapshot
they share.

Routes: api/routers/library_admin_routes.py. Finished files live in
library-level folders excluded from backups (see library_admin_service's
ARTIFACT_SUBDIRS), so an export or old backup is never zipped into the next
backup. A backup never takes sign-in state: every session and device token is
removed from the snapshot.

No FastAPI import.
"""

import contextlib
import logging
import os
import sqlite3
import tempfile
import time
import zipfile
import zlib

import background_jobs
from comic import comic_chapters
from jobs import job_launch
import db
from novel import novel_text
import storage
import subtitle_formats
from lib import sqlite_check
from core import Line, lines_to_bilingual_srt, lines_to_srt
from services import backup_novel_text, export_service, keep_original_service, vdb_names_service
from services import library_translated_guard
from services import library_restore_service as lrs
from services.library_admin_service import (BACKUP_JOB_ID, DATABASE_BACKUP_JOB_ID, EXPORT_JOB_ID,
                                            _artifact_dir, _check_ids, _refuse_duplicate,
                                            _timestamp, has_disk_room, refuse_during_maintenance)
from lib.errors import ConflictError, InvalidInputError
from sources import store as src_store

log = logging.getLogger(__name__)

# Fixed prefixes: a file name never carries a user's name or email.
_ARTIFACT_PREFIX = {"backup": "baihe_library_backup", "export": "dramas_export",
                    "database": "library", "user_backup": "baihe_my_items_backup"}
_EXPORTABLE_STATUSES = ("translated", "dubbed", "exported")


# --------------------------------------------------------------------------
# export zip / backup (jobs)
# --------------------------------------------------------------------------

def _write_artifact(kind: str, suffix: str, fail_message: str, write) -> tuple:
    """Creates a hidden partial file in the kind's folder, calls
    write(tmp_path), then renames it into place. Returns (name, size).
    Any OSError, including creating the folder or removing the partial
    file, becomes a RuntimeError with fail_message (no path in it)."""
    tmp = None
    try:
        try:
            final_dir = _artifact_dir(kind, create=True)
            name = f"{_ARTIFACT_PREFIX[kind]}_{_timestamp()}{suffix}"
            fd, tmp = tempfile.mkstemp(prefix=".partial_", suffix=suffix, dir=final_dir)
            os.close(fd)
            write(tmp)
            final = os.path.join(final_dir, name)
            os.replace(tmp, final)
            tmp = None
            return name, os.path.getsize(final)
        finally:
            if tmp is not None and os.path.exists(tmp):
                os.remove(tmp)
    except OSError:
        raise RuntimeError(fail_message) from None


def _export_job(job_id, drama_ids, include_originals=False):
    exported = 0
    used_folders = set()

    def write(tmp):
        nonlocal exported
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for n, did in enumerate(drama_ids):
                background_jobs.update_progress(job_id, n / max(1, len(drama_ids)),
                                                f"Exporting {n + 1}/{len(drama_ids)}")
                d = db.get_drama(did)
                rows = db.load_lines(did) if d else []
                # Time order, as the Export download writes: a retimed line can
                # start before the one stored above it.
                lns = sorted((Line(idx=r["idx"], start=r["start"], end=r["end"], zh=r["zh"],
                                   en=r["en"] or "", speaker=r.get("speaker"), sfx=bool(r.get("sfx")))
                              for r in rows), key=lambda ln: ln.start)
                if not lns or d is None:
                    continue
                lns, _ = subtitle_formats.clamp_overlaps(lns)
                folder = export_service.folder_name(did)
                # Two titles can share a name; the id keeps their folders apart.
                # Windows and macOS compare names case-insensitively, and an
                # id-suffixed name can itself be another title's name.
                base = folder
                while folder.casefold() in used_folders:
                    folder = f"{base} [{did}]" if folder == base else f"{folder} [{did}]"
                used_folders.add(folder.casefold())
                for field, text in (("en", lines_to_srt(lns, "en")), ("zh", lines_to_srt(lns, "zh")),
                                    ("bilingual", lines_to_bilingual_srt(lns))):
                    noun = "bilingual subtitles" if field == "bilingual" else "subtitles"
                    entry = export_service.download_filename(
                        did, noun, export_service.field_language(d, field), "srt")
                    zf.writestr(f"{folder}/{entry}", subtitle_formats.srt_file_text(text))
                keep_original_service.export_title_files(
                    zf, did, d, folder,
                    has_room=lambda need: has_disk_room(os.path.dirname(tmp), need),
                    should_cancel=lambda: background_jobs.is_cancel_requested(job_id),
                    include_originals=include_originals)
                exported += 1

    name, _ = _write_artifact("export", ".zip", "The export could not be written.", write)
    background_jobs.set_result(job_id, {"exported": exported, "name": name})
    background_jobs.update_progress(job_id, 1.0, "Export ready.")


def start_export_zip(drama_ids=None, include_originals=False) -> dict:
    """Job: zips english/chinese/bilingual SRT (+ dub track, + a pinned
    title's originals: keep_original_service; include_originals adds
    every title's) for each
    translated/dubbed/exported drama -- the picked ones, or all of them.
    Returns {job_id, drama_ids}; with explicit ids also `results`, one per
    requested id ({drama_id, ok, error: not_found|not_translated|no_translated_lines})."""
    ids, results = library_translated_guard.pick_exportable(drama_ids, _check_ids, _EXPORTABLE_STATUSES)
    if not ids:
        raise InvalidInputError("No translated titles to export.",
                                details={"results": results} if results is not None else None)
    refuse_during_maintenance("library export")
    _refuse_duplicate(EXPORT_JOB_ID, "library export")
    if not job_launch.start_job(EXPORT_JOB_ID, _export_job, EXPORT_JOB_ID, ids, include_originals,
                                     description="Library export", line_fields=()):
        raise ConflictError("A library export is already running.")
    out = {"job_id": EXPORT_JOB_ID, "drama_ids": ids}
    if results is not None:
        out["results"] = results
    return out


def _sanitized_snapshot(dest: str):
    """A consistent database snapshot with every session, device token and
    member's own API key and the personal VTuber name list's prompt text, and this PC's usage counts, removed (secure_delete, so
    neither is left in free pages) and
    folded out of WAL mode, so dest is one self-contained file."""
    db.snapshot_database(dest)
    try:
        conn = sqlite3.connect(dest, isolation_level=None)
        try:
            conn.execute("PRAGMA secure_delete = ON")
            have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
            for table in ("auth_sessions", "extension_device_tokens", "member_api_keys", "usage_counts"):
                if table in have:
                    conn.execute(f"DELETE FROM {table}")
            vdb_names_service.strip_from_snapshot(conn)
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.execute("VACUUM")   # free pages copied from the live file can hold deleted rows
        finally:
            conn.close()
    except sqlite3.Error:
        raise OSError("snapshot could not be prepared") from None


def _backup_excluded_top_level() -> tuple:
    """Top-level library entries a backup never contains: old backups and
    exports, saved site sign-ins, approved source profiles (a restore keeps
    the current ones either way), the browser-extension token and the
    sources raw-content cache (rebuildable: a missing file is a cache miss),
    and the logs folder: a Windows service from before its log moved to the
    admin folder left the server's raw output there, which the app's
    redacting log handler never saw."""
    return lrs.restore_kept_names() + (os.path.basename(src_store.cache_dir()), "logs")


def _archive_name(path: str, library_dir: str) -> str:
    return os.path.relpath(path, library_dir).replace(os.sep, "/")


def _linked_media_folders(library_dir: str) -> list:
    """The library's own media folders that are links, or that lead nowhere right now."""
    found = []
    for name in lrs._RESTORE_MEDIA_DIRS:
        path = os.path.join(library_dir, name)
        if os.path.islink(path) or (os.path.lexists(path) and not os.path.isdir(path)):
            found.append(name)
    return found


def _backup_files(library_dir: str, skip: set, excluded: tuple, refused=None) -> list:
    """(full path, archive name, size) for every media file a backup holds,
    in the order the zip is written. Links are left out, except the library's
    own media folders: `dramas` moved to another drive is still the library's
    media. `refused`, if given, is a list that gets the archive name of each
    folder that is there but could not be listed."""
    found = []
    linked = _linked_media_folders(library_dir)

    def failed(exc):
        if exc.filename == library_dir:
            raise exc
        if refused is not None and os.path.lexists(exc.filename):
            refused.append(_archive_name(exc.filename, library_dir))

    for top in [library_dir] + [os.path.join(library_dir, name) for name in linked]:
        for root, dirs, files in os.walk(top, topdown=True, onerror=failed):
            if root == library_dir:
                dirs[:] = [d for d in dirs if d not in excluded and d not in linked]
                files = [f for f in files if f not in excluded and f not in linked]
            for fname in files:
                full = os.path.join(root, fname)
                if (full in skip or fname in (".env", novel_text.CHAPTER_MOVE_LOCK_FILENAME)
                        or os.path.islink(full)):
                    continue
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = 0
                found.append((full, _archive_name(full, library_dir), size))
    return found


def media_backup_size() -> int:
    """Bytes a backup with media takes from the library as it is now, before compression."""
    return sum(size for _full, _name, size in
               _backup_files(db.LIBRARY_DIR, set(), _backup_excluded_top_level()))


# {file in a title's folder: its folder in the zip}, for a database-only backup.
_TEXT_FILES = {comic_chapters.MANIFEST_NAME: "dramas",
               **dict.fromkeys(backup_novel_text.FILES, backup_novel_text.ZIP_DIR)}


def _title_text_files(library_dir: str, refused: list) -> list:
    """(full path, archive name) of the small files a database-only backup
    keeps although the media is what it leaves out: each comic's chapters.json
    (the chapter grouping its pages alone can't give back) and each novel's
    text (see backup_novel_text). `refused` as for _backup_files."""
    found: list = []
    dramas = os.path.join(library_dir, "dramas")
    try:
        names = os.listdir(dramas)
    except OSError:
        if os.path.lexists(dramas):
            refused.append("dramas")
        return found
    for name in names:
        # Only a real title folder: a folder mid-deletion or a hand-made copy is not one.
        if not (name.isascii() and name.isdigit() and str(int(name)) == name):
            continue
        folder = os.path.join(dramas, name)
        if os.path.islink(folder):
            continue
        for fname, top in _TEXT_FILES.items():
            full = os.path.join(folder, fname)
            if os.path.isfile(full) and not os.path.islink(full):
                found.append((full, f"{top}/{name}/{fname}"))
    return found


# Share of the progress bar the file copy uses; the rest is the database
# snapshot and manifest, which are written last.
_BACKUP_FILES_SHARE = 0.95
BACKUP_CHECK_FAILED = ("The backup failed its check, so it was removed. Earlier backups are "
                       "as they were.")
SOURCES_LEFT_OUT = "sources.db (followed series and source settings) is damaged, so it is not in this backup."
_BACKUP_PROGRESS_INTERVAL = 0.25
_LOGGED_NAMES = 50
# Already compressed: deflate costs CPU time on these (about 34 minutes for 100 GB on one
# core) and makes them no smaller. The database, text and wav files still shrink.
_STORED_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".zip", ".cbz", ".epub", ".7z", ".gz"})


def backup_compress_type(arcname: str) -> int:
    return (zipfile.ZIP_STORED if os.path.splitext(arcname)[1].lower() in _STORED_SUFFIXES
            else zipfile.ZIP_DEFLATED)


class Unreadable(Exception):
    """A library file that can't be read right now: locked, refused, or on a failing drive."""


_READ_BYTES = 1024 * 1024


def _read_some(src) -> bytes:
    try:
        return src.read(_READ_BYTES)
    except OSError as exc:
        raise Unreadable() from exc


def _zip_entry(full: str, arcname: str) -> zipfile.ZipInfo:
    try:
        # A zip can't hold a date before 1980 or after 2107; the nearest one it can is used.
        return zipfile.ZipInfo.from_file(full, arcname, strict_timestamps=False)
    except (OSError, OverflowError, ValueError):
        # Windows has no local time for a date before 1970, and the file itself is fine.
        info = zipfile.ZipInfo(arcname)
        info.file_size = os.stat(full).st_size
        return info


def add_file(zf: zipfile.ZipFile, full: str, arcname: str):
    """Adds one library file to a backup zip. Raises FileNotFoundError when
    the file is gone and Unreadable when it can't be read; the zip then has no
    entry for it. An error writing the zip is raised as it is, so a full
    backup drive is never taken for a bad file."""
    try:
        info = _zip_entry(full, arcname)
        src = open(full, "rb")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise Unreadable() from exc
    info.compress_type = backup_compress_type(arcname)
    with src:
        # Read before the entry is started: most locked files refuse here, and leave no gap in the zip.
        chunk = _read_some(src)
        try:
            with zf.open(info, "w") as out:
                while chunk:
                    out.write(chunk)
                    chunk = _read_some(src)
        except Unreadable:
            # Closing the entry listed the part that was read as if it were the whole file.
            zf.filelist.remove(info)
            del zf.NameToInfo[info.filename]
            raise


def _answers(folder: str) -> bool:
    try:
        with os.scandir(folder):
            return True
    except OSError:
        return False


class MissedFiles:
    """The library files a backup could not take, by archive name."""

    def __init__(self, library_dir: str, refused):
        self.library_dir = library_dir
        self.removed = []                                       # gone since they were listed
        self.unreadable = [r for r in refused if "/" in r]       # files, and folders inside a title
        self.unreachable = [r for r in refused if "/" not in r]  # whole folders of the library

    def add(self, zf: zipfile.ZipFile, full: str, arcname: str):
        """add_file, noting a file it could not take. The file's library
        folder is then checked too: once the drive behind it is gone, each
        file left in there would fail as well, after a wait of its own."""
        # Not from arcname: novel text has a folder of its own in the zip (backup_novel_text).
        top, nested, _ = _archive_name(full, self.library_dir).partition("/")
        if nested and top in self.unreachable:
            return
        try:
            add_file(zf, full, arcname)
        except (FileNotFoundError, Unreadable) as exc:
            if nested and not _answers(os.path.join(self.library_dir, top)):
                self.unreachable.append(top)
            elif isinstance(exc, FileNotFoundError):
                self.removed.append(arcname)
            else:
                self.unreadable.append(arcname)


# A title or two without their files is normal (deleted by hand, restored from a database-only
# copy). This share of the library, or all of it, more likely means the files are out of reach.
_SHORT_SHARE = 0.1
_SHORT_MIN_TITLES = 2


def _media_held(snap: str, names, missed: MissedFiles) -> tuple:
    """What the archive `names` hold of the media the database at `snap`
    names: ({"titles": how many titles name an audio, video or page file,
    "missing": how many of those have none of theirs in the zip, "lacking":
    the ids of those and of titles with a file that could not be read,
    "whole": False when that is much of the library or a folder was out of
    reach}, the ids of the missing titles)."""
    wanted: dict = {}
    with contextlib.closing(sqlite3.connect(snap)) as conn:
        for did, *files in conn.execute("SELECT id, audio_filename, source_video_filename FROM dramas"):
            wanted[did] = [name for name in files if name]
        for did, name in conn.execute("SELECT drama_id, filename FROM pages"):
            if did in wanted and name:
                wanted[did].append(name)
    # As Windows compares names; older rows can hold its separators.
    have = {name.casefold() for name in names}
    titles = {did: files for did, files in wanted.items() if files}
    missing = [did for did, files in titles.items()
               if not any(f"dramas/{did}/{name}".replace("\\", "/").casefold() in have for name in files)]
    unread = {name.split("/")[1] for name in missed.unreadable if name.startswith("dramas/")}
    lacking = sorted({*missing, *(did for did in wanted if str(did) in unread)})
    short = len(missing) == len(titles) or len(lacking) >= max(_SHORT_MIN_TITLES, _SHORT_SHARE * len(titles))
    return ({"titles": len(titles), "missing": len(missing), "lacking": lacking,
             "whole": not (missed.unreachable or (lacking and short))}, missing)


_NOTE_NAMES = 5
_NOTE_NAME_LEN = 40


def _some(names: list) -> str:
    """The first few of `names`, each cut short: the note is shown on one line."""
    shown = [n if len(n) <= _NOTE_NAME_LEN else n[:_NOTE_NAME_LEN - 1] + "\u2026" for n in names[:_NOTE_NAMES]]
    more = len(names) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def _shown_name(arcname: str, titles: dict) -> str:
    """A file or folder of the library as a person knows it, never as a path."""
    top, *rest = arcname.split("/")
    title = titles.get(rest[0]) if rest and top in ("dramas", backup_novel_text.ZIP_DIR) else None
    if title and len(rest) == 1:
        return title
    return f"{rest[-1]} ({title or top})" if rest else top


def backup_report(snap: str, names, missed: MissedFiles, include_media: bool = True) -> dict:
    """{"media": _media_held's counts (None for a database-only backup),
    "reached": no folder of the library was out of reach, "note": what the
    backup lacks, for the owner, or None}."""
    with contextlib.closing(sqlite3.connect(snap)) as conn:
        titles = {str(did): en or zh or f"Title {did}"
                  for did, en, zh in conn.execute("SELECT id, title_en, title_zh FROM dramas")}
    media, missing = _media_held(snap, names, missed) if include_media else (None, [])
    notes = []
    if missed.unreachable:
        folders = "folder" if len(missed.unreachable) == 1 else "folders"
        notes.append(f"The library's {' and '.join(missed.unreachable)} {folders} could not be read, so what is "
                     "in there is not in this backup. If it is on another drive, check that the drive is connected.")
    if media and missing:
        noun = "title" if media["titles"] == 1 else "titles"
        verb = "has" if len(missing) == 1 else "have"
        which = "" if missed.unreachable else ": " + _some([titles[str(did)] for did in missing])
        notes.append(f"{len(missing)} of {media['titles']} {noun} {verb} no audio, video or pages in this "
                     f"backup{which}.")
    if missed.unreadable:
        some = _some([_shown_name(name, titles) for name in missed.unreadable])
        files = "1 file could not be read and is" if len(missed.unreadable) == 1 else (
            f"{len(missed.unreadable)} files could not be read and are")
        notes.append(f"{files} not in this backup: {some}.")
    return {"media": media, "reached": not missed.unreachable, "note": " ".join(notes) or None}


def _sources_snapshot(dest: str, left_out):
    """src_store.backup_snapshot, except that with a `left_out` list a
    damaged sources.db gives None (noted in the list) instead of a copy:
    one the snapshot copied page for page, or one that made the snapshot
    itself fail (a damaged header, a damaged settings page). Any other
    failure, a busy file included, still raises."""
    if left_out is None:
        return src_store.backup_snapshot(dest)
    try:
        snap = src_store.backup_snapshot(dest)
    except OSError:
        if not sqlite_check.damaged(src_store.db_path()):
            raise
    else:
        if snap is None or not sqlite_check.damaged(snap):
            return snap   # None: there is no sources.db yet
    left_out.append("sources.db")
    return None


def write_backup_zip(dest: str, include_media: bool = True, manifest=None,
                     progress=None, should_cancel=None, left_out=None, report=None):
    """Writes a backup zip to `dest`: sanitized library.db and sources.db snapshots and,
    with include_media, every other library file except the excluded
    top-level entries (backups/, logs/, sign-ins, source profiles, extension
    token, source_cache/), the live database files, links (see _backup_files)
    and any `.env`. Without media it still has the small text files the
    databases don't hold (_title_text_files). `manifest`,
    if given, is called with the snapshot's path and returns bytes stored
    as manifest.json (so it describes exactly the database in the zip).
    `progress(fraction, message)`, if given, is called at most a few times a
    second while files are written. `should_cancel()`, if given, is checked
    between files; when true this raises background_jobs.JobCancelled (the
    caller removes the partial file). Returns the archive names of listed
    files that were gone by the time they were copied: one deleted mid-backup
    (a job's temp files, a cleanup) is skipped, never a failed backup, and so
    is one that can't be read. `report`, if given, is a dict that says what
    the zip lacks (see backup_report); it is filled before `manifest` is called.
    `left_out`, if given, is a list: a damaged sources.db snapshot is then
    left out of the zip and "sources.db" appended to it, so the library.db
    backup is still written (a restore refuses a damaged sources.db)."""
    library_dir = db.LIBRARY_DIR
    skip = {p + x for p in (db.DB_PATH, src_store.db_path()) for x in ("", "-wal", "-shm")}
    excluded = _backup_excluded_top_level()

    def check_cancel():
        if should_cancel is not None and should_cancel():
            raise background_jobs.JobCancelled()

    with storage.job_workdir("snapshot") as snapdir:
        snap = os.path.join(snapdir, "library.db")
        check_cancel()
        _sanitized_snapshot(snap)
        src_snap = _sources_snapshot(os.path.join(snapdir, "sources.db"), left_out)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            refused: list = []
            if include_media:
                if progress is not None:
                    progress(0.0, "Counting files...")
                files = _backup_files(library_dir, skip, excluded, refused)
                missed = MissedFiles(library_dir, refused)
                total_bytes = sum(size for _, _, size in files)
                done_bytes = 0
                last_report = 0.0
                for n, (full, arcname, size) in enumerate(files, 1):
                    check_cancel()
                    missed.add(zf, full, arcname)
                    done_bytes += size
                    now = time.monotonic()
                    if progress is not None and now - last_report >= _BACKUP_PROGRESS_INTERVAL:
                        last_report = now
                        frac = done_bytes / total_bytes if total_bytes else n / len(files)
                        progress(frac * _BACKUP_FILES_SHARE,
                                 f"Backing up ({n} of {len(files)} files)")
            else:
                texts = _title_text_files(library_dir, refused)
                missed = MissedFiles(library_dir, refused)
                for full, arcname in texts:
                    missed.add(zf, full, arcname)
            check_cancel()
            if missed.unreadable or missed.unreachable:
                # The note on screen names only the first few.
                log.warning("Backup: could not read %s",
                            ", ".join((missed.unreachable + missed.unreadable)[:_LOGGED_NAMES]))
            if report is not None:
                report.update(backup_report(snap, zf.namelist(), missed, include_media))
            if progress is not None:
                progress(_BACKUP_FILES_SHARE, "Writing database snapshot...")
            zf.write(snap, "library.db")
            if src_snap:
                zf.write(src_snap, "sources.db")
            if manifest is not None:
                zf.writestr("manifest.json", manifest(snap))
    return missed.removed


def _check_backup_zip(path: str, on_read=None):
    """Raises OSError unless the zip at `path` passes what a restore and the
    auto backup check: the restore's zip checks (CRCs, unsafe or encrypted
    members), a sound library.db and, when present, a sound sources.db, which
    a restore would refuse. Runs on the partial file, before it is named as a
    backup, so a failed check only ever removes that file. `on_read` is
    validate_backup_file's progress and cancel hook."""
    # Imported here: both modules import this one.
    from services import auto_backup_files as abf
    from services import library_backup_restore_service as lbr
    try:
        lbr.validate_backup_file(path, check_disk=False, check_limits=False, on_read=on_read)
        with zipfile.ZipFile(path) as zf, storage.job_workdir("backup_check") as tmp:
            abf.extract_db(zf, tmp)
            if "sources.db" in zf.namelist():
                abf._check_sources_db(zf, tmp)
    except (InvalidInputError, zipfile.BadZipFile, KeyError, EOFError, zlib.error):
        raise OSError("backup zip is damaged") from None


def _backup_job(job_id):
    background_jobs.update_progress(job_id, 0.0, "Copying the database...")
    skipped, left_out = [], []
    report: dict = {}

    def write(dest):
        skipped.extend(write_backup_zip(
            dest,
            progress=lambda frac, msg: background_jobs.update_progress(job_id, frac, msg),
            should_cancel=lambda: background_jobs.is_cancel_requested(job_id),
            left_out=left_out, report=report))
        background_jobs.update_progress(job_id, _BACKUP_FILES_SHARE, "Checking the backup...")
        last_report = 0.0

        def checked(done, total):
            nonlocal last_report
            if background_jobs.is_cancel_requested(job_id):
                raise background_jobs.JobCancelled()
            now = time.monotonic()
            if total and now - last_report >= _BACKUP_PROGRESS_INTERVAL:
                last_report = now
                background_jobs.update_progress(
                    job_id, _BACKUP_FILES_SHARE + (1 - _BACKUP_FILES_SHARE) * done / total,
                    f"Checking the backup ({done * 100 // total}%)...")
        try:
            _check_backup_zip(dest, on_read=checked)
        except OSError:
            # Not "could not be written": the zip was written, and a damaged
            # one is removed here rather than kept as a backup.
            raise RuntimeError(BACKUP_CHECK_FAILED) from None

    name, size = _write_artifact("backup", ".zip", "The backup could not be written.", write)
    note = joined_notes(removed_note(len(skipped)), report.get("note"),
                        SOURCES_LEFT_OUT if left_out else None)
    background_jobs.set_result(job_id, {"name": name, "size": size, "skipped_count": len(skipped),
                                        **({"note": note} if note else {})})
    background_jobs.update_progress(job_id, 1.0, joined_notes("Backup ready.", note))


def removed_note(skipped: int):
    """How many files write_backup_zip found gone, or None."""
    if not skipped:
        return None
    return ("1 file was removed while it ran and is not in it." if skipped == 1 else
            f"{skipped} files were removed while it ran and are not in it.")


def joined_notes(*notes) -> str:
    return " ".join(note for note in notes if note)


def start_backup() -> dict:
    """Job: full library backup zip (database snapshot + media)."""
    refuse_during_maintenance("backup")
    _refuse_duplicate(BACKUP_JOB_ID, "backup")
    if not job_launch.start_job(BACKUP_JOB_ID, _backup_job, BACKUP_JOB_ID,
                                     description="Library backup", line_fields=()):
        raise ConflictError("A backup is already running.")
    return {"job_id": BACKUP_JOB_ID}


def _database_backup_job(job_id):
    left_out: list = []
    report: dict = {}

    def write(dest):
        write_backup_zip(dest, include_media=False, left_out=left_out, report=report)
        try:
            _check_backup_zip(dest)
        except OSError:
            raise RuntimeError(BACKUP_CHECK_FAILED) from None

    name, size = _write_artifact("database", ".zip", "The database backup could not be written.", write)
    note = joined_notes(report.get("note"), SOURCES_LEFT_OUT if left_out else None)
    background_jobs.set_result(job_id, {"name": name, "size": size, **({"note": note} if note else {})})
    background_jobs.update_progress(job_id, 1.0, joined_notes("Database backup ready.", note))


def start_database_backup() -> dict:
    """Job: database-only backup (fast, small): the same zip an automatic
    database-only copy is, which Restore accepts, without a manifest. Fetch
    it with admin_artifact_path("database")."""
    refuse_during_maintenance("database backup")
    _refuse_duplicate(DATABASE_BACKUP_JOB_ID, "database backup")
    if not job_launch.start_job(DATABASE_BACKUP_JOB_ID, _database_backup_job,
                                     DATABASE_BACKUP_JOB_ID, description="Database backup",
                                     line_fields=()):
        raise ConflictError("A database backup is already running.")
    return {"job_id": DATABASE_BACKUP_JOB_ID}
