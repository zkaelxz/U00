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


def test_plain_box_with_lettering_near_its_outline_keeps_the_lettering_in_the_erase():
    page = np.full((200, 260), 255, np.uint8)
    cv2.rectangle(page, (4, 4), (255, 195), 0, 4)
    cv2.putText(page, "NO", (30, 120), cv2.FONT_HERSHEY_SIMPLEX, 2.2, 0, 5)
    box = {"x": 0, "y": 0, "w": 260, "h": 200}
    mask = scanlate_balloons.bubble_erase_mask("unused.png", box, image=page)
    assert mask is not None
    lettering = (page < 110)
    lettering[:12] = lettering[-12:] = False
    lettering[:, :12] = lettering[:, -12:] = False
    assert (mask.astype(bool) & lettering).sum() >= 0.95 * lettering.sum()
