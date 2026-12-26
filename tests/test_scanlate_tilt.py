"""Tilted original lettering: the angle is read from the ink and the English follows it."""

import math

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
from PIL import Image, ImageDraw

from scanlate import scanlate_tilt
from scanlate.scanlate_text_layout import render_text_in_box

BOX = {"x": 20, "y": 20, "w": 200, "h": 160}


def _page_with_blocks(angle, count=4, size=22, gap=34):
    """White page with `count` dark squares in a line through the box centre at `angle`."""
    page = np.full((200, 240, 3), 255, np.uint8)
    cx, cy = 120, 100
    for i in range(count):
        d = (i - (count - 1) / 2) * gap
        x, y = int(cx + d * math.cos(math.radians(angle))), int(cy + d * math.sin(math.radians(angle)))
        page[y - size // 2:y + size // 2, x - size // 2:x + size // 2] = 20
    return page


@pytest.mark.parametrize("angle", [-30, -12, 12, 30])
def test_tilted_single_line_is_measured(angle):
    assert scanlate_tilt.estimate_text_angle(_page_with_blocks(angle), BOX) == pytest.approx(angle, abs=4)


@pytest.mark.parametrize("source, tilted", [("?", False), ("え ?", False), ("こっち", True), ("", True)])
def test_one_or_two_characters_have_no_angle_of_their_own(source, tilted):
    box = {**BOX, "source_text": source}
    assert bool(scanlate_tilt.estimate_text_angle(_page_with_blocks(30), box)) is tilted


def test_level_line_has_no_angle():
    assert scanlate_tilt.estimate_text_angle(_page_with_blocks(7), BOX) == 0.0


def test_vertical_column_has_no_angle():
    assert scanlate_tilt.estimate_text_angle(_page_with_blocks(85), BOX) == 0.0


def test_staggered_level_lines_have_no_angle():
    """Two level lines, the second indented, read as a slanted blob to a plain axis fit."""
    page = np.full((200, 240, 3), 255, np.uint8)
    for col in range(30, 190, 30):
        page[60:84, col:col + 22] = 20
    for col in range(60, 210, 30):
        page[110:134, col:col + 22] = 20
    assert scanlate_tilt.estimate_text_angle(page, BOX) == 0.0


def test_tilted_line_cut_tight_by_the_box_is_still_measured():
    page = _page_with_blocks(25)
    ys, xs = np.nonzero(page[:, :, 0] < 128)
    tight = {"x": int(xs.min()), "y": int(ys.min()), "w": int(xs.max() - xs.min() + 1),
             "h": int(ys.max() - ys.min() + 1)}
    assert scanlate_tilt.estimate_text_angle(page, tight) == pytest.approx(25, abs=4)


def test_long_mark_along_the_box_edge_is_not_lettering():
    page = _page_with_blocks(25)
    page[190:198, :] = 20
    assert scanlate_tilt.estimate_text_angle(page, BOX) == pytest.approx(25, abs=4)


def test_two_parallel_tilted_lines_are_measured():
    page = np.full((200, 240, 3), 255, np.uint8)
    for shift in (-35, 35):
        for i in range(4):
            d = (i - 1.5) * 30
            x = int(120 + d * math.cos(math.radians(22)) - shift * math.sin(math.radians(22)))
            y = int(100 + d * math.sin(math.radians(22)) + shift * math.cos(math.radians(22)))
            page[y - 9:y + 9, x - 9:x + 9] = 20
    assert scanlate_tilt.estimate_text_angle(page, BOX) == pytest.approx(22, abs=4)


def test_block_of_several_lines_has_no_angle():
    page = np.full((200, 240, 3), 255, np.uint8)
    for row in (60, 100, 140):
        for col in (70, 110, 150):
            page[row - 10:row + 10, col - 10:col + 10] = 20
    assert scanlate_tilt.estimate_text_angle(page, BOX) == 0.0


def _draw(text):
    def draw_text(target, box, size, mask):
        render_text_in_box(target, box, text, font_size=size, fill=(0, 0, 0), mask=mask)
    return draw_text


def test_tilted_text_is_drawn_at_the_angle():
    page = Image.new("RGB", (240, 200), (255, 255, 255))
    assert scanlate_tilt.draw_tilted(page, BOX, None, 20.0, 30, _draw("Education"))
    ys, xs = np.nonzero(np.asarray(page.convert("L")) < 128)
    axis = np.linalg.eigh(np.cov(np.vstack([xs, ys])))[1][:, 1]
    assert (math.degrees(math.atan2(axis[1], axis[0])) + 90) % 180 - 90 == pytest.approx(20, abs=5)


def test_text_that_would_leave_the_balloon_is_left_to_the_level_layout():
    page = Image.new("RGB", (240, 200), (255, 255, 255))
    before = np.asarray(page).copy()
    narrow = np.zeros((BOX["h"], BOX["w"]), bool)
    narrow[70:90, :] = True
    assert not scanlate_tilt.draw_tilted(page, BOX, narrow, 40.0, 30, _draw("Education"))
    assert (np.asarray(page) == before).all()


def test_light_text_keeps_its_colour_when_tilted():
    page = Image.new("RGB", (240, 200), (0, 0, 0))
    draw_text = lambda target, box, size, mask: render_text_in_box(
        target, box, "Hello", font_size=size, fill=(255, 255, 255), mask=mask)
    assert scanlate_tilt.draw_tilted(page, BOX, None, -15.0, 30, draw_text)
    assert np.asarray(page).max() == 255


def test_slanted_strip_gets_its_text_on_one_line_by_laying_out_in_its_own_frame():
    """A long thin strip tilted 25 degrees: level layout of its box wraps two lines and
    overflows when turned; laid out along the strip the words stay on one line."""
    box = {"x": 10, "y": 10, "w": 300, "h": 200}
    strip = Image.new("L", (300, 200), 0)
    ImageDraw.Draw(strip).polygon([(0, 20), (260, 140), (260, 190), (0, 70)], fill=255)  # ~25 deg
    mask = np.asarray(strip) > 127
    page = Image.new("RGB", (320, 220), (255, 255, 255))
    assert scanlate_tilt.draw_tilted(page, box, mask, 25.0, 30, _draw("Period of Attendance"))
    ys, xs = np.nonzero(np.asarray(page.convert("L")) < 128)
    assert (xs.max() - xs.min()) > 3 * (ys.max() - ys.min()) / 2
    inside = np.zeros((220, 320), bool)
    inside[10:210, 10:310] = mask
    assert not (~inside[ys, xs]).any()


def test_straight_diagonal_mark_across_level_text_is_not_a_tilt():
    page = np.full((200, 240, 3), 255, np.uint8)
    for col in (80, 120):
        page[88:116, col:col + 24] = 20
    cv2.line(page, (60, 40), (190, 150), (170, 170, 170), 7)
    assert scanlate_tilt.estimate_text_angle(page, BOX) == 0.0


def _page_with_sign_band():
    """A line of white letters on a dark band, under a red rule, as a sign box of 400 x 140."""
    page = np.full((500, 600, 3), 255, np.uint8)
    cv2.rectangle(page, (110, 160), (490, 220), (10, 10, 10), -1)
    for k in range(8):
        cv2.putText(page, "A", (140 + k * 40, 202), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
    cv2.rectangle(page, (180, 112), (420, 115), (0, 0, 220), -1)
    return page, {"x": 100, "y": 100, "w": 400, "h": 140, "kind": "sign", "font_size": 18}


def _rendered(tmp_path, monkeypatch, page, regions):
    from scanlate import scanlate_render
    monkeypatch.setattr(scanlate_render, "lama_ml_weights_cached", lambda: False)
    monkeypatch.setattr("scanlate.scanlate_inpaint.lama_ml_weights_cached", lambda: False)
    monkeypatch.setenv("BAIHE_HISAM_ERASE", "0")
    source, out = tmp_path / "in.png", tmp_path / "out.png"
    cv2.imwrite(str(source), page)
    scanlate_render.process_page(str(source), regions, str(out))
    return cv2.imread(str(out))


@pytest.mark.parametrize("cut_by", ["rule", "neighbour", "page edge"])
def test_a_sign_whose_box_was_cut_after_its_band_was_read_still_renders(tmp_path, monkeypatch, cut_by):
    """The band kept the size of the uncut box, and laying the text out stopped the whole page."""
    from scanlate import scanlate_render
    page, sign = _page_with_sign_band()
    regions = [dict(sign, translated_text="THIS IS A VERY LONG NOTICE " * 12)]
    if cut_by == "neighbour":
        page[112:116] = 255
        regions.append({"x": 300, "y": 225, "w": 120, "h": 90, "kind": "sign", "font_size": 18, "translated_text": "Hi"})
    elif cut_by == "page edge":
        page, regions[0] = page[:, 110:], dict(regions[0], x=-10)
    lines = scanlate_render._tilts_and_lines(page, regions)[1]
    assert lines[0] is not None
    out = _rendered(tmp_path, monkeypatch, page, regions)
    assert (out != page).any()


def test_a_box_too_low_for_the_gap_beside_its_rule_is_not_cut():
    """The cut left it a negative height, which stopped the whole page."""
    from scanlate import scanlate_art_text
    page = np.full((60, 500, 3), 255, np.uint8)
    page[22:28, 60:440] = (0, 0, 220)
    box = {"x": 40, "y": 20, "w": 420, "h": 14}
    assert scanlate_art_text.between_rules(page, box) == box


def test_a_strip_is_moved_with_the_box_it_was_read_in():
    from scanlate import scanlate_render
    strip = np.zeros((40, 90), bool)  # read in a box that starts 10 px left of the page
    strip[10:20, 30:60] = True
    box, room = {"x": -10, "y": 5, "w": 100, "h": 40}, {"x": 20, "y": 10, "w": 50, "h": 20}
    (fitted, angle, size), = scanlate_render._strips_in_rooms([(strip, 3.0, 12)], [box], [room])
    assert (fitted.shape, angle, size) == ((20, 50), 3.0, 12)
    ys, xs = np.nonzero(fitted)
    assert (ys.min(), ys.max(), xs.min(), xs.max()) == (5, 14, 10, 39)
    assert scanlate_render._strips_in_rooms([(strip, 3.0, 12), None], [box, box], [dict(room, y=26), room]) == [None, None]


def test_vertical_lettering_is_set_level_even_when_its_ink_scores_a_slant():
    from scanlate import scanlate_render
    page = _page_with_blocks(25)
    box = dict(BOX, orientation="vertical")
    assert scanlate_render._tilts_and_lines(page, [box])[0] == [0.0]
    assert scanlate_render._tilts_and_lines(page, [dict(BOX)])[0][0] != 0.0


def test_a_boxs_own_tilt_replaces_the_read_angle_and_zero_means_level():
    from scanlate import scanlate_render
    page = _page_with_blocks(25)
    read = scanlate_render._tilts_and_lines(page, [dict(BOX)])[0][0]
    assert read != 0.0
    assert scanlate_render._tilts_and_lines(page, [dict(BOX, tilt=-10.0)])[0] == [-10.0]
    assert scanlate_render._tilts_and_lines(page, [dict(BOX, tilt=0.0)])[0] == [0.0]
    # A box without a tilt reads its angle exactly as before.
    assert scanlate_render._tilts_and_lines(page, [dict(BOX, tilt=None)])[0] == [read]


def test_a_sign_with_its_own_tilt_skips_the_band_reading():
    from scanlate import scanlate_render
    page = _page_with_blocks(25)
    angles, lines = scanlate_render._tilts_and_lines(page, [dict(BOX, kind="sign", tilt=5.0)])
    assert (angles, lines) == ([5.0], [None])


def test_a_slanted_thought_is_set_as_tall_as_slanted_speech():
    def height(kind, face):
        page = Image.new("RGB", (460, 340), "white")
        box = {"x": 20, "y": 20, "w": 420, "h": 300, "kind": kind}
        assert scanlate_tilt.draw_tilted(
            page, box, np.ones((300, 420), bool), 20, 34,
            lambda target, b, size, mask: render_text_in_box(target, b, "HELLO", font_size=size, font_category=face, mask=mask))
        level = np.asarray(page.convert("L").rotate(20, fillcolor=255)) < 128
        return int(np.ptp(np.flatnonzero(level.sum(axis=1) > 6)))
    assert abs(height("thought", "regular") - height("bubble", "bold")) <= 1
