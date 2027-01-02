"""Tests for the opt-in Hi-SAM text-mask erase (mask cutting, region erase, fallback)."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_art_text, scanlate_render, scanlate_text_mask as tm


def _page_with_lettering():
    page = np.full((200, 300, 3), 255, np.uint8)
    cv2.putText(page, "AB", (100, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 0, 0), 4)
    mask = page[:, :, 0] < 128
    return page, mask


BOX = {"x": 80, "y": 50, "w": 140, "h": 80, "kind": "bubble"}


def test_region_mask_is_cut_to_the_box_and_grown():
    page_mask = np.zeros((200, 300), bool)
    page_mask[100, 100] = True
    page_mask[10, 10] = True  # outside the box: never part of its erase
    local = tm.region_erase_mask(page_mask, BOX)
    assert local.shape == (80, 140)
    assert local[100 - 50, 100 - 80] and local[100 - 50 + 3, 100 - 80 + 3]
    assert local.sum() < 200


def test_a_tall_strip_is_looked_at_in_parts_that_give_one_mask(monkeypatch):
    seen = []

    def view(bgr):
        seen.append(bgr.shape[:2])
        return bgr[:, :, 0] < 128

    monkeypatch.setattr(tm, "_view_mask", view)
    strip = np.full((4400, 760, 3), 255, np.uint8)
    strip[::37, 100:140] = 0
    assert (tm.text_mask(strip) == (strip[:, :, 0] < 128)).all()
    assert seen == [(2300, 760), (2300, 760)]
    seen.clear()
    tm.text_mask(strip[:2200])
    assert seen == [(2200, 760)]


def test_erase_region_removes_masked_lettering_and_leaves_the_rest():
    page, mask = _page_with_lettering()
    page[0:20, 0:20] = (0, 0, 0)  # unmasked dark art outside the box
    assert tm.erase_region(page, BOX, mask)
    assert page[60:120, 90:200].min() > 200
    assert (page[0:20, 0:20] == 0).all()


def test_erase_region_without_lettering_returns_false_and_keeps_the_page():
    page, _ = _page_with_lettering()
    before = page.copy()
    assert not tm.erase_region(page, BOX, np.zeros(page.shape[:2], bool))
    assert (page == before).all()


def test_lettering_the_model_missed_is_still_erased_beside_a_neighbour_it_found(monkeypatch):
    monkeypatch.setattr("scanlate.scanlate_lama.lama_ml_weights_cached", lambda: False)
    page = np.full((200, 300, 3), 255, np.uint8)
    for y in (75, 90, 105):
        cv2.circle(page, (150, y), 2, (0, 0, 0), -1)  # small dots the model found nothing in
    page_mask = np.zeros((200, 300), bool)
    page_mask[60:120, 222:240] = True  # the next balloon's lettering, just outside this box
    assert tm.region_erase_mask(page_mask, BOX).sum() > tm._MIN_MASK_PX
    scanlate_render.erase_lettering("p.png", BOX, page, None, text_mask=page_mask)
    assert page[50:130, 80:220].min() > 200


def _page_with_a_mark_the_model_half_found(monkeypatch, found_down_to):
    monkeypatch.setattr("scanlate.scanlate_lama.lama_ml_weights_cached", lambda: False)
    page = np.full((200, 300, 3), 255, np.uint8)
    page[70:100, 150:154] = 0
    page_mask = np.zeros((200, 300), bool)
    page_mask[70:found_down_to, 150:154] = True
    return page, page_mask


def test_a_stroke_the_model_found_most_of_is_erased_whole(monkeypatch):
    page, page_mask = _page_with_a_mark_the_model_half_found(monkeypatch, found_down_to=82)
    grown = tm.region_erase_mask(page_mask, BOX)
    assert not grown[48, 71]  # the grown mask stops above the stroke's foot (y 98)
    assert tm.erase_region(page, BOX, page_mask)
    assert page[50:130, 80:220].min() > 200


def test_a_stroke_that_runs_out_of_the_box_is_erased_whole(monkeypatch):
    page, page_mask = _page_with_a_mark_the_model_half_found(monkeypatch, found_down_to=95)
    assert tm.erase_region(page, {**BOX, "h": 44}, page_mask)  # the box ends at y 94
    assert page[50:130, 80:220].min() > 200


def test_a_line_the_mask_only_brushes_stays(monkeypatch):
    page, page_mask = _page_with_a_mark_the_model_half_found(monkeypatch, found_down_to=100)
    cv2.line(page, (156, 72), (190, 72), (0, 0, 0), 2)  # art beside the stroke, its end under the grown mask
    assert tm.region_erase_mask(page_mask, BOX)[22, 77]
    assert tm.erase_region(page, BOX, page_mask)
    assert page[71:74, 165:190].min(axis=0).max() < 60


def test_a_mark_joined_to_the_balloon_outline_stays(monkeypatch):
    page, page_mask = _page_with_a_mark_the_model_half_found(monkeypatch, found_down_to=88)
    page[100:102, 150:156] = 0  # the outline, joined to the mark's foot
    inside = np.zeros((80, 140), bool)
    inside[:50] = True
    assert tm.erase_region(page, BOX, page_mask, inside)
    assert page[96:102, 150:154].max() < 60


def test_a_long_line_the_model_found_most_of_is_not_followed(monkeypatch):
    page, page_mask = _page_with_a_mark_the_model_half_found(monkeypatch, found_down_to=100)
    page[70:124, 150:154] = 0
    assert tm.erase_region(page, BOX, page_mask)
    assert page[112:124, 150:154].max() < 60


def test_a_line_right_under_an_erased_stroke_keeps_its_ink(monkeypatch):
    page, page_mask = _page_with_a_mark_the_model_half_found(monkeypatch, found_down_to=90)
    page[101:103, 100:200] = 0  # 1 px below the stroke's foot
    before = page[101:103, 100:200].copy()
    assert tm.erase_region(page, BOX, page_mask)
    assert page[80:96, 145:160].min() > 200
    assert np.array_equal(page[101:103, 100:200], before)


def test_a_small_balloon_on_a_black_panel_loses_the_whole_stroke(monkeypatch):
    monkeypatch.setattr("scanlate.scanlate_lama.lama_ml_weights_cached", lambda: False)
    page = np.zeros((200, 300, 3), np.uint8)
    page[82:114, 132:168] = 255
    page[88:110, 148:152] = 0
    page_mask = np.zeros((200, 300), bool)
    page_mask[88:98, 148:152] = True
    box = {"x": 133, "y": 84, "w": 34, "h": 22, "kind": "bubble"}
    assert tm.erase_region(page, box, page_mask, np.ones((22, 34), bool))
    assert page[84:112, 140:160].min() > 200


def _page_with_art_under_the_grown_mask(monkeypatch, ground=(255, 255, 255)):
    """A letter stroke with a drawn line starting under its grown mask, and a model that notes what it is asked to fill."""
    asked = []

    def fill(roi, mask, allow_download=False):
        asked.append(mask > 0)
        out = roi.copy()
        out[mask > 0] = ground
        return out
    monkeypatch.setattr("scanlate.scanlate_lama.lama_ml_weights_cached", lambda: True)
    monkeypatch.setattr("scanlate.scanlate_lama._run_ml_inpaint", fill)
    page = np.full((200, 300, 3), ground, np.uint8)
    page[70:100, 150:154] = 0
    page_mask = page[:, :, 0] < 100
    page[80:83, 157:210] = 0
    return page, page_mask, asked


def test_a_drawn_line_beside_the_lettering_is_not_cut(monkeypatch):
    page, page_mask, _ = _page_with_art_under_the_grown_mask(monkeypatch)
    assert tm.region_erase_mask(page_mask, BOX)[80 - 50, 158 - 80]
    assert tm.erase_region(page, BOX, page_mask)
    assert page[80:83, 157:210].max() == 0
    assert page[70:100, 150:154].min() == 255


def test_clean_ground_is_kept_for_the_fill_only_where_art_is_in_the_way(monkeypatch):
    page, page_mask, asked = _page_with_art_under_the_grown_mask(monkeypatch)
    shade = np.linspace(255, 135, 300)[None, :, None]       # lettering on flat ground never reaches the model
    page[:] = np.where(page == 0, 0, shade).astype(np.uint8)
    plain = page.copy()
    plain[80:83, 157:210] = shade[:, 157:210]
    assert tm.erase_region(page, BOX, page_mask) and tm.erase_region(plain, BOX, page_mask)
    beside_art, without_art = asked
    assert beside_art.sum() < 0.8 * without_art.sum()  # far more than the line's own few pixels
    assert without_art.sum() == tm.region_erase_mask(page_mask, BOX).sum()


def test_a_halo_goes_with_its_lettering_even_beside_art(monkeypatch):
    page, page_mask, asked = _page_with_art_under_the_grown_mask(monkeypatch, ground=(120, 120, 120))
    glow = cv2.dilate(page_mask.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
    page[glow & (page[:, :, 0] == 120)] = 200
    assert tm.erase_region(page, BOX, page_mask)
    assert asked[0].sum() == tm.region_erase_mask(page_mask, BOX).sum()
    assert (page[66:104, 145:158] == 120).all()


def _page_with_lettering_over_two_colours(noise=0):
    page = np.full((200, 300, 3), (180, 190, 240), np.uint8)
    page[:, 150:] = (248, 254, 252)
    if noise:
        page = (page - np.random.default_rng(0).integers(0, noise, page.shape)).astype(np.uint8)
    erase = np.zeros((200, 300), bool)
    erase[80:110, 110:190] = True
    page[erase] = 0
    art = np.zeros((200, 300), bool)
    art[70:78, 140:160] = True
    page[art] = 30
    return page, erase, art


def test_lettering_across_two_flat_colours_leaves_a_clean_edge():
    page, erase, art = _page_with_lettering_over_two_colours()
    filled, left = tm._fill_two_tones(page, erase, art)
    assert (filled[85:110, 110:146] == (180, 190, 240)).all()
    assert (filled[85:110, 154:190] == (248, 254, 252)).all()
    assert (filled[~erase] == page[~erase]).all()
    assert not left[82:].any()


def test_the_rim_beside_art_is_left_for_the_model():
    page, erase, art = _page_with_lettering_over_two_colours()
    art[76:80, 140:160] = True
    _, left = tm._fill_two_tones(page, erase, art)
    assert left[80, 150] and not left[90, 150]


def test_drawn_ground_is_never_filled_flat():
    page, erase, art = _page_with_lettering_over_two_colours(noise=120)
    filled, left = tm._fill_two_tones(page, erase, art)
    assert filled is page and left is erase


def test_paper_that_is_a_little_uneven_is_left_to_the_model():
    page, erase, art = _page_with_lettering_over_two_colours()
    page[~erase & ~art] = 250
    page[:, 150:][~(erase | art)[:, 150:]] = 243
    filled, left = tm._fill_two_tones(page, erase, art)
    assert filled is page and left is erase


def test_an_erase_across_two_colours_asks_the_model_for_the_rim_only(monkeypatch):
    page, page_mask, _ = _page_with_lettering_over_two_colours()
    page[40:79, 146:152] = 30  # the drawing the grown mask reaches
    asked = []

    def fill(roi, mask, allow_download=False):
        asked.append(int((mask > 0).sum()))
        return roi
    monkeypatch.setattr("scanlate.scanlate_lama.lama_ml_weights_cached", lambda: True)
    monkeypatch.setattr("scanlate.scanlate_lama._run_ml_inpaint", fill)
    assert tm.erase_region(page, {"x": 90, "y": 50, "w": 120, "h": 90, "kind": "bubble"}, page_mask)
    assert (page[85:110, 110:146] == (180, 190, 240)).all()
    assert (page[85:110, 154:190] == (248, 254, 252)).all()
    assert asked[0] < 0.1 * page_mask.sum()


def test_balloon_shape_limits_the_erase():
    page, mask = _page_with_lettering()
    inside = np.zeros((80, 140), bool)  # nothing inside the balloon: nothing erased
    assert not tm.erase_region(page, BOX, mask, inside)


def _loose_sign_page():
    """A big sign box: lettering at its left, a drawn figure (a filled block) at its right."""
    page = np.full((200, 300, 3), 230, np.uint8)
    page[40:160, 50:58] = 0
    page[40:48, 50:90] = 0
    mask = page[:, :, 0] == 0
    page[40:160, 150:250] = 90
    return page, mask


def _flat_fill(roi, mask, **_kwargs):
    out = roi.copy()
    out[np.asarray(mask) > 0] = 230
    return out


_LOOSE = {"x": 30, "y": 20, "w": 240, "h": 160, "kind": "sign"}


@pytest.mark.parametrize("kind", ["sign", "sfx"])
def test_a_loose_sign_box_loses_its_lettering_and_keeps_the_figure_beside_it(kind):
    page, mask = _loose_sign_page()
    scanlate_render.erase_lettering("p.png", {**_LOOSE, "kind": kind}, page, None, text_mask=mask)
    assert page[mask].min() > 200
    assert (page[40:160, 150:250] == 90).all()


def test_a_sign_box_filled_by_its_lettering_is_still_painted_whole(monkeypatch):
    page, mask = _loose_sign_page()
    mask[40:160:20, 50:95] = True
    page[:, :45] = 200          # on two tones, so no one colour can go over all of it
    whole = []
    monkeypatch.setattr(scanlate_render, "inpaint_region", lambda _path, box, **_k: whole.append(box))
    sign = {"x": 45, "y": 35, "w": 55, "h": 130, "kind": "sign"}
    scanlate_render.erase_lettering("p.png", sign, page, None, text_mask=mask)
    assert len(whole) == 1


def _on_black(rim=0):
    page, letters = np.full((200, 300, 3), 12, np.uint8), np.zeros((200, 300, 3), np.uint8)
    for box in ((90, 80, 130, 88), (106, 80, 114, 130), (150, 80, 158, 130), (150, 100, 190, 108)):
        cv2.rectangle(page, (box[0] - rim, box[1] - rim), (box[2] + rim, box[3] + rim), (250,) * 3, -1)
        cv2.rectangle(letters, box[:2], box[2:], (255,) * 3, -1)
    if rim:
        page[letters > 0] = 12
    return page, letters[..., 0] > 0


@pytest.mark.parametrize("kind", ["sign", "sfx"])
@pytest.mark.parametrize("rim", [0, 6])
def test_lettering_alone_on_a_black_panel_leaves_plain_black(kind, rim):
    page, letters = _on_black(rim)
    box = {"x": 84, "y": 74, "w": 114, "h": 64, "kind": kind}
    scanlate_render.erase_lettering("p.png", box, page, None, text_mask=letters)
    assert (page == 12).all()


@pytest.mark.parametrize("drawn", ["a figure in the box", "a plate under the letters", "art round the box"])
def test_a_box_that_holds_more_than_lettering_is_not_painted_over(drawn):
    page, letters = _on_black()
    box = {"x": 84, "y": 74, "w": 114, "h": 64, "kind": "sign"}
    if drawn == "a figure in the box":
        page[112:134, 166:194] = 120
    elif drawn == "a plate under the letters":
        page[76:136, 86:196] = np.where(letters[76:136, 86:196, None], 12, 250)
    else:
        page[66:72, 60:220] = 90
    before = page.copy()
    assert not tm.clear_on_flat_ground(page, letters, box) and (page == before).all()


def test_a_face_between_two_large_letters_stays():
    page, letters = np.full((400, 420, 3), 250, np.uint8), np.zeros((400, 420), bool)
    letters[60:340, 60:110] = letters[60:340, 310:360] = True
    page[letters] = 0
    cv2.circle(page, (210, 200), 60, (30, 30, 30), 3)
    before = page.copy()
    assert not tm.clear_on_flat_ground(page, letters, {"x": 50, "y": 50, "w": 320, "h": 300, "kind": "sfx"})
    assert (page == before).all()


def _two_words():
    page, found, missed = np.full((200, 300, 3), 230, np.uint8), np.zeros((200, 300), bool), np.zeros((200, 300), bool)
    for x in range(50, 250, 40):
        found[50:80, x:x + 8] = missed[110:140, x:x + 8] = True
    page[found | missed] = 0
    return page, found, missed


@pytest.mark.parametrize("kind", ["sign", "sfx"])
def test_a_word_the_model_missed_in_a_sign_is_still_erased(kind):
    page, found, missed = _two_words()
    whole = page.copy()
    scanlate_render.erase_lettering("p.png", {**_LOOSE, "kind": kind}, whole, None)
    assert whole[missed].mean() > 150, "the old erase already leaves a sound effect's edges alone"
    scanlate_render.erase_lettering("p.png", {**_LOOSE, "kind": kind}, page, None, text_mask=found)
    assert (page == whole).all()


@pytest.mark.parametrize("text,found,erased_whole", [("パチパチ", True, False), ("爆発", True, True), ("パチパチ", False, True)])
def test_the_art_between_the_letters_of_a_kana_sound_effect_is_kept(monkeypatch, text, found, erased_whole):
    whole = []
    monkeypatch.setattr(scanlate_render, "inpaint_region", lambda _path, box, **_k: whole.append(box))
    page, letters = np.full((200, 300, 3), 230, np.uint8), np.zeros((200, 300), bool)
    for x in range(40, 270, 24):
        letters[30:170, x:x + 10] = True
    page[95:105] = 120                               # a lock of hair that runs behind them
    page[letters] = 0
    mask = letters.copy()
    if not found:
        mask[:, 60:] = False                         # one letter is all the model saw
    scanlate_render.erase_lettering("p.png", {**_LOOSE, "kind": "sfx", "source_text": text}, page, None, text_mask=mask)
    assert bool(whole) == erased_whole
    if not whole:
        assert (page[98:102, 56:58] == 120).all() and page[40:80][letters[40:80]].min() > 180


def test_a_speck_of_mask_does_not_stand_in_for_a_signs_lettering():
    page, found, missed = _two_words()
    page[100:180, 180:260] = 0
    speck = np.zeros(found.shape, bool)
    speck[100:103, 100:103] = True
    assert not tm.lettering_beside_a_drawing(page, speck, _LOOSE)


def test_a_long_stroke_of_a_big_title_the_model_found_most_of_is_erased_whole():
    page = np.full((260, 340, 3), 230, np.uint8)
    page[50:140, 60:74] = 20                # 90 px, longer than any stroke inside a balloon
    page[40:220, 180:300] = 90              # a figure
    found = np.zeros((260, 340), bool)
    found[50:98, 60:74] = True
    assert tm.erase_region(page, {"x": 30, "y": 20, "w": 290, "h": 220}, found)
    assert page[50:140, 60:74].min() > 200
    assert (page[60:200, 200:280] == 90).all()


def test_a_long_line_inside_a_balloon_is_not_followed():
    page = np.full((260, 340, 3), 255, np.uint8)
    page[50:140, 60:74] = 20
    found = np.zeros((260, 340), bool)
    found[50:98, 60:74] = True
    inside = np.zeros((220, 290), bool)
    inside[10:210, 10:280] = True
    assert tm.erase_region(page, {"x": 30, "y": 20, "w": 290, "h": 220}, found, inside)
    assert (page[115:140, 62:72] == 20).all()


def test_a_black_ground_is_not_a_drawing_beside_white_lettering():
    page, found, _missed = _two_words()
    assert not tm.lettering_beside_a_drawing(255 - page, found, _LOOSE)


def test_lettering_that_spans_a_loose_box_is_all_of_it():
    page = np.full((200, 300, 3), 230, np.uint8)
    found = np.zeros((200, 300), bool)
    found[25:55, 35:43] = found[145:175, 255:263] = True
    page[found] = 0
    page[90:93, 60:240] = 90            # thin art between the letters
    assert tm.lettering_beside_a_drawing(page, found, _LOOSE)


def test_a_guessed_sign_without_lettering_is_art_and_is_not_erased():
    page = np.full((200, 300, 3), 230, np.uint8)
    empty, lettered = np.zeros((200, 300), bool), np.zeros((200, 300), bool)
    lettered[60:120, 60:70] = True
    guess = {**_LOOSE, "kind_confidence": 0.3, "source_text": "..."}

    def art(mask=empty, **changes):
        return scanlate_render._split_art_signs(page, [{**guess, **changes}], mask)[1]
    assert len(art()) == 1
    assert art(lettered) == [] and art(None) == []
    assert art(source_text="BOOM") == [], "the model misses lettering that the text reader has read"
    assert art(kind_confidence=0.95) == []
    assert art(kind_confidence=0.0) == [], "a box the person drew"
    beside_a_sign = [{**guess, "kind": "sfx"}, {**guess, "kind_confidence": 0.95}]
    assert scanlate_render._split_art_signs(page, beside_a_sign, empty)[1] == [], "a sound effect here was chosen"
    assert art(kind="bubble") == []


def test_a_caption_erase_leaves_the_line_that_runs_past_its_box(monkeypatch):
    from scanlate import scanlate_art_text, scanlate_inpaint, scanlate_lama
    page = np.full((200, 300, 3), 235, np.uint8)
    page[80:120, 100:106] = 0
    page[80:86, 100:130] = 0
    mask = page[:, :, 0] == 0
    page[20:190, 140:143] = 0               # a drawn line through the caption's box
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda _backend: "ml")
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", _flat_fill)
    box = {"x": 90, "y": 70, "w": 70, "h": 60, "kind": "caption"}
    without = page.copy()
    scanlate_art_text.paint_out_captions(without, [box])
    assert without[80:120, 140:143].max() > 200, "the page no longer shows the damage"
    scanlate_art_text.paint_out_captions(page, [box], text_mask=mask)
    assert (page[20:190, 140:143] == 0).all()
    assert page[mask].min() > 200


def _sign_with_lettering_joined_to_art():
    """White ground, a grey drawing hanging into the top of the box, and one letter touching it."""
    import cv2
    page = np.full((160, 260, 3), 255, np.uint8)
    cv2.rectangle(page, (20, 20), (240, 140), (0, 0, 0), 3)
    page[22:46, 112:140] = 120
    mask = np.zeros((160, 260), bool)
    for x in (60, 90, 118, 150, 180):
        mask[46:80, x:x + 16] = True
    page[mask] = 0
    return page[:, :, 0], mask, {"x": 30, "y": 36, "w": 200, "h": 96, "kind": "bubble"}


def test_the_room_of_erased_letters_is_given_back_to_the_layout():
    gray, mask, box = _sign_with_lettering_joined_to_art()
    dented = scanlate_render._layout_mask("p.png", box, gray)
    whole = scanlate_render._layout_mask("p.png", box, gray, mask)
    letter = (slice(12, 42), slice(90, 102))
    assert not dented[letter].any(), "the letter is no longer a dent"
    assert whole[letter].all()
    assert (whole >= dented).all()


def test_a_letter_cut_by_the_box_edge_gives_no_room():
    mask = np.zeros((100, 100), bool)
    mask[20:40, 5:25] = True            # runs out of the box on the left
    mask[60:70, 50:60] = True
    letters = tm.whole_letters(mask, {"x": 10, "y": 10, "w": 80, "h": 80})
    assert letters[50:60, 40:50].all()
    assert not letters[10:30, :15].any()


def test_one_page_mask_serves_every_step_of_a_page(monkeypatch, tmp_path):
    from PIL import Image
    from scanlate import scanlate_art_text
    Image.new("RGB", (240, 120), (255, 255, 255)).save(tmp_path / "p.png")
    mask, made, used = np.zeros((120, 240), bool), [], {}
    monkeypatch.setattr(scanlate_render, "_hisam_page_mask", lambda *_a: made.append(1) or mask)
    split, layout = scanlate_render._split_art_signs, scanlate_render._layout_mask
    monkeypatch.setattr(scanlate_render, "_split_art_signs",
                        lambda page, regions, m=None: used.update(signs=m) or split(page, regions, m))
    monkeypatch.setattr(scanlate_render, "_layout_mask",
                        lambda path, b, gray, m=None: used.update(layout=m) or layout(path, b, gray, m))
    monkeypatch.setattr(scanlate_render, "erase_lettering", lambda *a: used.update(erase=a[5]))
    monkeypatch.setattr(scanlate_art_text, "paint_out_captions",
                        lambda *_a, text_mask=None, **_k: used.update(captions=text_mask) or True)
    balloon = {"x": 20, "y": 20, "w": 60, "h": 40, "kind": "bubble", "source_text": "a", "translated_text": "OK"}
    scanlate_render.process_page(str(tmp_path / "p.png"), [balloon, {**balloon, "x": 130, "kind": "caption"}],
                                 str(tmp_path / "o.png"), notes=[])
    assert made == [1]
    assert set(used) == {"signs", "layout", "erase", "captions"}
    assert all(m is mask for m in used.values())


def test_off_when_the_setting_or_switch_says_so_and_a_note_when_the_model_is_missing(monkeypatch):
    page = np.zeros((10, 10, 3), np.uint8)
    monkeypatch.setenv("BAIHE_HISAM_ERASE", "0")
    notes = []
    assert scanlate_render._hisam_page_mask(page, notes) is None and notes == []
    monkeypatch.setenv("BAIHE_HISAM_ERASE", "1")
    monkeypatch.setattr(tm, "weights_path", lambda: None)
    assert scanlate_render._hisam_page_mask(page, notes) is None
    scanlate_render._hisam_page_mask(page, notes)
    assert [n[1] for n in notes] == ["text_mask_missing"]


def test_a_model_failure_notes_once_and_falls_back(monkeypatch):
    monkeypatch.setenv("BAIHE_HISAM_ERASE", "1")
    monkeypatch.setattr(tm, "weights_path", lambda: "x")

    def boom(_page):
        raise tm.TextMaskUnavailable("no")
    monkeypatch.setattr(tm, "text_mask", boom)
    notes = []
    page = np.zeros((10, 10, 3), np.uint8)
    assert scanlate_render._hisam_page_mask(page, notes) is None
    scanlate_render._hisam_page_mask(page, notes)
    assert [n[1] for n in notes] == ["text_mask_fallback"]


def test_stats_line_records_method_timings_and_regions(monkeypatch):
    monkeypatch.setattr(tm, "_last_peak_vram_mb", 4700.0)
    line = tm.stats_line(True, 9, 0.5, 1.7)
    assert "erase=hisam" in line and "9 regions" in line and "4700 MB" in line
    assert "no mask made" in tm.stats_line(False, 3, 0.0, 0.4)


def test_erase_pass_writes_a_stats_note_only_when_the_model_is_in_use(monkeypatch):
    page = np.full((50, 50, 3), 255, np.uint8)
    monkeypatch.setattr(scanlate_render, "erase_lettering", lambda *a, **k: None)
    monkeypatch.setenv("BAIHE_HISAM_ERASE", "0")
    notes = []
    scanlate_render._erase_lettering_of("p.png", [{}], page, None, notes)
    assert notes == []
    monkeypatch.setenv("BAIHE_HISAM_ERASE", "1")
    monkeypatch.setattr(tm, "weights_path", lambda: None)
    scanlate_render._erase_lettering_of("p.png", [{}], page, None, notes)
    assert [n[1] for n in notes] == ["text_mask_missing"]
    monkeypatch.setattr(tm, "weights_path", lambda: "x")
    monkeypatch.setattr(tm, "text_mask", lambda _p: np.zeros((50, 50), bool))
    notes.clear()
    scanlate_render._erase_lettering_of("p.png", [{}], page, None, notes)
    assert [n[1] for n in notes] == ["erase_stats"]


def test_it_is_on_by_default_and_the_setting_turns_it_off(isolated_db, monkeypatch):
    monkeypatch.delenv("BAIHE_HISAM_ERASE", raising=False)
    assert tm.enabled() is True
    from services import settings_service
    settings_service.set_settings({"scanlate_hisam_erase": False})
    assert tm.enabled() is False


def test_a_failed_load_is_retried_after_the_idle_release(monkeypatch):
    monkeypatch.setattr(tm, "_load_error", "boom")
    with pytest.raises(tm.TextMaskUnavailable):
        tm._load("cpu")
    tm.release()
    assert tm._load_error is None


def test_the_layout_preview_never_loads_the_text_model(tmp_path, monkeypatch):
    page = np.full((240, 400, 3), 255, np.uint8)
    cv2.ellipse(page, (200, 120), (150, 90), 0, 0, 360, (0, 0, 0), 3)
    cv2.imwrite(str(tmp_path / "p.png"), page)
    asked = []
    monkeypatch.setattr(tm, "enabled", lambda: True)
    monkeypatch.setattr(tm, "weights_cached", lambda: True)
    monkeypatch.setattr(tm, "text_mask", lambda bgr: asked.append(1) or np.zeros(bgr.shape[:2], bool))
    region = {**BOX, "id": 1, "font_size": 26, "source_text": "a", "translated_text": "OK"}
    assert scanlate_render.layout_preview(str(tmp_path / "p.png"), [region])["regions"][0]["lines"]
    assert asked == []


def _pale_caption(ground, colour):
    page = np.full((200, 300, 3), ground, np.uint8)
    cv2.putText(page, "AB", (100, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.5, colour, 5)
    return page, (page != ground).any(axis=2), {**BOX, "kind": "caption"}


@pytest.fixture
def scribbling_model(monkeypatch):
    """A model that draws something wherever it is asked to fill."""
    from scanlate import scanlate_inpaint, scanlate_lama
    calls = []

    def scribble(roi, mask, **_kwargs):
        calls.append(int((mask > 0).sum()))
        return np.where((mask > 0)[..., None], np.uint8(7), roi)
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda *_a, **_k: "ml")
    monkeypatch.setattr(scanlate_lama, "lama_ml_weights_cached", lambda: True)
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", scribble)
    return calls


def test_a_pale_coloured_caption_is_erased_where_the_model_found_it(scribbling_model):
    page, letters, box = _pale_caption((255, 255, 255), (150, 215, 150))
    scanlate_art_text.paint_out_captions(page, [box], text_mask=letters)
    assert page.min() >= 250 and not scribbling_model


def test_a_letter_tip_in_a_gap_of_the_found_lettering_goes_with_it(scribbling_model):
    page, _letters, box = _pale_caption((255, 255, 255), (150, 215, 150))
    page[:] = 255
    found = np.zeros(page.shape[:2], bool)
    for y0, y1, x0, x1 in ((70, 74, 100, 160), (92, 96, 100, 160), (70, 96, 100, 104), (70, 96, 124, 128)):
        found[y0:y1, x0:x1] = True
    page[found] = (150, 215, 150)
    page[82:84, 113:115] = (150, 215, 150)      # not under the grown mask
    assert not tm.region_erase_mask(found, box)[82 - 50, 113 - 80]
    scanlate_art_text.paint_out_captions(page, [box], text_mask=found)
    assert page[60:110, 90:170].min() >= 250


def test_only_lettering_on_one_flat_colour_is_filled_without_the_model(scribbling_model):
    page = np.full((120, 300, 3), 230, np.uint8)
    page[:, 200:] = np.linspace(40, 220, 100, dtype=np.uint8)[None, :, None]
    mask = np.zeros((120, 300), np.uint8)
    mask[40:80, 40:100] = mask[40:80, 230:260] = 255
    page[mask > 0] = 10
    rest = tm.fill_flat_ground(page, mask)
    assert (page[40:80, 40:100] == 230).all()
    assert not rest[:, :200].any() and (rest[40:80, 230:260] == 255).all()


@pytest.mark.parametrize("marks", [
    [(np.s_[:42, x:x + 6], 20) for x in (44, 250)],                                 # the tips of two drawings
    [(np.s_[:42, x:x + 4], 190) for x in (50, 90, 180, 248)],                       # pale lines through the lettering
    [(np.s_[60:62], 215)],                                                          # a paler line right across it
])
def test_a_flat_ground_with_a_drawing_running_into_the_lettering_is_left_to_the_model(marks):
    page = np.full((120, 300, 3), 240, np.uint8)
    for area, tone in marks:
        page[area] = tone
    mask = np.zeros((120, 300), np.uint8)
    mask[40:80, 40:260] = 255
    assert (tm.fill_flat_ground(page, mask) == mask).all()


def test_only_the_letters_beside_a_drawing_are_left_to_the_model():
    page = np.full((120, 300, 3), 240, np.uint8)
    page[:4, 150:242] = page[:42, 236:242] = 20         # a drawing's tip at the last letters
    page[36:42, 60:64] = page[36:42, 90:94] = 60        # furigana cut by the box, which the mask missed
    mask = np.zeros((120, 300), np.uint8)
    mask[40:80, 40:260] = 255
    page[mask > 0] = 0
    rest = tm.fill_flat_ground(page, mask, floating=True)
    assert not rest[:, :200].any() and (page[40:80, 40:200] == 240).all()
    assert (rest[40:80, 230:260] == 255).all()


def test_letters_that_run_from_a_plain_pane_onto_a_mottled_wall_are_filled_on_the_pane():
    """The wall is no flat colour, so the whole line went to the model, which put specks on the pane."""
    page = np.full((300, 120, 3), 253, np.uint8)
    page[120:] = 213
    page[120::3, ::2] = 225
    page[118:122, 20:100] = 20                          # the window's frame
    mask = np.zeros((300, 120), np.uint8)
    mask[40:280, 40:80] = 255
    page[mask > 0] = 0
    rest = tm.fill_flat_ground(page, mask, floating=True)
    assert (page[40:100, 40:80] == 253).all() and not rest[40:100].any()
    assert (rest[118:280, 40:80] == 255).all()


def test_faint_print_that_begins_beside_the_lettering_does_not_stop_the_flat_fill():
    page = np.full((120, 300, 3), 255, np.uint8)
    page[80:82, 140:156:2] = 200
    mask = np.zeros((120, 300), np.uint8)
    mask[40:80, 40:260] = 255
    page[mask > 0] = 0
    assert not tm.fill_flat_ground(page, mask).any() and (page[40:80, 40:260] == 255).all()


def test_the_brightness_mask_stays_where_the_model_missed_the_title():
    page, letters, box = _pale_caption((255, 255, 255), (0, 0, 0))
    title = np.where(letters, np.uint8(255), np.uint8(0))
    tag = np.zeros(letters.shape, bool)
    tag[120:128, 200:208] = True                # all the model found, well off the title
    assert tm.caption_letters(tag, title, box) is title
    assert tm.caption_letters(letters, np.zeros_like(title), box).any()


def test_a_coloured_tag_with_its_own_letters_stays_when_the_model_finds_the_title():
    page, letters, box = _pale_caption((255, 255, 255), (150, 215, 150))
    y, x = box["y"] + 4, box["x"] + 4
    tag, tag_letters = np.s_[y:y + 24, x:x + 40], np.s_[y + 8:y + 14, x + 8:x + 30]
    page[tag], page[tag_letters], letters[tag_letters] = (40, 40, 200), (255, 255, 255), True
    before = page.copy()
    scanlate_art_text.paint_out_captions(page, [box], text_mask=letters)
    assert (page[tag] == before[tag]).all() and (page != before).any()


def test_the_outline_of_a_light_guess_that_is_a_balloon_stays():
    page = np.full((300, 400, 3), 255, np.uint8)
    cv2.ellipse(page, (200, 150), (110, 90), 0, 0, 360, (0, 0, 0), 3)
    outline = page[:, :, 0] < 128
    letters = np.zeros(outline.shape, np.uint8)
    for y in (125, 150, 175):                   # a column of small letters close to the outline
        cv2.rectangle(letters, (98, y - 8), (112, y + 8), 1, 3)
    page[letters > 0] = 0
    box = {"x": 85, "y": 55, "w": 230, "h": 190, "kind": "bubble", "kind_rule": "light"}
    scanlate_render.erase_lettering("p.png", box, page, page[:, :, 0].copy(), text_mask=letters > 0)
    kept = page[outline & (letters == 0)].max(axis=1) < 128
    assert (~kept).sum() < 60, "the erase's own growth takes over 150 of the outline's pixels"


@pytest.mark.parametrize("rule, erased", [("light", True), ("detector", False)])
def test_a_letter_that_touches_art_is_erased_only_where_there_is_no_balloon_outline(rule, erased):
    page, letters = _page_with_lettering()
    inside = np.ones((80, 140), bool)
    inside[:, 50:] = False                      # the B, joined to a drawing beside it
    assert tm.erase_region(page, {**BOX, "kind_rule": rule}, letters, inside)
    assert bool(page[60:105, 135:170].min() > 200) is erased


@pytest.mark.parametrize("kind, inside", [("sign", None), ("bubble", np.ones((80, 140), bool))])
def test_lettering_on_a_flat_colour_is_erased_without_the_model(scribbling_model, kind, inside):
    page, letters = _page_with_lettering()
    assert tm.erase_region(page, {**BOX, "kind": kind}, letters, inside)
    assert page[letters].min() >= 250 and not scribbling_model


def _balloon_cut_by_its_panel(paper=255):
    """(page, box, inside, letters): a balloon that runs into its panel's frame, on a striped picture, with
    lettering 5 px from its outline."""
    page = np.full((300, 300, 3), 255, np.uint8)
    page[20:280, 20:280:4] = 60
    balloon = np.zeros(page.shape[:2], np.uint8)
    cv2.ellipse(balloon, (190, 150), (110, 90), 0, 0, 360, 1, -1)
    balloon[:, 250:] = 0
    page[balloon > 0] = (paper if np.isscalar(paper) else paper[balloon > 0][:, None])
    cv2.ellipse(page, (190, 150), (110, 90), 0, 0, 360, (0, 0, 0), 3)
    page[20:280, 250:253], page[:, 253:] = 0, 255
    letters = np.zeros(page.shape[:2], bool)
    for x in (92, 120, 150, 180, 210, 236):
        for y in range(115, 185, 16):
            letters[y:y + 11, x:x + 9:3] = letters[y:y + 11:5, x:x + 9] = True
    page[letters] = 0
    box = {"x": 78, "y": 58, "w": 174, "h": 184, "kind": "bubble", "kind_rule": "detector"}
    return page, box, balloon[58:242, 78:252] > 0, letters


def test_the_model_draws_nothing_on_the_plain_paper_of_a_balloon_cut_by_its_panel(scribbling_model):
    page, box, inside, letters = _balloon_cut_by_its_panel()
    before = page.copy()
    assert tm.erase_region(page, box, letters, inside)
    assert page[cv2.erode(np.pad(inside, ((58, 58), (78, 48))).astype(np.uint8), np.ones((13, 13))) > 0].min() >= 250
    assert sum(scribbling_model) < 0.05 * tm.region_erase_mask(letters, box).sum()   # beside the outline
    outside = np.ones(letters.shape, bool)
    outside[58:242, 78:252] = ~inside
    assert (page[outside] == before[outside]).all()


def test_a_balloon_whose_paper_is_shaded_is_left_to_the_model(scribbling_model):
    shade = np.tile(np.linspace(120, 250, 300).astype(np.uint8), (300, 1))
    page, box, inside, letters = _balloon_cut_by_its_panel(shade)
    before = page.copy()
    assert tm.erase_region(page, box, letters, inside)
    assert scribbling_model and (page[(page != before).any(axis=2)] == 7).all()


def test_a_bit_of_a_letter_the_mask_missed_does_not_bring_the_model_in(scribbling_model):
    page, box, inside, letters = _balloon_cut_by_its_panel()
    page[190:200, 150:154] = 0                  # mostly outside the grown mask, like small print beside a letter
    assert tm.erase_region(page, box, letters, inside)
    assert page[115:180, 100:240].min() >= 250


def test_a_drawing_that_runs_through_a_balloons_lettering_is_left_to_the_model(scribbling_model):
    page, box, inside, letters = _balloon_cut_by_its_panel()
    page[60:240, 164:168] = 90
    letters[60:240, 160:172] = False
    letters[140:150, 140:200] = True
    page[letters] = 0
    assert tm.erase_region(page, box, letters, inside)
    assert scribbling_model


def test_a_pale_line_drawn_behind_a_balloons_letters_is_left_to_the_model(scribbling_model):
    page, box, inside, letters = _balloon_cut_by_its_panel()
    page[105:190, 130:134] = 190                 # its ends beside the lettering are as small as a missed letter
    page[letters] = 0
    assert tm.erase_region(page, box, letters, inside)
    assert (page[135:160, 130:134] == 7).any()


_FLOATING = {**BOX, "kind_rule": "light"}


def _screen(kind, size=(200, 300)):
    page = np.full((*size, 3), 255, np.uint8)
    rows, cols = np.indices(size)
    pitch = 8 if kind == "small dots" else 12
    page[(cols + rows) % pitch < 2 if kind == "hatching" else (cols % pitch < 2) & (rows % pitch < 2)] = 90
    return page


@pytest.mark.parametrize("kind", ["small dots", "sparse dots", "hatching"])
@pytest.mark.parametrize("where", ["balloon", "floating", "caption"])
def test_lettering_on_a_screen_is_left_to_the_model(kind, where):
    page, mask = _screen(kind), np.zeros((200, 300), np.uint8)
    mask[70:130, 50:250] = 255
    blocked = None if where == "caption" else np.pad(np.zeros((180, 280), bool), 10, constant_values=True)
    assert (tm.fill_flat_ground(page, mask, blocked, None, where == "floating") == mask).all()


def test_floating_lettering_beside_a_letter_the_mask_missed_does_not_bring_the_model_in(scribbling_model):
    page, letters = _page_with_lettering()
    page[110:118, 60:66] = 0
    assert tm.erase_region(page, _FLOATING, letters, np.ones((80, 140), bool))
    assert page[letters].min() >= 250 and not scribbling_model


@pytest.mark.parametrize("drawn", ["dots", "a line through it", "soft tone"])
def test_floating_lettering_on_a_drawn_ground_is_left_to_the_model(scribbling_model, drawn):
    page, letters = _page_with_lettering()
    if drawn == "dots":
        page[::6, ::6] = page[1::6, ::6] = page[::6, 1::6] = page[1::6, 1::6] = page[2::6, ::6] = 0
    elif drawn == "soft tone":
        page[50:120, 90:110] = 225
    else:
        page[:, 115:118] = 0
    page[letters] = 0
    assert tm.erase_region(page, _FLOATING, letters, np.ones((80, 140), bool))
    assert scribbling_model


def test_specks_of_a_saved_picture_beside_floating_lettering_do_not_bring_the_model_in(scribbling_model):
    page, letters = _page_with_lettering()
    page[109, 85:160:9] = 225
    assert tm.erase_region(page, _FLOATING, letters, np.ones((80, 140), bool))
    assert page[letters].min() >= 250 and not scribbling_model


def test_beside_a_panels_frame_the_model_draws_only_the_rim_of_floating_lettering(scribbling_model):
    page, letters = _page_with_lettering()
    right = int(np.flatnonzero(letters.any(axis=0))[-1])
    page[:, right + 5:right + 8] = 0
    assert tm.erase_region(page, _FLOATING, letters, np.ones((80, 140), bool))
    assert (page[:, right + 5:right + 8] == 0).all()
    assert (page[:, :right - 4][letters[:, :right - 4]] >= 250).all()


def test_the_soft_ends_of_floating_letters_cut_by_their_box_go_with_them(scribbling_model):
    page, letters = _page_with_lettering()
    left = int(np.flatnonzero(letters.any(axis=0))[0])
    tight = {**_FLOATING, "x": left + 2, "w": 100}
    rows = np.flatnonzero(letters[:, left:left + 8].any(axis=1))
    for y in (int(rows[0]), int(rows[-1]) - 2):
        page[y:y + 2, left:left + 2] = 215        # on two sides of a letter, as a line behind it would show
    assert tm.erase_region(page, tight, letters, np.ones((80, 100), bool))
    assert (page[:, :left + 60] >= 250).all() and not scribbling_model


def test_small_marks_beside_floating_letters_on_blank_paper_are_missed_bits_of_them(scribbling_model):
    page, letters = _page_with_lettering()
    patch = np.zeros(letters.shape, bool)
    patch[50:130, 80:220] = tm.region_erase_mask(letters, BOX)
    rows, cols = np.flatnonzero(patch.any(axis=1)), np.flatnonzero(patch.any(axis=0))
    for x in (cols[0] + 20, cols[-1] - 20):
        page[rows[0] - 6:rows[0], x:x + 6] = 0
    assert tm.erase_region(page, _FLOATING, letters)
    assert (page[letters] >= 250).all() and not scribbling_model


def test_floating_lettering_close_to_a_drawing_that_does_not_touch_it_is_filled_flat(scribbling_model):
    page, letters = _page_with_lettering()
    patch = np.zeros(letters.shape, bool)
    patch[50:130, 80:220] = tm.region_erase_mask(letters, BOX)
    rows, cols = np.flatnonzero(patch.any(axis=1)), np.flatnonzero(patch.any(axis=0))
    drawing = np.ones(letters.shape, bool)
    drawing[:rows[-1] + 5, cols[0] - 4:cols[-1] + 5] = False
    page[drawing] = 90
    assert tm.erase_region(page, _FLOATING, letters, np.ones((80, 140), bool))
    assert (page[letters] >= 250).all() and (page[drawing] == 90).all() and not scribbling_model


def test_the_model_draws_a_panels_frame_on_where_a_sound_effect_covered_it(scribbling_model):
    page, letters = _page_with_lettering()
    right = int(np.flatnonzero(letters.any(axis=0))[-1])
    page[:, right - 1:right + 2] = 0
    assert tm.erase_region(page, {**BOX, "kind": "sfx"}, letters)
    assert (page[:, right - 1:right + 2] < 128).all()
    assert (page[:, :right - 8][letters[:, :right - 8]] >= 250).all()


def test_speed_lines_across_floating_lettering_are_no_frame_and_are_left_to_the_model(scribbling_model):
    page, letters = _page_with_lettering()
    for y in range(20, 190, 14):
        page[y:y + 2] = np.where(letters[y:y + 2, :, None], page[y:y + 2], 60)
    assert tm.erase_region(page, _FLOATING, letters, np.ones((80, 140), bool))
    assert (page[letters] == 7).mean() > 0.9


def test_the_model_sees_the_picture_round_lettering_on_art_but_not_round_a_balloon_or_one_small_letter(monkeypatch):
    from scanlate import scanlate_lama
    seen = []
    monkeypatch.setattr(scanlate_lama, "lama_ml_weights_cached", lambda: True)
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", lambda roi, mask, **_k: seen.append(roi.shape[:2]) or roi)
    _, letters = _page_with_lettering()
    shaded = np.repeat(np.linspace(0, 255, 300).astype(np.uint8)[None, :, None], 200, 0).repeat(3, 2)
    for kind_rule in ("light", "detector"):
        page = shaded.copy()
        assert tm.erase_region(page, {**BOX, "kind_rule": kind_rule}, letters, np.ones((80, 140), bool))
    small = np.zeros_like(letters)
    small[60:80, 100:120] = True
    assert tm.erase_region(shaded.copy(), _FLOATING, small, np.ones((80, 140), bool))
    on_art, in_balloon, one_letter = seen
    assert on_art[0] > 190 and on_art[1] > 240
    assert in_balloon == one_letter == (80 + 2 * 12, 140 + 2 * 12)


def test_lettering_too_large_for_the_model_with_the_picture_round_it_is_drawn_without(monkeypatch):
    from scanlate import scanlate_lama
    seen = []
    monkeypatch.setattr(scanlate_lama, "lama_ml_weights_cached", lambda: True)
    monkeypatch.setattr(scanlate_lama, "_ML_MAX_PIXELS", 190 * 240)
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", lambda roi, mask, **_k: seen.append(roi.shape[:2]) or roi)
    _, letters = _page_with_lettering()
    shaded = np.repeat(np.linspace(0, 255, 300).astype(np.uint8)[None, :, None], 200, 0).repeat(3, 2)
    assert tm.erase_region(shaded, _FLOATING, letters, np.ones((80, 140), bool))
    assert seen == [(80 + 2 * 12, 140 + 2 * 12)]


def test_a_captions_ground_is_judged_from_its_surroundings_not_from_the_whole_page():
    page, letters = _page_with_lettering()
    mask = tm._grown(letters, 3).astype(np.uint8) * 255
    right = int(np.flatnonzero(mask.any(axis=0))[-1])
    page[50:140, right + 1:right + 4] = 0                    # a frame beside it, far shorter than the page
    tall = np.vstack([page, np.full((900, 300, 3), 90, np.uint8)])
    rest = tm.fill_flat_ground_round(tall, np.vstack([mask, np.zeros((900, 300), np.uint8)]))
    assert (tall[:200, :right - 8][letters[:, :right - 8]] >= 250).all()
    assert rest[:200, right - 2:right + 1].any() and not rest[:, :right - 8].any()


def test_a_stray_dot_of_the_mask_beside_a_small_drawing_is_left_to_the_model(scribbling_model):
    page, letters = np.full((200, 300, 3), 255, np.uint8), np.zeros((200, 300), bool)
    cv2.circle(page, (100, 90), 9, (0, 0, 0), 2)            # an eye
    letters[90:94, 107:111] = letters[60:70, 60:70] = True
    page[letters] = 0
    assert tm.erase_region(page, _FLOATING, letters, np.ones((80, 140), bool))
    assert scribbling_model


def _balloon_with_a_letter_at_its_edge(letter):
    """(page, mask, inside, box): a balloon on black with two letters, the second at `letter` (rows, columns).
    `inside` is the white paper, as the balloon finder gives it."""
    page = np.zeros((220, 240, 3), np.uint8)
    cv2.ellipse(page, (120, 110), (60, 80), 0, 0, 360, (255, 255, 255), -1)
    mask = np.zeros(page.shape[:2], bool)
    mask[70:90, 112:126] = mask[letter] = True
    page[mask] = 0
    box = {"x": 30, "y": 20, "w": 180, "h": 180, "kind": "bubble", "kind_rule": "detector"}
    inside = page[20:200, 30:210, 0] == 255
    inside[50:70, 82:96] = True  # a letter with paper all round it is part of the balloon
    return page, mask, inside, box


def test_a_letter_that_touches_the_edge_of_its_balloon_is_erased(monkeypatch):
    monkeypatch.setattr("scanlate.scanlate_lama.lama_ml_weights_cached", lambda: False)
    letter = np.s_[100:120, 58:80]
    page, mask, inside, box = _balloon_with_a_letter_at_its_edge(letter)
    assert tm.erase_region(page, box, mask, inside)
    assert (page[100:120, 68:80] > 200).mean() > 0.9
    assert (page[100:120, 30:54] == 0).all()


def test_a_letter_mostly_on_the_art_round_a_balloon_is_not_erased_with_it():
    page, mask, inside, box = _balloon_with_a_letter_at_its_edge(np.s_[100:120, 52:63])
    page[100:120, 52:63] = 90
    before = page.copy()
    assert tm.erase_region(page, box, mask, inside)
    assert (page[100:120, 52:60] == before[100:120, 52:60]).all()


@pytest.mark.parametrize("box_down_to, erased", [(200, False), (220, True)])
def test_a_letter_cut_by_the_box_is_erased_only_where_the_page_ends(box_down_to, erased):
    page = np.full((220, 240, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    mask[70:90, 112:126] = mask[box_down_to - 12:box_down_to + 8, 112:126] = True
    page[mask] = 0
    box = {"x": 50, "y": 20, "w": 140, "h": box_down_to - 20, "kind": "bubble", "kind_rule": "detector"}
    inside = np.ones((box["h"], box["w"]), bool)
    inside[-12:, 62:76] = False
    assert tm.erase_region(page, box, mask, inside)
    assert (page[box_down_to - 12:box_down_to, 112:126] >= 250).all() == erased


def _letter_cut_by_a_panel(tail):
    """(page, mask, inside, box): a letter on a panel's bottom edge; the model missed its thin `tail` (rows, columns)."""
    page = np.full((220, 240, 3), 255, np.uint8)
    page[160:163] = 0
    mask = np.zeros(page.shape[:2], bool)
    mask[120:160, 100:108] = mask[120:126, 80:140] = True
    page[mask] = 0
    page[tail] = 0
    box = {"x": 60, "y": 60, "w": 120, "h": 103, "kind": "bubble", "kind_rule": "detector"}
    inside = np.ones((box["h"], box["w"]), bool)
    inside[100:] = False
    inside[80:84, 40:43] = False  # the balloon finder leaves out a bit of the letter
    return page, mask, inside, box


