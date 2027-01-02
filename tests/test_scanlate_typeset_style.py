"""The extension's typeset look settings (alignment, minimum size, outline) in scanlate_render."""
import numpy as np
import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageFont

from scanlate import scanlate_render
from scanlate import scanlate_text_layout
from scanlate.scanlate_fonts import TypesetStyle

BOX = {"x": 0, "y": 0, "w": 200, "h": 120}
TEXT = "Hello there friend"


def _render(style=None, **kw):
    image = Image.new("RGB", (200, 120), "white")
    report = {}
    mask = np.ones((120, 200), dtype=bool)
    scanlate_text_layout.render_text_in_box(image, BOX, TEXT, font_size=24, mask=mask, report=report,
                                       **({"style": style} if style else {}), **kw)
    return np.asarray(image.convert("L")), report


def _ink_columns(pixels):
    cols = np.where((pixels < 128).any(axis=0))[0]
    return cols.min(), cols.max()


@pytest.fixture
def symbol_less_face(monkeypatch):
    """The comic faces that used to be bundled had no note, heart, star or won sign and are not in the
    repo any more; this makes whichever face is found lack them too, as they did."""
    from scanlate import scanlate_fonts
    real = scanlate_fonts._font_draws
    monkeypatch.setattr(scanlate_fonts, "_font_draws",
                        lambda path, c: False if c in "\u266a\u2665\u2605\u20a9" and path != "cjk.ttc" else real(path, c))
    monkeypatch.setattr(scanlate_fonts, "user_fonts_dir", lambda: None)


def test_default_style_is_the_plain_render():
    plain, _ = _render()
    styled, _ = _render(TypesetStyle())
    assert (plain == styled).all()


def test_alignment_moves_the_lines_left_and_right():
    left, _ = _render(TypesetStyle(align="left"))
    right, _ = _render(TypesetStyle(align="right"))
    assert _ink_columns(left)[0] < _ink_columns(right)[0]
    assert _ink_columns(right)[1] > _ink_columns(left)[1]


def test_minimum_font_size_stops_the_text_shrinking_below_it():
    tight = {"x": 0, "y": 0, "w": 60, "h": 30}
    sizes = {}
    for floor in (0, 14):
        image = Image.new("RGB", (60, 30), "white")
        report = {}
        scanlate_text_layout.render_text_in_box(image, tight, "a long sentence that must shrink", font_size=24,
                                           report=report, style=TypesetStyle(min_font=floor))
        sizes[floor] = report["size"]
    assert sizes[0] < 14 <= sizes[14]


def test_outline_adds_dark_edge_pixels_around_white_text():
    def render(stroke):
        image = Image.new("RGB", (200, 120), (90, 90, 90))
        scanlate_text_layout.render_text_in_box(image, BOX, TEXT, font_size=24, fill=(255, 255, 255),
                                           style=TypesetStyle(stroke=stroke))
        return np.asarray(image.convert("L"))
    assert (render(True) < 60).sum() > (render(False) < 60).sum() == 0


def test_a_bad_style_falls_back_to_defaults():
    style = TypesetStyle(min_font=999, align="sideways")
    assert style.min_font == 40 and style.align == "auto"


def test_the_bridge_reads_the_popup_style_and_ignores_junk():
    from services import extension_bridge_service as svc
    assert svc._typeset_style(None) is None
    assert svc._typeset_style("x") is None
    style = svc._typeset_style({"align": "right", "min_font": "12", "stroke": True})
    assert (style.align, style.min_font, style.stroke) == ("right", 12, True)
    assert svc._typeset_style({"min_font": "abc", "stroke": "yes"}).min_font == 0


