"""Typesetting fit: translated text stays inside its box. Pillow only (no
OpenCV), so these run on the core install CI uses."""

import numpy as np
import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageDraw, ImageFont

from scanlate import scanlate_text_layout, scanlate_tuning
BOX = {"x": 100, "y": 20, "w": 90, "h": 60}


def _ink_columns(img):
    dark = np.asarray(img.convert("L")) < 128
    cols = np.flatnonzero(dark.any(axis=0))
    return int(cols.min()), int(cols.max())


def test_a_word_wider_than_the_box_is_shrunk_to_fit_it():
    img = Image.new("RGB", (300, 100), "white")
    scanlate_text_layout.render_text_in_box(img, dict(BOX), "Unbelievable!", font_size=18)
    left, right = _ink_columns(img)
    assert left >= BOX["x"] and right < BOX["x"] + BOX["w"], (left, right)


def test_without_a_system_font_the_text_still_shrinks_to_fit(monkeypatch):
    monkeypatch.setattr(scanlate_text_layout, "_find_font", lambda *a, **k: None)
    box = dict(BOX, w=60)
    img = Image.new("RGB", (300, 100), "white")
    scanlate_text_layout.render_text_in_box(img, box, "Unbelievable!", font_size=18)
    left, right = _ink_columns(img)
    assert left >= box["x"] and right < box["x"] + box["w"], (left, right)


def test_text_that_fits_keeps_its_size():
    big, small = Image.new("RGB", (300, 100), "white"), Image.new("RGB", (300, 100), "white")
    scanlate_text_layout.render_text_in_box(big, dict(BOX, w=180), "Hi", font_size=18)
    scanlate_text_layout.render_text_in_box(small, dict(BOX, w=180), "Hi", font_size=10)
    width = lambda img: _ink_columns(img)[1] - _ink_columns(img)[0]
    assert width(big) > width(small)


def test_a_long_word_in_a_narrow_balloon_is_hyphenated_instead_of_shrunk_tiny(monkeypatch):
    mask = np.ones((120, 48), dtype=bool)
    img = Image.new("RGB", (200, 150), "white")
    box = {"x": 10, "y": 10, "w": 48, "h": 120}
    calls = []
    real = scanlate_text_layout._layout_at_size

    def spy(draw, words, mask_, mh, font, hyphenate, *rest):
        out = real(draw, words, mask_, mh, font, hyphenate, *rest)
        if out is not None:
            calls.append((font.size, [ln for ln, *_ in out[1]]))
        return out

    monkeypatch.setattr(scanlate_text_layout, "_layout_at_size", spy)
    scanlate_text_layout.render_text_in_box(img, box, "Unbelievable extraordinary", font_size=18, mask=mask)
    size, lines = calls[0]
    assert size >= 13, (size, lines)
    assert any(ln.endswith("-") for ln in lines), lines
    assert "".join(ln.rstrip("-") for ln in lines).replace(" ", "") == "Unbelievableextraordinary"


@pytest.mark.parametrize("text", [
    "Unbelievable",
    "Unbelievable extraordinary",
])
def test_rect_fallback_hyphenates_a_long_word_instead_of_drawing_it_wider_than_the_box(text):
    box = {"x": 100, "y": 10, "w": 48, "h": 120}
    img = Image.new("RGB", (300, 150), "white")
    scanlate_text_layout.render_text_in_box(img, dict(box), text, font_size=18)
    left, right = _ink_columns(img)
    assert left >= box["x"] and right < box["x"] + box["w"], (left, right)


def test_rect_fallback_keeps_normal_text_inside_the_box():
    box = {"x": 100, "y": 10, "w": 120, "h": 80}
    img = Image.new("RGB", (300, 120), "white")
    scanlate_text_layout.render_text_in_box(img, dict(box), "Hello there, how are you?", font_size=18)
    dark = np.asarray(img.convert("L")) < 128
    rows, cols = np.flatnonzero(dark.any(axis=1)), np.flatnonzero(dark.any(axis=0))
    assert cols.min() >= box["x"] and cols.max() < box["x"] + box["w"]
    assert rows.min() >= box["y"] and rows.max() < box["y"] + box["h"]


def test_a_hyphen_split_breaks_between_syllables_and_leaves_three_letters_after_it():
    fits = lambda head: len(head) <= 6
    assert scanlate_text_layout._hyphen_split("Housework?", fits) == ("House-", "work?")
    # The tail "rk?" has two letters, so that cut is refused.
    assert scanlate_text_layout._hyphen_split("Housewo", lambda head: len(head) <= 3) is None


