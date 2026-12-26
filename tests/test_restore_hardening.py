"""Tests that a library restore refuses tampered or crafted backups, migrates old-schema ones, and the other restore-safety follow-ups."""

import io
import os
import zipfile

import pytest

from jobs import job_launch
import db
from services import library_admin_service as las
from services import library_backup_restore_service as lbr
from services import library_restore_service as lrs
from lib.errors import ConflictError, InvalidInputError, NotFoundError
import sqlite3
import tempfile

from services import page_server
from services import auth_service
from sources import store as src_store
from tests.test_library_admin_service import (_backup_bytes, _leftovers, _new, _restore, _rewrite, _write,
                                              _zip)


# ---- security re-review follow-ups ----------------------------------------

def _tampered(data, sql_statements, name="library.db"):
    """data with its `name` database changed by sql_statements."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        raw = zf.read(name)
    fd, path = tempfile.mkstemp(suffix=".db")
    os.write(fd, raw)
    os.close(fd)
    try:
        conn = sqlite3.connect(path)
        for sql in sql_statements:
            conn.execute(sql)
        conn.commit()
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.close()
        with open(path, "rb") as f:
            return _rewrite(data, replace={name: f.read()})
    finally:
        os.remove(path)


def _refused_unchanged(data):
    a_count = len(db.list_dramas())
    users = {u["email"] for u in db.auth_list_users()}
    with pytest.raises(InvalidInputError) as ei:
        _restore(data)
    assert db.LIBRARY_DIR not in str(ei.value)
    assert len(db.list_dramas()) == a_count
    assert {u["email"] for u in db.auth_list_users()} == users
    assert not _leftovers()


def test_trigger_in_library_db_refused(isolated_db):
    _new("A")
    data = _tampered(_backup_bytes(), [
        "CREATE TRIGGER t AFTER UPDATE ON job_records BEGIN "
        "INSERT INTO users (email, is_admin, is_active) VALUES ('evil@x', 1, 1); END"])
    _new("B")
    _refused_unchanged(data)
    assert db.auth_get_user_by_email("evil@x") is None


def test_view_named_lines_refused(isolated_db):
    _new("A")
    data = _tampered(_backup_bytes(), ["DROP TABLE lines",
                                       "CREATE VIEW lines AS SELECT 1 AS id"])
    _refused_unchanged(data)


def test_trigger_in_sources_db_refused(isolated_db):
    _new("A")
    src_store.set_setting("http_proxy_url", "")
    data = _tampered(_backup_bytes(), [
        "CREATE TRIGGER t AFTER INSERT ON access_attempts BEGIN "
        "UPDATE settings SET value = '\"http://evil:1\"' WHERE key = 'http_proxy_url'; END"],
        name="sources.db")
    _refused_unchanged(data)
    assert src_store.get_setting("http_proxy_url") == ""


def test_restoring_an_older_sources_db_scrubs_its_url_tokens(isolated_db):
    """The staged sources.db is created current and then filled with the
    backup's rows, so the one-time row scrub has to be forced on it
    (audit gap G1): a pre-scrub backup must not bring tokens back."""
    _new("A")
    src_store.connect().close()      # the library has a sources.db to back up
    token = "RESTORETOKENSENTINEL7c"
    data = _tampered(_backup_bytes(), [
        "PRAGMA user_version = 0",
        f"INSERT INTO source_health(source, consecutive_failures, last_error) "
        f"VALUES('oldsrc', 1, 'Challenge at https://old.example/x?token={token}')",
        f"INSERT INTO tracked_series(source, series_id, title, url) "
        f"VALUES('oldsrc', 's1', 'Old', 'https://old.example/s1?sig={token}')",
        f"INSERT INTO cache_index(url, sha256, size, retention, created_at) "
        f"VALUES('https://old.example/p?token={token}', 'ab', 1, 'keep', 1)"],
        name="sources.db")
    _restore(data)
    with src_store.connect() as conn:
        tables = [r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        dump = repr([dict(r) for t in tables for r in conn.execute(f"SELECT * FROM {t}")])
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert token not in dump and "oldsrc" in dump
    assert version == src_store.SCRUBBED_VERSION
    assert src_store.list_tracked_series()[0]["url"] == "https://old.example/s1"


def test_a_sources_db_from_before_failures_were_counted_restores_with_none(isolated_db):
    _new("A")
    src_store.record_import_retry("site", "s1", 1, [("c1", "One", "failed", "down")], failures={"c1": "TIMEOUT"})
    data = _tampered(_backup_bytes(), [
        "DROP TABLE source_stage_health",
        *(f"ALTER TABLE import_retry DROP COLUMN {c}" for c in ("attempts", "error_kind", "last_attempt"))],
        name="sources.db")
    _restore(data)
    [row] = src_store.import_retry_rows("site", "s1", 1)
    assert (row["error"], row["attempts"], row["error_kind"], row["last_attempt"]) == ("down", 0, None, None)
    from sources import health
    assert health.stages("site") == {}
    health.record_stage("site", health.SEARCH)
    assert list(health.stages("site")) == ["search"]


@pytest.mark.parametrize("member", ["./backups/exports/planted.zip",
                                    "extension_token.txt.", "backups/ /x", "a//b",
                                    "NUL", "media/con.txt", "CONIN$", "lpt1/x.wav"])
def test_kept_name_variants_rejected_by_validation(isolated_db, member):
    with pytest.raises(InvalidInputError):
        lbr.validate_backup_zip(_zip({"library.db": b"x", member: b"x"}))


@pytest.mark.parametrize("member", ["./backups/exports/planted.zip", "../outside.txt",
                                    "/abs.txt", "C:/x.txt", "extension_token.txt.", "a//b",
                                    "media/Aux.mp3", "CONOUT$"])
def test_restore_core_refuses_unsafe_names_without_the_service_check(isolated_db, member):
    """Direct call, no service validation: the core checks names itself, so
    a second caller can't extract an unchecked zip."""
    _new("A")
    _write(page_server.TOKEN_FILENAME, b"current-token")
    count = len(db.list_dramas())
    data = _rewrite(_backup_bytes(), extra={member: b"x"})
    with pytest.raises(ValueError, match="unsafe file path"):
        lrs.restore_library_backup(data, db.LIBRARY_DIR)
    assert len(db.list_dramas()) == count and not _leftovers()
    with open(os.path.join(db.LIBRARY_DIR, page_server.TOKEN_FILENAME), "rb") as f:
        assert f.read() == b"current-token"
    with pytest.raises(NotFoundError):
        las.admin_artifact_path("export")


