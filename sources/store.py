"""
sources/store.py -- persistence for the source-adapter system.

Kept in its own SQLite file (`<library>/sources.db`) rather than as new
tables in db.py: this whole system is a separate domain from the drama/
line data, and a separate file means nothing here can ever interfere
with db.save_lines() or a library backup/restore. The path is read from
db.LIBRARY_DIR at call time, so the tests' `isolated_db` fixture
redirects it along with everything else.
"""

import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from typing import Optional

import db
from lib import sqlite_check
from engine_backends.shared import (RELATIVE_QUERY, SENSITIVE_PATH_SEGMENT, redact_for_storage,
                                    safe_url, scrub_url_credentials)

log = logging.getLogger(__name__)

# Concrete starting defaults, plus the cache mode
# and the chapter-check schedule. All user-editable in Settings.
DEFAULT_SETTINGS = {
    # Seconds between requests to one source, picked fresh at random in
    # this range for every request. Raised from 1-3s after a real live
    # pass (2026-09-27) got throttled mid-read on a site that had been
    # answering fine: a steady 1-3s is quick and regular enough to read
    # as automated, and the cost of being slower is patience, while the
    # cost of being blocked is the source not working at all. A source
    # can still insist on more via its own robots.txt crawl delay
    # (`host_min_interval`), which is a floor, never lowered by this.
    "pace_min_delay": 3.0,
    "pace_max_delay": 8.0,
    "max_concurrent": 1,            # requests in flight per source
    "max_retries": 3,               # for 429/5xx/timeouts only -- never for a challenge
    "backoff_base": 2.0,            # seconds; doubles each retry
    # A longer pause every N requests to one source (N picked at random in
    # this range each time), on top of the ordinary per-request gap above --
    # a person would set the app down and come back rather than keep an
    # evenly spaced request rate going for a whole session. Either bound at
    # 0 disables it.
    "session_break_min_requests": 8,
    "session_break_max_requests": 20,
    "session_break_min_delay": 30.0,
    "session_break_max_delay": 90.0,
    "unavailable_backoff": 300.0,   # seconds a 🔴 source is left alone after failing
    "cache_mode": "temporary",
    # Roadmap 111: a size ceiling (MB) for what the keep_originals /
    # keep_both cache modes retain. 0 = no limit. Least recently used
    # content is removed first, after each import (sources.cache).
    "cache_max_mb": 0,
    "check_interval_hours": 24,
    "auto_queue_new_chapters": False,
    "demo_source_enabled": False,
    "disabled_sources": [],
    "reopened_sources": [],
    "source_pace": {},              # source -> careful|normal|fast; absent means the profile's default
    "adult_sources": [],            # sources the person opted in to adult-flagged works for
    "extraction_diagnostics": False,  # Always show Review Extraction + diagnostics
    # Sites without a reader that links may be imported from away from the PC.
    "import_allowed_hosts": [],
    "blacktoon_host": "",
    # An HTTP(S) proxy URL (e.g. "http://127.0.0.1:8080") every
    # source adapter's requests go through. Empty (the default) means no
    # proxy -- direct connections, unchanged from before this setting
    # existed. HTTP(S) only, not SOCKS -- that needs the optional PySocks
    # package, which this app doesn't currently install.
    "http_proxy_url": "",
    # Whether the browser extension's localhost endpoint runs.
    # Off by default -- it opens a port, so it's opt-in, never something
    # a fresh install starts on its own. Persisted here because the flag
    # has to survive a restart (api/background.py reads it at startup);
    # it is not a secret, and the endpoint's token is deliberately NOT
    # stored here -- see page_server.token_path().
    "page_server_enabled": False,
}


def db_path() -> str:
    return os.path.join(db.LIBRARY_DIR, "sources.db")


def cache_dir() -> str:
    return os.path.join(db.LIBRARY_DIR, "source_cache")


BROWSER_PROFILES_DIRNAME = "profiles"


def browser_profiles_root() -> str:
    """Persistent browser profiles (sign-in state). A library restore keeps
    the current ones rather than taking them from the upload
    (services/library_restore_service.restore_kept_names)."""
    return os.path.join(db.LIBRARY_DIR, BROWSER_PROFILES_DIRNAME)


