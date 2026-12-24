"""
db -- local SQLite-backed library for the subtitler app.

Everything lives in ./library/library.db plus per-drama folders under
./library/dramas/<id>/ for audio and novel reference files. This is
all local -- nothing leaves your machine except the actual translation
API calls.
"""

import contextlib
import functools
import hashlib
import os
import re
import sqlite3
import json
import threading
import typing
import weakref
from urllib.parse import quote

import portable

# Next to the code for a source checkout; the per-user data folder for an
# installed copy (portable.data_dir()).
LIBRARY_DIR = os.path.join(portable.data_dir(), "library")
DRAMAS_DIR = os.path.join(LIBRARY_DIR, "dramas")
DB_PATH = os.path.join(LIBRARY_DIR, "library.db")
BENCHMARK_DIR = os.path.join(LIBRARY_DIR, "benchmark_cases")
VOICE_BANK_DIR = os.path.join(LIBRARY_DIR, "voice_bank")

# Whether the library dir/schema have been initialized for the *current*
# LIBRARY_DIR. Left False here so importing this module alone never touches
# disk -- initialization happens lazily, on first real call to get_conn()
# (see _ensure_ready() below), not at import time. This is what keeps
# `import db` safe to do before the test suite's `isolated_db` fixture has
# had a chance to redirect the path via configure_library_dir().
_db_ready = False

# Held while the first use migrates the schema, so another thread waits for
# it instead of getting a connection to a half-migrated database. Re-entrant:
# init_db() calls get_conn() on the same thread.
_init_lock = threading.RLock()
_db_initializing = False
_opening_for_server = False


def configure_library_dir(path: str):
    """Redirects the library to a different directory -- used by the
    test suite to point at a temp directory instead of the real
    library, so tests never touch your actual data. Not something
    you'd normally call yourself."""
    global LIBRARY_DIR, DRAMAS_DIR, DB_PATH, BENCHMARK_DIR, VOICE_BANK_DIR, _db_ready
    # Under the init lock: a first use still migrating the old path would
    # otherwise mark the new, unmigrated path ready when it finishes.
    with _init_lock:
        close_idle_connections()
        LIBRARY_DIR = path
        DRAMAS_DIR = os.path.join(LIBRARY_DIR, "dramas")
        DB_PATH = os.path.join(LIBRARY_DIR, "library.db")
        # Every library path is redirected, BENCHMARK_DIR included, or a test
        # of the benchmark case upload path would write into the real library.
        BENCHMARK_DIR = os.path.join(LIBRARY_DIR, "benchmark_cases")
        VOICE_BANK_DIR = os.path.join(LIBRARY_DIR, "voice_bank")
        os.makedirs(DRAMAS_DIR, exist_ok=True)
        # The new path hasn't been initialized yet -- clear readiness so the
        # next get_conn() (or an explicit init_db() call) sets it up there
        # rather than assuming the old path's readiness still applies.
        _db_ready = False


# Connections opened but not yet closed: thread ident -> list of weak
# references, one per get_conn() call that thread still has open. A list,
# because a thread may legitimately hold more than one at a time: a helper
# that calls get_conn() while its caller still holds a connection (possibly
# mid-transaction) must get a second connection, not close the caller's,
# which would silently roll back the caller's uncommitted writes.
#
# Weak references, so the registry never keeps a connection alive by
# itself: a connection its caller dropped without close() is closed (and
# any open transaction rolled back) by garbage collection -- the cycle
# collector, since sqlite3's statement cache refers back to its connection.
#
# The sweep in _close_leaked_connections only ever closes connections whose
# owning thread has died -- a dead thread can never touch them again, so
# there's no race. background_jobs.py runs real threading.Thread workers
# that call straight into db concurrently with the request threads, and
# a live thread's still-open connection is never closed by anyone else
# (an earlier version that did reliably broke the other thread's very next
# statement with "Cannot operate on a closed database").
#
# Only the owning thread changes its own list; other threads only pop the
# entry of a thread that has died.
_open_connections = {}


class _TrackedConnection(sqlite3.Connection):
    """Deregisters itself on close, so a normal call leaves nothing behind.
    sqlite3.Connection forbids assigning to .close (and plain instances
    can't be weakly referenced), so subclassing via connect(factory=...) is
    the supported way to hook it. A connection is closed by the thread
    that opened it (see _open_connections above), so only that thread's
    own list is looked at here."""

    # Set by get_conn on a connection the pool may take back (see _idle below).
    _pool_stamp: tuple | None = None
    _in_pool = False
    # The thread that has it checked out. Only that thread's close() counts: a stale second close
    # from a caller that already gave the connection back must not touch whoever has it now.
    _owner: int | None = None

    def close(self):
        if self._pool_stamp is not None:
            with _pool_lock:
                if self._in_pool or self._owner != threading.get_ident():
                    return
                self._owner = None
        self._deregister()
        if self._pool_stamp is not None and self._give_back():
            return
        super().close()

    def _deregister(self):
        # Normally the closing thread's own list; a close from another thread still finds it.
        for ident in [threading.get_ident(), *_open_connections]:
            refs = _open_connections.get(ident)
            if refs is None:
                continue
            refs[:] = [r for r in refs if r() is not None and r() is not self]
            if not refs:
                _open_connections.pop(ident, None)

    def _give_back(self) -> bool:
        """Keeps this connection for the next get_conn() instead of closing it, which skips the
        ~1 ms schema parse a fresh connection pays. Only a connection that is back to its default
        state and still points at the file on disk is kept."""
        try:
            # A SELECT cursor still open here keeps its read snapshot, and Python offers no way to
            # reset it; callers read their rows before closing (fetchall), as this module does.
            if self.in_transaction:
                self.rollback()
            if (self.row_factory is not sqlite3.Row or self.isolation_level != ""
                    or _file_stamp(DB_PATH) != self._pool_stamp):
                return False
            if _wal_has_content():
                # Writes since the last checkpoint: SQLite folds the log into library.db when the
                # last connection closes, and code that copies the file relies on that. Closing the
                # idle ones too lets this close be the last.
                close_idle_connections()
                super().close()
                _keep_one_open(self._pool_stamp)
                return True
            with _pool_lock:
                if len(_idle) >= _POOL_MAX_IDLE:
                    return False
                self._in_pool = True
                _idle.append(self)
            return True
        except sqlite3.Error:
            return False