def test_a_letter_that_a_panels_edge_cuts_off_is_erased_with_what_the_model_missed_of_it():
    page, mask, inside, box = _letter_cut_by_a_panel(np.s_[126:160, 137:139])
    assert tm.erase_region(page, box, mask, inside)
    assert page[118:150, 78:142].min() >= 250  # below it plain OpenCV blurs the panel's edge
    assert (page[160:163, 120:] == 0).all()  # where the tail ends on it


def test_a_letter_on_a_panels_edge_just_past_its_tight_box_is_erased():
    page, mask, inside, box = _letter_cut_by_a_panel(np.s_[126:160, 137:139])
    box["h"] = 100
    inside[:12, :12] = False  # the balloon's round corner
    assert tm.erase_region(page, box, mask, inside[:100])
    assert page[118:150, 78:142].min() >= 250
    assert (page[160:163, 142:] == 0).all()


def test_a_drawing_that_a_letter_stands_on_is_not_taken_for_a_part_of_it():
    page, mask, inside, box = _letter_cut_by_a_panel(np.s_[140:160, 137:178])
    before = page.copy()
    assert tm.erase_region(page, box, mask, inside)
    assert (page[142:160, 160:176] == before[142:160, 160:176]).all()


def test_a_sound_effect_that_runs_over_a_balloons_outline_is_not_erased_with_its_text():
    blocked = np.zeros((220, 240), bool)
    blocked[:, 150:] = True  # beyond the balloon's outline, well inside the box
    letter = np.zeros(blocked.shape, bool)
    letter[100:106, 110:190] = True
    assert not tm._cut_letters(letter, letter, blocked, np.s_[20:200, 30:210]).any()
    assert tm._cut_letters(letter, letter, blocked, np.s_[20:200, 30:153])[100:106, 110:150].all()


