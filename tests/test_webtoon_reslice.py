"""Re-cutting pages a site sliced through a drawing (webtoon_reslice_service, scanlate_panels.gutter_cuts)."""
import io
import os

import pytest

pytest.importorskip("PIL")
pytest.importorskip("numpy")
pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import numpy as np
from PIL import Image

from comic import comic_chapters
from lib.errors import ConflictError
from scanlate import scanlate_panels
from sources import pipeline

WIDTH = 100


def _strip(height: int, gutters: list) -> np.ndarray:
    """Vertical stripes everywhere (drawing that carries on across any seam), plain white in the gutters."""
    row = np.where(np.arange(WIDTH) % 8 < 4, 0, 255).astype(np.uint8)
    strip = np.tile(row, (height, 1))
    for top, bottom in gutters:
        strip[top:bottom] = 255
    return np.stack([strip] * 3, axis=-1)


def _png(pixels: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, "PNG")
    return buf.getvalue()


def _slices(strip: np.ndarray, size: int) -> list:
    return [(_png(strip[y:y + size]), ".png") for y in range(0, len(strip), size)]


@pytest.fixture
def title(isolated_db):
    drama = isolated_db.create_drama(title_en="W", media_type="manhwa")
    strip = _strip(3200, [(1000, 1050), (2300, 2330)])
    ref = comic_chapters.chapter_ref("c1", "Chapter 1", "src")
    pipeline.add_page_images(drama, _slices(strip, 700), chapter=ref)
    return drama


def test_gutter_cuts_only_cut_in_a_gutter():
    empty = np.zeros(3200, dtype=bool)
    empty[1000:1050] = True
    empty[2300:2330] = True
    cuts, forced = scanlate_panels.gutter_cuts(empty)
    assert forced == 0
    assert all(empty[end] for _start, end in cuts[:-1])
    assert cuts[0][0] == 0 and cuts[-1][1] == 3200
    assert all(a[1] == b[0] for a, b in zip(cuts, cuts[1:]))


def test_gutter_cuts_forces_a_cut_only_when_no_gutter_is_near():
    cuts, forced = scanlate_panels.gutter_cuts(np.zeros(5000, dtype=bool))
    assert forced == len(cuts) - 1 > 0
    assert all(end - start <= 2000 for start, end in cuts)


def test_a_preview_changes_nothing(title):
    import db
    import services.webtoon_reslice_service as svc
    before = [p["id"] for p in db.list_pages(title)]
    result = svc.reslice(title)
    assert (result["applied"], result["pages_before"], result["pages_after"]) == (False, 5, 3)
    assert [p["id"] for p in db.list_pages(title)] == before


def test_confirmed_recut_cuts_in_gutters_and_keeps_the_chapter(title):
    import db
    import services.webtoon_reslice_service as svc
    old = db.list_pages(title)
    db.save_bubbles(old[1]["id"], [{"x": 1, "y": 1, "w": 5, "h": 5, "source_text": "a", "translated_text": "A"},
                                   {"x": 1, "y": 290, "w": 5, "h": 80, "source_text": "split"}])
    preview = svc.reslice(title)
    assert (preview["regions_kept"], preview["regions_trimmed"]) == (2, 0)
    result = svc.reslice(title, confirm=True)
    assert result["applied"] is True
    pages = db.list_pages(title)
    assert len(pages) == 2
    assert sum(p["height"] for p in pages) == 3200
    top = 0
    for page in pages[:-1]:
        top += page["height"]
        assert 2300 <= top <= 2330
    assert [p["idx"] for p in pages] == sorted(p["idx"] for p in pages)
    assert not {p["id"] for p in old} & {p["id"] for p in pages}
    kept = [b for p in pages for b in db.load_bubbles(p["id"])]
    assert sorted((b["source_text"], b["translated_text"]) for b in kept) == [("a", "A"), ("split", "")]
    drama_dir = db.drama_dir(title)
    assert not any(os.path.exists(os.path.join(drama_dir, p["filename"])) for p in old)
    assert [c["files"] for c in comic_chapters.load(title)["chapters"]] == [[p["filename"] for p in pages]]
    again = svc.reslice(title)
    assert again["runs"] == 0