# Connections handed back by close() and waiting for the next get_conn(). A pool of whole
# connections, not one shared per thread: a caller that opens a second connection while it
# holds the first (a helper called mid-transaction) must get its own, so nothing is shared
# while in use. check_same_thread=False (see get_conn) lets any thread take an idle one.
_idle: list = []
_pool_lock = threading.Lock()
_POOL_MAX_IDLE = 8
# sqlite3.connect's default wait for a lock, 5 s.
_BUSY_TIMEOUT_MS = 5000
# BAIHE_DB_POOL=0 opens a fresh connection every time again.
_POOL_ENABLED = os.environ.get("BAIHE_DB_POOL", "1") != "0"


def _file_stamp(path: str):
    """Identifies the file behind `path`: a restore or a delete-and-recreate puts a different
    file there, and a connection to the old one must not be reused."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (os.path.abspath(path), st.st_dev, st.st_ino)


def _wal_has_content() -> bool:
    try:
        return os.path.getsize(DB_PATH + "-wal") > 0
    except OSError:
        return False


def close_idle_connections() -> None:
    """Closes every connection the pool holds. A library restore or reset renames the folder,
    which Windows refuses while a file in it is open."""
    with _pool_lock:
        idle, _idle[:] = list(_idle), []
    for conn in idle:
        conn._in_pool = False
        try:
            sqlite3.Connection.close(conn)
        except sqlite3.Error:
            pass


def _keep_one_open(stamp) -> None:
    """Puts one fresh connection in the pool, as the next get_conn() would
    open anyway: a process that uses the library then always holds the file,
    which is how an upgrade in another process sees it is not alone."""
    try:
        # mode=rw: never creates a library that was just moved away.
        conn = sqlite3.connect(f"file:{quote(os.path.abspath(DB_PATH))}?mode=rw", uri=True,
                               factory=_TrackedConnection, check_same_thread=False)
    except sqlite3.Error:
        return
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()   # connecting alone opens nothing
        with _pool_lock:
            if len(_idle) < _POOL_MAX_IDLE and _file_stamp(DB_PATH) == stamp:
                conn._pool_stamp = stamp
                conn._in_pool = True
                _idle.append(conn)
                return
    except sqlite3.Error:
        pass
    sqlite3.Connection.close(conn)


def _take_idle(stamp):
    with _pool_lock:
        while _idle:
            conn = _idle.pop()
            if conn._pool_stamp == stamp:
                conn._in_pool = False
                return conn
            conn._in_pool = False
            try:
                sqlite3.Connection.close(conn)
            except sqlite3.Error:
                pass
    return None


def _close_leaked_connections():
    # Snapshot the registered threads first: a thread that registers after this
    # point is not in the list being swept, so it can't look dead because it
    # started after the live-thread set was taken.
    registered = list(_open_connections)
    alive_idents = {t.ident for t in threading.enumerate()}
    for ident in registered:
        if ident in alive_idents:
            continue  # possibly still in ordinary use by a live thread -- not a leak
        for ref in _open_connections.pop(ident, ()):
            leaked = ref()
            if leaked is None:
                continue
            try:
                sqlite3.Connection.close(leaked)
            except Exception:
                # Already popped from _open_connections above, so a failed
                # close here would otherwise vanish silently -- untracked and
                # never actually closed, holding its WAL handle open for the
                # rest of the process's life with no future get_conn() call
                # ever retrying it. Log so that's visible instead of invisible.
                import applog  # local import: applog imports db, so this can't be top-level
                applog.get_logger().warning(
                    "Failed to close a leaked db connection; it may stay open "
                    "for the rest of this process's life.", exc_info=True)


def _ensure_ready():
    """Creates the library dir and schema for the current LIBRARY_DIR, the
    first time any real database operation runs -- not at import time.
    _db_ready is set only once init_db() has finished; until then other
    threads wait on _init_lock, and init_db()'s own get_conn() calls on this
    thread return early through _db_initializing."""
    global _db_ready, _db_initializing
    if _db_ready:
        return
    with _init_lock:
        if _db_ready or _db_initializing:
            return
        _db_initializing = True
        try:
            settle_library_folder(LIBRARY_DIR)
            os.makedirs(DRAMAS_DIR, exist_ok=True)
            # Left unset on failure, so a refused (newer) database is refused
            # again by the next caller instead of being used unmigrated.
            init_db()
            _db_ready = True
            if not _opening_for_server:
                confirm_upgrade(tries=5)   # a CLI or tool is about to use the library
        finally:
            _db_initializing = False


def close_this_threads_connections() -> None:
    """Closes the pool and whatever this thread still has open, for work that
    needs the library files to itself. Nothing may use them after."""
    close_idle_connections()
    for ref in _open_connections.pop(threading.get_ident(), ()):
        conn = ref()
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                sqlite3.Connection.close(conn)


def open_for_server():
    """init_db() for the server's start. An upgrade it runs stays unconfirmed
    until the server answers a request, unlike one any other process runs."""
    global _opening_for_server
    _opening_for_server = True
    try:
        init_db()
    finally:
        _opening_for_server = False


def opening_for_server() -> bool:
    return _opening_for_server


def get_conn():
    _ensure_ready()
    _close_leaked_connections()
    # check_same_thread=False: needed for the sweep above -- closing a
    # connection whose owning thread has died, which sqlite3 forbids by
    # default even though it's safe (a dead thread can never race with us).
    path = getattr(_path_override, "path", None) or DB_PATH
    stamp = _file_stamp(path) if _POOL_ENABLED and path == DB_PATH else None
    if stamp is not None:
        conn = _take_idle(stamp)
        if conn is not None:
            # Pragmas can be changed per connection by a caller; this one is load-bearing (see below).
            conn.execute("PRAGMA foreign_keys = ON")
            # A caller may have shortened the wait (job_store, gpu_slots do).
            conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            conn._owner = threading.get_ident()
            refs = _open_connections.setdefault(threading.get_ident(), [])
            refs[:] = [r for r in refs if r() is not None]
            refs.append(weakref.ref(conn))
            return conn
    conn = typing.cast(_TrackedConnection, sqlite3.connect(path, factory=_TrackedConnection, check_same_thread=False))
    conn.row_factory = sqlite3.Row
    # SQLite leaves foreign keys off by default, per connection, so every
    # connection has to turn them on or ON DELETE CASCADE silently no-ops.
    conn.execute("PRAGMA foreign_keys = ON")
    if path != DB_PATH:
        # migrate_database_file on a staged restore copy: no schema-defined
        # function calls (the restore allows only plain tables/indexes).
        conn.execute("PRAGMA trusted_schema = OFF")
    # WAL: readers (job threads, the API, cli.py) and the one writer don't
    # block each other; it is also why snapshot_database uses the backup API.
    # Under WAL, every read-then-write transaction in this module starts with
    # BEGIN IMMEDIATE: a deferred BEGIN takes the write lock only at its first
    # write, and if another connection committed in between, that upgrade
    # fails at once with "database is locked" instead of waiting.
    conn.execute("PRAGMA journal_mode = WAL")
    conn._pool_stamp = stamp
    conn._owner = threading.get_ident()
    refs = _open_connections.setdefault(threading.get_ident(), [])
    refs[:] = [r for r in refs if r() is not None]
    refs.append(weakref.ref(conn))
    return conn


def inserted_id(cur: sqlite3.Cursor) -> int:
    """The id of the row the plain INSERT on `cur` just added. sqlite3 types
    lastrowid as optional; it is None only when no row was inserted."""
    if cur.lastrowid is None:
        raise RuntimeError("the INSERT added no row")
    return cur.lastrowid


# Per-thread redirect of get_conn(), used only by migrate_database_file.
_path_override = threading.local()


def migrate_database_file(path: str):
    """Runs init_db()'s schema creation and migrations against another
    database file (a staged library restore), in this thread only; every
    other thread keeps using DB_PATH."""
    _ensure_ready()
    _path_override.path = path
    try:
        init_db()
    finally:
        _path_override.path = None


def snapshot_database(dest_path: str):
    """Writes a consistent point-in-time copy of the database to dest_path
    using SQLite's own backup API, rather than copying library.db as a
    plain file. The database runs in WAL mode (see get_conn above), so a
    recent write can still be sitting in library.db-wal rather than in
    library.db itself -- a plain file copy of just library.db can miss it
    or land mid-write. Connection.backup() reads a transactionally
    consistent snapshot regardless of what's in the WAL file."""
    conn = get_conn()
    try:
        dest_conn = sqlite3.connect(dest_path)
        try:
            conn.backup(dest_conn)
        finally:
            dest_conn.close()
    finally:
        conn.close()


