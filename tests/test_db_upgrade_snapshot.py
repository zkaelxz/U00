"""Tests for the library copy taken before an upgrade, and for putting it back at the server's start."""

import contextlib
import json
import os
import shutil
import sqlite3

import pytest

import api.__main__ as entry
import db
import portable
from db import upgrade_snapshot as snap

OLD, NEW = "2.0.0", "2.1.0"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from services import confidence_backfill_service, notification_service
    notification_service.reset_for_tests()
    monkeypatch.setattr(snap, "_taken", None)
    monkeypatch.setattr(snap, "LOCK_SECONDS", 0.1)
    monkeypatch.setattr(snap, "_shared", False)
    # Its thread would outlive the "process" each _start stands for.
    monkeypatch.setattr(confidence_backfill_service, "start_in_background", lambda: None)


@pytest.fixture
def library(isolated_db, monkeypatch):
    """A library last opened by OLD, with one title and a sources.db."""
    from sources import store
    monkeypatch.setattr(db, "_running_app_version", lambda: OLD)
    db.create_drama(title_en="Kept")
    with contextlib.closing(store.connect()) as conn:
        conn.execute("CREATE TABLE marker (x)")
        conn.execute("INSERT INTO marker VALUES ('old')")
        conn.commit()
    db.init_db()
    shutil.rmtree(snap.folder(), ignore_errors=True)
    return isolated_db


def _start(monkeypatch, version):
    """A new process of `version` opening the library as the server does."""
    _start_as(monkeypatch, lambda: version)


def _fail_migration(monkeypatch, error=None):
    """The upgrade changes both files, stamps the new version, then fails."""
    def broken():
        with contextlib.closing(db.get_conn()) as conn:
            conn.execute("DELETE FROM dramas")
            conn.execute("CREATE TABLE from_the_new_version (x)")
            conn.commit()
        with contextlib.closing(sqlite3.connect(os.path.join(db.LIBRARY_DIR, "sources.db"))) as conn:
            conn.execute("UPDATE marker SET x = 'new'")
            conn.commit()
        raise error or RuntimeError("migration broke")
    monkeypatch.setattr(db, "_create_account_reading_indexes", broken)


def _listed():
    return sorted(os.listdir(snap.folder())) if os.path.isdir(snap.folder()) else []


def _copies():
    return [n for n in _listed() if "-replaced-" not in n]


def _replaced():
    return [n for n in _listed() if "-replaced-" in n]


def _info(name):
    with open(os.path.join(snap.folder(), name, "info.json"), encoding="utf-8") as f:
        return json.load(f)


def _read(path, sql):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql).fetchall()


def _titles():
    return [r[0] for r in _read(db.DB_PATH, "SELECT title_en FROM dramas ORDER BY id")]


def _sources_marker():
    return _read(os.path.join(db.LIBRARY_DIR, "sources.db"), "SELECT x FROM marker")[0][0]


def _stored():
    return json.loads(_read(db.DB_PATH, "SELECT value FROM app_settings WHERE key = "
                            f"'{db.APP_VERSION_SETTING}'")[0][0])


def test_an_upgrade_takes_one_copy_of_both_files(library, monkeypatch):
    _start(monkeypatch, NEW)
    [name] = _copies()
    assert name.endswith(f"-from-{OLD}-to-{NEW}")
    copy = os.path.join(snap.folder(), name)
    assert sorted(os.listdir(copy)) == ["info.json", "library.db", "sources.db"]
    info = _info(name)
    assert (info["from"], info["to"], info["confirmed"]) == (OLD, NEW, False) and info["taken_at"]
    assert _read(os.path.join(copy, "library.db"), "SELECT title_en FROM dramas") == [("Kept",)]
    assert _read(os.path.join(copy, "library.db"), "PRAGMA journal_mode") == [("delete",)]
    assert _stored() == NEW


def test_no_copy_on_a_start_of_the_same_version(library, monkeypatch):
    _start(monkeypatch, OLD)
    assert _copies() == []


def test_no_copy_for_a_fresh_library(tmp_path, monkeypatch):
    previous = db.LIBRARY_DIR
    monkeypatch.setattr(db, "_running_app_version", lambda: NEW)
    db.configure_library_dir(str(tmp_path / "library"))
    try:
        db.init_db()
        assert _copies() == []
    finally:
        db.configure_library_dir(previous)


def test_no_copy_when_a_staged_restore_is_migrated(library, monkeypatch, tmp_path):
    staged = str(tmp_path / "staged.db")
    db.snapshot_database(staged)
    with contextlib.closing(sqlite3.connect(staged)) as conn:
        conn.execute("UPDATE app_settings SET value = '\"1.0.0\"' WHERE key = ?", (db.APP_VERSION_SETTING,))
        conn.commit()
    db.migrate_database_file(staged)
    assert _copies() == []


