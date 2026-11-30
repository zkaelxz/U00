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


# ---------------------------------------------------------------------------
# Koharu RF-DETR 2XL detection
# ---------------------------------------------------------------------------

class _FakeDetections:
    """Mimics supervision.Detections returned by rfdetr model.predict()."""
    def __init__(self, xyxy, class_id, confidence, mask=None):
        self.xyxy = np.array(xyxy, dtype=np.float32) if len(xyxy) else np.empty((0, 4), dtype=np.float32)
        self.class_id = np.array(class_id, dtype=int) if len(class_id) else np.empty(0, dtype=int)
        self.confidence = np.array(confidence, dtype=np.float32) if confidence is not None else None
        self.mask = np.array(mask, dtype=bool) if mask is not None else None

    def __len__(self):
        return len(self.xyxy)


class _FakeKoharuModel:
    def __init__(self, detections):
        self._detections = detections

    def predict(self, image, threshold=0.5):
        return self._detections


class TestKoharuDetection:
    def test_koharu_returns_boxes_with_masks(self, monkeypatch):
        h, w = 200, 300
        mask = np.zeros((1, h, w), dtype=bool)
        mask[0, 50:100, 60:140] = True
        dets = _FakeDetections(
            xyxy=[[60.0, 50.0, 140.0, 100.0]],
            class_id=[2],  # bubble
            confidence=[0.9],
            mask=mask,
        )
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: _FakeKoharuModel(dets))
        boxes = scanlate_detect.detect_bubbles_koharu("dummy.png",
                                                       image=np.zeros((h, w, 3), np.uint8))
        assert len(boxes) == 1
        assert boxes[0]["label"] == "bubble"
        assert boxes[0]["confidence"] == pytest.approx(0.9, abs=0.01)
        assert boxes[0]["mask"].shape == (h, w)
        assert boxes[0]["mask"].dtype == bool

    def test_koharu_multiple_classes(self, monkeypatch):
        h, w = 200, 300
        masks = np.zeros((3, h, w), dtype=bool)
        masks[0, 10:30, 10:50] = True   # text
        masks[1, 40:60, 60:100] = True  # onomatopoeia
        masks[2, 80:150, 20:280] = True  # bubble
        dets = _FakeDetections(
            xyxy=[[10, 10, 50, 30], [60, 40, 100, 60], [20, 80, 280, 150]],
            class_id=[0, 1, 2],
            confidence=[0.85, 0.7, 0.95],
            mask=masks,
        )
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: _FakeKoharuModel(dets))
        boxes = scanlate_detect.detect_bubbles_koharu("dummy.png",
                                                       image=np.zeros((h, w, 3), np.uint8))
        labels = {b["label"] for b in boxes}
        assert labels == {"text", "onomatopoeia", "bubble"}

    def test_koharu_filters_out_panel_class(self, monkeypatch):
        """Panel boxes are page layout, not text regions — returning them puts
        placeholder text on art and suppresses real bubbles they overlap."""
        h, w = 400, 300
        masks = np.zeros((3, h, w), dtype=bool)
        masks[0, 10:50, 10:100] = True    # bubble inside panel
        masks[1, 200:250, 50:150] = True   # text region
        masks[2, 0:300, 0:300] = True      # panel covering full page
        dets = _FakeDetections(
            xyxy=[[10, 10, 100, 50], [50, 200, 150, 250], [0, 0, 300, 300]],
            class_id=[2, 0, 3],  # bubble, text, panel
            confidence=[0.90, 0.80, 0.95],
            mask=masks,
        )
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: _FakeKoharuModel(dets))
        boxes = scanlate_detect.detect_bubbles_koharu("dummy.png",
                                                       image=np.zeros((h, w, 3), np.uint8))
        labels = [b["label"] for b in boxes]
        assert "panel" not in labels
        assert "bubble" in labels
        assert "text" in labels
        assert len(boxes) == 2

    def test_koharu_bubble_not_suppressed_by_panel_in_dispatcher(self, monkeypatch):
        """A bubble that overlaps a panel must survive dedupe_overlapping_boxes
        because panels are filtered before deduplication."""
        h, w = 400, 300
        masks = np.zeros((2, h, w), dtype=bool)
        masks[0, 50:100, 50:150] = True   # bubble
        masks[1, 0:300, 0:300] = True      # panel
        dets = _FakeDetections(
            xyxy=[[50, 50, 150, 100], [0, 0, 300, 300]],
            class_id=[2, 3],  # bubble, panel
            confidence=[0.84, 0.92],
            mask=masks,
        )
        monkeypatch.setattr(scanlate_detect, "koharu_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: _FakeKoharuModel(dets))
        boxes = scanlate_detect.detect_bubbles("dummy.png", backend="auto",
                                                image=np.zeros((h, w, 3), np.uint8))
        assert len(boxes) == 1
        assert boxes[0]["label"] == "bubble"

    def test_koharu_no_mask_still_returns_boxes(self, monkeypatch):
        dets = _FakeDetections(
            xyxy=[[10, 20, 50, 60]],
            class_id=[2],
            confidence=[0.8],
            mask=None,
        )
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: _FakeKoharuModel(dets))
        boxes = scanlate_detect.detect_bubbles_koharu("dummy.png",
                                                       image=np.zeros((100, 100, 3), np.uint8))
        assert len(boxes) == 1
        assert "mask" not in boxes[0]

    def test_dispatcher_prefers_koharu_when_cached(self, monkeypatch):
        dets = _FakeDetections(
            xyxy=[[10, 10, 50, 50]],
            class_id=[2],
            confidence=[0.9],
            mask=np.zeros((1, 100, 100), dtype=bool),
        )
        monkeypatch.setattr(scanlate_detect, "koharu_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: _FakeKoharuModel(dets))
        boxes = scanlate_detect.detect_bubbles("dummy.png", backend="auto",
                                                image=np.zeros((100, 100, 3), np.uint8))
        assert len(boxes) == 1

    def test_dispatcher_koharu_fallback_on_import_error(self, monkeypatch):
        def fails(hf_token=None):
            raise ImportError("rfdetr not installed")
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", fails)
        with pytest.raises(scanlate_detect.BubbleModelUnavailable, match="rfdetr"):
            scanlate_detect.detect_bubbles("dummy.png", backend="koharu",
                                            image=np.zeros((100, 100, 3), np.uint8))

    def test_koharu_reading_order(self, monkeypatch):
        """Boxes come back sorted top-to-bottom then right-to-left."""
        h, w = 300, 200
        dets = _FakeDetections(
            xyxy=[[10, 200, 50, 250], [10, 10, 50, 50], [100, 100, 150, 150]],
            class_id=[2, 2, 2],
            confidence=[0.9, 0.9, 0.9],
            mask=None,
        )
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: _FakeKoharuModel(dets))
        boxes = scanlate_detect.detect_bubbles_koharu("dummy.png",
                                                       image=np.zeros((h, w, 3), np.uint8))
        ys = [b["y"] for b in boxes]
        assert ys == sorted(ys)

    def test_dispatcher_koharu_general_error_raises_unavailable(self, monkeypatch):
        def fails(hf_token=None):
            raise RuntimeError("GPU out of memory")
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", fails)
        with pytest.raises(scanlate_detect.BubbleModelUnavailable, match="Koharu detector failed"):
            scanlate_detect.detect_bubbles("dummy.png", backend="koharu",
                                            image=np.zeros((100, 100, 3), np.uint8))

    def test_release_koharu_model_clears_cache(self):
        scanlate_detect.__dict__["_koharu_model"] = object()
        try:
            scanlate_detect.release_koharu_model()
            assert "_koharu_model" not in scanlate_detect.__dict__
        finally:
            scanlate_detect.__dict__.pop("_koharu_model", None)

    def test_koharu_weights_cached_false_without_huggingface_hub(self, monkeypatch):
        monkeypatch.setattr(scanlate_detect, "koharu_weights_cached",
                            scanlate_detect.koharu_weights_cached)
        import importlib
        import sys
        # Ensure huggingface_hub is not importable.
        saved = sys.modules.get("huggingface_hub")
        sys.modules["huggingface_hub"] = None
        try:
            assert scanlate_detect.koharu_weights_cached() is False
        finally:
            if saved is not None:
                sys.modules["huggingface_hub"] = saved
            else:
                sys.modules.pop("huggingface_hub", None)