def test_a_word_is_not_cut_into_three_pieces_while_a_smaller_size_would_avoid_it():
    assert scanlate_text_layout._split_twice(["Housew-", "or-", "k?"])
    assert not scanlate_text_layout._split_twice(["House-", "work?", "Hi-", "ya"])


def test_a_narrow_balloon_never_shows_a_word_split_across_two_hyphens():
    mask = np.ones((180, 44), dtype=bool)
    img = Image.new("RGB", (120, 200), "white")
    box = {"x": 10, "y": 10, "w": 44, "h": 180}
    seen = []
    real = scanlate_text_layout._layout_at_size

    def spy(draw, words, mask_, mh, font, hyphenate, *rest):
        out = real(draw, words, mask_, mh, font, hyphenate, *rest)
        if out is not None:
            seen.append([ln for ln, *_ in out[1]])
        return out

    import pytest as _pytest
    with _pytest.MonkeyPatch.context() as patch:
        patch.setattr(scanlate_text_layout, "_layout_at_size", spy)
        scanlate_text_layout.render_text_in_box(
            img, box, "Housework? Because it's absolutely forbidden", font_size=14, mask=mask)
    assert not scanlate_text_layout._split_twice(seen[-1]), seen[-1]


def test_rect_layout_keeps_the_line_breaks_of_the_translation():
    box = {"x": 10, "y": 10, "w": 280, "h": 180}
    img = Image.new("RGB", (300, 200), "white")
    scanlate_text_layout.render_text_in_box(img, dict(box), "Ch. 1 ... 5\nCh. 2 ... 27\nCh. 3 ... 43",
                                       font_size=18)
    dark = np.asarray(img.convert("L")) < 128
    rows = np.flatnonzero(dark.any(axis=1))
    # Three short lines stack; run together they would sit on one row band.
    bands = 1 + int((np.diff(rows) > 3).sum())
    assert bands == 3


def test_a_compound_breaks_between_its_two_consonants_not_after_a_stray_vowel():
    assert scanlate_text_layout._hyphen_split("nickname", lambda head: len(head) <= 7) == ("nick-", "name")


def test_a_digraph_is_not_cut():
    head, tail = scanlate_text_layout._hyphen_split("something", lambda head: len(head) <= 5)
    assert not (head.endswith("t-") and tail.startswith("h"))


def test_a_word_that_already_has_a_hyphen_breaks_there_and_is_not_cut_again():
    assert scanlate_text_layout._hyphen_split("Alma-diel.", lambda head: len(head) <= 6) == ("Alma-", "diel.")
    assert scanlate_text_layout._hyphen_split("Amae-san.", lambda head: len(head) <= 5) == ("Amae-", "san.")


def test_an_own_hyphen_whose_head_does_not_fit_falls_back_to_a_new_split():
    head, tail = scanlate_text_layout._hyphen_split("Alma-diel.", lambda head: len(head) <= 4)
    assert head.endswith("-") and head + tail != "Alma-diel."


def test_a_short_word_is_never_cut_even_when_a_cut_would_fit():
    assert scanlate_text_layout._hyphen_split("Humans…", lambda head: True) is None
    assert scanlate_text_layout._hyphen_split("Humanity", lambda head: len(head) <= 6) is not None


def test_a_narrow_balloon_shrinks_a_six_letter_word_instead_of_cutting_it(monkeypatch):
    mask = np.ones((107, 48), dtype=bool)
    img = Image.new("RGB", (120, 140), "white")
    box = {"x": 10, "y": 10, "w": 48, "h": 107}
    seen = []
    real = scanlate_text_layout._layout_at_size

    def spy(draw, words, mask_, mh, font, hyphenate, *rest):
        out = real(draw, words, mask_, mh, font, hyphenate, *rest)
        if out is not None:
            seen.append([ln for ln, *_ in out[1]])
        return out

    monkeypatch.setattr(scanlate_text_layout, "_layout_at_size", spy)
    scanlate_text_layout.render_text_in_box(img, box, "Humans…", font_size=18, mask=mask)
    assert seen and all(not ln.endswith("-") for lines in seen for ln in lines), seen


def test_dashes_the_bundled_font_lacks_are_set_as_hyphens(monkeypatch):
    drawn = []
    real = scanlate_text_layout.ImageDraw.Draw

    class Spy:
        def __init__(self, img):
            self._d = real(img)

        def __getattr__(self, name):
            return getattr(self._d, name)

        def text(self, xy, text, *a, **k):
            drawn.append(text)
            return self._d.text(xy, text, *a, **k)

    monkeypatch.setattr(scanlate_text_layout.ImageDraw, "Draw", Spy)
    img = Image.new("RGB", (300, 100), "white")
    scanlate_text_layout.render_text_in_box(img, dict(BOX, w=200), "— What is this?", font_size=18)
    joined = " ".join(drawn)
    assert "—" not in joined
    assert "-" in joined