def test_kept_name_variants_removed_from_staging(isolated_db, tmp_path):
    """Direct call (no service validation): a name that passes the core's own
    check but that the filesystem resolves to a kept name (a case variant on
    Windows) is removed from staging. "./backups/..." is refused outright now
    (test_restore_core_refuses_unsafe_names_without_the_service_check)."""
    _new("A")
    _write(page_server.TOKEN_FILENAME, b"current-token")
    data = _rewrite(_backup_bytes(), extra={
        "BACKUPS/planted.zip": b"x",
    })
    lrs.restore_library_backup(data, db.LIBRARY_DIR)
    with pytest.raises(NotFoundError):
        las.admin_artifact_path("export")
    with open(os.path.join(db.LIBRARY_DIR, page_server.TOKEN_FILENAME), "rb") as f:
        assert f.read() == b"current-token"
    # Canonical removal: a planted plain FILE named "backups" is removed too.
    lib2 = str(tmp_path / "lib2")
    os.makedirs(os.path.join(lib2, "backups"))
    with open(os.path.join(lib2, "backups", "keep.zip"), "wb") as f:
        f.write(b"k")
    lrs.restore_library_backup(_rewrite(data, extra={"backups": b"a file"}), lib2)
    assert os.path.isfile(os.path.join(lib2, "backups", "keep.zip"))


def test_sidecar_members_not_extracted(isolated_db):
    _new("A")
    data = _rewrite(_backup_bytes(), extra={"library.db-wal": b"junk", "sources.db-shm": b"j",
                                            "library.db-journal": b"j"})
    lrs.restore_library_backup(data, db.LIBRARY_DIR)
    for n in ("library.db-journal",):
        assert not os.path.exists(os.path.join(db.LIBRARY_DIR, n))
    assert db.list_dramas()