def browser_profile_dir(key: str) -> str:
    """`profiles/<source>/` -- one Chromium profile per source (or per
    domain, for a pasted URL no adapter covers)."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", key or "").strip("._") or "_"
    return os.path.join(browser_profiles_root(), safe)


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_health (
    source TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_success REAL,
    last_failure REAL,
    last_error_type TEXT,
    last_error TEXT,
    last_latency REAL,
    unavailable_until REAL
);
-- How each part of a fetch last went, so one part failing shows while the rest of the site works. Only the kind of
-- error is kept, never its text: these rows outlive the fetch, and the text can name what someone was reading.
CREATE TABLE IF NOT EXISTS source_stage_health (
    source TEXT NOT NULL,
    stage TEXT NOT NULL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_success REAL,
    last_failure REAL,
    last_error_type TEXT,
    PRIMARY KEY (source, stage)
);
CREATE TABLE IF NOT EXISTS source_capabilities (
    source TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at REAL NOT NULL
);
-- One row = the person marked this source as working only through the browser
-- extension. A separate table (not the capabilities JSON) so a tier test, which
-- rewrites that record, can never wipe the marker.
CREATE TABLE IF NOT EXISTS source_extension_only (
    source TEXT PRIMARY KEY,
    marked_at REAL NOT NULL,
    marked_by_user_id INTEGER,
    note TEXT NOT NULL DEFAULT ''
);
-- Sites only the phone's own web view can open: the owner saves them once here and every phone
-- lists them, so nobody types an address on a phone. The server never fetches these addresses.
CREATE TABLE IF NOT EXISTS phone_sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    lang TEXT NOT NULL,
    added_at REAL NOT NULL
);
-- A phone's followed titles and read marks, kept per account so clearing the phone's browser data
-- loses nothing. Keys are a site id plus a path, never a full address; seq orders changes for sync.
CREATE TABLE IF NOT EXISTS phone_sync (
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_ms INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    seq INTEGER NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE INDEX IF NOT EXISTS idx_phone_sync_seq ON phone_sync(user_id, seq);
-- The last sequence number handed out per account. It only grows, so purging old rows never lets a
-- number be reused, and a phone ahead of it knows the PC lost data.
CREATE TABLE IF NOT EXISTS phone_sync_seq (
    user_id INTEGER PRIMARY KEY,
    seq INTEGER NOT NULL
);
-- Reader scripts the PC hands phones in place of the copies built into the app, so a site-layout fix
-- needs no app build. One row per script name; 'admin' rows are the owner's and 'pack' rows come
-- from a content pack.
CREATE TABLE IF NOT EXISTS phone_recipes (
    name TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    body TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    source TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS access_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tracked_series (
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT,
    drama_id INTEGER,
    last_checked REAL,
    last_check_error TEXT,
    linked_by_user_id INTEGER,
    save_cbz_by_user_id INTEGER,
    PRIMARY KEY (source, series_id)
);
-- Who tracks each series (user_id 0 is the PC itself). A member sees only the series they track;
-- the series row goes when its last follower stops tracking it.
CREATE TABLE IF NOT EXISTS tracked_series_followers (
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (source, series_id, user_id)
);
CREATE TABLE IF NOT EXISTS known_chapters (
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    chapter_id TEXT NOT NULL,
    title TEXT,
    first_seen REAL NOT NULL,
    PRIMARY KEY (source, series_id, chapter_id)
);
CREATE TABLE IF NOT EXISTS chapter_poll_validators (
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    url TEXT NOT NULL,
    etag TEXT NOT NULL DEFAULT '',
    last_modified TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (source, series_id)
);
CREATE TABLE IF NOT EXISTS chapter_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    chapter_id TEXT NOT NULL,
    title TEXT,
    created_at REAL NOT NULL,
    dismissed INTEGER NOT NULL DEFAULT 0
);
-- Who dismissed a notification: dismissing hides it for that account only (user_id 0 is the PC itself).
-- chapter_notifications.dismissed stays the everyone-level flag, set when its series is unlinked.
CREATE TABLE IF NOT EXISTS chapter_notification_dismissals (
    notification_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (notification_id, user_id)
);
-- The page each account was last reading on each site, so another phone can pick up there.
CREATE TABLE IF NOT EXISTS grab_last_pages (
    user_id INTEGER NOT NULL,
    host TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (user_id, host)
);
-- url holds cache_key(url), the URL's SHA-256, never the URL: a fetched
-- address can carry a signed token, and this file is in every backup.
CREATE TABLE IF NOT EXISTS cache_index (
    url TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    retention TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_images (
    domain TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    chapter_url TEXT NOT NULL,
    PRIMARY KEY (domain, sha256, chapter_url)
);
CREATE TABLE IF NOT EXISTS imported_chapters (
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    chapter_id TEXT NOT NULL,
    drama_id INTEGER NOT NULL,
    imported_at REAL NOT NULL,
    PRIMARY KEY (source, series_id, chapter_id, drama_id)
);
CREATE TABLE IF NOT EXISTS import_retry (
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    drama_id INTEGER NOT NULL,
    chapter_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    text_offset INTEGER,
    PRIMARY KEY (source, series_id, drama_id, chapter_id)
);
CREATE TABLE IF NOT EXISTS domain_proposals (
    source TEXT NOT NULL,
    host TEXT NOT NULL,
    found_at REAL NOT NULL,
    dismissed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, host)
);
-- Live: YouTube channels a user follows for streams (services/live_follow_service.py).
CREATE TABLE IF NOT EXISTS followed_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id INTEGER,
    pc_owner INTEGER NOT NULL DEFAULT 0,
    channel_url TEXT NOT NULL,
    channel_name TEXT NOT NULL DEFAULT '',
    nickname TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'notify',
    auto_check INTEGER NOT NULL DEFAULT 0,
    options TEXT NOT NULL DEFAULT '{}',
    poll_minutes INTEGER NOT NULL DEFAULT 60,
    last_checked_at REAL,
    last_state TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT '',
    starts_at REAL,
    last_stream_id TEXT NOT NULL DEFAULT '',
    stream_title TEXT NOT NULL DEFAULT '',
    notified_state TEXT NOT NULL DEFAULT '',
    started_stream_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
-- Who saved each CBZ series folder; a folder with no row is the PC owner's.
CREATE TABLE IF NOT EXISTS saved_series_owners (
    source_dir TEXT NOT NULL,
    series_dir TEXT NOT NULL,
    owner_user_id INTEGER
);
-- A series moved to another source (sources/store_moves.py). kind 'tracked': old_* and new_* are source
-- and series ids; 'saved': old_* are the save folder's two names. moved_by_user_id NULL is the PC owner.
-- snapshot is what undo needs, '{}' once undo is impossible.
CREATE TABLE IF NOT EXISTS series_migrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    old_source TEXT NOT NULL,
    old_series_id TEXT NOT NULL,
    new_source TEXT NOT NULL,
    new_series_id TEXT NOT NULL,
    title TEXT NOT NULL,
    moved_at REAL NOT NULL,
    moved_by_user_id INTEGER,
    snapshot TEXT NOT NULL,
    undone_at REAL
);
-- The folder a moved series keeps saving into: folder names under the save folder, never paths.
-- A series with no row saves into the folder named after its own source, title and id.
-- Per account (user_id 0 is the PC): one person's choice must not redirect another's saves.
CREATE TABLE IF NOT EXISTS series_save_folders (
    source TEXT NOT NULL,
    series_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    source_dir TEXT NOT NULL,
    series_dir TEXT NOT NULL,
    PRIMARY KEY (source, series_id, user_id)
);
CREATE TABLE IF NOT EXISTS extraction_cache (
    kind TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    url TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (kind, content_hash)
);
"""