def _oval(w, h):
    yy, xx = np.mgrid[0:h, 0:w]
    return ((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2 <= 1


def _fitted(w, h, text, start, monkeypatch=None, max_fill=None):
    if max_fill is not None:
        monkeypatch.setattr(scanlate_text_layout.scanlate_tuning, "TYPESET_MAX_FILL", max_fill)
    img, rep = Image.new("RGB", (w, h), "white"), {}
    scanlate_text_layout.render_text_in_box(img, {"x": 0, "y": 0, "w": w, "h": h}, text, font_size=start,
                                            mask=_oval(w, h), report=rep)
    return rep["size"]


REFERENCE = "I'D LIKE TO SHOW YOU MY UNREVEALED PAINTINGS IN PRIVATE."
LONG = "BUT SERIOUSLY, SURIEL IS A TOTAL ANGEL IN EVERY SENSE OF THE WORD."


def test_a_roomy_balloon_with_little_text_keeps_its_size(monkeypatch):
    capped = _fitted(290, 290, REFERENCE, 24)
    with monkeypatch.context() as m:
        assert capped == _fitted(290, 290, REFERENCE, 24, m, max_fill=10)


def test_long_text_in_a_narrow_oval_is_not_set_edge_to_edge_or_in_cut_words(monkeypatch):
    # The side pad also keeps text off the rim; zeroed so this test pins only the fill cap.
    monkeypatch.setattr(scanlate_text_layout.scanlate_tuning, "TYPESET_OVAL_SIDE_PAD_EM", 0.0)
    with monkeypatch.context() as m:
        free = _fitted(150, 270, LONG, 50, m, max_fill=10)
    capped_size = _fitted(150, 270, LONG, 50)
    assert scanlate_text_layout.scanlate_tuning.TYPESET_COMFORT_PX <= capped_size < free


def test_a_hyphenated_fit_gives_way_to_whole_words_a_little_smaller():
    mask = _oval(150, 270)
    draw = ImageDraw.Draw(Image.new("RGB", (150, 270)))
    font_file = scanlate_text_layout._find_font(None, category="regular", custom_fonts=None)
    laid = scanlate_text_layout._layout_in_mask(draw, LONG, mask, 50, lambda s: ImageFont.truetype(font_file, s))
    assert not any(line.endswith("-") for line, *_ in laid[1])


def test_prefer_whole_words_replaces_a_cut_word_when_whole_words_fit_a_little_smaller():
    mask = _oval(150, 270)
    draw = ImageDraw.Draw(Image.new("RGB", (150, 270)))
    font_file = scanlate_text_layout._find_font(None, category="regular", custom_fonts=None)
    load_font = lambda s: ImageFont.truetype(font_file, s)
    words = LONG.split()
    cut = None
    for size in range(40, 12, -1):
        cut = scanlate_text_layout._layout_at_size(draw, words, mask, 270, load_font(size), True, 0.0,
                                                   scanlate_text_layout._PLAIN)
        if cut is not None and any(line.endswith("-") for line, *_ in cut[1]):
            break
    assert cut is not None and any(line.endswith("-") for line, *_ in cut[1])
    kept = scanlate_text_layout._prefer_whole_words(draw, words, mask, 270, load_font, cut, True, 0.0,
                                                    scanlate_text_layout._PLAIN)
    assert not any(line.endswith("-") for line, *_ in kept[1])
    assert kept[0].size * 1.25 >= cut[0].size


def _set_as(kind, category, w, h, start, text="HANAKO-SAN, WAIT FOR ME!", mask=True, **kw):
    """(height of the first line's letters, size reported) of `text` lettered as `kind`."""
    image, report = Image.new("RGB", (w, h), "white"), {}
    scanlate_text_layout.render_text_in_box(image, {"x": 0, "y": 0, "w": w, "h": h, "kind": kind}, text, font_size=start,
                                            font_category=category, mask=_oval(w, h) if mask else None, report=report, **kw)
    rows = np.flatnonzero((np.asarray(image.convert("L")) < 128).any(axis=1))
    return len(np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)[0]), report["size"]


@pytest.mark.parametrize("w, h, start, mask", [
    (300, 200, 20, True),        # roomy: drawn at the size it starts at
    (300, 200, 20, False),
    (110, 170, 37, True),        # tight: held at the comfortable size
    (100, 80, 37, False),
    (105, 120, 37, True),        # a cut word is kept rather than shrunk further than speech would be
])
def test_a_thought_is_set_as_tall_as_speech_in_its_lighter_face(w, h, start, mask):
    speech, thought = (_set_as(kind, face, w, h, start, mask=mask) for kind, face in (("bubble", "bold"), ("thought", "regular")))
    assert abs(speech[0] - thought[0]) <= 1 and abs(speech[1] - thought[1]) <= 1


def test_only_a_thought_in_its_own_face_is_set_larger():
    height = _set_as("bubble", "regular", 300, 200, 20)[0]
    assert height < _set_as("bubble", "bold", 300, 200, 20)[0]
    # One face for everything (a look with its own font, or text only the CJK font can draw) has nothing to even out.
    path = scanlate_text_layout._find_font(None, "regular")
    assert _set_as("thought", "regular", 300, 200, 20, font_path=path)[0] == height
    assert _set_as("thought", "bold", 300, 200, 20) == _set_as("bubble", "bold", 300, 200, 20)


def _narrow_oval(w=64, h=120):
    yy, xx = np.mgrid[0:h, 0:w]
    return ((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2 <= 1


def _lettered(mask, **kw):
    img = Image.new("RGB", (mask.shape[1], mask.shape[0]), (255, 255, 255))
    rep = {}
    scanlate_text_layout.render_text_in_box(
        img, {"x": 0, "y": 0, "w": mask.shape[1], "h": mask.shape[0]}, "SERIOUSLY, SHE IS A TOTAL ANGEL.",
        font_size=30, font_category="regular", mask=mask, report=rep, **kw)
    return img, rep


def test_squeezing_is_on_by_default_and_stays_inside_the_balloon():
    mask = _narrow_oval()
    img, squeezed = _lettered(mask, squeeze=True)
    assert squeezed.get("squeeze") in (0.92, 0.85) and squeezed["size"] >= scanlate_tuning.TYPESET_COMFORT_PX
    ink = np.asarray(img.convert("L")) < 128
    assert not (ink & ~mask).any()


def test_a_text_that_fits_its_balloon_at_no_size_is_set_smaller_instead_of_running_out_of_it():
    mask = _narrow_oval(40, 62)
    img, rep = _lettered(mask, squeeze=True)
    assert rep["size"] <= scanlate_tuning.TYPESET_SMALLEST_PX and rep["squeeze"] < 1
    ink = np.asarray(img.convert("L")) < 128
    assert ink.any() and not (ink & ~mask).any()


def test_a_text_that_fits_its_balloon_only_off_the_middle_of_the_box_stays_in_the_balloon():
    mask = np.zeros((150, 70), bool)              # the box reaches far below its balloon
    mask[10:100, 8:62] = True
    img, rep = Image.new("RGB", (70, 150), "white"), {}
    scanlate_text_layout.render_text_in_box(
        img, {"x": 0, "y": 0, "w": 70, "h": 150}, "They closed the old bridge early, so everyone has to walk home "
        "along the river today.", mask=mask, squeeze=True, report=rep)
    dark = np.asarray(img.convert("L")) < 128
    assert dark.any() and not (dark & ~mask).any()


def test_turning_squeeze_off_restores_the_plain_fit(monkeypatch):
    mask = _narrow_oval()
    _img, rep = _lettered(mask, squeeze=False)
    assert "squeeze" not in rep and rep["size"] < scanlate_tuning.TYPESET_COMFORT_PX
    with monkeypatch.context() as m:
        m.setattr(scanlate_tuning, "TYPESET_SQUEEZE_FACTORS", ())
        _img, rep = _lettered(mask, squeeze=True)
    assert "squeeze" not in rep


def test_a_style_without_squeeze_is_the_plain_style():
    from scanlate.scanlate_fonts import TypesetStyle
    assert TypesetStyle().squeeze is True and TypesetStyle(squeeze=False).squeeze is False


def test_text_in_an_oval_keeps_clear_of_the_rim():
    img, rep = Image.new("RGB", (400, 300), "white"), {}
    mask = _oval(400, 300)
    scanlate_text_layout.render_text_in_box(img, {"x": 0, "y": 0, "w": 400, "h": 300}, "WHY IS UNNIE CRYING?",
                                            font_size=60, mask=mask, report=rep)
    dark = np.array(img.convert("L")) < 128
    cols = np.nonzero(dark.any(axis=0))[0]
    rows = np.nonzero(dark.any(axis=1))[0]
    widest_free = mask[rows[0]:rows[-1] + 1].sum(axis=1).max()
    assert cols[-1] - cols[0] < 0.9 * widest_free