def test_text_whose_letters_all_lie_outside_the_traced_balloon_is_floating_text_at_its_letters():
    page = np.full((300, 300, 3), 255, np.uint8)
    mask = np.zeros((300, 300), bool)
    mask[220:230, 100:190] = True
    box = {"x": 60, "y": 60, "w": 160, "h": 200, "kind": "bubble", "kind_rule": "detector"}
    drawing = np.zeros((200, 160), bool)
    drawing[10:120, 10:150] = True
    moved = tm.at_its_letters(page, mask, box, drawing)
    assert moved["kind_rule"] == "light"
    assert (moved["x"], moved["y"], moved["w"], moved["h"]) == (94, 214, 102, 22)
    drawing[160:172, 40:60] = True  # some of the letters are on it: a balloon with art in it
    assert tm.at_its_letters(page, mask, box, drawing) is box
    assert tm.at_its_letters(page, mask, box, None) is box
    for by_hand in ({"locked": True}, {"kind_confidence": None}):
        placed = {**box, **by_hand}
        assert tm.at_its_letters(page, mask, placed, np.zeros_like(drawing)) is placed
    # Missed by the mask, its own text can stand on the balloon with a neighbour's letter in the corner.
    stray = np.zeros_like(mask)
    stray[62:90, 62:110] = True
    assert tm.at_its_letters(page, stray, box, np.zeros_like(drawing)) is box