BUSY_TIMEOUT_SECONDS = 10

BUSY_MESSAGE = "The sources database is busy, try again."


class SourcesDatabaseBusy(sqlite3.OperationalError):
    """sources.db stayed locked past the busy timeout. The message is fixed
    text, safe to show as is (the raw sqlite error is not)."""

    def __init__(self):
        super().__init__(BUSY_MESSAGE)


def _is_busy(exc) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


class _Connection(sqlite3.Connection):
    """Turns a lock timeout from any statement into SourcesDatabaseBusy, so
    the dozens of `with connect() as conn:` callers need no handling."""

    def _guard(self, name, *args):
        try:
            return getattr(super(), name)(*args)
        except SourcesDatabaseBusy:
            raise
        except sqlite3.OperationalError as e:
            if _is_busy(e):
                raise SourcesDatabaseBusy() from None
            raise

    def execute(self, *args):
        return self._guard("execute", *args)

    def executemany(self, *args):
        return self._guard("executemany", *args)

    def executescript(self, *args):
        return self._guard("executescript", *args)

    def commit(self):
        return self._guard("commit")

    def __exit__(self, exc_type, exc, tb):
        # sqlite3's own __exit__ only commits; every caller opens a fresh
        # connection per `with`, and a handle left to the garbage collector
        # can block the folder rename of a library restore on Windows.
        try:
            return super().__exit__(exc_type, exc, tb)
        except sqlite3.OperationalError as e:
            if _is_busy(e):
                raise SourcesDatabaseBusy() from None
            raise
        finally:
            self.close()


