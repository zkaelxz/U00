import numpy as np
import pytest
from PIL import Image

from scanlate import scanlate_halo, scanlate_render
from scanlate.scanlate_fonts import TypesetStyle

BOX = {"x": 20, "y": 20, "w": 160, "h": 60}


def _page(grey, noise=0, seed=1):
    rng = np.random.default_rng(seed)
    arr = np.full((100, 200, 3), grey, np.float32) + rng.normal(0, noise, (100, 200, 3))
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def test_a_flat_area_needs_no_halo_and_a_textured_one_does():
    assert not scanlate_halo.over_art(_page(240), BOX)
    assert scanlate_halo.over_art(_page(120, noise=30), BOX)


def test_a_balloon_the_finder_missed_is_not_floating_text():
    page = _page(255)
    arr = np.asarray(page).copy()
    arr[10:90, 40:160] = np.random.default_rng(2).integers(60, 130, (80, 120, 3), dtype=np.uint8)
    disc_on_paper = Image.fromarray(arr)
    assert not scanlate_halo.over_art(disc_on_paper, dict(BOX, x=20, y=10, w=160, h=80))


def test_a_dark_drawing_on_a_white_page_is_art_and_not_a_missed_balloon():
    arr = np.full((100, 200, 3), 255, np.uint8)
    arr[:, ::9] = 90                           # speed lines
    arr[10:90, 40:160] = 10
    arr[10:90, 40:160:7] = 250                 # hair: light lines through the black
    assert scanlate_halo.over_art(Image.fromarray(arr), dict(BOX, x=20, y=10, w=160, h=80))


def test_lettering_is_light_on_dark_art_and_dark_on_light_art():
    light_text, light_edge = scanlate_halo.colours(_page(40), BOX)
    dark_text, dark_edge = scanlate_halo.colours(_page(220), BOX)
    assert sum(light_text) > 600 and sum(light_edge) < 100
    assert sum(dark_text) < 100 and sum(dark_edge) > 600


def test_the_halo_darkens_the_art_round_light_lettering_and_stays_in_the_box():
    page = _page(90, noise=25)
    before = np.asarray(page).astype(int).sum()
    mask = Image.new("L", page.size, 0)
    mask.paste(255, (60, 40, 140, 60))
    scanlate_halo.paint(page, mask, (14, 14, 20), 20, BOX)
    after = np.asarray(page).astype(int)
    assert after.sum() < before
    assert np.array_equal(after[:, :5], np.asarray(_page(90, noise=25)).astype(int)[:, :5])


def _typeset(style):
    page = _page(80, noise=25)
    region = dict(BOX, translated_text="Placeholder line one", kind="sign", font_size=24)
    scanlate_render._letter_balloons(page, "x.png", [region], None, None, None, [None], style=style)
    return np.asarray(page).astype(int)


def test_halo_is_on_by_default_and_halo_false_gives_the_plain_render():
    default = _typeset(TypesetStyle())
    assert np.array_equal(default, _typeset(TypesetStyle(halo=True)))
    assert not np.array_equal(default, _typeset(TypesetStyle(halo=False)))


def test_a_box_wholly_off_the_page_is_not_art_and_paints_nothing():
    off = dict(BOX, x=500)
    page = _page(120, noise=30)
    assert not scanlate_halo.over_art(page, off)
    scanlate_halo.paint(page, Image.new("L", page.size, 255), (0, 0, 0), 20, off)
    assert np.array_equal(np.asarray(page), np.asarray(_page(120, noise=30)))


def test_a_sign_is_set_where_its_lettering_stood_when_the_box_is_the_wide_balloon_round_it():
    pytest.importorskip("cv2")
    gray = np.full((200, 400), 200, np.uint8)
    gray[:, :6] = 0                                  # the rim, touching the box edge
    for row in (60, 100, 140):                        # three lines of lettering in the middle
        gray[row:row + 18, 140:260] = 20
    box = {"x": 0, "y": 0, "w": 400, "h": 200, "kind": "sign"}
    narrowed = scanlate_render._lettering_box(gray, box)
    assert narrowed["x"] > 60 and narrowed["x"] + narrowed["w"] < 340
    assert scanlate_render._lettering_box(gray, dict(box, kind="bubble")) == dict(box, kind="bubble")
    assert scanlate_render._lettering_box(None, box) == box