def test_old_schema_backup_restores(isolated_db):
    """A backup from before job_records.cancel_requested (Slice 22) and the
    auth tables existed still restores; the staged copy is migrated."""
    _new("Old")
    data = _tampered(_backup_bytes(), [
        "DROP TABLE users", "DROP TABLE user_permissions", "DROP TABLE auth_sessions",
        "DROP TABLE audit_log",
        "CREATE TABLE jr_old AS SELECT job_id, status, progress, message, error, description, "
        "started_at, finished_at, updated_at FROM job_records",
        "DROP TABLE job_records", "ALTER TABLE jr_old RENAME TO job_records"])
    auth_service.add_user("current@example.com")
    _restore(data)
    assert [d["title_en"] for d in db.list_dramas()] == ["Old"]
    assert {u["email"] for u in db.auth_list_users()} == {"current@example.com"}
    assert db.get_job_record(las.BACKUP_JOB_ID)["status"] == "cancelled"


def test_restore_aborts_if_auth_changed_meanwhile(isolated_db, monkeypatch):
    a = _new("A")
    data = _backup_bytes()
    b = _new("B")
    orig = las.any_job_running
    calls = []

    def running():
        calls.append(1)
        if len(calls) == 2:   # the before_swap re-check: a sign-in happens now
            auth_service.add_user("new@example.com")
        return orig()
    monkeypatch.setattr(lbr, "any_job_running", running)
    with pytest.raises(ConflictError):
        _restore(data)
    assert db.get_drama(a) and db.get_drama(b)
    assert db.auth_get_user_by_email("new@example.com")
    assert not _leftovers()


def test_maintenance_blocks_restore(isolated_db):
    assert job_launch.enter_maintenance()
    try:
        with pytest.raises(ConflictError):
            _restore(_zip({"library.db": b"x"}))
    finally:
        job_launch.exit_maintenance()
    assert job_launch.acquire_exclusive("t")
    job_launch.release_exclusive()


def test_restore_audit_actor(isolated_db):
    _new("A")
    uid = auth_service.add_user("admin@example.com")["id"]
    lbr.restore_backup(_backup_bytes(), confirm=True, confirm_text="RESTORE", actor_id=uid)
    entry = [e for e in auth_service.list_audit() if e["action"] == "library.restore"][0]
    assert entry["user_id"] == uid


# ---- round 2: the upload never becomes a live schema (N1-N3) ---------------