def test_a_clean_seam_and_a_cover_are_left_alone(isolated_db):
    import db
    import services.webtoon_reslice_service as svc
    drama = isolated_db.create_drama(title_en="W", media_type="manhwa")
    strip = _strip(1400, [(690, 710)])
    pipeline.add_page_images(drama, _slices(strip, 700), chapter=comic_chapters.chapter_ref("c1", "C", "s"))
    ids = [p["id"] for p in db.list_pages(drama)]
    assert svc.reslice(drama, confirm=True)["runs"] == 0
    assert [p["id"] for p in db.list_pages(drama)] == ids
    strip = _strip(1400, [])
    other = isolated_db.create_drama(title_en="X", media_type="manhwa")
    pipeline.add_page_images(other, _slices(strip, 700), chapter=comic_chapters.chapter_ref("c1", "C", "s"))
    comic_chapters.set_covers(other, [db.list_pages(other)[0]["filename"]], True)
    assert svc.reslice(other, confirm=True)["runs"] == 0


def test_the_route_asks_for_confirm_and_reports_counts(client, title):
    r = client.post(f"/api/scanlate/dramas/{title}/pages/reslice", json={})
    assert r.status_code == 200 and r.json()["applied"] is False and r.json()["pages_after"] == 3
    r = client.post(f"/api/scanlate/dramas/{title}/pages/reslice", json={"confirm": True})
    assert r.json()["applied"] is True
    assert client.post(f"/api/scanlate/dramas/{title}/pages/reslice", json={"chapter_id": "nope"}).status_code == 422


def test_more_new_pages_than_old_push_later_pages_down_and_resume_pages_follow(isolated_db):
    import db
    import services.webtoon_reslice_service as svc
    drama = isolated_db.create_drama(title_en="W", media_type="manhwa")
    strip = _strip(4000, [(1000, 1010), (2500, 2510), (3300, 3310)])
    ref = comic_chapters.chapter_ref("c1", "C", "s")
    pipeline.add_page_images(drama, _slices(strip, 2000), chapter=ref)
    pipeline.add_page_images(drama, [(_png(np.full((300, WIDTH, 3), 255, np.uint8)), ".png")], chapter=ref)
    last_id = db.list_pages(drama)[-1]["id"]
    db.save_progress(drama, last_page=3, percent_complete=100.0)
    result = svc.reslice(drama, confirm=True)
    assert result["pages_before"] == 2 < result["pages_after"]
    pages = db.list_pages(drama)
    total = result["pages_after"] + 1
    assert [p["id"] for p in pages][-1] == last_id and len(pages) == total
    assert len({p["idx"] for p in pages}) == total
    assert db.get_progress(drama)["last_page"] == total


def test_a_failure_while_cutting_leaves_the_title_as_it_was(title, monkeypatch):
    import db
    import services.webtoon_reslice_service as svc
    before = [(p["id"], p["filename"]) for p in db.list_pages(title)]
    real, calls = svc._piece, []

    def flaky(*args):
        calls.append(1)
        if len(calls) == 2:
            raise MemoryError
        return real(*args)
    monkeypatch.setattr(svc, "_piece", flaky)
    with pytest.raises(MemoryError):
        svc.reslice(title, confirm=True)
    assert [(p["id"], p["filename"]) for p in db.list_pages(title)] == before
    pages_dir = os.path.join(db.drama_dir(title), "pages")
    assert len(os.listdir(pages_dir)) == len(before)


def test_a_label_failure_keeps_the_old_pictures_and_the_new_pages(title, monkeypatch):
    import db
    import services.webtoon_reslice_service as svc
    old = [p["filename"] for p in db.list_pages(title)]

    def broken(*_args):
        raise OSError("disk full")
    monkeypatch.setattr(comic_chapters, "replace_pages", broken)
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert len(db.list_pages(title)) == 3
    assert all(os.path.exists(os.path.join(db.drama_dir(title), n)) for n in old)


def _boxes(drama):
    import db
    return [(page, box) for page in db.list_pages(drama) for box in db.load_bubbles(page["id"])]