def test_a_smeared_box_in_smooth_fill_is_not_over_art_but_the_same_box_on_striped_art_is():
    rng = np.random.default_rng(3)
    smooth = np.tile(np.linspace(225, 245, 200), (100, 1))[..., None].repeat(3, axis=2)
    smear = smooth.copy()
    smear[20:80, 20:180] += rng.normal(0, 18, (60, 160, 1))     # the erase's smear, inside the box only
    in_fill = Image.fromarray(np.clip(smear, 0, 255).astype(np.uint8))
    assert not scanlate_halo.over_art(in_fill, BOX)
    striped = np.clip(smear, 0, 255).astype(np.uint8).copy()
    stripes = np.where(np.arange(200) % 6 < 3, 40, 200).astype(np.uint8)
    band = np.broadcast_to(stripes[None, :, None], (100, 200, 3))
    keep = np.zeros((100, 200), bool)
    keep[20:80, 20:180] = True
    striped = np.where(keep[..., None], striped, band)
    assert scanlate_halo.over_art(Image.fromarray(striped), BOX)


def _dark_balloon(rim):
    cv2 = pytest.importorskip("cv2")
    page = np.full((240, 360, 3), 90, np.uint8)
    cv2.ellipse(page, (180, 120), (150, 90), 0, 0, 360, rim, 7)
    cv2.ellipse(page, (180, 120), (146, 86), 0, 0, 360, (8, 8, 10), -1)
    return page


def _rim(rim):
    from scanlate.scanlate_balloons import dark_balloon_inside
    page = _dark_balloon(rim)
    gray = np.asarray(Image.fromarray(page).convert("L"))
    found = dark_balloon_inside(gray, 100, 80, 160, 80)
    # A rim darker than the light level is no outline to the balloon finder, so it never gets here.
    return None if found is None else scanlate_halo.rim_colour(Image.fromarray(page), *found)


def test_a_dark_balloon_with_a_pink_rim_gives_the_rim_colour():
    colour = _rim((255, 205, 235))
    assert colour is not None and abs(colour[0] - 255) < 25 and abs(colour[1] - 205) < 25 and abs(colour[2] - 235) < 25


def test_a_grey_white_or_dark_rim_gives_no_colour():
    assert _rim((235, 235, 235)) is None
    assert _rim((160, 160, 160)) is None
    assert _rim((40, 40, 60)) is None


def test_a_rim_that_changes_colour_all_round_gives_none():
    cv2 = pytest.importorskip("cv2")
    from scanlate.scanlate_balloons import dark_balloon_inside
    page = _dark_balloon((255, 205, 235))
    page[:, :180][(page[:, :180] == (255, 205, 235)).all(axis=2)] = (150, 255, 190)
    gray = np.asarray(Image.fromarray(page).convert("L"))
    found = dark_balloon_inside(gray, 100, 80, 160, 80)
    assert found is not None
    assert scanlate_halo.rim_colour(Image.fromarray(page), *found) is None
    assert cv2 is not None


def _glow_crop(glow_bgr=None, ground_bgr=(20, 20, 20), ring=3):
    pytest.importorskip("cv2")
    page = np.full((100, 200, 3), ground_bgr, np.uint8)
    if glow_bgr is not None:
        page[40 - ring:60 + ring, 40 - ring:160 + ring] = glow_bgr
    page[40:60, 40:160] = 250
    return page


def test_a_blue_glow_round_white_lettering_is_sampled_as_blue():
    r, g, b = scanlate_halo.sample_glow(_glow_crop((230, 120, 30)), BOX)
    assert b > r + 100


def test_plain_white_lettering_on_black_has_no_glow():
    assert scanlate_halo.sample_glow(_glow_crop(), BOX) is None


def test_coloured_art_without_a_glow_is_not_a_glow():
    assert scanlate_halo.sample_glow(_glow_crop(None, (200, 90, 20)), BOX) is None


