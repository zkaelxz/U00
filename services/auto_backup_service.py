"""
services/auto_backup_service.py -- an opt-in automatic backup that keeps a
few rotating copies. This module runs it: saving settings, the backup job,
the scheduled due-check, deleting copies, and listing the dramas in a copy.

- Each successful run writes a NEW copy (see auto_backup_files for how it is
  written, checked and placed) with library_admin_service.write_backup_zip --
  the same writer as the manual backup. Only after the copy is in place are
  old copies pruned (auto_backup_copies holds the ownership and retention
  rules). A failed backup or failed check never deletes anything; nor does a
  run skipped for want of free space (services/backup_space_check.py).
- The due-check (check_and_run) runs at API startup and hourly from the
  API's existing background poller (api/background.py). A scheduled run
  never starts while any job runs or a restore/maintenance holds the
  library; it is simply tried again at the next check.
- Restoring one drama from a copy is services/drama_restore_service.py,
  which imports this module (never the reverse).

No result or error message carries a filesystem path (copies are named by
file name only), except the folder setting the owner typed themselves (all
routes are local_only).
No FastAPI import.
"""

import contextlib
import logging
import os
import tempfile
import threading
import time

import background_jobs
from jobs import job_launch
import db
import storage
from db import fsync_dir as _fsync_dir
from services import backup_space_check as space
from services import library_admin_service as las
from services import library_backup_service as lbs
from services.auto_backup_copies import (_MANAGED, _MAX_COPY_NAME_LEN, _NO_COPY, _NO_SNAPSHOT, _classify,
                                         _identity, _identity_info, _keep_last_sources_copy,
                                         _list_copies, _pick_copy, _prune, _record_copy, preview_doomed,
                                         _snapshot_lock, snapshot_info)
from services.auto_backup_files import (_fsync_file, _manifest_bytes, _move_copies,
                                        _place_copy, _verify_snapshot)
from services.auto_backup_settings import (FREQUENCIES, KEEP_COPIES_MAX, KEEP_COPIES_MIN, SETTINGS_KEY, _check_folder, _get_state,
                                           _iso, _now, _parse, _target_dir, _update_state,
                                           folder_path, folder_refusal, get_settings, is_due,
                                           last_media_at, next_run_at, problem,
                                           same_drive_as_library, same_drive_note_due)
from services import auto_backup_settings as abt
from lib.errors import ConflictError, InvalidInputError, NotFoundError

log = logging.getLogger(__name__)

JOB_ID = las.AUTO_BACKUP_JOB_ID


CHECK_INTERVAL_SECONDS = 3600.0


RESTORE_CONFIRM_TEXT = "RESTORE"


DELETE_CONFIRM_TEXT = "DELETE"


_UNMANAGED = ("That copy isn't managed by this library (another library's, one made before "
              "copies were tagged, or one that can't be read). Confirm deleting it "
              "explicitly.")


_FAILED = "The backup could not be written; the existing copies were kept."
# Shown with a copy written without sources.db (write_backup_zip's left_out).
SOURCES_LEFT_OUT = ("sources.db was damaged and is not in this copy; the newest copy that "
                    "has it is kept until you delete it.")


_CHECK_FAILED = "The automatic backup check failed, so no backup was started."


_last_check = None          # time.monotonic() of the last periodic check


_tick_lock = threading.Lock()


def keep_preview(keep_copies: int) -> dict:
    """What a limit of `keep_copies` (0 = the standard rule) would delete at
    the next backup: {"keep_copies", "would_delete": [{name, created_at, size}]}."""
    _check_keep_copies(keep_copies)
    return {"keep_copies": keep_copies, "would_delete": preview_doomed(keep_copies or None)}


def _check_keep_copies(value) -> None:
    if type(value) is not int or not (value == 0 or KEEP_COPIES_MIN <= value <= KEEP_COPIES_MAX):
        raise InvalidInputError(
            f"Keep between {KEEP_COPIES_MIN} and {KEEP_COPIES_MAX} copies, or 0 for the standard rule.")


