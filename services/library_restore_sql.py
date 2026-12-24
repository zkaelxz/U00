"""Helpers for the library restore: its SQL, and which zip members are
unsafe to extract (services/library_restore_service, library_admin_service)."""
import contextlib
import logging
import os
import re
import sqlite3
import zipfile

import db
from lib.safe_paths import is_device_name, stored_file_ref


# Columns naming a file in the drama folder, with the one subfolder the app
# writes that file in (None: the folder itself). Readers join these onto the
# drama folder, so a backup keeps one only when it is a name inside the
# drama's own folder (clear_unsafe_file_names; drama_restore_service._import_file_ref).
FILE_COLUMNS = {
    "dramas": {"audio_filename": None, "source_video_filename": None,
               "novel_reference_filename": None, "cover_art_filename": None},
    "lines": {"dub_filename": "dub_clips"},
    "characters": {"ref_audio_filename": "voice_refs"},
    "pages": {"filename": "pages", "rendered_filename": "pages"},
}
# The same for the shared folders' own tables: their names sit directly in voice_bank/ and
# benchmark_cases/. clip_filename can't be NULL, and a bank entry is its clip, so such a row goes.
SHARED_FILE_COLUMNS = {"voice_bank": "clip_filename", "benchmark_cases": "input_filename"}
# Saved copies of lines (JSON, gzip once older): restoring one writes its dub_filename back.
_LINE_JSON_COLUMNS = {"line_history": "snapshot_json", "translation_versions": "lines_json"}


def clear_unsafe_file_names(conn) -> None:
    """On the staged library.db (main): clears every stored file name that is
    not a plain name inside its folder. Readers join these onto a folder and
    test the result, and on Windows that test alone reaches out to a UNC or
    drive path, so a restored row must never hold one."""
    columns = [(t, c, sub) for t, cols in FILE_COLUMNS.items() for c, sub in cols.items()]
    columns += [(t, c, None) for t, c in SHARED_FILE_COLUMNS.items()]
    for table, column, subdir in columns:
        if column not in _columns(conn, table):
            continue
        bad = [rowid for rowid, value in conn.execute(
            f'SELECT rowid, "{column}" FROM main."{table}" WHERE "{column}" IS NOT NULL')
            if stored_file_ref(value, subdir) is None]
        if not bad:
            continue
        if table == "voice_bank":
            # A series character's link to a deleted entry would name a different one once the id is reused.
            if "voice_bank_id" in _columns(conn, "series_characters"):
                conn.executemany("UPDATE main.series_characters SET voice_bank_id = NULL "
                                 "WHERE voice_bank_id = ?", [(rowid,) for rowid in bad])
            clear = 'DELETE FROM main."voice_bank"'
        else:
            clear = f'UPDATE main."{table}" SET "{column}" = NULL'
        conn.executemany(f"{clear} WHERE rowid = ?", [(rowid,) for rowid in bad])
    for table, column in _LINE_JSON_COLUMNS.items():
        if column in _columns(conn, table):
            _clear_unsafe_line_json(conn, table, column)


def _columns(conn, table: str) -> set:
    return {r[1] for r in conn.execute(f'PRAGMA main.table_info("{table}")')}


def _clear_unsafe_line_json(conn, table: str, column: str) -> None:
    """Clears each unsafe dub_filename inside the saved lines, keeping the value's form (plain or
    gzip). A value that doesn't read as JSON is left: the app's own reader refuses it too."""
    from lib import gzip_text
    import json
    changed = []
    for rowid, value in conn.execute(
            f'SELECT rowid, "{column}" FROM main."{table}" WHERE "{column}" IS NOT NULL'):
        try:
            items = json.loads(gzip_text.unpack(value) or "")
        except (ValueError, RecursionError):
            continue
        if not isinstance(items, list):
            continue
        bad = [item for item in items if isinstance(item, dict) and item.get("dub_filename") is not None
               and stored_file_ref(item["dub_filename"], "dub_clips") is None]
        if not bad:
            continue
        for item in bad:
            item["dub_filename"] = None
        text = json.dumps(items, ensure_ascii=False)
        changed.append((gzip_text.pack(text) if gzip_text.is_packed(value) else text, rowid))
    conn.executemany(f'UPDATE main."{table}" SET "{column}" = ? WHERE rowid = ?', changed)