def test_the_halo_of_a_sampled_blue_glow_is_bluer_than_without():
    def painted(glow):
        page = _page(60, noise=5)
        mask = Image.new("L", page.size, 0)
        mask.paste(255, (60, 40, 140, 60))
        scanlate_halo.paint(page, mask, (14, 14, 20), 20, BOX, glow)
        a = np.asarray(page).astype(int)[30:70, 50:150]
        return a[:, :, 2].mean() - a[:, :, 0].mean()
    assert painted((30, 90, 230)) > painted(None) + 10


def test_a_sound_effect_on_art_beside_a_censored_patch_keeps_its_outline():
    pytest.importorskip("cv2")
    from types import SimpleNamespace

    def lettered(censored):
        page = _page(180, noise=20)
        region = dict(x=30, y=30, w=90, h=60, kind="sfx", translated_text="THUMP", font_size=30)
        scanlate_render._letter_balloons(page, "x.png", [region], None, None, None, [None], censored=censored)
        return np.asarray(page)

    def room(_box, _mask):
        left = np.ones((60, 90), bool)
        left[55:, 85:] = False
        return left

    beside_a_patch = SimpleNamespace(room=room, boxes=[], clear_box=lambda b: b)
    pale = lambda page: (page.min(axis=2) > 245).sum()
    assert pale(lettered(beside_a_patch)) > 0.7 * pale(lettered(None))


def test_loose_text_on_windows_gets_an_outline_though_their_light_patches_pass_for_a_balloon():
    windows = np.full((120, 160), 235, np.uint8)
    for x in range(0, 160, 24):
        windows[:, x:x + 10] = 20
    room = np.ones((60, 90), bool)
    loose = dict(x=30, y=30, w=90, h=60, kind="bubble", kind_rule="light")
    assert scanlate_render._floats(loose, room, Image.fromarray(windows))
    assert not scanlate_render._floats(loose, room, _page(240))
    assert not scanlate_render._floats({**loose, "kind_rule": "detector"}, room, Image.fromarray(windows))
    assert scanlate_render._floats(loose, None, _page(240))


def _glow_on_pale_ground():
    pytest.importorskip("cv2")
    import cv2
    page = np.full((140, 240, 3), 252, np.float32)
    letters = np.zeros((140, 240), np.uint8)
    for row in range(30, 110, 24):
        letters[row:row + 3, 30:210] = 1
    reach = np.clip(1 - cv2.distanceTransform(1 - letters, cv2.DIST_L2, 3) / 10, 0, 1)[..., None]
    page = (page * (1 - reach) + np.array([230, 120, 30], np.float32) * reach).astype(np.uint8)
    page[letters > 0] = 250
    return page, letters.astype(bool)


def test_a_glow_on_a_pale_ground_is_sampled_from_the_named_lettering():
    page, letters = _glow_on_pale_ground()
    box = {"x": 0, "y": 0, "w": 240, "h": 140}
    r, g, b = scanlate_halo.sample_glow(page, box, letters)
    assert b > r + 100


def test_lettering_named_as_nothing_leaves_no_strokes_to_have_a_glow():
    page, letters = _glow_on_pale_ground()
    assert scanlate_halo.sample_glow(page, {"x": 0, "y": 0, "w": 240, "h": 140}, np.zeros_like(letters)) is None


def test_a_thin_text_mask_does_not_lose_a_glow_the_brightness_test_finds():
    page = _glow_crop((230, 120, 30))
    box = {"x": 0, "y": 0, "w": 200, "h": 100}
    assert scanlate_halo.sample_glow(page, box, np.zeros(page.shape[:2], bool)) is None
    assert scanlate_halo.sample_glow_of_lettering(page, box, np.zeros(page.shape[:2], bool)) is not None


def _lettering_page(edge: bool):
    cv2 = pytest.importorskip("cv2")
    page = np.full((160, 300, 3), (150, 90, 40), np.uint8)
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "ABC", (30, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 255, 5)
    if edge:
        halo = cv2.dilate(letters, np.ones((9, 9), np.uint8)) > 0
        page[halo] = (70, 40, 20)
    page[letters > 0] = (255, 255, 255)
    return page, letters > 0


