"""What a title keeps when it comes back alone, from a backup copy, a backup file or one person's backup: privacy, its own glossary, its series, and the files that name its lines."""

import contextlib
import io
import json
import os
import sqlite3
import zipfile

import pytest

import db
import reading_speed_dismissal
import sensevoice_tags
from core import Line
from services import backup_import_service, library_admin_service, library_backup_service
from services import library_user_backup_service, series_auto_service, title_copy_service, voice_clone_service
from tests.auto_backup_helpers import _delete_drama, _delete_series, _restore, _snap
from tests.job_helpers import wait_for_job


def _run(sql, *args):
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as conn:
        rows = conn.execute(sql, args).fetchall()
        conn.commit()
    return rows


def _import(ids, principal=None):
    path = os.path.join(db.LIBRARY_DIR, "manual.zip")
    library_backup_service.write_backup_zip(path, include_media=True)
    with open(path, "rb") as fh:
        data = fh.read()
    os.remove(path)
    result = backup_import_service.import_dramas(
        io.BytesIO(data), ids, confirm=True, confirm_text="RESTORE",
        principal=principal or {"user_id": None, "is_local_owner": True})
    return [i["drama_id"] for i in result["imported"]]


def _person_backup(owner_id, tmp_path):
    """One person's backup as an open database."""
    path = str(tmp_path / "mine.zip")
    library_user_backup_service.write_user_backup_zip(path, owner_id)
    with zipfile.ZipFile(path) as zf:
        zf.extract("library.db", tmp_path)
    conn = sqlite3.connect(tmp_path / "library.db")
    conn.row_factory = sqlite3.Row
    return contextlib.closing(conn)


def _title_with_line_files():
    """A title whose second line laughs, has a voice clip and had a speed flag dismissed."""
    title = db.create_drama(title_en="Rain", last_translate_errors=None)
    db.save_lines(title, [Line(idx=i, start=float(i), end=i + .9, zh=f"zh{i}", en=f"en{i}", speaker="Lin")
                          for i in range(3)], fields=None)
    line = db.load_lines(title)[1]["id"]
    folder = db.drama_dir(title)
    sensevoice_tags.save_audio_tags(folder, {line: {"emotion": None, "events": ["laughter"]}})
    reading_speed_dismissal.note_dismissed(title, line, "en1")
    voice_clone_service._save_manifest(title, {"Lin": {"candidates": [
        {"id": "a" * 32, "start": 50.0, "end": 55.0, "line_id": line}], "skip": None}})
    db.update_drama(title, last_translate_errors=json.dumps([{"error": "x", "lines": [1], "line_ids": [line]}]))
    return title


def _assert_files_name_the_second_line(title):
    line = db.load_lines(title)[1]["id"]
    assert list(sensevoice_tags.load_audio_tags(db.drama_dir(title))) == [line]
    assert {i for i, _ in reading_speed_dismissal.load_dismissed(title)} == {line}
    manifest = voice_clone_service._load_manifest(title)
    assert manifest["Lin"]["candidates"][0]["line_id"] == line


def test_files_that_name_lines_follow_them(isolated_db):
    title = _title_with_line_files()
    imported = _import([title])[0]
    copy = title_copy_service.duplicate_title(title)["id"]
    _snap(include_media=True)
    _delete_drama(title)
    _restore(title)
    for did in (imported, copy, title):
        _assert_files_name_the_second_line(did)
    for did in (imported, title):
        failed = json.loads(db.get_drama(did)["last_translate_errors"])
        assert failed[0]["line_ids"] == [db.load_lines(did)[1]["id"]]


def test_a_title_that_loses_a_private_series_stays_private(isolated_db):
    ann, ben = (db.auth_create_user(f"{n}@example.com") for n in ("ann", "ben"))
    series = db.create_series("Diary", owner_user_id=ann, is_private=True)
    title = db.create_drama(title_en="Page one", owner_user_id=ann, series_id=series)
    _snap()
    _delete_drama(title)
    _run("UPDATE series SET owner_user_id = ? WHERE id = ?", ben, series)
    assert _restore(title)["series"] == "dropped_private"
    assert db.get_drama(title)["is_private"] == 1


def test_a_title_in_someone_elses_private_series_is_private_in_ones_own_backup(isolated_db, tmp_path):
    ann = db.auth_create_user("ann@example.com")
    series = db.create_series("Diary", owner_user_id=ann, is_private=True)
    db.create_drama(title_en="Made at the PC", series_id=series)
    with _person_backup(None, tmp_path) as conn:
        assert tuple(conn.execute("SELECT series_id, is_private FROM dramas").fetchone()) == (None, 1)


def test_what_was_private_in_the_file_is_imported_private(isolated_db):
    me = db.auth_create_user("me@example.com")
    db.auth_update_user(me, share_by_default=1)
    alone = db.create_drama(title_en="Alone", is_private=1)
    in_series = db.create_drama(title_en="One", series_id=db.create_series("Diary", is_private=True))
    shared = db.create_drama(title_en="Shared")
    alone, in_series, shared = _import([alone, in_series, shared], {"user_id": me, "is_local_owner": False})
    assert db.get_drama(alone)["is_private"] == 1
    assert db.get_item_ownership("series", db.get_drama(in_series)["series_id"])["is_private"] == 1
    assert db.get_drama(shared)["is_private"] == 0


def _title_with_own_glossary():
    own = db.create_series("Rain (title 1)", is_private=True)
    db.upsert_glossary_term(own, "师姐", "Senior Sister")
    title = db.create_drama(title_en="Rain", series_id=db.create_series("Shared"))
    db.link_title_glossary(title, own)
    return title, own