def copy_rows(conn, src: str, table: str):
    """Replaces main.table's rows with src.table's, for the columns both
    sides have (a column only the app's schema has gets its default)."""
    main_cols = [r[1] for r in conn.execute(f'PRAGMA main.table_info("{table}")').fetchall()]
    src_cols = {r[1] for r in conn.execute(f'PRAGMA {src}.table_info("{table}")').fetchall()}
    cols = [c for c in main_cols if c in src_cols]
    if not cols:
        return
    col_sql = ", ".join(f'"{c}"' for c in cols)
    conn.execute(f'DELETE FROM main."{table}"')   # rows init_db seeded (e.g. profiles)
    conn.execute(f'INSERT INTO main."{table}" ({col_sql}) SELECT {col_sql} FROM {src}."{table}"')


def _ro_uri(path: str, ro: bool = True) -> str:
    from urllib.parse import quote
    return f"file:{quote(os.path.abspath(path))}" + ("?mode=ro" if ro else "")


def _open_carry_conn(path: str):
    import sqlite3
    conn = sqlite3.connect(_ro_uri(path, ro=False), uri=True, isolation_level=None)
    conn.execute("PRAGMA trusted_schema = OFF")
    return conn


def _table_names(conn, schema: str) -> list:
    return [r[0] for r in conn.execute(
        f"SELECT name FROM {schema}.sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]


def _schema_sql_allowed(sql: str) -> bool:
    """True only for CREATE TABLE / CREATE [UNIQUE] INDEX text (comments
    and whitespace ignored, case-insensitive). Everything else -- triggers,
    views, virtual tables, TEMP objects -- is refused, whatever
    sqlite_master's `type` column claims (SQLite re-parses `sql` and
    ignores `type`, so a writable_schema-planted row can lie about it)."""
    import re
    text = re.sub(r"--[^\n]*|/\*.*?(\*/|$)", " ", sql, flags=re.S)
    text = " ".join(text.split()).upper()
    if not re.match(r"CREATE (TABLE|(UNIQUE )?INDEX)[ \"'`\[(]", text + " "):
        return False
    # Generated columns: quick_check and the row copy would evaluate them.
    return "GENERATED" not in text and not re.search(r"\bAS ?\(", text)


def _current_state_marker(library_dir: str):
    """(max audit_log id, sources settings rows) of the live library,
    compared right before the swap so a sign-in or settings change made
    while the restore was preparing isn't silently dropped.

    Known limits: a change landing between this last comparison and the
    rename is still lost (a small window, no cross-process lock), and
    only audited auth changes move the audit id -- a session created or
    revoked without an audit entry, or a sources.db table other than
    settings, isn't covered (sessions are revoked by the restore anyway)."""
    import sqlite3
    marker = []
    for name, sql in (("library.db", "SELECT MAX(id) FROM audit_log"),
                      ("sources.db", "SELECT key, value FROM settings ORDER BY key")):
        path = os.path.join(library_dir, name)
        if not os.path.isfile(path):
            marker.append(None)
            continue
        try:
            conn = sqlite3.connect(_ro_uri(path), uri=True)
            try:
                marker.append(tuple(tuple(r) for r in conn.execute(sql).fetchall()))
            finally:
                conn.close()
        except sqlite3.Error:
            marker.append(None)
    return tuple(marker)


def _unsafe_member(info: zipfile.ZipInfo) -> bool:
    name = info.filename
    norm = name.replace("\\", "/")
    if not norm or "\x00" in norm or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return True
    parts = (norm[:-1] if info.is_dir() else norm).split("/")
    # "." / empty parts are dropped by zipfile (./backups -> backups), and a
    # part ending in a dot or space names the same file as without it on
    # Windows -- either could slip a member past the kept-name filter.
    if any(p in ("", ".", "..") or p.endswith((".", " ")) for p in parts):
        return True
    # Windows opens these as devices, not files, wherever they sit in the path.
    if any(is_device_name(p) for p in parts):
        return True
    return (info.external_attr >> 16) & 0o170000 == 0o120000  # symlink entry


def _fsync_dir(path: str) -> None:
    with contextlib.suppress(OSError):   # durability only: never fails the restore
        db.fsync_dir(path)


def flush_tree(path: str) -> None:
    """Best effort: what the zip put in `path` reaches the disk before the
    previous library, the other copy of it, is removed."""
    for root, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                with open(os.path.join(root, name), "r+b") as fh:
                    os.fsync(fh.fileno())
        _fsync_dir(root)


def untouched_uri(path: str) -> str:
    """For a database no one has open: SQLite then leaves no -wal and -shm files
    beside it. Only a -wal with something in it has to be read the usual way."""
    with contextlib.suppress(OSError):
        if os.path.getsize(path + "-wal"):
            return _ro_uri(path)
    return _ro_uri(path) + "&immutable=1"


def titles_in(uri: str) -> dict:
    conn = sqlite3.connect(uri, uri=True)
    try:
        return {str(i): c for i, c in conn.execute("SELECT id, created_at FROM dramas") if c}
    finally:
        conn.close()


def raise_drama_sequence(db_path: str, dramas_dir: str) -> None:
    """New title ids start above every numbered folder still in `dramas_dir`,
    so one moved back by hand can't land on a new title."""
    try:
        # 18 digits: a longer name is no title's, and more than SQLite's integer can hold.
        floor = max((int(n) for n in os.listdir(dramas_dir) if n.isascii() and n.isdigit() and len(n) <= 18), default=0)
    except OSError:
        return
    conn = _open_carry_conn(db_path)
    try:
        conn.execute("INSERT OR IGNORE INTO sqlite_sequence (name, seq) "
                     "SELECT 'dramas', 0 WHERE NOT EXISTS "
                     "(SELECT 1 FROM sqlite_sequence WHERE name = 'dramas')")
        conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'dramas'", (floor,))
    finally:
        conn.close()


def carry_across(old_dir: str, library_dir: str, names, media) -> tuple:
    """Moves `names` from the previous library into the restored one;
    `media` are those the backup had none of. (any media moved, every
    name moved: only then may the previous library be removed)."""
    media_moved, carried = False, True
    for name in names:
        src, dst = os.path.join(old_dir, name), os.path.join(library_dir, name)
        if not os.path.lexists(src):
            continue
        try:
            has_files = name in media and bool(os.listdir(src))
            os.rename(src, dst)
            media_moved = media_moved or has_files
        except OSError:
            carried = False
            logging.getLogger(__name__).warning(
                "Restore: could not carry %s across; the previous library was left in "
                "place beside the restored one.", name)
    _fsync_dir(library_dir)
    return media_moved, carried


def has_accounts(db_path: str) -> bool:
    """Whether a library database holds any account: False only when it, or
    its users table, is missing. A database that can't be read (locked,
    damaged) counts as having accounts, so the live ones are kept."""
    if not os.path.isfile(db_path):
        return False
    try:
        conn = sqlite3.connect(_ro_uri(db_path), uri=True)
        try:
            return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None
        finally:
            conn.close()
    except sqlite3.OperationalError as e:
        return "no such table" not in str(e)
    except sqlite3.Error:
        return True


def limit_restored_accounts(conn, member_rights) -> None:
    """On the staged library.db (main), for accounts taken from the backup: none
    is an admin and none holds a right beyond `member_rights`. A backup file can
    come from anywhere, and admin rights and the opt-in rights are only ever
    given at this PC (`python -m api grant-admin`, the People screen)."""
    conn.execute("UPDATE main.users SET is_admin = 0")
    marks = ", ".join("?" for _ in member_rights)
    conn.execute(f"DELETE FROM main.user_permissions WHERE permission NOT IN ({marks})",
                 tuple(member_rights))


# Columns naming an account. An id one of them still names must never go to
# a new account: it would inherit that person's private titles and history.
_ACCOUNT_ID_COLUMNS = (("dramas", "owner_user_id"), ("dramas", "created_by_user_id"),
                       ("series", "owner_user_id"), ("shared_glossary_groups", "owner_user_id"),
                       ("known_titles", "created_by_user_id"), ("usage_log", "user_id"), ("bulk_jobs", "user_id"),
                       ("job_records", "owner_user_id"), ("activity_log", "owner_user_id"), ("translate_history", "user_id"),
                       ("audit_log", "user_id"),
                       ("chapter_marks", "user_id"), ("watch_bookmarks", "user_id"), ("profiles", "user_id"))


def keep_id_counters(conn, backup_path: str, live_path: str) -> None:
    """On the staged library.db (main): new rows get ids above every one the
    backup's library or this PC's ever gave out."""
    for uri in (untouched_uri(backup_path), *([_ro_uri(live_path)] if os.path.isfile(live_path) else [])):
        conn.execute("ATTACH DATABASE ? AS old", (uri,))
        try:
            db.raise_id_counters(conn, db.id_counters(conn, "old"))
        finally:
            conn.execute("DETACH DATABASE old")


def settle_accounts(conn) -> None:
    """On the staged library.db (main): drops permissions of accounts it
    doesn't hold, and starts new account ids above every id its rows name."""
    conn.execute("DELETE FROM main.user_permissions WHERE user_id NOT IN "
                 "(SELECT id FROM main.users)")
    floor = conn.execute("SELECT COALESCE(MAX(id), 0) FROM main.users").fetchone()[0]
    for table, column in _ACCOUNT_ID_COLUMNS:
        cols = {r[1] for r in conn.execute(f'PRAGMA main.table_info("{table}")')}
        if column in cols:
            floor = max(floor, conn.execute(
                f'SELECT COALESCE(MAX("{column}"), 0) FROM main."{table}" '
                f"WHERE typeof(\"{column}\") = 'integer'").fetchone()[0])
    db.raise_id_counters(conn, {"users": floor})


# The account-naming columns of rows that come from the backup when the live
# accounts are kept (audit_log is the live library's own then).
# chapter_marks and watch_bookmarks have no NULL for the PC owner (their 0 is the PC), so they are matched by
# match_mark_accounts; profiles' NULL is the PC's reading data, and an unmatched account's profile is dropped
# (match_profile_accounts).
_MARK_TABLES = ("chapter_marks", "watch_bookmarks")
_RESTORED_ACCOUNT_ID_COLUMNS = tuple(c for c in _ACCOUNT_ID_COLUMNS
                                     if c[0] not in ("audit_log", "profiles") and c[0] not in _MARK_TABLES)
_SOURCES_ACCOUNT_ID_COLUMNS = (("tracked_series", "linked_by_user_id"),
                               ("tracked_series", "save_cbz_by_user_id"),
                               ("saved_series_owners", "owner_user_id"),
                               ("series_migrations", "moved_by_user_id"),
                               ("source_extension_only", "marked_by_user_id"))


def _accounts(conn, schema: str) -> list:
    """(id, lower-case email, google_sub) of the accounts that have an integer
    id and a text email; a crafted backup's other rows name no one."""
    try:
        rows = conn.execute(f"SELECT id, email, google_sub FROM {schema}.users").fetchall()
    except sqlite3.OperationalError:
        return []
    return [(uid, email.strip().lower(), sub if isinstance(sub, str) and sub else None)
            for uid, email, sub in rows
            if type(uid) is int and isinstance(email, str) and email.strip()]


def owner_map(conn, backup_path: str) -> dict:
    """{backup account id: live account id} for each backup account with a
    live account of the same email, read with the staged library.db (main,
    which holds the live accounts) open. Emails match only if the two
    accounts' Google sign-ins don't differ: that would be another person
    given the address since. An id the backup names twice for different
    people is left out (an unknown owner)."""
    conn.execute("ATTACH DATABASE ? AS up", (_ro_uri(backup_path),))
    try:
        backup = _accounts(conn, "up")
    finally:
        conn.execute("DETACH DATABASE up")
    return _match_accounts(_accounts(conn, "main"), backup)


def backup_has_usable_accounts(backup_path: str) -> bool:
    """has_usable_accounts for a backup file; False for a users table too old
    to carry google_sub."""
    conn = sqlite3.connect(_ro_uri(backup_path), uri=True)
    try:
        return has_usable_accounts(conn)
    finally:
        conn.close()


def owner_map_between(live_conn, backup_conn) -> dict:
    """owner_map for two open connections (each one's main database): the
    single-title restore reads the copy on its own connection, inside the
    live library's transaction, where an ATTACH is not allowed."""
    return _match_accounts(_accounts(live_conn, "main"), _accounts(backup_conn, "main"))


def people_missing(backup_path: str, live_path: str) -> list:
    """Emails of the backup's accounts that a restore matches to none of this
    PC's. Empty when this PC has no accounts, as the backup's come along."""
    if not has_accounts(live_path):
        return []
    with contextlib.closing(sqlite3.connect(untouched_uri(backup_path), uri=True)) as backup, \
            contextlib.closing(sqlite3.connect(_ro_uri(live_path), uri=True)) as live:
        matched = owner_map_between(live, backup)
        return sorted(email for uid, email, _sub in _accounts(backup, "main") if uid not in matched)


def has_usable_accounts(conn) -> bool:
    """Whether conn's main database has an account owner_map can match."""
    return bool(_accounts(conn, "main"))


def _match_accounts(live_accounts, backup) -> dict:
    live = {email: (uid, sub) for uid, email, sub in live_accounts}
    mapping = {}
    for uid, email, sub in backup:
        match = live.get(email)
        new = match[0] if match and not (sub and match[1] and sub != match[1]) else None
        mapping[uid] = new if mapping.get(uid, new) == new else None
    return {old: new for old, new in mapping.items() if new is not None}


def remap_owners(conn, mapping: dict, columns) -> None:
    """On `conn`'s main database: each id in `columns` becomes mapping[id], or
    NULL (the PC owner) when the mapping doesn't name it. Ids repeat across
    libraries, so a backup's id alone would hand a member's private titles
    to a stranger."""
    conn.execute("CREATE TEMP TABLE owner_map (old INTEGER PRIMARY KEY, new INTEGER)")
    try:
        conn.executemany("INSERT INTO temp.owner_map (old, new) VALUES (?, ?)", mapping.items())
        for table, column in columns:
            cols = {r[1] for r in conn.execute(f'PRAGMA main.table_info("{table}")')}
            if column in cols:
                # One statement per table, so a swap (1 -> 2, 2 -> 1) can't chain.
                conn.execute(f'UPDATE main."{table}" SET "{column}" = (SELECT new FROM '
                             f'temp.owner_map WHERE old = main."{table}"."{column}") '
                             f'WHERE "{column}" IS NOT NULL')
    finally:
        conn.execute("DROP TABLE temp.owner_map")


def match_owners(conn, mapping: dict) -> int:
    """remap_owners on the staged library.db's restored rows; private flags
    are left as they are. Returns how many titles changed owner."""
    reassigned = sum(1 for (owner,) in conn.execute(
        "SELECT owner_user_id FROM main.dramas WHERE owner_user_id IS NOT NULL")
        if mapping.get(owner) != owner)
    remap_owners(conn, mapping, _RESTORED_ACCOUNT_ID_COLUMNS)
    match_mark_accounts(conn, mapping)
    match_profile_accounts(conn, mapping)
    _match_account_settings(conn, mapping)
    return reassigned


# The app_settings kept under an account's id: <name>.<id>.
_ACCOUNT_SETTINGS = ("account_prefs", "glossary.name_marks", "member_jobs_per_day", "member_jobs_today",
                     "quick_video.profile_id")


def _match_account_settings(conn, mapping: dict) -> None:
    """On the staged library.db: an account's restored settings go to the live
    account `mapping` names, and are dropped when it names none."""
    matched = []
    for key, value in conn.execute("SELECT key, value FROM main.app_settings").fetchall():
        name, _, uid = key.rpartition(".")
        if name in _ACCOUNT_SETTINGS and uid.isdecimal():   # not "pc", the PC's own
            conn.execute("DELETE FROM main.app_settings WHERE key = ?", (key,))
            if int(uid) in mapping:
                matched.append((f"{name}.{mapping[int(uid)]}", value))
    conn.executemany("INSERT OR REPLACE INTO main.app_settings (key, value) VALUES (?, ?)", matched)


def keep_job_limits(conn, live_path: str) -> None:
    """The daily job limits set on this PC stay, as its accounts' rights do: a backup must not lift one."""
    if not os.path.isfile(live_path):
        return
    conn.execute("ATTACH DATABASE ? AS cur", (_ro_uri(live_path),))
    try:
        if conn.execute("SELECT 1 FROM cur.sqlite_master WHERE name = 'app_settings'").fetchone():
            conn.execute("INSERT OR REPLACE INTO main.app_settings (key, value) SELECT key, value "
                         "FROM cur.app_settings WHERE key GLOB 'member_jobs_per_day.[0-9]*'")
    finally:
        conn.execute("DETACH DATABASE cur")


def match_profile_accounts(conn, mapping: dict) -> None:
    """On the staged library.db's restored reading profiles: an account's resume points,
    history and notes go to the live account `mapping` names; an account the mapping
    doesn't name loses them, because handing them to the PC would mix them into its own."""
    if "user_id" not in {r[1] for r in conn.execute('PRAGMA main.table_info("profiles")')}:
        return
    conn.execute("CREATE TEMP TABLE profile_map (old INTEGER PRIMARY KEY, new INTEGER)")
    try:
        conn.executemany("INSERT INTO temp.profile_map (old, new) VALUES (?, ?)",
                         [(old, new) for old, new in mapping.items() if old > 0 and new > 0])
        gone = "(SELECT id FROM main.profiles WHERE user_id IS NOT NULL AND user_id NOT IN " \
               "(SELECT old FROM temp.profile_map))"
        for table in ("progress", "personal_notes", "reading_history"):
            conn.execute(f"DELETE FROM main.{table} WHERE profile_id IN {gone}")
        conn.execute(f"DELETE FROM main.profiles WHERE id IN {gone}")
        # Through negative ids, so a swap (1 -> 2, 2 -> 1) can't collide on the unique index.
        conn.execute("UPDATE main.profiles SET user_id = -(SELECT new FROM temp.profile_map "
                     "WHERE old = user_id) WHERE user_id > 0")
        conn.execute("UPDATE main.profiles SET user_id = -user_id WHERE user_id < 0")
    finally:
        conn.execute("DROP TABLE temp.profile_map")


def match_mark_accounts(conn, mapping: dict) -> None:
    """On the staged library.db's restored chapter marks and watch bookmarks: an account's
    rows go to the live account `mapping` names, and are dropped when it names none (handing
    them to the PC would mix them into the PC's own). The PC's rows (user_id 0) stay the PC's.
    A table the backup predates, or one with no user_id yet, is left alone."""
    tables = [t for t in _MARK_TABLES
              if "user_id" in {r[1] for r in conn.execute(f'PRAGMA main.table_info("{t}")')}]
    if not tables:
        return
    conn.execute("CREATE TEMP TABLE mark_map (old INTEGER PRIMARY KEY, new INTEGER)")
    try:
        conn.executemany("INSERT INTO temp.mark_map (old, new) VALUES (?, ?)",
                         [(old, new) for old, new in mapping.items() if old > 0 and new > 0])
        for table in tables:
            conn.execute(f"DELETE FROM main.{table} WHERE user_id IS NOT 0 "
                         "AND user_id NOT IN (SELECT old FROM temp.mark_map)")
            # Through negative ids, so a swap (1 -> 2, 2 -> 1) can't collide on a primary key.
            conn.execute(f"UPDATE OR REPLACE main.{table} SET user_id = -(SELECT new FROM "
                         "temp.mark_map WHERE old = user_id) WHERE user_id > 0")
            conn.execute(f"UPDATE main.{table} SET user_id = -user_id WHERE user_id < 0")
    finally:
        conn.execute("DROP TABLE temp.mark_map")


def match_source_owners(sources_path: str, mapping: dict) -> None:
    conn = _open_carry_conn(sources_path)
    try:
        remap_owners(conn, mapping, _SOURCES_ACCOUNT_ID_COLUMNS)
        _forget_move_undo(conn)
        _match_dismissal_accounts(conn, mapping)
        _match_follower_accounts(conn, mapping)
        _match_follower_accounts(conn, mapping, "phone_sync", drop_unmatched=True)
        _match_follower_accounts(conn, mapping, "phone_sync_seq", drop_unmatched=True)
        _match_follower_accounts(conn, mapping, "grab_last_pages", drop_unmatched=True)
        _match_follower_accounts(conn, mapping, "series_save_folders", drop_unmatched=True)
    finally:
        conn.close()


def _match_follower_accounts(conn, mapping: dict, table: str = "tracked_series_followers", drop_unmatched: bool = False) -> None:
    """Who tracks each series (or whose phone sync rows these are) goes to the live account `mapping`
    names, or to the PC (0) for an account it doesn't name, like the series' other account columns.
    `table` is always one of this module's own table names. With `drop_unmatched`, rows of an account the
    mapping doesn't name are deleted instead (personal data, like the reading marks, must not be mixed into the PC's own)."""
    assert table in ("tracked_series_followers", "phone_sync", "phone_sync_seq", "grab_last_pages",
                     "series_save_folders")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone():
        return
    conn.execute("CREATE TEMP TABLE follower_map (old INTEGER PRIMARY KEY, new INTEGER)")
    try:
        conn.executemany("INSERT INTO temp.follower_map (old, new) VALUES (?, ?)",
                         [(old, new) for old, new in mapping.items() if old > 0 and new > 0])
        conn.execute(f"DELETE FROM main.{table} WHERE user_id < 0")
        if drop_unmatched:
            conn.execute(f"DELETE FROM main.{table} WHERE user_id > 0 AND user_id NOT IN (SELECT old FROM temp.follower_map)")
        # Through negative ids, so a swap (1 -> 2, 2 -> 1) can't collide on the primary key.
        conn.execute(f"UPDATE OR REPLACE main.{table} SET user_id = "
                     "-COALESCE((SELECT new FROM temp.follower_map WHERE old = user_id), 0) WHERE user_id > 0")
        conn.execute(f"UPDATE OR REPLACE main.{table} SET user_id = -user_id WHERE user_id < 0")
        conn.commit()
    finally:
        conn.execute("DROP TABLE temp.follower_map")


def _match_dismissal_accounts(conn, mapping: dict) -> None:
    """Notice dismissals go to the live account `mapping` names and are dropped for an account
    it doesn't name; the PC's (user_id 0) stay the PC's."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'chapter_notification_dismissals'").fetchone():
        return
    conn.execute("CREATE TEMP TABLE dismissal_map (old INTEGER PRIMARY KEY, new INTEGER)")
    try:
        conn.executemany("INSERT INTO temp.dismissal_map (old, new) VALUES (?, ?)",
                         [(old, new) for old, new in mapping.items() if old > 0 and new > 0])
        conn.execute("DELETE FROM main.chapter_notification_dismissals WHERE user_id != 0 "
                     "AND user_id NOT IN (SELECT old FROM temp.dismissal_map)")
        # Through negative ids, so a swap (1 -> 2, 2 -> 1) can't collide on the primary key.
        conn.execute("UPDATE OR REPLACE main.chapter_notification_dismissals SET user_id = "
                     "-(SELECT new FROM temp.dismissal_map WHERE old = user_id) WHERE user_id > 0")
        conn.execute("UPDATE main.chapter_notification_dismissals SET user_id = -user_id WHERE user_id < 0")
        conn.commit()
    finally:
        conn.execute("DROP TABLE temp.dismissal_map")


def _forget_move_undo(conn) -> None:
    """An undo would write the snapshot's title and account ids, and its download switches, over
    everything the restore just settled, and a backup file can come from anywhere."""
    from sources import store as src_store
    if "series_migrations" in _table_names(conn, "main"):
        src_store.forget_move_undo(conn)


def hand_follows_to_pc_owner(sources_path: str) -> None:
    """The restored followed channels name accounts of the backup's library,
    which the live accounts kept by the restore are not: each passes to the
    PC owner (no account), without the owner's powers or automatic checks
    until someone turns them back on."""
    conn = _open_carry_conn(sources_path)
    try:
        if "followed_channels" in _table_names(conn, "main"):
            conn.execute("UPDATE followed_channels SET owner_user_id = NULL, pc_owner = 0, "
                         "auto_check = 0, mode = 'notify'")
    finally:
        conn.close()


def drop_pc_owner_follow_powers(sources_path: str) -> None:
    """For a restore that brings the backup's accounts: a backup file can come from
    anywhere and its accounts come back as members, so no follow keeps the PC owner's
    powers (auto-start, the owner's cookies, push). One that names no account was the
    backup PC owner's and also stops checking on its own. An account id the restore
    does not create can later be given to a new account, which may be an admin, so
    the poller's later check of the owner is not enough."""
    conn = _open_carry_conn(sources_path)
    try:
        if "followed_channels" in _table_names(conn, "main"):
            conn.execute("UPDATE followed_channels SET pc_owner = 0, mode = 'notify'")
            conn.execute("UPDATE followed_channels SET auto_check = 0 WHERE owner_user_id IS NULL")
    finally:
        conn.close()


def stop_owner_login_fetches(sources_path: str) -> None:
    """A restored series that names no account would import or save chapter pages with the PC
    owner's browser login (chapter_check_service), and a backup file can come from anywhere: such
    a series gets automatic import and CBZ saving off until the owner turns them back on."""
    conn = _open_carry_conn(sources_path)
    try:
        if "tracked_series" in _table_names(conn, "main"):
            conn.execute("UPDATE tracked_series SET auto_import = 0, save_cbz = 0 "
                         "WHERE linked_by_user_id IS NULL AND save_cbz_by_user_id IS NULL")
        _forget_move_undo(conn)
    finally:
        conn.close()


# Every sources.db column that names an account (0 is the PC in the user_id ones).
_SOURCES_ACCOUNT_COLUMNS = (*_SOURCES_ACCOUNT_ID_COLUMNS,
                            ("tracked_series_followers", "user_id"), ("phone_sync", "user_id"),
                            ("phone_sync_seq", "user_id"), ("chapter_notification_dismissals", "user_id"),
                            ("grab_last_pages", "user_id"),
                            ("series_save_folders", "user_id"), ("followed_channels", "owner_user_id"))


def raise_account_floor(library_path: str, sources_path: str) -> None:
    """New account ids on the staged library.db start above every id the staged sources.db names, as
    settle_accounts does for library.db's own columns: a new account given such an id would inherit
    that account's series, follows and sync data."""
    conn = _open_carry_conn(sources_path)
    try:
        tables = set(_table_names(conn, "main"))
        floor = 0
        for table, column in _SOURCES_ACCOUNT_COLUMNS:
            if table in tables and column in _columns(conn, table):
                floor = max(floor, conn.execute(
                    f'SELECT COALESCE(MAX("{column}"), 0) FROM main."{table}" '
                    f"WHERE typeof(\"{column}\") = 'integer'").fetchone()[0])
    finally:
        conn.close()
    if floor <= 0:
        return
    conn = _open_carry_conn(library_path)
    try:
        conn.execute("UPDATE main.sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'users'", (floor,))
    finally:
        conn.close()


def forget_live_accounts(sources_path: str) -> None:
    """For a Reset, and for a restore that takes the backup's accounts while this PC's sources.db stays (the backup
    has none): its rows name accounts the library no longer has, and restored accounts can have the same ids,
    so each row passes to the PC as for an account that matches no one. A member's CBZ saving stops first,
    since without an account it would run with the PC owner's browser sign-in, and their followed
    channels come back without the owner's powers or automatic checks."""
    conn = _open_carry_conn(sources_path)
    try:
        tables = set(_table_names(conn, "main"))
        if "tracked_series" in tables:
            conn.execute("UPDATE tracked_series SET save_cbz = 0 WHERE save_cbz_by_user_id IS NOT NULL")
        if "followed_channels" in tables:
            conn.execute("UPDATE followed_channels SET owner_user_id = NULL, pc_owner = 0, auto_check = 0, "
                         "mode = 'notify' WHERE owner_user_id IS NOT NULL")
    finally:
        conn.close()
    match_source_owners(sources_path, {})


def unlink_dramas(sources_path: str) -> None:
    from sources import store as src_store
    conn = _open_carry_conn(sources_path)
    try:
        src_store.forget_drama_links(conn)
    finally:
        conn.close()


def folders_left_behind(old_dir: str, skip) -> list:
    """Names of the folders still in the previous library that are not in
    `skip` (what the zip held, media, folders the app rebuilds)."""
    try:
        with os.scandir(old_dir) as entries:
            return sorted(e.name for e in entries
                          if e.is_dir(follow_symlinks=False) and e.name not in skip)
    except OSError:
        return []
