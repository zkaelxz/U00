"""Lettering across the edge between two flat colours, and light lettering on a dark bar."""
import numpy as np
import pytest
from PIL import Image

from scanlate import scanlate_art_text, scanlate_ink, scanlate_render, scanlate_text_mask
from scanlate.scanlate_flat_tone import fill_two_colours

cv2 = pytest.importorskip("cv2")

PINK, CREAM, INK = (184, 190, 238), (235, 250, 254), (20, 0, 60)
SIGN = {"x": 30, "y": 60, "w": 240, "h": 70, "kind": "bubble"}


def _sign(left=PINK, right=CREAM, tongue=True):
    """(page, lettering mask, page without the lettering): a sign of two colours, a tongue hanging over its text."""
    clean = np.full((190, 300, 3), left, np.uint8)
    clean[:, 150:] = right
    cv2.line(clean, (0, 40), (299, 40), INK, 3)
    if tongue:
        cv2.ellipse(clean, (110, 42), (10, 26), 0, 0, 180, (140, 100, 210), -1)
        cv2.ellipse(clean, (110, 42), (10, 26), 0, 0, 180, INK, 2)
    page, letters = clean.copy(), np.zeros(clean.shape[:2], np.uint8)
    for canvas, colour in ((page, (0, 0, 0)), (letters, 255)):
        cv2.putText(canvas, "HOHOHO HOHO", (45, 105), cv2.FONT_HERSHEY_SIMPLEX, 1.0, colour, 4)
    return page, letters > 0, clean


def test_lettering_across_two_flat_colours_is_painted_out_in_them_and_the_tongue_stays():
    page, letters, clean = _sign()
    assert scanlate_text_mask.erase_region(page, SIGN, letters)
    off = np.abs(page.astype(int) - clean).max(axis=2)
    assert (off[:, :140] <= 3).all()      # the tongue over the lettering included
    assert (off[:, 160:] <= 3).all()
    seen = page[60:130, 140:160].reshape(-1, 3).astype(int)
    assert (seen.min(axis=0) >= np.minimum(PINK, CREAM) - 3).all()  # no dark line where the colours meet


def test_a_ground_that_fades_is_not_taken_for_two_colours():
    roi = np.zeros((100, 200, 3), np.uint8)
    roi[:] = np.linspace(120, 250, 200).astype(np.uint8)[None, :, None]
    erase = np.zeros((100, 200), bool)
    erase[30:70, 30:170] = True
    filled, left = fill_two_colours(roi, erase, erase)
    assert filled is roi and left is erase


def _headline(bar, letters_colour, paper=250):
    page = np.full((200, 400, 3), paper, np.uint8)
    cv2.rectangle(page, (0, 80), (399, 120), (bar,) * 3, -1)
    letters = np.zeros((200, 400), np.uint8)
    for canvas, colour in ((page, (letters_colour,) * 3), (letters, 255)):
        cv2.putText(canvas, "HOHOHO", (70, 112), cv2.FONT_HERSHEY_SIMPLEX, 1.1, colour, 4)
    return page, letters > 0


BAR = {"x": 40, "y": 60, "w": 280, "h": 85, "kind": "caption"}


@pytest.mark.parametrize("bar, letters, paper, expected", [
    (15, 250, 250, True),     # a headline on its bar
    (250, 10, 250, False),    # dark letters on paper
    (15, 250, 15, False)])    # light letters on dark art
def test_only_light_letters_on_a_dark_bar_on_paper_are_a_headline(bar, letters, paper, expected):
    page, mask = _headline(bar, letters, paper)
    assert (scanlate_art_text.headline_on_bar(page, BAR, mask) is not None) is expected


def test_a_headline_keeps_its_bar():
    page, mask = _headline(15, 250)
    region = {**BAR, "translated_text": "MISSING", "source_text": "HOHOHO", "font_size": 20}
    read = scanlate_render._read_lettering("page.png", page, [region], False, None, mask)
    assert not read.captions
    (sign,) = read.balloons
    assert sign["kind"] == "sign" and sign["y"] >= 80 and sign["y"] + sign["h"] <= 121  # no paper above or below


def test_a_headline_on_a_slanted_bar_is_lettered_white():
    page, mask = _headline(15, 250)
    turn = cv2.getRotationMatrix2D((200, 100), 14, 1.0)
    page = cv2.warpAffine(page, turn, (400, 200), borderValue=(250, 250, 250))
    mask = cv2.warpAffine(mask.astype(np.uint8), turn, (400, 200)) > 0
    sign = scanlate_art_text.headline_on_bar(page, {**BAR, "y": 30, "h": 140}, mask)
    assert sign is not None
    assert scanlate_ink._text_fill(Image.fromarray(page), sign) == (255, 255, 255)