def _safe_alter(conn, sql: str):
    """Runs one `ALTER TABLE ... ADD COLUMN` from init_db()'s own
    check-then-ALTER lightweight-migration block, swallowing exactly the
    race it's there to guard against: `_ensure_ready()` calls `init_db()`
    lazily, per process, with no cross-process lock -- the API server
    and a separately-running cli.py process can both reach the same
    "column not in existing_cols yet" check at once on a fresh/upgraded database, and
    whichever ALTER runs second then hits sqlite3.OperationalError:
    duplicate column name, even though the migration itself succeeded.
    Anything else raises -- a column genuinely failing to add for a real
    reason (a locked file, a malformed DB) must not be hidden."""
    try:
        conn.execute(sql)
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e):
            raise


APP_VERSION_SETTING = "app_version_last_opened"
# The version whose program files last began to change this library. Not the
# stamp above: an app-only update's trial start keeps that at the old version,
# so that the old one can open the library again.
CHANGED_BY_SETTING = "library_changed_by_version"
# The table code a source checkout last ran on this library (_schema_fingerprint).
SCHEMA_SETTING = "library_schema_fingerprint"
# Ends the stamp's JSON while the two differ. Every version reads it as the
# same stamp, and an older release's start writes the stamp without it.
_TRIAL_MARK = " "

DAMAGED_LIBRARY_MESSAGE = (
    "The library database (library.db in the library folder) is damaged, so Baihe can't open "
    "it. Baihe did not try to repair it. To get your library back, close Baihe, move "
    "library.db, library.db-wal and library.db-shm out of the library folder, and put the "
    "library.db from your newest full backup in its place: an automatic copy in backups\\auto "
    "inside the library folder (or the folder you chose for automatic backups), or a "
    "\"Back up library\" zip. A \"just your stuff\" backup holds only one person's titles.")


_VERSION_RE = re.compile(r"^v?(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?")


def _version_tuple(text):
    """Numeric (major, minor, patch), or None for anything that isn't a
    version (a dev build, a damaged value), which is never "newer"."""
    m = _VERSION_RE.match(text.strip()) if isinstance(text, str) else None
    return tuple(int(g or 0) for g in m.groups()) if m else None


def _running_app_version():
    """None for a source checkout, which is not checked: a developer moving
    between branches must not be locked out of their own library."""
    return portable.installed_app_version()


def _running_code_version():
    """The version of the program files, or None for a source checkout."""
    return portable.app_update_version() or _running_app_version()