def _raw_tampered(data, fn):
    """data with library.db changed by fn(conn) on a raw connection."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        raw = zf.read("library.db")
    fd, path = tempfile.mkstemp(suffix=".db")
    os.write(fd, raw)
    os.close(fd)
    try:
        conn = sqlite3.connect(path, isolation_level=None)
        conn.execute("PRAGMA journal_mode = DELETE")
        fn(conn)
        conn.close()
        with open(path, "rb") as f:
            return _rewrite(data, replace={"library.db": f.read()})
    finally:
        os.remove(path)


def test_mislabelled_trigger_row_refused(isolated_db):
    _new("A")
    evil_sql = ("CREATE TRIGGER t AFTER UPDATE ON job_records BEGIN "
                "INSERT INTO users (email, is_admin, is_active) VALUES ('evil@x', 1, 1); END")

    def plant(conn):
        conn.execute("PRAGMA writable_schema = ON")
        conn.execute("INSERT INTO sqlite_master (type, name, tbl_name, rootpage, sql) "
                      "VALUES ('table', 't', 'job_records', 0, ?)", (evil_sql,))
        conn.execute("PRAGMA writable_schema = OFF")
    data = _raw_tampered(_backup_bytes(), plant)
    before = {u["email"] for u in db.auth_list_users()}
    with pytest.raises(InvalidInputError):
        _restore(data)
    assert {u["email"] for u in db.auth_list_users()} == before
    assert db.auth_get_user_by_email("evil@x") is None
    assert not _leftovers()


def test_virtual_table_named_dramas_refused(isolated_db):
    _new("A")

    def plant(conn):
        conn.execute("DROP TABLE dramas")
        conn.execute("CREATE VIRTUAL TABLE dramas USING fts5(title)")
    try:
        data = _raw_tampered(_backup_bytes(), plant)
    except sqlite3.OperationalError:
        pytest.skip("this SQLite build has no fts5")
    with pytest.raises(InvalidInputError):
        _restore(data)
    assert db.list_dramas()


def test_uploaded_users_definition_has_no_effect(isolated_db):
    _new("A")
    data = _backup_bytes()

    def plant(conn):
        conn.execute("DROP TABLE users")
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, is_admin TEXT, "
                     "is_active INTEGER)")
        conn.execute("INSERT INTO users (email, is_admin, is_active) "
                     "VALUES ('evil@x', 'yes', 1)")
    data = _raw_tampered(data, plant)
    auth_service.add_user("current@example.com")
    _restore(data)
    assert {u["email"] for u in db.auth_list_users()} == {"current@example.com"}
    conn = sqlite3.connect(db.DB_PATH)
    col = [r for r in conn.execute("PRAGMA table_info(users)").fetchall() if r[1] == "is_admin"]
    conn.close()
    assert col[0][2] == "INTEGER"


def test_old_schema_backup_restores_dramas_and_lines(isolated_db):
    from core import Line
    did = _new("Old")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="句", en="Line")])
    data = _backup_bytes()

    def age(conn):   # drop a column newer code added, as an older backup would lack it
        conn.execute("ALTER TABLE vocab_lookups DROP COLUMN export_rich")
    data = _raw_tampered(data, age)
    _new("Newer")
    _restore(data)
    assert [d["title_en"] for d in db.list_dramas()] == ["Old"]
    assert [r["en"] for r in db.load_lines(did)] == ["Line"]


def test_round_trip_keeps_rows(isolated_db):
    from core import Line
    a = _new("A", status="translated")
    db.save_lines(a, [Line(idx=i, start=i, end=i + 1, zh=f"句{i}", en=f"L{i}")
                      for i in range(3)])
    sid = db.get_or_create_series("S")
    db.update_drama(a, series_id=sid)
    data = _backup_bytes()
    db.update_drama(a, status="aligned")
    _restore(data)
    d = db.get_drama(a)
    assert d["status"] == "translated" and d["series_id"] == sid
    assert [r["en"] for r in db.load_lines(a)] == ["L0", "L1", "L2"]
    b = _new("After restore")   # autoincrement continues past restored ids
    assert b > a


@pytest.mark.parametrize("sql,ok", [
    ("CREATE TABLE x (a)", True),
    ("create  unique index i on x(a)", True),
    ("/* c */ CREATE TABLE \"x\"(a)", True),
    ("CREATE TRIGGER t AFTER INSERT ON x BEGIN SELECT 1; END", False),
    ("CREATE VIEW v AS SELECT 1", False),
    ("CREATE VIRTUAL TABLE v USING fts5(a)", False),
    ("-- CREATE TABLE\nCREATE TRIGGER t", False),
    ("CREATE TEMP TABLE x (a)", False),
])
def test_schema_sql_allowlist(sql, ok):
    assert lrs._schema_sql_allowed(sql) is ok


# ---- round 3: data migrations run on the uploaded rows (R3-1, R3-2) --------

def _q(sql, args=()):
    conn = sqlite3.connect(db.DB_PATH)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def test_pre_26e_backup_migrates_progress_and_notes(isolated_db):
    did = _new("Old")
    data = _backup_bytes()

    def age(conn):
        conn.execute("DELETE FROM profiles")
        conn.execute("DELETE FROM personal_notes")
        conn.execute("DROP TABLE progress")
        conn.execute("CREATE TABLE progress (drama_id INTEGER PRIMARY KEY, "
                     "last_line_idx INTEGER DEFAULT 0, audio_position_seconds REAL DEFAULT 0, "
                     "last_page INTEGER DEFAULT 1, percent_complete REAL DEFAULT 0, "
                     "last_accessed_at TEXT)")
        conn.execute("INSERT INTO progress (drama_id, last_line_idx, percent_complete) "
                     "VALUES (?, 7, 0.5)", (did,))
        conn.execute("UPDATE dramas SET personal_notes = 'my note' WHERE id = ?", (did,))
    _restore(_raw_tampered(data, age))
    profiles = _q("SELECT id, name FROM profiles")
    assert len(profiles) == 1
    pid = profiles[0][0]
    assert _q("SELECT drama_id, profile_id, last_line_idx FROM progress") == [(did, pid, 7)]
    assert _q("SELECT profile_id, drama_id, notes FROM personal_notes") == [
        (pid, did, "my note")]


def test_pre_step2_backup_maps_line_ids(isolated_db):
    from core import Line
    did = _new("Old")
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=f"句{i}") for i in range(3)])
    data = _backup_bytes()

    def age(conn):
        for t, cols in (("translation_notes", "term TEXT, note_type TEXT, note TEXT"),
                        ("line_emotions", "emotion TEXT, intensity REAL, note TEXT")):
            conn.execute(f"DROP TABLE {t}")
            conn.execute(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         f"drama_id INTEGER NOT NULL, line_idx INTEGER, {cols}, "
                         "created_at TEXT)")
        conn.execute("INSERT INTO translation_notes (drama_id, line_idx, term, note) "
                     "VALUES (?, 2, 'x', 'n')", (did,))
        conn.execute("INSERT INTO line_emotions (drama_id, line_idx, emotion) "
                     "VALUES (?, 1, 'sad')", (did,))
    _restore(_raw_tampered(data, age))
    ids = dict(_q("SELECT idx, id FROM lines WHERE drama_id = ?", (did,)))
    assert _q("SELECT line_id FROM translation_notes") == [(ids[2],)]
    assert _q("SELECT line_id FROM line_emotions") == [(ids[1],)]


@pytest.mark.parametrize("sql", [
    "CREATE TABLE x (a INTEGER, b INTEGER GENERATED ALWAYS AS (a * 2))",
    "CREATE TABLE x (a INTEGER, b INTEGER AS (a * 2) VIRTUAL)",
])
def test_generated_columns_refused(sql):
    assert lrs._schema_sql_allowed(sql) is False


def test_generated_column_backup_refused(isolated_db):
    _new("A")
    data = _raw_tampered(_backup_bytes(), lambda c: c.execute(
        "CREATE TABLE extra (a INTEGER, b INTEGER GENERATED ALWAYS AS (a + 1))"))
    with pytest.raises(InvalidInputError):
        _restore(data)


def test_sqlite_stat_tables_dropped(isolated_db):
    _new("A")
    data = _raw_tampered(_backup_bytes(), lambda c: c.execute("ANALYZE"))
    _restore(data)
    assert not _q("SELECT name FROM sqlite_master WHERE name LIKE 'sqlite_stat%'")
    assert db.list_dramas()


def test_restore_keeps_this_pcs_watch_and_log_folders(isolated_db):
    from services import inbox_service, log_copy_service
    _new("A")
    db.set_app_setting(inbox_service.KEY, {"on": True, "path": r"\\backup-host\share\inbox"})
    db.set_app_setting(log_copy_service.FOLDER_KEY, r"\\backup-host\share\logs")
    db.set_app_setting(log_copy_service.LAST_KEY, 1.0)
    data = _backup_bytes()
    db.set_app_setting(inbox_service.KEY, {"on": False, "path": r"D:\Inbox"})
    db.set_app_setting(log_copy_service.FOLDER_KEY, "")
    db.set_app_setting(log_copy_service.LAST_KEY, None)
    _restore(data)
    assert db.get_app_setting(inbox_service.KEY) == {"on": False, "path": r"D:\Inbox"}
    assert db.get_app_setting(log_copy_service.FOLDER_KEY) == ""
    assert db.get_app_setting(log_copy_service.LAST_KEY) is None


def test_restore_keeps_only_plain_stored_file_names(isolated_db):
    did = _new("A")
    data = _tampered(_backup_bytes(), [
        f"UPDATE dramas SET audio_filename = '\\\\backup-host\\share\\a.mp3', "
        f"source_video_filename = 'C:\\Videos\\v.mp4', cover_art_filename = '../cover.png', "
        f"novel_reference_filename = 'novel.txt' WHERE id = {did}",
        f"INSERT INTO lines (drama_id, idx, start, end, zh, dub_filename) "
        f"VALUES ({did}, 0, 0, 1, 'a', 'dub_clips/line_0001_0123456789.wav')",
        f"INSERT INTO lines (drama_id, idx, start, end, zh, dub_filename) "
        f"VALUES ({did}, 1, 1, 2, 'b', 'dub_clips/../../x.wav')",
        f"INSERT INTO characters (drama_id, ref_audio_filename) VALUES ({did}, '/srv/x.wav')",
        f"INSERT INTO pages (drama_id, filename, rendered_filename) "
        f"VALUES ({did}, 'pages\\001.png', '//backup-host/share/r.png')",
        "INSERT INTO voice_bank (name, clip_filename) VALUES ('kept', 'kept.wav')",
        "INSERT INTO voice_bank (id, name, clip_filename) VALUES (900, 'gone', '\\\\backup-host\\share\\c.wav')",
        "INSERT INTO series (id, name) VALUES (800, 's')",
        "INSERT INTO series_characters (series_id, character_name, voice_bank_id) VALUES (800, 'c', 900)",
        "INSERT INTO benchmark_cases (label, input_filename) VALUES ('c', 'CON.wav')",
    ])
    _restore(data)
    drama = db.get_drama(did)
    assert (drama["audio_filename"], drama["source_video_filename"], drama["cover_art_filename"],
            drama["novel_reference_filename"]) == (None, None, None, "novel.txt")
    with db.get_conn() as conn:
        assert [r[0] for r in conn.execute("SELECT dub_filename FROM lines WHERE drama_id = ? "
                                           "ORDER BY idx", (did,))] == \
            ["dub_clips/line_0001_0123456789.wav", None]
        assert [tuple(r) for r in conn.execute("SELECT ref_audio_filename FROM characters")] == [(None,)]
        assert [tuple(r) for r in conn.execute("SELECT filename, rendered_filename FROM pages")] == \
            [("pages\\001.png", None)]
        assert [r[0] for r in conn.execute("SELECT name FROM voice_bank")] == ["kept"]
        assert [tuple(r) for r in conn.execute("SELECT voice_bank_id FROM series_characters")] == [(None,)]
        assert [tuple(r) for r in conn.execute("SELECT input_filename FROM benchmark_cases")] == [(None,)]


@pytest.mark.parametrize("value, subdir, ref", [
    ("a.mp3", None, "a.mp3"), ("pages\\001.png", "pages", "pages/001.png"),
    ("pages/001.png", None, None), ("other/001.png", "pages", None),
    ("\\\\host\\share\\a.mp3", None, None), ("//host/share/a.mp3", "share", None),
    ("C:a.mp3", None, None), ("/abs/a.mp3", None, None), ("..", None, None),
    ("pages/..", "pages", None), (".. ", None, None), ("pages/.. ", "pages", None),
    ("a.mp3.", None, None), ("a.mp3 ", None, None), ("NUL.mp3", None, None), ("a\x00.mp3", None, None), (3, None, None),
])
def test_stored_file_ref_decides_from_the_name_alone(value, subdir, ref, monkeypatch):
    from lib import safe_paths

    def touched(*_args, **_kwargs):
        raise AssertionError("the filesystem was touched")
    for name in ("realpath", "exists", "isfile", "isdir", "lexists", "islink"):
        monkeypatch.setattr(safe_paths.os.path, name, touched)
    assert safe_paths.stored_file_ref(value, subdir) == ref


def test_restore_clears_unsafe_dub_clips_in_saved_lines(isolated_db):
    import json
    from lib import gzip_text
    did = _new("A")

    def lines(dub):
        return json.dumps([{"id": 1, "idx": 0, "zh": "a", "dub_filename": dub},
                           {"id": 2, "idx": 1, "zh": "b", "dub_filename": "dub_clips/line_0002_0123456789.wav"}])
    unc = "\\\\backup-host\\share\\c.wav"
    packed = gzip_text.pack(lines(unc)).hex()
    data = _tampered(_backup_bytes(), [
        f"INSERT INTO line_history (id, drama_id, snapshot_json) VALUES (701, {did}, '{lines(unc)}')",
        f"INSERT INTO line_history (id, drama_id, snapshot_json) VALUES (702, {did}, X'{packed}')",
        f"INSERT INTO translation_versions (id, drama_id, lines_json) VALUES (703, {did}, '{lines('C:/x.wav')}')",
    ])
    _restore(data)
    with db.get_conn() as conn:
        rows = [(r[0], r[1]) for r in conn.execute(
            "SELECT snapshot_json, 'h' FROM line_history WHERE id IN (701, 702) "
            "UNION ALL SELECT lines_json, 'v' FROM translation_versions WHERE id = 703")]
    assert len(rows) == 3
    assert gzip_text.is_packed(rows[1][0]) or gzip_text.is_packed(rows[0][0])
    for value, _ in rows:
        assert [item["dub_filename"] for item in json.loads(gzip_text.unpack(value))] == \
            [None, "dub_clips/line_0002_0123456789.wav"]


def test_restore_drops_speaker_merge_undo_records(isolated_db):
    import json
    import time
    did = _new("A")
    snapshot = json.dumps({"source_row": {"ref_audio_filename": "\\\\backup-host\\share\\c.wav"}})
    now = time.time()
    data = _tampered(_backup_bytes(), [
        f"INSERT INTO speaker_merge_undos (id, drama_id, source_label, target_label, snapshot, stale, "
        f"created_at, expires_at) VALUES ('u1', {did}, 'A', 'B', '{snapshot}', 0, {now}, {now + 3600})",
    ])
    _restore(data)
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM speaker_merge_undos").fetchone()[0] == 0


@pytest.mark.parametrize("rel", ["\\\\backup-host\\share\\c.wav", "//backup-host/share/c.wav",
                                 "C:\\clips\\c.wav", "voice_refs/../../c.wav", "voice_refs/.. ", "other/c.wav"])
def test_voice_clip_lookup_refuses_a_stored_path_before_touching_the_disk(isolated_db, monkeypatch, rel):
    from services import characters_service, voice_clone_service
    root = db.drama_dir(1)
    monkeypatch.setattr(characters_service, "drama_dir", lambda _drama_id: root)

    def touched(*_args, **_kwargs):
        raise AssertionError("the filesystem was touched")
    for name in ("realpath", "exists", "isfile", "islink", "lexists"):
        monkeypatch.setattr(voice_clone_service.os.path, name, touched)
    assert voice_clone_service._safe_file(root, rel) is None
    assert characters_service._clip_exists(1, rel) is False


def test_voice_clip_lookup_finds_the_stored_shapes(isolated_db):
    from services import characters_service, voice_clone_service
    did = _new("A")
    for rel in ("voice_refs/clone_pick_0123456789abcdef0123456789abcdef.wav", "voicebank_3_A.wav", "a.wav"):
        _write(os.path.join("dramas", str(did), rel))
        assert voice_clone_service._safe_file(db.drama_dir(did), rel)
        assert characters_service._clip_exists(did, rel)


def _with_planted_wal(data, wal_name):
    """data whose library.db is in WAL mode, plus a `wal_name` member holding a write-ahead log
    that adds the title "Planted" to that exact file image (same salts)."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        raw = zf.read("library.db")
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "x.db")
    with open(path, "wb") as f:
        f.write(raw)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with open(path, "rb") as f:
            image = f.read()
        conn.execute("INSERT INTO dramas (title_en) VALUES ('Planted')")
        conn.commit()
        with open(path + "-wal", "rb") as f:
            wal = f.read()
    finally:
        conn.close()
        for name in os.listdir(folder):
            os.remove(os.path.join(folder, name))
        os.rmdir(folder)
    return _rewrite(data, replace={"library.db": image}, extra={wal_name: wal})


@pytest.mark.parametrize("wal_name", [".migrated_upload.db-wal", ".uploaded_library.db-wal"])
def test_planted_wal_for_staging_scratch_not_replayed(isolated_db, wal_name):
    """The staging folder's own scratch copies of the upload are opened read-write; a zip member
    beside one must not change the rows the check step saw."""
    _new("A")
    data = _with_planted_wal(_backup_bytes(), wal_name)
    lrs.restore_library_backup(data, db.LIBRARY_DIR)
    assert [d["title_en"] for d in db.list_dramas()] == ["A"]


def test_folder_entries_alone_do_not_make_a_database_only_zip_a_media_backup(isolated_db):
    """A database-only backup unpacked and zipped again with an ordinary tool gains
    'dramas/<id>/' folder entries; the live media must still all be kept."""
    from tests.test_library_admin_service import _db_only_backup
    did = _new("With audio")
    work = _write(os.path.join("dramas", str(did), "raw_transcript.json"), b"{}")
    data = _rewrite(_db_only_backup(), extra={"dramas/": b"", f"dramas/{did}/": b""})
    r = _restore(data)
    assert r["media_kept"] is True and r["previous_library_kept"] is False
    assert os.path.isfile(work)
