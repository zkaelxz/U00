"""The erase also takes the coloured glow that hugs a caption's light lettering."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_glow_erase, scanlate_text_mask as tm

GREY = (110, 110, 110)
PURPLE = (150, 40, 110)   # BGR


def _page_with_glowing_caption(glow_px: int):
    page = np.full((220, 360, 3), GREY, np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (110, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    glow = cv2.dilate(letters, np.ones((2 * glow_px + 1,) * 2, np.uint8)) > 0
    page[glow] = PURPLE
    page[letters > 0] = (255, 255, 255)
    return page, letters > 0, glow


BOX = {"x": 96, "y": 62, "w": 160, "h": 78, "kind": "caption"}


def test_a_glow_wider_than_the_grown_mask_is_erased_with_the_lettering():
    page, letters, glow = _page_with_glowing_caption(16)
    assert tm.erase_region(page, BOX, letters)
    # 9 to 16 px from the letters is glow the plain growth (6 px) does not reach.
    near = cv2.dilate(letters.astype(np.uint8), np.ones((19,) * 2, np.uint8)) > 0
    ring = glow & ~near
    ring[:BOX["y"] - 12], ring[BOX["y"] + BOX["h"] + 12:] = False, False
    ring[:, :BOX["x"] - 12], ring[:, BOX["x"] + BOX["w"] + 12:] = False, False
    assert ring.sum() > 500
    purple_left = (np.abs(page[ring].astype(int) - np.array(PURPLE)).sum(axis=1) < 30).mean()
    assert purple_left < 0.1


def test_a_patch_of_the_same_colour_that_does_not_touch_the_glow_stays():
    page, letters, _ = _page_with_glowing_caption(16)
    page[190:215, 5:60] = PURPLE
    tm.erase_region(page, BOX, letters)
    assert (page[190:215, 5:60] == PURPLE).all()


def test_lettering_without_a_glow_gets_no_extra_erase():
    page = np.full((220, 360, 3), GREY, np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (110, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    page[letters > 0] = (255, 255, 255)
    page[60:70, 100:250] = PURPLE   # a coloured band in the art, not a glow round the letters
    before = page[60:70, 100:250].copy()
    tm.erase_region(page, BOX, letters > 0)
    assert (page[60:70, 100:250] == before).all()


def test_glow_beyond_follows_only_the_glows_hue():
    roi = np.full((60, 60, 3), GREY, np.uint8)
    roi[20:40, 20:40] = PURPLE
    roi[20:40, 40:50] = (40, 150, 40)   # a green mark touching it is not the glow
    found = np.zeros((60, 60), bool)
    found[28:32, 28:32] = True
    extra = scanlate_glow_erase.glow_beyond(roi, found, (110, 40, 150))
    assert extra[25, 25] and not extra[30, 45]