def test_a_box_a_cut_runs_through_keeps_its_text_and_settings(isolated_db):
    import db
    import services.webtoon_reslice_service as svc
    drama = isolated_db.create_drama(title_en="W", media_type="manhwa")
    pipeline.add_page_images(drama, _slices(_strip(4000, []), 2000), chapter=comic_chapters.chapter_ref("c1", "C", "s"))
    first, second = db.list_pages(drama)
    # Two boxes that cover the strip between them leave a cut nowhere to go but through one.
    db.save_bubbles(first["id"], [{"x": 10, "y": 0, "w": 50, "h": 2000, "source_text": "a", "locked": True,
                                   "translated_text": "Typed by hand", "font_size": 31}])
    db.save_bubbles(second["id"], [{"x": 10, "y": 0, "w": 50, "h": 2000, "source_text": "b", "translated_text": "B"}])
    preview = svc.reslice(drama)
    assert svc.reslice(drama, confirm=True)["applied"] is True
    after = _boxes(drama)
    assert sorted(box["translated_text"] for _page, box in after) == ["B", "Typed by hand"]
    typed = next(box for _page, box in after if box["translated_text"] == "Typed by hand")
    assert typed["locked"] and typed["font_size"] == 31 and typed["source_text"] == "a"
    assert all(box["h"] > 0 and 0 <= box["y"] and box["y"] + box["h"] <= page["height"] for page, box in after)
    assert (preview["regions_kept"], preview["regions_trimmed"]) == (2, 2)


@pytest.mark.parametrize("top, height, expected", [
    (160, 20, (1, 60, 20, 0)),       # inside a page: only its place on the page is new
    (100, 120, (1, 0, 120, 0)),      # fills its page, from cut to cut
    (80, 65, (1, 0, 45, 1)),         # begins on the first page, most of it on the second
    (190, 40, (1, 90, 30, 1)),       # ends on the third page, most of it on the second
])
def test_a_box_goes_to_the_page_that_holds_most_of_it(top, height, expected):
    import services.webtoon_reslice_service as svc
    old = top // 150
    regions: list = [[], []]
    regions[old].append({"id": 7, "y": top - 150 * old, "h": height})
    pieces, trimmed = svc._carry_regions(regions, [150, 150], [(0, 100), (100, 220), (220, 300)])
    [(page, box)] = [(n, box) for n, piece in enumerate(pieces) for box in piece]
    assert (page, box["y"], box["h"], trimmed) == expected and box["id"] == 7


def test_boxes_keep_their_reading_order_and_leave_the_old_panel_numbers(title):
    import db
    import services.webtoon_reslice_service as svc
    old = db.list_pages(title)
    # Read from the bottom up on the first page, so the order can't be taken from where the boxes are.
    for page, texts in ((old[0], ("one", "two", "three")), (old[1], ("four", "five"))):
        db.save_bubbles(page["id"], [{"x": 5, "y": 200 - 40 * n, "w": 20, "h": 20, "panel_id": 3, "translated_text": text}
                                     for n, text in enumerate(texts)])
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert [box["translated_text"] for _page, box in _boxes(title)] == ["one", "two", "three", "four", "five"]
    assert {box["panel_id"] for _page, box in _boxes(title)} == {None}


def _dabs(title) -> np.ndarray:
    """The joined strip, True where a brush was put down on it."""
    import db
    parts = []
    for page in db.list_pages(title):
        y, x = np.ogrid[:page["height"], :page["width"]]
        part = np.zeros((page["height"], page["width"]), bool)
        for stroke in db.load_erase_marks(page):
            for px, py in stroke["p"]:
                part |= (x - px) ** 2 + (y - py) ** 2 <= stroke["r"] ** 2
        parts.append(part)
    return np.concatenate(parts)


