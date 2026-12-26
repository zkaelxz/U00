"""
services/library_restore_service.py -- restoring a library backup zip:
validate it, build fresh databases from the app's own schema filled with
the upload's rows, and swap the result in for the library folder without
ever destroying the current library if anything fails
(services/library_backup_restore_service.restore_backup is the caller).
"""

import contextlib
import errno
import io
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile

from comic import comic_chapters
import db
from lib import settings_schema, sqlite_check
from lib.atomic_write import atomic_write
from lib.errors import ConflictError, InvalidInputError, NewerDatabaseError, ServiceError
from services.library_admin_service import has_disk_room
from services.library_restore_sql import (_current_state_marker, _fsync_dir, _open_carry_conn,
                                          _ro_uri, _schema_sql_allowed, _table_names)
from services import (auth_service, backup_novel_text, library_copy_media, library_restore_sql,
                      previous_library_service)


# Restore-a-backup guardrails -- generous, not tight, since a
# full library backup legitimately includes media (audio, video); they
# exist to catch a corrupted or accidentally-huge zip failing safely
# (before it fills the disk), not to defend against a malicious upload in
# this single-user app.
MAX_RESTORE_MEMBERS = 500_000
MAX_RESTORE_MEMBER_BYTES = 50 * 1024 ** 3  # 50 GiB, any one file
MAX_RESTORE_TOTAL_BYTES = 200 * 1024 ** 3  # 200 GiB, expanded total


# Top-level library entries a restore never takes from an upload and
# instead carries across from the current library: saved backups/exports,
# saved site sign-ins, approved source profiles, the browser-extension
# token and the downloads kept with "Keep originals" (a backup has none of
# them), plus the temp folder of in-flight work. (Upload members under these names are skipped, so a planted
# backups/exports/x.zip can never become the "latest export".)
def restore_kept_names():
    from services import page_server, quick_read_cache, quick_read_keep
    import storage
    from sources import store as src_store
    return ("backups", src_store.BROWSER_PROFILES_DIRNAME, "source_profiles",
            page_server.TOKEN_FILENAME, storage.TEMP_DIRNAME, quick_read_cache.DIRNAME,
            quick_read_keep.DIRNAME, os.path.basename(src_store.cache_dir()))


# sources.db tables taken from the current library: this PC's source settings, and the
# list of the downloads in source_cache/, which stays this PC's (restore_kept_names).
_RESTORE_LIVE_SOURCES_TABLES = ("settings", "cache_index")


# Who may sign in and what they may do: never from the upload (auth_service).
_RESTORE_KEPT_AUTH_TABLES = auth_service.RESTORE_KEPT_TABLES

# Tables a restore leaves empty: a speaker merge's undo is single-use and short-lived, and its
# JSON names the clip file it would put back, which the restore's file-name check doesn't read.
_RESTORE_EMPTIED_TABLES = ("speaker_merge_undos",)

# Tables a restore keeps from the live library even though they hold no secrets: this PC's usage
# counts describe this PC, so another PC's backup never brings its own in. Not auth_service's list,
# which is about who may sign in.
_RESTORE_LIVE_USAGE_TABLES = ("usage_counts",)

# app_settings keys a restore takes from the current library, never from the
# upload: the automatic-backup identity (auto_backup_service.IDENTITY_KEY),
# settings and state. A backup from another library must not bring that
# library's id (its copies in a shared folder would then look like this
# one's and be rotated out), an older backup must not roll the copy sequence
# back, and an uploaded file must not choose where this library's copies
# are written.
_RESTORE_KEPT_APP_SETTINGS = ("auto_backup.identity", "auto_backup.settings",
                              "auto_backup.state",
                              "pending_install.notice_owed", "pending_install.last_check",
                              "pending_install.last_downtime_seconds") + (
    # PC-only and security settings: a backup from someone else must not point the
    # Jellyfin API key at its server, choose a program or file the PC runs or reads
    # (a network path leaks the Windows login), move where comics are saved, change
    # the web-search server, or switch uploads from away back on. Every path
    # setting is kept by type, so a new one is covered without being listed here.
    # "jellyfin", "comic_save" and "web_search" are those services' SETTING keys.
    "jellyfin", "comic_save", "web_search", "remote_uploads", "remote_uploads.since",
    "remote_uploads_auto_off", "remote_uploads.auto_off_from",
    # This PC window's Guest PIN belongs to the PC, not to the library a backup came from.
    "pc_profile_pin", "pc_profile_pin.blocked_until",
    # The accounts' rights stay this library's (RESTORE_LIVE_TABLES), so the marker that says the
    # one-time library.create grant already ran must too, or a restore would re-grant over revokes.
    "migrations.members_library_create",
    # Folders on this PC that the app reads from or writes to on its own: the watch folder
    # (imported and transcribed unasked) and the weekly log copy's folder, with the copy's
    # timing that goes with it.
    "inbox", "logs.weekly_copy_folder", "logs.weekly_copy_last", "logs.weekly_copy_tried",
    # When this PC first verified an update download: a backup's record would shorten the wait.
    "update.app_first_verified", "update.installer_first_verified",
    # Which updates and content packs this PC takes by itself, and the newest pack it accepted: a
    # backup must not switch any of them on, or let an older pack back in.
    "update.service_auto_apply", "update.include_prereleases",
    "content_pack_enabled", "content_pack_web_bundle", "content_pack_high_water",
    # Whether this PC's last update check failed, so its next start checks again.
    "update.last_check_failed",
    *(setting.store_key for setting in settings_schema.SETTINGS
      if setting.store == "db" and setting.type == "path"),
    # The model belongs to the server whose address is in this PC's .env, which a restore keeps.
    *(settings_schema.BY_KEY[key].store_key
      for key in ("cookies_browser", "max_upload_mb", "openai_compatible_model")))


