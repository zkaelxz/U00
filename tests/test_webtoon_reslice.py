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

import comic_chapters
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
    db.save_bubbles(old[1]["id"], [{"x": 1, "y": 1, "w": 5, "h": 5, "source_text": "a"}])
    result = svc.reslice(title, confirm=True)
    assert result["applied"] is True
    pages = db.list_pages(title)
    assert len(pages) == 3
    assert sum(p["height"] for p in pages) == 3200
    top = 0
    for page in pages[:-1]:
        top += page["height"]
        assert 1000 <= top <= 1050 or 2300 <= top <= 2330
    assert [p["idx"] for p in pages] == sorted(p["idx"] for p in pages)
    assert not {p["id"] for p in old} & {p["id"] for p in pages}
    assert all(db.load_bubbles(p["id"]) == [] for p in pages)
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
