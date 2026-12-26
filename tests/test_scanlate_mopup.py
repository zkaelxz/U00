"""Painting out what an erase left of lettering on flat ground (scanlate_mopup)."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_mopup

BOX = {"x": 10, "y": 10, "w": 120, "h": 100}
GROUND = (210, 200, 190)


def _page():
    return np.full((140, 160, 3), GROUND, np.uint8)


def _erased(leftover_slices, extra=None):
    """(before, after): a stroke the erase painted out, with `leftover_slices` still on the page after it."""
    before = _page()
    before[50:60, 40:100] = (20, 20, 20)
    for rows, cols, colour in leftover_slices:
        before[rows, cols] = colour
    if extra:
        extra(before)
    after = before.copy()
    after[50:60, 40:100] = GROUND                      # the erase
    return before, after


def _clean(before, after, box=BOX, inside=None):
    return scanlate_mopup.clean(after, box, scanlate_mopup.box_pixels(before, box), inside)


def test_leftover_specks_near_the_erase_are_painted_out():
    before, after = _erased([(slice(44, 48), slice(40, 60), (255, 255, 255)),
                             (slice(64, 68), slice(80, 83), (20, 30, 40))])
    assert _clean(before, after) > 0
    assert int(np.abs(after.astype(int) - _page().astype(int)).max()) <= 3


def test_nothing_is_painted_when_the_erase_changed_nothing():
    page = _page()
    page[44:48, 40:60] = 255
    kept = page.copy()
    assert _clean(page, page) == 0
    assert (page == kept).all()


def test_a_speck_far_from_the_erase_is_left_alone():
    before, after = _erased([(slice(100, 104), slice(40, 60), (255, 255, 255))])
    kept = after.copy()
    assert _clean(before, after) == 0
    assert (after == kept).all()


def test_a_gradient_is_not_smeared():
    ramp = np.stack([np.tile(np.linspace(60, 230, 160).astype(np.uint8), (140, 1))] * 3, axis=-1)
    before = ramp.copy()
    before[50:60, 40:100] = 20
    before[44:48, 40:60] = 255
    after = before.copy()
    after[50:60, 40:100] = ramp[50:60, 40:100]
    kept = after.copy()
    assert _clean(before, after) == 0
    assert (after == kept).all()


def test_a_large_patch_is_art_and_stays():
    before, after = _erased([(slice(30, 70), slice(100, 125), (20, 20, 20))])
    kept = after.copy()
    assert _clean(before, after) == 0
    assert (after == kept).all()


def test_only_the_inside_of_a_balloon_is_touched():
    before, after = _erased([(slice(44, 48), slice(40, 60), (255, 255, 255)),
                             (slice(44, 48), slice(100, 120), (0, 0, 0))])
    inside = np.zeros((100, 120), bool)
    inside[10:90, 10:80] = True
    _clean(before, after, inside=inside)
    assert tuple(after[46, 50]) == GROUND
    assert tuple(after[46, 110]) == (0, 0, 0)


def test_a_patch_reaching_the_box_edge_is_the_page_beyond_not_a_ghost():
    def corner(page):
        page[10:30, 10:40] = (255, 255, 255)           # runs on past the box's top-left corner
    before, after = _erased([], extra=corner)
    kept = after.copy()
    assert _clean(before, after) == 0
    assert (after == kept).all()


def test_a_drawn_line_the_erase_did_not_touch_keeps_its_ink():
    before, after = _erased([(slice(64, 67), slice(40, 80), (20, 20, 20))])
    kept = after.copy()
    assert _clean(before, after) == 0
    assert (after == kept).all()


def test_a_long_leftover_the_erase_half_painted_is_still_cleaned():
    before, after = _erased([(slice(64, 68), slice(40, 80), (20, 20, 20))])
    after[64:68, 40:80] = (150, 140, 130)              # a ghost: changed by the erase, but not gone
    assert _clean(before, after) > 0
    assert int(np.abs(after.astype(int) - _page().astype(int)).max()) <= 3


def test_a_balloon_outline_running_along_its_inside_is_not_cut():
    before, after = _erased([(slice(44, 60), slice(108, 110), (20, 20, 20))])
    inside = np.zeros((100, 120), bool)
    inside[10:90, 10:100] = True                       # ends inside the outline's own ink
    _clean(before, after, inside=inside)
    assert after[44:60, 108:110].max() == 20


def test_a_character_the_erase_missed_is_cleaned_whole():
    before, after = _erased([(slice(60, 66), slice(40, 70), (20, 20, 20))])     # 30 px, over the speck size
    assert _clean(before, after) > 0
    assert int(np.abs(after.astype(int) - _page().astype(int)).max()) <= 3


def test_a_small_drawing_partly_in_reach_of_the_erase_keeps_all_of_itself():
    before, after = _erased([(slice(66, 92), slice(60, 88), (20, 20, 20))])     # hair, 6 px under the lettering
    kept = after.copy()
    assert _clean(before, after) == 0
    assert (after == kept).all()


def test_a_missed_heart_mostly_in_reach_of_the_erase_goes_whole():
    before, after = _erased([(slice(62, 80), slice(60, 78), (20, 20, 20))])     # its tip is out of reach
    assert _clean(before, after) > 0
    assert int(np.abs(after.astype(int) - _page().astype(int)).max()) <= 3
