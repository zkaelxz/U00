"""The checks that judge a rendered balloon: fill leaking out, off-centre or tiny text, lettering left behind."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_checks as checks  # noqa: E402

BOX = {"x": 0, "y": 0, "w": 200, "h": 300}


def _balloon():
    img = np.full((300, 200), 90, np.uint8)
    cv2.ellipse(img, (100, 150), (80, 130), 0, 0, 360, 255, -1)
    interior = np.zeros(img.shape, np.uint8)
    cv2.ellipse(interior, (100, 150), (80, 130), 0, 0, 360, 1, -1)
    return img, interior


def _words(img, cx, cy, height=14, rows=3):
    for i in range(rows):
        top = cy + (i - rows // 2) * (height + 8)
        for k in range(4):
            img[top:top + height, cx - 40 + k * 22:cx - 40 + k * 22 + 12] = 0


def test_a_clean_render_passes_every_check():
    original, interior = _balloon()
    rendered = original.copy()
    _words(rendered, 100, 150)
    erased = original.copy()
    assert checks.region_problems(original, rendered, erased, BOX, interior) == []


def test_a_fill_that_follows_the_box_instead_of_the_balloon_is_a_leak():
    original, interior = _balloon()
    rendered = original.copy()
    rendered[:, :] = 255
    _words(rendered, 100, 150)
    assert "fill-outside-balloon" in checks.region_problems(original, rendered, None, BOX, interior)


def test_text_pushed_to_one_side_is_off_centre():
    original, interior = _balloon()
    rendered = original.copy()
    _words(rendered, 70, 150)
    assert "off-centre" in checks.region_problems(original, rendered, None, BOX, interior)


def test_letters_too_small_to_read_are_flagged():
    original, interior = _balloon()
    rendered = original.copy()
    _words(rendered, 100, 150, height=5)
    assert "tiny-text" in checks.region_problems(original, rendered, None, BOX, interior)


def test_thin_capitals_broken_by_pale_pixels_are_measured_whole():
    # Antialiasing leaves a thin font's joins paler than the ink threshold, so each 10 px capital
    # E fell apart into three short bars and readable lettering was called tiny.
    original, interior = _balloon()
    rendered = original.copy()
    for row in range(3):
        top = 130 + row * 18
        for k in range(6):
            left = 60 + k * 14
            rendered[top:top + 10, left:left + 2] = 0                       # the upright
            for bar in (0, 4, 8):
                rendered[top + bar:top + bar + 2, left + 2:left + 8] = 0    # the arms
            rendered[top + 2:top + 4, left:left + 2] = 150                  # pale joins
            rendered[top + 6:top + 8, left:left + 2] = 150
    assert checks.median_letter_height(rendered, BOX, interior) == 10
    assert "tiny-text" not in checks.region_problems(original, rendered, None, BOX, interior)


def test_source_lettering_the_erase_missed_is_flagged():
    original, interior = _balloon()
    rendered = original.copy()
    _words(rendered, 100, 150)
    erased = original.copy()
    erased[120:200, 60:140] = 0
    assert "source-left" in checks.region_problems(original, rendered, erased, BOX, interior)


def test_a_balloon_with_no_text_has_nothing_to_measure():
    original, interior = _balloon()
    assert checks.text_offset(original, BOX, interior) is None
    assert checks.median_letter_height(original, BOX, interior) is None


def test_text_extent_is_the_english_the_render_added():
    erased = np.full((300, 200), 255, np.uint8)
    erased[10:20, 10:20] = 0
    rendered = erased.copy()
    rendered[100:130, 50:150] = 0
    assert checks.text_extent(rendered, erased, BOX) == (50, 100, 150, 130)
    assert checks.text_extent(erased, erased, BOX) is None


def test_two_balloons_whose_english_runs_into_each_other_are_both_flagged():
    far = (0, 0, 50, 20)
    assert checks.colliding_texts([far, (100, 100, 150, 120), None]) == set()
    assert checks.colliding_texts([far, (25, 5, 80, 25), (300, 300, 320, 310)]) == {0, 1}
    assert checks.colliding_texts([far, (49, 19, 90, 40)]) == set()


def test_a_neighbours_text_inside_an_overlapping_box_is_not_this_balloons():
    erased = np.full((300, 200), 255, np.uint8)
    rendered = erased.copy()
    rendered[20:40, 20:60] = 0      # this balloon's English
    rendered[200:220, 20:60] = 0    # a neighbour's, inside this box but outside this interior
    interior = np.zeros(erased.shape, np.uint8)
    interior[10:60, 10:80] = 1
    assert checks.text_extent(rendered, erased, BOX, interior) == (20, 20, 60, 40)
    assert checks.text_extent(rendered, erased, BOX) == (20, 20, 60, 220)


def test_detector_text_in_counts_only_letter_boxes_whose_centre_is_inside_the_balloon():
    interior = np.zeros((100, 100), np.uint8)
    interior[10:90, 10:90] = 255
    box = {"x": 200, "y": 300, "w": 100, "h": 100}
    seen = [{"label": "text_bubble", "x": 230, "y": 330, "w": 20, "h": 20},
            {"label": "text_free", "x": 205, "y": 302, "w": 4, "h": 4},
            {"label": "bubble", "x": 230, "y": 330, "w": 20, "h": 20},
            {"label": "text_bubble", "x": 600, "y": 600, "w": 20, "h": 20}]
    assert checks.detector_text_in(seen, box, interior) == 1
    assert checks.detector_text_in([], box, interior) == 0


def test_dark_art_that_the_erase_left_is_not_counted_as_the_text_s_position():
    original, interior = _balloon()
    erased = original.copy()
    erased[30:33, 100:103] = 0  # a speck of art near the balloon's top
    rendered = erased.copy()
    _words(rendered, 100, 150)  # the English itself is centred
    assert "off-centre" in checks.region_problems(original, rendered, None, BOX, interior)
    assert "off-centre" not in checks.region_problems(original, rendered, erased, BOX, interior)


def test_dark_art_the_erase_left_is_not_measured_as_letters():
    original, interior = _balloon()
    erased = original.copy()
    for k in range(20):  # screentone dots, each a separate small mark
        erased[70 + (k // 5) * 8:72 + (k // 5) * 8, 60 + (k % 5) * 20:62 + (k % 5) * 20] = 0
    rendered = erased.copy()
    _words(rendered, 100, 150)
    assert checks.median_letter_height(rendered, BOX, interior, erased) == 14
    assert checks.median_letter_height(rendered, BOX, interior) == 2


def test_leftover_specks_beside_full_size_english_do_not_make_it_tiny_text():
    original, interior = _balloon()
    erased = original.copy()
    for k in range(48):  # 192 px of separate 2x2 specks, over the 0.4% leftover share
        erased[40 + (k // 16) * 6:42 + (k // 16) * 6, 40 + (k % 16) * 8:42 + (k % 16) * 8] = 0
    rendered = erased.copy()
    _words(rendered, 100, 170)
    assert checks.median_letter_height(rendered, BOX, interior, erased) == 14
    problems = checks.region_problems(original, rendered, erased, BOX, interior)
    assert "source-left" in problems
    assert "tiny-text" not in problems


def test_text_drawn_off_centre_is_still_flagged_when_the_erased_page_is_given():
    original, interior = _balloon()
    erased = original.copy()
    rendered = erased.copy()
    _words(rendered, 70, 150)
    assert "off-centre" in checks.region_problems(original, rendered, erased, BOX, interior)


def test_english_drawn_over_left_over_lettering_is_measured_with_the_lettering():
    # Where the English covers lettering the erase left, none of it is "added", so counting only
    # added ink would cut the English to the part on clean paper and call a centred line off-centre.
    original, interior = _balloon()
    erased = original.copy()
    erased[120:180, 55:105] = 0
    rendered = erased.copy()
    _words(rendered, 100, 150)
    problems = checks.region_problems(original, rendered, erased, BOX, interior)
    assert "source-left" in problems
    assert "off-centre" not in problems


def _own_below_the_neighbour(interior):
    own = np.zeros(interior.shape, np.uint8)
    own[70:, :] = 1
    return own


def test_a_neighbours_lettering_inside_the_box_does_not_move_this_balloons_text():
    # Two tucked balloons share part of their boxes and the traced interior bleeds into the neighbour,
    # so its English counted as this balloon's and pulled the measured centre toward the shared side.
    original, interior = _balloon()
    rendered = original.copy()
    _words(rendered, 100, 150, rows=1)   # this balloon's line, centred
    rendered[30:60, 100:125] = 0         # the neighbour's lettering in the shared part of the box
    own = _own_below_the_neighbour(interior)
    assert "off-centre" in checks.region_problems(original, rendered, None, BOX, interior)
    assert "off-centre" not in checks.region_problems(original, rendered, None, BOX, interior, own)
    assert checks.text_extent(rendered, original, BOX, interior)[1] < 70
    assert checks.text_extent(rendered, original, BOX, interior, own)[1] > 100


def test_the_area_the_text_was_laid_out_in_does_not_hide_a_fill_that_leaks():
    original, interior = _balloon()
    rendered = original.copy()
    rendered[:, :] = 255
    _words(rendered, 100, 150, rows=1)
    assert "fill-outside-balloon" in checks.region_problems(
        original, rendered, None, BOX, interior, _own_below_the_neighbour(interior))


def _page_with_lines(lines, art=None):
    """A white page, its copy with a dark bar drawn in each line's rectangle, and the lines."""
    before = np.full((300, 300), 255, np.uint8)
    if art is not None:
        before[art] = 0
    after = before.copy()
    for line in lines:
        after[line["y"] + 2:line["y"] + line["h"] - 2, line["x"]:line["x"] + line["w"]] = 0
    return before, after


