"""Two balloons drawn into each other are two boxes, and one balloon is never cut (made-up drawings)."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_koharu
from scanlate.scanlate_box_merge import merge_fragment_boxes
from scanlate.scanlate_joined_balloons import _cut_between_notches, split_joined_balloons

W, H = 400, 300
ART, PAPER, INK = 120, 252, 20


def _page(draw, ground=PAPER, outline=INK):
    """Art with a balloon on it: `draw(mask)` paints the balloon's inside."""
    inside = np.zeros((H, W), np.uint8)
    draw(inside)
    rim = cv2.dilate(inside, np.ones((5, 5), np.uint8)) & ~inside
    page = np.full((H, W), ART, np.uint8)
    page[inside > 0] = ground
    page[rim > 0] = outline
    return page


def _write(page, text, ink=INK):
    """Columns of strokes that fill most of the text's box."""
    x, y, w, h = text
    for cx in range(x + 2, x + w - 8, 18):
        for cy in range(y + 2, y + h - 8, 14):
            page[cy:cy + 8, cx:cx + 8] = ink


def _ellipse(mask, cx, cy, rx, ry):
    cv2.ellipse(mask, (cx, cy), (rx, ry), 0, 0, 360, 1, -1)


def _box(x, y, w, h, *texts, label="bubble"):
    return {"x": x, "y": y, "w": w, "h": h, "label": label, "confidence": 0.95,
            "text_boxes": [dict(zip("xywh", t)) for t in texts]}


def _holds(box, text):
    x, y, w, h = text
    return box["x"] <= x and box["y"] <= y and box["x"] + box["w"] >= x + w and box["y"] + box["h"] >= y + h


def _touches(box, text):
    x, y, w, h = text
    return min(box["x"] + box["w"], x + w) > max(box["x"], x) and min(box["y"] + box["h"], y + h) > max(box["y"], y)


def _each_has_its_own(parts, *texts):
    assert len(parts) == len(texts)
    for text in texts:
        own = [p for p in parts if _holds(p, text)]
        assert len(own) == 1
        assert [dict(zip("xywh", text))] == own[0]["text_boxes"]
        assert not any(_touches(p, text) for p in parts if p is not own[0])


UPPER, LOWER = (250, 60, 60, 80), (110, 140, 70, 90)


def _pair(mask):
    _ellipse(mask, 280, 100, 70, 75)
    _ellipse(mask, 145, 185, 85, 80)


PAIR_BOX = (60, 25, 290, 240)


@pytest.mark.parametrize("ground, ink", [(PAPER, INK), (12, 245)], ids=["white", "black"])
def test_two_joined_balloons_each_keep_their_own_text(ground, ink):
    page = _page(_pair, ground=ground, outline=255 - ground)
    for text in (UPPER, LOWER):
        _write(page, text, ink)
    _each_has_its_own(split_joined_balloons([_box(*PAIR_BOX, UPPER, LOWER)], page), UPPER, LOWER)


def test_a_box_round_two_balloons_with_an_outline_between_them_is_cut_too():
    def apart(mask):
        _ellipse(mask, 290, 90, 60, 60)
        _ellipse(mask, 120, 200, 70, 65)
    texts = (265, 60, 50, 60), (90, 165, 60, 70)
    page = _page(apart)
    for text in texts:
        _write(page, text)
    _each_has_its_own(split_joined_balloons([_box(50, 28, 302, 239, *texts)], page), *texts)


def test_a_row_of_three_joined_balloons_is_three():
    def row(mask):
        for cx in (75, 200, 325):
            _ellipse(mask, cx, 150, 70, 90)
    texts = [(cx - 25, 110, 50, 80) for cx in (75, 200, 325)]
    page = _page(row)
    for text in texts:
        _write(page, text)
    _each_has_its_own(split_joined_balloons([_box(4, 58, 392, 184, *texts)], page), *texts)


def _oval(mask):
    _ellipse(mask, 200, 150, 150, 120)


def _oval_with_tail(mask):
    _oval(mask)
    cv2.fillPoly(mask, [np.array([[180, 260], [215, 260], [170, 298]])], 1)


def _frame(mask):
    mask[40:260, 60:340] = 1


def _burst(mask):
    """Shallow points all round, so its edge is never straight."""
    points = [(200 + r * 1.25 * np.cos(a), 150 + r * np.sin(a))
              for k in range(48) for a, r in [(k * np.pi / 24, 122 if k % 2 else 108)]]
    cv2.fillPoly(mask, [np.array(points, np.int32)], 1)


