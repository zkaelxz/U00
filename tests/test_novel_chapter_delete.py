"""Deleting one saved novel chapter (services/novel_chapter_delete_service.py and
POST /api/novel/dramas/{id}/raw-novel/chapters/{n}/delete): text, chapter list and the chapter's
lines go; every other line and the other chapters' text stay as they were. No network or models."""
import json
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import db
from api.api_config import ApiSettings
from api.server import create_app
from core import Line
from lib.errors import ConflictError, InvalidInputError, NotFoundError
from services import novel_chapter_delete_service as svc
from services import novel_chapter_move_service as mv
from services import novel_chapters_service, novel_line_chapters_service
from sources import chapter_manifest, pipeline
from sources.models import ChapterInfo
from novel import novel_text

TEXTS = ["One", "甲。", "乙。", "Two", "丙。", "Three", "丁。", "戊。"]


def _import(did, n, title, body):
    ch = ChapterInfo(source="xbanxia", series_id="s1", chapter_id=f"c{n}", title=title)
    assert pipeline._append_chapter_text("xbanxia", ch, did, body) == ""
    assert pipeline._record_imported("xbanxia", ch, did)


def _book(isolated_db):
    did = db.create_drama(title_en="D")
    _import(did, 1, "One", "甲。\n\n乙。")
    _import(did, 2, "Two", "丙。")
    _import(did, 3, "Three", "丁。\n\n戊。")
    db.save_lines(did, [Line(idx=i, start=float(i), end=i + 1.0, zh=t, en=f"en{i}")
                        for i, t in enumerate(TEXTS)])
    return did


def _raw(did):
    with open(chapter_manifest.raw_path(did), encoding="utf-8", newline="") as f:
        return f.read()


def _lines(did):
    return [(r["id"], r["zh"], r["en"]) for r in db.load_lines(did)]


def _titles(did):
    return [c["title"] for c in novel_chapters_service.list_chapters(did)["chapters"]]


@pytest.mark.parametrize("number,gone", [(1, "One"), (2, "Two"), (3, "Three")])
def test_deleting_a_chapter_leaves_every_other_line_and_chapter_as_it_was(isolated_db, number, gone):
    did = _book(isolated_db)
    before = _lines(did)
    raw_before = _raw(did)
    first = {"One": 0, "Two": 3, "Three": 5}[gone]
    size = {"One": 3, "Two": 2, "Three": 3}[gone]
    doomed = before[first:first + size]
    out = svc.delete_chapter(did, number, expected_title=gone, confirm=True)
    assert out["lines_deleted"] == size and out["title"] == gone and out["warnings"] == []
    assert _lines(did) == [r for r in before if r not in doomed]
    rows = db.load_lines(did)
    assert [r["idx"] for r in rows] == list(range(len(rows)))
    assert [(r["start"], r["end"]) for r in rows] == [(float(i), i + 1.0) for i in range(len(rows))]
    assert _titles(did) == [t for t in ("One", "Two", "Three") if t != gone]
    assert gone not in _raw(did)
    for kept in (t for t in ("One", "Two", "Three") if t != gone):
        i = raw_before.index(kept)
        assert raw_before[i:i + 3] in _raw(did)
    mapped = novel_line_chapters_service.line_chapters(did)["chapters"]
    assert [c["title"] for c in mapped] == _titles(did)


def test_a_saved_copy_keeps_the_text_the_list_and_the_lines(isolated_db):
    did = _book(isolated_db)
    raw_before = _raw(did)
    out = svc.delete_chapter(did, 2, confirm=True)
    folder = os.path.join(svc._root(), out["snapshot"])
    with open(os.path.join(folder, chapter_manifest.RAW_NOVEL_FILENAME), encoding="utf-8", newline="") as f:
        assert f.read() == raw_before
    assert os.path.exists(os.path.join(folder, chapter_manifest.MANIFEST_FILENAME))
    with open(os.path.join(folder, "deleted-lines.json"), encoding="utf-8") as f:
        assert [r["zh"] for r in json.load(f)] == ["Two", "丙。"]


def test_the_translation_text_follows_only_while_it_was_a_copy(isolated_db):
    did = _book(isolated_db)
    folder = os.path.dirname(chapter_manifest.raw_path(did))
    narration = os.path.join(folder, novel_text.NOVEL_SOURCE_FILENAME)
    with open(chapter_manifest.raw_path(did), "rb") as s, open(narration, "wb") as d:
        d.write(s.read())
    out = svc.delete_chapter(did, 1, confirm=True)
    assert out["translation_text_updated"] is True and out["translation_text_stale"] is False
    with open(narration, encoding="utf-8", newline="") as f:
        assert f.read() == _raw(did)
    with open(narration, "a", encoding="utf-8") as f:
        f.write("\nextra")
    out = svc.delete_chapter(did, 1, confirm=True)
    assert out["translation_text_stale"] is True


def test_a_readers_place_follows_their_line(isolated_db):
    did = _book(isolated_db)
    db.save_progress(did, last_line_idx=6, percent_complete=10)     # 丁。, in chapter 3
    svc.delete_chapter(did, 1, confirm=True)
    assert db.get_progress(did)["last_line_idx"] == 3
    with db.get_conn() as conn:                    # inside chapter "Two"
        conn.execute("UPDATE progress SET last_line_idx = 1 WHERE drama_id = ?", (did,))
    svc.delete_chapter(did, 1, confirm=True)
    assert db.get_progress(did)["last_line_idx"] == 0