def library_changed_by(conn) -> str | None:
    """The version whose program files last began to change this library."""
    stamp, code = stored_app_version(conn), stored_app_version(conn, CHANGED_BY_SETTING)
    if stamp is None or code is None or code == stamp:
        return code or stamp
    raw = conn.execute("SELECT value FROM app_settings WHERE key = ?", (APP_VERSION_SETTING,)).fetchone()[0]
    # Unmarked: a release that knows only the stamp has opened it since.
    return code if raw.endswith(_TRIAL_MARK) else stamp


def stored_app_version(conn, key: str = APP_VERSION_SETTING) -> str | None:
    """The version that last opened this database. None when none is recorded
    (a brand-new database has no app_settings yet) or it isn't text (a NULL or
    number stored by hand)."""
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        return None
    try:
        stored = json.loads(row[0]) if row else None
    except (ValueError, TypeError):
        return None
    return stored if isinstance(stored, str) else None


def _checkout_stamp(stored):
    """The version a source checkout records, or None to keep the stored one.
    A checkout never lowers the stamp: a library a newer installed copy opened
    must still be refused by an older one after a checkout opened it."""
    stored_v, source_v = _version_tuple(stored), _version_tuple(portable.SOURCE_VERSION)
    if stored_v and source_v and stored_v >= source_v:
        return None
    return portable.SOURCE_VERSION


def _refuse_newer_database(stored, running):
    """An older build would silently misread columns a newer one added, so
    it must not open the database at all."""
    from lib.errors import NewerDatabaseError
    stored_v, running_v = _version_tuple(stored), _version_tuple(running)
    if stored_v and running_v and stored_v > running_v:
        raise NewerDatabaseError(
            f"This library was last opened by Baihe {stored}, but this is Baihe {running}. "
            "Upgrade Baihe, or restore a backup made before you updated, from the "
            "backups folder inside your Baihe data folder.")


def _schema_fingerprint() -> str | None:
    """What a source checkout goes by, since its version text stays the same from one pull to the
    next: a digest of the modules here that make or alter tables. None for an installed copy, whose
    version says it."""
    return None if _running_app_version() else _table_code_digest()


@functools.lru_cache(maxsize=1)
def _table_code_digest() -> str:
    """Not this file, which changes with most pulls and holds only the tables of one old migration:
    a copy for each of those would push out the ones that matter."""
    digest = hashlib.sha256()
    folder = os.path.dirname(os.path.abspath(__file__))
    for name in sorted(n for n in os.listdir(folder) if n.endswith(".py") and n != "__init__.py"):
        with open(os.path.join(folder, name), encoding="utf-8") as fh:   # text: git may change line ends
            source = fh.read()
        if "CREATE TABLE" in source or "ALTER TABLE" in source:
            digest.update(f"{name}\0{source}\0".encode())
    return digest.hexdigest()


def _write_versions(conn, stamp, code):
    mark = _TRIAL_MARK if code and code != stamp else ""
    for key, version, end in ((APP_VERSION_SETTING, stamp, mark), (CHANGED_BY_SETTING, code, ""),
                              (SCHEMA_SETTING, _schema_fingerprint(), "")):
        if version:
            conn.execute("""
                INSERT INTO app_settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """, (key, json.dumps(version) + end))


def _snapshot_before_upgrade(conn, code) -> bool:
    """Copies an existing library aside when `code` is about to change it for
    the first time. Not for a staged restore, whose live library stays as it is."""
    old = library_changed_by(conn)
    pulled = _schema_fingerprint() not in (None, stored_app_version(conn, SCHEMA_SETTING))
    if getattr(_path_override, "path", None) or not (pulled or (code and code != old)):
        return False
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if old is None and "dramas" not in tables:
        return False
    taken = take_upgrade_snapshot(old, code or old or portable.SOURCE_VERSION)
    if "app_settings" in tables:
        # Before the first change, so a start killed half-way still shows whose changes are in here.
        _write_versions(conn, stored_app_version(conn), code)
        conn.commit()
    return taken


def init_db():
    running = _running_app_version()
    with contextlib.closing(get_conn()) as conn:
        stored = stored_app_version(conn)
        if running:
            _refuse_newer_database(stored, running)
        stamp = running or _checkout_stamp(stored)
        code = _running_code_version() or stamp
        snapshot_taken = _snapshot_before_upgrade(conn, code)
        # Order matters: later steps read tables and columns that earlier
        # ones create (the ownership step needs users and app_settings).
        _create_library_tables(conn)
        _create_series_tables(conn)
        _create_series_character_picture_table(conn)
        _create_word_replacement_table(conn)
        _create_shared_glossary_tables(conn)
        _create_title_glossary_table(conn)
        _create_line_annotation_tables(conn)
        _create_bulk_job_tables(conn)
        _create_reading_tables(conn)
        _create_review_tables(conn)
        _create_misheard_table(conn)
        _create_library_tool_tables(conn)
        _create_job_tables(conn)
        _create_activity_table(conn)
        _create_usage_counts_table(conn)
        _create_metadata_research_tables(conn)
        index_built = _create_core_indexes(conn)
        _migrate_job_records_columns(conn)
        _create_auth_tables(conn)
        _migrate_line_columns(conn)
        _add_line_history_columns(conn)
        _migrate_drama_columns(conn)
        _add_topic_chapters_column(conn)
        _add_glossary_inbox_column(conn)
        _add_media_hash_column(conn)
        _add_run_summary_column(conn)
        _migrate_series_and_character_columns(conn)
        _migrate_scanlate_columns(conn)
        _migrate_bulk_job_columns(conn)
        _migrate_vocab_and_style_columns(conn)
        _migrate_ownership_columns(conn)
        link_existing_private_series(conn)
        _migrate_progress_view_prefs(conn)
        _migrate_auth_session_columns(conn)
        _grant_lines_read_for_reader_page(conn)
        _grant_library_create_to_members(conn)
        _grant_live_delayed_player_to_members(conn)
        from db import device_tokens   # owns its table; imports db, so not at the top
        device_tokens.create_tables(conn)
        from db import member_keys     # owns its table; imports db, so not at the top
        member_keys.create_tables(conn)
        _migrate_off_removed_test_engine(conn)
        _migrate_min_silence_to_new_default(conn)
        _migrate_hardsub_interval_to_new_default(conn)
        _migrate_clear_reading_speed_and_glossary_flags(conn)
        _write_versions(conn, stamp, code)
        conn.commit()
    if index_built:
        import applog  # local import: applog imports db, so this can't be top-level
        applog.get_logger().info(index_built)
    _init_benchmark_lab_schema()
    _migrate_gpu_lock_slots()
    _migrate_line_refs_to_ids()
    _add_typed_note_column()
    _create_line_ref_indexes()
    _migrate_step26e_profiles()
    _migrate_chapter_marks_per_account()
    _migrate_profiles_per_account()
    _create_account_reading_indexes()
    if snapshot_taken:
        prune_upgrade_snapshots()