# Media folders a restore keeps from the current library when the zip has
# none: a database-only backup still names these files.
_RESTORE_MEDIA_DIRS = ("dramas", "voice_bank", "benchmark_cases")

# Library entries the app rebuilds or downloads again on its own: a zip
# without them doesn't keep the previous library just for them.
_REBUILDABLE = ("logs", "source_review_tmp", "updates", "piper_voices", "cedict.txt")

DATABASES = ("library.db", "sources.db")
# SQLite side files a restore never extracts: the validated library.db /
# sources.db image must be exactly what goes live.
_RESTORE_SKIPPED_SIDECARS = tuple(f"{base}{ext}" for base in DATABASES
                                  for ext in ("-wal", "-shm", "-journal"))
_SQLITE_MAGIC = b"SQLite format 3\x00"


BAD_LIBRARY_DB = ("The backup's library.db is not a readable Baihe library "
                   "database.")
BAD_SOURCES_DB = "The backup's sources.db is not a readable database."
SOURCES_DB_NOT_CARRIED = ("The current sources.db could not be copied into the restored "
                          "library (it may be damaged); nothing was changed. To restore "
                          "without it, move sources.db out of the library folder (tracked "
                          "series and source settings go with it) and try again.")
RESTORED_DB_FAILED = ("The restored library.db failed a check once in place; your previous "
                      "library was put back unchanged.")
RESTORE_NOT_PUT_BACK = ("The restore failed and the previous library could not be put back: it "
                        "is in the folder ending in .pre_restore_ beside the library folder. "
                        "Don't delete it; if a restart doesn't bring your library back, close "
                        "Baihe and rename that folder to the library folder's name.")
LIVE_LIBRARY_UNREADABLE = ("This PC's own library.db could not be read (it may be damaged), so its accounts and "
                           "settings can't be carried into the restored library; nothing was changed. Restart "
                           "Baihe: if the library is damaged, it says how to put a backup in its place.")
ONE_PERSON_BACKUP = ("This backup holds one person's items only. Restoring it would remove everything else here, "
                     "including {missing}. Nothing was changed. To add its titles to this library, use Saved "
                     "automatic copies > From a backup file.")
NO_DISK_ROOM = "Not enough free disk space to restore this backup."
RESTORE_DISK_FULL = ("The disk ran out of space while the backup was being prepared; nothing "
                     "was changed. Free some space and try again.")
BACKUP_FROM_NEWER_APP = ("The backup was made by a newer version of Baihe than this one; "
                         "nothing was changed. Update Baihe, then restore it.")
RESTORE_DB_ERRORS = (BAD_LIBRARY_DB, BAD_SOURCES_DB, SOURCES_DB_NOT_CARRIED, RESTORED_DB_FAILED,
                     RESTORE_DISK_FULL, BACKUP_FROM_NEWER_APP)


def _ran_out_of_disk(exc) -> bool:
    """Whether a failed database rebuild was the disk filling up, which the
    rebuild's own errors report as a bad backup. Follows the chain that
    `raise ... from None` keeps in __context__."""
    # Both the constant and sqlite_errorcode are Python 3.11+; 13 is SQLite's own code.
    full = getattr(sqlite3, "SQLITE_FULL", 13)
    while exc is not None:
        if isinstance(exc, sqlite3.Error) and getattr(exc, "sqlite_errorcode", None) == full:
            return True
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _check_uploaded_db(db_path: str, message: str, need_table: str | None = None) -> None:
    """Raises ValueError(message) unless the uploaded file is SQLite,
    passes quick_check and every sqlite_master row is a plain table or
    index (see _schema_sql_allowed; NULL sql only for sqlite_autoindex_*).

    Why this is safe to open: read-only + immutable, trusted_schema OFF,
    and the only statements run are PRAGMA quick_check and a SELECT on
    sqlite_master. Loading the schema parses CREATE text but executes
    nothing: a trigger only runs on a write (none here) and a virtual
    table's module is only connected when that table is queried (never
    here). A schema SQLite can't parse fails the open -> refused.
    (Python 3.11's sqlite3 has no Connection.setconfig for
    SQLITE_DBCONFIG_DEFENSIVE, so that option isn't used.)"""
    import sqlite3
    if not os.path.isfile(db_path) or os.path.islink(db_path):
        raise ValueError(message)
    conn = None
    try:
        conn = sqlite3.connect(_ro_uri(db_path) + "&immutable=1", uri=True)
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA ignore_check_constraints = ON")
        rows = conn.execute("SELECT type, name, sql FROM sqlite_master").fetchall()
        for _type, name, sql in rows:
            if sql is None:
                if not str(name).startswith("sqlite_autoindex_"):
                    raise ValueError(message)
            elif not _schema_sql_allowed(sql):
                raise ValueError(message)
        if [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()] != ["ok"]:
            raise ValueError(message)
        if need_table and not any(t == "table" and n == need_table for t, n, _ in rows):
            raise ValueError(message)
    except sqlite3.Error:
        raise ValueError(message) from None
    finally:
        if conn is not None:
            conn.close()


def validate_staged_library_db(db_path: str) -> None:
    """ValueError (fixed text, no path) unless an uploaded library.db is
    SQLite, passes quick_check, holds only plain tables/indexes and has a
    dramas table."""
    _check_uploaded_db(db_path, BAD_LIBRARY_DB, need_table="dramas")