def test_a_drawing_above_a_sign_is_not_erased_or_lettered_as_its_balloon(monkeypatch, tmp_path):
    page = np.full((400, 400, 3), 150, np.uint8)
    cv2.ellipse(page, (200, 150), (110, 80), 0, 0, 360, (255, 255, 255), -1)
    cv2.ellipse(page, (200, 150), (110, 80), 0, 0, 360, (0, 0, 0), 3)
    cv2.circle(page, (200, 150), 6, (0, 0, 0), -1)
    before = page.copy()
    mask = np.zeros(page.shape[:2], bool)
    for x in range(110, 290, 20):
        mask[262:276, x:x + 12] = True
    page[mask] = 0
    cv2.imwrite(str(tmp_path / "p.png"), page)
    monkeypatch.setattr(scanlate_render, "_hisam_page_mask", lambda *_a: mask)
    region = {"x": 80, "y": 60, "w": 240, "h": 235, "id": 1, "kind": "bubble", "kind_confidence": 0.8, "font_size": 14,
              "kind_rule": "detector", "source_text": "a", "translated_text": "MINE"}
    scanlate_render.process_page(str(tmp_path / "p.png"), [region], str(tmp_path / "o.png"), notes=[])
    out = cv2.imread(str(tmp_path / "o.png"))
    assert (out[60:235] == before[60:235]).all()
    assert (out[250:290, 90:310] != before[250:290, 90:310]).any()