from db.schema import (  # noqa: E402,F401
    CHAPTER_MARKS_DDL, _create_bulk_job_tables, _create_core_indexes, _create_library_tables,
    _create_library_tool_tables, _create_line_annotation_tables, _create_misheard_table,
    _create_metadata_research_tables, _create_reading_tables, _create_review_tables,
    ensure_legacy_bug_reports, _create_series_character_picture_table,
    _create_series_tables, _create_shared_glossary_tables, _create_title_glossary_table,
    _create_word_replacement_table)

from db.schema_system import (  # noqa: E402,F401
    _create_activity_table, _create_auth_tables, _create_job_tables, _create_usage_counts_table,
    _init_benchmark_lab_schema)


from db.migrations import (  # noqa: E402,F401
    _grant_library_create_to_members, _grant_live_delayed_player_to_members, _grant_lines_read_for_reader_page, _migrate_auth_session_columns, _migrate_bulk_job_columns,
    _add_line_history_columns, _add_topic_chapters_column, _add_glossary_inbox_column, _add_media_hash_column, _add_run_summary_column, _migrate_chapter_marks_per_account, _migrate_profiles_per_account, _migrate_drama_columns, _migrate_gpu_lock_slots, _migrate_job_records_columns,
    _add_typed_note_column, _create_account_reading_indexes, _create_line_ref_indexes, _migrate_line_columns, _migrate_line_refs_to_ids, _migrate_off_removed_test_engine, _migrate_min_silence_to_new_default, _migrate_hardsub_interval_to_new_default, _migrate_clear_reading_speed_and_glossary_flags,
    _migrate_ownership_columns, _migrate_progress_view_prefs, _migrate_scanlate_columns,
    _migrate_series_and_character_columns, _migrate_step26e_profiles,
    _migrate_vocab_and_style_columns)


# ---------------------------------------------------------------------------
# Model re-evaluation candidates and decisions
# ---------------------------------------------------------------------------

from db.model_candidates import (  # noqa: E402,F401
    create_model_candidate, find_model_candidate, get_model_candidate, latest_model_decision,
    list_model_candidates, list_model_decisions, record_model_decision,
    set_model_candidate_status)


# ---------------------------------------------------------------------------
# Line references by position (line_idx -> lines.id). The line-id rebuild in
# db/migrations.py reads these as db.<name> so a test can patch them here;
# db/reading.py and db/line_annotations.py resolve through _line_id_for_idx.
# ---------------------------------------------------------------------------

_LINE_REF_TABLES_WITH_LINE_ID = ("translation_notes", "line_emotions", "reading_history")

_LINE_REF_TABLE_DDL = {
    "translation_notes": """
        CREATE TABLE {name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            drama_id INTEGER NOT NULL,
            line_id INTEGER,
            line_idx INTEGER,
            term TEXT,
            note_type TEXT,
            note TEXT,
            created_at TEXT,
            FOREIGN KEY (drama_id) REFERENCES dramas(id) ON DELETE CASCADE,
            UNIQUE(drama_id, line_id, term)
        )""",
    "line_emotions": """
        CREATE TABLE {name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            drama_id INTEGER NOT NULL,
            line_id INTEGER,
            line_idx INTEGER,
            emotion TEXT,
            intensity REAL,
            note TEXT,
            created_at TEXT,
            FOREIGN KEY (drama_id) REFERENCES dramas(id) ON DELETE CASCADE,
            UNIQUE(drama_id, line_id)
        )""",
}
_LINE_REF_TABLE_COLUMNS = {
    "translation_notes": ("drama_id", "line_idx", "term", "note_type", "note", "created_at"),
    "line_emotions": ("drama_id", "line_idx", "emotion", "intensity", "note", "created_at"),
}
_LINE_ID_FOR_IDX_SQL = ("(SELECT l.id FROM lines l WHERE l.drama_id = t.drama_id "
                        "AND l.idx = t.line_idx ORDER BY l.id LIMIT 1)")


def _line_id_for_idx(conn, drama_id, line_idx):
    if line_idx is None:
        return None
    row = conn.execute("SELECT id FROM lines WHERE drama_id = ? AND idx = ? ORDER BY id LIMIT 1",
                       (drama_id, int(line_idx))).fetchone()
    return row["id"] if row else None


def drama_dir(drama_id: int) -> str:
    d = os.path.join(DRAMAS_DIR, str(drama_id))
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Media journal: drama folders moved in by a backup import or restore
# ---------------------------------------------------------------------------
# A staging folder with no journal moved nothing yet; one this young may
# belong to an import in another process that hasn't taken its lock yet.
STALE_MEDIA_STAGING_SECONDS = 24 * 3600
# One lock per process for every import and recovery; db/media_journal.py
# reads it as db._media_lock so no submodule holds its own copy.
_media_lock = threading.RLock()