def log_dropped(what: str) -> None:
    """Notes a best-effort write that was dropped because sources.db stayed
    locked. Never raises."""
    try:
        import applog
        applog.get_logger().warning("Dropped %s: %s", what, BUSY_MESSAGE)
    except Exception:
        pass


# Database files whose schema and migrations have already run in this
# process. A file deleted since (a moved library, a test's temp dir) is
# initialised again.
_initialised = set()
_init_lock = threading.Lock()


def _open(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS, factory=_Connection)
    conn.row_factory = sqlite3.Row
    return conn


def migrate_file(path: str, rescrub: bool = False) -> None:
    """Brings the sources database at `path` to the current schema and WAL
    mode. Also run on a library restore's staged copy, which connect()
    would otherwise never migrate: its path is already initialised.
    `rescrub`: run the one-time row scrub again whatever the file's
    user_version says, for a file that was created current and then filled
    with another file's rows (a restore)."""
    conn = _open(path)
    try:
        # WAL is stored in the file, so it is set here once rather than
        # per connection: readers then never wait on the writer.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(SCHEMA)
        _add_missing_columns(conn)
        _backfill_followers(conn)
        if rescrub:
            conn.execute("PRAGMA user_version = 0")
        _scrub_stored_secrets(conn)
    finally:
        conn.close()


def _backfill_followers(conn) -> None:
    """A series tracked before followers were recorded goes to whoever linked it (else the PC)
    and whoever saves it as CBZ. Only series with no follower at all are filled, so it is safe
    to run on every start."""
    rows = conn.execute(
        "SELECT source, series_id, linked_by_user_id, save_cbz_by_user_id FROM tracked_series t "
        "WHERE NOT EXISTS (SELECT 1 FROM tracked_series_followers f "
        "WHERE f.source=t.source AND f.series_id=t.series_id)").fetchall()
    conn.executemany("INSERT OR IGNORE INTO tracked_series_followers(source, series_id, user_id) "
                     "VALUES(?, ?, ?)",
                     [(r[0], r[1], uid) for r in rows
                      for uid in {r[2] or 0, *([r[3]] if r[3] is not None else [])}])
    conn.commit()


def _initialise(path: str) -> None:
    with _init_lock:
        if path in _initialised and os.path.exists(path):
            return
        migrate_file(path)
        _initialised.add(path)


def snapshot_to(dest: str, source: str | None = None):
    """Writes a consistent copy of sources.db (or of the sources database
    at `source`) to `dest`, as one file not in WAL mode, through SQLite's
    backup API: a plain file copy misses changes still in sources.db-wal
    and can catch a write half-done. Returns dest, or None, writing
    nothing, when there is no such database."""
    source = source or db_path()
    if not os.path.isfile(source):
        return None
    src = _open(source)
    try:
        dest_conn = sqlite3.connect(dest)
        try:
            src.backup(dest_conn)
            dest_conn.execute("PRAGMA journal_mode = DELETE")
        finally:
            dest_conn.close()
    finally:
        src.close()
    return dest


def backup_snapshot(dest: str):
    """snapshot_to for a backup zip, with the settings table emptied: a
    restore keeps the live settings, and the proxy URL can carry a password.
    secure_delete keeps the removed rows out of free pages. Any SQLite
    error (a busy database included) is an OSError, so the caller shows its
    own fixed message."""
    try:
        if snapshot_to(dest) is None:
            return None
        conn = sqlite3.connect(dest, isolation_level=None)
        try:
            conn.execute("PRAGMA secure_delete = ON")
            conn.execute("DELETE FROM settings")
        finally:
            conn.close()
    except sqlite3.Error:
        raise OSError("sources snapshot could not be prepared") from None
    return dest


CORRUPT_MESSAGE = ("The sources database (sources.db in the library folder) failed its "
                   "integrity check, so tracked series, site settings and import history "
                   "may not load. Baihe did not repair or move it: restore a backup, or move "
                   "sources.db out of the library folder to start with an empty one.")