def check_uploaded_databases(folder: str) -> None:
    """validate_staged_library_db for both databases of an upload, extracted to
    `folder`; it may hold no sources.db."""
    validate_staged_library_db(os.path.join(folder, "library.db"))
    sources = os.path.join(folder, "sources.db")
    if os.path.lexists(sources):
        _check_uploaded_db(sources, BAD_SOURCES_DB)


def _has_media(names) -> bool:
    """chapters.json alone doesn't count: a database-only backup has it too (_extract_to_staging)."""
    return any(n.split("/", 1)[0] in _RESTORE_MEDIA_DIRS and not n.endswith("/") and not _MANIFEST_MEMBER.fullmatch(n)
               for n in names)


def backup_kind(names, db_path: str) -> str:
    """"one-person" (Back up just these items), "db-only" or "full", from
    a zip's member names and its extracted, checked library.db. One person's
    zip carries no mark of its own: it is the one whose accounts, settings and
    jobs are all empty, since the app writes some of those from its first start."""
    names = [n.replace("\\", "/") for n in names]
    if not {"sources.db", "manifest.json"} & set(names):
        with contextlib.closing(sqlite3.connect(_ro_uri(db_path) + "&immutable=1", uri=True)) as conn:
            tables = set(_table_names(conn, "main"))
            alone = {"users", "app_settings", "job_records"}
            if alone <= tables and all(conn.execute(f'SELECT 1 FROM "{t}" LIMIT 1').fetchone() is None for t in alone):
                return "one-person"
    return "full" if _has_media(names) else "db-only"


def one_person_refusal(names, db_path: str, library_dir: str) -> str | None:
    """Why a zip of one person's items can't be restored here: it would remove
    the titles it lacks, which are everyone else's."""
    missing = library_copy_media.titles_lacked_by(db_path, library_dir)
    if not missing or backup_kind(names, db_path) != "one-person":
        return None
    return ONE_PERSON_BACKUP.format(missing=library_copy_media.in_words(missing))


def _copy_tables(fresh_path: str, source_path: str, wanted, immutable: bool = False) -> None:
    """Replaces the rows of fresh_path's tables that `wanted(name)` accepts with
    those of source_path, in one transaction. fresh_path already holds the
    app's own schema; a table definition is never taken. Raises sqlite3.Error."""
    conn = _open_carry_conn(fresh_path)
    try:
        conn.execute("ATTACH DATABASE ? AS src", (_ro_uri(source_path) + ("&immutable=1" if immutable else ""),))
        conn.execute("BEGIN")
        there = set(_table_names(conn, "src"))
        if "bug_reports" in there and wanted("bug_reports"):
            db.ensure_legacy_bug_reports(conn)
        for t in _table_names(conn, "main"):
            if t in there and wanted(t):
                library_restore_sql.copy_rows(conn, "src", t)
        db.settle_copied_marks(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()


def _rebuild_from_upload(fresh_path: str, upload_path: str, skip_tables, message: str) -> None:
    """The (validated) upload's rows for every app table except skip_tables.
    Raises ValueError(message) on any SQLite error."""
    try:
        _copy_tables(fresh_path, upload_path, lambda t: t not in skip_tables, immutable=True)
    except sqlite3.Error:
        raise ValueError(message) from None


def _prepare_scratch(path: str):
    """Drops sqlite_stat* tables (query-planner statistics the app never
    writes) from the scratch copy before anything is run on it."""
    conn = _open_carry_conn(path)
    try:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                    "AND name LIKE 'sqlite_stat%'").fetchall():
            conn.execute(f'DROP TABLE "{name}"')
    finally:
        conn.close()


def _checkpoint(path: str):
    conn = _open_carry_conn(path)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
    finally:
        conn.close()


def _carry_app_settings(conn, live_path: str):
    """Replaces the staged library's _RESTORE_KEPT_APP_SETTINGS rows with the
    live library's (none there = none in the restored one, so a new
    identity is made on first use)."""
    marks = ", ".join("?" for _ in _RESTORE_KEPT_APP_SETTINGS)
    conn.execute(f"DELETE FROM main.app_settings WHERE key IN ({marks})",
                 _RESTORE_KEPT_APP_SETTINGS)
    if not os.path.isfile(live_path):
        return
    conn.execute("ATTACH DATABASE ? AS cur", (_ro_uri(live_path),))
    try:
        if "app_settings" in _table_names(conn, "cur"):
            conn.execute(f"INSERT INTO main.app_settings (key, value) SELECT key, value "
                         f"FROM cur.app_settings WHERE key IN ({marks})",
                         _RESTORE_KEPT_APP_SETTINGS)
    finally:
        conn.execute("DETACH DATABASE cur")


def _build_staged_databases(staging_dir: str, library_dir: str) -> dict:
    """Replaces the uploaded library.db / sources.db in staging with fresh
    files built from the app's own schema (db.migrate_database_file /
    sources.store.migrate_file) and filled with the upload's rows -- except
    the auth tables (current rows, sessions emptied: every session is
    revoked; a live library without accounts takes the upload's accounts,
    as members with no more than the household rights)
    and the sources settings and download index (current rows). When the live accounts
    are kept, the restored rows' owners, the upload's tracked-series links
    and extension-only marks included, are matched to them by email
    (library_restore_sql.owner_map) and the upload's followed channels
    pass to the PC owner with automatic checks off. Either way a tracked
    series that would fetch with the PC owner's browser login comes back
    with import and CBZ saving off, and new account ids start above every
    id the staged sources.db names. Returns accounts_restored,
    titles_reassigned, backup_has_accounts and source_settings_reset (see
    restore_library_backup). An upload
    without sources.db gets a snapshot of the live one instead, migrated
    the same way, its drama links dropped and, when the upload's accounts
    are taken, every account it names passed to the PC (forget_live_accounts);
    either sources.db must pass quick_check. Running and
    queued job_records rows are marked cancelled, gpu_lock is cleared,
    the job queue's start time is dropped (a backup can only hold stale
    ones) and auto-run waits for Continue. The uploaded files never become a
    live schema: they are only ATTACHed read-only after _check_uploaded_db."""
    outcome, from_upload, owners = _stage_library_db(staging_dir, library_dir)
    settings_kept = _stage_sources_db(staging_dir, library_dir, from_upload, owners)
    return {**outcome, "source_settings_reset": not settings_kept}