from db.media_journal import (  # noqa: E402,F401
    MEDIA_STAGING_PREFIX, MEDIA_MARKER, DramaFolderConflict, _lock_file, _release_lock,
    new_media_staging, write_media_journal, move_staged_folder, finish_media_staging,
    recover_media_imports, claim_new_drama_folder)


from db.job_checkpoints import record_checkpoint_unit  # noqa: E402,F401
from db.line_provenance import carry_line_provenance, latest_line_provenance, provenance_hash  # noqa: E402,F401


from db.library_folder import (  # noqa: E402,F401
    PRE_RESTORE_MARKER, fsync_dir, hold_restore_lock, is_kept_copy_name, library_is_away, library_is_missing,
    library_startup_notes, recover_interrupted_restore, release_restore_lock, settle_library_folder)

from db.upgrade_snapshot import (  # noqa: E402,F401
    confirm_upgrade, prune as prune_upgrade_snapshots, take as take_upgrade_snapshot)


# ---------------------------------------------------------------------------
# Dramas CRUD
# ---------------------------------------------------------------------------

from db.dramas import (  # noqa: E402,F401
    count_dramas_owned_by, create_drama, delete_drama, drama_has_translated_lines, drama_visible_sql, earlier_episode_summaries,
    get_drama, has_at_least_dramas, series_title_stats,
    get_library_stats, line_progress_by_drama, list_dramas, list_dramas_by_series, list_dramas_by_series_ids,
    list_dramas_recently_active,
    search_lines_globally, set_status_if, set_status_unless, promote_to_translated, LATER_THAN_TRANSLATED, set_media_hash_if_unchanged, clear_media_hash, restore_source_video, clear_source_video, save_run_summary, update_drama, update_drama_if, ORGANIZATIONAL_TAGS, MERGED_TAG, PRIVATE_ON_LEAVING_SQL,
    has_custom_tag, set_custom_tag)


# ---------------------------------------------------------------------------
# Lines CRUD
# ---------------------------------------------------------------------------

from db.lines import (  # noqa: E402,F401
    line_value, update_line_fields_if, update_lines_fields_if_many, save_lines,
    FULL_SYNC, UndeclaredLineWrite, adopt_job_scope, check_line_fields, current_job_scope, job_line_fields,
    line_ids_with_refs, load_lines, load_line_page, line_reading_stats, line_text_stamp,
    load_line_objects, load_line_ids, load_line_index, has_lines, line_ids_exist, drama_ids_with_lines, set_line_confidences,
    LineText, load_line_texts, settle_copied_marks, list_marked_lines)


from db.speakers import (  # noqa: F401
    upsert_character,
    name_unnamed_speakers,
    list_characters,
    clear_character_series_link, unlink_speakers_of_other_series,
    prune_unused_speaker_rows,
    rename_speaker_atomic,
    set_line_speakers_atomic,
    MERGE_ROW_FIELDS,
    MERGE_UNDO_TTL_SECONDS,
    merge_speakers_atomic,
    undo_merge_speakers_atomic,
    drop_speaker_merge_undos,
    live_speaker_merge_undo_clips,
    retire_speaker_merge_undos,
    upsert_series_character,
    count_series_characters_by_series,
    insert_series_character,
    update_series_character,
    list_series_characters,
    delete_series_character,
    save_series_character_picture,
    series_character_picture_versions,
    get_series_character_picture,
    delete_series_character_picture,
    update_series_character_voice_fingerprint,
    list_series_character_links,
    set_series_character_voice_fingerprint,
    accept_voice_link,
    remember_speaker_as_series_character,
    dismiss_voice_suggestion,
    list_dismissed_voice_suggestions,
    list_characters_with_series_names,
    save_voice_bank_entry,
    list_voice_bank_entries,
    get_voice_bank_entry,
    voice_bank_clip_path,
    apply_voice_bank_entry,
    rename_voice_bank_entry,
    set_voice_bank_private,
    set_series_character_voice,
    update_voice_bank_details,
    replace_voice_bank_clip,
    get_series_character_voice,
    remember_series_character_voice_design,
    delete_voice_bank_entry,
)


from db.comic_pages import (  # noqa: F401
    create_page,
    update_page,
    list_pages,
    page_progress_by_drama,
    page_filenames_by_drama,
    get_page,
    move_pages,
    BUBBLE_EDIT_FIELDS,
    update_bubble_fields,
    update_bubbles_together,
    replace_bubbles_if_unchanged,
    EDIT_HISTORY_LIMIT,
    MAX_REGIONS_PER_PAGE,
    edit_history_depth,
    edit_region,
    create_region,
    delete_region,
    undo_region_edit,
    load_erase_marks,
    set_page_checked,
    add_erase_marks,
    save_bubbles,
    load_bubbles,
    list_bubbles_for_drama,
)


# ---------------------------------------------------------------------------
# Known titles (searchable discovery library, separate from your working
# drama catalog -- import a known_title into `dramas` when you're ready
# to actually work on it)
# ---------------------------------------------------------------------------

from db.known_titles import (  # noqa: E402,F401
    count_known_titles_by, create_known_title, delete_known_title, list_known_titles)


# ---------------------------------------------------------------------------
# Series & shared glossaries (terms consistent across multiple dramas of
# the same series, e.g. book 1/2/3 of the same title by the same author)
# ---------------------------------------------------------------------------

from db.glossary import (  # noqa: E402,F401
    bump_translation_memory_use, create_series, get_or_create_series, get_series_id_by_name,
    import_translation_memory, insert_glossary_term_if_absent, list_series, list_translation_memory,
    list_translation_memory_for_sources, translation_memory_stamp, memory_changes_since, put_back_translation_memory, record_translation_memory, replace_in_translation_memory, update_glossary_term,
    upsert_glossary_term, count_glossary_terms_by_series, list_glossary_terms, list_glossary_dismissals,
    list_dismissed_glossary_terms, add_glossary_dismissals, remove_glossary_dismissals,
    delete_glossary_term, list_word_replacements, save_word_replacement, delete_word_replacement)