def integrity_problem(path: str | None = None):
    """CORRUPT_MESSAGE when the sources database is damaged, else None. A
    damaged file is the owner's to restore or set aside, never repaired here."""
    damaged = sqlite_check.damaged(path or db_path(), BUSY_TIMEOUT_SECONDS)
    return CORRUPT_MESSAGE if damaged else None


def connect() -> sqlite3.Connection:
    path = os.path.abspath(db_path())
    if path not in _initialised or not os.path.exists(path):
        if db.library_is_away(os.path.dirname(path)):
            raise SourcesDatabaseBusy()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _initialise(path)
    conn = _open(path)
    # synchronous is per connection (journal_mode is not).
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


# Columns added after a table first shipped: CREATE TABLE IF NOT EXISTS
# leaves an older sources.db without them.
_ADDED_COLUMNS = (("tracked_series", "linked_by_user_id", "INTEGER"),
                  ("tracked_series", "save_cbz", "INTEGER NOT NULL DEFAULT 0"),
                  ("tracked_series", "save_pending", "TEXT NOT NULL DEFAULT '[]'"),
                  ("import_retry", "text_offset", "INTEGER"),
                  ("import_retry", "attempts", "INTEGER NOT NULL DEFAULT 0"),
                  ("import_retry", "error_kind", "TEXT"),
                  ("import_retry", "last_attempt", "REAL"),
                  ("tracked_series", "save_cbz_by_user_id", "INTEGER"),
                  ("tracked_series", "auto_import", "INTEGER"),
                  ("tracked_series", "next_check_at", "REAL"),
                  ("tracked_series", "check_failures", "INTEGER NOT NULL DEFAULT 0"),
                  ("followed_channels", "nickname", "TEXT NOT NULL DEFAULT ''"),
                  ("followed_channels", "avatar_url", "TEXT NOT NULL DEFAULT ''"),
                  ("phone_sites", "popular_url", "TEXT NOT NULL DEFAULT ''"),
                  ("phone_sites", "latest_url", "TEXT NOT NULL DEFAULT ''"),
                  ("phone_sites", "removed_at", "REAL"))


