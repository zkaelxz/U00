"""A dark balloon with a light outline, boxed tightly round its lettering, is a balloon, not a sign or effect. Made-up pages."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate.scanlate_balloons import classify_text_regions
from scanlate.scanlate_regions import flag_outlineless_guesses, reclassify_wordy_sfx

TEXT_BOX = {"x": 280, "y": 300, "w": 240, "h": 110}


def _dark_balloon(inside=8):
    page = np.zeros((700, 760, 3), np.uint8)
    cv2.ellipse(page, (380, 350), (170, 150), 0, 0, 360, (255, 255, 255), 5)
    cv2.ellipse(page, (380, 350), (165, 145), 0, 0, 360, (inside,) * 3, -1)
    for text, at in (("WHAT IS IT", (290, 340)), ("COACHMAN", (290, 390))):
        cv2.putText(page, text, at, cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
    return page


def _kind(page, box, tmp_path):
    path = str(tmp_path / "page.png")
    cv2.imwrite(path, page)
    return classify_text_regions(path, [dict(box)], image=page)[0]["kind"]


@pytest.mark.parametrize("inside", [8, 30])
def test_lettering_boxed_inside_a_near_black_outlined_balloon_is_a_bubble(tmp_path, inside):
    assert _kind(_dark_balloon(inside), TEXT_BOX, tmp_path) == "bubble"


def test_the_same_lettering_without_an_outline_stays_an_effect(tmp_path):
    page = np.zeros((700, 760, 3), np.uint8)
    cv2.putText(page, "WHAT IS IT", (290, 340), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
    assert _kind(page, dict(TEXT_BOX, h=60), tmp_path) == "sfx"


def test_an_outlined_letter_is_not_taken_for_a_balloon(tmp_path):
    page = np.zeros((700, 760, 3), np.uint8)
    cv2.putText(page, "O", (250, 500), cv2.FONT_HERSHEY_SIMPLEX, 12, (255, 255, 255), 14)
    assert _kind(page, {"x": 330, "y": 250, "w": 120, "h": 120}, tmp_path) != "bubble"


def test_a_korean_sentence_in_a_dark_balloon_is_not_turned_into_a_sign(tmp_path):
    kind = _kind(_dark_balloon(), TEXT_BOX, tmp_path)
    region = {"kind": kind, "source_text": "무슨 일이지,\n마부"}
    assert reclassify_wordy_sfx([region]) == 0
    assert region["kind"] == "bubble"


def test_an_unsure_box_in_a_dark_outlined_balloon_is_not_skipped():
    gray = cv2.cvtColor(_dark_balloon(), cv2.COLOR_BGR2GRAY)
    regions = [dict(TEXT_BOX, kind="bubble", confidence=0.4)]
    assert flag_outlineless_guesses(regions, gray) == 0


def _stacked_page(white_beside=False):
    """A 760x2200 page, the shape of two pages grabbed together, with a dark balloon near the bottom."""
    page = np.full((2200, 760, 3), 30, np.uint8)
    if white_beside:
        page[1700:2100, 0:210] = 255
    cv2.ellipse(page, (380, 2000), (172, 150), 0, 0, 360, (255, 255, 255), 4)
    cv2.ellipse(page, (380, 2000), (168, 146), 0, 0, 360, (6, 6, 6), -1)
    cv2.fillPoly(page, [np.array([[330, 2140], [300, 2195], [380, 2145]])], (255, 255, 255))
    cv2.putText(page, "WHAT IS IT", (300, 1990), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    cv2.putText(page, "COACHMAN", (300, 2035), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    return page


# The text box of a balloon read off a real page overhangs its outline by a few pixels.
OVERHANGING_BOX = {"x": 200 - 6, "y": 1850 - 7, "w": 341 + 6 + 4, "h": 300}


@pytest.mark.parametrize("white_beside", [False, True])
def test_a_box_overhanging_the_outline_still_finds_its_balloon_on_a_stacked_page(tmp_path, white_beside):
    assert _kind(_stacked_page(white_beside), OVERHANGING_BOX, tmp_path) == "bubble"


def test_a_dark_patch_of_art_without_a_light_outline_is_not_a_balloon(tmp_path):
    page = np.full((2200, 760, 3), 90, np.uint8)
    cv2.ellipse(page, (380, 2000), (168, 146), 0, 0, 360, (6, 6, 6), -1)
    cv2.putText(page, "WHAT IS IT", (300, 2000), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    assert _kind(page, OVERHANGING_BOX, tmp_path) != "bubble"


def _gapped_balloon(gap=7):
    """The stacked-page balloon with small breaks in its thin outline, through which its dark
    inside joins the dark page, as on real scans."""
    page = _stacked_page()
    for angle in range(0, 360, 45):
        x = int(380 + 170 * np.cos(np.radians(angle)))
        y = int(2000 + 148 * np.sin(np.radians(angle)))
        cv2.circle(page, (x, y), gap // 2 + 1, (30, 30, 30), -1)
    return page


def test_a_balloon_whose_thin_outline_has_gaps_is_still_found(tmp_path):
    assert _kind(_gapped_balloon(), OVERHANGING_BOX, tmp_path) == "bubble"


def test_a_dark_patch_with_gaps_and_no_outline_is_still_not_a_balloon(tmp_path):
    page = _gapped_balloon()
    cv2.ellipse(page, (380, 2000), (172, 150), 0, 0, 360, (30, 30, 30), 8)
    assert _kind(page, OVERHANGING_BOX, tmp_path) != "bubble"


def test_a_dark_grey_inside_above_the_near_black_gate_is_not_found_by_the_outline_check(tmp_path):
    assert _kind(_dark_balloon(inside=50), TEXT_BOX, tmp_path) != "bubble"


def _erased(page, box, tmp_path):
    from scanlate.scanlate_render import erase_lettering

    path = str(tmp_path / "page.png")
    cv2.imwrite(path, page)
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    out = page.copy()
    erase_lettering(path, dict(box, kind="bubble"), out, gray)
    return out


def test_a_near_black_balloon_is_erased_to_a_flat_tone_and_its_outline_is_untouched(tmp_path):
    page = _stacked_page()
    out = _erased(page, OVERHANGING_BOX, tmp_path)
    letters = np.zeros(page.shape[:2], bool)
    letters[1960:2045, 295:480] = True
    assert (cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)[letters] > 200).any()
    assert int(out[letters].max()) <= 12
    ring = np.zeros(page.shape[:2], np.uint8)
    cv2.ellipse(ring, (380, 2000), (170, 148), 0, 0, 360, 1, 12)
    tail = np.zeros(page.shape[:2], np.uint8)
    cv2.fillPoly(tail, [np.array([[330, 2140], [300, 2195], [380, 2145]])], 1)
    untouched = (ring > 0) | (tail > 0)
    assert np.array_equal(out[untouched], page[untouched])


def test_a_balloon_that_is_not_near_black_keeps_the_usual_erase(tmp_path):
    from scanlate.scanlate_render import _flat_erase_dark_balloon

    page = np.full((300, 400, 3), 240, np.uint8)
    cv2.putText(page, "HELLO", (100, 150), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 3)
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    assert _flat_erase_dark_balloon(page, gray, {"x": 60, "y": 90, "w": 280, "h": 100}) is False