@pytest.mark.parametrize("source, copies", [("2.1.0-dev", 1), ("2.0.0-dev", 0), ("1.9.0-dev", 0)])
def test_a_checkout_copies_when_its_version_or_its_table_code_changed(library, monkeypatch, source, copies):
    monkeypatch.setattr(portable, "SOURCE_VERSION", source)
    _start(monkeypatch, None)
    assert len(_copies()) == copies
    monkeypatch.setattr(db, "_table_code_digest", lambda: "pulled")
    _start(monkeypatch, None)
    assert len(_copies()) == copies + 1
    _start(monkeypatch, None)
    assert len(_copies()) == copies + 1


def test_a_checkouts_failed_pull_puts_the_library_back(library, monkeypatch):
    _start(monkeypatch, None)
    monkeypatch.setattr(db, "_table_code_digest", lambda: "pulled")
    with monkeypatch.context() as broken:
        _fail_migration(broken)
        with pytest.raises(SystemExit) as refused:
            _start(broken, None)
    assert "go back to the code you had before" in str(refused.value)
    assert _titles() == ["Kept"]


def test_a_library_from_before_versions_were_recorded_is_copied(library, monkeypatch):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM app_settings WHERE key IN (?, ?)", (db.APP_VERSION_SETTING, db.CHANGED_BY_SETTING))
        conn.commit()
    _start(monkeypatch, NEW)
    [name] = _copies()
    assert "-from-unknown-to-" in name and _info(name)["from"] is None


def test_the_newest_three_are_kept_after_a_finished_upgrade(library, monkeypatch):
    for version in ("2.1.0", "2.2.0", "2.3.0", "2.4.0"):
        _start(monkeypatch, version)
    assert [_info(n)["to"] for n in _copies()] == ["2.2.0", "2.3.0", "2.4.0"]


def test_a_failed_upgrade_prunes_nothing(library, monkeypatch):
    for version in ("2.1.0", "2.2.0", "2.3.0"):
        _start(monkeypatch, version)
    _fail_migration(monkeypatch)
    with pytest.raises(SystemExit):
        _start(monkeypatch, "2.4.0")
    assert len(_copies()) == 4


def test_an_upgrade_that_keeps_failing_does_not_pile_up_copies(library, monkeypatch):
    _fail_migration(monkeypatch)
    seen = []
    for _ in range(7):
        with pytest.raises(SystemExit):
            _start(monkeypatch, NEW)
        db.confirm_upgrade()   # the old version was used in between
        seen.append(_copies())
    assert len(seen[-1]) == snap.KEEP + 1 and seen[-1][0] == seen[0][0]
    assert len(_replaced()) == snap.KEEP
    assert _titles() == ["Kept"]


def test_a_full_disk_skips_the_copy_and_still_upgrades(library, monkeypatch, capsys):
    monkeypatch.setattr(snap.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**12, 10**12, snap.SPARE_BYTES))
    _start(monkeypatch, NEW)
    assert _copies() == [] and _stored() == NEW
    assert "NOTE: No copy of the library was made" in capsys.readouterr().err


def _notices():
    """What the bell shows the person at the PC."""
    from services import notification_service
    return [n["text"] for n in notification_service.list_recent()]


def test_the_person_is_told_that_an_update_went_ahead_without_a_copy(library, monkeypatch):
    monkeypatch.setattr(snap.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**12, 10**12, 0))
    _start(monkeypatch, NEW)
    [notice] = _notices()
    assert "No copy of the library was made" in notice and "disk is too full" in notice
    _start(monkeypatch, NEW)
    assert len(_notices()) == 1   # this start changed nothing, so it has nothing to tell


def test_a_copy_that_cannot_be_written_leaves_nothing_behind(library, monkeypatch):
    monkeypatch.setattr(snap, "_write_info", lambda *a: (_ for _ in ()).throw(PermissionError("no")))
    _start(monkeypatch, NEW)
    assert _copies() == [] and _stored() == NEW
    assert "No copy of the library was made" in _notices()[0]


def test_a_damaged_sources_db_does_not_stop_the_upgrade(library, monkeypatch):
    with open(os.path.join(db.LIBRARY_DIR, "sources.db"), "wb") as f:
        f.write(b"not a database" * 100)
    _start(monkeypatch, NEW)
    [name] = _copies()
    assert sorted(os.listdir(os.path.join(snap.folder(), name))) == ["info.json", "library.db"]


PROXY_WITH_SIGNIN = "http://alex:hunter2@proxy.example:8080"
PROXY_ADDRESS = "http://proxy.example:8080"