def _add_missing_columns(conn) -> None:
    for table, column, decl in _ADDED_COLUMNS:
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
                conn.commit()
            except sqlite3.OperationalError as e:
                # Only "another connection added it first" is fine.
                if "duplicate column name" not in str(e).lower() and column not in {
                        r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
                    raise
    # A site saved before the two lists existed had one address: it was the Popular list. A latest-only site has
    # latest_url set, so it is never touched here.
    conn.execute("UPDATE phone_sites SET popular_url=url WHERE popular_url='' AND latest_url=''")
    conn.commit()


# ---------------------------------------------------------------------------
# What a column may hold. sources.db is in every library backup, so a fetched
# address's token (?token=, ?sig=, a CDN's /priv/<token>/ segment) must never
# be written to it. Every column that holds an address the app fetched or
# derived from a page, or an error about one, is written through one of
# these, and _scrub_stored_secrets rewrites older rows with the same
# functions, so the rule can't be skipped by a new caller. Addresses the
# owner typed (phone_sites, followed_channels) and the phone's own reading
# position (grab_last_pages, cut to scheme+host+path by its service) are not
# fetched by the app and are not covered here.
# ---------------------------------------------------------------------------

def _without_path_tokens(text: str) -> str:
    return SENSITIVE_PATH_SEGMENT.sub(r"\1[REDACTED]", text)


def stored_url(url) -> str:
    """A link the app only shows: scheme + host + path, a token-shaped path
    segment blanked."""
    return _without_path_tokens(safe_url(url))


def stored_key_url(url) -> str:
    """A URL the app compares on a later visit (a chapter's dedupe key, a
    poll's validated address): the query stays, since it can name the
    chapter, with credential-shaped values blanked."""
    return scrub_url_credentials(str(url or ""))


def stored_text(text):
    """Error text: secrets redacted, every absolute URL in it cut to scheme +
    host + path, the query after a relative path ("url: /list?sig=...")
    dropped, and a token-shaped path segment blanked."""
    if not text:
        return text
    return _without_path_tokens(RELATIVE_QUERY.sub("", redact_for_storage(str(text))))


def _scrub_strings(value, scrub):
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {k: _scrub_strings(v, scrub) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_strings(v, scrub) for v in value]
    return value


def _redact_any(value):
    """A JSON record of attempts or capabilities: every string as stored_text."""
    return _scrub_strings(value, stored_text)


def stored_key_any(value):
    """A JSON record whose strings may be URLs the app compares later (an
    extraction result's links): every string as stored_key_url."""
    return _scrub_strings(value, stored_key_url)


def cache_key(url: str) -> str:
    """The raw cache's index key for a URL. Two URLs that differ only in a
    signed token are two keys, as they were two rows when the URL was the key."""
    return hashlib.sha256(str(url or "").encode("utf-8")).hexdigest()


# PRAGMA user_version of a sources.db whose rows written before the helpers
# above existed have been rewritten through them. Bumped only for a scrub,
# never for a column (those are _ADDED_COLUMNS). 2: one more VACUUM for a
# file whose proxy sign-in the first startup move overwrote without
# secure_delete, so its text could still sit in a free block.
SCRUBBED_VERSION = 2


def _scrub_stored_secrets(conn) -> None:
    """One pass over the rows older code wrote with a URL's query or an
    unredacted error. Runs once per file (a restored backup is a file of
    its own, so its staged copy gets the pass too), with secure_delete so
    the old text does not stay in the file's free pages."""
    if conn.execute("PRAGMA user_version").fetchone()[0] >= SCRUBBED_VERSION:
        return
    conn.execute("PRAGMA secure_delete = ON")
    conn.execute("BEGIN IMMEDIATE")
    # Read again under the write lock: a second process starting on the same
    # file may have finished the pass while this one waited.
    if conn.execute("PRAGMA user_version").fetchone()[0] >= SCRUBBED_VERSION:
        conn.rollback()
        return
    for table, column, scrub in (("source_health", "last_error", stored_text),
                                 ("tracked_series", "url", stored_url),
                                 ("tracked_series", "last_check_error", stored_text),
                                 ("chapter_poll_validators", "url", stored_key_url),
                                 ("extraction_cache", "url", stored_url),
                                 ("extraction_cache", "data", _scrub_json_keys),
                                 ("access_attempts", "url", stored_url),
                                 ("access_attempts", "data", _scrub_json),
                                 ("source_capabilities", "data", _scrub_json)):
        _rewrite_column(conn, table, column, scrub)
    # cache_index: the URL becomes its hash, so a row is also a hit again.
    for row in conn.execute("SELECT rowid AS rid, url FROM cache_index").fetchall():
        if row["url"] and not _is_cache_key(row["url"]):
            conn.execute("UPDATE OR REPLACE cache_index SET url=? WHERE rowid=?",
                         (cache_key(row["url"]), row["rid"]))
    # seen_images: the key is part of the primary key, and two rows that held
    # the same chapter under two tokens collapse into one.
    for row in conn.execute("SELECT rowid AS rid, domain, sha256, chapter_url FROM seen_images").fetchall():
        key = stored_key_url(row["chapter_url"])
        if key != row["chapter_url"]:
            conn.execute("INSERT OR IGNORE INTO seen_images(domain, sha256, chapter_url) "
                         "VALUES(?, ?, ?)", (row["domain"], row["sha256"], key))
            conn.execute("DELETE FROM seen_images WHERE rowid=?", (row["rid"],))
    conn.execute(f"PRAGMA user_version = {SCRUBBED_VERSION}")
    conn.commit()
    _vacuum_after_scrub(conn)


def _vacuum_after_scrub(conn) -> None:
    """After a committed write with secure_delete on. Rows older versions
    deleted (an import's temporary cache rows, full URL and all) or wrote
    without secure_delete can still sit in free pages, which the backup API
    copies; the -wal file holds the old page images until it is truncated.
    VACUUM is best effort: a reader holding the file open makes it fail,
    and the rows the caller rewrote are already clean."""
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    try:
        conn.execute("VACUUM")
    except sqlite3.DatabaseError:   # a reader holds the file, or a damaged page it reads whole
        return
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _rewrite_column(conn, table: str, column: str, scrub) -> None:
    # rowid is aliased: on a table with an INTEGER PRIMARY KEY it answers to that column's name.
    for row in conn.execute(f"SELECT rowid AS rid, {column} AS v FROM {table} "
                            f"WHERE {column} IS NOT NULL AND {column} <> ''").fetchall():
        clean = scrub(row["v"])
        if clean != row["v"]:
            conn.execute(f"UPDATE {table} SET {column}=? WHERE rowid=?", (clean, row["rid"]))


def _scrub_json(text, scrub_any=_redact_any) -> str:
    # The text can come from an uploaded backup: anything that will not
    # parse, or nests past the recursion limit, is scrubbed as plain text.
    try:
        data = json.loads(text)
        clean = scrub_any(data)
    except (ValueError, TypeError, RecursionError):
        return stored_key_url(stored_text(str(text)))
    return json.dumps(clean, ensure_ascii=False)


def _scrub_json_keys(text) -> str:
    return _scrub_json(text, stored_key_any)


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _is_cache_key(value: str) -> bool:
    return bool(_HEX64.match(value))


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

_read_memo = threading.local()


@contextlib.contextmanager
def settings_read_memo():
    """Inside the block every setting is read from sources.db once, on this thread. A catalogue
    view asks per source whether it is enabled, adult or paced, and each ask opened a connection.
    Wrap read-only code only: a write inside the block is not seen by later reads in it."""
    if getattr(_read_memo, "values", None) is not None:
        yield
        return
    _read_memo.values = all_settings()
    try:
        yield
    finally:
        _read_memo.values = None


def get_setting(key: str):
    memo = getattr(_read_memo, "values", None)
    if memo is not None:
        return memo.get(key)
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return DEFAULT_SETTINGS.get(key)
    return json.loads(row["value"])


def set_setting(key: str, value, scrub_old_value: bool = False):
    """`scrub_old_value`: the row being replaced holds a secret (the proxy
    URL an older version stored with its sign-in), so the write runs with
    secure_delete on, in one transaction, and the file is then checkpointed
    and vacuumed (best effort, as in _scrub_stored_secrets): the old text
    stays in neither a free page nor the -wal file."""
    sql = ("INSERT INTO settings(key, value) VALUES(?, ?) "
           "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
    if not scrub_old_value:
        with connect() as conn:
            conn.execute(sql, (key, json.dumps(value)))
        return
    conn = connect()
    try:
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(sql, (key, json.dumps(value)))
        conn.commit()
        try:
            _vacuum_after_scrub(conn)
        except sqlite3.Error:
            # The row is written: a caller that undoes its other writes on a
            # failure here (the .env pair of the proxy move) would lose the
            # value for good, since the row no longer holds it.
            log.warning("sources.db could not be checkpointed or vacuumed after a setting was replaced",
                        exc_info=True)
    finally:
        conn.close()


def all_settings() -> dict:
    out = dict(DEFAULT_SETTINGS)
    with connect() as conn:
        for row in conn.execute("SELECT key, value FROM settings"):
            out[row["key"]] = json.loads(row["value"])
    return out


def source_pace(source: str) -> Optional[str]:
    """The level the person chose, or None when they never chose one."""
    return (get_setting("source_pace") or {}).get(source)


def set_source_pace(source: str, level: str):
    # The map is one JSON setting, so the read-modify-write has to be a single
    # write transaction or two POSTs for different sources lose one change.
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM settings WHERE key=?", ("source_pace",)).fetchone()
        current = dict(json.loads(row["value"])) if row else {}
        current[source] = level
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     ("source_pace", json.dumps(current)))


def set_in_list(key: str, item: str, on: bool) -> None:
    """Adds `item` to the list setting `key`, or takes it out."""
    # One JSON list for every source: the read and the write are one write transaction, or two
    # changes at once lose one of them.
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        current = set((json.loads(row["value"]) if row else DEFAULT_SETTINGS.get(key)) or [])
        (current.add if on else current.discard)(item)
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, json.dumps(sorted(current))))