def _deep_burst(mask):
    points = [(200 + r * 1.3 * np.cos(a), 150 + r * np.sin(a))
              for k in range(28) for a, r in [(k * np.pi / 14, 140 if k % 2 else 100)]]
    cv2.fillPoly(mask, [np.array(points, np.int32)], 1)


def _cloud(mask):
    _ellipse(mask, 200, 150, 125, 95)
    for k in range(8):
        _ellipse(mask, int(200 + 125 * np.cos(k * np.pi / 4)), int(150 + 95 * np.sin(k * np.pi / 4)), 34, 34)


@pytest.mark.parametrize("shape", [_oval, _oval_with_tail, _frame, _burst, _deep_burst, _cloud])
@pytest.mark.parametrize("texts", [((225, 90, 60, 110), (120, 110, 60, 100)), ((150, 60, 100, 60), (150, 170, 90, 50))],
                         ids=["side by side", "stacked"])
def test_one_balloon_with_two_blocks_of_text_stays_whole(shape, texts):
    page = _page(shape)
    for text in texts:
        _write(page, text)
    box = _box(10, 5, 380, 293, *texts)
    assert split_joined_balloons([box], page) == [box]


def test_the_same_lines_found_twice_are_one_text():
    page = _page(_pair)
    _write(page, LOWER)
    box = _box(*PAIR_BOX, LOWER, (112, 150, 66, 70))
    assert split_joined_balloons([box], page) == [box]


def test_a_balloon_filled_with_tone_dots_stays_whole():
    page = _page(_oval)
    dots = np.zeros((H, W), bool)
    dots[::4, ::4] = dots[1::4, ::4] = dots[::4, 1::4] = dots[1::4, 1::4] = True
    page[dots & (page == PAPER)] = 90
    texts = (225, 90, 60, 110), (120, 110, 60, 100)
    for x, y, w, h in texts:
        page[y:y + h, x:x + w] = PAPER
        _write(page, (x, y, w, h))
    box = _box(50, 28, 302, 244, *texts)
    assert split_joined_balloons([box], page) == [box]


def test_a_sliver_of_text_at_the_far_edge_of_a_tall_box_is_no_crash():
    page = np.full((3000, 505), PAPER, np.uint8)
    box = _box(0, 0, 505, 3000, (10, 10, 100, 100), (501, 500, 4, 60))
    assert split_joined_balloons([box], page) == [box]


def test_text_with_no_paper_round_it_says_nothing_about_where_a_balloon_ends():
    page = np.full((H, W), ART, np.uint8)
    for x, y, w, h in (UPPER, LOWER):
        page[y:y + h, x:x + w] = PAPER
    box = _box(*PAIR_BOX, UPPER, LOWER)
    assert split_joined_balloons([box], page) == [box]


def test_a_sound_effect_drawn_over_the_balloons_edge_comes_back_as_lettering_of_its_own():
    page = _page(_pair)
    # Koharu's sound effects and the live detector's free text both reach here as a text box that
    # sticks out of the balloon's box.
    sfx = (330, 200, 40, 50)
    found_twice = (332, 202, 36, 46)
    balloon, loose = split_joined_balloons([_box(100, 25, 250, 240, LOWER, sfx, found_twice)], page)
    assert loose["label"] == "text_free" and [loose[k] for k in "xywh"] == list(sfx)
    assert balloon["label"] == "bubble" and balloon["text_boxes"] == [dict(zip("xywh", LOWER))]
    assert _holds(balloon, LOWER) and not _touches(balloon, sfx)


def test_a_sound_effect_over_the_edge_does_not_stop_a_joined_pair_from_being_split():
    page = _page(_pair)
    sfx = (330, 200, 40, 50)
    parts = split_joined_balloons([_box(*PAIR_BOX, UPPER, LOWER, sfx)], page)
    assert [p["label"] for p in parts].count("text_free") == 1
    _each_has_its_own([p for p in parts if p["label"] == "bubble"], UPPER, LOWER)


def test_a_sound_effect_that_cannot_be_kept_out_of_the_balloon_is_not_read_twice():
    box = _box(100, 25, 250, 240, (110, 60, 180, 190), (270, 200, 120, 60))
    assert split_joined_balloons([box], _page(_pair)) == [box]