def _stage_library_db(staging_dir: str, library_dir: str) -> tuple:
    """The library.db half of _build_staged_databases. Returns (the account counts of its answer,
    whether the upload's accounts were taken, the email owner map for the sources step)."""
    from jobs import gpu_slots
    from services import queue_service, series_auto_service
    staged = os.path.join(staging_dir, "library.db")
    upload = os.path.join(staging_dir, ".uploaded_library.db")
    os.replace(staged, upload)
    # The app's data migrations (line refs -> line ids, profiles)
    # run on a scratch COPY of the validated upload -- safe because the
    # allowlist leaves only plain tables/indexes; its DDL is discarded, only
    # its rows are copied into the fresh file below.
    scratch = os.path.join(staging_dir, ".migrated_upload.db")
    try:
        shutil.copyfile(upload, scratch)
        try:
            _prepare_scratch(scratch)
            db.migrate_database_file(scratch)
            _checkpoint(scratch)
            db.migrate_database_file(staged)
        except NewerDatabaseError:
            raise ValueError(BACKUP_FROM_NEWER_APP) from None
        except Exception:
            logging.getLogger(__name__).warning("Restore: staged database migration failed",
                                                exc_info=True)
            raise ValueError(BAD_LIBRARY_DB) from None
        live_lib = os.path.join(library_dir, "library.db")
        from_upload = not library_restore_sql.has_accounts(live_lib)
        taken = auth_service.RESTORE_ACCOUNT_TABLES if from_upload else ()
        live_tables = [t for t in auth_service.RESTORE_LIVE_TABLES if t not in taken] + list(_RESTORE_LIVE_USAGE_TABLES)
        outcome = {"accounts_restored": 0, "titles_reassigned": 0, "backup_has_accounts": True}
        owners = {}
        _rebuild_from_upload(staged, scratch,
                             [t for t in _RESTORE_KEPT_AUTH_TABLES if t not in taken]
                             + live_tables + list(_RESTORE_EMPTIED_TABLES), BAD_LIBRARY_DB)
        try:
            if os.path.isfile(live_lib):
                _copy_tables(staged, live_lib, lambda t: t in live_tables)
            conn = _open_carry_conn(staged)
            try:
                conn.execute("UPDATE job_records SET status = 'cancelled', "
                             "finished_at = COALESCE(updated_at, ?), cancel_requested = 0, "
                             "detail_state = 'interrupted' "
                             "WHERE status IN ('queued', 'running')",
                             (time.time(),))
                gpu_slots.clear(conn)
                queue_service.clear_schedule(conn)
                series_auto_service.hold_restored(conn)
                _carry_app_settings(conn, live_lib)
                library_restore_sql.clear_unsafe_file_names(conn)
                library_restore_sql.keep_id_counters(conn, upload, live_lib)
                library_restore_sql.settle_accounts(conn)
                if from_upload:
                    library_restore_sql.limit_restored_accounts(
                        conn, auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS)
                    outcome["accounts_restored"] = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                else:
                    owners = library_restore_sql.owner_map(conn, scratch)
                    outcome["backup_has_accounts"] = library_restore_sql.backup_has_usable_accounts(scratch)
                    outcome["titles_reassigned"] = library_restore_sql.match_owners(conn, owners)
                    library_restore_sql.keep_job_limits(conn, live_lib)
                    queue_service.match_accounts(conn, owners)
                    series_auto_service.match_accounts(conn, owners)
                conn.execute("PRAGMA journal_mode = DELETE")
            finally:
                conn.close()
        except sqlite3.Error as exc:
            if not _ran_out_of_disk(exc) and sqlite_check.damaged(live_lib):
                raise ConflictError(LIVE_LIBRARY_UNREADABLE) from None
            raise ValueError(BAD_LIBRARY_DB) from None
    finally:
        for path in (upload, scratch, scratch + "-wal", scratch + "-shm"):
            if os.path.lexists(path):
                os.remove(path)
    return outcome, from_upload, owners


def _keep_live_source_rows(staged_src: str, live_src: str) -> bool:
    """This PC's own rows for _RESTORE_LIVE_SOURCES_TABLES. False when a damaged sources.db here
    couldn't give one of them: the restored library then starts with the default source settings.
    Raises ValueError when the file is sound but couldn't be read."""
    kept = True
    for table in _RESTORE_LIVE_SOURCES_TABLES if os.path.isfile(live_src) else ():
        try:
            _copy_tables(staged_src, live_src, lambda t, table=table: t == table)
        except sqlite3.Error as exc:
            if _ran_out_of_disk(exc) or not sqlite_check.damaged(live_src):
                raise ValueError(SOURCES_DB_NOT_CARRIED) from None
            logging.getLogger(__name__).warning("Restore: this PC's sources.db is damaged; %s was not kept", table)
            kept = False
    return kept


