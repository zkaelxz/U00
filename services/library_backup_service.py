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

import os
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
from services import export_service, keep_original_service, vdb_names_service
from services import library_translated_guard
from services import library_restore_service as lrs
from services.library_admin_service import (BACKUP_JOB_ID, DATABASE_BACKUP_JOB_ID, EXPORT_JOB_ID,
                                            _artifact_dir, _check_ids, _refuse_duplicate,
                                            _timestamp, has_disk_room, refuse_during_maintenance)
from lib.errors import ConflictError, InvalidInputError
from sources import store as src_store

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
    import sqlite3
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


def _backup_files(library_dir: str, skip: set, excluded: tuple) -> list:
    """(full path, archive name, size) for every media file a backup holds,
    in the order the zip is written."""
    found = []
    for root, dirs, files in os.walk(library_dir, topdown=True):
        if root == library_dir:
            dirs[:] = [d for d in dirs if d not in excluded]
            files = [f for f in files if f not in excluded]
        for fname in files:
            full = os.path.join(root, fname)
            if (full in skip or fname in (".env", novel_text.CHAPTER_MOVE_LOCK_FILENAME)
                    or os.path.islink(full)):
                continue
            try:
                size = os.path.getsize(full)
            except OSError:
                size = 0
            found.append((full, os.path.relpath(full, library_dir), size))
    return found


def _chapter_manifests(library_dir: str) -> list:
    """(full path, archive name) of each comic title's chapters.json. They hold the
    chapter grouping that the pages alone can't give back, so a database-only backup
    keeps them: they are a few KB each and the media is what that backup leaves out."""
    found = []
    dramas = os.path.join(library_dir, "dramas")
    try:
        names = os.listdir(dramas)
    except OSError:
        return found
    for name in names:
        # Only a real title folder: a folder mid-deletion or a hand-made copy is not one.
        if not (name.isascii() and name.isdigit() and str(int(name)) == name):
            continue
        if os.path.islink(os.path.join(dramas, name)):
            continue
        full = os.path.join(dramas, name, comic_chapters.MANIFEST_NAME)
        if os.path.isfile(full) and not os.path.islink(full):
            found.append((full, os.path.relpath(full, library_dir)))
    return found


# Share of the progress bar the file copy uses; the rest is the database
# snapshot and manifest, which are written last.
_BACKUP_FILES_SHARE = 0.95
BACKUP_CHECK_FAILED = ("The backup failed its check, so it was removed. Earlier backups are "
                       "as they were.")
SOURCES_LEFT_OUT = "sources.db (followed series and source settings) is damaged, so it is not in this backup."
_BACKUP_PROGRESS_INTERVAL = 0.25
# Already compressed: deflate costs CPU time on these (about 34 minutes for 100 GB on one
# core) and makes them no smaller. The database, text and wav files still shrink.
_STORED_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".zip", ".cbz", ".epub", ".7z", ".gz"})