def _column(page, mask, x, tops, side=20):
    for top in tops:
        page[top:top + side, x:x + side] = 0
        mask[top:top + side, x:x + side] = True


def test_a_column_that_runs_on_off_the_traced_balloon_is_moved_to_its_letters_as_a_whole():
    page = np.full((300, 200, 3), 200, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 90, range(40, 230, 26))
    box = {"x": 60, "y": 20, "w": 80, "h": 240, "kind": "bubble", "kind_rule": "detector"}
    sky = np.zeros((240, 80), bool)
    sky[10:130, 5:75] = True  # the light sky ends between two letters, further ones stand on the drawing
    sky[118:122, 5:75] = False
    sky[122:140, 5:75] = True
    moved = tm.at_its_letters(page, mask, box, sky)
    assert moved["no_balloon"] and moved["kind_rule"] == "light"
    assert moved["y"] <= 40 and moved["y"] + moved["h"] >= 242
    whole = np.zeros_like(sky)
    whole[5:235, 5:75] = True
    assert tm.at_its_letters(page, mask, box, whole) is box


def test_a_mark_of_another_colour_past_the_edge_does_not_make_a_balloons_text_loose():
    page = np.full((300, 200, 3), 200, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 90, range(40, 230, 26))
    page[144:240, 90:110][mask[144:240, 90:110]] = (0, 0, 230)
    box = {"x": 60, "y": 20, "w": 80, "h": 240, "kind": "bubble", "kind_rule": "detector"}
    balloon = np.zeros((240, 80), bool)
    balloon[10:130, 5:75] = True
    assert tm.at_its_letters(page, mask, box, balloon) is box