def test_a_stronger_erase_clears_more_around_the_lettering():
    cv2 = pytest.importorskip("cv2")
    from scanlate import scanlate_inpaint
    def fringe_left(grow):
        page = np.full((80, 120, 3), 255, np.uint8)
        cv2.putText(page, "HI", (30, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 3)
        # a faint fringe 6px out, the kind of ghost the plain erase leaves behind
        page[20:60, 24:26] = 215
        scanlate_inpaint.inpaint_region("", {"x": 10, "y": 10, "w": 100, "h": 60}, image=page,
                                        backend="cv", grow=grow)
        return int((page[20:60, 24:26] < 250).sum())
    assert fringe_left(1.0) > 0
    assert fringe_left(2.0) < fringe_left(1.0)


def test_balloon_fill_flattens_speckle_inside_the_mask_only():
    from PIL import Image
    rng = np.random.default_rng(1)
    base = np.full((60, 60, 3), 240, np.uint8)
    base[rng.random((60, 60)) < 0.1] = 200
    image = Image.fromarray(base)
    mask = np.zeros((60, 60), dtype=bool)
    mask[10:50, 10:50] = True
    scanlate_render._fill_balloon(image, {"x": 0, "y": 0}, mask, 1.0)
    out = np.asarray(image)
    assert (out[10:50, 10:50] == 240).all()
    assert (out[0:5] == base[0:5]).all()


def test_the_bridge_reads_erase_and_fill_with_limits():
    from services import extension_bridge_service as svc
    style = svc._typeset_style({"erase_grow": "9", "bubble_fill": "250"})
    assert (style.erase_grow, style.bubble_fill) == (3.0, 100)


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", float("nan"), float("inf"), None, "abc", [], {}])
def test_non_finite_or_junk_numbers_fall_back_to_the_defaults(bad):
    style = TypesetStyle(min_font=bad, erase_grow=bad, bubble_fill=bad)
    assert (style.min_font, style.erase_grow, style.bubble_fill) == (0, 1.0, 0)


def test_the_bridge_survives_nan_and_inf_from_a_request():
    from services import extension_bridge_service as svc
    style = svc._typeset_style({"min_font": "inf", "erase_grow": "nan", "bubble_fill": "inf"})
    assert (style.min_font, style.erase_grow, style.bubble_fill) == (0, 1.0, 0)


def test_the_bangers_font_is_bundled_with_its_licence_and_chosen_by_name():
    import os
    style = TypesetStyle(font="bangers")
    assert style.font_file() and os.path.basename(style.font_file()) == "Bangers-Regular.ttf"
    assert os.path.exists(os.path.join(os.path.dirname(style.font_file()), "OFL-Bangers.txt"))
    assert TypesetStyle(font="nonsense").font_file() is None
    assert TypesetStyle().font_file() is None


def test_a_chosen_font_changes_how_the_text_is_drawn():
    plain, _ = _render(TypesetStyle())
    bangers, _ = _render(TypesetStyle(font="bangers"), font_path=TypesetStyle(font="bangers").font_file())
    assert not (plain == bangers).all()


def test_a_box_style_overrides_only_what_the_box_sets():
    from scanlate.scanlate_fonts import TypesetStyle
    base = TypesetStyle(align="center", stroke=False)
    assert base.for_box({}) is base
    own = base.for_box({"align": "left", "outline": "on", "line_spacing": 1.3})
    assert (own.align, own.stroke, own.line_spacing) == ("left", True, 1.3)
    assert (base.align, base.stroke, base.line_spacing) == ("center", False, 1.0)
    assert base.for_box({"outline": "off"}).stroke is False
    assert base.for_box({"line_spacing": 9}).line_spacing == 1.6
    assert base.for_box({"align": "bogus"}).align == "center"
    assert own.spaced(20) == 26 and base.spaced(20) == 20


def test_line_spacing_spreads_or_tightens_the_lines():
    narrow = {"x": 0, "y": 0, "w": 90, "h": 300}

    def tall(spacing):
        image = Image.new("RGB", (200, 300), "white")
        scanlate_text_layout.render_text_in_box(image, narrow, "Hello there friend again", font_size=20,
                                                style=TypesetStyle(line_spacing=spacing))
        ink = np.where((np.asarray(image.convert("L")) < 128).any(axis=1))[0]
        return ink.max() - ink.min()
    assert tall(1.4) > tall(1.0) > tall(0.8)


def test_a_balloon_layout_honours_line_spacing_too():
    mask = np.ones((300, 90), dtype=bool)

    def tall(spacing):
        image = Image.new("RGB", (200, 300), "white")
        scanlate_text_layout.render_text_in_box(
            image, {"x": 0, "y": 0, "w": 90, "h": 300}, "Hello there friend again", font_size=20,
            mask=mask, style=TypesetStyle(line_spacing=spacing))
        ink = np.where((np.asarray(image.convert("L")) < 128).any(axis=1))[0]
        return ink.max() - ink.min()
    assert tall(1.4) > tall(1.0)


def test_accented_letters_the_face_cannot_draw_become_plain_letters(monkeypatch):
    import os
    from scanlate import scanlate_fonts
    fonts = os.path.join(os.path.dirname(scanlate_fonts.__file__), "..", "assets", "fonts")
    anime = os.path.join(fonts, "NoAccents.ttf")
    bangers = os.path.join(fonts, "Bangers-Regular.ttf")
    # A face with Latin letters only, as the comic faces are (they are not in the repo any more).
    monkeypatch.setattr(scanlate_fonts, "_font_draws", lambda face, ch: face != anime or ch.isascii())
    assert scanlate_fonts.draw_safe_text("FIANCÉ, naïve, façade, œuvre, Straße", anime) == "FIANCE, naive, facade, oeuvre, Strasse"
    assert scanlate_fonts.draw_safe_text("FIANCÉ", bangers) == "FIANCÉ"
    assert scanlate_fonts.draw_safe_text("plain ascii", anime) == "plain ascii"
    assert scanlate_fonts.draw_safe_text("FIANCÉ", None) == "FIANCÉ"


def test_no_accented_latin_letter_is_set_as_an_empty_box_in_any_bundled_face():
    import glob
    import os
    import unicodedata
    from scanlate import scanlate_fonts
    letters = [c for cp in range(0xC0, 0x180) for c in [chr(cp)]
               if unicodedata.category(c).startswith("L") and unicodedata.normalize("NFD", c)[0].isascii()]
    for face in glob.glob(os.path.join(os.path.dirname(scanlate_fonts.__file__), "..", "assets", "fonts", "*.ttf")):
        safe = scanlate_fonts.draw_safe_text("".join(letters), face)
        assert all(scanlate_fonts._font_draws(face, c) for c in safe if not c.isascii()), face


def test_a_mark_the_face_cannot_draw_is_left_out_or_spelled_instead_of_set_as_an_empty_box():
    import glob
    import os
    from scanlate import scanlate_fonts
    faces = glob.glob(os.path.join(os.path.dirname(scanlate_fonts.__file__), "..", "assets", "fonts", "*.ttf"))
    assert faces
    for face in faces:
        assert scanlate_fonts.draw_safe_text("La la \u266a", face).strip() == "La la"
        assert scanlate_fonts.draw_safe_text("Yay\u2665\u2605!", face) == "Yay!"
        assert scanlate_fonts.draw_safe_text("Well\u2026 \u201cno\u201d", face) == "Well\u2026 \u201cno\u201d"
        assert scanlate_fonts.draw_safe_text("2\u00d73", face) in ("2x3", "2\u00d73")
        assert scanlate_fonts.draw_safe_text("What\u2049", face) in ("What!?", "What\u2049")
        assert scanlate_fonts.draw_safe_text("30\u00b0", face) in ("30 deg", "30\u00b0")
        assert scanlate_fonts.draw_safe_text("38.5\u00b0C", face) in ("38.5C", "38.5\u00b0C")
        assert scanlate_fonts.draw_safe_text("Nice \U0001f44d\U0001f3fd", face).strip() == "Nice"
        assert scanlate_fonts.draw_safe_text("a\u2011b", face) in ("a-b", "a\u2011b")
        assert scanlate_fonts.draw_safe_text("\u20a9500", face) == "\u20a9500", "a lost currency sign changes the meaning"


def test_a_balloon_with_only_a_note_is_set_in_a_font_that_has_it(monkeypatch, symbol_less_face):
    from scanlate import scanlate_text_layout
    monkeypatch.setattr(scanlate_text_layout, "find_cjk_font", lambda: "cjk.ttc")
    text, face = scanlate_text_layout.face_and_text("\u266a", None, "regular", None)
    assert (text, face) == ("\u266a", "cjk.ttc")
    text, face = scanlate_text_layout.face_and_text("La \u266a", None, "regular", None)
    assert text.strip() == "La" and face != "cjk.ttc"
    assert scanlate_text_layout.face_and_text("\u20a9500", None, "regular", None) == ("\u20a9500", "cjk.ttc")
    for heart in ("\u2665\ufe0f", "\u2764\ufe0f", "\u2764"):        # an emoji heart is not left as nothing but its selector
        assert scanlate_text_layout.face_and_text(heart, None, "regular", None) == ("\u2665", "cjk.ttc")


def test_the_font_with_the_currency_sign_gets_no_empty_box_for_a_mark_it_lacks_itself(monkeypatch):
    from scanlate import scanlate_fonts, scanlate_text_layout
    monkeypatch.setattr(scanlate_text_layout, "find_cjk_font", lambda: "cjk.ttc")
    has = {"cjk.ttc": "\u20a9\u2665"}
    monkeypatch.setattr(scanlate_fonts, "_font_draws", lambda path, c: c in has.get(path, ""))
    text, face = scanlate_text_layout.face_and_text("\u20a9500 \u2665 \U0001f495", None, "regular", None)
    assert (text.strip(), face) == ("\u20a9500 \u2665", "cjk.ttc")


@pytest.mark.parametrize("draw", ["caption", "gloss"])
def test_a_caption_and_a_sound_effect_note_get_no_empty_box_for_a_mark_the_font_lacks(draw, symbol_less_face):
    from PIL import Image
    from scanlate import scanlate_art_text, scanlate_sfx

    def drawn(text):
        page = Image.new("RGB", (400, 200), "white")
        box = {"x": 60, "y": 50, "w": 200, "h": 40, "translated_text": text}
        if draw == "caption":
            scanlate_art_text.draw_caption(page, box, text, {"fill": (0, 0, 0), "glow": None})
        else:
            scanlate_sfx.draw_gloss(page, box)
        return page.tobytes()
    assert drawn("Bang \u2665") == drawn("Bang") != drawn("")


def test_outline_follows_flat_ground_not_the_fill_threshold():
    """The same purple got a black outline on one balloon and an invisible white one on the next, by which side of
    the fill threshold it fell; on flat ground the outline is the ground's own shade."""
    from PIL import ImageDraw

    def edge_pixels(fill, ground):
        page = Image.new("RGB", (120, 50), ground)
        style = TypesetStyle(stroke=True).on_ground(sum(ground) / 3)
        style.draw_text(ImageDraw.Draw(page), (10, 5), "COCO", ImageFont.load_default(28), fill)
        return sum(1 for px in page.getdata() if sum(px) < 60)

    assert edge_pixels((118, 107, 170), (253, 253, 253)) == 0       # purple on paper: no dark edge
    assert edge_pixels((255, 255, 255), (95, 85, 70)) == 0           # white on brown: an edge at half the brown's brightness, not black
    assert TypesetStyle(stroke=True).on_ground(None).ground_luma is None


def test_flat_ground_luma_is_none_over_art():
    R = scanlate_render
    box = {"x": 0, "y": 0, "w": 60, "h": 60}
    assert R._flat_ground_luma(Image.new("RGB", (60, 60), (250, 250, 250)), box) == 250
    noise = Image.fromarray(np.random.default_rng(3).integers(0, 255, (60, 60, 3), dtype=np.uint8))
    assert R._flat_ground_luma(noise, box) is None


def test_coloured_lettering_on_light_paper_is_white_with_its_own_colour_outline():
    from PIL import ImageDraw
    page = Image.new("RGB", (160, 60), (252, 252, 252))
    style = TypesetStyle(stroke=True).on_ground(252)
    style.draw_text(ImageDraw.Draw(page), (10, 5), "COCO", ImageFont.load_default(34), (118, 107, 170))
    colours = {px for px in page.getdata()}
    assert (255, 255, 255) in colours and (118, 107, 170) in colours
    black = Image.new("RGB", (160, 60), (252, 252, 252))
    style.draw_text(ImageDraw.Draw(black), (10, 5), "COCO", ImageFont.load_default(34), (10, 10, 10))
    assert (10, 10, 10) in set(black.getdata()) and (255, 255, 255) in set(black.getdata())


def test_outline_keeps_the_original_edge_colour_and_the_fill():
    from PIL import ImageDraw
    page = Image.new("RGB", (160, 60), (110, 110, 115))
    style = TypesetStyle(stroke=True).on_ground(None, (76, 44, 78))
    style.draw_text(ImageDraw.Draw(page), (10, 5), "NOW", ImageFont.load_default(34), (255, 255, 255))
    colours = set(page.getdata())
    assert (255, 255, 255) in colours and (76, 44, 78) in colours
    assert TypesetStyle(stroke=False).on_ground(None, (1, 2, 3)).edge_colour is None


def test_original_edge_colour_is_read_from_white_letters_ringed_by_one_colour():
    import cv2
    from scanlate.scanlate_ink import sampled_edge_colour
    ground = np.full((140, 200, 3), (110, 105, 110), np.uint8)
    letters = np.zeros((140, 200), np.uint8)
    cv2.putText(letters, "NOW", (15, 100), cv2.FONT_HERSHEY_SIMPLEX, 2.2, 255, 6)
    ground[cv2.dilate(letters, np.ones((9, 9), np.uint8)) > 0] = (78, 44, 76)   # RGB (76, 44, 78) in BGR order
    ground[letters > 0] = (255, 255, 255)
    box = {"x": 0, "y": 0, "w": 200, "h": 140}
    found = sampled_edge_colour(ground, box)
    assert found is not None and abs(found[0] - 76) < 15 and abs(found[1] - 44) < 15
    paper = np.full((140, 200, 3), 250, np.uint8)
    cv2.putText(paper, "NOW", (15, 100), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (170, 107, 118), 5)  # plain purple
    assert sampled_edge_colour(paper, box) is None


def _stroke_fill_pixels(fill, edge_colour=None, size=40):
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.load_default(size)
    img = Image.new("RGB", (200, 80), (255, 255, 255))
    style = TypesetStyle(stroke=True).on_ground(250, edge_colour)
    style.draw_text(ImageDraw.Draw(img), (5, 5), "HI", font, fill)
    return set(img.getdata())


def test_letters_and_outline_of_close_brightness_keep_the_plain_outline():
    """Blue letters in a blue outline merge into a blob, so the original's edge colour is ignored."""
    assert (40, 40, 200) not in _stroke_fill_pixels((60, 60, 190), (40, 40, 200))


def test_coloured_lettering_keeps_its_fill_when_white_would_not_contrast_with_its_colour():
    pixels = _stroke_fill_pixels((170, 170, 230))
    assert (255, 255, 255) in pixels and (170, 170, 230) in pixels