def test_brushed_strokes_stay_where_they_were_brushed(title, monkeypatch):
    """A brush put down across a new cut has painted on both pages, one brushed by another Baihe process
    while the pictures are cut included."""
    import db
    import services.webtoon_reslice_service as svc
    old = db.list_pages(title)                       # 700 rows each; the new cuts are near 1025 and 2315
    db.add_erase_marks(old[0]["id"], [{"r": 6, "p": [[50, 100]]}], 0, 300)
    db.add_erase_marks(old[1]["id"], [{"r": 30, "p": [[40, 300]]}], 0, 300)
    db.add_erase_marks(old[3]["id"], [{"r": 4, "p": [[10, 150], [90, 250]]}, {"r": 9, "p": [[30, 400]]}], 0, 300)
    real, written = svc._piece, []

    def cut(*args):
        if not written:
            written.append(db.add_erase_marks(old[2]["id"], [{"r": 12, "p": [[70, 350]]}], 0, 300))
        return real(*args)
    monkeypatch.setattr(svc, "_piece", cut)
    assert svc.reslice(title, confirm=True)["applied"] is True
    top = np.arange(3200)[:, None]
    side = np.arange(WIDTH)[None, :]
    wanted = np.zeros((3200, WIDTH), bool)
    for r, px, py in ((6, 50, 100), (30, 40, 1000), (12, 70, 1750), (4, 10, 2250), (4, 90, 2350), (9, 30, 2500)):
        wanted |= (side - px) ** 2 + (top - py) ** 2 <= r ** 2
    assert np.array_equal(_dabs(title), wanted)
    assert [len(db.load_erase_marks(page)) for page in db.list_pages(title)] == [2, 3, 2]


def _type_over(db, page_id, box_id):
    db.edit_region(page_id, box_id, {"translated_text": "typed meanwhile"}, db.get_page(page_id)["rev"])


def _draw_another(db, page_id, _box_id):
    db.create_region(page_id, {"x": 3, "y": 300, "w": 20, "h": 30, "translated_text": "drawn meanwhile"},
                     db.get_page(page_id)["rev"])


def _remove(db, page_id, box_id):
    db.delete_region(page_id, box_id, db.get_page(page_id)["rev"])


@pytest.mark.parametrize("write, expected", [
    (_type_over, ["typed meanwhile"]), (_draw_another, ["drawn meanwhile", "first draft"]), (_remove, [])])
def test_a_box_changed_while_the_pictures_are_cut_moves_as_it_is_now(title, monkeypatch, write, expected):
    """Another Baihe process can still write a page the re-cut has already read."""
    import db
    import services.webtoon_reslice_service as svc
    page_id = db.list_pages(title)[0]["id"]
    db.save_bubbles(page_id, [{"x": 1, "y": 10, "w": 20, "h": 30, "translated_text": "first draft"}])
    box_id = db.load_bubbles(page_id)[0]["id"]
    real, written = svc._piece, []

    def cut(*args):
        if not written:
            written.append(write(db, page_id, box_id))
        return real(*args)
    monkeypatch.setattr(svc, "_piece", cut)
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert sorted(box["translated_text"] for _page, box in _boxes(title)) == expected


def test_pages_moved_to_another_title_meanwhile_keep_their_text(title, isolated_db, monkeypatch):
    import db
    import services.webtoon_reslice_service as svc
    other = isolated_db.create_drama(title_en="Other", media_type="manhwa")
    old = db.list_pages(title)
    db.save_bubbles(old[0]["id"], [{"x": 1, "y": 10, "w": 20, "h": 30, "translated_text": "moved along"}])
    real, moved = svc._piece, []

    def cut(*args):
        if not moved:
            moved.append(db.move_pages(title, other, [{
                "page_id": old[0]["id"], "filename": old[0]["filename"], "idx": 0,
                "new_filename": old[0]["filename"], "rendered_filename": None}]))
        return real(*args)
    monkeypatch.setattr(svc, "_piece", cut)
    with pytest.raises(ConflictError, match="moved"):
        svc.reslice(title, confirm=True)
    assert [box["translated_text"] for _page, box in _boxes(other)] == ["moved along"]
    assert [p["id"] for p in db.list_pages(title)] == [p["id"] for p in old[1:]]


