"""Scanlate layout on pages like real ones: columns of one balloon, thought dots, column order, cleanup."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

import ocr_layout
from scanlate import scanlate
from scanlate import scanlate_detect
from scanlate import scanlate_balloons
from scanlate import scanlate_box_merge
from scanlate import scanlate_inpaint
from scanlate import scanlate_regions
from scanlate import scanlate_render
def _page(balloons, size=(300, 400), ground=70):
    """Grey page with white ellipse balloons (black outline) and dark lettering blocks."""
    img = np.full((size[0], size[1]), ground, np.uint8)
    for cx, cy, ax, ay in balloons:
        cv2.ellipse(img, (cx, cy), (ax, ay), 0, 0, 360, 0, -1)
        cv2.ellipse(img, (cx, cy), (ax - 3, ay - 3), 0, 0, 360, 255, -1)
    return img


def _box(x, y, w, h, label="text_bubble"):
    return {"x": x, "y": y, "w": w, "h": h, "label": label, "confidence": 0.5}


def _letters(img, x, y, w, h):
    for i in range(0, h, 22):
        img[y + i:y + i + 16, x:x + w] = 0


def test_two_columns_of_one_balloon_become_one_box():
    img = _page([(150, 150, 80, 110)])
    _letters(img, 175, 80, 24, 140)
    _letters(img, 120, 90, 24, 120)
    left, right = _box(115, 85, 35, 130), _box(168, 75, 38, 150)
    out = scanlate_box_merge.merge_fragment_boxes([left, right], img)
    assert len(out) == 1
    assert (out[0]["x"], out[0]["y"]) == (115, 75)


def test_a_stray_mark_labelled_differently_joins_its_balloons_text():
    img = _page([(150, 150, 80, 110)])
    _letters(img, 120, 80, 60, 100)
    img[196:212, 150:162] = 0
    text, mark = _box(115, 75, 70, 110), _box(148, 192, 16, 24, label="text_free")
    out = scanlate_box_merge.merge_fragment_boxes([text, mark], img)
    assert len(out) == 1 and out[0]["h"] >= 141


def test_a_mark_of_another_balloon_stays_apart_whatever_its_label():
    img = _page([(90, 150, 60, 100), (250, 150, 60, 100)])
    _letters(img, 70, 90, 40, 100)
    img[160:176, 245:257] = 0
    out = scanlate_box_merge.merge_fragment_boxes(
        [_box(65, 80, 50, 120), _box(243, 158, 16, 22, label="text_free")], img)
    assert len(out) == 2


def test_a_short_column_of_a_second_sentence_keeps_its_old_gap_limit():
    img = _page([(150, 150, 140, 110)], size=(300, 400))
    _letters(img, 100, 80, 100, 150)
    _letters(img, 228, 100, 22, 64)
    out = scanlate_box_merge.merge_fragment_boxes([_box(100, 80, 100, 150), _box(228, 100, 22, 64)], img)
    assert len(out) == 2


def test_two_full_size_boxes_of_different_labels_on_plain_paper_stay_apart():
    img = np.full((300, 400), 255, np.uint8)
    out = scanlate_box_merge.merge_fragment_boxes(
        [_box(60, 80, 70, 110), _box(150, 80, 70, 110, label="text_free")], img)
    assert len(out) == 2


def test_boxes_of_two_separate_balloons_stay_apart():
    img = _page([(90, 150, 60, 100), (215, 150, 60, 100)])
    _letters(img, 80, 90, 24, 120)
    _letters(img, 205, 90, 24, 120)
    out = scanlate_box_merge.merge_fragment_boxes([_box(70, 80, 45, 140), _box(195, 80, 45, 140)], img)
    assert len(out) == 2


def test_adjacent_balloons_with_touching_boxes_stay_apart():
    img = _page([(95, 150, 55, 100), (200, 150, 55, 100)])
    _letters(img, 85, 90, 22, 120)
    _letters(img, 190, 90, 22, 120)
    out = scanlate_box_merge.merge_fragment_boxes([_box(60, 70, 100, 160), _box(150, 70, 100, 160)], img)
    assert len(out) == 2


@pytest.mark.parametrize("text, dropped", [
    ("o o", True), ("000o", True), ("O", True), ("o.o", True),
    ("……", False), ("我走了", False), ("ok", False), ("", False), ("0 yen", False),
])
def test_thought_dots_are_not_text(text, dropped):
    assert scanlate._is_thought_dots(text, "zh") is dropped


def test_latin_source_lettering_is_never_dropped_as_dots():
    assert scanlate._is_thought_dots("o o", "en") is False


def test_two_short_columns_read_right_to_left_even_if_called_horizontal():
    lines = ocr_layout.lines_from_boxes(
        ["不明白", "我完全"],
        [[[10, 12], [38, 12], [38, 90], [10, 90]], [[50, 5], [78, 5], [78, 80], [50, 80]]])
    assert ocr_layout.layout_text(lines, vertical=False) == "我完全\n不明白"


def test_horizontal_rows_still_read_left_to_right():
    lines = ocr_layout.lines_from_boxes(
        ["B", "A"], [[[100, 10], [180, 10], [180, 30], [100, 30]], [[10, 12], [90, 12], [90, 32], [10, 32]]])
    assert ocr_layout.layout_text(lines, vertical=False) == "A\nB"


def test_balloon_on_dark_art_is_erased_inside_its_outline_only():
    img = _page([(150, 150, 70, 100)])
    _letters(img, 135, 90, 24, 120)
    box = {"x": 70, "y": 40, "w": 160, "h": 220}   # reaches past the balloon on every side
    mask = scanlate_balloons.bubble_erase_mask("x.png", box, image=img)
    assert mask is not None and not mask.all()
    assert not mask[150 - box["y"], 150 - 69 - box["x"]]      # on the outline ring, 69 px left of centre
    assert mask[150 - box["y"], 150 - box["x"]]


def _ghosting_balloon(noise_std):
    rng = np.random.default_rng(0)
    gray = np.full((120, 100), 250, np.uint8)
    gray[30:90, 40:60] = 20
    gray = np.clip(gray + rng.normal(0, noise_std, gray.shape), 0, 255).astype(np.uint8)
    halo = cv2.dilate((gray < 100).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    gray[halo & (gray > 200)] = 215                     # the faint ring a JPEG leaves
    roi = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    return gray, roi


def test_faint_halo_round_lettering_is_painted_out_in_a_plain_white_balloon():
    gray, roi = _ghosting_balloon(1.0)
    mask = scanlate_inpaint._lettering_mask(gray)
    inside = np.ones(gray.shape, bool)
    inpainted = cv2.inpaint(roi, mask, 5, cv2.INPAINT_TELEA)
    flat = scanlate_inpaint._paint_paper(inpainted, scanlate_inpaint._plain_paper_fill(roi, mask, inside))
    core = np.zeros(gray.shape, bool)
    core[6:-6, 6:-6] = True
    assert cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)[core].min() >= 245


def test_a_toned_balloon_is_left_as_inpainted():
    rng = np.random.default_rng(1)
    gray = np.clip(rng.normal(200, 25, (120, 100)), 0, 255).astype(np.uint8)
    roi = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    mask = np.zeros(gray.shape, np.uint8)
    inpainted = roi.copy()
    out = scanlate_inpaint._paint_paper(inpainted, scanlate_inpaint._plain_paper_fill(roi, mask, np.ones(gray.shape, bool)))
    assert out is inpainted


def test_ellipsis_column_does_not_shrink_the_measured_lettering_size():
    gray = np.full((200, 80), 255, np.uint8)
    gray[20:150, 20:42] = 0       # a 22 px glyph column
    gray[160:176, 28:37] = 0      # its ellipsis: a 9 px run
    box = {"x": 0, "y": 0, "w": 80, "h": 200}
    assert scanlate_regions.lettering_size(gray, box, "vertical") >= 20


def test_a_sky_that_fades_behind_the_lettering_is_not_whitened_into_a_box():
    gray = np.full((140, 200), 254, np.uint8)
    gray[:50, :90] = 238                              # cloud: darker, far from the letters
    gray[60:110, 110:180] = 20
    roi = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    mask = scanlate_inpaint._lettering_mask(gray)
    inpainted = cv2.inpaint(roi, mask, 5, cv2.INPAINT_TELEA)
    out = scanlate_inpaint._paint_paper(inpainted, scanlate_inpaint._plain_paper_fill(roi, mask, np.ones(gray.shape, bool)))
    assert out is inpainted
    assert cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)[10:40, 10:80].max() < 245



def _band_over_art_page():
    """Black-and-white hatched art with a white caption band tilted 8 degrees across it, a line of
    dark glyphs on the band and stray dark marks above it."""
    import cv2
    # Dense hatching: the paper-relative lettering mask grows across it and covers the crop.
    page = np.where((np.arange(400)[None, :] // 3 + np.arange(200)[:, None] // 40) % 2 == 0, 0, 255)
    page = page.astype(np.uint8)
    band = np.zeros_like(page)
    cv2.fillConvexPoly(band, np.array([[10, 75], [390, 105], [390, 135], [10, 105]]), 255)
    page[band > 0] = 255
    glyphs = np.zeros_like(page)
    for i in range(10):
        x = 30 + i * 34
        y = 85 + int(i * 34 * 0.0787)
        cv2.rectangle(glyphs, (x, y), (x + 10, y + 12), 255, 3)
        cv2.line(glyphs, (x + 2, y + 6), (x + 8, y + 6), 255, 2)
    page[glyphs > 0] = 0
    return page, band > 0, glyphs > 0


def test_a_line_of_lettering_on_a_white_band_is_erased_without_whitening_the_art():
    page, band, glyphs = _band_over_art_page()
    bgr = np.dstack([page] * 3).copy()
    box = {"x": 0, "y": 40, "w": 400, "h": 140}
    out = scanlate_inpaint.inpaint_region(None, box, image=bgr.copy(), backend="cv", on_art=True)
    out_gray = out[..., 0]
    assert (out_gray[glyphs] > 200).mean() > 0.9                    # the lettering is gone
    art = ~band
    art[:40] = art[180:] = False
    assert (out_gray[art] == page[art]).mean() > 0.99               # the art round it is untouched


def test_specks_of_the_old_lettering_beside_the_line_are_erased_with_it():
    page, band, glyphs = _band_over_art_page()
    # A dot beside the first letter, too small to pass as a glyph, and a big dark mark that is art.
    page[93:95, 18:20] = 0
    page[60:70, 100:110] = 0
    bgr = np.dstack([page] * 3).copy()
    box = {"x": 0, "y": 40, "w": 400, "h": 140}
    out = scanlate_inpaint.inpaint_region(None, box, image=bgr.copy(), backend="cv", on_art=True)[..., 0]
    assert out[93:95, 18:20].min() > 200
    assert out[60:70, 100:110].max() == 0


def test_art_with_no_line_of_lettering_keeps_the_usual_mask():
    page, _band, _glyphs = _band_over_art_page()
    assert scanlate_inpaint._strokes_on_a_line(page[:60, :200]) is None
    assert scanlate_inpaint._strokes_on_a_line(page) is not None


def test_a_sign_that_is_one_line_on_a_tilted_band_is_set_along_the_band(tmp_path):
    from scanlate import scanlate_render
    from PIL import Image
    page, band, _glyphs = _band_over_art_page()
    src = tmp_path / "band.png"
    Image.fromarray(page).convert("RGB").save(src)
    sign = {"x": 0, "y": 40, "w": 400, "h": 140, "kind": "sign", "kind_confidence": 0.5,
            "translated_text": "Traffic congestion on both lines, service suspended until further notice", "font_size": 40}
    out = scanlate_render.process_page(str(src), [sign], str(tmp_path / "out.png"))[0]
    result = np.asarray(Image.open(out).convert("L"))
    drawn = (result < 200) & (page > 200) & band          # text darkening the white band (antialiasing and font vary by machine)
    outside = (result != page) & ~band
    outside[:40] = outside[180:] = False
    assert drawn.sum() > 150
    assert outside.sum() < 0.01 * drawn.sum()             # none of the English spills onto the art
    ys, xs = np.nonzero(drawn)
    slope = np.polyfit(xs, ys, 1)[0]
    assert 0.04 < slope < 0.20                            # runs down to the right like the band


def _sign(x, y, w, h, confidence=0.5, **extra):
    return {"x": x, "y": y, "w": w, "h": h, "kind": "sign", "kind_confidence": confidence, **extra}


def _art_page():
    """Paper-white page with a dense mid-grey patch (a boot) and a sign with a few strokes."""
    gray = np.full((200, 300), 245, np.uint8)
    gray[20:140, 20:60] = 120
    gray[30:44, 150:230] = 0
    gray[60:74, 150:230] = 0
    return gray


def test_a_dense_dark_patch_boxed_as_a_sign_is_art():
    assert scanlate_inpaint.is_art_mistaken_for_sign(_art_page(), _sign(20, 20, 40, 120))


def test_a_sign_with_paper_between_its_strokes_is_lettering():
    assert not scanlate_inpaint.is_art_mistaken_for_sign(_art_page(), _sign(140, 20, 100, 70))


def test_a_confident_sign_or_another_kind_is_never_judged_as_art():
    page = _art_page()
    assert not scanlate_inpaint.is_art_mistaken_for_sign(page, _sign(20, 20, 40, 120, confidence=0.9))
    assert not scanlate_inpaint.is_art_mistaken_for_sign(page, dict(_sign(20, 20, 40, 120), kind="bubble"))


def test_art_boxed_as_a_sign_is_left_unerased_and_its_translation_set_beside_it(tmp_path):
    from scanlate import scanlate_render
    from PIL import Image
    gray = _art_page()
    src = tmp_path / "p.png"
    Image.fromarray(gray).convert("RGB").save(src)
    art = _sign(20, 20, 40, 120, translated_text="Boot", font_size=18)
    sign = _sign(150, 25, 80, 55, translated_text="Closed", font_size=18)
    out = scanlate_render.process_page(str(src), [art, sign], str(tmp_path / "out.png"))[0]
    result = np.asarray(Image.open(out).convert("L"))
    assert (result[20:140, 20:60] == 120).all()                 # the art is untouched
    assert (result[20:140, 66:140] != 245).any()                # the gloss sits beside it
    assert (result[30:44, 150:230] != 0).any()                 # a real sign is still erased


def test_a_wide_caption_strip_is_lettering_even_when_its_mask_covers_the_box():
    gray = np.full((200, 400), 245, np.uint8)
    gray[20:60, 20:320] = 120
    assert not scanlate_inpaint.is_art_mistaken_for_sign(gray, _sign(20, 20, 300, 40))


def _gloss_rect(before, after):
    changed = np.argwhere((before != after).any(axis=2))
    (top, left), (bottom, right) = changed.min(axis=0), changed.max(axis=0)
    return left, top, right, bottom


def test_a_gloss_keeps_clear_of_other_regions_and_inside_its_panel():
    from PIL import Image
    from scanlate import scanlate_sfx
    art = {"x": 100, "y": 100, "w": 40, "h": 100, "translated_text": "What's wrong?"}
    neighbour = {"x": 150, "y": 90, "w": 80, "h": 120}      # the nearest side, taken
    panel = {"x": 80, "y": 60, "w": 200, "h": 300}
    blank = np.full((400, 400, 3), 128, np.uint8)
    img = Image.fromarray(blank.copy())
    scanlate_sfx.draw_gloss(img, art, avoid=(neighbour,), bounds=panel)
    left, top, right, bottom = _gloss_rect(blank, np.asarray(img))
    assert not (left < 230 and right > 150 and top < 210 and bottom > 90)    # clear of the neighbour
    assert left >= 80 and top >= 60 and right <= 280 and bottom <= 360       # inside the panel


def test_a_sound_effect_gloss_with_nothing_to_avoid_goes_to_the_right_as_before():
    from PIL import Image
    from scanlate import scanlate_sfx
    region = {"x": 100, "y": 100, "w": 40, "h": 100, "translated_text": "Boom"}
    blank = np.full((400, 400, 3), 128, np.uint8)
    img = Image.fromarray(blank.copy())
    scanlate_sfx.draw_gloss(img, region)
    left, top, _, _ = _gloss_rect(blank, np.asarray(img))
    assert left >= 140 and top >= 90


def _form(rule=True, drop=16):
    """Grey form cells with a label of separate glyphs in each, the cells parted by a slanted rule."""
    img = np.full((170, 200), 200, np.uint8)
    for top in (30, 110):
        for left in range(55, 125, 22):
            img[top:top + 16, left:left + 14] = 20
    if rule:
        cv2.line(img, (0, 78), (199, 78 + drop), 150, 1)
    return img


def test_form_labels_parted_by_a_rule_stay_apart():
    labels = [_box(45, 20, 100, 45, "text_free"), _box(45, 95, 100, 45, "text_free")]
    assert len(scanlate_box_merge.merge_fragment_boxes(labels, _form())) == 2
    assert len(scanlate_box_merge.merge_fragment_boxes(labels, _form(rule=False))) == 1


def _detect_with_scores(monkeypatch, img, scored):
    def ml(path, image=None, confidence=None, **kwargs):
        return [dict(b, confidence=s) for b, s in scored if s >= confidence]
    monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", ml)
    monkeypatch.setattr(scanlate_detect, "_ml_failure", None)
    return scanlate_detect.detect_bubbles("page.png", backend="ml", image=cv2.cvtColor(img, cv2.COLOR_GRAY2BGR))


def test_a_weak_form_label_beside_a_kept_one_is_kept(monkeypatch):
    kept, weak = _box(45, 20, 100, 45, "text_free"), _box(45, 95, 100, 45, "text_free")
    found = _detect_with_scores(monkeypatch, _form(), [(kept, 0.3), (weak, 0.15)])
    assert [b["y"] for b in found] == [20, 95]


def test_a_weak_box_over_several_form_labels_is_dropped(monkeypatch):
    kept, weak = _box(45, 20, 100, 45, "text_free"), _box(45, 95, 100, 45, "text_free")
    both = _box(40, 15, 110, 150, "text_free")
    found = _detect_with_scores(monkeypatch, _form(drop=0), [(kept, 0.3), (both, 0.24), (weak, 0.15)])
    assert [(b["y"], b["h"]) for b in found] == [(20, 45), (95, 45)]


def test_a_weak_lettering_box_without_a_rule_to_a_kept_one_is_dropped(monkeypatch):
    kept, weak = _box(45, 20, 100, 45, "text_free"), _box(45, 95, 100, 45, "text_free")
    found = _detect_with_scores(monkeypatch, _form(rule=False), [(kept, 0.3), (weak, 0.15)])
    assert [b["y"] for b in found] == [20]
    found = _detect_with_scores(monkeypatch, _form(), [(kept, 0.3), (weak, 0.05)])
    assert [b["y"] for b in found] == [20]


def _cut_line_page(top):
    """A balloon whose first line of lettering is hollow glyphs cut off at row `top`, as on
    a page where a balloon runs on from the page before."""
    img = _page([(200, top + 20, 150, 120)])
    img[:top] = 70
    for x in (130, 175, 220):                       # a glyph like 口 with its top cut off
        img[top:top + 22, x:x + 4] = 0
        img[top:top + 22, x + 24:x + 28] = 0
        img[top + 18:top + 22, x:x + 28] = 0
    _letters(img, 140, top + 45, 100, 16)          # the line OCR read, wholly inside
    return img


def test_lettering_cut_off_by_the_page_edge_is_erased():
    img = _cut_line_page(0)
    box = {"x": 110, "y": 0, "w": 160, "h": 80}
    mask = scanlate_balloons.bubble_erase_mask("x.png", box, image=img)
    assert mask is not None
    strokes = (img[:80, 110:270] == 0) & (np.arange(80)[:, None] < 22)
    assert mask[strokes].all()


def test_a_balloon_outline_cut_off_by_the_page_edge_is_not_erased():
    img = _page([(200, 10, 80, 60)], ground=255)        # white page: paper round the balloon
    img[0:22, 186:190] = img[0:22, 210:214] = img[18:22, 186:214] = 0   # a glyph the page cuts
    _letters(img, 170, 28, 60, 12)
    box = {"x": 100, "y": 0, "w": 200, "h": 90}
    mask = scanlate_balloons.bubble_erase_mask("x.png", box, image=img)
    assert mask is not None
    outline = img[:90, 100:300] == 0
    outline[:50, 65:135] = False                        # the lettering, which may go
    assert outline.any() and not mask[outline].any()
    assert mask[:22, 86:114][img[:22, 186:214] == 0].all()


def test_art_in_the_notch_of_two_lobes_cut_off_by_the_page_edge_is_not_erased():
    img = np.full((300, 400), 70, np.uint8)             # grey art round the balloon
    for cx in (160, 250):
        cv2.ellipse(img, (cx, 40), (50, 60), 0, 0, 360, 0, -1)
    for cx in (160, 250):
        cv2.ellipse(img, (cx, 40), (47, 57), 0, 0, 360, 255, -1)
    for x in (135, 260):                                # glyphs the page cuts, one per lobe
        img[0:22, x:x + 4] = img[0:22, x + 24:x + 28] = img[18:22, x:x + 28] = 0
    box = {"x": 110, "y": 0, "w": 200, "h": 100}
    mask = scanlate_balloons.bubble_erase_mask("x.png", box, image=img)
    notch = np.zeros((100, 200), bool)
    notch[:45, 85:105] = True                           # between the lobes, at the page edge
    notch &= img[:100, 110:310] < 128
    assert notch.any() and not mask[notch].any()
    assert mask[:22, 25:53][img[:22, 135:163] == 0].all()


def test_lettering_the_interior_missed_is_erased_when_only_a_speck_of_paper_lies_outside(monkeypatch):
    img = np.full((200, 300), 255, np.uint8)
    strokes = np.zeros((200, 300), bool)
    for x in (60, 120, 180):                        # glyphs cut by the page's bottom edge
        strokes[150:200, x:x + 5] = strokes[150:200, x + 30:x + 35] = strokes[150:155, x:x + 35] = True
    img[strokes] = 0
    filled = (~strokes).astype(np.uint8)
    outside = np.zeros_like(filled)
    outside[0:3, 0:3] = 1                           # the speck
    monkeypatch.setattr(scanlate_balloons, "_balloon_interior", lambda roi: (filled.copy(), outside.copy()))
    mask = scanlate_balloons.bubble_erase_mask("x.png", {"x": 0, "y": 0, "w": 300, "h": 200}, image=img)
    assert mask is not None and mask[strokes].all()


def test_box_nearly_inside_a_balloon_keeps_the_dark_corners_it_cuts_across():
    img = _page([(150, 100, 120, 80)], size=(200, 300), ground=0)
    box = {"x": 60, "y": 40, "w": 180, "h": 120}
    mask = scanlate_balloons.bubble_erase_mask("x.png", box, image=img)
    assert mask is not None
    # The corners of the box lie outside the outline, on the dark art.
    assert not mask[0, 0] and not mask[0, -1] and not mask[-1, 0] and not mask[-1, -1]
    assert mask[60, 90]


def test_heavy_lettering_cut_by_the_box_edge_in_a_nearly_full_balloon_is_still_erased():
    img = _page([(150, 100, 120, 80)], size=(200, 300), ground=0)
    # Thick glyphs that run past the box edge into the balloon's paper, thicker than any hairline.
    img[96:114, 60:100] = 0
    img[96:114, 118:146] = 0
    box = {"x": 60, "y": 40, "w": 180, "h": 120}
    mask = scanlate_balloons.bubble_erase_mask("x.png", box, image=img)
    assert mask is not None
    assert mask[96 - 40:114 - 40, 0:100 - 60].all()
    assert not mask[0, 0] and not mask[-1, -1]


def test_coloured_rings_in_a_balloon_do_not_cut_its_text_to_a_strip(tmp_path):
    img = np.full((500, 500, 3), 255, np.uint8)
    cv2.ellipse(img, (250, 250), (150, 150), 0, 0, 360, (0, 0, 0), 3)
    for y in (150, 175):                                  # rings that read as red rules
        cv2.line(img, (170, y), (330, y), (0, 0, 255), 3)
    cv2.imwrite(str(tmp_path / "p.png"), img)
    box = {"x": 100, "y": 100, "w": 300, "h": 300, "kind": "bubble", "font_size": 40,
           "translated_text": "Okay", "skip": False}
    out = tmp_path / "o.png"
    scanlate_render.process_page(str(tmp_path / "p.png"), [box], str(out), notes=[])
    drawn = cv2.cvtColor(cv2.imread(str(out)), cv2.COLOR_BGR2GRAY) < 100
    drawn[:, :] &= ~(cv2.imread(str(tmp_path / "p.png"), 0) < 100)
    ys = np.nonzero(drawn[110:390, 110:390].any(axis=1))[0] + 110
    assert ys.size and 220 < (ys.min() + ys.max()) / 2 < 280


def _plain_balloon():
    page = np.full((200, 260, 3), 90, np.uint8)
    cv2.ellipse(page, (130, 100), (110, 80), 0, 0, 360, (0, 0, 0), -1)
    cv2.ellipse(page, (130, 100), (106, 76), 0, 0, 360, (252, 252, 252), -1)
    page[80:96, 80:180] = 0
    page[104:120, 80:180] = 0
    box = {"x": 20, "y": 20, "w": 220, "h": 160}
    inside = np.zeros((box["h"], box["w"]), np.uint8)
    cv2.ellipse(inside, (110, 80), (106, 76), 0, 0, 360, 1, -1)
    return page, box, inside.astype(bool)


def _noisy_lama(calls):
    def fake(roi, mask, **_kwargs):
        calls.append(mask.copy())
        noise = np.random.default_rng(len(calls)).integers(0, 256, roi.shape, dtype=np.uint8)
        return np.where((mask > 0)[..., None], noise, roi)
    return fake


@pytest.mark.parametrize("backend", ["ml", "cv"])
def test_a_plain_balloon_is_painted_to_its_paper_without_running_the_inpainter(monkeypatch, backend):
    page, box, inside = _plain_balloon()
    calls, fills = [], []
    real_fill = scanlate_inpaint._plain_paper_fill
    monkeypatch.setattr(scanlate_inpaint, "_plain_paper_fill",
                        lambda *a: fills.append(real_fill(*a)) or fills[-1])
    monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint", _noisy_lama(calls))
    monkeypatch.setattr(cv2, "inpaint", lambda *a, **k: pytest.fail("OpenCV inpaint ran"))
    before = page.copy()
    scanlate_inpaint.inpaint_region("", box, image=page, inside=inside, backend=backend)
    assert calls == []
    take, colour = fills[0]
    x, y = box["x"] - 4, box["y"] - 4
    crop, old = page[y:y + take.shape[0], x:x + take.shape[1]], before[y:y + take.shape[0], x:x + take.shape[1]]
    assert (crop[take] == colour.astype(np.uint8)).all()
    assert (crop[~take] == old[~take]).all()
    assert (page[:y] == before[:y]).all()


def test_an_erase_reaching_past_the_paper_fill_still_goes_to_the_inpainter(monkeypatch):
    page, box, inside = _plain_balloon()
    page[96:104, 27:40] = 0      # lettering close to the outline
    calls = []
    monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint", _noisy_lama(calls))
    # A stronger erase grows its mask into the ring by the outline that the fill leaves.
    scanlate_inpaint.inpaint_region("", box, image=page, inside=inside, backend="ml", grow=1.5)
    assert len(calls) == 1


# -- Tiered inpainting (ring test) -------------------------------------------

class TestRingFunctions:
    def test_flat_ring_detected(self):
        gray = np.full((50, 50), 200, np.uint8)
        mask = np.zeros((50, 50), bool)
        mask[20:30, 20:30] = True
        vals = scanlate_inpaint._ring_pixels(gray, mask)
        assert len(vals) >= scanlate_inpaint._RING_MIN_PIXELS
        assert scanlate_inpaint._ring_is_flat(vals)

    def test_noisy_ring_not_flat(self):
        rng = np.random.default_rng(42)
        gray = rng.integers(0, 256, (50, 50), dtype=np.uint8)
        mask = np.zeros((50, 50), bool)
        mask[20:30, 20:30] = True
        vals = scanlate_inpaint._ring_pixels(gray, mask)
        assert not scanlate_inpaint._ring_is_flat(vals)

    def test_gradient_ring_detected(self):
        gray = np.zeros((60, 60), np.uint8)
        for r in range(60):
            gray[r, :] = min(255, r * 4)
        mask = np.zeros((60, 60), bool)
        mask[25:35, 25:35] = True
        vals = scanlate_inpaint._ring_pixels(gray, mask)
        coords = scanlate_inpaint._ring_coords(gray, mask)
        assert scanlate_inpaint._ring_is_gradient(vals, coords, gray.shape)

    def test_tier_flat_for_uniform_piece(self):
        gray = np.full((50, 50), 200, np.uint8)
        mask = np.zeros((50, 50), bool)
        mask[20:30, 20:30] = True
        assert scanlate_inpaint._tier_for_piece(gray, mask) == "flat"

    def test_tier_ml_for_noisy_piece(self):
        rng = np.random.default_rng(7)
        gray = rng.integers(0, 256, (50, 50), dtype=np.uint8)
        mask = np.zeros((50, 50), bool)
        mask[20:30, 20:30] = True
        assert scanlate_inpaint._tier_for_piece(gray, mask) == "ml"

    def test_tier_telea_for_gradient_piece(self):
        gray = np.zeros((60, 60), np.uint8)
        for r in range(60):
            gray[r, :] = min(255, r * 4)
        mask = np.zeros((60, 60), bool)
        mask[25:35, 25:35] = True
        assert scanlate_inpaint._tier_for_piece(gray, mask) == "telea"

    def test_ring_is_gradient_returns_false_on_linalg_error(self, monkeypatch):
        vals = np.array([100, 110, 120, 130] * 10, dtype=np.uint8)
        coords = (np.arange(40), np.arange(40))
        monkeypatch.setattr(np.linalg, "lstsq",
                            lambda *a, **k: (_ for _ in ()).throw(np.linalg.LinAlgError("singular")))
        assert scanlate_inpaint._ring_is_gradient(vals, coords, (60, 60)) is False

    def test_ring_pixels_too_few_returns_empty(self):
        gray = np.full((20, 20), 200, np.uint8)
        mask = np.zeros((20, 20), bool)
        mask[0:20, 0:20] = True
        vals = scanlate_inpaint._ring_pixels(gray, mask)
        assert len(vals) == 0

    def test_flat_fill_piece_no_op_when_ring_too_thin(self):
        roi = np.full((20, 20, 3), 200, np.uint8)
        gray = np.full((20, 20), 200, np.uint8)
        mask = np.zeros((20, 20), bool)
        mask[0:20, 0:20] = True
        original = roi.copy()
        scanlate_inpaint._flat_fill_piece(roi, gray, mask)
        np.testing.assert_array_equal(roi, original)


class TestTieredInpaint:
    def test_flat_pieces_skip_lama(self, monkeypatch):
        """A balloon on plain paper: every piece is flat, LaMa never runs."""
        page = np.full((200, 200, 3), 220, np.uint8)
        page[80:120, 80:120] = 30  # dark lettering
        mask = np.zeros((200, 200), np.uint8)
        mask[80:120, 80:120] = 255
        gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
        calls = []
        monkeypatch.setattr(scanlate_inpaint, "_ml_inpaint_region",
                            lambda *a, **k: (calls.append(1), (None, None))[1])
        result, err = scanlate_inpaint.tiered_inpaint(
            page[0:200, 0:200], mask[0:200, 0:200], gray[0:200, 0:200],
            page, (0, 0, 200, 200), None, "ml", None, None, False)
        assert calls == [], "LaMa should not run for a flat region"
        assert result is not None

    def test_noisy_pieces_go_to_lama(self, monkeypatch):
        """A region with noisy surroundings must go to LaMa."""
        rng = np.random.default_rng(99)
        page = rng.integers(0, 256, (200, 200, 3), dtype=np.uint8)
        mask = np.zeros((200, 200), np.uint8)
        mask[80:120, 80:120] = 255
        gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
        calls = []

        def fake_ml(*args, **kwargs):
            calls.append(1)
            return page[0:200, 0:200].copy(), None
        monkeypatch.setattr(scanlate_inpaint, "_ml_inpaint_region", fake_ml)
        result, _ = scanlate_inpaint.tiered_inpaint(
            page[0:200, 0:200], mask[0:200, 0:200], gray[0:200, 0:200],
            page, (0, 0, 200, 200), None, "ml", None, None, False)
        assert len(calls) == 1, "LaMa should run for a noisy region"

    def test_mixed_pieces_only_noisy_to_lama(self, monkeypatch):
        """Two mask pieces: one flat, one noisy. Only the noisy one goes to LaMa."""
        page = np.full((200, 300, 3), 220, np.uint8)
        rng = np.random.default_rng(42)
        page[80:120, 200:260] = rng.integers(0, 256, (40, 60, 3), dtype=np.uint8)
        page[80:120, 50:90] = 30  # dark text on white

        mask = np.zeros((200, 300), np.uint8)
        mask[80:120, 50:90] = 255   # flat piece
        mask[80:120, 200:240] = 255  # noisy piece
        gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)

        ml_masks = []

        def fake_ml(img, roi, ml_mask, *args, **kwargs):
            ml_masks.append(ml_mask.copy())
            return roi.copy(), None
        monkeypatch.setattr(scanlate_inpaint, "_ml_inpaint_region", fake_ml)

        result, _ = scanlate_inpaint.tiered_inpaint(
            page[0:200, 0:300], mask[0:200, 0:300], gray[0:200, 0:300],
            page, (0, 0, 300, 200), None, "ml", None, None, False)
        assert len(ml_masks) == 1
        # The flat piece (cols 50-90) should NOT be in the LaMa mask
        assert ml_masks[0][90, 60] == 0, "Flat piece should not go to LaMa"
        # The noisy piece (cols 200-240) should be in the LaMa mask
        assert ml_masks[0][100, 220] == 255, "Noisy piece should go to LaMa"

    def test_gradient_pieces_use_telea_not_lama(self, monkeypatch):
        """A balloon on a gradient background: telea tier handles it, LaMa never runs."""
        page = np.zeros((200, 200, 3), np.uint8)
        for r in range(200):
            page[r, :] = min(255, r * 2)
        page[80:120, 80:120] = 30
        mask = np.zeros((200, 200), np.uint8)
        mask[80:120, 80:120] = 255
        gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
        calls = []
        monkeypatch.setattr(scanlate_inpaint, "_ml_inpaint_region",
                            lambda *a, **k: (calls.append(1), (None, None))[1])
        result, err = scanlate_inpaint.tiered_inpaint(
            page[0:200, 0:200], mask[0:200, 0:200], gray[0:200, 0:200],
            page, (0, 0, 200, 200), None, "ml", None, None, False)
        assert calls == [], "LaMa should not run for a gradient region"
        assert result is not None

    def test_empty_mask_returns_copy(self, monkeypatch):
        """An all-zero mask returns a copy of the ROI without touching LaMa."""
        page = np.full((100, 100, 3), 180, np.uint8)
        mask = np.zeros((100, 100), np.uint8)
        gray = np.full((100, 100), 180, np.uint8)
        calls = []
        monkeypatch.setattr(scanlate_inpaint, "_ml_inpaint_region",
                            lambda *a, **k: (calls.append(1), (None, None))[1])
        result, err = scanlate_inpaint.tiered_inpaint(
            page, mask, gray, page, (0, 0, 100, 100), None, "ml", None, None, False)
        assert calls == []
        assert result is not None
        np.testing.assert_array_equal(result, page)

    def test_lama_failure_keeps_flat_fills(self, monkeypatch):
        """When LaMa fails, flat pieces are still filled and returned."""
        page = np.full((200, 300, 3), 220, np.uint8)
        rng = np.random.default_rng(42)
        page[80:120, 200:260] = rng.integers(0, 256, (40, 60, 3), dtype=np.uint8)
        page[80:120, 50:90] = 30

        mask = np.zeros((200, 300), np.uint8)
        mask[80:120, 50:90] = 255
        mask[80:120, 200:240] = 255
        gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)

        monkeypatch.setattr(scanlate_inpaint, "_ml_inpaint_region",
                            lambda *a, **k: (None, "LaMa unavailable"))
        result, err = scanlate_inpaint.tiered_inpaint(
            page[0:200, 0:300], mask[0:200, 0:300], gray[0:200, 0:300],
            page, (0, 0, 300, 200), None, "ml", None, None, False)
        assert result is not None, "flat pieces should still be filled even when LaMa fails"
        assert err == "LaMa unavailable"

    def test_inpaint_region_uses_tiered_path(self, monkeypatch):
        """inpaint_region() with backend='ml' calls tiered_inpaint, not _ml_inpaint_region directly."""
        page = np.full((200, 200, 3), 220, np.uint8)
        page[80:120, 80:120] = 30
        box = {"x": 70, "y": 70, "w": 70, "h": 70}

        tiered_calls = []
        real_tiered = scanlate_inpaint.tiered_inpaint

        def spy(*args, **kwargs):
            tiered_calls.append(1)
            return real_tiered(*args, **kwargs)
        monkeypatch.setattr(scanlate_inpaint, "tiered_inpaint", spy)
        monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda _: "ml")
        scanlate_inpaint.inpaint_region("", box, image=page, backend="ml")
        assert tiered_calls, "inpaint_region should call tiered_inpaint"
