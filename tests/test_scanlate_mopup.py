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


FAINT_RED = (185, 190, 225)  # nearly the ground's grey, clearly redder


def test_faint_coloured_lettering_is_painted_out_by_its_colour():
    before, after = _erased([(slice(44, 48), slice(40, 60), FAINT_RED)])
    assert _clean(before, after) > 0
    assert int(np.abs(after.astype(int) - _page().astype(int)).max()) <= 3


def test_the_colour_test_can_be_turned_off(monkeypatch):
    from scanlate import scanlate_tuning
    monkeypatch.setattr(scanlate_tuning, "MOPUP_CHROMA_DEVIATION", 0)
    before, after = _erased([(slice(44, 48), slice(40, 60), FAINT_RED)])
    kept = after.copy()
    assert _clean(before, after) == 0
    assert (after == kept).all()


def test_a_grey_ground_with_no_colour_change_is_unaffected_by_the_colour_test(monkeypatch):
    from scanlate import scanlate_tuning
    results = []
    for chroma in (0, scanlate_tuning.MOPUP_CHROMA_DEVIATION):
        monkeypatch.setattr(scanlate_tuning, "MOPUP_CHROMA_DEVIATION", chroma)
        before, after = _erased([(slice(44, 48), slice(40, 60), (255, 255, 255)),
                                 (slice(64, 68), slice(80, 83), (20, 30, 40))])
        _clean(before, after)
        results.append(after.copy())
    assert (results[0] == results[1]).all()
