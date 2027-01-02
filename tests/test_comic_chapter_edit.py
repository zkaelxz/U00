"""Reordering and deleting single chapters of a comic title
(services/comic_chapter_edit_service.py): reading order, marks, readers' places,
the saved copy, and the refusals."""
import io
import os

import pytest

pytest.importorskip("PIL")

from PIL import Image

from comic import comic_chapters
import db
from lib.errors import ConflictError, InvalidInputError
from services import comic_chapter_edit_service as edit
from services import title_restructure_service as trs
from sources import pipeline


def _png(n=0):
    buf = io.BytesIO()
    Image.new("RGB", (20 + n, 30), (n, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


def _title(isolated_db, layout=(("1", 2), ("2", 3), ("3", 1))):
    d = db.create_drama(title_en="C", media_type="manhwa", source_language="ko")
    seed = 0
    for cid, n in layout:
        pipeline.add_page_images(d, [(_png(seed + i), ".png") for i in range(n)],
                                 chapter=comic_chapters.chapter_ref(cid, f"Chapter {cid}"))
        seed += n
    return d


def _ids(d):
    return [c["id"] for c in trs.list_chapters(d)["chapters"]]


def _names(d):
    return [p["filename"] for p in db.list_pages(d)]


def test_reorder_rewrites_reading_order_only(isolated_db):
    d = _title(isolated_db)
    before = {p["filename"]: p["id"] for p in db.list_pages(d)}
    a, b, c = _ids(d)
    assert edit.reorder(d, [c, a, b]) == {"chapters": 3, "changed": True}
    assert _ids(d) == [c, a, b]
    assert {p["filename"]: p["id"] for p in db.list_pages(d)} == before
    assert [p["pages"] for p in trs.list_chapters(d)["chapters"]] == [1, 2, 3]


def test_reorder_same_order_changes_nothing(isolated_db):
    d = _title(isolated_db)
    assert edit.reorder(d, _ids(d))["changed"] is False


def test_reorder_refuses_a_stale_list(isolated_db):
    d = _title(isolated_db)
    a, b, c = _ids(d)
    with pytest.raises(ConflictError):
        edit.reorder(d, [a, b])
    with pytest.raises(InvalidInputError):
        edit.reorder(d, [a, a, b])


def test_reorder_keeps_each_readers_page(isolated_db):
    d = _title(isolated_db)
    pages = db.list_pages(d)
    db.save_progress(d, last_line_idx=0, percent_complete=50, last_page=3)   # 3rd page: first of chapter 2
    target = pages[2]["id"]
    a, b, c = _ids(d)
    edit.reorder(d, [b, c, a])
    order = [p["id"] for p in db.list_pages(d)]
    assert db.get_progress(d)["last_page"] == order.index(target) + 1


def test_reorder_refused_while_a_job_runs(isolated_db, monkeypatch):
    d = _title(isolated_db)
    monkeypatch.setattr(edit.drama_service, "job_running_for_drama", lambda *a, **k: True)
    a, b, c = _ids(d)
    with pytest.raises(ConflictError):
        edit.reorder(d, [b, a, c])


def test_delete_needs_confirm(isolated_db):
    d = _title(isolated_db)
    with pytest.raises(InvalidInputError):
        edit.delete(d, [_ids(d)[0]])
    assert len(db.list_pages(d)) == 6


def test_delete_removes_pages_regions_marks_and_label_but_keeps_a_copy(isolated_db):
    d = _title(isolated_db)
    a, b, c = _ids(d)
    doomed = [p for p in db.list_pages(d)][2:5]
    db.save_bubbles(doomed[0]["id"], [{"x": 1, "y": 1, "w": 5, "h": 5, "source_text": "x"}])
    db.set_chapter_marks(d, [b, c], read=True)
    out = edit.delete(d, [b], confirm=True)
    assert out["deleted_chapters"] == 1 and out["deleted_pages"] == 3 and out["warnings"] == []
    assert _ids(d) == [a, c]
    assert db.load_bubbles(doomed[0]["id"]) == []
    assert set(db.get_chapter_marks(d)) == {c}
    assert all(not os.path.exists(os.path.join(db.drama_dir(d), p["filename"])) for p in doomed)
    kept = os.path.join(edit._root(), out["snapshot"])
    assert os.path.exists(os.path.join(kept, "library.db"))
    assert all(os.path.exists(os.path.join(kept, str(d), p["filename"])) for p in doomed)


def test_delete_keeps_a_readers_place_on_the_page_they_were_on(isolated_db):
    d = _title(isolated_db)
    pages = db.list_pages(d)
    db.save_progress(d, last_line_idx=0, percent_complete=50, last_page=6)   # the last page
    edit.delete(d, [_ids(d)[0]], confirm=True)
    assert db.get_progress(d)["last_page"] == 4
    assert len(db.list_pages(d)) == 4 and pages[-1]["id"] == db.list_pages(d)[-1]["id"]


def test_delete_can_empty_the_title_and_unknown_chapters_are_refused(isolated_db):
    d = _title(isolated_db, layout=(("1", 1),))
    with pytest.raises(Exception):
        edit.delete(d, ["nope"], confirm=True)
    edit.delete(d, _ids(d), confirm=True)
    assert db.list_pages(d) == []


def test_delete_refused_on_a_novel_and_for_a_stranger_title_kind(isolated_db):
    n = db.create_drama(title_en="N", media_type="novel", source_language="zh")
    with pytest.raises(InvalidInputError):
        edit.delete(n, ["1"], confirm=True)
    with pytest.raises(InvalidInputError):
        edit.reorder(n, ["1"])


def test_deleted_pictures_survive_later_restructure_snapshots(isolated_db):
    d = _title(isolated_db)
    out = edit.delete(d, [_ids(d)[0]], confirm=True)
    for n in range(trs.KEEP_SNAPSHOTS + 2):
        os.makedirs(os.path.join(trs._snapshot_root(), f"2099010{n % 10}-{n:02d}-x"), exist_ok=True)
    trs._prune_snapshots()
    assert os.path.isdir(os.path.join(edit._root(), out["snapshot"]))


def test_marks_on_a_chapter_cut_into_runs_are_cleared_not_shifted(isolated_db):
    d = _title(isolated_db, layout=(("1", 1), ("2", 1), ("1", 1)))
    first, second, third = _ids(d)
    assert third.endswith("~2")
    db.set_chapter_marks(d, [first, second, third], read=True)
    edit.reorder(d, [second, third, first])
    assert set(db.get_chapter_marks(d)) == {second}
