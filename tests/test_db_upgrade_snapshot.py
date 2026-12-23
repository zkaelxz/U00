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
    monkeypatch.setattr(snap, "_taken", None)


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
    db.close_idle_connections()
    monkeypatch.setattr(db, "_running_app_version", lambda: version)
    monkeypatch.setattr(db, "_db_ready", False)
    monkeypatch.setattr(snap, "_taken", None)
    entry._open_library(db)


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


def _copies():
    return sorted(os.listdir(snap.folder())) if os.path.isdir(snap.folder()) else []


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
def test_a_checkout_copies_only_when_it_moves_the_version_on(library, monkeypatch, source, copies):
    monkeypatch.setattr(portable, "SOURCE_VERSION", source)
    _start(monkeypatch, None)
    assert len(_copies()) == copies


def test_a_library_from_before_versions_were_recorded_is_copied(library, monkeypatch):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (db.APP_VERSION_SETTING,))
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
    for _ in range(4):
        with pytest.raises(SystemExit):
            _start(monkeypatch, NEW)
        seen.append(_copies())
    assert len(seen[-1]) == 2 and seen[-1][0] == seen[0][0]
    assert _titles() == ["Kept"]


def test_a_full_disk_skips_the_copy_and_still_upgrades(library, monkeypatch, capsys):
    monkeypatch.setattr(snap.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**12, 10**12, snap.SPARE_BYTES))
    _start(monkeypatch, NEW)
    assert _copies() == [] and _stored() == NEW
    assert "NOTE: No copy of the library was made" in capsys.readouterr().err


def test_a_copy_that_cannot_be_written_leaves_nothing_behind(library, monkeypatch):
    monkeypatch.setattr(snap, "_write_info", lambda *a: (_ for _ in ()).throw(PermissionError("no")))
    _start(monkeypatch, NEW)
    assert _copies() == [] and _stored() == NEW


def test_a_damaged_sources_db_does_not_stop_the_upgrade(library, monkeypatch):
    with open(os.path.join(db.LIBRARY_DIR, "sources.db"), "wb") as f:
        f.write(b"not a database" * 100)
    _start(monkeypatch, NEW)
    [name] = _copies()
    assert sorted(os.listdir(os.path.join(snap.folder(), name))) == ["info.json", "library.db"]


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

    def fail_into_the_library(source, dest):
        if dest == db.DB_PATH:
            raise sqlite3.OperationalError("disk I/O error")
        real(source, dest)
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