def set_settings(enabled=None, frequency=None, include_media=None, folder=None,
                 keep_copies=None, confirm_delete=False) -> dict:
    """Updates the given fields (None = unchanged) and returns
    settings_overview(). A new keep_copies that would delete copies at the
    next backup is refused until confirm_delete is true, so the owner has
    seen the list (keep_preview) first."""
    if enabled is not None and not isinstance(enabled, bool):
        raise InvalidInputError("enabled must be true or false.")
    if frequency is not None and frequency not in FREQUENCIES:
        raise InvalidInputError("Unknown frequency.", details={"allowed": list(FREQUENCIES)})
    if include_media is not None and not isinstance(include_media, bool):
        raise InvalidInputError("include_media must be true or false.")
    if keep_copies is not None:
        _check_keep_copies(keep_copies)
    if folder is not None:
        folder = _check_folder(folder)
    moving = folder is not None and folder != get_settings()["folder"]
    guard = contextlib.nullcontext()
    if moving:
        # A folder move is refused while a whole-library restore, bulk
        # delete or storage cleanup holds the library, and holds off a
        # restore until it ends.
        las.refuse_during_maintenance("backup folder change")
        guard = las.maintenance("changing the backup folder")
    # One hold for the read, the running-job check, a folder move and the
    # save: two concurrent saves can't drop each other's fields, and a
    # backup can't start in between and write to the old folder (_start
    # takes the same lock).
    with guard, _snapshot_lock:
        current = get_settings()
        if keep_copies is not None and keep_copies != current["keep_copies"] and not confirm_delete:
            doomed = preview_doomed(keep_copies or None, lock_held=True)
            if doomed:
                raise ConflictError(
                    "Keeping fewer copies deletes older ones at the next backup.",
                    details={"reason": "confirm_delete", "would_delete": doomed})
        for key, value in (("enabled", enabled), ("frequency", frequency),
                           ("include_media", include_media), ("keep_copies", keep_copies)):
            if value is not None:
                current[key] = value
        if folder is not None and folder != current["folder"]:
            if not moving:
                raise ConflictError("The backup settings changed meanwhile; try again.")
            if job_running():
                raise ConflictError("A backup is running -- change the folder when it "
                                    "finishes.")
            _move_copies(current["folder"], folder)
            current["folder"] = folder
        db.set_app_setting(SETTINGS_KEY, current)
    # Not under the lock: snapshot_info takes it and it isn't reentrant.
    return settings_overview()


def settings_overview() -> dict:
    settings = get_settings()
    state = _get_state()
    nxt = next_run_at(settings, state)
    last_media = last_media_at(state)
    return {**settings,
            "keep_copies": settings["keep_copies"],
            "frequencies": list(FREQUENCIES),
            "folder_problem": folder_refusal(settings["folder"]),
            "last_run_at": state.get("last_success_at"),
            "last_media_run_at": _iso(last_media) if last_media else None,
            "last_attempt_at": state.get("last_attempt_at"),
            "last_error": state.get("last_error"),
            "last_note": lbs.joined_notes(
                SOURCES_LEFT_OUT if state.get("last_sources_left_out") else None,
                state.get("last_text_note")) or None,
            "media_note": state.get("last_media_note"),
            "next_run_at": _iso(nxt) if nxt else None,
            "running": job_running(),
            "same_drive_as_library": same_drive_as_library(settings["folder"]),
            "problem": problem(settings, state) or _same_drive_problem(settings),
            "copies": snapshot_info()["copies"]}


def _same_drive_problem(settings: dict):
    return "same_drive" if same_drive_note_due(settings) else None


def dismiss_same_drive_note() -> dict:
    """The owner has seen the note; it never shows again."""
    abt.dismiss_same_drive_note()
    return settings_overview()


def job_running() -> bool:
    job = background_jobs.get_status(JOB_ID)
    return bool(job and job.get("status") in ("running", "queued"))


class _NotStarted(Exception):
    """Nothing was written; the text says why, for the owner."""


def _record_success(now, include_media: bool, size: int, sources_left_out: bool, report: dict):
    started, note = _iso(now), report["note"]
    # Written by every run, so an older app's state gets its own date for media too.
    counted = now if include_media and report["reached"] else last_media_at(_get_state())
    media = {"last_media_success_at": _iso(counted) if counted else None}
    if include_media:
        media.update(last_media_attempt_at=started, last_media_note=note,
                     last_media_whole=report["media"]["whole"])
    _update_state(last_success_at=started, last_error=None, last_copy_size=size,
                  last_copy_kind=space.copy_kind(include_media),
                  last_sources_left_out=sources_left_out,
                  last_out_of_reach=not report["reached"],
                  last_text_note=None if include_media else note, **media)