def test_the_light_ground_beside_a_figure_is_no_balloon_but_a_round_one_is():
    ground = np.ones((150, 100), np.uint8)
    cv2.fillPoly(ground, [np.array([(0, 20), (70, 60), (0, 100)])], 0)
    assert tm._open_beside_a_figure(ground > 0)
    round_one = np.zeros((150, 100), np.uint8)
    cv2.ellipse(round_one, (50, 75), (48, 73), 0, 0, 360, 1, -1)
    assert not tm._open_beside_a_figure(round_one > 0)


def test_a_hole_that_a_letter_leaves_in_its_balloon_is_erased_and_art_in_it_is_not():
    inside = np.ones((100, 100), bool)
    inside[20:30, 20:30] = inside[60:70, 60:70] = inside[95:, :] = False
    letters = np.zeros_like(inside)
    letters[15:32, 15:32] = letters[90:, 40:60] = True
    holes = tm._holes_in_letters(letters, inside)
    assert holes[20:30, 20:30].all() and holes.sum() == 100


def _closed_by(text, marks=((104, 6), (116, 6), (128, 6)), shade=0):
    page = np.full((200, 120, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 50, (20, 46, 72))
    for top, side in marks:
        page[top:top + side, 57:57 + side] = shade
    return tm._unread_end(page, mask, {"x": 45, "y": 15, "w": 30, "h": 130, "source_text": text})


def test_the_dots_that_close_a_column_are_erased_with_it_when_the_mask_missed_them():
    end = _closed_by("abc...")
    assert end[89:95, 12:18].all() and end[113:119, 12:18].all() and end.sum() == 3 * 36


@pytest.mark.parametrize("case", [dict(text="abc"), dict(text="abc."), dict(text="abc...", shade=120),
                                  dict(text="abc...", marks=((100, 40),))])
def test_marks_under_a_column_that_do_not_close_it_stay(case):
    assert not _closed_by(**case).any()


def test_a_sound_word_the_model_has_only_specks_of_is_erased_whole(tmp_path):
    page = np.full((200, 200, 3), 255, np.uint8)
    for x, y in ((70, 50), (100, 80), (80, 110)):
        cv2.line(page, (x, y), (x + 30, y + 18), (0, 0, 0), 7)
    mask = np.zeros(page.shape[:2], bool)
    mask[50:56, 70:76] = True
    box = {"x": 55, "y": 35, "w": 95, "h": 110, "kind": "bubble", "kind_rule": "light",
           "source_text": "\u307a\u305f\u3063"}
    out = page.copy()
    scanlate_render.erase_lettering("", box, out, out[:, :, 0].copy(), text_mask=mask)
    assert out[35:145, 55:150].min() > 200


def test_a_dash_read_in_a_guessed_balloon_without_lettering_is_a_line_of_the_drawing():
    from scanlate import scanlate_tuning
    box = {"x": 10, "y": 10, "w": 50, "h": 50, "kind": "bubble", "source_text": "\u30fc",
           "kind_confidence": scanlate_tuning.GUESSED_OUTLINE_CONFIDENCE}
    empty, found = np.zeros((80, 80), bool), np.zeros((80, 80), bool)
    found[20:50, 20:50] = True
    assert scanlate_render._is_a_line_of_the_drawing(box, empty)
    assert not scanlate_render._is_a_line_of_the_drawing(box, found)
    for other in ({"source_text": "a"}, {"source_text": ""}, {"locked": True}):  # a line typed by hand is lettered
        assert not scanlate_render._is_a_line_of_the_drawing({**box, **other}, empty)
    assert not scanlate_render._is_a_line_of_the_drawing({**box, "kind_confidence": 0.8}, empty)


def test_a_sign_read_as_a_whole_text_is_lettered_where_it_stands_though_its_box_looks_like_art(monkeypatch):
    monkeypatch.setattr(scanlate_render, "is_art_mistaken_for_sign", lambda *_a: True)
    page = np.full((300, 120, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 50, range(20, 260, 26))
    sign = {"x": 45, "y": 15, "w": 30, "h": 245, "kind": "sign", "kind_confidence": 0.5, "source_text": "abcdefghij"}
    assert scanlate_render._split_art_signs(page, [sign], mask) == ([sign], [])
    assert scanlate_render._split_art_signs(page, [sign], np.zeros_like(mask)) == ([], [sign])
    assert scanlate_render._split_art_signs(page, [{**sign, "source_text": "a"}], mask)[0] == []


def _on_a_board():
    """(page, board, mask, box): a caption on a narrow board over hatching, and the board without it."""
    page = np.full((200, 300, 3), 200, np.uint8)
    for x in range(-200, 300, 9):
        cv2.line(page, (x, 0), (x + 200, 200), (130, 130, 130), 2)
    cv2.rectangle(page, (66, 70), (234, 110), (235, 235, 235), -1)
    cv2.rectangle(page, (66, 70), (234, 110), (0, 0, 0), 2)
    board, mask = page.copy(), np.zeros(page.shape[:2], bool)
    for x in range(76, 220, 24):
        page[80:100, x:x + 16] = 0
        mask[80:100, x:x + 16] = True
    return page, board, mask, {"x": 60, "y": 66, "w": 180, "h": 48}


def test_a_caption_on_a_board_is_erased_letter_by_letter_and_the_board_stays(scribbling_model):
    page, board, mask, box = _on_a_board()
    scanlate_art_text.paint_out_captions(page, [box], text_mask=mask)
    frame = np.s_[69:72, 66:235]
    assert (page[frame] == board[frame]).all()


def test_a_sign_whose_letters_fill_its_box_is_erased_letter_by_letter(monkeypatch, scribbling_model):
    page, board, mask, box = _on_a_board()
    monkeypatch.setattr(scanlate_render, "is_art_mistaken_for_sign", lambda *_a: True)
    sign = {**box, "kind": "sign", "kind_confidence": 0.5, "source_text": "abcdef"}
    scanlate_render.erase_lettering("", sign, page, page[:, :, 0].copy(), text_mask=mask)
    frame = np.s_[69:72, 66:235]
    assert (page[frame] == board[frame]).all()


def test_text_beside_a_figure_is_moved_to_its_letters():
    page = np.full((300, 200, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 130, range(40, 230, 26))
    ground = np.ones((240, 100), np.uint8)
    cv2.fillPoly(ground, [np.array([(0, 20), (60, 110), (0, 200)])], 0)
    box = {"x": 60, "y": 20, "w": 100, "h": 240, "kind": "bubble", "kind_rule": "detector"}
    assert tm.at_its_letters(page, mask, box, ground > 0)["x"] == 124
    assert tm.at_its_letters(page, mask, box, np.ones(ground.shape, bool)) is box


def test_a_letter_that_the_balloon_finder_took_for_a_hole_goes_with_its_text():
    page = np.full((220, 240, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    mask[70:90, 112:126] = mask[140:176, 112:136] = True  # the second is cut by the end of the box
    page[mask] = 0
    box = {"x": 60, "y": 40, "w": 130, "h": 130, "kind": "bubble", "kind_rule": "detector"}
    inside = np.ones((130, 130), bool)
    inside[104:118, 56:70] = False
    assert tm.erase_region(page, box, mask, inside)
    assert page[:170].min() >= 250


@pytest.mark.parametrize("lost", [True, False])
def test_text_that_lost_its_balloon_is_erased_without_tracing_one_anew(monkeypatch, lost):
    page = np.full((300, 200, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 90, range(40, 230, 26))
    traced = []
    monkeypatch.setattr(scanlate_render, "bubble_erase_mask", lambda *_a, **_k: traced.append(1))
    box = {"x": 80, "y": 30, "w": 40, "h": 220, "kind": "bubble", "kind_rule": "light", "no_balloon": lost}
    scanlate_render.erase_lettering("", box, page, page[:, :, 0].copy(), text_mask=mask)
    assert page.min() >= 250 and bool(traced) != lost


def test_a_closing_mark_goes_with_its_column():
    page = np.full((200, 120, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 50, (20, 46, 72))
    for top in (104, 116, 128):
        page[top:top + 6, 57:63] = 0
    box = {"x": 45, "y": 15, "w": 30, "h": 130, "kind": "bubble", "kind_rule": "light", "source_text": "abc..."}
    traced = np.ones((130, 30), bool)
    traced[85:] = False
    assert tm.erase_region(page, box, mask, traced)
    assert page.min() >= 250


def test_a_finger_read_as_a_dash_is_not_covered(monkeypatch, tmp_path):
    from scanlate import scanlate_tuning
    page = np.full((200, 200, 3), 230, np.uint8)
    cv2.ellipse(page, (100, 100), (50, 30), 0, 0, 360, (0, 0, 0), 2)
    cv2.line(page, (80, 100), (120, 100), (0, 0, 0), 3)
    cv2.imwrite(str(tmp_path / "p.png"), page)
    monkeypatch.setattr(scanlate_render, "_hisam_page_mask", lambda *_a: np.zeros((200, 200), bool))
    region = {"x": 45, "y": 65, "w": 110, "h": 70, "id": 1, "kind": "bubble", "font_size": 14, "source_text": "\u30fc",
              "kind_confidence": scanlate_tuning.GUESSED_OUTLINE_CONFIDENCE, "translated_text": "..."}
    scanlate_render.process_page(str(tmp_path / "p.png"), [region], str(tmp_path / "o.png"), notes=[])
    assert (cv2.imread(str(tmp_path / "o.png")) == page).all()


def test_a_caption_of_which_the_mask_missed_a_column_is_not_erased_by_the_mask_alone():
    page = np.full((300, 200, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 60, range(40, 230, 26))
    _column(page, np.zeros_like(mask), 110, range(40, 230, 26))
    scanlate_art_text.paint_out_captions(page, [{"x": 50, "y": 30, "w": 95, "h": 220}], backend="cv", text_mask=mask)
    assert page.min() > 200


def test_a_short_word_the_model_found_is_no_sound_word_it_missed():
    page = np.full((300, 200, 3), 255, np.uint8)
    mask = np.zeros(page.shape[:2], bool)
    _column(page, mask, 90, (120, 146))
    box = {"x": 20, "y": 20, "w": 160, "h": 260, "kind": "bubble", "kind_rule": "light", "source_text": "\u306f\u3044"}
    assert not scanlate_render._misses_the_kana(page, box, mask)
    specks = np.zeros_like(mask)
    specks[120:123, 90:100] = True
    assert scanlate_render._misses_the_kana(page, box, specks)
    assert not scanlate_render._misses_the_kana(page, {**box, "no_balloon": True}, specks)