def _stage_sources_db(staging_dir: str, library_dir: str, from_upload: bool, owners: dict) -> bool:
    """The sources.db half of _build_staged_databases. Whether this PC's source settings were kept."""
    from sources import store as src_store
    staged_src = os.path.join(staging_dir, "sources.db")
    live_src = os.path.join(library_dir, "sources.db")
    settings_kept = True
    if os.path.lexists(staged_src):
        message = BAD_SOURCES_DB
        upload_src = os.path.join(staging_dir, ".uploaded_sources.db")
        os.replace(staged_src, upload_src)
        try:
            try:
                src_store.migrate_file(staged_src)
            except sqlite3.Error:
                raise ValueError(message) from None
            _rebuild_from_upload(staged_src, upload_src, _RESTORE_LIVE_SOURCES_TABLES, message)
            settings_kept = _keep_live_source_rows(staged_src, live_src)
            # An older backup has no followers table: fill it from the rows just copied, before
            # the account ids in it are matched. The staged file was created current, so the
            # row scrub is forced: the rows are the upload's, which may predate it.
            try:
                src_store.migrate_file(staged_src, rescrub=True)
            except sqlite3.Error:
                raise ValueError(message) from None
            try:
                if from_upload:
                    library_restore_sql.drop_pc_owner_follow_powers(staged_src)
                else:
                    library_restore_sql.match_source_owners(staged_src, owners)
                    library_restore_sql.hand_follows_to_pc_owner(staged_src)
                library_restore_sql.stop_owner_login_fetches(staged_src)
                library_restore_sql.raise_account_floor(os.path.join(staging_dir, "library.db"), staged_src)
            except sqlite3.Error:
                raise ValueError(message) from None
        finally:
            os.remove(upload_src)
    else:
        # A backup without sources.db (database-only, an older backup) must
        # not delete the tracked series and source settings: the restored
        # library keeps the live ones.
        message = SOURCES_DB_NOT_CARRIED
        try:
            if not src_store.snapshot_to(staged_src, source=live_src):
                return True   # there is none here either
            src_store.migrate_file(staged_src)
            # The live links name the replaced library's titles, not the restored ones.
            library_restore_sql.unlink_dramas(staged_src)
            if from_upload:
                library_restore_sql.forget_live_accounts(staged_src)
        except sqlite3.Error:
            raise ValueError(message) from None
    _require_quick_check(staged_src, message)
    return settings_kept


def account_counts(outcome) -> str:
    """The restore's account counts in words, for its audit entry."""
    outcome = outcome or {}
    return (f"accounts restored from the backup: {outcome.get('accounts_restored', 0)}; "
            f"titles reassigned to a live account or the PC owner: "
            f"{outcome.get('titles_reassigned', 0)}"
            f"{'' if outcome.get('backup_has_accounts', True) else ' (the backup holds no readable account)'}")


def _require_quick_check(path: str, message: str) -> None:
    import sqlite3
    try:
        conn = _open_carry_conn(path)
        try:
            ok = [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()] == ["ok"]
        finally:
            conn.close()
    except sqlite3.Error:
        ok = False
    if not ok:
        raise ValueError(message)


def _staging_path(library_dir: str) -> str:
    """A free name beside the library; previous_library_service lists what a crash leaves under it."""
    parent = os.path.dirname(os.path.abspath(library_dir))
    return os.path.join(parent, f"{previous_library_service.STAGING_PREFIX}{secrets.token_hex(4)}")


def _link_dir(target: str, path: str) -> None:
    try:
        os.symlink(target, path, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        # Most Windows accounts may not make a symbolic link; any account may make a junction.
        import _winapi
        _winapi.CreateJunction(target, path)


def linked_media_target(library_dir: str) -> str | None:
    """The folder the library's dramas link leads to (media moved to another drive), or None: no
    link, its target is away, or it leads back inside the library, which the swap renames aside."""
    live = os.path.join(library_dir, "dramas")
    if not library_copy_media.is_link(live) or not os.path.isdir(live):
        return None
    target, home = os.path.realpath(live), os.path.realpath(library_dir)
    with contextlib.suppress(ValueError):
        if os.path.commonpath([target, home]) == home:
            return None
    return target


def _stage_linked_media(library_dir: str, staging_dir: str):
    """Where the live library's dramas folder is a link (media moved to another drive), makes the
    staged one a link to a new folder beside its target, so the restored library keeps its media
    on that drive: a backup's media is extracted there, and the previous library's title folders
    come over with one rename each. Returns that new folder, or None when the staged library gets
    a folder of its own (see linked_media_target, or the new folder would be on another drive than
    the target, as beside a mount point, or no link can be made); title folders are then copied
    across drives."""
    target = linked_media_target(library_dir)
    if target is None:
        return None
    # Named from the owner's folder, so names don't grow with each restore.
    base = re.sub(r"\.restored_\d+$", "", target)
    stamp = int(time.time())
    while os.path.lexists(f"{base}.restored_{stamp}"):
        stamp += 1
    fresh = f"{base}.restored_{stamp}"
    made = False
    try:
        os.mkdir(fresh)
        made = True
        if os.stat(fresh).st_dev != os.stat(target).st_dev:
            raise OSError(errno.EXDEV, "not on the drive the media folder is on", fresh)
        _link_dir(fresh, os.path.join(staging_dir, "dramas"))
    except OSError:
        logging.getLogger(__name__).warning(
            "Restore: no link to the media folder on another drive could be made; the restored "
            "library's media goes in its own folder.", exc_info=True)
        if made:
            with contextlib.suppress(OSError):
                os.rmdir(fresh)
        return None
    return fresh


def _leads_to(link: str, folder: str) -> bool:
    """Whether `link` is `folder`; True when that can't be told, since the caller deletes `folder` otherwise."""
    if not os.path.lexists(link):
        return False
    try:
        return os.path.samefile(link, folder)
    except OSError:
        return True


def _aside_path(library_dir: str) -> str:
    """The name the live library is renamed to: the time, or the next second
    no kept copy has yet."""
    stamp = int(time.time())
    while os.path.lexists(f"{library_dir}{db.PRE_RESTORE_MARKER}{stamp}"):
        stamp += 1
    return f"{library_dir}{db.PRE_RESTORE_MARKER}{stamp}"


def _rename_dir(src: str, dst: str, attempts: int = 5) -> None:
    """os.rename for the live library folder. Windows refuses (PermissionError)
    while a file inside is open, and the app's own log file is one: it is
    closed first, and the rename retried because another thread logging in
    between reopens it."""
    import applog
    for attempt in range(attempts):
        applog.release_log_file()
        db.close_idle_connections()
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.2)