def _backup_job(job_id, include_media: bool, scheduled: bool = False):
    now = _now()
    started = _iso(now)
    _update_state(last_attempt_at=started)
    tmp = None
    try:
        refusal = folder_refusal(get_settings()["folder"])
        if refusal:
            raise _NotStarted(refusal)
        target = _target_dir(create=True)
        if not space.has_room(target, include_media, _get_state()):
            raise _NotStarted(space.LOW_SPACE)
        fd, tmp = tempfile.mkstemp(prefix=".baihe_snapshot.partial-", suffix=".zip",
                                   dir=target)
        os.close(fd)
        # The next number above both the stored one and every copy with
        # this library's id already in the folder, so a sequence rolled
        # back by a hand-restored library.db can't reuse a number. A copy
        # numbered above the stored counter means someone else writes with
        # this id (a hand-copied library on another PC) or the counter was
        # rolled back: this run prunes nothing (see below).
        with _snapshot_lock:
            ident = _identity_info()
            floor = max((e["sequence"] for e in _classify(target, ident) if e["same_id"]),
                        default=0)
            foreign_above = floor > ident["sequence"]
            owner = _identity(bump_from=floor)
        background_jobs.update_progress(job_id, 0.1, "Writing the backup...")
        left_out: list = []
        report: dict = {}
        skipped = lbs.write_backup_zip(tmp, include_media=include_media,
                                       manifest=lambda snap: _manifest_bytes(
                                           snap, include_media, owner, bool(left_out), report),
                                       should_cancel=lambda: background_jobs.is_cancel_requested(
                                           job_id),
                                       left_out=left_out, report=report)
        background_jobs.update_progress(job_id, 0.8, "Checking the backup...")
        _verify_snapshot(tmp)
        # On disk before any old copy is deleted: a power cut must not
        # leave an empty new copy and no old ones.
        _fsync_file(tmp)
        with _snapshot_lock:
            final = _place_copy(tmp, target, now)
            tmp = None
            size = os.path.getsize(final)
            # Only now, with the new copy validated and in place (a failed
            # directory flush or record skips the rotation, never the
            # backup; an unrecorded copy is only unmanaged).
            try:
                _record_copy(owner[1], os.path.basename(final),
                             {c["name"] for c in _list_copies(target)})
                _fsync_dir(target)
                if left_out:
                    # Before any prune: if marking fails, nothing is deleted.
                    _keep_last_sources_copy(target, os.path.basename(final))
                    log.warning("Automatic backup: sources.db is damaged and was left out of "
                                "the copy")
                if foreign_above:
                    log.warning("Automatic backup: the backup folder has a copy with this "
                                "library's id (%s) numbered above its own counter (another "
                                "PC using a copy of this library, or a library.db restored "
                                "by hand); no old copies were deleted this time", owner[0])
                else:
                    _prune(target, os.path.basename(final))
            except Exception as exc:
                log.warning("Could not rotate the automatic backup copies: %s",
                            type(exc).__name__)
    except background_jobs.JobCancelled:
        # A cancel is not a failure: no error is recorded, and the finally
        # below removes the partial archive. A scheduled run the user
        # cancelled backs off as after a failure, or a long one would restart
        # hourly; one stopped by closing Baihe, or a "Back up now", doesn't.
        if scheduled and not job_launch.is_stopping():
            _update_state(last_cancelled_at=started)
        raise
    except Exception as exc:
        error = str(exc) if isinstance(exc, _NotStarted) else _FAILED
        log.warning("Automatic backup failed: %s", type(exc).__name__)
        _update_state(last_error=error)
        raise RuntimeError(error) from None
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.remove(tmp)
    sources_left_out = bool(left_out)
    _record_success(now, include_media, size, sources_left_out, report)
    background_jobs.set_result(job_id, {"size": size, "kind": space.copy_kind(include_media),
                                        "skipped_count": len(skipped),
                                        "sources_left_out": sources_left_out})
    background_jobs.update_progress(job_id, 1.0, lbs.joined_notes(
        "Backup ready.", lbs.removed_note(len(skipped)), report["note"],
        SOURCES_LEFT_OUT if sources_left_out else None))