def test_a_recut_that_stops_halfway_keeps_the_readers_place_and_the_scans(title, monkeypatch):
    import db
    import services.webtoon_reslice_service as svc
    from services import disk_usage_trash_service
    pipeline.add_page_images(title, _slices(_strip(3200, [(1000, 1050), (2300, 2330)]), 700),
                             chapter=comic_chapters.chapter_ref("c2", "Chapter 2", "src"))
    db.save_progress(title, last_page=10, percent_complete=100.0)
    real, commits = svc._commit_swap, []

    def second_fails(*args):
        commits.append(1)
        if len(commits) == 2:
            raise OSError("disk full")
        return real(*args)
    monkeypatch.setattr(svc, "_commit_swap", second_fails)
    with pytest.raises(OSError):
        svc.reslice(title, confirm=True)
    # Chapter 2 is cut first and is now three pages; chapter 1 still has its five.
    assert len(db.list_pages(title)) == 8
    assert db.get_progress(title)["last_page"] == 8
    assert [item["file_count"] for item in disk_usage_trash_service.trash_list()["items"]] == [5]
    # A re-cut that failed no longer keeps the editor out.
    page = db.list_pages(title)[0]
    _editor_writes(title, page["id"], None, page["rev"])["new box"]()


def _editor_writes(drama, page_id, box_id, rev):
    from services import (comic_chapters_service, scanlate_find_replace_service, scanlate_hand_erase_service,
                          scanlate_pages_service, scanlate_region_redo_service)
    return {
        "edit": lambda: scanlate_pages_service.edit_region(drama, page_id, box_id, {"translated_text": "new"}, rev),
        "new box": lambda: scanlate_pages_service.create_region(drama, page_id, {"x": 1, "y": 1, "w": 9, "h": 9}, rev),
        "delete": lambda: scanlate_pages_service.delete_region(drama, page_id, box_id, rev),
        "undo": lambda: scanlate_pages_service.undo_region_edit(drama, page_id, rev),
        "brush": lambda: scanlate_hand_erase_service.add_strokes(drama, page_id, [{"r": 4, "p": [[5, 5]]}], rev),
        "redo": lambda: scanlate_region_redo_service.redo_region(drama, page_id, box_id, rev),
        "replace": lambda: scanlate_find_replace_service.apply(drama, "draft", "copy", False, False, 1),
        "take back": lambda: scanlate_find_replace_service.undo(
            drama, [{"page_id": page_id, "region_id": box_id, "before": "older", "after": "second draft"}]),
        "checked": lambda: scanlate_pages_service.set_checked(drama, page_id, True),
        "cover": lambda: comic_chapters_service.set_covers(drama, [page_id], True),
        "hide": lambda: comic_chapters_service.set_visibility(drama, True, page_ids=[page_id]),
        "new chapter": lambda: comic_chapters_service.start_chapter(drama, page_id, "Two"),
    }


@pytest.mark.parametrize("name", ["edit", "new box", "delete", "undo", "brush", "redo", "replace", "take back",
                                  "checked", "cover", "hide", "new chapter"])
def test_the_editor_is_refused_while_the_pages_are_being_recut(title, monkeypatch, name):
    import db
    import services.webtoon_reslice_service as svc
    page_id = db.list_pages(title)[0]["id"]
    db.save_bubbles(page_id, [{"x": 1, "y": 10, "w": 20, "h": 30, "source_text": "a", "translated_text": "first draft"}])
    box_id = db.load_bubbles(page_id)[0]["id"]
    db.edit_region(page_id, box_id, {"translated_text": "second draft"}, 0)
    write = _editor_writes(title, page_id, box_id, db.get_page(page_id)["rev"])[name]
    real, answers = svc._piece, []

    def cut(*args):
        if not answers:
            try:
                answers.append(write())
            except ConflictError as exc:
                answers.append(exc.message)
        return real(*args)
    monkeypatch.setattr(svc, "_piece", cut)
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert isinstance(answers[0], str) and "re-cut" in answers[0]
    page, box = _boxes(title)[0]
    assert box["translated_text"] == "second draft"
    # The refusal ends with the re-cut.
    assert db.edit_region(page["id"], box["id"], {"translated_text": "third"}, page["rev"])[0] == "saved"
    fresh = _editor_writes(title, page["id"], box["id"], db.get_page(page["id"])["rev"])
    fresh["edit"]()
    assert [box["translated_text"] for _page, box in _boxes(title)] == ["new"]