def _own_terms(title):
    return [t["term_original"] for t in db.title_only_terms(db.get_drama(title))]


def test_a_titles_own_glossary_comes_with_it(isolated_db, tmp_path):
    title, own = _title_with_own_glossary()
    imported = _import([title])[0]
    assert _own_terms(imported) == ["师姐"]
    assert db.get_title_glossary_series(imported) != own
    assert _own_terms(title_copy_service.duplicate_title(title)["id"]) == ["师姐"]
    with _person_backup(None, tmp_path) as conn:
        assert (title, own) in [tuple(r) for r in conn.execute(
            "SELECT drama_id, series_id FROM title_glossary_series")]
    _snap()
    _delete_drama(title)
    _run("UPDATE series SET name = 'Rain names' WHERE id = ?", own)
    _restore(title)
    assert _own_terms(title) == ["师姐"]
    _delete_drama(title)
    _delete_series(own)
    _restore(title)
    assert _own_terms(title) == ["师姐"]


def test_a_deleted_persons_private_series_comes_back_for_all_its_titles(isolated_db):
    ann = db.auth_create_user("ann@example.com")
    series = db.create_series("Diary", owner_user_id=ann, is_private=True)
    titles = [db.create_drama(title_en=f"Page {n}", owner_user_id=ann, series_id=series) for n in range(2)]
    _snap()
    for title in titles:
        _delete_drama(title)
    _delete_series(series)
    _run("DELETE FROM users WHERE id = ?", ann)
    for title in titles:
        _restore(title)
    assert {db.get_drama(t)["series_id"] for t in titles} == {series}
    assert db.get_item_ownership("series", series)["is_private"] == 1


def test_a_copy_does_not_link_another_persons_own_glossary(isolated_db):
    title, own = _title_with_own_glossary()
    _run("UPDATE series SET owner_user_id = ? WHERE id = ?", db.auth_create_user("ann@example.com"), own)
    copy = title_copy_service.duplicate_title(title)["id"]
    assert db.get_title_glossary_series(copy) is None


def test_a_deleted_series_comes_back_once_for_all_its_titles(isolated_db):
    series = db.create_series("Saga")
    character = _run("INSERT INTO series_characters (series_id, character_name) VALUES (?, 'Lin') "
                     "RETURNING id", series)[0][0]
    titles = [db.create_drama(title_en=f"Episode {n}", series_id=series) for n in range(3)]
    for title in titles:
        _run("INSERT INTO characters (drama_id, speaker_label, series_character_id) VALUES (?, 'S0', ?)",
             title, character)
    _snap()
    for title in titles:
        _delete_drama(title)
    _delete_series(series)
    db.create_series("Saga")   # made again by hand, so the old name is taken
    for title in titles:
        _restore(title)
    assert {db.get_drama(t)["series_id"] for t in titles} == {series}
    assert len(db.list_series()) == 2
    assert _run("SELECT COUNT(*) FROM characters c JOIN series_characters s ON s.id = c.series_character_id "
                "WHERE s.series_id = ?", series) == [(3,)]


def test_a_renamed_series_takes_its_title_back(isolated_db):
    series = db.create_series("Saga")
    title = db.create_drama(title_en="Episode 1", series_id=series)
    _snap()
    _delete_drama(title)
    _run("UPDATE series SET name = 'Saga, season 1' WHERE id = ?", series)
    assert _restore(title)["series"] == "linked"
    assert db.get_drama(title)["series_id"] == series


@pytest.mark.parametrize("way", ["import", "restore"])
def test_a_series_never_comes_back_with_auto_run_on(isolated_db, way):
    series = db.create_series("Saga")
    title = db.create_drama(title_en="Episode 1", series_id=series)
    owner = {"user_id": None, "is_local_owner": True}
    series_auto_service.switch_on(owner, series, 5, at_pc=True)
    if way == "import":
        title = _import([title])[0]
    else:
        _snap()
        _delete_drama(title)
        _delete_series(series)
        _restore(title)
    assert series_auto_service._read(db.get_drama(title)["series_id"])["on"] is False


def test_ones_own_backup_names_no_saved_voice(isolated_db, tmp_path):
    # The voice bank isn't in it, so the number would be the next voice saved there.
    series = db.create_series("Saga")
    _run("INSERT INTO series_characters (series_id, character_name, voice_bank_id) VALUES (?, 'Lin', 1)", series)
    with _person_backup(None, tmp_path) as conn:
        assert conn.execute("SELECT voice_bank_id FROM series_characters").fetchone()[0] is None


def test_a_new_backup_replaces_only_the_same_persons_older_one(isolated_db):
    ann = db.auth_create_user("ann@example.com")
    folder = library_admin_service._artifact_dir("user_backup", create=True)
    kept = {f"baihe_my_items_backup_20200101_000000_{who}.zip" for who in ("pc", ann + 1)}
    for name in kept | {f"baihe_my_items_backup_20200101_000000_{ann}.zip"}:
        with open(os.path.join(folder, name), "wb") as fh:
            fh.write(b"x")
    job = wait_for_job(library_user_backup_service.start_user_backup(ann)["job_id"], timeout=20)
    assert set(os.listdir(folder)) == kept | {job["result"]["name"]}


def test_the_older_backup_goes_only_once_the_new_one_is_on_the_disk(isolated_db, monkeypatch):
    done = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (done.append("flushed"), real(fd))[1])
    monkeypatch.setattr(library_user_backup_service, "_remove_older_user_backups",
                        lambda *a: done.append("removed"))
    job = wait_for_job(library_user_backup_service.start_user_backup(None)["job_id"], timeout=20)
    assert job["status"] == "done"
    assert done[-1] == "removed" and "flushed" in done