def _lines(x, y, w, rows, h=14):
    return [{"x": x, "y": y + i * h, "w": w, "h": h} for i in range(rows)]


def _room(box, inset=0):
    room = np.zeros((box["h"], box["w"]), bool)
    room[inset:box["h"] - inset, inset:box["w"] - inset] = True
    return room


def test_english_inside_its_balloon_raises_nothing():
    box = {"x": 20, "y": 20, "w": 100, "h": 80}
    lines = _lines(30, 30, 80, 3)
    before, after = _page_with_lines(lines)
    assert checks.lettering_problems(before, after, [{"box": box, "room": _room(box), "lines": lines}]) == ([], [])


def test_english_set_past_its_balloon_is_a_spill():
    # The text did not fit even at the smallest size and was set over the outline and beyond the box.
    box = {"x": 50, "y": 50, "w": 60, "h": 60}
    lines = _lines(30, 40, 100, 5)
    before, after = _page_with_lines(lines)
    assert checks.lettering_problems(before, after, [{"box": box, "room": _room(box, inset=5), "lines": lines}]) \
        == ([0], [])


def test_a_one_line_sound_word_over_the_art_is_not_a_spill():
    box = {"x": 50, "y": 50, "w": 20, "h": 60}
    lines = _lines(30, 70, 70, 1)
    before, after = _page_with_lines(lines)
    assert checks.lettering_problems(before, after, [{"box": box, "room": _room(box), "lines": lines}]) == ([], [])