def _start(include_media: bool, scheduled: bool = False) -> bool:
    # Under _snapshot_lock so a folder change can't slip between its
    # running-job check and its save (see set_settings).
    with _snapshot_lock:
        return job_launch.start_job(JOB_ID, _backup_job, JOB_ID, include_media, scheduled,
                                         description="Automatic backup", line_fields=())


def start_now(replace: bool = False, include_media=None) -> dict:
    """"Back up now": writes a new copy, then rotates the old ones.
    include_media defaults to the setting. replace is still accepted from
    older clients and ignored: a new copy never replaces an existing one."""
    if not isinstance(replace, bool):
        raise InvalidInputError("replace must be true or false.")
    if include_media is None:
        include_media = get_settings()["include_media"]
    elif not isinstance(include_media, bool):
        raise InvalidInputError("include_media must be true or false.")
    las.refuse_during_maintenance("backup")
    if job_launch.exclusive_active():
        raise ConflictError("A restore is in progress; the backup can start when it finishes.")
    if job_running():
        raise ConflictError("A backup is already running.")
    if not _start(include_media):
        raise ConflictError("A backup is already running.")
    return {"job_id": JOB_ID}


def check_and_run(now=None) -> str:
    """The scheduled due-check. Returns "disabled", "not_due", "busy" (a job,
    restore or maintenance is in progress; tried again at the next check),
    "started" or "error" (the check itself failed; recorded as last_error
    so the settings page shows it). Never raises."""
    try:
        settings = get_settings()
        if not settings["enabled"]:
            return "disabled"
        if not is_due(now=now, settings=settings):
            return "not_due"
        if (job_launch.maintenance_active() or job_launch.exclusive_active()
                or las.any_job_running()):
            return "busy"
        return "started" if _start(settings["include_media"], scheduled=True) else "busy"
    except Exception as exc:
        log.warning("Automatic backup check failed: %s", type(exc).__name__)
        with contextlib.suppress(Exception):
            _update_state(last_error=_CHECK_FAILED)
        return "error"


def periodic_tick(interval: float | None = None) -> bool:
    """Called by the API's background poller; runs check_and_run at most
    once per `interval` seconds (hourly). Returns True when it checked."""
    global _last_check
    interval = CHECK_INTERVAL_SECONDS if interval is None else interval
    with _tick_lock:
        now = time.monotonic()
        if _last_check is not None and now - _last_check < interval:
            return False
        _last_check = now
    check_and_run()
    return True


STALE_LEFTOVER_SECONDS = 24 * 3600
# With no job running in any process, a partial file has no writer. This long (not zero) so a
# backup started in the moments the sweep runs keeps the file it is writing.
ORPHAN_PARTIAL_SECONDS = 90


def cleanup_stale_leftovers(max_age: float = STALE_LEFTOVER_SECONDS, now: float | None = None) -> int:
    """Startup sweep: partial snapshot files (".baihe_snapshot.partial-*")
    in the backup folder, partial manual backups and exports (".partial_*"
    in backups/ and its subfolders) and restore staging folders from older versions
    ("dramas/.restoring-*") left by a process that was killed mid-way,
    once older than a day (the partial files, once older than 90 s when no job
    runs in any process), plus the leftovers of interrupted imports and
    restores (db.recover_media_imports: any age once journalled, but never
    one whose import holds its lock). Symlinks are left alone. Never
    raises."""
    now = time.time() if now is None else now
    removed = db.recover_media_imports(max_age, now)["settled"]
    # A crash leaves a partial file of hundreds of MB; waiting a day for it to go would leak
    # that disk space for as long as the service stays up.
    try:
        idle = not las.any_job_running()
    except Exception:
        idle = False   # not knowing means a job may be writing: keep the slow rule
    partial_age = min(max_age, ORPHAN_PARTIAL_SECONDS) if idle else max_age
    targets = [(db.DRAMAS_DIR, ".restoring-", True, max_age)]
    folder = get_settings()["folder"]
    # A folder that looks like another library's may hold a copy that library is writing.
    if not folder_refusal(folder):
        targets.append((folder_path(folder), ".baihe_snapshot.partial-", False, partial_age))
    targets += [(os.path.join(db.LIBRARY_DIR, *sub), ".partial_", False, partial_age)
                for sub in las.ARTIFACT_SUBDIRS.values()]
    for folder, prefix, is_dir, age in targets:
        # realpath: a backup or dramas folder behind a link is still swept.
        removed += storage._sweep_folder(
            os.path.realpath(folder),
            lambda name, path, prefix=prefix, is_dir=is_dir: (
                name.startswith(prefix) and os.path.isdir(path) == is_dir),
            age, now, set(), False)["removed"]
    return removed


