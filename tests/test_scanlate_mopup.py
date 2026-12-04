"""Painting out what an erase left of lettering on flat ground (scanlate_mopup)."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_mopup

BOX = {"x": 10, "y": 10, "w": 120, "h": 100}


def _page(colour=(210, 200, 190)):
    return np.full((140, 160, 3), colour, np.uint8)


def test_leftover_specks_on_flat_ground_are_painted_out():
    page = _page()
    page[40:44, 40:60] = (255, 255, 255)      # a bright ghost stroke
    page[70:75, 90:93] = (20, 30, 40)         # a dark blot
    painted = scanlate_mopup.clean(page, BOX)
    assert painted > 0
    assert int(np.abs(page.astype(int) - _page().astype(int)).max()) <= 3


def test_a_clean_page_is_left_exactly_as_it_is():
    page = _page()
    assert scanlate_mopup.clean(page, BOX) == 0
    assert (page == _page()).all()


def test_a_gradient_is_not_smeared():
    ramp = np.tile(np.linspace(60, 230, 160).astype(np.uint8), (140, 1))
    page = np.stack([ramp] * 3, axis=-1)
    page[40:44, 40:60] = 255
    before = page.copy()
    assert scanlate_mopup.clean(page, BOX) == 0
    assert (page == before).all()


def test_a_large_patch_is_art_and_stays():
    page = _page()
    page[30:70, 30:70] = (20, 20, 20)
    before = page.copy()
    assert scanlate_mopup.clean(page, BOX) == 0
    assert (page == before).all()


def test_only_the_inside_of_a_balloon_is_touched():
    page = _page()
    page[40:44, 40:60] = 255                  # ghost inside
    page[40:44, 100:120] = 0                  # outline-like mark outside the mask
    inside = np.zeros((100, 120), bool)
    inside[10:90, 10:80] = True
    scanlate_mopup.clean(page, BOX, inside)
    assert tuple(page[42, 50]) == (210, 200, 190)
    assert tuple(page[42, 110]) == (0, 0, 0)