# ---------------------------------------------------------------------------
# Room-based balloon splitting
# ---------------------------------------------------------------------------

def _hourglass_mask(h, w, waist_y, waist_width, lobe_width):
    """A mask shaped like two lobes connected by a narrow waist."""
    mask = np.zeros((h, w), dtype=np.uint8)
    cx = w // 2
    for y in range(h):
        if y < waist_y:
            frac = (waist_y - y) / waist_y
            half = waist_width // 2 + int(frac * (lobe_width // 2 - waist_width // 2))
        elif y == waist_y:
            half = waist_width // 2
        else:
            frac = (y - waist_y) / (h - 1 - waist_y) if h - 1 > waist_y else 0
            half = waist_width // 2 + int(frac * (lobe_width // 2 - waist_width // 2))
        mask[y, max(0, cx - half):min(w, cx + half + 1)] = 1
    return mask


class TestRoomSplitting:
    def test_hourglass_splits_into_two_rooms(self):
        h, w = 200, 100
        roi_mask = _hourglass_mask(h, w, waist_y=100, waist_width=8, lobe_width=80)
        full_mask = np.zeros((300, 200), dtype=bool)
        full_mask[50:250, 50:150] = roi_mask.astype(bool)
        box = {"x": 50, "y": 50, "w": 100, "h": 200, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        assert len(rooms) == 2
        for r in rooms:
            assert r["mask"].shape == full_mask.shape
            assert r["mask"].dtype == bool
            assert r["w"] > 0 and r["h"] > 0

    def test_round_balloon_stays_whole(self):
        """A single round balloon has no waist and should not be split."""
        full_mask = np.zeros((200, 200), dtype=bool)
        yy, xx = np.ogrid[:200, :200]
        full_mask[((yy - 100) ** 2 + (xx - 100) ** 2) < 80 ** 2] = True
        box = {"x": 0, "y": 0, "w": 200, "h": 200, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        assert len(rooms) == 1

    def test_no_mask_returns_original(self):
        box = {"x": 10, "y": 10, "w": 100, "h": 100, "label": "bubble", "confidence": 0.9}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        assert rooms == [box]

    def test_small_box_skips_splitting(self):
        full_mask = np.zeros((100, 100), dtype=bool)
        full_mask[10:50, 10:50] = True
        box = {"x": 0, "y": 0, "w": 40, "h": 40, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        assert len(rooms) == 1

    def test_rooms_preserve_box_keys(self):
        h, w = 200, 100
        roi_mask = _hourglass_mask(h, w, waist_y=100, waist_width=8, lobe_width=80)
        full_mask = np.zeros((300, 200), dtype=bool)
        full_mask[50:250, 50:150] = roi_mask.astype(bool)
        box = {"x": 50, "y": 50, "w": 100, "h": 200, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        for r in rooms:
            assert r["label"] == "bubble"
            assert "confidence" in r

    def test_tiny_room_filtered_out(self):
        """A waist that cuts off a tiny sliver should not produce a second room."""
        full_mask = np.zeros((300, 200), dtype=bool)
        # Big lobe
        full_mask[50:230, 60:160] = True
        # Tiny connection + tiny lobe
        full_mask[230:235, 95:105] = True
        full_mask[235:245, 90:110] = True
        box = {"x": 50, "y": 50, "w": 120, "h": 200, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        assert len(rooms) == 1

    def test_horizontal_hourglass_splits(self):
        """A horizontally oriented balloon with a waist should also split."""
        h, w = 100, 200
        roi_mask = _hourglass_mask(w, h, waist_y=100, waist_width=8, lobe_width=80).T
        full_mask = np.zeros((200, 300), dtype=bool)
        full_mask[50:150, 50:250] = roi_mask.astype(bool)
        box = {"x": 50, "y": 50, "w": 200, "h": 100, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        assert len(rooms) == 2

    def test_sparse_mask_returns_original(self):
        """A mask with <10% fill is returned as-is."""
        full_mask = np.zeros((300, 200), dtype=bool)
        full_mask[100, 100] = True
        box = {"x": 50, "y": 50, "w": 100, "h": 200, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        rooms = scanlate_balloons.split_balloon_rooms(box)
        assert rooms == [box]


# ---------------------------------------------------------------------------
# Additional Koharu detection coverage
# ---------------------------------------------------------------------------

class TestKoharuDetectionExtra:
    def test_dispatcher_koharu_non_network_error(self, monkeypatch):
        """A non-import, non-network error in koharu still raises BubbleModelUnavailable."""
        def fails(hf_token=None):
            raise RuntimeError("GPU out of memory")
        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", fails)
        monkeypatch.setattr("whisper_models.is_network_error", lambda exc: False)
        with pytest.raises(scanlate_detect.BubbleModelUnavailable, match="GPU out of memory"):
            scanlate_detect.detect_bubbles("dummy.png", backend="koharu",
                                            image=np.zeros((100, 100, 3), np.uint8))

    def test_release_koharu_model_clears_cache(self):
        scanlate_detect.__dict__["_koharu_model"] = object()
        try:
            scanlate_detect.release_koharu_model()
            assert "_koharu_model" not in scanlate_detect.__dict__
        finally:
            scanlate_detect.__dict__.pop("_koharu_model", None)

    def test_release_bubble_model_chains_to_koharu(self):
        scanlate_detect.__dict__["_koharu_model"] = object()
        try:
            scanlate_detect.release_bubble_model()
            assert "_koharu_model" not in scanlate_detect.__dict__
        finally:
            scanlate_detect.__dict__.pop("_koharu_model", None)

    def test_koharu_uses_pil_open_when_no_image(self, monkeypatch, tmp_path):
        """When image=None, detect_bubbles_koharu opens the file via PIL."""
        h, w = 100, 100
        img_path = str(tmp_path / "page.png")
        cv2.imwrite(img_path, np.full((h, w, 3), 200, np.uint8))

        pil_calls = []
        dets = _FakeDetections(xyxy=[[10, 10, 50, 50]], class_id=[2],
                               confidence=[0.9], mask=None)

        class SpyModel:
            def predict(self, image, threshold=0.5):
                pil_calls.append(type(image).__name__)
                return dets

        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: SpyModel())
        boxes = scanlate_detect.detect_bubbles_koharu(img_path, image=None)
        assert len(boxes) == 1
        assert pil_calls == ["Image"]

    def test_koharu_explicit_confidence_is_passed(self, monkeypatch):
        """An explicit confidence threshold is forwarded to model.predict."""
        thresholds = []
        dets = _FakeDetections(xyxy=[], class_id=[], confidence=[], mask=None)

        class ThreshModel:
            def predict(self, image, threshold=0.5):
                thresholds.append(threshold)
                return dets

        monkeypatch.setattr(scanlate_detect, "_load_koharu_model", lambda hf_token=None: ThreshModel())
        scanlate_detect.detect_bubbles_koharu("dummy.png", confidence=0.42,
                                               image=np.zeros((100, 100, 3), np.uint8))
        assert thresholds == [pytest.approx(0.42)]


# ---------------------------------------------------------------------------
# _split_frames integration with pixel masks
# ---------------------------------------------------------------------------

class TestSplitFramesIntegration:
    def test_mask_boxes_go_through_room_splitting(self):
        """_split_frames calls split_balloon_rooms for boxes with a mask key."""
        h, w = 200, 100
        roi_mask = _hourglass_mask(h, w, waist_y=100, waist_width=8, lobe_width=80)
        full_mask = np.zeros((300, 200), dtype=bool)
        full_mask[50:250, 50:150] = roi_mask.astype(bool)
        box = {"x": 50, "y": 50, "w": 100, "h": 200, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        gray = np.full((300, 200), 200, np.uint8)
        pieces, split_parts = scanlate._split_frames([box], gray)
        assert len(pieces) == 2
        assert len(split_parts) == 2

    def test_maskless_boxes_use_lettering_heuristic(self, monkeypatch):
        """Boxes without 'mask' fall through to split_separate_lettering."""
        box = {"x": 10, "y": 10, "w": 100, "h": 100, "label": "bubble", "confidence": 0.9}
        gray = np.full((200, 200), 200, np.uint8)
        monkeypatch.setattr(scanlate, "split_separate_lettering", lambda g, b: [b])
        pieces, split_parts = scanlate._split_frames([box], gray)
        assert len(pieces) == 1
        assert len(split_parts) == 0

    def test_single_room_mask_falls_through_to_lettering(self, monkeypatch):
        """A mask box that produces only one room falls through to lettering split."""
        full_mask = np.zeros((200, 200), dtype=bool)
        yy, xx = np.ogrid[:200, :200]
        full_mask[((yy - 100) ** 2 + (xx - 100) ** 2) < 80 ** 2] = True
        box = {"x": 0, "y": 0, "w": 200, "h": 200, "label": "bubble",
               "confidence": 0.9, "mask": full_mask}
        gray = np.full((200, 200), 200, np.uint8)
        monkeypatch.setattr(scanlate, "split_separate_lettering", lambda g, b: [b])
        pieces, split_parts = scanlate._split_frames([box], gray)
        assert len(pieces) == 1
        assert len(split_parts) == 0