def _clear_the_way(library_dir: str) -> None:
    """Moves aside a library folder something made while the library was
    renamed away, under a name Storage > Previous library lists. One with
    nothing but logs and empty folders is removed."""
    if not os.path.lexists(library_dir):
        return
    stray = _staging_path(library_dir)
    os.rename(library_dir, stray)
    if db.library_is_missing(stray):
        shutil.rmtree(stray, ignore_errors=True)
    else:
        logging.getLogger(__name__).warning(
            "Restore: something wrote into the library folder during the swap; it was kept as %s.",
            os.path.basename(stray))


def _rename_into_place(src: str, library_dir: str, attempts: int = 25) -> None:
    """Gives `src` the library folder's name. No library is in place until
    this works, so it is tried for longer than the rename away: a virus
    scanner can hold a file of `src` open, and something can have made the
    folder again (db.library_is_away)."""
    for attempt in range(attempts):
        try:
            _clear_the_way(library_dir)
            os.rename(src, library_dir)
            return
        except OSError as e:
            in_the_way = isinstance(e, (PermissionError, FileExistsError)) or e.errno == errno.ENOTEMPTY
            if not in_the_way or attempt == attempts - 1:
                raise
            time.sleep(0.2)


def _put_back(old_dir, library_dir: str, failed_dir: str | None = None) -> None:
    try:
        if failed_dir:
            _rename_dir(library_dir, failed_dir)
        if old_dir:
            _rename_into_place(old_dir, library_dir)
    except OSError as e:
        logging.getLogger(__name__).exception("Restore: the previous library was not put back")
        raise ServiceError(RESTORE_NOT_PUT_BACK) from e


def _swap_in(staging_dir: str, library_dir: str):
    """Renames the live library aside and the staged one into its place, and
    puts the live one back if that fails or the staged database doesn't check
    out there. The path it was set aside to (None: there was no library).
    The caller holds the restore lock."""
    old_dir = None
    if os.path.exists(library_dir):
        old_dir = _aside_path(library_dir)
        _rename_dir(library_dir, old_dir)
    try:
        _rename_into_place(staging_dir, library_dir)
    except Exception:
        _put_back(old_dir, library_dir)
        raise
    _fsync_dir(os.path.dirname(os.path.abspath(library_dir)))
    try:
        _require_quick_check(os.path.join(library_dir, "library.db"), RESTORED_DB_FAILED)
    except ValueError:
        _put_back(old_dir, library_dir, staging_dir)
        raise
    return old_dir


def _remove_entry(path: str):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


@contextlib.contextmanager
def as_backup_zip(source):
    """`source` (bytes, or a seekable binary file, which is never read whole)
    as an open zip file. What "Database only" saves is a bare library.db: it is
    put into a zip, so it goes through the same checks and steps as any other
    backup."""
    fh = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    fh.seek(0)
    bare = fh.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC
    size = fh.seek(0, os.SEEK_END)
    fh.seek(0)
    if not bare:
        yield fh
        return
    if not has_disk_room(tempfile.gettempdir(), size):
        raise InvalidInputError(NO_DISK_ROOM)
    with tempfile.TemporaryFile() as wrapped:
        with zipfile.ZipFile(wrapped, "w") as zf, zf.open("library.db", "w", force_zip64=True) as member:
            shutil.copyfileobj(fh, member, 1024 * 1024)
        wrapped.seek(0)
        yield wrapped


