"""A near-black outlined balloon is erased to a flat tone inside its outline. Made-up pages."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")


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


def _gradient_balloon(uneven=False):
    """A balloon that fades from near black at the top to grey at the bottom, with a light outline."""
    page = np.full((500, 400, 3), 25, np.uint8)
    cv2.ellipse(page, (200, 190), (122, 112), 0, 0, 360, (255, 255, 255), 5)
    for row in range(80, 300):
        tone = 8 + (row - 80) * 0.5
        line = np.full((400, 3), tone, np.float32)
        if uneven:
            line[::2] = 220 if row % 2 else 10
        mask = np.zeros((500, 400), np.uint8)
        cv2.ellipse(mask, (200, 190), (118, 108), 0, 0, 360, 255, -1)
        page[row][mask[row] > 0] = line[mask[row] > 0].astype(np.uint8)
    cv2.putText(page, "WHAT", (150, 180), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    return page


GRADIENT_BOX = {"x": 80, "y": 80, "w": 240, "h": 220}


def test_a_fading_balloon_keeps_its_fade_where_the_lettering_was(tmp_path):
    page = _gradient_balloon()
    out = _erased(page, GRADIENT_BOX, tmp_path)
    top, bottom = out[135:140, 150:250], out[215:220, 150:250]
    assert abs(float(top.mean()) - (8 + (137 - 80) * 0.5)) < 6
    assert float(bottom.mean()) > float(top.mean()) + 20
    word = out[150:190, 150:250]
    assert int(word.max()) < 140


def _off_white_burst(paper):
    page = np.full((400, 400), 255, np.uint8)
    points = []
    for k in range(28):
        angle, r = np.pi * k / 14, (1.0 if k % 2 == 0 else 0.9)
        points.append((int(200 + 150 * r * np.cos(angle)), int(200 + 150 * r * np.sin(angle))))
    cv2.fillPoly(page, [np.array(points)], paper)
    cv2.polylines(page, [np.array(points)], True, 0, 12)
    cv2.putText(page, "!?", (140, 260), cv2.FONT_HERSHEY_SIMPLEX, 4, 0, 10)
    return page


def test_an_off_white_burst_balloon_with_a_thick_outline_is_not_a_dark_balloon():
    from scanlate.scanlate_balloons import dark_balloon_inside

    assert dark_balloon_inside(_off_white_burst(187), 150, 140, 100, 120) is None


def _balloon_cut_by_the_page_bottom():
    page = np.full((300, 400, 3), 30, np.uint8)
    cv2.ellipse(page, (200, 250), (150, 120), 0, 0, 360, (255, 255, 255), 4)
    cv2.ellipse(page, (200, 250), (146, 116), 0, 0, 360, (6, 6, 6), -1)
    cv2.putText(page, "SHH", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 3)
    return cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)


def test_a_dark_balloon_cut_off_by_the_page_edge_is_still_a_balloon():
    from scanlate.scanlate_balloons import dark_balloon_inside

    assert dark_balloon_inside(_balloon_cut_by_the_page_bottom(), 120, 160, 160, 70) is not None


def test_dark_art_running_off_a_side_that_is_not_the_page_edge_is_still_refused():
    from scanlate.scanlate_balloons import dark_balloon_inside

    page = np.full((400, 400, 3), 30, np.uint8)
    cv2.putText(page, "SHH", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 3)
    assert dark_balloon_inside(cv2.cvtColor(page, cv2.COLOR_BGR2GRAY), 120, 160, 160, 70) is None
