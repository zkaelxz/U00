"""A dark balloon with a light outline, boxed tightly round its lettering, is a balloon, not a sign or effect. Made-up pages."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate.scanlate_balloons import classify_text_regions
from scanlate.scanlate_regions import reclassify_wordy_sfx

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
    region = classify_text_regions("", [dict(TEXT_BOX, label="text_free", confidence=0.4)], image=_dark_balloon())[0]
    assert (region["kind"], region["kind_rule"]) == ("bubble", "outlined_dark") and not region.get("skip")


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


def test_a_balloon_fading_from_near_black_to_grey_is_a_bubble(tmp_path):
    assert _kind(_gradient_balloon(), GRADIENT_BOX, tmp_path) == "bubble"


def test_a_uneven_patch_with_a_near_black_end_is_not_a_balloon(tmp_path):
    assert _kind(_gradient_balloon(uneven=True), GRADIENT_BOX, tmp_path) != "bubble"


def test_a_fading_balloon_keeps_its_fade_where_the_lettering_was(tmp_path):
    page = _gradient_balloon()
    out = _erased(page, GRADIENT_BOX, tmp_path)
    top, bottom = out[135:140, 150:250], out[215:220, 150:250]
    assert abs(float(top.mean()) - (8 + (137 - 80) * 0.5)) < 6
    assert float(bottom.mean()) > float(top.mean()) + 20
    word = out[150:190, 150:250]
    assert int(word.max()) < 140


def test_the_pale_end_of_a_fade_is_not_taken_for_lettering(tmp_path):
    page = _gradient_balloon()
    for row in range(80, 300):
        mask = np.zeros(page.shape[:2], np.uint8)
        cv2.ellipse(mask, (200, 190), (118, 108), 0, 0, 360, 255, -1)
        page[row][mask[row] > 0] = int(8 + (row - 80) * 0.8)
    cv2.putText(page, "WHAT", (150, 180), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    out = _erased(page, GRADIENT_BOX, tmp_path)
    below = (slice(230, 270), slice(150, 250))
    assert np.abs(out[below].astype(int) - page[below].astype(int)).max() <= 3
    assert int(out[150:190, 150:250].max()) < 120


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


def _white_balloon_on_a_black_panel():
    page = np.full((400, 500, 3), 255, np.uint8)
    cv2.rectangle(page, (40, 40), (340, 360), (0, 0, 0), -1)
    cv2.ellipse(page, (150, 200), (55, 100), 0, 0, 360, (255, 255, 255), -1)
    for i, line in enumerate(("WHY", "ARE", "YOU")):
        cv2.putText(page, line, (115, 160 + 45 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    return page


WHITE_BALLOON_BOX = {"x": 93, "y": 98, "w": 115, "h": 205}


def test_a_white_balloon_on_a_black_panel_keeps_its_paper_when_erased(tmp_path):
    page = _white_balloon_on_a_black_panel()
    out = _erased(page, WHITE_BALLOON_BOX, tmp_path)
    assert (page[130:270, 130:170] < 60).any()
    assert int(out[130:270, 130:170].min()) > 200
    assert np.array_equal(out[:, 215:], page[:, 215:])


LOOSE_BOX = {"x": 150, "y": 95, "w": 350, "h": 310}


def _dark_balloon_on_a_white_page():
    page = np.full((1200, 1200, 3), 255, np.uint8)
    cv2.ellipse(page, (300, 250), (150, 130), 0, 0, 360, (0, 0, 0), -1)
    cv2.putText(page, "WHAT", (215, 265), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 5)
    cv2.circle(page, (490, 102), 3, (0, 0, 0), -1)  # a speck in the white margin
    return page


def test_a_dark_balloon_in_a_loose_box_on_a_white_page_is_still_dark(tmp_path):
    out = _erased(_dark_balloon_on_a_white_page(), LOOSE_BOX, tmp_path)
    assert int(out[200:300, 220:380].max()) < 60


def test_text_of_a_detected_dark_balloon_keeps_inside_it_also_when_its_box_is_loose(tmp_path):
    from scanlate import scanlate_render
    gray = cv2.cvtColor(_dark_balloon_on_a_white_page(), cv2.COLOR_BGR2GRAY)
    mask = scanlate_render._layout_mask(str(tmp_path / "p.png"), {**LOOSE_BOX, "kind_rule": "detector"}, gray)
    rows, cols = np.nonzero(mask)
    assert cols.min() + LOOSE_BOX["x"] > 150 and cols.max() + LOOSE_BOX["x"] < 450
    assert rows.min() + LOOSE_BOX["y"] > 120 and rows.max() + LOOSE_BOX["y"] < 380


def test_the_room_in_a_dark_balloon_follows_its_curve_and_leaves_its_tail_out(monkeypatch):
    from scanlate import scanlate_render
    inside = np.zeros((300, 400), np.uint8)
    cv2.ellipse(inside, (150, 150), (100, 80), 0, 0, 360, 1, -1)
    cv2.rectangle(inside, (200, 140), (360, 160), 1, -1)
    monkeypatch.setattr(scanlate_render, "_traced_dark_balloon", lambda *_a: (inside, 0, 0))
    box = {"x": 40, "y": 60, "w": 340, "h": 180, "kind_rule": "detector"}
    room = np.zeros(inside.shape, bool)
    room[60:240, 40:380] = scanlate_render._dark_balloon_layout_mask(np.zeros((300, 400), np.uint8), box)
    assert room[150, 70:230].all() and not room[:, 260:].any()
    assert room[90, 150] and not room[90, 80] and not room[90, 220]


def test_one_heavy_light_glyph_does_not_make_a_dark_balloon_white(tmp_path):
    page = np.full((500, 600, 3), 255, np.uint8)
    cv2.ellipse(page, (300, 265), (150, 130), 0, 0, 360, (0, 0, 0), -1)
    for y in (233, 297):  # an "8": light, mostly solid, with a small hole in each half
        cv2.circle(page, (300, y), 40, (255, 255, 255), -1)
        cv2.circle(page, (300, y), 10, (0, 0, 0), -1)
    out = _erased(page, {"x": 257, "y": 190, "w": 86, "h": 150}, tmp_path)
    assert int(out[200:330, 265:335].max()) < 60


def test_a_box_past_the_page_edge_is_in_no_dark_balloon():
    from scanlate.scanlate_balloons import dark_balloon_inside
    assert dark_balloon_inside(np.zeros((600, 500), np.uint8), 510, 200, 100, 80) is None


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


def test_text_in_a_dark_balloon_is_laid_out_inside_its_outline_not_across_the_box(tmp_path):
    from scanlate import scanlate_render
    page = _stacked_page()
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    mask = scanlate_render._layout_mask(str(tmp_path / "p.png"), dict(OVERHANGING_BOX), gray)
    assert mask is not None and mask.shape == (OVERHANGING_BOX["h"], OVERHANGING_BOX["w"])
    assert not mask[0, 0] and not mask[-1, -1]
    assert mask.sum() < 0.9 * mask.size and mask.any()
    # the balloon's centre is room, its outline is not
    cy, cx = 2000 - OVERHANGING_BOX["y"], 380 - OVERHANGING_BOX["x"]
    assert mask[cy, cx]
    assert not mask[cy, 380 - 172 - OVERHANGING_BOX["x"] + 4]


def _rimmed_balloon():
    """A black balloon with a white rim inside its outline, as a box drawn round the whole balloon sees it. Thick
    lettering reaches the rim and cuts the near-black ground into pieces. Tone dots are the art round it."""
    page = np.full((700, 760, 3), 200, np.uint8)
    page[::6, ::6] = 120
    cv2.ellipse(page, (380, 350), (170, 150), 0, 0, 360, (255, 255, 255), -1)
    cv2.ellipse(page, (380, 350), (170, 150), 0, 0, 360, (0, 0, 0), 3)
    cv2.ellipse(page, (380, 350), (140, 120), 0, 0, 360, (20, 20, 20), -1)
    for text, y in (("WHAT IS", 335), ("COACHMAN", 415)):
        width = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 2.0, 12)[0][0]
        cv2.putText(page, text, (380 - width // 2, y), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (255, 255, 255), 12)
    return page


RIMMED_BALLOON_BOX = {"x": 210, "y": 200, "w": 340, "h": 300}


def _assert_stays_black(tmp_path, page, box, inside_box, letters, ring_axes):
    from scanlate.scanlate_balloons import dark_balloon_inside

    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    assert dark_balloon_inside(gray, box["x"], box["y"], box["w"], box["h"]) is None
    out = _erased(page, box, tmp_path)
    x, y, w, h = inside_box
    assert float(np.median(out[y:y + h, x:x + w])) < 60
    lx, ly, lw, lh = letters
    assert int(out[ly:ly + lh, lx:lx + lw].max()) < 60
    ring = np.zeros(page.shape[:2], np.uint8)
    cv2.ellipse(ring, (380, 350), ring_axes, 0, 0, 360, 1, 10)
    assert np.array_equal(out[ring > 0], page[ring > 0])


def test_a_black_balloon_boxed_with_its_light_rim_stays_black_after_the_erase(tmp_path):
    _assert_stays_black(tmp_path, _rimmed_balloon(), RIMMED_BALLOON_BOX, (260, 290, 240, 130), (330, 300, 100, 100),
                        (167, 147))


def _narrow_balloon_with_thick_lettering():
    """Four rows of lettering heavy enough that, grown by the outline seal, it cuts the near-black ground apart."""
    page = np.full((700, 760, 3), 200, np.uint8)
    page[::6, ::6] = 120
    cv2.ellipse(page, (380, 350), (110, 150), 0, 0, 360, (255, 255, 255), -1)
    cv2.ellipse(page, (380, 350), (110, 150), 0, 0, 360, (0, 0, 0), 3)
    cv2.ellipse(page, (380, 350), (104, 144), 0, 0, 360, (20, 20, 20), -1)
    for i, text in enumerate(("WHAT", "IS", "IT", "NOW")):
        (width, height), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 1.8, 12)
        cv2.putText(page, text, (380 - width // 2, 350 - 114 + i * 76 + height // 2), cv2.FONT_HERSHEY_SIMPLEX,
                    1.8, (255, 255, 255), 12)
    return page


def test_white_lettering_that_cuts_a_black_balloon_in_pieces_is_still_erased_flat(tmp_path):
    _assert_stays_black(tmp_path, _narrow_balloon_with_thick_lettering(), {"x": 306, "y": 211, "w": 148, "h": 277},
                        (330, 280, 100, 130), (340, 290, 80, 110), (107, 147))


def test_the_retry_leaves_dark_art_without_an_outline_to_the_usual_erase():
    from scanlate.scanlate_render import _flat_erase_dark_balloon

    plain = np.full((2200, 760, 3), 90, np.uint8)
    cv2.ellipse(plain, (380, 2000), (168, 146), 0, 0, 360, (6, 6, 6), -1)
    cv2.putText(plain, "WHAT IS IT", (300, 2000), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 3)
    for page, box in ((plain, OVERHANGING_BOX), (_gradient_balloon(uneven=True), GRADIENT_BOX)):
        gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
        assert _flat_erase_dark_balloon(page.copy(), gray, dict(box)) is False


def test_haloed_lettering_on_a_narrow_dark_patch_is_erased_to_the_patchs_tone(tmp_path):
    # Thick white halos make the lettering's glow margin cover the whole inside of a narrow patch.
    from scanlate.scanlate_render import _flat_erase_dark_balloon
    from tools import scanlate_bench as bench

    page = bench.make_page(0, "ja", {lang: bench.find_font(lang) for lang in bench.LANGS}, kind="halo")
    path = str(tmp_path / "halo.png")
    page.image.save(path)
    image = cv2.imread(path)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    b = page.balloons[0]
    box = {"x": b.x, "y": b.y, "w": b.w, "h": b.h}
    assert _flat_erase_dark_balloon(image, gray, box) is True
    inside = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)[b.y + 15:b.y + b.h - 15, b.x + 15:b.x + b.w - 15]
    assert abs(float(np.median(inside)) - b.fill) <= 3
    assert int(inside.min()) >= 20 and int(inside.max()) < 80