def adult_enabled(source: str) -> bool:
    return source in (get_setting("adult_sources") or [])


def set_adult_enabled(source: str, enabled: bool):
    set_in_list("adult_sources", source, enabled)


def watermark_auto(source: str) -> bool:
    """Whether chapters saved from this source have the site's watermark removed where one is
    proven. On unless the person turned it off for the site."""
    return source not in (get_setting("watermark_off_sites") or [])


def set_watermark_auto(source: str, enabled: bool):
    set_in_list("watermark_off_sites", source, not enabled)


# ---------------------------------------------------------------------------
# Capabilities & attempt log
# ---------------------------------------------------------------------------

def save_capabilities(source: str, data: dict):
    """A tier's detail quotes the failing URL and the error, so the record is
    stored with secrets and URL queries removed, like an attempt's data."""
    with connect() as conn:
        conn.execute("INSERT INTO source_capabilities(source, data, updated_at) VALUES(?, ?, ?) "
                     "ON CONFLICT(source) DO UPDATE SET data=excluded.data, "
                     "updated_at=excluded.updated_at",
                     (source, json.dumps(_redact_any(data), ensure_ascii=False), time.time()))


def load_capabilities(source: str):
    with connect() as conn:
        row = conn.execute("SELECT data FROM source_capabilities WHERE source=?",
                           (source,)).fetchone()
    return json.loads(row["data"]) if row else None