def test_light_lettering_with_a_dark_edge_is_told_from_plain_lettering():
    box = {"x": 10, "y": 20, "w": 280, "h": 100}
    page, letters = _lettering_page(edge=True)
    assert scanlate_halo.dark_edge(page, box, letters)
    page, letters = _lettering_page(edge=False)
    assert not scanlate_halo.dark_edge(page, box, letters)


def test_dark_lettering_and_a_missing_mask_have_no_dark_edge():
    box = {"x": 10, "y": 20, "w": 280, "h": 100}
    page, letters = _lettering_page(edge=True)
    assert not scanlate_halo.dark_edge(255 - page, box, letters)
    assert not scanlate_halo.dark_edge(page, box, np.zeros_like(letters))


def test_light_english_keeps_the_dark_edge_of_its_sign_unless_the_outline_is_off():
    sign = {"kind": "sign", "dark_edge": True}
    assert scanlate_render._keeps_dark_edge(sign, (255, 255, 255))
    assert not scanlate_render._keeps_dark_edge(sign, (20, 20, 24))
    assert not scanlate_render._keeps_dark_edge({**sign, "outline": "off"}, (255, 255, 255))
    assert not scanlate_render._keeps_dark_edge({"kind": "sign"}, (255, 255, 255))


def _erased_with(monkeypatch, sign: dict) -> list:
    pytest.importorskip("cv2")
    from scanlate import scanlate_text_mask
    calls = []
    monkeypatch.setattr(scanlate_text_mask, "clear_on_flat_ground", lambda *_a: False)
    monkeypatch.setattr(scanlate_text_mask, "lettering_beside_a_drawing", lambda *_a: False)
    monkeypatch.setattr(scanlate_text_mask, "erase_region", lambda *_a, **_k: calls.append("mask") or True)
    monkeypatch.setattr(scanlate_render, "_fills_its_box", lambda *_a: False)
    monkeypatch.setattr(scanlate_render, "inpaint_region", lambda *_a, **_k: calls.append("whole box"))
    page = np.full((160, 300, 3), 120, np.uint8)
    scanlate_render.erase_lettering("x.png", sign, page, None, text_mask=np.ones(page.shape[:2], bool))
    return calls


def test_a_sign_whose_lettering_has_a_dark_edge_is_erased_by_the_mask_not_painted_over_whole(monkeypatch):
    box = {"x": 10, "y": 20, "w": 280, "h": 100, "kind": "sign", "source_text": "abc", "translated_text": "Hi"}
    assert _erased_with(monkeypatch, {**box, "dark_edge": True}) == ["mask"]
    assert _erased_with(monkeypatch, box) == ["whole box"]


def test_dark_edge_is_false_for_a_mask_of_another_size():
    page, _ = _lettering_page(True)
    box = {"x": 0, "y": 0, "w": page.shape[1], "h": page.shape[0]}
    assert scanlate_halo.dark_edge(page, box, np.ones((10, 10), bool)) is False


def test_a_dark_edged_sign_cut_off_by_the_picture_is_painted_over_whole(monkeypatch):
    cut = {"x": 10, "y": 70, "w": 280, "h": 90, "kind": "sign", "source_text": "abc", "translated_text": "Hi",
           "dark_edge": True}
    assert _erased_with(monkeypatch, cut) == ["whole box"]


def test_numpy_integer_boxes_are_cropped_as_plain_ints():
    """Pillow 13.1 refuses numpy integers in crop and paste boxes; layout code cuts boxes with them."""
    import numpy as np
    from PIL import Image
    from scanlate import scanlate_halo, scanlate_ink
    page = Image.new("RGB", (120, 90), (200, 200, 200))
    box = {"x": np.int32(10), "y": np.int32(8), "w": np.int32(60), "h": np.int32(40)}
    assert scanlate_halo.colours(page, box)
    assert scanlate_ink._text_fill(page, box)
    assert scanlate_ink._ground_median(page, box) is not None
    scanlate_halo.paint(page, Image.new("L", (120, 90), 0), (0, 0, 0), 20, box)