def test_two_balloons_whose_english_overlaps_collide():
    a = {"x": 20, "y": 20, "w": 100, "h": 80}
    b = {"x": 90, "y": 20, "w": 100, "h": 80}
    first, second = _lines(30, 30, 90, 3), _lines(100, 44, 80, 3)
    before, after = _page_with_lines(first + second)
    found = checks.lettering_problems(before, after, [
        {"box": a, "room": None, "lines": first}, {"box": b, "room": None, "lines": second}])
    assert found == ([], [(0, 1)])


def test_line_rectangles_that_overlap_over_paper_or_old_art_do_not_collide():
    # A line's rectangle is wider than its letters; two neighbours' rectangles may share a strip where
    # neither drew, or where the art was already dark before the lettering.
    a = {"x": 20, "y": 20, "w": 100, "h": 80}
    b = {"x": 120, "y": 20, "w": 100, "h": 80}
    first, second = _lines(30, 30, 60, 3), _lines(75, 30, 45, 3)
    art = np.zeros((300, 300), bool)
    art[30:72, 76:84] = True
    before, after = _page_with_lines([], art=art)
    after[32:70, 30:60] = 0      # the first balloon's letters
    after[32:70, 92:120] = 0     # the second's
    assert checks.lettering_problems(before, after, [
        {"box": a, "room": None, "lines": first}, {"box": b, "room": None, "lines": second}]) == ([], [])


