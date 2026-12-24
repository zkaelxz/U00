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
    assert (preview["regions_kept"], preview["regions_lost"]) == (2, 0)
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


def test_a_recut_carries_remove_brush_strokes_and_splits_one_a_cut_runs_through(title):
    import db
    import services.webtoon_reslice_service as svc
    old = db.list_pages(title)
    db.add_erase_marks(old[0]["id"], [{"r": 6, "p": [[50, 100]]}], 0, 300)
    db.add_erase_marks(old[3]["id"], [{"r": 4, "p": [[10, 150], [10, 250]], "m": "restore"}], 0, 300)
    assert svc.reslice(title, confirm=True)["applied"] is True
    pages = db.list_pages(title)
    carried = [db.load_erase_marks(p) for p in pages]
    assert len(pages) == 3 and carried[0] == [{"r": 6, "p": [[50, 100]]}]
    # Old page 4 starts at 2100: the stroke ran from 2250 to 2350, across the cut at 2315.
    top2 = pages[0]["height"]
    assert carried[1] == [{"r": 4, "p": [[10, 2250 - top2]], "m": "restore"}]
    assert carried[2] == [{"r": 4, "p": [[10, 2350 - top2 - pages[1]["height"]]], "m": "restore"}]