def test_a_preview_and_another_titles_recut_leave_the_editor_free(title, isolated_db, monkeypatch):
    import db
    import services.webtoon_reslice_service as svc
    other = isolated_db.create_drama(title_en="Other", media_type="manhwa")
    pipeline.add_page_images(other, _slices(_strip(300, []), 300))
    real, saved = svc._plan_run, []

    def plan(*args):
        for drama in open_titles:
            page = db.list_pages(drama)[0]
            saved.append(_editor_writes(drama, page["id"], None, page["rev"])["new box"]())
        return real(*args)
    monkeypatch.setattr(svc, "_plan_run", plan)
    open_titles = [title, other]
    assert svc.reslice(title)["applied"] is False
    assert len(saved) == 2
    open_titles = [other]
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert len(saved) == 3


def _files_under(folder):
    found = {}
    for root, _dirs, names in os.walk(folder):
        for name in names:
            with open(os.path.join(root, name), "rb") as f:
                found[os.path.join(root, name)] = f.read()
    return found


def test_the_original_scans_go_to_the_trash_and_can_be_put_back(title):
    import db
    import services.webtoon_reslice_service as svc
    from services import disk_usage_trash_service
    folder = db.drama_dir(title)
    scans = sorted(_files_under(os.path.join(folder, "pages")).values())
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert not set(scans) & set(_files_under(folder).values())
    [item] = disk_usage_trash_service.trash_list()["items"]
    assert (item["kind"], item["file_count"], item["restorable"]) == ("folder", 5, True)
    disk_usage_trash_service.trash_restore(item["id"], confirm=True)
    assert sorted(set(scans) & set(_files_under(folder).values())) == sorted(set(scans))


def test_all_scans_reach_the_trash_in_reading_order_but_one_that_is_open(title, monkeypatch):
    """Windows refuses to move a picture another program has open."""
    import db
    import services.webtoon_reslice_service as svc
    from services import disk_usage_trash_service
    pipeline.add_page_images(title, _slices(_strip(3300, [(1000, 1050), (2300, 2330)]), 660),
                             chapter=comic_chapters.chapter_ref("c2", "Chapter 2", "src"))
    folder = db.drama_dir(title)
    pages = db.list_pages(title)
    scans = []
    for n, page in enumerate(pages):
        path = os.path.join(folder, page["filename"])
        with open(path, "ab") as f:
            f.write(b"scan %d" % n)                   # after the picture's end, so each file is its own
        with open(path, "rb") as f:
            scans.append(f.read())
    open_elsewhere = os.path.abspath(os.path.join(folder, pages[3]["filename"]))
    real = os.rename

    def rename(source, target, *args, **kw):
        if os.path.abspath(source) == open_elsewhere:
            raise PermissionError(13, "The file is in use")
        return real(source, target, *args, **kw)
    monkeypatch.setattr(os, "rename", rename)
    assert svc.reslice(title, confirm=True)["applied"] is True
    with open(open_elsewhere, "rb") as f:
        assert f.read() == scans[3]
    [item] = disk_usage_trash_service.trash_list()["items"]
    disk_usage_trash_service.trash_restore(item["id"], confirm=True)
    [put_back] = [name for name in os.listdir(folder) if name.startswith("pages_before_recut_")]
    kept = _files_under(os.path.join(folder, put_back))
    assert [kept[path] for path in sorted(kept)] == scans[:3] + scans[4:]


def _a_job_runs(_monkeypatch):
    from jobs import job_table
    with job_table._lock:
        job_table._jobs["transcribe_999"] = {"status": "running", "progress": 0.0, "message": "", "result": None,
                                             "error": None, "started_at": 0.0, "finished_at": None}


def _the_job_list_cannot_be_read(monkeypatch):
    import sqlite3
    from services import disk_usage_hold

    def locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(disk_usage_hold, "_busy_under_hold", locked)


@pytest.mark.parametrize("trash_refuses", [_a_job_runs, _the_job_list_cannot_be_read])
def test_the_original_scans_stay_with_the_title_while_the_trash_is_busy(title, monkeypatch, trash_refuses):
    import db
    import services.webtoon_reslice_service as svc
    from services import disk_usage_trash_service
    folder = db.drama_dir(title)
    scans = _files_under(os.path.join(folder, "pages"))
    trash_refuses(monkeypatch)
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert disk_usage_trash_service.trash_list()["items"] == []
    assert set(scans.values()) <= set(_files_under(folder).values())
    assert not any(os.path.exists(path) for path in scans)