_BROWSER_TIERS = ("RENDERED_BROWSER", "AUTHENTICATED_BROWSER", "USER_ASSISTED_BROWSER")


def browser_source_in_use() -> bool:
    """True when some source's saved record says only a browser tier worked for it."""
    with connect() as conn:
        rows = conn.execute("SELECT data FROM source_capabilities").fetchall()
    for row in rows:
        try:
            if json.loads(row["data"]).get("access_method") in _BROWSER_TIERS:
                return True
        except (ValueError, AttributeError):
            continue
    return False


def log_attempt(source: str, url: str, data: dict):
    """The URL is stored as scheme+host+path and the data with secrets and URL
    queries removed: this table is part of whole-library backups. Readers
    only ever show the query-less form, so nothing needs the full URL."""
    with connect() as conn:
        conn.execute("INSERT INTO access_attempts(source, url, data, created_at) VALUES(?, ?, ?, ?)",
                     (source, stored_url(url), json.dumps(_redact_any(data), ensure_ascii=False),
                      time.time()))


def recent_attempts(source: str | None = None, limit: int = 50) -> list:
    q = "SELECT id, source, url, data, created_at FROM access_attempts"
    args = ()
    if source:
        q += " WHERE source=?"
        args = (source,)
    q += " ORDER BY id DESC LIMIT ?"
    with connect() as conn:
        rows = conn.execute(q, args + (limit,)).fetchall()
    return [{"source": r["source"], "url": r["url"], "created_at": r["created_at"],
             **json.loads(r["data"]), "attempt_id": r["id"]} for r in rows]


def delete_attempt(attempt_id: int, source: str) -> bool:
    """Removes one log row. The source is part of the match so a caller can
    only reach its own kind of row; nothing else refers to these rows."""
    with connect() as conn:
        cur = conn.execute("DELETE FROM access_attempts WHERE id=? AND source=?", (attempt_id, source))
    return cur.rowcount > 0


# Defined in sources/store_tracking.py, store_moves.py and store_domains.py; re-exported so
# `store.<name>` keeps working for every caller.
from sources.store_tracking import (  # noqa: E402,F401
    _KEEP_LINK_OWNER, track_series, record_imported, imported_chapter_ids, forget_imported, RETRY_STATUSES,
    MANIFEST_STATUSES, KEEPS_FAILING_AFTER, CBZ_SAVES, record_import_retry, mark_text_in_flight, import_text_offset,
    text_retry_rows, settle_saves, failing_saves,
    import_retry_rows, hide_retry_rows, show_retry_rows, move_waiting, set_tracked_drama, forget_drama_links, unlink_all_dramas, begin_unlink_all_dramas, set_tracked_save, set_tracked_auto_import, MAX_SAVE_PENDING, save_pending_ids,
    put_save_pending, untrack_series, known_chapters, chapters_waiting, poll_validators,
    save_poll_validators, list_tracked_series, tracked_series_row, follow_series, unfollow_series, followers,
    known_chapter_ids, record_new_chapters, record_other_copies, follow_places, CHECK_CYCLE_LEASE_KEY, _setting_float,
    claim_check_cycle, release_check_cycle, mark_checked, chapter_arrivals, set_next_check,
    clear_check_schedule, check_running, delete_series_rows, forget_earlier_arrivals, list_notifications,
    dismiss_notification, restore_notification, new_chapter_counts_by_drama, followed_dramas)
from sources.store_moves import (  # noqa: E402,F401
    move_tracked_series, record_saved_move, undo_move, imported_elsewhere, list_moves, save_folder, forget_move_undo, MAX_MOVES)
from sources.store_domains import (  # noqa: E402,F401
    remember_images, hashes_seen_elsewhere, get_extraction, put_extraction, delete_extraction,
    _domains_key, _last_good_key, domain_list, set_domain_list, last_good_domain,
    set_last_good_domain, auto_applied, set_auto_applied, domain_dismissed, dismiss_host, MAX_PENDING_PROPOSALS,
    propose_domain, domain_proposals,
    dismiss_domain_proposal, delete_domain_proposal)
