"""Lettering with a thin white halo on a tone glow over black: found, erased, and nothing else."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_balloons, scanlate_inpaint


def _glow_page(columns=3):
    """Black page, a dithered grey glow, and columns of black bars (strokes) with white halos."""
    page = np.zeros((220, 160), np.uint8)
    cv2.ellipse(page, (60, 110), (55, 100), 0, 0, 360, 200, -1)
    glow = page > 0
    page[::6, ::6] = np.where(glow[::6, ::6], 70, 0)
    strokes = np.zeros_like(page)
    for i in range(columns):
        x = 120 - i * 26
        for y in range(40, 180, 30):
            cv2.rectangle(strokes, (x, y), (x + 6, y + 20), 255, -1)
    halo = cv2.dilate(strokes, np.ones((9, 9), np.uint8))
    page[halo > 0] = 255
    page[strokes > 0] = 0
    return page, strokes


def test_haloed_strokes_are_found():
    page, strokes = _glow_page()
    found = scanlate_balloons.haloed_lettering(page)
    assert found[strokes > 0].all()


def test_glow_edge_without_lettering_is_not_haloed():
    page, _ = _glow_page(columns=0)
    assert not scanlate_balloons.haloed_lettering(page).any()


def test_thick_white_paper_with_a_dark_patch_is_not_haloed():
    page = np.zeros((120, 120), np.uint8)
    page[10:110, 10:110] = 255
    page[40:80, 40:80] = 0
    assert not scanlate_balloons.haloed_lettering(page).any()


def test_balloon_erase_mask_covers_haloed_column_missed_before(tmp_path):
    page, strokes = _glow_page()
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, page)
    box = {"x": 10, "y": 30, "w": 130, "h": 160}
    mask = scanlate_balloons.bubble_erase_mask(path, box)
    assert mask is not None
    assert mask[strokes[30:190, 10:140] > 0].all()


def test_erase_removes_the_strokes_and_their_halo():
    page, strokes = _glow_page()
    bgr = cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)
    box = {"x": 10, "y": 30, "w": 130, "h": 160}
    inside = np.ones((160, 130), bool)
    out = scanlate_inpaint.inpaint_region("", box, image=bgr, inside=inside, backend="cv")
    gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
    assert (gray[strokes > 0] > 60).all()


def _white_outlined_stripe():
    page = np.full((100, 120), 128, np.uint8)
    page[30:50, 20:100] = 255
    page[34:46, 24:96] = 0
    return page


def test_haloed_patch_far_from_the_balloon_is_left_alone():
    page = _white_outlined_stripe()
    assert scanlate_balloons.haloed_lettering(page).any()
    near = np.zeros(page.shape, bool)
    near[80:, :] = True
    assert not scanlate_balloons.haloed_lettering(page, near).any()


def test_haloed_patch_beside_the_balloon_is_found():
    page = _white_outlined_stripe()
    near = np.zeros(page.shape, bool)
    near[40:60, :] = True
    assert scanlate_balloons.haloed_lettering(page, near).any()