def backup_compress_type(arcname: str) -> int:
    return (zipfile.ZIP_STORED if os.path.splitext(arcname)[1].lower() in _STORED_SUFFIXES
            else zipfile.ZIP_DEFLATED)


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
                     progress=None, should_cancel=None, left_out=None):
    """Writes a backup zip to `dest`: sanitized library.db and sources.db snapshots and,
    with include_media, every other library file except the excluded
    top-level entries (backups/, logs/, sign-ins, source profiles, extension
    token, source_cache/), the live database files, symlinks and any `.env`. `manifest`,
    if given, is called with the snapshot's path and returns bytes stored
    as manifest.json (so it describes exactly the database in the zip).
    `progress(fraction, message)`, if given, is called at most a few times a
    second while files are written. `should_cancel()`, if given, is checked
    between files; when true this raises background_jobs.JobCancelled (the
    caller removes the partial file). Returns the archive names of listed
    files that were gone by the time they were copied: one deleted mid-backup
    (a job's temp files, a cleanup) is skipped, never a failed backup.
    `left_out`, if given, is a list: a damaged sources.db snapshot is then
    left out of the zip and "sources.db" appended to it, so the library.db
    backup is still written (a restore refuses a damaged sources.db)."""
    library_dir = db.LIBRARY_DIR
    skip = {p + x for p in (db.DB_PATH, src_store.db_path()) for x in ("", "-wal", "-shm")}
    excluded = _backup_excluded_top_level()

    def check_cancel():
        if should_cancel is not None and should_cancel():
            raise background_jobs.JobCancelled()

    skipped = []
    with storage.job_workdir("snapshot") as snapdir:
        snap = os.path.join(snapdir, "library.db")
        check_cancel()
        _sanitized_snapshot(snap)
        src_snap = _sources_snapshot(os.path.join(snapdir, "sources.db"), left_out)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            if include_media:
                if progress is not None:
                    progress(0.0, "Counting files...")
                files = _backup_files(library_dir, skip, excluded)
                total_bytes = sum(size for _, _, size in files)
                done_bytes = 0
                last_report = 0.0
                for n, (full, arcname, size) in enumerate(files, 1):
                    check_cancel()
                    try:
                        zf.write(full, arcname, compress_type=backup_compress_type(arcname))
                    except FileNotFoundError:
                        skipped.append(arcname)
                    done_bytes += size
                    now = time.monotonic()
                    if progress is not None and now - last_report >= _BACKUP_PROGRESS_INTERVAL:
                        last_report = now
                        frac = done_bytes / total_bytes if total_bytes else n / len(files)
                        progress(frac * _BACKUP_FILES_SHARE,
                                 f"Backing up ({n} of {len(files)} files)")
            else:
                for full, arcname in _chapter_manifests(library_dir):
                    try:
                        zf.write(full, arcname)
                    except FileNotFoundError:
                        skipped.append(arcname)
            check_cancel()
            if progress is not None:
                progress(_BACKUP_FILES_SHARE, "Writing database snapshot...")
            zf.write(snap, "library.db")
            if src_snap:
                zf.write(src_snap, "sources.db")
            if manifest is not None:
                zf.writestr("manifest.json", manifest(snap))
    return skipped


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

    def write(dest):
        skipped.extend(write_backup_zip(
            dest,
            progress=lambda frac, msg: background_jobs.update_progress(job_id, frac, msg),
            should_cancel=lambda: background_jobs.is_cancel_requested(job_id),
            left_out=left_out))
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
    background_jobs.set_result(job_id, {"name": name, "size": size, "skipped_count": len(skipped)})
    done = skipped_note("Backup ready.", len(skipped))
    background_jobs.update_progress(job_id, 1.0, f"{done} {SOURCES_LEFT_OUT}" if left_out else done)


def skipped_note(message: str, skipped: int) -> str:
    """`message`, plus how many files write_backup_zip had to skip."""
    if not skipped:
        return message
    files = "1 file was" if skipped == 1 else f"{skipped} files were"
    return f"{message} {files} removed while it ran and is not in it."


def start_backup() -> dict:
    """Job: full library backup zip (database snapshot + media)."""
    refuse_during_maintenance("backup")
    _refuse_duplicate(BACKUP_JOB_ID, "backup")
    if not job_launch.start_job(BACKUP_JOB_ID, _backup_job, BACKUP_JOB_ID,
                                     description="Library backup", line_fields=()):
        raise ConflictError("A backup is already running.")
    return {"job_id": BACKUP_JOB_ID}


def _database_backup_job(job_id):
    name, size = _write_artifact("database", ".db", "The database backup could not be written.",
                                 _sanitized_snapshot)
    background_jobs.set_result(job_id, {"name": name, "size": size})
    background_jobs.update_progress(job_id, 1.0, "Database backup ready.")


def start_database_backup() -> dict:
    """Job: database-only backup (fast, small): one consistent library.db snapshot, auth sessions removed,
    no media. Fetch it with admin_artifact_path("database")."""
    refuse_during_maintenance("database backup")
    _refuse_duplicate(DATABASE_BACKUP_JOB_ID, "database backup")
    if not job_launch.start_job(DATABASE_BACKUP_JOB_ID, _database_backup_job,
                                     DATABASE_BACKUP_JOB_ID, description="Database backup",
                                     line_fields=()):
        raise ConflictError("A database backup is already running.")
    return {"job_id": DATABASE_BACKUP_JOB_ID}