def restore_library_backup(source, library_dir: str, before_swap=None) -> dict:
    """Validate an uploaded backup (as_backup_zip) and swap it in for
    library_dir, without ever destroying the existing library if the
    upload turns out to be invalid.

    Order, all before library_dir is touched: size/member checks; extract
    to a staging directory, skipping kept names and SQLite side files,
    then deleting anything the filesystem resolves to a kept name (case,
    trailing dots); check the uploaded library.db (and sources.db) with
    SQLite (quick_check, only plain tables/indexes, dramas table); refuse
    one person's items beside other titles; build
    FRESH databases from the app's own schema and copy the upload's rows
    into them (_build_staged_databases -- the upload never becomes a live
    schema, and auth rows and sources settings come from the current
    library), so an unusable upload is refused here rather than after the
    swap; then before_swap() and a check that the live
    auth/settings state didn't change meanwhile. Only then are the two
    folders swapped (_swap_in, which puts the original back on failure), and
    what the backup lacks is brought over (_carry_from_previous). Raises
    (ValueError, zipfile.BadZipFile, OSError, ServiceError, ...) with nothing
    changed if any check fails.

    before_swap: optional callable run right before the rename; if it
    raises, nothing is changed and the exception propagates.

    Returns _carry_from_previous's answer and
    {accounts_restored: how many accounts came from the backup (only into a
    library that had none), titles_reassigned: how many titles' owners
    became a live account of the same email or the PC owner (only when the
    live accounts were kept), backup_has_accounts: False when the backup
    holds no readable account (always True when its accounts were taken),
    source_settings_reset: this PC's sources.db was damaged, so the restored
    library has the default source settings}.
    """
    kept = restore_kept_names()
    staging_dir = _staging_path(library_dir)
    linked_media, swapped = None, False
    try:
        with as_backup_zip(source) as fh, zipfile.ZipFile(fh) as zf:
            infos = _checked_members(zf)
            # Not tempfile.mkdtemp: this folder becomes the library, and mkdtemp's opens only for the
            # account that made it, which on Windows locks out a service running as another one.
            os.mkdir(staging_dir)
            linked_media = _stage_linked_media(library_dir, staging_dir)
            zipped, manifests = _extract_to_staging(zf, infos, staging_dir, kept)
        check_uploaded_databases(staging_dir)
        names, staged_db = [i.filename for i in infos], os.path.join(staging_dir, "library.db")
        refusal = one_person_refusal(names, staged_db, library_dir)
        if refusal:
            raise ConflictError(refusal)
        # It holds no settings, shared terms or saved voices, even where it has every title.
        only_titles = (backup_kind(names, staged_db) == "one-person"
                       and library_copy_media.count_titles(os.path.join(library_dir, "library.db"), live=True) > 0)
        marker = _current_state_marker(library_dir)
        try:
            outcome = _build_staged_databases(staging_dir, library_dir)
        except (ValueError, OSError) as exc:
            if _ran_out_of_disk(exc):
                raise ValueError(RESTORE_DISK_FULL) from None
            raise
        if before_swap is not None:
            before_swap()
        if _current_state_marker(library_dir) != marker:
            raise ConflictError("Sign-in or source settings changed while the restore was "
                                "being prepared; nothing was changed -- try again.")

        _fsync_staged(staging_dir)
        # Held until the swap is done: another process's start-up check
        # must not take the moment between the renames for a crash.
        holder = db.hold_restore_lock(library_dir)
        if holder is None:
            raise ConflictError("Baihe is starting in another window; try again in a moment.")
        try:
            old_dir = _swap_in(staging_dir, library_dir)
            swapped = True
            library_restore_sql.flush_tree(library_dir)
            if linked_media:
                library_restore_sql.flush_tree(linked_media)
            answer = _nothing_brought(old_dir)
            try:
                answer = _carry_from_previous(old_dir, library_dir, infos, zipped, kept, manifests,
                                              outcome["source_settings_reset"] or only_titles)
            except (OSError, sqlite3.Error):
                # The backup is in place, so "nothing was changed" would be wrong by now.
                logging.getLogger(__name__).exception("Restore: the previous library's files were not all brought over")
            return {**outcome, **answer}
        finally:
            db.release_restore_lock(holder)
    finally:
        # Gone already once it was swapped in; back under this name when it failed there.
        shutil.rmtree(staging_dir, ignore_errors=True)
        # Before the swap the new media folder holds only what this restore extracted; after it,
        # the library's media.
        if linked_media and not swapped and not _leads_to(os.path.join(library_dir, "dramas"), linked_media):
            shutil.rmtree(linked_media, ignore_errors=True)


def _checked_members(zf) -> list:
    """The zip's members, refused (ValueError) unless it holds library.db, every name is a
    plain relative path (no symlink entry) and it stays within the member count and size
    limits. The caller's own name check is repeated here so a second caller can't extract an
    unchecked zip; extracting a member checks its CRC."""
    if "library.db" not in zf.namelist():
        raise ValueError("This doesn't look like a Baihe library "
                          "backup (no library.db found inside the zip).")
    infos = zf.infolist()
    if len(infos) > MAX_RESTORE_MEMBERS:
        raise ValueError(
            f"Backup zip contains {len(infos):,} files, more than the "
            f"{MAX_RESTORE_MEMBERS:,}-file limit -- this looks corrupted "
            "or unsafe to extract.")
    total_size = 0
    for info in infos:
        if library_restore_sql._unsafe_member(info):
            raise ValueError("The backup contains an unsafe file path.")
        if info.file_size > MAX_RESTORE_MEMBER_BYTES:
            raise ValueError(
                f"Backup zip contains a file ({info.filename}) that would "
                f"expand to {info.file_size / 1024 ** 3:.1f} GiB, more than "
                f"the {MAX_RESTORE_MEMBER_BYTES / 1024 ** 3:.0f} GiB "
                "per-file limit -- this looks corrupted or unsafe to extract.")
        total_size += info.file_size
        if total_size > MAX_RESTORE_TOTAL_BYTES:
            raise ValueError(
                f"Backup zip would expand to more than "
                f"{MAX_RESTORE_TOTAL_BYTES / 1024 ** 3:.0f} GiB total -- "
                "this looks corrupted or unsafe to extract.")
    return infos


# Any folder name: a stray one (a folder being deleted, a hand-made copy) must not make a
# database-only zip look like it holds media, or the restore would drop the live media.
_MANIFEST_MEMBER = re.compile(r"dramas/([^/]+)/" + re.escape(comic_chapters.MANIFEST_NAME))
_MAX_HELD_MANIFEST_BYTES = 64 * 1024 * 1024