def _plant_proxy(path, url=PROXY_WITH_SIGNIN):
    """What an older version wrote: the whole proxy URL, sign-in included,
    without secure_delete (SQLite's default, which some builds turn on)."""
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA secure_delete = OFF")
        conn.execute("INSERT INTO settings(key, value) VALUES('http_proxy_url', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(url),))
        conn.commit()


def _proxy_setting(path):
    rows = _read(path, "SELECT value FROM settings WHERE key = 'http_proxy_url'")
    return json.loads(rows[0][0]) if rows else None


def _file_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def _live_sources():
    return os.path.join(db.LIBRARY_DIR, "sources.db")


def test_the_copied_sources_db_keeps_the_proxy_address_without_its_signin(library, monkeypatch):
    """The server moves the sign-in to .env at its start, after the copy is
    taken, so the copy must not keep it; the address stays so that a library
    put back still points at the proxy."""
    _plant_proxy(_live_sources(), "http://alex:first-pw@proxy.example:8080")
    _plant_proxy(_live_sources())   # overwritten without secure_delete: the first stays in a free block
    _start(monkeypatch, NEW)
    [name] = _copies()
    copy = os.path.join(snap.folder(), name, "sources.db")
    assert _proxy_setting(copy) == PROXY_ADDRESS
    assert b"hunter2" not in _file_bytes(copy) and b"first-pw" not in _file_bytes(copy)
    assert _proxy_setting(_live_sources()) == PROXY_WITH_SIGNIN   # the copy alone is cut here


@pytest.mark.parametrize("url", ["http://alex@proxy.example:8080", "http://:hunter2@proxy.example:8080"])
def test_a_half_signin_is_cut_from_the_copy_too(library, monkeypatch, url):
    _plant_proxy(_live_sources(), url)
    _start(monkeypatch, NEW)
    [name] = _copies()
    assert _proxy_setting(os.path.join(snap.folder(), name, "sources.db")) == PROXY_ADDRESS


def test_a_copy_without_a_proxy_is_left_as_it_is(library, monkeypatch):
    _plant_proxy(_live_sources(), PROXY_ADDRESS)
    _start(monkeypatch, NEW)
    [name] = _copies()
    assert _proxy_setting(os.path.join(snap.folder(), name, "sources.db")) == PROXY_ADDRESS
    assert _read(os.path.join(snap.folder(), name, "sources.db"), "PRAGMA journal_mode") == [("delete",)]


def test_a_proxy_cleared_by_the_old_version_leaves_no_trace_in_the_copy(library, monkeypatch):
    """The cleared row held the sign-in, and the old version freed it
    without secure_delete: the copy's pages carry the text until a VACUUM.
    The short new cell lands at the tail of the freed one, so with a short
    host:port it would overwrite the password by luck of the layout."""
    _plant_proxy(_live_sources(), "http://alex:hunter2@proxy.example.internal:8080")
    _plant_proxy(_live_sources(), "")
    _start(monkeypatch, NEW)
    [name] = _copies()
    copy = os.path.join(snap.folder(), name, "sources.db")
    assert _proxy_setting(copy) == "" and b"hunter2" not in _file_bytes(copy)


def test_a_proxy_value_the_url_parser_refuses_is_blanked_in_the_copy(library, monkeypatch):
    _plant_proxy(_live_sources(), "http://alex:hunter2@[::1")
    _start(monkeypatch, NEW)
    [name] = _copies()
    copy = os.path.join(snap.folder(), name, "sources.db")
    assert _proxy_setting(copy) == "" and b"hunter2" not in _file_bytes(copy)
    assert _stored() == NEW


def test_copies_already_kept_lose_the_proxy_signin_at_the_next_snapshot(library, monkeypatch):
    """Copies an older version took hold the whole row; the next snapshot
    gives them, and the copies a step back kept, the same cut."""
    _start(monkeypatch, NEW)
    [older] = _copies()
    kept = os.path.join(snap.folder(), older, "sources.db")
    _plant_proxy(kept)
    replaced = os.path.join(snap.folder(), f"20200101T000000.000Z-replaced-{NEW}")
    os.mkdir(replaced)
    shutil.copy(kept, os.path.join(replaced, "sources.db"))
    _start(monkeypatch, "2.2.0")
    for path in (kept, os.path.join(replaced, "sources.db")):
        assert _proxy_setting(path) == PROXY_ADDRESS
        assert b"hunter2" not in _file_bytes(path)
    assert len(_copies()) == 2 and _replaced() == [os.path.basename(replaced)]


def test_a_kept_copy_that_cannot_be_checked_does_not_stop_the_snapshot(library, monkeypatch):
    _start(monkeypatch, NEW)
    [older] = _copies()
    with open(os.path.join(snap.folder(), older, "sources.db"), "wb") as f:
        f.write(b"not a database" * 100)
    _start(monkeypatch, "2.2.0")
    assert len(_copies()) == 2 and _stored() == "2.2.0"


def test_a_failed_upgrade_puts_back_the_proxy_address_without_its_signin(library, monkeypatch):
    """The sign-in the copy left out is typed again in the form: the old
    version, which reads the row whole, has no .env to join it from."""
    _plant_proxy(_live_sources())
    _fail_migration(monkeypatch)
    with pytest.raises(SystemExit) as err:
        _start(monkeypatch, NEW)
    assert _proxy_setting(_live_sources()) == PROXY_ADDRESS and _sources_marker() == "old"
    [replaced] = _replaced()
    assert _proxy_setting(os.path.join(snap.folder(), replaced, "sources.db")) == PROXY_ADDRESS
    assert "enter the proxy with its sign-in again" in str(err.value) and "hunter2" not in str(err.value)


def test_the_message_says_nothing_of_a_proxy_when_none_was_cut(library, monkeypatch):
    _plant_proxy(_live_sources(), PROXY_ADDRESS)
    _fail_migration(monkeypatch)
    with pytest.raises(SystemExit) as err:
        _start(monkeypatch, NEW)
    assert "proxy" not in str(err.value)


def test_an_unfinished_copy_is_never_used_and_goes_once_stale(library, monkeypatch):
    partial = os.path.join(snap.folder(), f"20990101T000000.000Z-from-{OLD}-to-{NEW}.partial")
    os.makedirs(partial)
    assert snap.copy_for(OLD) is None
    _start(monkeypatch, NEW)
    assert os.path.isdir(partial)   # another process may still be writing it
    os.utime(partial, (0, 0))
    _start(monkeypatch, "2.2.0")
    assert not os.path.exists(partial)


def test_a_failed_upgrade_puts_the_library_back_and_refuses(library, monkeypatch):
    _fail_migration(monkeypatch)
    with pytest.raises(SystemExit) as err:
        _start(monkeypatch, NEW)
    message = str(err.value)
    assert f"Updating the library to Baihe {NEW} failed" in message and f"Go back to Baihe {OLD}" in message
    assert db.LIBRARY_DIR not in message
    assert _titles() == ["Kept"] and _sources_marker() == "old" and _stored() == OLD
    assert _read(db.DB_PATH, "PRAGMA integrity_check") == [("ok",)]
    assert not _read(db.DB_PATH, "SELECT 1 FROM sqlite_master WHERE name = 'from_the_new_version'")


def test_the_old_version_opens_the_library_a_failed_upgrade_put_back(library, monkeypatch):
    with monkeypatch.context() as m:
        _fail_migration(m)
        with pytest.raises(SystemExit):
            _start(m, NEW)
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept"]


def test_when_putting_it_back_fails_the_first_error_is_raised_and_the_copy_stays(library, monkeypatch):
    _fail_migration(monkeypatch)
    real = snap._copy

    def fail_into_the_library(source, dest, live=False):
        if dest == db.DB_PATH:
            raise sqlite3.OperationalError("disk I/O error")
        real(source, dest, live)
    monkeypatch.setattr(snap, "_copy", fail_into_the_library)
    with pytest.raises(RuntimeError, match="migration broke"):
        _start(monkeypatch, NEW)
    assert len(_copies()) == 1


def test_a_failure_on_a_start_that_ran_no_upgrade_restores_nothing(library, monkeypatch):
    _start(monkeypatch, NEW)
    _fail_migration(monkeypatch)
    with pytest.raises(RuntimeError):
        _start(monkeypatch, NEW)
    assert _titles() == []


def test_a_damaged_library_is_reported_as_damaged_and_not_replaced(library, monkeypatch):
    _fail_migration(monkeypatch, sqlite3.DatabaseError("malformed"))
    monkeypatch.setattr("lib.sqlite_check.damaged", lambda *a: True)
    with pytest.raises(SystemExit) as err:
        _start(monkeypatch, NEW)
    assert db.DAMAGED_LIBRARY_MESSAGE in str(err.value) and _titles() == []


def test_a_failure_outside_the_servers_start_restores_nothing(library, monkeypatch):
    _fail_migration(monkeypatch)
    monkeypatch.setattr(db, "_running_app_version", lambda: NEW)
    monkeypatch.setattr(db, "_db_ready", False)
    with pytest.raises(RuntimeError):
        db.get_conn()
    assert _titles() == [] and len(_copies()) == 1


def test_a_restore_gives_up_on_a_locked_library(library, monkeypatch):
    _start(monkeypatch, NEW)
    monkeypatch.setattr(snap, "BUSY_SECONDS", 0.2)
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            snap.restore_latest(OLD)
    assert _stored() == NEW


def test_the_old_version_steps_back_when_the_new_one_never_came_up(library, monkeypatch, capsys):
    _start(monkeypatch, NEW)
    db.create_drama(title_en="From the version that never answered")
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept"] and _stored() == OLD
    assert "never started" in capsys.readouterr().out


def _first_answer(path="/api/health"):
    from fastapi.testclient import TestClient
    from api.api_config import ApiSettings
    from api.server import create_app
    with TestClient(create_app(ApiSettings()), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 50000)) as client:
        [name] = _copies()
        assert _info(name)["confirmed"] is False
        assert client.get(path).status_code < 500
    return _info(name)["confirmed"]