def test_a_balloons_box_stops_short_of_the_other_balloons_text():
    texts = (217, 70, 100, 70), (110, 125, 85, 100)
    page = _page(_pair)
    for text in texts:
        _write(page, text)
    _each_has_its_own(split_joined_balloons([_box(*PAIR_BOX, *texts)], page), *texts)


def test_only_balloon_boxes_are_looked_at_and_a_page_without_pixels_is_left_alone():
    page = _page(_pair)
    loose = _box(*PAIR_BOX, UPPER, LOWER, label="text_free")
    assert split_joined_balloons([loose], page) == [loose]
    balloon = _box(*PAIR_BOX, UPPER, LOWER)
    assert split_joined_balloons([balloon], None) == [balloon]


def test_a_page_reads_each_of_two_joined_balloons_on_its_own(monkeypatch, tmp_path):
    from scanlate import scanlate
    page = _page(_pair)
    for text in (UPPER, LOWER):
        _write(page, text)
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, page)
    monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [_box(*PAIR_BOX, UPPER, LOWER)])
    read = []

    def ocr(_path, box, *_a, **_k):
        read.append(box)
        return "あ"
    monkeypatch.setattr(scanlate, "_ocr_scored", ocr)
    scanlate.detect_and_ocr_page(path, "ja")
    assert len(read) == 2
    assert [sum(_touches(b, text) for b in read) for text in (UPPER, LOWER)] == [1, 1]


def test_koharus_one_balloon_round_a_joined_pair_comes_out_as_two():
    page = _page(_pair)
    found = [{"cls": "bubble", "score": 0.97, "box": (60, 25, 350, 265)}]
    for x, y, w, h in (UPPER, LOWER):
        _write(page, (x, y, w, h))
        found.append({"cls": "text", "score": 0.9, "box": (x, y, x + w, y + h)})
    boxes = merge_fragment_boxes(scanlate_koharu.to_detector_boxes(found, W, H), page)
    assert len(boxes) == 1
    _each_has_its_own(split_joined_balloons(boxes, page), UPPER, LOWER)


def _written(shape, *texts):
    page = _page(shape)
    for text in texts:
        _write(page, text)
    return page


def _slanted_pair(mask):
    """Two slanted sheets, corner to corner."""
    cv2.fillPoly(mask, [np.array([[142, 55], [228, 22], [265, 178], [230, 205], [192, 200], [145, 140]], np.int32)], 1)
    cv2.fillPoly(mask, [np.array([[90, 145], [145, 122], [198, 200], [198, 255], [155, 280], [120, 282]], np.int32)], 1)


def test_lettering_boxed_tight_in_two_slanted_balloons_is_two_texts():
    # Upright boxes round slanted lettering: they overlap at a corner and reach past the outline.
    upper, lower = (165, 32, 90, 135), (92, 128, 105, 148)
    page = _written(_slanted_pair, (185, 52, 50, 90), (112, 168, 60, 70))
    page[page == ART] = PAPER
    parts = split_joined_balloons([_box(lower[0], upper[1] - 8, 172, 265, upper, lower)], page)
    assert len(parts) == 2
    first, second = sorted(parts, key=lambda p: p["y"])
    assert _holds(first, upper) and _holds(second, lower)
    # What is left of the other's text is the corner both boxes hold.
    assert first["x"] == upper[0] and first["y"] + first["h"] == upper[1] + upper[3]
    assert second["x"] + second["w"] == lower[0] + lower[2] and second["y"] == lower[1]


def _deep_pair(mask):
    _ellipse(mask, 275, 105, 70, 75)
    _ellipse(mask, 165, 190, 80, 75)


DEEP_UPPER, DEEP_LOWER = (255, 60, 60, 80), (110, 155, 70, 90)


def _round_with_two_tails(mask):
    cv2.circle(mask, (200, 150), 105, 1, -1)
    cv2.fillPoly(mask, [np.array([[300, 135], [395, 125], [300, 175]], np.int32)], 1)
    cv2.fillPoly(mask, [np.array([[190, 250], [215, 298], [212, 250]], np.int32)], 1)


def test_a_round_balloon_with_two_tails_stays_whole():
    texts = (170, 90, 46, 82), (229, 120, 76, 34)
    box = _box(95, 45, 301, 254, *texts)
    assert split_joined_balloons([box], _written(_round_with_two_tails, *texts)) == [box]