def test_a_saved_recut_is_not_called_failed_when_the_reading_place_cannot_be_moved(title, monkeypatch):
    """The answer would be "try again", and there is nothing left to cut."""
    import db
    import services.webtoon_reslice_service as svc
    from services import disk_usage_trash_service

    def fail(*_a, **_k):
        raise RuntimeError("could not save")
    monkeypatch.setattr(db, "remap_last_pages", fail)
    assert svc.reslice(title, confirm=True)["applied"] is True
    [item] = disk_usage_trash_service.trash_list()["items"]
    assert item["file_count"] == 5


def test_only_the_file_that_was_checked_is_moved(isolated_db, tmp_path):
    """A stored name can lead through a link: opening it follows its cleaned form, a move would not."""
    import db
    import services.webtoon_reslice_service as svc
    title = isolated_db.create_drama(title_en="W", media_type="manhwa")
    pipeline.add_page_images(title, _slices(_strip(3200, [(1000, 1050), (2300, 2330)]), 700))
    folder = db.drama_dir(title)
    page = db.list_pages(title)[0]
    outside = tmp_path / "elsewhere"
    (outside / "inner").mkdir(parents=True)
    (outside / "pages").mkdir()
    theirs = outside / "pages" / os.path.basename(page["filename"])
    theirs.write_bytes(b"not this title's")
    try:
        os.symlink(outside / "inner", os.path.join(folder, "link"), target_is_directory=True)
    except OSError:
        pytest.skip("links need a permission this account lacks")
    db.update_page(page["id"], filename=f"link/../{page['filename']}")
    assert svc.reslice(title, confirm=True)["pages_before"] == 5
    assert theirs.read_bytes() == b"not this title's"


def test_a_scan_recorded_as_a_typeset_picture_is_not_deleted(title):
    import db
    import services.webtoon_reslice_service as svc
    from services import disk_usage_trash_service
    pages = db.list_pages(title)
    voice = os.path.join(db.drama_dir(title), "voice.wav")
    with open(voice, "wb") as f:
        f.write(b"x")
    db.update_page(pages[0]["id"], rendered_filename=pages[1]["filename"])
    db.update_page(pages[1]["id"], rendered_filename="voice.wav")
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert os.path.exists(voice)
    [item] = disk_usage_trash_service.trash_list()["items"]
    assert item["file_count"] == len(pages)


def test_replace_pages_keeps_place_and_remaps_source_records(isolated_db):
    drama = isolated_db.create_drama(title_en="W", media_type="manhwa")
    for names in (["a", "b"], ["c"]):
        comic_chapters.record_pages(drama, comic_chapters.chapter_ref("k" + names[0], "T", "s"), names)
    comic_chapters.record_pages(drama, {**comic_chapters.chapter_ref("k1", "T", "s"), "source": "pic"}, ["a"])
    comic_chapters.set_covers(drama, ["b"], True)
    comic_chapters.replace_pages(drama, ["a", "b"], ["x", "y", "z"])
    manifest = comic_chapters.load(drama)
    assert [c["files"] for c in manifest["chapters"]][0] == ["x", "y", "z"]
    assert manifest["covers"] == []


def test_a_tall_gutter_is_preferred_to_a_thin_one_and_a_forced_cut_takes_the_quietest_row():
    empty = np.zeros(4000, dtype=bool)
    empty[1500:1506] = True
    empty[1800:1860] = True
    cuts, forced = scanlate_panels.gutter_cuts(empty)
    assert 1800 <= cuts[0][1] < 1860
    ink = np.ones(5000)
    ink[1400:1420] = 0.0
    cuts, forced = scanlate_panels.gutter_cuts(np.zeros(5000, dtype=bool), ink=ink)
    assert forced >= 1 and 1400 <= cuts[0][1] < 1420