from db.misheard import add_misheard_keep, clear_misheard_keeps, list_misheard_keeps  # noqa: E402,F401

from db.title_glossary import (  # noqa: E402,F401
    get_title_glossary_series, link_existing_private_series, link_title_glossary, list_run_glossary_terms,
    make_title_series, title_only_terms)

from db.shared_glossary import (  # noqa: E402,F401
    term_key as glossary_term_key,
    create_group as create_shared_glossary_group, detach_owner_groups as detach_shared_glossary_owner_groups,
    delete_group as delete_shared_glossary_group,
    delete_group_term as delete_shared_glossary_term, get_group as get_shared_glossary_group,
    get_series_group_id as get_series_shared_group_id, list_effective_glossary_terms,
    list_group_terms as list_shared_glossary_terms, list_groups as list_shared_glossary_groups,
    save_group_term as save_shared_glossary_term, set_series_group as set_series_shared_group)


# ---------------------------------------------------------------------------
# Translation notes (idioms, wordplay, meaningful names, allusions)
# ---------------------------------------------------------------------------

from db.line_annotations import (  # noqa: E402,F401
    attached_by_line, delete_translation_note, id_if_free, line_emotion_ids, list_translation_notes,
    load_consistency_issues, load_emotions, move_clashing_notes, put_back_attached,
    save_consistency_issues, save_emotions, save_translation_notes)


# ---------------------------------------------------------------------------
# Progress tracking & reading history
# ---------------------------------------------------------------------------

from db.reading import (  # noqa: E402,F401
    clear_reading_history, get_chapter_marks, get_personal_notes,
    get_progress, list_continue_reading, list_reading_history, month_recap,
    get_view_prefs, reading_marks_by_drama, save_personal_notes, save_progress, save_view_prefs,
    remap_last_pages, set_chapter_marks, list_watch_bookmarks, add_watch_bookmark, set_watch_bookmark_note, delete_watch_bookmark)


# ---------------------------------------------------------------------------
# Translation versions -- keep alternate translations side by side
# ---------------------------------------------------------------------------

from db.translation_versions import (  # noqa: E402,F401
    PLAIN_VERSIONS, delete_translation_version, get_translation_version, list_translation_versions,
    pack_old_translation_versions,
    save_translation_version, set_active_translation_version)


# ---------------------------------------------------------------------------
# Universe wiki -- accumulating encyclopedia, spoiler-bounded
# ---------------------------------------------------------------------------

from db.wiki import (  # noqa: E402,F401
    clear_wiki, list_wiki_entries, upsert_wiki_entry)


# ---------------------------------------------------------------------------
# Adaptive style -- learn translation preferences from your edits
# ---------------------------------------------------------------------------

from db.style import (  # noqa: E402,F401
    STYLE_HISTORY_KEEP, get_style_profile, list_edit_samples, list_source_edits,
    record_edit_sample, record_source_edits, clear_deleted_title_source_edits,
    replace_style_profile, restore_style_profile, save_style_profile)


# ---------------------------------------------------------------------------
# Workspace-configuration presets -- library-level, reusable
# across unrelated series/projects. See the `presets` table's own comment
# in db/schema.py for why deleting/renaming one never touches a drama it was
# previously applied to: nothing else references presets.id at all.
# ---------------------------------------------------------------------------

from db.presets import (  # noqa: E402,F401
    delete_preset, insert_preset, list_presets, rename_preset, save_preset,
    set_default_preset, set_preset_engine_model, update_preset)


# ---------------------------------------------------------------------------
# Line history / undo -- snapshots taken before risky bulk operations
# (force re-translate, merge) so you can roll back to a previous version
# instead of losing translation work with no way back.
# ---------------------------------------------------------------------------

from db.line_history import (  # noqa: E402,F401
    MAX_SNAPSHOT_WORD_BYTES, PLAIN_SNAPSHOTS, get_line_history_snapshot, list_line_history,
    save_line_history_snapshot)


from db.capture_notes import add_capture_note, list_capture_notes  # noqa: E402,F401


# ---------------------------------------------------------------------------
# Vocab lookups (persisted Reader click-to-define history, for export)
# ---------------------------------------------------------------------------

from db.vocab import (  # noqa: E402,F401
    list_vocab_lookups, save_vocab_lookup, set_vocab_export_rich)


from db.activity import add_activity, gpu_rows_since, list_activity  # noqa: E402,F401
from db.usage_counts import (  # noqa: E402,F401
    add_usage_counts, ai_operation_days, job_id_days, prune_usage_counts, read_usage_counts)
from db.usage import (  # noqa: F401
    log_usage,
    on_spend,
    on_member_spend,
    set_price_unknown_lookup,
    set_spender_lookup,
    spending_for,
    run_spending_for,
    current_spender,
    MONTHLY_SPEND_RESET_KEY,
    get_month_spend_reset_at,
    get_logged_month_spend,
    get_imported_month_spend,
    get_month_spend,
    get_month_spend_by_user,
    get_month_unpriced_calls,
    get_logged_user_month_spend,
    get_user_month_spend,
    usage_recost_candidates,
    apply_usage_recost,
    undo_usage_recost,
    get_usage_summary,
    get_usage_by_drama,
    get_spend_for_dramas,
    get_drama_spend_by_operation,
    save_translate_history,
    list_translate_history,
    clear_translate_history,
)
from db.app_settings import (  # noqa: F401
    app_settings_read_memo,
    get_app_setting,
    set_app_setting,
    update_app_setting,
    get_research_cache,
    put_research_cache,
    RESEARCH_RESULT_TTL_DAYS,
    put_research_result,
    get_research_result,
    add_field_provenance,
    list_field_provenance,
)
from db.job_records import (  # noqa: F401
    save_job_record,
    touch_job_records,
    list_job_records,
    list_job_record_fingerprints,
    fresh_active_job_ids,
    get_job_record,
    delete_job_record,
    delete_finished_job_record,
    clear_all_job_records,
)