def test_a_balloon_with_no_lines_on_the_page_is_skipped():
    before, after = _page_with_lines([])
    assert checks.lettering_problems(before, after, [
        {"box": {"x": 0, "y": 0, "w": 10, "h": 10}, "room": None, "lines": [{"x": 400, "y": 400, "w": 5, "h": 5}]},
        {"box": {"x": 0, "y": 0, "w": 10, "h": 10}, "room": None, "lines": []}]) == ([], [])


def test_the_render_notes_name_boxes_by_the_page_views_number():
    from PIL import Image

    from scanlate import scanlate_render

    bubbles = [{"id": 11}, {"id": 12}, {"id": 13}, {"id": 14}]
    spill_box = {"id": 12, "x": 50, "y": 150, "w": 60, "h": 60}
    spill_lines = _lines(30, 140, 100, 5)
    a, b = {"id": 13, "x": 20, "y": 20, "w": 100, "h": 80}, {"id": 11, "x": 90, "y": 20, "w": 100, "h": 80}
    first, second = _lines(30, 30, 90, 3), _lines(100, 44, 80, 3)
    turned = {"id": 14, "x": 200, "y": 200, "w": 40, "h": 40}
    before, after = _page_with_lines(spill_lines + first + second)
    lettered = [{"region": spill_box, "box": spill_box, "room": _room(spill_box, inset=5),
                 "report": {"lines": spill_lines, "angle": 0.0}},
                {"region": a, "box": a, "room": None, "report": {"lines": first, "angle": 0.0}},
                {"region": b, "box": b, "room": None, "report": {"lines": second, "angle": 0.0}},
                # Turned lettering is reported level, so its rectangles say nothing of where it is.
                {"region": turned, "box": turned, "room": _room(turned), "report": {"lines": first, "angle": 12.0}}]
    notes = []
    scanlate_render._note_lettering_problems(notes, lettered, bubbles, np.dstack([before] * 3),
                                             Image.fromarray(after).convert("RGB"))
    assert notes == [
        ("warning", "Region 2: the English runs outside its balloon. Check it in the editor."),
        ("warning", "Regions 1 and 3: their English runs into each other. Check them in the editor.")]
    scanlate_render._note_lettering_problems(None, lettered, bubbles, np.dstack([before] * 3),
                                             Image.fromarray(after).convert("RGB"))


def test_a_crowded_page_gets_one_note_per_problem_not_one_per_pair(monkeypatch):
    """Pages keep only the newest notes, so a note per colliding pair pushed out the page's other warnings."""
    from PIL import Image

    from scanlate import scanlate_render

    bubbles = [{"id": i} for i in range(6)]
    lettered = [{"region": {"id": i}, "report": {"lines": [], "angle": 0.0}} for i in range(6)]
    pairs = [(i, j) for i in range(5) for j in range(i + 1, 5)]               # 10 pairs among boxes 1-5
    monkeypatch.setattr(scanlate_render.scanlate_checks, "lettering_problems", lambda *a: ([0, 5], pairs))
    notes = []
    page = np.zeros((10, 10, 3), np.uint8)
    scanlate_render._note_lettering_problems(notes, lettered, bubbles, page, Image.fromarray(page))
    assert notes == [
        ("warning", "Regions 1 and 6: the English run outside their balloons. Check them in the editor."),
        ("warning", "Regions 1, 2, 3, 4 and 5: their English runs into each other. Check them in the editor.")]