def test_recut_joins_pages_that_meet_in_dark_flat_black_with_drawing_either_side(monkeypatch):
    import services.webtoon_reslice_service as svc
    black = np.zeros((1400, WIDTH, 3), dtype=np.uint8)
    black[650:690, 20:80] = 255       # caption lines either side of the seam
    black[710:750, 20:80] = 255
    files = {"a.png": _png(black[:700]), "b.png": _png(black[700:]), "c.png": _png(black[700:])}
    monkeypatch.setattr(svc, "_read", lambda drama_id, page: files[page["filename"]])
    pages = [{"filename": name} for name in files]
    assert svc._joined_runs(1, pages, set()) == [pages[:2]]


def test_a_forced_cut_keeps_out_of_a_known_region():
    avoid = np.zeros(5000, dtype=bool)
    avoid[1300:1900] = True
    cuts, forced = scanlate_panels.gutter_cuts(np.zeros(5000, dtype=bool), ink=np.zeros(5000), avoid=avoid)
    assert forced >= 1 and not avoid[cuts[0][1]]


def test_the_two_halves_of_a_split_balloon_count_as_one_known_region(title):
    import db
    import services.webtoon_reslice_service as svc
    pages = db.list_pages(title)[:2]
    db.save_bubbles(pages[0]["id"], [{"x": 10, "y": 600, "w": 50, "h": 100}])
    db.save_bubbles(pages[1]["id"], [{"x": 12, "y": 0, "w": 50, "h": 120}])
    mask = svc._known_regions(pages, [700, 700])
    assert mask[600:820].all() and not mask[500] and not mask[830]


def test_a_flat_band_that_is_not_blank_is_cut_before_a_cut_is_forced_and_a_short_one_is_not():
    calm = np.zeros(2500, dtype=bool)
    calm[1700:1760] = True
    calm[1300:1303] = True
    cuts, forced = scanlate_panels.gutter_cuts(np.zeros(2500, dtype=bool), calm=calm)
    assert forced == 0 and 1700 <= cuts[0][1] < 1760
    cuts, forced = scanlate_panels.gutter_cuts(np.zeros(2500, dtype=bool), calm=np.where(np.arange(2500) < 1303, calm, False))
    assert forced >= 1
    avoid = np.zeros(2500, dtype=bool)
    avoid[1690:1770] = True
    cuts, forced = scanlate_panels.gutter_cuts(np.zeros(2500, dtype=bool), calm=calm, avoid=avoid)
    assert forced >= 1


def test_a_row_lying_along_an_edge_costs_more_than_a_plain_row_of_the_same_ink():
    import services.webtoon_reslice_service as webtoon_reslice_service
    grey = np.full((60, 80), 128, np.uint8)
    grey[30:] = 220
    buffer = io.BytesIO()
    Image.fromarray(grey).save(buffer, "PNG")
    _empty, ink, _calm = webtoon_reslice_service._row_stats(buffer.getvalue())
    assert ink[29] > 0.9 and ink[30] > 0.9 and ink[10] == 0 and ink[50] == 0


def test_a_blank_row_inside_a_known_region_is_no_gutter():
    empty = np.zeros(2500, dtype=bool)
    empty[1580:1620] = True
    empty[1900:1960] = True
    avoid = np.zeros(2500, dtype=bool)
    avoid[1500:1700] = True
    cuts, forced = scanlate_panels.gutter_cuts(empty, avoid=avoid)
    assert forced == 0 and 1900 <= cuts[0][1] < 1960


def test_a_skipped_region_is_still_kept_off_by_the_cut(title):
    import db
    import services.webtoon_reslice_service as svc
    old = db.list_pages(title)
    db.save_bubbles(old[1]["id"], [{"x": 1, "y": 290, "w": 5, "h": 80, "source_text": "sign", "skip": True}])
    mask = svc._known_regions(old[:2], [700, 700])
    assert mask[990:1070].all()


def test_a_recut_removes_the_old_rendered_pictures(title):
    import db
    import services.webtoon_reslice_service as svc
    folder = db.drama_dir(title)
    rendered = []
    for page in db.list_pages(title):
        name = f"rendered_{page['id']}.png"
        with open(os.path.join(folder, name), "wb") as f:
            f.write(b"x")
        db.update_page(page["id"], rendered_filename=name)
        rendered.append(name)
    assert svc.reslice(title, confirm=True)["applied"] is True
    assert not any(os.path.exists(os.path.join(folder, n)) for n in rendered)
