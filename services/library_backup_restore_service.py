"""
services/library_backup_restore_service.py -- restore of a library backup:
what a chosen file holds (check_backup), the checks run before anything is
touched (validate_backup_zip / validate_backup_file) and restore_backup,
which replaces the whole library.

Routes: api/routers/library_admin_routes.py. Rules this module keeps:
  - Restore refuses while ANY job runs, in this process or (via fresh
    job_records rows) another one, holds background_jobs' exclusive lock so no
    job starts meanwhile, and re-checks right before the folder swap.
  - A restore never takes sign-in state from the upload: the current
    users/permissions/audit tables, sources settings, backups/, browser
    profiles, source profiles and extension token are kept, and every
    session is revoked.

No FastAPI import.
"""

import contextlib
import datetime
import io
import json
import logging
import os
import shutil
import sqlite3
import zipfile
import zlib

try:
    import lzma
except ImportError:     # Python built without it: zipfile then refuses such an entry itself
    lzma = None

from jobs import job_launch, job_runner
import db
import storage
from engine_backends import echo
from services import (developer_mode_service, auth_service, confidence_backfill_service,
                      pc_profile_service)
from services import library_copy_media, library_restore_sql
from services import library_restore_service as lrs
from services.library_admin_service import (RESTORE_CONFIRM_TEXT, any_job_running, has_disk_room,
                                            require_confirm)
from services.library_backup_service import _backup_excluded_top_level
from services.library_restore_sql import _unsafe_member
from lib.errors import ConflictError, InvalidInputError, ServiceError

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# restore
# --------------------------------------------------------------------------

_BAD_ZIP = "This file is not a valid Baihe library backup."
_CRC_CHUNK = 1024 * 1024
_BUSY = ("A background job is running -- wait for it to finish or cancel it before "
         "restoring.")

# Restore-specific limits for an uploaded (network) zip, on top of
# library_restore_service's generous guardrails: expanded total at
# most max(factor x upload size, 2 x current library size, 1 GiB)
# and enough free disk for the expanded total plus a margin before
# anything is extracted. The member count is the restore's own: a lower
# one here refused the backups this app makes of a large library.
RESTORE_MAX_MEMBERS = lrs.MAX_RESTORE_MEMBERS
_RESTORE_EXPANSION_FACTOR = 10
_RESTORE_MIN_TOTAL_BYTES = 1024 ** 3


def _library_size() -> int:
    """Bytes under LIBRARY_DIR, not counting the entries a backup skips."""
    excluded = _backup_excluded_top_level()
    root_dir = db.LIBRARY_DIR
    total = 0
    for root, dirs, files in os.walk(root_dir, topdown=True):
        if root == root_dir:
            dirs[:] = [d for d in dirs if d not in excluded]
        for fname in files:
            full = os.path.join(root, fname)
            try:
                if not os.path.islink(full):
                    total += os.path.getsize(full)
            except OSError:
                continue
    return total


def _restore_total_cap(upload_size: int) -> int:
    return max(_RESTORE_EXPANSION_FACTOR * upload_size, 2 * _library_size(),
               _RESTORE_MIN_TOTAL_BYTES)


def validate_backup_zip(source, read_all: bool = True) -> None:
    """Every check restore runs before touching the library, on bytes or an
    open file: a real zip, library.db present, no
    absolute/traversal/symlink/encrypted member, within the upload limits
    and the tighter restore limits above (member count, expanded total,
    free disk), no corrupt member. Fixed-text InvalidInputError on failure
    (no member names or paths echoed). The library.db itself is checked with
    SQLite after extraction
    (library_restore_service.validate_staged_library_db). read_all=False
    skips the last check, which reads every byte."""
    fh = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    size = fh.seek(0, os.SEEK_END)
    if not size:
        raise InvalidInputError("Choose a backup file: a .zip, or the .db file Database only makes.")
    _validate_zip(fh, size, check_disk=True, read_all=read_all)