def test_a_pair_stays_whole_when_a_text_would_be_in_both_balloons():
    def pair(mask):
        _ellipse(mask, 240, 120, 90, 60)
        _ellipse(mask, 120, 170, 90, 80)

    # The last one lies in the waist, where either balloon's box holds much of it.
    texts = (125, 175, 70, 70), (175, 95, 60, 80), (130, 100, 60, 70)
    box = _box(30, 60, 301, 191, *texts)
    assert split_joined_balloons([box], _written(pair, *texts)) == [box]


@pytest.mark.parametrize("oval, drawn_over, texts", [
    ((120, 120), ((305, 210, 20), (305, 95, 10), (290, 230, 30)), ((280, 125, 30, 30), (175, 145, 50, 70))),
    ((90, 110), ((230, 45, -15), (185, 40, 40), (115, 180, 30), (130, 215, 25)),
     ((130, 100, 30, 30), (150, 140, 40, 30))),
    ((90, 110), ((120, 200, 30), (275, 205, 15), (285, 120, 25), (255, 235, 35)),
     ((190, 85, 60, 70), (180, 160, 50, 40))),
    ((110, 110), ((125, 230, 35), (160, 50, 40), (250, 55, 10), (215, 40, 20)),
     ((165, 105, 50, 90), (120, 145, 40, 50))),
    ((120, 80), ((220, 70, 25), (150, 220, 25)), ((165, 105, 30, 90), (225, 145, 60, 60))),
], ids=["shallow notch", "bump of its own", "three alike", "far apart", "through a text"])
def test_one_balloon_with_art_over_its_edge_stays_whole(oval, drawn_over, texts):
    """`drawn_over`: circles bitten out of the balloon; a negative radius is a bump on it."""
    def shape(mask):
        _ellipse(mask, 200, 150, *oval)
        for x, y, r in drawn_over:
            cv2.circle(mask, (x, y), abs(r), int(r < 0), -1)

    inside = np.zeros((H, W), np.uint8)
    shape(inside)
    box = _box(*cv2.boundingRect(inside), *texts)
    assert split_joined_balloons([box], _written(shape, *texts)) == [box]


def _notch_cut(shape, *texts):
    mask = np.zeros((H, W), np.uint8)
    shape(mask)
    return _cut_between_notches(mask > 0, [(x, y, x + w, y + h) for x, y, w, h in texts])


def test_the_cut_runs_from_the_notch_on_one_side_to_the_notch_on_the_other():
    pieces = _notch_cut(_deep_pair, DEEP_UPPER, DEEP_LOWER)
    assert sorted(members for _lobe, members in pieces) == [[0], [1]]
    for lobe, (member,) in pieces:
        x, y, w, h = (DEEP_UPPER, DEEP_LOWER)[member]
        assert lobe[y:y + h, x:x + w].all()
    assert not (pieces[0][0] & pieces[1][0]).any()


def test_a_text_that_shrinks_to_nothing_in_the_small_copy_does_not_stop_the_cut():
    assert len(_notch_cut(_deep_pair, DEEP_UPPER, DEEP_LOWER, (150, 200, 0, 20))) == 2


def test_a_caption_read_twice_in_nested_boxes_is_one_region():
    from scanlate.scanlate_box_merge import without_same_read_twice
    big = {"x": 141, "y": 431, "w": 441, "h": 241, "source_text": "얼마지나지않아\n언니는세상을떠났다"}
    small = {"x": 192, "y": 480, "w": 324, "h": 117, "source_text": "얼마지나지않아\n언니는세상을 떠났다."}
    assert without_same_read_twice([big, small]) == [big]
    assert without_same_read_twice([small, big]) == [big]


def test_nested_boxes_with_different_text_are_both_kept():
    from scanlate.scanlate_box_merge import without_same_read_twice
    outer = {"x": 0, "y": 0, "w": 400, "h": 400, "source_text": "안녕하세요 여러분"}
    inner = {"x": 100, "y": 100, "w": 100, "h": 100, "source_text": "네?"}
    short = {"x": 120, "y": 120, "w": 50, "h": 50, "source_text": "안녕"}
    assert without_same_read_twice([outer, inner, short]) == [outer, inner, short]


def test_the_region_that_is_translated_survives_when_only_the_larger_is_left_as_drawn():
    from scanlate.scanlate_box_merge import without_same_read_twice
    big = {"x": 0, "y": 0, "w": 400, "h": 300, "source_text": "쿵쿵쿵쿵", "skip": True}
    small = {"x": 50, "y": 50, "w": 100, "h": 100, "source_text": "쿵쿵쿵쿵", "skip": False}
    assert without_same_read_twice([big, small]) == [small]
