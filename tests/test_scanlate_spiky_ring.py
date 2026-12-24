"""A shout balloon drawn as a ring of thin spikes round white paper is erased inside the ring only."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_balloons

PAGE_W, PAGE_H = 600, 420
CENTRE = (300, 210)


def _spiky_page():
    page = np.full((PAGE_H, PAGE_W), 255, np.uint8)
    spikes = np.zeros((PAGE_H, PAGE_W), bool)
    for angle in np.arange(0, 360, 4):
        a = np.radians(angle)
        inner = (CENTRE[0] + 190 * np.cos(a), CENTRE[1] + 120 * np.sin(a))
        outer = (CENTRE[0] + 245 * np.cos(a), CENTRE[1] + 160 * np.sin(a))
        layer = np.zeros((PAGE_H, PAGE_W), np.uint8)
        cv2.line(layer, (int(inner[0]), int(inner[1])), (int(outer[0]), int(outer[1])), 1, 2)
        spikes |= layer > 0
    page[spikes] = 0
    cv2.putText(page, "OK", (255, 225), cv2.FONT_HERSHEY_SIMPLEX, 2.5, 0, 6)
    return page, spikes


def test_erase_mask_leaves_the_spike_ring_alone():
    page, spikes = _spiky_page()
    # The detector box takes in the spikes' inner half, as on a real page.
    box = {"x": 70, "y": 70, "w": 460, "h": 280}
    mask = scanlate_balloons.bubble_erase_mask("unused.png", box, image=page)
    assert mask is not None
    local = spikes[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    assert (mask.astype(bool) & local).sum() == 0
    lettering = (page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]] < 128) & ~local
    assert (mask.astype(bool) & lettering).sum() >= 0.95 * lettering.sum()


def test_lettering_close_to_the_spikes_is_still_erased():
    page, spikes = _spiky_page()
    for y in (160, 270):
        (width, _), _ = cv2.getTextSize("MMMMMMM", cv2.FONT_HERSHEY_SIMPLEX, 1.6, 4)
        cv2.putText(page, "MMMMMMM", (CENTRE[0] - width // 2, y), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 0, 4)
    box = {"x": 70, "y": 70, "w": 460, "h": 280}
    mask = scanlate_balloons.bubble_erase_mask("unused.png", box, image=page)
    assert mask is not None
    local = spikes[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    lettering = (page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]] < 128) & ~local
    assert (mask.astype(bool) & lettering).sum() >= 0.99 * lettering.sum()


def _caption(lines, pad, border=3, width=330):
    line_h = 37
    h = 2 * pad + lines * line_h
    page = np.full((h + 2 * border + 40, width + 2 * border + 40), 255, np.uint8)
    cv2.rectangle(page, (20, 20), (20 + width + 2 * border - 1, 20 + h + 2 * border - 1), 0, border)
    for i in range(lines):
        cv2.putText(page, "MMMMMMM", (20 + border + pad, 20 + border + pad + (i + 1) * line_h - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.4, 0, 4)
    # The detector box sits 2 px inside the border's outer edge, so the border is in the box.
    return page, {"x": 22, "y": 22, "w": width + 2 * border - 4, "h": h + 2 * border - 4}


@pytest.mark.parametrize("lines,pad", [(1, 6), (2, 6), (4, 6), (4, 8)])
def test_bordered_caption_keeps_all_its_lettering_in_the_erase(lines, pad):
    page, box = _caption(lines, pad)
    mask = scanlate_balloons.bubble_erase_mask("unused.png", box, image=page)
    assert mask is not None
    inside = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]] < 110
    inside[:7] = inside[-7:] = False
    inside[:, :7] = inside[:, -7:] = False
    assert (mask.astype(bool) & inside).sum() >= 0.99 * inside.sum()