def validate_backup_file(path: str, check_disk: bool = True, check_limits: bool = True,
                         on_read=None) -> None:
    """validate_backup_zip for a zip on disk (read in place, never loaded
    whole into memory). check_disk=False skips the free-space check, for
    a backup that was just written rather than one about to be restored
    whole. check_limits=False skips the upload size/count caps (member
    count, per-member and expanded-total size) for the app's own snapshot,
    which can legitimately be larger than any upload; the structural
    checks (library.db present, no unsafe/symlink/encrypted member, CRCs)
    always run, and a caller extracting members must cap what it extracts.
    `on_read(done_bytes, total_bytes)`, if given, is called as the CRC pass
    reads the members, and may raise to stop it (a cancelled job)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            _validate_zip(fh, size, check_disk=check_disk, check_limits=check_limits,
                          on_read=on_read)
    except OSError:
        raise InvalidInputError(_BAD_ZIP) from None


def _read_every_member(zf: zipfile.ZipFile, infos, on_read) -> None:
    """What zf.testzip() checks (each member's CRC, which a read verifies),
    reporting as it goes: a full backup can be many GB, and testzip can't be
    followed or stopped. Raises BadZipFile on a bad CRC."""
    total = sum(i.file_size for i in infos)
    done = 0
    for info in infos:
        on_read(done, total)
        with zf.open(info) as fh:
            while chunk := fh.read(_CRC_CHUNK):
                done += len(chunk)
                on_read(done, total)


# What reading a damaged zip raises, beside a bzip2 entry's OSError without a number.
_DAMAGED_ZIP = (zipfile.BadZipFile, EOFError, ValueError, RuntimeError, zlib.error)
if lzma is not None:
    _DAMAGED_ZIP += (lzma.LZMAError,)


def _room_to_extract(infos, need: int) -> bool:
    """Where dramas is a link to another drive, a backup's media is extracted onto that drive
    (lrs._stage_linked_media), so its bytes are checked there and the rest on the library's."""
    home = os.path.dirname(os.path.abspath(db.LIBRARY_DIR))
    target = lrs.linked_media_target(db.LIBRARY_DIR)
    if target is not None:
        media = sum(i.file_size for i in infos if i.filename.replace("\\", "/").startswith("dramas/"))
        with contextlib.suppress(OSError):
            if os.stat(target).st_dev != os.stat(home).st_dev:
                return has_disk_room(home, need - media) and has_disk_room(os.path.dirname(target), media)
    return has_disk_room(home, need)


def _validate_zip(source, size: int, check_disk: bool, check_limits: bool = True,
                  on_read=None, read_all: bool = True) -> None:
    try:
        with zipfile.ZipFile(source) as zf:
            infos = zf.infolist()
            if check_limits and len(infos) > min(lrs.MAX_RESTORE_MEMBERS, RESTORE_MAX_MEMBERS):
                raise InvalidInputError("The backup has too many files; it looks corrupted "
                                        "or unsafe to extract.")
            if "library.db" not in zf.namelist():
                raise InvalidInputError(_BAD_ZIP + " (no library.db inside).")
            names = [n.replace("\\", "/").casefold() for n in zf.namelist()]
            if any(names.count(n) > 1 for n in lrs.DATABASES):
                # Windows ignores case: the last one extracted would win, not the one that was checked.
                raise InvalidInputError("The backup contains two databases with one name; it looks "
                                        "unsafe to restore.")
            total_cap = (min(lrs.MAX_RESTORE_TOTAL_BYTES, _restore_total_cap(size))
                         if check_limits else None)
            total = 0
            for info in infos:
                if _unsafe_member(info):
                    raise InvalidInputError("The backup contains an unsafe file path.")
                if info.flag_bits & 0x1:
                    raise InvalidInputError("The backup contains an encrypted file.")
                if check_limits and info.file_size > lrs.MAX_RESTORE_MEMBER_BYTES:
                    raise InvalidInputError("The backup contains a file that is too large; it "
                                            "looks corrupted or unsafe to extract.")
                total += info.file_size
                if total_cap is not None and total > total_cap:
                    raise InvalidInputError("The backup would expand too large; it looks "
                                            "corrupted or unsafe to extract.")
            # The rebuild writes a scratch copy and a fresh file of each
            # database beside the extracted one.
            rebuild = 2 * sum(i.file_size for i in infos if i.filename in lrs.DATABASES)
            if check_disk and not _room_to_extract(infos, total + rebuild):
                raise InvalidInputError(lrs.NO_DISK_ROOM)
            if on_read is not None:
                _read_every_member(zf, infos, on_read)
            elif read_all and zf.testzip() is not None:
                raise InvalidInputError("The backup zip is corrupted.")
    except _DAMAGED_ZIP:
        raise InvalidInputError(_BAD_ZIP) from None


@contextlib.contextmanager
def _plain_refusals():
    """What an unusable file raises, as an InvalidInputError that names no
    path or member."""
    try:
        yield
    except ServiceError:
        raise
    except _DAMAGED_ZIP as e:
        raise InvalidInputError(str(e) if str(e) in lrs.RESTORE_DB_ERRORS else _BAD_ZIP) from None
    except OSError as e:
        if e.errno is not None:     # the disk's trouble, not the file's
            raise
        raise InvalidInputError(_BAD_ZIP) from None


_MAX_MANIFEST_BYTES = 16 * 1024 * 1024


def _made_at(zf: zipfile.ZipFile, db_path: str) -> str | None:
    """When a backup was made, as ISO text: its manifest says (automatic
    copies), or the date on its library.db (Back up library). A bare database
    has neither; its newest job is the one that saved it."""
    with contextlib.suppress(KeyError, ValueError, TypeError, AttributeError, RecursionError):
        if zf.getinfo("manifest.json").file_size <= _MAX_MANIFEST_BYTES:
            return datetime.datetime.fromisoformat(json.loads(zf.read("manifest.json"))["created_at"]).isoformat()
    stamp = zf.getinfo("library.db").date_time
    with contextlib.suppress(ValueError):
        if stamp[0] > 1980:   # what zipfile writes when there is no date
            return datetime.datetime(*stamp).isoformat()
    with contextlib.suppress(sqlite3.Error, ValueError, TypeError, OverflowError, OSError), \
            contextlib.closing(sqlite3.connect(lrs._ro_uri(db_path) + "&immutable=1", uri=True)) as conn:
        [newest] = conn.execute("SELECT MAX(updated_at) FROM job_records").fetchone()
        return datetime.datetime.fromtimestamp(newest, datetime.timezone.utc).isoformat()
    return None


_NAMED_TITLES = 5


@contextlib.contextmanager
def _no_restore_now():
    """The check's temp folder is in the library: making it between a restore's two renames would
    put the library folder back in the way of the restored one."""
    if not job_launch.enter_maintenance():
        raise ConflictError("A restore is in progress. Try again when it finishes.")
    try:
        yield
    finally:
        job_launch.exit_maintenance()


def check_backup(source) -> dict:
    """What an uploaded backup (as restore_backup takes it) holds beside what
    this library holds, for the confirm: a restore replaces everything, and
    the wrong file looks like any other. Changes nothing, and refuses a file
    restore_backup would refuse, short of reading all of it."""
    with _no_restore_now(), _plain_refusals(), lrs.as_backup_zip(source) as fh, \
            storage.job_workdir("restore_check") as tmp:
        validate_backup_zip(fh, read_all=False)
        path = os.path.join(tmp, "library.db")
        with zipfile.ZipFile(fh) as zf:
            names = zf.namelist()
            for name in lrs.DATABASES:
                if name in names:
                    with zf.open(name) as member, open(os.path.join(tmp, name), "wb") as out:
                        shutil.copyfileobj(member, out, _CRC_CHUNK)
            lrs.check_uploaded_databases(tmp)
            made_at = _made_at(zf, path)
        missing = library_copy_media.titles_lacked_by(path, db.LIBRARY_DIR)
        return {"kind": lrs.backup_kind(names, path), "made_at": made_at,
                "titles": library_copy_media.count_titles(path),
                "library_titles": library_copy_media.count_titles(db.DB_PATH, live=True),
                "titles_missing": len(missing), "titles_missing_names": missing[:_NAMED_TITLES],
                "people_missing": library_restore_sql.people_missing(path, db.DB_PATH),
                "refusal": lrs.one_person_refusal(names, path, db.LIBRARY_DIR)}


def _count_sessions() -> int:
    return sum(len(db.auth_list_sessions(u["id"])) for u in db.auth_list_users())


def restore_backup(source, confirm=False, confirm_text="", actor_id=None) -> dict:
    """Replaces the whole library with an uploaded backup (bytes, or an open
    file, which is never read whole). Order: confirm
    (confirm=True, confirm_text "RESTORE") -> take background_jobs'
    exclusive hold (refused if any job runs here; no job can start until
    the restore ends) -> refuse if another process has a fresh running
    job -> full validation -> library_restore_service.restore_library_backup
    (staging extract, SQLite checks, schema migration of the staged
    library.db, current auth tables and sources settings kept, job and
    auth/settings-change re-check right before the rename,
    rename-aside, rename-in, roll back on failure; backups/ and the other
    kept entries carried across). Nothing is touched unless every check
    passes. Afterwards every sign-in session is revoked and an audit entry
    is written (attributed to actor_id, the signed-in user, if given).
    Returns {restored, sessions_revoked} and restore_library_backup's answer."""
    require_confirm(confirm, confirm_text, RESTORE_CONFIRM_TEXT, "Restoring a backup")
    if not job_launch.acquire_exclusive("Library restore"):
        raise ConflictError(_BUSY)
    try:
        if any_job_running():
            raise ConflictError(_BUSY)

        def _recheck():
            if any_job_running():
                raise ConflictError(_BUSY)
            # A finished job's thread can still be writing to the database
            # that is about to be renamed aside.
            if not (job_runner.wait_for_job_threads(10.0) and confidence_backfill_service.wait(10.0)):
                raise ConflictError("A background job is still finishing; try again in a moment.")

        try:
            with _plain_refusals(), lrs.as_backup_zip(source) as fh:
                validate_backup_zip(fh)
                revoked = _count_sessions()
                outcome = lrs.restore_library_backup(fh, db.LIBRARY_DIR, before_swap=_recheck)
        except OSError as e:
            log.exception("Library restore failed")
            raise ServiceError("The restore could not be completed; the current library was "
                               "left in place.") from e
        # The restored database decides Developer Mode, which the echo engine follows.
        echo.set_enabled(developer_mode_service.developer_mode_enabled())
        pc_profile_service.forget_cached_pin()
        auth_service.write_audit(actor_id, "library.restore",
                                 f"library restored from backup; sessions revoked: {revoked}; "
                                 + lrs.account_counts(outcome))
    finally:
        job_launch.release_exclusive()
    # An older backup has no rescoring marker; its lines would stay unscored until the next start.
    confidence_backfill_service.start_in_background()
    return {"restored": True, "sessions_revoked": revoked, **(outcome or {})}
