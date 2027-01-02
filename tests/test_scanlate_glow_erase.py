"""The erase also takes the coloured glow that hugs a caption's light lettering."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_glow_erase, scanlate_text_mask as tm

GREY = (110, 110, 110)
PURPLE = (150, 40, 110)   # BGR


def _page_with_glowing_caption(glow_px: int):
    page = np.full((220, 360, 3), GREY, np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (110, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    glow = cv2.dilate(letters, np.ones((2 * glow_px + 1,) * 2, np.uint8)) > 0
    page[glow] = PURPLE
    page[letters > 0] = (255, 255, 255)
    return page, letters > 0, glow


BOX = {"x": 96, "y": 62, "w": 160, "h": 78, "kind": "caption"}


def test_a_glow_wider_than_the_grown_mask_is_erased_with_the_lettering():
    page, letters, glow = _page_with_glowing_caption(16)
    assert tm.erase_region(page, BOX, letters)
    # 9 to 16 px from the letters is glow the plain growth (6 px) does not reach.
    near = cv2.dilate(letters.astype(np.uint8), np.ones((19,) * 2, np.uint8)) > 0
    ring = glow & ~near
    ring[:BOX["y"] - 12], ring[BOX["y"] + BOX["h"] + 12:] = False, False
    ring[:, :BOX["x"] - 12], ring[:, BOX["x"] + BOX["w"] + 12:] = False, False
    assert ring.sum() > 500
    purple_left = (np.abs(page[ring].astype(int) - np.array(PURPLE)).sum(axis=1) < 30).mean()
    assert purple_left < 0.1


def test_a_patch_of_the_same_colour_that_does_not_touch_the_glow_stays():
    page, letters, _ = _page_with_glowing_caption(16)
    page[190:215, 5:60] = PURPLE
    tm.erase_region(page, BOX, letters)
    assert (page[190:215, 5:60] == PURPLE).all()


def test_lettering_without_a_glow_gets_no_extra_erase():
    page = np.full((220, 360, 3), GREY, np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (110, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    page[letters > 0] = (255, 255, 255)
    page[60:70, 100:250] = PURPLE   # a coloured band in the art, not a glow round the letters
    before = page[60:70, 100:250].copy()
    tm.erase_region(page, BOX, letters > 0)
    assert (page[60:70, 100:250] == before).all()


def test_glow_beyond_follows_only_the_glows_hue():
    roi = np.full((60, 60, 3), GREY, np.uint8)
    roi[20:40, 20:40] = PURPLE
    roi[20:40, 40:50] = (40, 150, 40)   # a green mark touching it is not the glow
    found = np.zeros((60, 60), bool)
    found[28:32, 28:32] = True
    extra = scanlate_glow_erase.glow_beyond(roi, found, (110, 40, 150))
    assert extra[25, 25] and not extra[30, 45]


def test_the_faded_haze_at_the_edge_of_a_glow_goes_with_it():
    roi = np.full((60, 60, 3), GREY, np.uint8)
    roi[20:40, 20:40] = PURPLE
    hue = int(cv2.cvtColor(np.array([[PURPLE]], np.uint8), cv2.COLOR_BGR2HSV)[0, 0, 0])
    haze = cv2.cvtColor(np.array([[[hue, 65, 150]]], np.uint8), cv2.COLOR_HSV2BGR)[0, 0]
    roi[20:40, 40:46] = haze
    found = np.zeros((60, 60), bool)
    found[28:32, 28:32] = True
    extra = scanlate_glow_erase.glow_beyond(roi, found, (110, 40, 150))
    assert extra[30, 43]


def _wide_fading_glow():
    """White letters on a pale ground whose blue glow fades out 12 px from them, past the grown mask (6 px) and
    past where it is still vivid, so the mask ends inside its faded rim."""
    h, w = 120, 260
    letters = np.zeros((h, w), np.uint8)
    cv2.putText(letters, "AB", (60, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    far = cv2.distanceTransform((letters == 0).astype(np.uint8), cv2.DIST_L2, 5)
    sat = np.clip(130 * (1 - far / 12), 0, 130)
    hsv = np.dstack([np.full((h, w), 108), sat, np.full((h, w), 255)]).astype(np.uint8)
    roi = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    roi[letters > 0] = (255, 255, 255)
    found = cv2.dilate(letters, np.ones((13, 13), np.uint8)) > 0
    return roi, found


def test_the_faded_rim_a_wide_glow_leaves_past_the_grown_mask_goes_with_it():
    roi, found = _wide_fading_glow()
    erased = found | scanlate_glow_erase.glow_beyond(roi, found, (85, 108, 163))
    outside = cv2.distanceTransform((~erased).astype(np.uint8), cv2.DIST_L2, 5)
    tinted = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)[:, :, 1] >= 8
    edge = (outside > 0) & (outside <= 2) & tinted
    assert edge.sum() < 30
    assert (tinted & ~erased & (outside > 0)).sum() < 150


def test_a_pale_tint_of_the_glows_hue_far_from_the_lettering_stays():
    roi, found = _wide_fading_glow()
    roi[100:118, 200:250] = cv2.cvtColor(np.array([[[108, 20, 255]]], np.uint8), cv2.COLOR_HSV2BGR)[0, 0]
    extra = scanlate_glow_erase.glow_beyond(roi, found, (85, 108, 163))
    assert not extra[100:118, 200:250].any()


def _caption_with_dots(dot_height: int = 8):
    page = np.full((160, 420, 3), GREY, np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (40, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    page[letters > 0] = (255, 255, 255)
    box = {"x": 30, "y": 50, "w": 120, "h": 70, "kind": "caption"}
    for left in (160, 172, 184):   # an ellipsis just past the right edge of the box
        page[100:100 + dot_height, left:left + 8] = (255, 255, 255)
    return page, letters > 0, box


def test_the_dots_of_an_ellipsis_a_tight_box_leaves_out_are_erased_with_the_text():
    page, letters, box = _caption_with_dots()
    assert scanlate_glow_erase.trailing_dots(page, box, letters)
    assert tm.erase_region(page, box, letters)
    assert page[98:112, 158:196].max() < 200


def test_a_big_light_shape_past_the_box_is_art_and_stays():
    page, letters, box = _caption_with_dots()
    page[60:120, 160:200] = (255, 255, 255)   # a drawn shape of the lettering's colour, far taller than a dot
    assert scanlate_glow_erase.trailing_dots(page, box, letters) == []
    tm.erase_region(page, box, letters)
    assert (page[60:120, 160:200] == 255).all()


def test_dots_of_another_grey_than_the_lettering_are_left():
    page, letters, box = _caption_with_dots()
    page[100:108, 160:200] = (30, 30, 30)
    assert scanlate_glow_erase.trailing_dots(page, box, letters) == []


def test_a_drawn_mark_of_another_colour_that_runs_on_outside_the_box_is_not_erased():
    page = np.full((200, 300, 3), (230, 230, 230), np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (100, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 255, 5)
    page[letters > 0] = (20, 20, 20)
    box = {"x": 80, "y": 90, "w": 120, "h": 50, "kind": "caption"}
    tongue = np.zeros(page.shape[:2], bool)
    tongue[60:100, 205 - 40:205 - 20] = True    # pink, from above the box down into its top edge
    page[tongue] = (150, 110, 240)
    mask = (letters > 0) | tongue
    assert scanlate_glow_erase.drawn_marks(page, mask, box)[tongue].all()
    tm.erase_region(page, box, mask)
    assert (page[92:100, 165:185] == (150, 110, 240)).all()
    assert page[102:130, 100:160].min() > 150    # the letters went


def test_letters_that_touch_the_box_edge_in_their_own_colour_are_lettering():
    page = np.full((200, 300, 3), (230, 230, 230), np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (100, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 255, 5)
    page[letters > 0] = (20, 20, 20)
    box = {"x": 112, "y": 90, "w": 40, "h": 50, "kind": "caption"}   # cuts through the letters
    assert not scanlate_glow_erase.drawn_marks(page, letters > 0, box).any()


def test_a_glow_inside_a_balloon_is_erased_but_not_past_its_outline():
    page, letters, glow = _page_with_glowing_caption(16)
    inside = np.zeros(page.shape[:2], bool)
    inside[BOX["y"]:BOX["y"] + BOX["h"], BOX["x"]:BOX["x"] + BOX["w"]] = True
    outside_glow = glow & ~inside
    before = page.copy()
    local = inside[BOX["y"]:BOX["y"] + BOX["h"], BOX["x"]:BOX["x"] + BOX["w"]]
    assert tm.erase_region(page, dict(BOX, kind="bubble"), letters, local)
    assert (page[outside_glow] == before[outside_glow]).all()
    near = cv2.dilate(letters.astype(np.uint8), np.ones((19,) * 2, np.uint8)) > 0
    ring = glow & ~near & inside
    assert (np.abs(page[ring].astype(int) - np.array(PURPLE)).sum(axis=1) < 30).mean() < 0.2


def test_a_sign_with_a_glow_is_erased_by_the_lettering_mask(monkeypatch):
    from scanlate import scanlate_render
    page, letters, _ = _page_with_glowing_caption(16)
    calls = []
    monkeypatch.setattr(tm, "erase_region", lambda *args, **kwargs: calls.append(args[1]) or True)
    monkeypatch.setattr(tm, "lettering_beside_a_drawing", lambda *args: False)
    scanlate_render.erase_lettering("", dict(BOX, kind="sign"), page, None, text_mask=letters)
    assert calls == [dict(BOX, kind="sign")]


def test_a_sign_without_a_glow_keeps_the_whole_box_erase(monkeypatch):
    from scanlate import scanlate_render
    page = np.full((220, 360, 3), GREY, np.uint8)
    letters = np.zeros(page.shape[:2], bool)
    letters[100:110, 120:200] = True
    calls = []
    monkeypatch.setattr(tm, "erase_region", lambda *args, **kwargs: calls.append(1) or True)
    monkeypatch.setattr(tm, "lettering_beside_a_drawing", lambda *args: False)
    monkeypatch.setattr(scanlate_render, "inpaint_region", lambda *args, **kwargs: calls.append("whole box"))
    scanlate_render.erase_lettering("", dict(BOX, kind="sign"), page, None, text_mask=letters)
    assert calls == ["whole box"]


def test_no_glow_is_read_round_lettering_on_a_dark_balloon():
    page = np.full((220, 360, 3), (6, 4, 14), np.uint8)   # near black: its saturation is noise
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "AB", (110, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    page[cv2.dilate(letters, np.ones((9,) * 2, np.uint8)) > 0] = (14, 8, 30)
    page[letters > 0] = (255, 255, 255)
    assert not scanlate_glow_erase.haze_beyond(page, letters > 0).any()


def _haze_round_letters(ground):
    """Lettering with its grown mask, and the pale rest of its glow fading into `ground` (a grey BGR page)."""
    page, found = ground.copy(), np.zeros(ground.shape[:2], bool)
    found[60:100, 100:240] = True
    away = cv2.distanceTransform((~found).astype(np.uint8), cv2.DIST_L2, 5)
    share = np.clip(0.45 - away / 28, 0, 1)[..., None]
    page = (page * (1 - share) + np.array(PURPLE) * share).astype(np.uint8)
    return page, found, (share[..., 0] > 0.15) & ~found


def test_the_haze_left_by_the_grown_mask_goes_in_a_balloon_that_fades_from_dark_to_light():
    fade = np.linspace(90, 200, 160).astype(np.uint8)[:, None, None]
    page, found, haze = _haze_round_letters(np.broadcast_to(fade, (160, 340, 3)))
    extra = scanlate_glow_erase.haze_beyond(page, found)
    assert extra[haze].mean() > 0.9
    assert not (extra & found).any()


def test_art_of_several_colours_round_the_lettering_is_no_haze():
    page, found, _haze = _haze_round_letters(np.full((160, 340, 3), 150, np.uint8))
    page[~found] = 150
    page[50:60, 90:250], page[100:110, 90:250] = (60, 150, 200), (200, 150, 60)
    assert not scanlate_glow_erase.haze_beyond(page, found).any()


def test_even_ground_of_one_colour_is_no_haze():
    page, found, _haze = _haze_round_letters(np.full((160, 340, 3), 150, np.uint8))
    page[~found] = PURPLE
    assert not scanlate_glow_erase.haze_beyond(page, found).any()


@pytest.mark.parametrize("reach", [8, 12, 40])
def test_a_coloured_thing_that_the_lettering_is_printed_on_is_no_haze(reach):
    page, found, _haze = _haze_round_letters(np.full((220, 340, 3), 255, np.uint8))
    page[:] = 255
    page[60 - reach:100 + reach, 100 - reach:240 + reach] = (200, 140, 90)
    assert not scanlate_glow_erase.haze_beyond(page, found).any()


def test_the_marks_in_a_coloured_balloon_stay():
    page = np.full((300, 460, 3), 255, np.uint8)
    inside = cv2.ellipse(np.zeros((300, 460), np.uint8), (230, 150), (127, 77), 0, 0, 360, 1, -1) > 0
    page[inside] = (215, 200, 250)
    letters = cv2.putText(np.zeros((300, 460), np.uint8), "ABCD", (170, 162), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 1, 5) > 0
    marks = np.zeros((300, 460), np.uint8)
    for x in range(172, 290, 24):
        cv2.circle(marks, (x, 118), 5, 1, -1)
    marks = marks > 0
    page[marks], page[letters] = (120, 80, 220), 0
    before = page.copy()
    box = {"x": 98, "y": 68, "w": 265, "h": 165, "kind": "bubble", "kind_rule": "detector"}
    assert tm.erase_region(page, box, letters, inside[68:233, 98:363])
    assert (page[marks] == before[marks]).all()


def _page_with_a_dark_glow(width_px: int):
    """Light letters on bright ground, with a dark glow that brightens step by step out to `width_px`."""
    letters = np.zeros((140, 260), np.uint8)
    cv2.putText(letters, "AB", (50, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    away = cv2.distanceTransform((letters == 0).astype(np.uint8), cv2.DIST_L2, 5)
    value = np.where(away < width_px, 100 + 150 * away / width_px, 250).astype(np.uint8)
    page = np.dstack([value] * 3)
    page[letters > 0] = 255
    return page, letters > 0


def test_a_dark_glow_is_followed_out_to_where_it_fades_and_a_little_past():
    page, letters = _page_with_a_dark_glow(10)
    erased = scanlate_glow_erase.dark_halo_beyond(page, letters)
    away = cv2.distanceTransform((~letters).astype(np.uint8), cv2.DIST_L2, 5)
    assert erased[(away > 0) & (away <= 10)].all()
    assert not erased[away > 15].any()


def test_a_dark_glow_is_not_followed_past_the_cap_or_round_plain_ground():
    page, letters = _page_with_a_dark_glow(30)
    away = cv2.distanceTransform((~letters).astype(np.uint8), cv2.DIST_L2, 5)
    assert not scanlate_glow_erase.dark_halo_beyond(page, letters)[away > 14].any()
    flat = np.full_like(page, 250)
    flat[letters] = 255
    assert scanlate_glow_erase.dark_halo_beyond(flat, letters).sum() == (
        (away > 0) & (away <= 8)).sum()


def _balloon_with_a_pale_glow(tint: int, ground_noise: int = 0):
    """Blue-grey letters on white ground, with a faint bluish glow fading out to 10 px."""
    letters = np.zeros((140, 260), np.uint8)
    cv2.putText(letters, "AB", (50, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 7)
    away = cv2.distanceTransform((letters == 0).astype(np.uint8), cv2.DIST_L2, 5)
    page = np.full((140, 260, 3), 255, np.uint8)
    glow = np.clip(1 - away / 10, 0, 1)[..., None] * np.array([tint, tint // 3, 0])
    page = np.clip(page - glow, 0, 255).astype(np.uint8)
    if ground_noise:
        page = np.clip(page.astype(int) + np.random.default_rng(1).integers(-ground_noise, ground_noise, page.shape), 0, 255).astype(np.uint8)
    page[letters > 0] = (150, 110, 100)
    return page, letters > 0


def test_a_faint_glow_on_flat_pale_ground_is_followed_out_to_where_it_fades():
    page, letters = _balloon_with_a_pale_glow(60)
    erased = scanlate_glow_erase.pale_halo_beyond(page, letters)
    away = cv2.distanceTransform((~letters).astype(np.uint8), cv2.DIST_L2, 5)
    assert erased[(away > 0) & (away <= 10)].all()
    assert not erased[away > 15].any()


def test_plain_ground_textured_ground_and_a_barely_tinted_ring_are_left_alone():
    for page, letters in (_balloon_with_a_pale_glow(0), _balloon_with_a_pale_glow(60, ground_noise=30),
                          _balloon_with_a_pale_glow(8)):
        assert not scanlate_glow_erase.pale_halo_beyond(page, letters).any()


def _light_letters_in_a_lavender_glow_on_speckled_pink(dark_rim: bool):
    rng = np.random.default_rng(3)
    page = np.clip(np.array([235, 225, 250]) + rng.integers(-25, 25, (160, 300, 3)), 0, 255).astype(np.uint8)
    letters = cv2.putText(np.zeros((160, 300), np.uint8), "AB", (60, 100), cv2.FONT_HERSHEY_SIMPLEX, 2.0, 255, 9) > 0
    away = cv2.distanceTransform((~letters).astype(np.uint8), cv2.DIST_L2, 5)
    glow = np.clip(1 - away / 16, 0, 1)[..., None]
    page = (page * (1 - glow) + np.array([250, 200, 190]) * glow).astype(np.uint8)
    page[letters] = 255
    if dark_rim:
        page[:, 240:] = (60, 40, 50)
    return page, letters


def test_a_lavender_glow_round_white_letters_on_speckled_ground_is_erased_but_not_the_dark_art_beside_it():
    page, letters = _light_letters_in_a_lavender_glow_on_speckled_pink(dark_rim=True)
    away = cv2.distanceTransform((~letters).astype(np.uint8), cv2.DIST_L2, 5)
    erased = scanlate_glow_erase.pale_halo_beyond(page, letters)
    assert erased[(away > 0) & (away <= 10) & (np.arange(300) < 230)[None, :]].mean() > 0.8
    assert not erased[:, 236:].any()
    assert not erased[away > 30].any()


def _balloon_with_a_shadowed_word(shadow: int, screen: bool = False):
    """(page, letters, the balloon): a word with a soft shadow down to its right, in a white balloon on a dark panel.
    The end of a stroke runs into the outline."""
    page = np.full((220, 340, 3), (60, 20, 20), np.uint8)
    balloon = np.zeros(page.shape[:2], np.uint8)
    cv2.ellipse(balloon, (170, 110), (150, 90), 0, 0, 360, 1, -1)
    letters = cv2.putText(np.zeros(page.shape[:2], np.uint8), "AB", (100, 135), cv2.FONT_HERSHEY_SIMPLEX, 2.2, 255, 11)
    cv2.line(letters, (200, 130), (185, 201), 255, 11)
    cast = cv2.GaussianBlur(np.roll(letters, (5, 7), (0, 1)), (0, 0), 4) / 255.0
    paper = 255 - shadow * cast
    if screen:
        paper[::4, ::4] -= 30
    page[balloon > 0] = np.repeat(paper[balloon > 0][:, None], 3, axis=1).astype(np.uint8)
    cv2.ellipse(page, (170, 110), (150, 90), 0, 0, 360, (20, 20, 20), 3)
    page[letters > 0] = (130, 70, 40)
    return page, letters > 0, balloon > 0


@pytest.fixture
def copying_model(monkeypatch):
    """A model that leaves a grey blot wherever it is asked to fill."""
    from scanlate import scanlate_lama
    monkeypatch.setattr(scanlate_lama, "lama_ml_weights_cached", lambda: True)
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint",
                        lambda roi, mask, **_kwargs: np.where((mask > 0)[..., None], np.uint8(190), roi))


@pytest.mark.parametrize("rule", ["light", "detector"])
def test_a_word_with_a_soft_shadow_leaves_clean_paper_in_its_balloon(copying_model, rule):
    page, letters, balloon = _balloon_with_a_shadowed_word(60)
    box = {"x": 20, "y": 20, "w": 300, "h": 180, "kind": "bubble", "kind_rule": rule}
    cut = np.s_[20:200, 20:320]
    # The trace of the balloon stops at a letter that touches the outline.
    traced = cv2.morphologyEx((balloon & (page.min(axis=2) > 150)).astype(np.uint8), cv2.MORPH_CLOSE,
                              np.ones((3, 3), np.uint8)) > 0
    if rule == "detector":
        traced = cv2.erode(balloon.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    before = page.copy()
    assert tm.erase_region(page, box, letters, traced[cut])
    off_the_outline = cv2.erode(balloon.astype(np.uint8), np.ones((19, 19), np.uint8)) > 0
    assert page[off_the_outline].min() >= 245
    assert (page[~balloon] == before[~balloon]).all()


@pytest.mark.parametrize("tone", [222, 40])
def test_a_line_drawn_under_shadowed_letters_is_left_to_the_model(tone):
    page, letters, balloon = _balloon_with_a_shadowed_word(60)
    grown = cv2.dilate(letters.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    assert scanlate_glow_erase.shadow_on_paper(page, grown, ~balloon) is not None
    line = np.zeros(page.shape[:2], bool)
    line[110:113] = True
    page[line & balloon & ~letters] = tone
    assert scanlate_glow_erase.shadow_on_paper(page, grown, ~balloon) is None


def test_a_pale_halo_on_grey_tone_is_no_shadow():
    page, letters, balloon = _balloon_with_a_shadowed_word(0)
    grown = cv2.dilate(letters.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    halo = cv2.dilate(letters.astype(np.uint8), np.ones((17, 17), np.uint8)) > 0
    page[balloon & ~halo] = 225
    assert scanlate_glow_erase.shadow_on_paper(page, grown, ~balloon) is None


def test_plain_letters_and_paper_with_a_screen_have_no_shadow():
    for page, letters, balloon in (_balloon_with_a_shadowed_word(0), _balloon_with_a_shadowed_word(60, screen=True)):
        grown = cv2.dilate(letters.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
        assert scanlate_glow_erase.shadow_on_paper(page, grown, ~balloon) is None