def delete_snapshot(confirm=False, confirm_text="", snapshot=None, all_copies=False,
                    include_unmanaged=False) -> dict:
    """Deletes the copy named `snapshot` (matched against the folder's
    listing), or every managed copy with all_copies=True -- exactly one of
    the two, so a request that lost its name can't delete everything. An
    unmanaged copy (see _classify) is deleted only with
    include_unmanaged=True: by name, or with all_copies as well. Needs
    confirm=True and confirm_text "DELETE". Returns {deleted, count,
    kept_unmanaged} (the unmanaged copies left in place)."""
    las.require_confirm(confirm, confirm_text, DELETE_CONFIRM_TEXT, "Deleting the snapshot")
    if not isinstance(all_copies, bool):
        raise InvalidInputError("all must be true or false.")
    if not isinstance(include_unmanaged, bool):
        raise InvalidInputError("include_unmanaged must be true or false.")
    if (snapshot is None) == (not all_copies):
        raise InvalidInputError("Name one backup copy to delete, or ask for all of them.")
    if snapshot is not None and (not isinstance(snapshot, str) or not snapshot
                                 or len(snapshot) > _MAX_COPY_NAME_LEN):
        raise InvalidInputError("A backup copy is named by its file name.")
    if job_running():
        raise ConflictError("A backup is running -- wait for it to finish.")
    # Refused while a whole-library restore, bulk delete or storage cleanup
    # holds the library, and holds off a restore until it ends.
    las.refuse_during_maintenance("deletion of backup copies")
    with las.maintenance("deleting backup copies"), _snapshot_lock:
        entries = _classify(_target_dir(create=False))
        left = 0
        if snapshot is not None:
            copies = [c for c in entries if c["name"] == snapshot]
            if not copies:
                raise NotFoundError(_NO_COPY)
            if copies[0]["owner"] not in _MANAGED and not include_unmanaged:
                raise ConflictError(_UNMANAGED, details={"reason": "unmanaged"})
        elif not entries:
            raise NotFoundError(_NO_SNAPSHOT)
        else:
            copies = [c for c in entries if include_unmanaged or c["owner"] in _MANAGED]
            left = len(entries) - len(copies)
            if not copies:
                raise NotFoundError("None of the copies in the backup folder are managed by "
                                    "this library; nothing was deleted.")
        count, failed = 0, 0
        for copy in copies:
            try:
                os.remove(copy["path"])
                count += 1
            except OSError:
                failed += 1
        if failed:
            raise ConflictError("A backup copy could not be deleted; is it open somewhere?",
                               details={"deleted": count, "not_deleted": failed})
    return {"deleted": True, "count": count, "kept_unmanaged": left}


def list_snapshot_dramas(snapshot=None) -> dict:
    """The dramas inside a copy (the one named `snapshot`, else the newest
    readable one), from its manifest, each with exists_now (its id is in
    use, so a restore makes a new drama)."""
    with _snapshot_lock:
        copy, manifest = _pick_copy(snapshot)
    live = {d["id"] for d in db.list_dramas()}
    out = []
    for d in manifest["dramas"]:
        if not isinstance(d, dict) or not isinstance(d.get("id"), int):
            continue
        out.append({"id": d["id"], "title": str(d.get("title") or "")[:300],
                    "media_type": str(d.get("media_type") or "")[:40],
                    "line_count": d.get("line_count") if isinstance(d.get("line_count"), int)
                    else 0,
                    "exists_now": d["id"] in live})
    created = _parse(manifest.get("created_at")) or copy["at"]
    return {"name": copy["name"], "created_at": _iso(created),
            "kind": manifest["kind"], "dramas": out}
