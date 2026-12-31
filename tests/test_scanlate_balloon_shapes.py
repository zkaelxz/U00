"""Text keeps clear of the outline in every balloon shape seen on real pages, drawn here from made-up masks."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
from PIL import Image

from scanlate import scanlate_render, scanlate_text_layout

W, H = 360, 200
BOX = {"x": 0, "y": 0, "w": W, "h": H}
TEXT = "UM... I'M JUST TAKING A RIDE HOME LIKE NORMAL."


def _oval(cx=W // 2, cy=H // 2, rx=170, ry=85):
    mask = np.zeros((H, W), np.uint8)
    cv2.ellipse(mask, (cx, cy), (rx, ry), 0, 0, 360, 1, -1)
    return mask


def _with_tail(mask, points):
    cv2.fillPoly(mask, [np.array(points)], 1)
    return mask


def _spiky_oval():
    """A burst: the oval's outline has small points all round it."""
    mask = _oval(rx=150, ry=75)
    for angle in range(0, 360, 15):
        a = np.radians(angle)
        tip = (int(W // 2 + 170 * np.cos(a)), int(H // 2 + 85 * np.sin(a)))
        base = [(int(W // 2 + 145 * np.cos(a + d)), int(H // 2 + 70 * np.sin(a + d))) for d in (-0.08, 0.08)]
        cv2.fillPoly(mask, [np.array([base[0], tip, base[1]])], 1)
    return mask


SHAPES = {
    "plain oval": lambda: _oval(),
    "oval with tail": lambda: _with_tail(_oval(), [[150, 160], [190, 160], [160, 199]]),
    "black oval with tail": lambda: _with_tail(_oval(rx=160, ry=80), [[150, 155], [190, 155], [165, 199]]),
    "spiky oval": _spiky_oval,
}


def _ink_columns_and_rows(mask, text=TEXT):
    img = Image.new("RGB", (W, H), "white")
    report = {}
    scanlate_text_layout.render_text_in_box(img, BOX, text, font_size=30, mask=mask.astype(bool), report=report)
    ink = np.asarray(img.convert("L")) < 128
    return ink, report["size"]


@pytest.mark.parametrize("name", list(SHAPES))
def test_text_stays_inside_the_balloon_shape_with_room_to_spare(name):
    mask = SHAPES[name]().astype(bool)
    ink, size = _ink_columns_and_rows(mask)
    inside = cv2.erode(mask.astype(np.uint8), np.ones((3, 3), np.uint8),
                       iterations=max(2, int(0.08 * size))).astype(bool)
    assert ink.any()
    assert not (ink & ~inside).any(), f"{name}: lettering reaches the outline"


def test_the_widest_line_of_a_plain_oval_does_not_touch_its_outline():
    mask = SHAPES["plain oval"]().astype(bool)
    ink, size = _ink_columns_and_rows(mask)
    rows = np.flatnonzero(ink.any(axis=1))
    for y in range(rows.min(), rows.max() + 1):
        cols = np.flatnonzero(mask[y])
        line = np.flatnonzero(ink[y])
        if len(line):
            assert line.min() - cols.min() >= 0.1 * size and cols.max() - line.max() >= 0.1 * size


def test_a_narrow_oval_still_gets_the_comfortable_size_instead_of_the_padded_one():
    from scanlate import scanlate_tuning
    comfort = scanlate_tuning.TYPESET_COMFORT_PX
    mask = _oval(rx=60, ry=40).astype(bool)
    img = Image.new("RGB", (W, H), "white")
    report = {}
    scanlate_text_layout.render_text_in_box(img, BOX, "Honest!! Really now", font_size=comfort, mask=mask,
                                            report=report)
    assert report["size"] >= comfort - 1


def test_two_separate_balloons_close_together_are_laid_out_on_their_own_masks():
    left, right = _oval(cx=95, rx=80, ry=70).astype(bool), _oval(cx=265, rx=80, ry=70).astype(bool)
    assert not (left & right).any()
    for mask in (left, right):
        ink, _ = _ink_columns_and_rows(mask, "Are you serious right now?")
        assert not (ink & ~mask).any()


def test_text_without_an_outline_is_set_in_its_box_as_before():
    img = Image.new("RGB", (W, H), "white")
    scanlate_text_layout.render_text_in_box(img, {"x": 100, "y": 20, "w": 90, "h": 160},
                                            "Please tell me why", font_size=26)
    ink = np.asarray(img.convert("L")) < 128
    assert ink.any() and not ink[:, :100].any() and not ink[:, 190:].any()


def test_a_cover_with_no_balloons_is_left_as_drawn(tmp_path):
    page = Image.new("RGB", (W, H), (200, 120, 90))
    src = tmp_path / "cover.png"
    out = tmp_path / "out.png"
    page.save(src)
    scanlate_render.process_page(str(src), [], str(out))
    assert np.array_equal(np.asarray(Image.open(out).convert("RGB")), np.asarray(page))


def _soft_overlapping_balloons():
    """Two soft-edged white balloons that overlap into one white region, text blocks diagonal."""
    img = np.full((300, 400), 70, np.uint8)
    for cx, cy in ((250, 100), (150, 200)):
        cv2.ellipse(img, (cx, cy), (110, 70), 0, 0, 360, 255, -1)
    img = cv2.GaussianBlur(img, (0, 0), 3)
    for x, y in ((205, 80), (105, 180)):
        for row in range(3):
            img[y + row * 22:y + row * 22 + 12, x:x + 90] = 20
    return img


def test_two_overlapping_soft_edged_balloons_keep_their_own_boxes():
    from scanlate import scanlate_box_merge
    boxes = [{"x": 200, "y": 70, "w": 100, "h": 70, "label": "text_bubble", "confidence": 0.5},
             {"x": 100, "y": 170, "w": 100, "h": 70, "label": "text_bubble", "confidence": 0.5}]
    assert len(scanlate_box_merge.merge_fragment_boxes(boxes, _soft_overlapping_balloons())) == 2


def test_a_small_balloon_fused_to_the_bottom_of_a_big_one_is_not_merged_into_it():
    from scanlate import scanlate_box_merge
    img = np.full((460, 260), 80, np.uint8)
    for grow, tone in ((4, 0), (0, 255)):   # one outline round both: the two interiors run into each other
        cv2.ellipse(img, (130, 130), (106 + grow, 121 + grow), 0, 0, 360, tone, -1)
        cv2.ellipse(img, (150, 330), (54 + grow, 90 + grow), 0, 0, 360, tone, -1)
    boxes = [{"x": 20, "y": 5, "w": 220, "h": 250, "label": "bubble"},
             {"x": 96, "y": 245, "w": 108, "h": 170, "label": "bubble"}]
    assert len(scanlate_box_merge.merge_fragment_boxes(boxes, img)) == 2


def test_a_ruled_frame_and_a_balloon_on_a_blank_page_are_not_merged():
    from scanlate import scanlate_box_merge
    img = np.full((540, 420), 255, np.uint8)
    cv2.rectangle(img, (70, 30), (330, 190), 0, 2)
    cv2.rectangle(img, (76, 36), (324, 184), 0, 1)
    cv2.ellipse(img, (110, 380), (70, 130), 0, 0, 360, 0, 3)
    boxes = [{"x": 50, "y": 10, "w": 300, "h": 200, "label": "bubble"},
             {"x": 30, "y": 230, "w": 170, "h": 290, "label": "bubble"}]
    assert len(scanlate_box_merge.merge_fragment_boxes(boxes, img)) == 2


def _balloon_on_tone_with_gap_in_outline():
    page = np.full((320, 300), 224, np.uint8)
    cv2.ellipse(page, (150, 140), (120, 110), 0, 0, 360, 0, -1)
    cv2.ellipse(page, (150, 140), (116, 106), 0, 0, 360, 255, -1)
    cv2.rectangle(page, (120, 240), (180, 256), 255, -1)    # the outline stops: paper runs out to the tone
    cv2.rectangle(page, (120, 250), (180, 320), 224, -1)
    return page


def test_erasing_a_balloon_does_not_reach_tone_outside_a_gap_in_its_outline():
    from scanlate import scanlate_balloons
    page = _balloon_on_tone_with_gap_in_outline()
    box = {"x": 20, "y": 20, "w": 260, "h": 300, "kind": "bubble"}
    mask = scanlate_balloons.bubble_erase_mask("unused.png", box, image=page)
    assert mask is not None
    assert mask[150, 130] > 0                      # the balloon's paper is still cleared
    assert mask[300 - 20, 150 - 20] == 0           # the page's tone below the gap is not


def _ink_rows(cut_bottom):
    from scanlate.scanlate_text_layout import render_text_in_box
    h, w = 200, 360
    mask = np.zeros((h, w), bool)
    cv2.ellipse(mask.view(np.uint8), (w // 2, h - 20), (170, 220), 0, 0, 360, 1, -1)
    image = Image.new("RGB", (w, h), "white")
    render_text_in_box(image, {"x": 0, "y": 0, "w": w, "h": h}, "Placeholder text for layout", font_size=28,
                       mask=mask, cut_bottom=cut_bottom)
    ink = np.nonzero((np.asarray(image).min(axis=2) < 128).any(axis=1))[0]
    return ink[0], ink[-1], np.nonzero(mask.any(axis=1))[0][0]


def test_text_in_a_balloon_the_page_cuts_sits_lower_than_the_middle_of_what_shows():
    top_plain, bottom_plain, _ = _ink_rows(False)
    top_cut, bottom_cut, _ = _ink_rows(True)
    assert top_cut > top_plain
    assert bottom_cut <= 199              # still on the page


def test_a_short_last_column_of_one_vertical_balloon_is_joined_to_the_full_ones():
    from scanlate import scanlate_box_merge
    img = np.full((300, 200), 80, np.uint8)
    cv2.ellipse(img, (100, 150), (94, 140), 0, 0, 360, 0, -1)
    cv2.ellipse(img, (100, 150), (90, 136), 0, 0, 360, 255, -1)
    boxes = [{"x": 110, "y": 60, "w": 40, "h": 180, "label": "text_bubble"},
             {"x": 60, "y": 60, "w": 40, "h": 60, "label": "text_bubble"}]
    assert len(scanlate_box_merge.merge_fragment_boxes(boxes, img)) == 1


def _word_beside_a_caption(balloon=True):
    img = np.full((400, 300), 120, np.uint8)
    if balloon:
        cv2.ellipse(img, (115, 100), (34, 50), 0, 0, 360, 255, -1)
        cv2.ellipse(img, (115, 100), (34, 50), 0, 0, 360, 0, 2)
    for y in range(75, 125, 12):
        img[y:y + 6, 106:124] = 0
    boxes = [{"x": 95, "y": 65, "w": 40, "h": 70, "label": "text_free"},
             {"x": 152, "y": 50, "w": 36, "h": 280, "label": "text_free"}]
    return boxes, img


def test_a_word_in_a_small_balloon_beside_a_long_caption_keeps_its_own_balloon():
    from scanlate import scanlate_box_merge
    boxes, img = _word_beside_a_caption()
    merged = sorted(scanlate_box_merge.merge_fragment_boxes(boxes, img), key=lambda b: b["x"])
    assert [b["label"] for b in merged] == ["bubble", "text_free"]
    assert merged[0]["y"] < 60 and merged[0]["y"] + merged[0]["h"] > 140
    assert merged[1] == boxes[1]


def test_a_loose_word_beside_a_caption_with_no_balloon_round_it_is_still_a_part_of_it():
    from scanlate import scanlate_box_merge
    boxes, img = _word_beside_a_caption(balloon=False)
    assert all(b["label"] == "text_free" for b in scanlate_box_merge.merge_fragment_boxes(boxes, img))


def _text_middle(shapes, text, size=28, **extra):
    """Middle row of the ink of `text`, set in a 300 px high balloon made of `shapes` (cv2 calls on a mask)."""
    from PIL import Image

    from scanlate.scanlate_text_layout import render_text_in_box
    mask = np.zeros((300, 200), np.uint8)
    for draw in shapes:
        draw(mask)
    image = Image.new("RGB", (200, 300), "white")
    render_text_in_box(image, {"x": 0, "y": 0, "w": 200, "h": 300, "kind": "bubble", **extra}, text, font_size=size,
                       mask=mask > 0)
    rows = np.flatnonzero((np.asarray(image.convert("L")) < 128).any(axis=1))
    return (rows[0] + rows[-1]) / 2


def _round(mask):
    cv2.ellipse(mask, (100, 100), (95, 95), 0, 0, 360, 1, -1)


def _tail(mask):
    cv2.fillPoly(mask, [np.array([(85, 180), (115, 180), (100, 298)])], 1)


@pytest.mark.parametrize("text", ["Yes", "Thanks for everything", "Placeholder words for a longer line of speech"])
def test_text_is_set_in_the_middle_of_a_balloon_and_not_of_its_tail_too(text):
    assert abs(_text_middle([_round, _tail], text) - 100) <= 10


def test_floating_lettering_keeps_to_the_middle_of_its_box():
    assert abs(_text_middle([_round, _tail], "Yes", kind_rule="light") - 150) <= 10


def test_text_in_a_drop_shaped_balloon_is_as_large_as_its_wide_part_allows():
    from PIL import Image, ImageDraw, ImageFont

    from scanlate import scanlate_text_layout, scanlate_tuning
    mask = np.zeros((300, 200), np.uint8)
    cv2.ellipse(mask, (100, 235), (95, 62), 0, 0, 360, 1, -1)
    cv2.rectangle(mask, (85, 0), (115, 235), 1, -1)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    font, lines = scanlate_text_layout._layout_in_mask(
        draw, "Placeholder speech", mask > 0, 28, lambda size: ImageFont.load_default(size))
    assert font.size >= scanlate_tuning.TYPESET_COMFORT_PX and all(top > 172 for *_, top in lines)
