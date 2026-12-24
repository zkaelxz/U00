"""Backup of one person's items (library_admin_service.start_user_backup):
every table classified, and the round trip -- two users' dramas (private
and in shared series) exported for user A, restored into an empty
library -- keeps A's rows and media and nothing of B's, of the PC's or of
any auth data, checked across every table and every file in the zip."""
import builtins
import hashlib
import io
import itertools
import os
import sqlite3
import time
import zipfile

import pytest

import background_jobs
from jobs import job_launch
import db
from services import auth_service, confidence_backfill_service
from services import library_admin_service as las
from services import library_backup_restore_service as lbr
from services import library_user_backup_service as lub
from lib.errors import InvalidInputError, NotFoundError
from tests.job_helpers import wait_for_job

OTHER = "zzotherzz"   # must never leave the library in A's backup
MINE = "zzminezz"
HOUSE = "zzhousezz"   # household-wide tables kept on purpose

_counter = itertools.count(1)


def _tables(conn):
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                       "AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _cols(conn, table):
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


# ---- classification -----------------------------------------------------------

def test_every_table_is_classified(isolated_db):
    conn = sqlite3.connect(db.DB_PATH)
    try:
        tables = set(_tables(conn))
        assert tables - set(lub.USER_BACKUP_TABLES) == set(), \
            "classify the new table in library_admin_service.USER_BACKUP_TABLES"
        # bug_reports is only in libraries made before it left the schema.
        assert set(lub.USER_BACKUP_TABLES) - tables - {"bug_reports"} == set(), "stale entry"
        for t in tables:
            rule = lub.USER_BACKUP_TABLES[t][0]
            cols = set(_cols(conn, t))
            if "drama_id" in cols:
                assert rule in ("drama", "drama_spend", "profile_drama", "user_drama", "series_character",
                            "drama_series", "empty"), t
            if "profile_id" in cols:
                assert rule in ("profile_drama", "empty"), t
            if "series_id" in cols and t != "dramas":
                assert rule in ("series", "drama_series", "empty"), t
            if "page_id" in cols:
                assert rule in ("page", "empty"), t
            if cols & {"user_id", "owner_user_id"} and t not in ("dramas", "series"):
                assert rule in ("user", "user_drama", "drama_spend", "profiles", "empty"), t
            if rule == "keep":
                assert not cols & {"drama_id", "series_id", "user_id", "owner_user_id",
                                   "line_id", "page_id", "profile_id"}, t
    finally:
        conn.close()


def test_bad_user_refused(isolated_db):
    with pytest.raises(NotFoundError):
        lub.start_user_backup(424242)
    for bad in (0, -1, True, "1", 1.0):
        with pytest.raises(InvalidInputError):
            lub.start_user_backup(bad)
    assert background_jobs.list_all_jobs() == {}


# ---- the round trip -------------------------------------------------------------

def _seed_row(conn, table, fixed, marker):
    info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    single_int_pk = sum(1 for r in info if r[5]) == 1
    cols, vals = [], []
    for _cid, name, ctype, _notnull, _dflt, pk in info:
        ctype = (ctype or "").upper()
        if name in fixed:
            value = fixed[name]
        elif pk and single_int_pk and "INT" in ctype:
            continue
        elif "INT" in ctype:
            value = 1
        elif "REAL" in ctype:
            value = 1.0
        else:
            value = f"{marker}_{table}_{name}_{next(_counter)}"
        cols.append(f'"{name}"')
        vals.append(value)
    conn.execute(f'INSERT INTO "{table}" ({", ".join(cols)}) '
                 f'VALUES ({", ".join("?" for _ in vals)})', vals)