def test_refusals_change_nothing(isolated_db, monkeypatch):
    did = _book(isolated_db)
    before = (_raw(did), _lines(did))
    with pytest.raises(InvalidInputError):
        svc.delete_chapter(did, 1)
    with pytest.raises(NotFoundError):
        svc.delete_chapter(did, 9, confirm=True)
    with pytest.raises(ConflictError):
        svc.delete_chapter(did, 1, expected_title="Something else", confirm=True)
    monkeypatch.setattr(svc.drama_service, "job_running_for_drama", lambda *a, **k: True)
    with pytest.raises(ConflictError):
        svc.delete_chapter(did, 1, confirm=True)
    monkeypatch.undo()
    assert (_raw(did), _lines(did)) == before


def test_lines_with_their_own_times_are_refused(isolated_db):
    did = _book(isolated_db)
    rows = [mv.line_from_row(r) for r in db.load_lines(did)]
    rows[4].start, rows[4].end = 50.0, 52.5
    db.save_lines(did, rows)
    before = (_raw(did), _lines(did))
    with pytest.raises(ConflictError, match="own times"):
        svc.delete_chapter(did, 1, confirm=True)
    assert (_raw(did), _lines(did)) == before


def test_a_line_edited_out_of_its_chapter_text_is_refused(isolated_db):
    did = _book(isolated_db)
    rows = [mv.line_from_row(r) for r in db.load_lines(did)]
    rows[2].zh = "乙乙。"
    db.save_lines(did, rows)
    with pytest.raises(ConflictError):
        svc.delete_chapter(did, 3, confirm=True)


def test_the_only_chapter_is_refused(isolated_db):
    did = _book(isolated_db)
    svc.delete_chapter(did, 1, confirm=True)
    svc.delete_chapter(did, 1, confirm=True)
    with pytest.raises(ConflictError, match="only saved chapter"):
        svc.delete_chapter(did, 1, confirm=True)


def test_a_failed_line_save_puts_the_text_and_list_back(isolated_db, monkeypatch):
    did = _book(isolated_db)
    before = (_raw(did), _lines(did), _titles(did))
    real = db.save_lines

    def boom(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(svc.db, "save_lines", boom)
    with pytest.raises(OSError):
        svc.delete_chapter(did, 2, confirm=True)
    monkeypatch.setattr(svc.db, "save_lines", real)
    assert (_raw(did), _lines(did), _titles(did)) == before
    assert not os.path.exists(mv._journal_path(did))


def test_a_stop_after_the_text_swap_is_finished_by_recovery(isolated_db, monkeypatch):
    did = _book(isolated_db)
    before = _lines(did)

    def boom(*a, **k):
        raise OSError("killed")
    monkeypatch.setattr(svc.db, "save_lines", boom)
    monkeypatch.setattr(svc.mv, "_roll_back", lambda *a, **k: None)
    monkeypatch.setattr(svc.mv, "_remove_journal", lambda *a, **k: None)
    with pytest.raises(OSError):
        svc.delete_chapter(did, 2, confirm=True)
    monkeypatch.undo()
    assert _lines(did) == before and "Two" not in _raw(did)      # the stopped state
    assert mv._recover(did) is True
    assert _lines(did) == before[:3] + before[5:]
    assert not os.path.exists(mv._journal_path(did))
    assert _titles(did) == ["One", "Three"]


@pytest.fixture
def client(isolated_db):
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False,
                      headers={"X-Baihe-Local": "1"})


def test_the_route_is_pc_only_and_needs_confirm(isolated_db, client):
    did = _book(isolated_db)
    url = f"/api/novel/dramas/{did}/raw-novel/chapters/2/delete"
    assert client.post(url, json={}).status_code in (400, 409, 422)
    r = client.post(url, json={"confirm": True, "title": "Two"})
    assert r.status_code == 200 and r.json()["lines_deleted"] == 2
    behind_proxy = client.post(url, json={"confirm": True}, headers={"X-Forwarded-For": "203.0.113.9"})
    assert behind_proxy.status_code in (401, 403)


def test_a_reader_inside_the_deleted_last_chapter_is_not_left_past_the_end(isolated_db):
    did = _book(isolated_db)
    db.save_progress(did, last_line_idx=7, percent_complete=10)
    svc.delete_chapter(did, 3, confirm=True)
    assert db.get_progress(did)["last_line_idx"] == 4


def test_a_note_added_to_a_deleted_line_after_reading_is_not_lost_silently(isolated_db, monkeypatch):
    did = _book(isolated_db)
    before = (_raw(did), _lines(did))
    real = svc.db.list_translation_notes
    monkeypatch.setattr(svc.db, "list_translation_notes", lambda d: [])   # seen before the note existed
    line = db.load_lines(did)[3]
    db.save_translation_notes(did, [{"line_id": line["id"], "term": "x", "note_type": "idiom",
                                     "note": "n"}])
    assert len(real(did)) == 1
    monkeypatch.setattr(svc.db, "list_translation_notes", real)
    monkeypatch.setattr(svc.db, "list_translation_notes", lambda d: [])
    with pytest.raises(ConflictError):
        svc.delete_chapter(did, 2, confirm=True)
    assert (_raw(did), _lines(did)) == before
