"""The Hi-SAM text mask reads a tall page in tiles so thin lettering is not shrunk to nothing."""
import numpy as np

from scanlate import scanlate_text_mask as tm


def test_a_page_that_fits_is_one_window():
    assert tm.plan_tiles(1500, 1000) == [(0, 1500, 0, 1000)]
    assert tm.plan_tiles(tm._TILE_PX, tm._TILE_PX) == [(0, tm._TILE_PX, 0, tm._TILE_PX)]


def test_a_tall_page_is_covered_by_overlapping_windows_no_taller_than_a_tile():
    windows = tm.plan_tiles(2918, 1440)
    assert len(windows) == 2
    assert all(y1 - y0 <= tm._TILE_PX and (x0, x1) == (0, 1440) for y0, y1, x0, x1 in windows)
    covered = np.zeros(2918, bool)
    for y0, y1, *_ in windows:
        covered[y0:y1] = True
    assert covered.all()
    assert windows[0][1] - windows[1][0] >= tm._TILE_OVERLAP_PX


def test_every_tile_of_a_very_tall_strip_keeps_the_minimum_scale():
    windows = tm.plan_tiles(9000, 1440)
    assert windows[0][0] == 0 and windows[-1][1] == 9000
    assert all(tm._SIDE / max(y1 - y0, x1 - x0) >= 0.64 for y0, y1, x0, x1 in windows)
    assert all(b[0] < a[1] for a, b in zip(windows, windows[1:]))


def test_the_mask_of_a_tall_page_is_the_union_of_its_tiles(monkeypatch):
    seen = []

    def fake(tile):
        seen.append(tile.shape[:2])
        out = np.zeros(tile.shape[:2], bool)
        out[5, 5] = True  # one lettering pixel at each tile's corner
        return out
    monkeypatch.setattr(tm, "_text_mask_of", fake)
    page = np.zeros((2918, 1440, 3), np.uint8)
    mask = tm.text_mask(page)
    assert mask.shape == (2918, 1440) and len(seen) == 2
    assert mask[5, 5] and mask[2918 - tm._TILE_PX + 5, 5] and int(mask.sum()) == 2


def test_a_page_that_fits_is_read_in_one_pass(monkeypatch):
    calls = []
    monkeypatch.setattr(tm, "_text_mask_of", lambda tile: calls.append(1) or np.ones(tile.shape[:2], bool))
    assert tm.text_mask(np.zeros((1400, 900, 3), np.uint8)).all() and calls == [1]