@pytest.mark.parametrize("path", ["/api/health", "/api/meta"])
def test_a_version_that_answered_is_never_stepped_back_from(library, monkeypatch, path):
    _start(monkeypatch, NEW)
    assert _first_answer(path) is True
    db.create_drama(title_en="Later work")
    with pytest.raises(SystemExit) as err:
        _start(monkeypatch, OLD)
    [name] = _copies()
    assert name in str(err.value) and _info(name)["taken_at"][:10] in str(err.value)
    assert _titles() == ["Kept", "Later work"] and _stored() == NEW


def test_background_work_counts_as_use_before_anything_is_asked_of_the_server(library, monkeypatch):
    """A server nobody has opened still fetches followed series and takes the
    browser extension's saves, which a step back would take out again."""
    from fastapi.testclient import TestClient
    from api import background
    from api.api_config import ApiSettings
    from api.server import create_app
    _start(monkeypatch, NEW)
    [name] = _copies()
    marked = []

    def fetch(_features_off=frozenset()):
        marked.append(_info(name)["confirmed"])
        db.create_drama(title_en="Fetched by itself")
    monkeypatch.setattr(background, "start_background_services", fetch)
    with TestClient(create_app(ApiSettings(background_services=True))):
        pass
    assert marked == [True]
    with pytest.raises(SystemExit):
        _start(monkeypatch, OLD)
    assert _titles() == ["Kept", "Fetched by itself"]