# ---------------------------------------------------------------------------
# Bulk (batch-API / off-peak) translation jobs
# ---------------------------------------------------------------------------

from db.bulk_jobs import (  # noqa: E402,F401
    BULK_PENDING_STATUSES, count_bulk_job_lines, create_bulk_job, get_bulk_job,
    list_bulk_job_lines, list_bulk_jobs, list_unbilled_bulk_estimates, unbilled_bulk_usd_by_user,
    unbilled_bulk_usd_for_user,
    set_bulk_job_line_result_texts, set_bulk_job_status_if, update_bulk_job)


from db.benchmark import (  # noqa: F401
    create_benchmark_case,
    list_benchmark_cases,
    delete_benchmark_case,
    create_benchmark_lab_case,
    update_benchmark_case_texts,
    list_benchmark_case_edits,
    set_benchmark_case_excluded,
    create_benchmark_clip_cases,
    list_benchmark_cases_by_clip,
    count_benchmark_cases_with_file,
    get_benchmark_case,
    find_benchmark_case,
    create_benchmark_session,
    update_benchmark_session,
    delete_benchmark_sessions,
    get_benchmark_session,
    list_benchmark_sessions,
    save_benchmark_result,
    list_benchmark_results,
    set_benchmark_judge,
    save_benchmark_pick,
    list_benchmark_picks,
)


# ---------------------------------------------------------------------------
# Full reset -- wipes everything, for starting over during testing
# ---------------------------------------------------------------------------

def id_counters(conn, schema: str = "main") -> dict:
    """{table: the highest id it ever gave out}, for raise_id_counters."""
    if not conn.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE name = 'sqlite_sequence'").fetchone():
        return {}
    return dict(conn.execute(f"SELECT name, seq FROM {schema}.sqlite_sequence").fetchall())


def raise_id_counters(conn, counters: dict) -> None:
    """New rows of `conn`'s main database get ids above `counters`, those of a library it replaces. What outlives that
    library (sources.db, the Trash) names titles and accounts by id, so a second one with an old id would get its
    leftovers. The caller commits."""
    for table, seq in counters.items():
        conn.execute("INSERT INTO main.sqlite_sequence (name, seq) SELECT ?1, 0 WHERE NOT EXISTS "
                     "(SELECT 1 FROM main.sqlite_sequence WHERE name = ?1)", (table,))
        conn.execute("UPDATE main.sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?", (seq, table))


def reset_library():
    """
    Deletes the database, every drama's files, and the cached CC-CEDICT
    dictionary, then reinitializes an empty schema, whose ids go on from
    the old ones. Irreversible -- callers must get explicit confirmation
    before calling this; nothing here asks again.

    Closes any connections this process still holds open first (WAL mode
    leaves -wal/-shm files that must go too, or a stale one can confuse
    the next connection).

    cedict.txt re-downloads automatically the next time it's needed (see
    dictionary.py's _ensure_cedict()) -- it's a generic reference file,
    not drama data, but "reset everything" should mean everything
    downloaded, not just the per-drama folders.
    """
    import shutil

    with contextlib.closing(get_conn()) as conn:
        counters = id_counters(conn)
    _close_leaked_connections()
    # The calling thread's own leftovers too: an open handle blocks removing
    # the files on Windows.
    close_this_threads_connections()
    for suffix in ("", "-wal", "-shm", "-journal"):
        # A job thread closing its last connection can checkpoint and delete
        # the -wal/-shm files between a check and the remove, so just try.
        try:
            os.remove(DB_PATH + suffix)
        except FileNotFoundError:
            pass
    if os.path.isdir(DRAMAS_DIR):
        shutil.rmtree(DRAMAS_DIR)
    cedict_path = os.path.join(LIBRARY_DIR, "cedict.txt")
    if os.path.exists(cedict_path):
        os.remove(cedict_path)
    os.makedirs(DRAMAS_DIR, exist_ok=True)
    init_db()
    with contextlib.closing(get_conn()) as conn:
        raise_id_counters(conn, counters)
        conn.commit()


from db.auth import (  # noqa: F401
    auth_create_user,
    auth_update_user,
    auth_bind_google_sub,
    get_item_ownership,
    assign_drama_series,
    unassign_drama_series,
    set_item_private,
    set_item_owner,
    series_has_unowned_drama,
    rename_series, series_content_counts, delete_series, copy_series_terms, TERM_COLUMNS,
    update_series_instructions, set_series_defaults,
    get_series_auto_pipeline, set_series_auto_pipeline, list_series_auto_pipelines, set_series_speaker_mode, get_series_speaker_mode,
    set_series_streamer,
    apply_series_settings, get_series_speaker_colours, set_series_speaker_colours,
    list_item_sharing,
    auth_get_user,
    auth_get_user_by_email,
    auth_get_user_by_sub,
    auth_list_users,
    auth_get_permissions,
    auth_grant_permission,
    auth_revoke_permission,
    auth_insert_session,
    auth_rotate_session,
    auth_get_session_by_hash,
    auth_touch_session,
    auth_delete_session,
    auth_delete_user_sessions,
    auth_delete_stale_sessions,
    auth_list_sessions,
    auth_insert_audit,
    auth_delete_audit_before,
    auth_list_audit,
    auth_list_audit_actions,
    auth_deactivate_user_keeping_an_admin,
    auth_revoke_admin_keeping_an_admin,
    auth_delete_inactive_member,
)