def _extract_to_staging(zf, infos, staging_dir: str, kept) -> tuple:
    """Extracts every member but the kept names and SQLite side files; returns the zip's
    top-level names and {title id: bytes} of the chapters.json files a database-only backup
    carries. Those are held back and not counted as `dramas`: a zip that holds nothing else
    under dramas/ has no media, and the current pages and audio must survive the restore."""
    names = [(info, info.filename.replace("\\", "/").lstrip("/")) for info in infos]
    media_under_dramas = any(norm.startswith("dramas/") and not _MANIFEST_MEMBER.fullmatch(norm)
                             for _, norm in names)
    zipped = set()
    manifests = {}
    held = 0
    for info, norm in names:
        top = norm.split("/", 1)[0]
        zipped.add(top)
        if top in kept or norm in _RESTORE_SKIPPED_SIDECARS:
            continue
        found = _MANIFEST_MEMBER.fullmatch(norm)
        if found and not media_under_dramas:
            title_id = found.group(1)
            fits = info.file_size <= comic_chapters.MAX_MANIFEST_BYTES and held + info.file_size <= _MAX_HELD_MANIFEST_BYTES
            if fits and title_id.isascii() and title_id.isdigit() and str(int(title_id)) == title_id:
                manifests[title_id] = zf.read(info)
                held += info.file_size
            continue
        zf.extract(info, staging_dir)
    if not media_under_dramas:
        zipped.discard("dramas")
    # Never a folder of the library: one in the previous library is text an earlier
    # restore could not put back, which must not be deleted with it.
    zipped.discard(backup_novel_text.ZIP_DIR)
    # Whatever the filesystem maps to a kept name (./backups, BACKUPS,
    # "extension_token.txt." on Windows) is removed from staging.
    for name in kept + _RESTORE_SKIPPED_SIDECARS:
        path = os.path.join(staging_dir, name)
        if os.path.lexists(path):
            _remove_entry(path)
    return zipped, manifests


def _put_chapter_manifests(library_dir: str, manifests: dict | None) -> None:
    """Writes the backed-up chapters.json of each title the restored database holds, after the
    current media is back, so a folder that moved across gets the backed-up grouping."""
    if not manifests:
        return
    try:
        titles = library_restore_sql.titles_in(_ro_uri(os.path.join(library_dir, "library.db")))
    except sqlite3.Error:
        logging.getLogger(__name__).warning("Restore: could not read the titles to put chapter lists back.")
        return
    for title_id, data in manifests.items():
        if title_id not in titles:
            continue
        folder = os.path.join(library_dir, "dramas", title_id)
        try:
            os.makedirs(folder, exist_ok=True)
            atomic_write(os.path.join(folder, comic_chapters.MANIFEST_NAME), data, binary=True)
        except OSError:
            logging.getLogger(__name__).warning("Restore: could not write a title's chapter list.")


def _fsync_staged(staging_dir: str):
    # The renames can reach disk before the staged data does: a power
    # loss after the old library is deleted must not leave empty files.
    for name in ("library.db", "sources.db"):
        if os.path.isfile(os.path.join(staging_dir, name)):
            with open(os.path.join(staging_dir, name), "r+b") as fh:
                os.fsync(fh.fileno())
    _fsync_dir(staging_dir)


def _nothing_brought(old_dir) -> dict:
    """_carry_from_previous's answer when it stopped half way: the previous library is still there."""
    return {"media_kept": False, "previous_library_kept": old_dir is not None, "titles_left_behind": 0,
            "files_left_behind": 0, "folders_left_behind": []}


def _carry_from_previous(old_dir, library_dir: str, infos, zipped: set, kept, manifests, keep: bool) -> dict:
    """Moves what this PC keeps, and the media the backup left out, into the
    restored library: from the previous one, and media also from the copies
    earlier restores and resets kept. Then deletes the previous library,
    unless `keep`, or it still holds a title or a file the restored one lacks.

    Returns {media_kept: the zip held no media and the current media was
    kept, previous_library_kept: it was left beside the restored one,
    titles_left_behind and files_left_behind: how many only it holds,
    folders_left_behind: names of its other folders the zip lacks}."""
    media = tuple(n for n in _RESTORE_MEDIA_DIRS if n not in zipped)
    media_kept, carried = False, True
    if old_dir is not None:
        # Title folders are matched one by one: their names are ids, which repeat across libraries.
        shared = tuple(n for n in media if n != "dramas")
        media_kept, carried = library_restore_sql.carry_across(old_dir, library_dir, kept + shared, shared)
    brought = library_copy_media.bring_back(library_dir, previous_library_service.copies(library_dir),
                                            whole="dramas" in media)
    media_kept = (media_kept or brought) and len(media) == len(_RESTORE_MEDIA_DIRS)
    _put_chapter_manifests(library_dir, manifests)
    # A full backup has its text in the title folders; put_back would lay older text over it.
    if "dramas" in media:
        carried = backup_novel_text.put_back(library_dir) and carried
    answer = {**_nothing_brought(None), "media_kept": media_kept}
    if old_dir is None:
        return answer
    library_restore_sql.raise_drama_sequence(os.path.join(library_dir, "library.db"), os.path.join(old_dir, "dramas"))
    left = library_restore_sql.folders_left_behind(old_dir, zipped | set(_RESTORE_MEDIA_DIRS + _REBUILDABLE))
    titles, files = library_copy_media.only_in(
        old_dir, library_dir, {*DATABASES, *_RESTORE_SKIPPED_SIDECARS, *_REBUILDABLE, *kept},
        {info.filename.replace("\\", "/"): info for info in infos})
    if keep or left or titles or files or titles is None or not carried:
        return {**answer, "previous_library_kept": True, "titles_left_behind": titles or 0,
                "files_left_behind": files, "folders_left_behind": left}
    shutil.rmtree(old_dir, ignore_errors=True)
    return answer