def test_a_version_that_answers_on_its_second_start_counts_too(library, monkeypatch):
    _start(monkeypatch, NEW)
    _start(monkeypatch, NEW)
    assert _first_answer() is True


def test_an_upgrade_run_by_a_tool_counts_as_used(library, monkeypatch):
    monkeypatch.setattr(db, "_running_app_version", lambda: NEW)
    monkeypatch.setattr(db, "_db_ready", False)
    db.get_conn().close()
    [name] = _copies()
    assert _info(name)["confirmed"] is True


def test_a_copy_put_back_once_is_not_used_again_after_later_work(library, monkeypatch):
    _start(monkeypatch, NEW)
    _start(monkeypatch, OLD)
    assert _first_answer() is True
    db.create_drama(title_en="Later work")
    monkeypatch.setattr(db, "take_upgrade_snapshot", lambda *a: False)   # no room this time
    _start(monkeypatch, NEW)
    with pytest.raises(SystemExit):
        _start(monkeypatch, OLD)
    assert _titles() == ["Kept", "Later work"]


@pytest.mark.parametrize("change", [{"from": "1.0.0"}, {"to": "3.0.0"}, {"confirmed": None}])
def test_a_copy_that_does_not_match_is_not_put_back(library, monkeypatch, change):
    _start(monkeypatch, NEW)
    [name] = _copies()
    snap._write_info(os.path.join(snap.folder(), name), _info(name) | change)
    with pytest.raises(SystemExit) as err:
        _start(monkeypatch, OLD)
    assert name in str(err.value) and _stored() == NEW


@pytest.mark.parametrize("damage", ["missing", "damaged"])
def test_an_unusable_copy_never_replaces_the_library(library, monkeypatch, damage):
    _start(monkeypatch, NEW)
    copy = os.path.join(snap.folder(), _copies()[0], "library.db")
    if damage == "missing":
        os.remove(copy)
    else:
        with open(copy, "wb") as f:
            f.write(b"not a database" * 100)
    with pytest.raises(SystemExit):
        _start(monkeypatch, OLD)
    assert _titles() == ["Kept"] and _stored() == NEW and _sources_marker() == "old"


def test_a_full_backup_leaves_the_copies_out(library, monkeypatch):
    from services import library_backup_service as lbs
    _start(monkeypatch, NEW)
    names = [arc for _, arc, _ in lbs._backup_files(db.LIBRARY_DIR, set(), lbs._backup_excluded_top_level())]
    assert "library.db" in names and not [n for n in names if "pre-upgrade" in n]


# --- An app-only update: during its trial start the install still names the old version ---

@pytest.fixture
def install(library, monkeypatch, tmp_path):
    """An installed OLD with NEW unpacked beside it, read by the real version lookup."""
    root = tmp_path / "install"
    for name in ("app", f"app-{NEW}"):
        (root / name).mkdir(parents=True)
        (root / name / "INSTALLED").write_text("x")
    (root / f"app-{NEW}" / "app-manifest.json").write_text(json.dumps({"product": "Baihe Studio", "version": NEW}))
    (root / "manifest.json").write_text(json.dumps({"product": "Baihe Studio", "app_version": OLD}))
    monkeypatch.setattr(portable, "APP_DIR", str(root / "app"))
    monkeypatch.setattr(portable, "_INSTALLED_MARKER_PATH", str(root / "app" / "INSTALLED"))
    return root


def _start_installed(monkeypatch):
    _start_as(monkeypatch, portable.installed_app_version)


def _start_as(monkeypatch, version):
    db.close_idle_connections()
    monkeypatch.setattr(db, "_running_app_version", version)
    monkeypatch.setattr(db, "_db_ready", False)
    monkeypatch.setattr(snap, "_taken", None)
    entry._open_library(db)