def _write(rel, data):
    path = os.path.join(db.LIBRARY_DIR, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _library_state():
    """Every row of every table (except the backup job's own job mirror and
    timing rows, and the activity log, which every ending job writes to and
    prunes old rows from) and every file outside backups/ and logs/, hashed."""
    conn = sqlite3.connect(db.DB_PATH)
    try:
        rows = {}
        for t in _tables(conn):
            if t == "activity_log":
                continue
            if t in ("job_records", "job_stage_timings"):
                rows[t] = sorted(repr(r) for r in conn.execute(
                    f"SELECT * FROM {t} WHERE job_id != ?", (las.USER_BACKUP_JOB_ID,)))
            else:
                rows[t] = sorted(repr(r) for r in conn.execute(f'SELECT * FROM "{t}"'))
    finally:
        conn.close()
    files = {}
    for root, dirs, names in os.walk(db.LIBRARY_DIR):
        if root == db.LIBRARY_DIR:
            dirs[:] = [d for d in dirs if d not in ("backups", "logs")]
        for n in names:
            full = os.path.join(root, n)
            if n.startswith("library.db"):
                continue
            with open(full, "rb") as f:
                files[os.path.relpath(full, db.LIBRARY_DIR)] = hashlib.sha256(f.read()).hexdigest()
    return rows, files


def _build_library():
    a = auth_service.add_user(f"{OTHER}-a@example.com", display_name=f"{OTHER} A")["id"]
    b = auth_service.add_user(f"{OTHER}-b@example.com", display_name=f"{OTHER} B")["id"]
    auth_service.grant_permission(a, "lines.edit")
    auth_service.create_session(a, "pytest", "203.0.113.9")
    auth_service.create_session(b, "pytest", "203.0.113.9")
    auth_service.write_audit(b, "test.action", f"{OTHER} detail")

    sa = db.create_series(f"{MINE} series", owner_user_id=a)            # A's, shared
    sb = db.create_series(f"{OTHER} series", owner_user_id=b)           # B's, shared
    d = {
        "a_in_sa": db.create_drama(title_en=f"{MINE} 1", owner_user_id=a, series_id=sa),
        "a_in_sb": db.create_drama(title_en=f"{MINE} 2", owner_user_id=a, series_id=sb),
        "a_private": db.create_drama(title_en=f"{MINE} 3", owner_user_id=a, is_private=1),
        "b_in_sa": db.create_drama(title_en=f"{OTHER} 1", owner_user_id=b, series_id=sa),
        "b_in_sb": db.create_drama(title_en=f"{OTHER} 2", owner_user_id=b, series_id=sb),
        "b_private": db.create_drama(title_en=f"{OTHER} 3", owner_user_id=b, is_private=1),
        "pc": db.create_drama(title_en=f"{OTHER} pc"),
    }
    mine = {d["a_in_sa"], d["a_in_sb"], d["a_private"]}

    conn = sqlite3.connect(db.DB_PATH)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        chars = {}
        for sid, marker in ((sa, MINE), (sb, OTHER)):
            for t in ("series_characters", "glossary_terms", "translation_memory", "word_replacements",
                      "glossary_dismissals"):
                _seed_row(conn, t, {"series_id": sid}, marker)
            chars[sid] = conn.execute("SELECT id FROM series_characters WHERE series_id = ?",
                                      (sid,)).fetchone()[0]
            _seed_row(conn, "series_character_pictures",
                      {"series_id": sid, "series_character_id": chars[sid]}, marker)
        series_of = {did: sid for did, sid in conn.execute("SELECT id, series_id FROM dramas")}
        drama_tables = [t for t in _tables(conn)
                        if t != "dramas" and "drama_id" in _cols(conn, t)]
        for did in d.values():
            marker = MINE if did in mine else OTHER
            for t in drama_tables:
                fixed = {"drama_id": did}
                if t == "pages":
                    fixed["filename"] = "pages/p1.png"        # written below
                if "series_character_id" in _cols(conn, t):
                    fixed["series_character_id"] = chars[series_of[did] or sb]
                _seed_row(conn, t, fixed, marker)
        for page_id, did in conn.execute("SELECT id, drama_id FROM pages").fetchall():
            _seed_row(conn, "bubbles", {"page_id": page_id}, MINE if did in mine else OTHER)
        for t in ("usage_log", "vocab_lookups", "edit_samples"):
            _seed_row(conn, t, {"drama_id": None}, OTHER)         # nobody's rows
        for uid, marker in ((a, MINE), (b, OTHER), (None, OTHER)):
            _seed_row(conn, "translate_history", {"user_id": uid}, marker)
        for scope, marker in (("global", OTHER), (f"series:{sa}", MINE), (f"series:{sb}", OTHER)):
            _seed_row(conn, "style_profile", {"scope": scope}, marker)
        _seed_row(conn, "profiles", {"user_id": b}, OTHER)        # another account's reading data
        other_profile = conn.execute("SELECT MAX(id) FROM profiles").fetchone()[0]
        _seed_row(conn, "profiles", {"user_id": a}, MINE)         # A's own reading data
        a_profile = conn.execute("SELECT MAX(id) FROM profiles").fetchone()[0]
        for t in ("progress", "personal_notes", "reading_history"):
            conn.execute(f'UPDATE "{t}" SET profile_id = ? WHERE drama_id IN ({",".join("?" for _ in mine)})',
                         (a_profile, *mine))
        conn.execute("UPDATE chapter_marks SET user_id = ?", (a,))
        for did in mine:                          # its reading data on A's dramas stays behind
            for t in ("progress", "personal_notes", "reading_history"):
                _seed_row(conn, t, {"drama_id": did, "profile_id": other_profile}, OTHER)
            _seed_row(conn, "chapter_marks", {"drama_id": did, "user_id": b}, OTHER)  # B's marks on A's dramas
        seeded = set(drama_tables) | {"series_characters", "series_character_pictures", "glossary_terms", "bubbles",
                                      "translation_memory", "glossary_dismissals", "word_replacements", "translate_history",
                                      "style_profile", "profiles", "dramas", "series", "users",
                                      "user_permissions", "auth_sessions", "audit_log"}
        for t in _tables(conn):
            if t not in seeded:
                rule = lub.USER_BACKUP_TABLES[t][0]
                _seed_row(conn, t, {}, HOUSE if rule == "keep" else OTHER)
        # A pre-Step-2 migration copy and a table nobody classified yet.
        conn.execute("CREATE TABLE _backup_step2_translation_notes AS "
                     "SELECT * FROM translation_notes")
        conn.execute("CREATE TABLE zz_unclassified (drama_id INTEGER, note TEXT)")
        conn.execute("INSERT INTO zz_unclassified VALUES (?, ?)", (d["a_in_sa"], f"{OTHER} x"))
        conn.commit()
    finally:
        conn.close()

    for did in d.values():
        marker = (MINE if did in mine else OTHER).encode()
        _write(f"dramas/{did}/audio.wav", marker + b" audio")
        _write(f"dramas/{did}/pages/p1.png", marker + b" page")
    _write("dramas/999999/audio.wav", OTHER.encode())             # no such drama
    _write("dramas/stray.txt", OTHER.encode())
    _write("voice_bank/clip.wav", OTHER.encode())
    _write("benchmark_cases/case.wav", OTHER.encode())
    _write("stray.txt", OTHER.encode())
    _write(".env", OTHER.encode())
    _write(f"dramas/{d['a_in_sa']}/.env", OTHER.encode())
    try:
        os.symlink(os.path.join(db.DRAMAS_DIR, str(d["b_private"]), "audio.wav"),
                   os.path.join(db.DRAMAS_DIR, str(d["a_in_sa"]), "link.wav"))
        os.symlink(os.path.join(db.DRAMAS_DIR, str(d["b_private"])),
                   os.path.join(db.DRAMAS_DIR, str(d["a_in_sa"]), "linkdir"))
    except (OSError, NotImplementedError):
        pass
    return a, b, sa, sb, d, mine, drama_tables


def _assert_clean_db_file(path):
    for p in (path, path + "-wal"):
        if os.path.exists(p):
            with open(p, "rb") as f:
                leaked = OTHER.encode() in f.read().lower()
            assert not leaked, p


def _assert_sequences_match_kept_rows(data):
    """Every AUTOINCREMENT counter in the zip is the highest kept id (no
    household-wide counts); an emptied table has none."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        raw = zf.read("library.db")
    path = os.path.join(os.path.dirname(db.LIBRARY_DIR), "seq_check.db")
    with open(path, "wb") as f:
        f.write(raw)
    conn = sqlite3.connect(path)
    try:
        seqs = dict(conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall())
        assert seqs, "expected kept AUTOINCREMENT tables"
        for name, seq in seqs.items():
            assert seq == conn.execute(f'SELECT MAX(rowid) FROM "{name}"').fetchone()[0], name
        for t, (rule, _why) in lub.USER_BACKUP_TABLES.items():
            if rule == "empty":
                assert t not in seqs, t
    finally:
        conn.close()
        os.remove(path)


def _assert_no_other_rows(conn):
    for t in _tables(conn):
        for row in conn.execute(f'SELECT * FROM "{t}"'):
            assert OTHER not in repr(row).lower(), (t, row)


def test_user_backup_round_trip(isolated_db, tmp_path):
    a, b, sa, sb, d, mine, drama_tables = _build_library()
    before = _library_state()

    r = lub.start_user_backup(a)
    assert r == {"job_id": las.USER_BACKUP_JOB_ID}
    st = wait_for_job(r["job_id"], timeout=20)
    assert st["status"] == "done", st.get("error")
    assert set(st["result"]) == {"name", "size"}
    info = las.latest_admin_artifact("user_backup")
    assert db.LIBRARY_DIR not in repr(info) and OTHER not in info["name"]
    assert info["name"].startswith("baihe_my_items_backup_") and info["name"].endswith(".zip")
    with open(las.admin_artifact_path("user_backup")["path"], "rb") as f:
        data = f.read()

    # The live library was only read.
    assert _library_state() == before
    assert {x["id"] for x in db.list_dramas()} == set(d.values())

    # Every file in the zip: only A's drama folders and the database, and
    # no byte of anyone else's data (the database file included, so no
    # deleted row survives in a free page).
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        for n in names:
            leaked = OTHER.encode() in zf.read(n).lower()
            assert not leaked, n
    allowed = {"library.db"} | {f"dramas/{did}/{f}" for did in mine
                                for f in ("audio.wav", "pages/p1.png")}
    assert set(names) == allowed
    lbr.validate_backup_zip(data)
    _assert_sequences_match_kept_rows(data)

    # Restore into an empty library.
    fresh = tmp_path / "fresh" / "library"
    fresh.mkdir(parents=True)
    db.configure_library_dir(str(fresh))
    db.init_db()
    assert db.list_dramas() == []
    background_jobs.clear_all_jobs()
    assert lbr.restore_backup(data, confirm=True, confirm_text="RESTORE")["restored"] is True
    assert confidence_backfill_service.wait(10.0)

    conn = sqlite3.connect(db.DB_PATH)
    try:
        _assert_no_other_rows(conn)
        tables = set(_tables(conn))
        assert "zz_unclassified" not in tables
        assert not [t for t in tables if t.startswith("_backup_step2_")]
        # A's dramas and series, no owner id from the old library.
        assert sorted(r[0] for r in conn.execute("SELECT id FROM dramas")) == sorted(mine)
        assert [tuple(r) for r in conn.execute("SELECT id, owner_user_id FROM series")] == \
            [(sa, None)]
        series_of = dict(conn.execute("SELECT id, series_id FROM dramas").fetchall())
        assert series_of == {d["a_in_sa"]: sa, d["a_in_sb"]: None, d["a_private"]: None}
        assert {r[0] for r in conn.execute("SELECT owner_user_id FROM dramas")} == {None}
        assert conn.execute("SELECT is_private FROM dramas WHERE id = ?",
                            (d["a_private"],)).fetchone()[0] == 1
        # Every drama table: A's rows, each drama's intact.
        for t in drama_tables:
            if lub.USER_BACKUP_TABLES[t][0] not in ("drama", "profile_drama"):
                continue
            got = {r[0] for r in conn.execute(f'SELECT drama_id FROM "{t}"')}
            assert got == mine, t
        assert [tuple(r) for r in conn.execute(
            "SELECT drama_id, series_character_id FROM voice_suggestion_dismissals")] == \
            [(d["a_in_sa"], conn.execute("SELECT id FROM series_characters").fetchone()[0])]
        # Links to B's series' characters are cleared, A's series' kept.
        links = dict(conn.execute("SELECT drama_id, series_character_id FROM characters"))
        assert links[d["a_in_sb"]] is None and links[d["a_in_sa"]] is not None
        a_pages = {r[0] for r in conn.execute("SELECT id FROM pages")}
        assert {r[0] for r in conn.execute("SELECT page_id FROM bubbles")} == a_pages
        for t in ("glossary_terms", "series_characters", "translation_memory",
                  "glossary_dismissals"):
            assert {r[0] for r in conn.execute(f"SELECT series_id FROM {t}")} == {sa}, t
        assert [tuple(r) for r in conn.execute("SELECT user_id FROM translate_history")] == \
            [(None,)]
        assert [r[0] for r in conn.execute("SELECT scope FROM style_profile")] == [f"series:{sa}"]
        assert [r[0] for r in conn.execute("SELECT name FROM profiles")] == ["Me"]
        for t in ("known_titles", "presets"):
            assert conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 1, t
        # No auth data: the fresh install's own (none) plus the restore's audit line.
        for t in ("users", "user_permissions", "auth_sessions"):
            assert conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0, t
        assert [r[0] for r in conn.execute("SELECT action FROM audit_log")] == ["library.restore"]
        for t, (rule, _why) in lub.USER_BACKUP_TABLES.items():
            if rule == "empty" and t not in ("audit_log", "job_records", "app_settings"):
                assert conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] == 0, t
        # Only what the restored library's first open writes: the version stamp and the
        # data-migration markers (the line rescoring's included), no carried-over setting.
        assert sorted(r[0] for r in conn.execute("SELECT key FROM app_settings")) == \
            [db.APP_VERSION_SETTING, "backfills.per_line_confidence", db.CHANGED_BY_SETTING,
             db.SCHEMA_SETTING, "migrations.hardsub_interval_half_second", "migrations.members_library_create",
             "migrations.members_live_delayed_player",
             "migrations.min_silence_unset", "migrations.reading_speed_glossary_flags_cleared",
             "migrations.separate_vocals_unset"]
    finally:
        conn.close()
    _assert_clean_db_file(db.DB_PATH)

    # A's media intact; nothing else came along.
    files = set()
    for root, dirs, names in os.walk(db.LIBRARY_DIR):
        for n in names:
            full = os.path.join(root, n)
            rel = os.path.relpath(full, db.LIBRARY_DIR).replace(os.sep, "/")
            if rel.startswith("library.db") or rel.startswith("backups/"):
                continue
            files.add(rel)
            with open(full, "rb") as f:
                leaked = OTHER.encode() in f.read().lower()
            assert not leaked, rel
    assert files == allowed - {"library.db"}
    for did in mine:
        with open(os.path.join(db.DRAMAS_DIR, str(did), "audio.wav"), "rb") as f:
            assert f.read() == MINE.encode() + b" audio"


def test_the_filter_keeps_and_drops_exactly_by_rule(isolated_db, tmp_path):
    """What _user_backup_filter leaves in a copy of the library, rule by rule, before any
    restore touches it."""
    a, _b, sa, _sb, d, mine, drama_tables = _build_library()
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("ANALYZE")
    stats = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE 'sqlite_stat%'")]
    path = str(tmp_path / "copy.db")
    out = sqlite3.connect(path)
    conn.backup(out)
    out.close()
    conn.close()
    assert stats, "ANALYZE should have made statistics tables to drop"

    assert lub._user_backup_filter(path, a) == sorted(mine)

    conn = sqlite3.connect(path)
    try:
        tables = set(_tables(conn))
        # Dropped: unclassified tables, old migration copies, planner statistics.
        assert "zz_unclassified" not in tables
        assert not [t for t in tables if t.startswith("_backup_step2_")]
        assert not [t for t in tables if t.startswith("sqlite_stat")]
        _assert_no_other_rows(conn)
        for t, (rule, _why) in lub.USER_BACKUP_TABLES.items():
            if t not in tables:
                continue
            count = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            if rule == "empty":
                assert count == 0, t
            elif rule == "keep":
                assert count == 1, t
            elif rule in ("drama", "drama_spend", "profile_drama", "user_drama") and t in drama_tables:
                assert {r[0] for r in conn.execute(f'SELECT drama_id FROM "{t}"')} == mine, t
        # A's own marks travel as the target PC's; B's marks on A's titles stayed behind.
        assert [tuple(r) for r in conn.execute("SELECT user_id, COUNT(*) FROM chapter_marks GROUP BY 1")] == \
            [(0, len(mine))]
        # Who spent it is an id from this install, so it does not travel.
        assert {r[0] for r in conn.execute("SELECT user_id FROM usage_log")} == {None}
        assert sorted(r[0] for r in conn.execute("SELECT id FROM dramas")) == sorted(mine)
        assert {r[0] for r in conn.execute("SELECT owner_user_id FROM dramas")} == {None}
        assert [tuple(r) for r in conn.execute("SELECT id, owner_user_id FROM series")] == [(sa, None)]
        assert dict(conn.execute("SELECT id, series_id FROM dramas").fetchall()) == {
            d["a_in_sa"]: sa, d["a_in_sb"]: None, d["a_private"]: None}
        assert [tuple(r) for r in conn.execute("SELECT user_id FROM translate_history")] == [(None,)]
        assert [r[0] for r in conn.execute("SELECT scope FROM style_profile")] == [f"series:{sa}"]
        assert conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] == 1
        a_pages = {r[0] for r in conn.execute("SELECT id FROM pages")}
        assert {r[0] for r in conn.execute("SELECT page_id FROM bubbles")} == a_pages
        links = dict(conn.execute("SELECT drama_id, series_character_id FROM characters"))
        assert links[d["a_in_sb"]] is None and links[d["a_in_sa"]] is not None
        for name, seq in conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall():
            assert seq == conn.execute(f'SELECT MAX(rowid) FROM "{name}"').fetchone()[0], name
    finally:
        conn.close()


def test_pc_owner_backup_keeps_only_unowned_items(isolated_db):
    uid = auth_service.add_user("someone@example.com")["id"]
    pc = db.create_drama(title_en="PC drama")
    theirs = db.create_drama(title_en="Their drama", owner_user_id=uid)
    _write(f"dramas/{pc}/a.wav", b"pc")
    _write(f"dramas/{theirs}/a.wav", b"theirs")
    st = wait_for_job(lub.start_user_backup(None)["job_id"], timeout=20)
    assert st["status"] == "done", st.get("error")
    with open(las.admin_artifact_path("user_backup")["path"], "rb") as f:
        data = f.read()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert set(zf.namelist()) == {"library.db", f"dramas/{pc}/a.wav"}
        raw = zf.read("library.db")
    assert b"PC drama" in raw and b"Their drama" not in raw and b"someone@" not in raw
    assert db.get_drama(theirs) is not None


def test_user_backup_refused_during_maintenance(isolated_db):
    assert job_launch.enter_maintenance()
    try:
        with pytest.raises(las.ConflictError):
            lub.start_user_backup(None)
    finally:
        job_launch.exit_maintenance()
    assert background_jobs.list_all_jobs() == {}


def _user_backup_names():
    folder = os.path.join(db.LIBRARY_DIR, "backups", "user_backups")
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


def test_cancel_leaves_no_artifact(isolated_db, monkeypatch):
    did = db.create_drama(title_en="PC drama")
    _write(f"dramas/{did}/a.wav", b"pc")
    monkeypatch.setattr(background_jobs, "is_cancel_requested",
                        lambda job_id: job_id == las.USER_BACKUP_JOB_ID)
    lub.start_user_backup(None)
    end = time.time() + 20
    while background_jobs.get_status(las.USER_BACKUP_JOB_ID)["status"] in ("queued", "running"):
        assert time.time() < end, "job did not finish"
        time.sleep(0.05)
    assert background_jobs.get_status(las.USER_BACKUP_JOB_ID)["status"] == "cancelled"
    assert _user_backup_names() == []                # no artifact, no partial file
    assert las.latest_admin_artifact("user_backup") is None


def test_only_the_newest_user_backup_is_kept(isolated_db):
    db.create_drama(title_en="PC drama")
    old = "baihe_my_items_backup_20200101_000000_pc.zip"
    unrelated = ("notes.zip", "baihe_my_items_backup_x_pc.zip", "baihe_library_backup_20200101_000000.zip")
    for name in (old,) + unrelated:
        _write(f"backups/user_backups/{name}", b"x")
    st = wait_for_job(lub.start_user_backup(None)["job_id"], timeout=20)
    assert st["status"] == "done", st.get("error")
    new = st["result"]["name"]
    assert new != old
    assert _user_backup_names() == sorted((new,) + unrelated)
    assert las.latest_admin_artifact("user_backup")["name"] == new


def test_one_bad_file_is_left_out_and_named(isolated_db, monkeypatch):
    complete = "baihe_my_items_backup_20200101_000000.zip"
    _write(f"backups/user_backups/{complete}", b"x")
    did = db.create_drama(title_en="Mine")
    for name in ("locked.wav", "old.wav"):
        with open(os.path.join(db.drama_dir(did), name), "wb") as fh:
            fh.write(b"x")
    os.utime(os.path.join(db.drama_dir(did), "old.wav"), (0, 0))   # a zip can't hold 1970
    real = builtins.open

    def refuse(file, *a, **k):
        if str(file).endswith("locked.wav"):
            raise PermissionError(13, "in use")
        return real(file, *a, **k)
    monkeypatch.setattr(builtins, "open", refuse)
    st = wait_for_job(lub.start_user_backup()["job_id"], timeout=20)
    assert st["status"] == "done", st.get("error")
    assert "locked.wav (Mine)" in st["result"]["note"] and "old.wav" not in st["result"]["note"]
    assert complete in _user_backup_names()         # it may be the only one with the locked file
    with zipfile.ZipFile(las.admin_artifact_path("user_backup")["path"]) as zf:
        assert set(zf.namelist()) == {"library.db", f"dramas/{did}/old.wav"}