def test_an_app_only_updates_failed_trial_puts_the_library_back(install, monkeypatch):
    from installer import app_swap
    app_swap.switch_in(install, OLD, NEW)
    assert portable.installed_app_version() == OLD and portable.app_update_version() == NEW
    _fail_migration(monkeypatch)
    with pytest.raises(SystemExit) as err:
        _start_installed(monkeypatch)
    assert f"Baihe {NEW} failed" in str(err.value) and f"Go back to Baihe {OLD}" in str(err.value)
    assert _titles() == ["Kept"] and _sources_marker() == "old"


def test_a_trial_that_never_answered_is_undone_by_the_old_version(install, monkeypatch):
    from installer import app_swap
    app_swap.switch_in(install, OLD, NEW)
    _start_installed(monkeypatch)
    db.create_drama(title_en="From the trial")
    assert _stored() == OLD   # so a release without this feature can still open it
    shutil.move(install / "app", install / f"app-{NEW}")
    shutil.move(install / f"app-{OLD}", install / "app")
    _start_installed(monkeypatch)
    assert _titles() == ["Kept"]
    assert len(_replaced()) == 1
    _start_installed(monkeypatch)
    assert len(_replaced()) == 1   # put back once, not on every start


def test_an_app_only_update_that_worked_is_copied_once_from_before_it(install, monkeypatch):
    from installer import app_swap
    app_swap.switch_in(install, OLD, NEW)
    _start_installed(monkeypatch)
    assert _first_answer() is True
    app_swap.set_installed_version(install, NEW, OLD)
    db.create_drama(title_en="Later work")
    _start_installed(monkeypatch)
    [name] = _copies()
    assert _read(os.path.join(snap.folder(), name, "library.db"), "SELECT title_en FROM dramas") == [("Kept",)]
    assert _titles() == ["Kept", "Later work"] and _stored() == NEW


# --- Another process with the library open ---

def test_a_library_another_process_has_open_is_never_put_back(library, monkeypatch):
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as other:
        other.execute("SELECT COUNT(*) FROM dramas").fetchall()
        _start(monkeypatch, NEW)
        other.execute("INSERT INTO dramas (title_en, created_at) VALUES ('Work in the old server', '2026')")
        other.commit()
    with pytest.raises(SystemExit):
        _start(monkeypatch, OLD)
    assert _titles() == ["Kept", "Work in the old server"]


def test_a_library_opened_after_the_copy_is_not_replaced_while_open(library, monkeypatch):
    _start(monkeypatch, NEW)
    db.close_idle_connections()
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as other:
        other.execute("SELECT COUNT(*) FROM dramas").fetchall()
        with pytest.raises(sqlite3.OperationalError):
            snap.restore_latest(OLD)
    assert _stored() == NEW


def test_a_migration_stopped_by_a_lock_does_not_replace_the_library(library, monkeypatch):
    _fail_migration(monkeypatch, sqlite3.OperationalError("database is locked"))
    with pytest.raises(sqlite3.OperationalError):
        _start(monkeypatch, NEW)
    assert _titles() == []


def test_a_failed_upgrade_leaves_a_library_another_process_has_used(library, monkeypatch):
    def broken():
        db.confirm_upgrade()
        db.create_drama(title_en="Another process")
        raise RuntimeError("migration broke")
    monkeypatch.setattr(db, "_create_account_reading_indexes", broken)
    with pytest.raises(RuntimeError):
        _start(monkeypatch, NEW)
    assert _titles() == ["Kept", "Another process"]


def test_a_copy_that_cannot_be_read_yet_is_not_taken_for_marked(library, monkeypatch):
    _start(monkeypatch, NEW)
    real, failures = snap._read_info, [PermissionError("in use")]

    def busy_once(name):
        if failures:
            raise failures.pop()
        return real(name)
    monkeypatch.setattr(snap, "_read_info", busy_once)
    assert db.confirm_upgrade() is False
    assert _first_answer() is True


def test_what_a_step_back_replaces_is_kept(library, monkeypatch):
    _start(monkeypatch, NEW)
    db.create_drama(title_en="Used after all")
    _start(monkeypatch, OLD)
    [name] = _replaced()
    assert _read(os.path.join(snap.folder(), name, "library.db"),
                 "SELECT title_en FROM dramas ORDER BY id") == [("Kept",), ("Used after all",)]


def test_the_step_back_says_where_the_library_it_replaced_is(library, monkeypatch, capsys):
    _start(monkeypatch, NEW)
    db.create_drama(title_en="Used after all")
    _start(monkeypatch, OLD)
    [name] = _replaced()
    [notice] = _notices()
    for told in (capsys.readouterr().out, notice):
        assert name in told and f"Baihe {NEW}" in told and db.LIBRARY_DIR not in told


def test_nothing_is_replaced_when_the_replaced_library_cannot_be_kept(library, monkeypatch):
    _start(monkeypatch, NEW)
    monkeypatch.setattr(snap, "_finish_partial", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(SystemExit):
        _start(monkeypatch, OLD)
    assert _stored() == NEW and _replaced() == []


def test_this_starts_own_copy_is_kept_when_the_clock_was_once_ahead(library, monkeypatch):
    for version in ("2.1.0", "2.2.0", "2.3.0"):
        _start(monkeypatch, version)
    for name in _copies():
        os.rename(os.path.join(snap.folder(), name), os.path.join(snap.folder(), "2099" + name[4:]))
    _start(monkeypatch, "2.4.0")
    assert "2.4.0" in [_info(n)["to"] for n in _copies()] and len(_copies()) == snap.KEEP


def test_a_start_killed_in_the_middle_of_its_changes_is_undone(library, monkeypatch):
    class Killed(BaseException):
        pass

    def killed(conn):
        conn.execute("DELETE FROM dramas")
        conn.commit()
        raise Killed
    with monkeypatch.context() as m:
        m.setattr(db, "_create_auth_tables", killed)
        with pytest.raises(Killed):
            _start(m, NEW)
    assert _titles() == [] and _stored() == OLD
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept"]


_OLD_PROCESS = """
import sys
import db
db._running_app_version = lambda: "2.0.0"
db.configure_library_dir(sys.argv[1])
db.create_drama(title_en="Before")
print("ready", flush=True)
sys.stdin.readline()
db.create_drama(title_en="Later work")
"""


def test_an_idle_old_process_is_noticed_and_its_later_work_stays(library, monkeypatch):
    import subprocess
    import sys
    db.close_idle_connections()
    env = os.environ | {"PYTHONPATH": os.path.dirname(os.path.abspath(db.__path__[0]))}
    old = subprocess.Popen([sys.executable, "-c", _OLD_PROCESS, db.LIBRARY_DIR], env=env, text=True,
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert old.stdout.readline().strip() == "ready"
        _start(monkeypatch, NEW)
        db.close_idle_connections()
        old.communicate("go on\n", timeout=60)
    finally:
        old.kill()
        old.wait(timeout=10)
    with pytest.raises(SystemExit):
        _start(monkeypatch, OLD)
    assert _titles() == ["Kept", "Before", "Later work"]


def test_a_tools_failed_upgrade_is_never_undone_by_a_later_start(library, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(db, "_running_app_version", lambda: NEW)
        m.setattr(db, "_db_ready", False)
        m.setattr(db, "_create_auth_tables", lambda conn: (_ for _ in ()).throw(RuntimeError("broke")))
        with pytest.raises(RuntimeError):
            db.get_conn()
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as other:
        other.execute("INSERT INTO dramas (title_en, created_at) VALUES ('Meanwhile', '2026')")
        other.commit()
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept", "Meanwhile"]


def test_work_saved_before_a_lock_stopped_the_upgrade_stays_on_the_next_start(library, monkeypatch):
    with monkeypatch.context() as m:
        _fail_migration(m, sqlite3.OperationalError("database is locked"))
        with pytest.raises(sqlite3.OperationalError):
            _start(m, NEW)
    db.close_this_threads_connections()
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as other:
        other.execute("INSERT INTO dramas (title_en, created_at) VALUES ('Meanwhile', '2026')")
        other.commit()
    with pytest.raises(SystemExit):
        _start(monkeypatch, OLD)
    assert _titles() == ["Meanwhile"]


def _run_a_release_without_the_record(title):
    """What such a release does to the library: rewrite the stamp, then save work."""
    db.close_idle_connections()
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as conn:
        conn.execute("UPDATE app_settings SET value = ? WHERE key = ?", (json.dumps(OLD), db.APP_VERSION_SETTING))
        conn.execute("INSERT INTO dramas (title_en, created_at) VALUES (?, '2026')", (title,))
        conn.commit()


def _trial(monkeypatch, version):
    with monkeypatch.context() as m:
        m.setattr(portable, "app_update_version", lambda: version)
        _start(m, OLD)


# --- A step back that can't be done now ---

def _failed_trial(monkeypatch):
    """A new version's trial start that changed both files, then never answered."""
    _trial(monkeypatch, NEW)
    db.create_drama(title_en="From the trial")
    db.close_idle_connections()
    with contextlib.closing(sqlite3.connect(_live_sources())) as conn:
        conn.execute("UPDATE marker SET x = 'new'")
        conn.commit()


def _refused(monkeypatch):
    """The sentence the old version's start refuses with."""
    with pytest.raises(SystemExit) as err:
        _start(monkeypatch, OLD)
    assert db.LIBRARY_DIR not in str(err.value)
    return str(err.value)


def _assert_stepped_back(monkeypatch):
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept"] and _sources_marker() == "old"


@pytest.mark.parametrize("held", snap.FILES)
def test_a_file_open_in_another_program_stops_the_whole_step_back(library, monkeypatch, held):
    """One file put back and the other not would be a library neither version
    made, and starting on it would mark the copy as used: never tried again."""
    _failed_trial(monkeypatch)
    [name] = _copies()
    with contextlib.closing(sqlite3.connect(os.path.join(db.LIBRARY_DIR, held))) as viewer:
        viewer.execute("SELECT COUNT(*) FROM sqlite_master").fetchall()
        assert "open in another program" in _refused(monkeypatch)
    assert _titles() == ["Kept", "From the trial"] and _sources_marker() == "new"
    assert _info(name)["confirmed"] is False
    _assert_stepped_back(monkeypatch)


def test_a_step_back_cut_short_between_the_two_files_is_finished_by_the_next_start(library, monkeypatch):
    _failed_trial(monkeypatch)
    real = snap._copy

    def fail_into_the_library(source, dest, live=None):
        if dest == db.DB_PATH:
            raise sqlite3.OperationalError("database or disk is full")
        real(source, dest, live)
    with monkeypatch.context() as m:
        m.setattr(snap, "_copy", fail_into_the_library)
        assert "disk is full" in _refused(m)
    assert _titles() == ["Kept", "From the trial"]
    _assert_stepped_back(monkeypatch)


@pytest.mark.parametrize("error, told", [
    (OSError(28, "No space left on device"), "disk is full"),
    (OSError(5, "Input/output error"), "by hand"),
])
def test_a_replaced_library_that_cannot_be_kept_is_a_refusal_not_a_start(library, monkeypatch, error, told):
    _failed_trial(monkeypatch)
    [name] = _copies()
    error.filename = os.path.join(snap.folder(), name)
    with monkeypatch.context() as m:
        m.setattr(snap, "_finish_partial", lambda *a: (_ for _ in ()).throw(error))
        refusal = _refused(m)
    assert told in refusal and (told != "by hand" or name in refusal)
    assert _titles() == ["Kept", "From the trial"] and _sources_marker() == "new" and _replaced() == []
    _assert_stepped_back(monkeypatch)


@pytest.mark.parametrize("fault", ["damaged", "unreadable"])
def test_a_copy_that_is_no_use_never_locks_the_old_version_out(library, monkeypatch, fault):
    """No later start could put it back either, and an app-only update's old
    version can open the library as it is."""
    _failed_trial(monkeypatch)
    path = os.path.join(snap.folder(), _copies()[0], "library.db")
    if fault == "damaged":
        with open(path, "wb") as f:
            f.write(b"not a database" * 100)
    else:
        real = snap._changed_by
        monkeypatch.setattr(snap, "_changed_by", lambda p: real(p) if p != path else (_ for _ in ()).throw(
            sqlite3.OperationalError("disk I/O error")))
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept", "From the trial"] and _sources_marker() == "new"


def test_a_damaged_live_sources_db_does_not_stop_the_library_going_back(library, monkeypatch):
    _failed_trial(monkeypatch)
    with open(_live_sources(), "wb") as f:
        f.write(b"not a database" * 100)
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept"]


# --- A clock that was wrong when a copy was taken ---

def _taken_as_if_in(year, name):
    os.rename(os.path.join(snap.folder(), name), os.path.join(snap.folder(), year + name[4:]))


def test_a_copy_taken_while_the_clock_was_behind_is_still_found(library, monkeypatch):
    _start(monkeypatch, NEW)
    assert _first_answer() is True
    [earlier] = _copies()
    db.create_drama(title_en="Work in between")
    _start(monkeypatch, "2.2.0")
    [taken] = [n for n in _copies() if n != earlier]
    _taken_as_if_in("2001", taken)
    _start(monkeypatch, NEW)
    assert _titles() == ["Kept", "Work in between"] and _stored() == NEW


def test_a_copy_from_before_the_latest_work_is_not_put_back_when_the_clock_was_ahead(library, monkeypatch):
    """An older release never marks the copies it finds, so two of the same
    upgrade can both look unused; the names say the older one is newer."""
    _trial(monkeypatch, NEW)
    _taken_as_if_in("2099", _copies()[0])
    _run_a_release_without_the_record("Work in between")
    _trial(monkeypatch, NEW)
    _start(monkeypatch, OLD)
    assert _titles() == ["Kept", "Work in between"]


def test_a_second_trial_after_an_older_release_ran_gets_its_own_copy(library, monkeypatch):
    _trial(monkeypatch, NEW)
    _trial(monkeypatch, NEW)
    assert len(_copies()) == 1
    _run_a_release_without_the_record("Work in between")
    _trial(monkeypatch, NEW)
    newest = _copies()[-1]
    assert len(_copies()) == 2 and _info(newest)["from"] == OLD
    assert ("Work in between",) in _read(os.path.join(snap.folder(), newest, "library.db"), "SELECT title_en FROM dramas")


def test_a_copy_from_before_an_older_release_ran_is_not_put_back(library, monkeypatch):
    _trial(monkeypatch, NEW)
    _trial(monkeypatch, "2.2.0")
    _run_a_release_without_the_record("Work in between")
    _trial(monkeypatch, NEW)
    assert "Work in between" in _titles()
