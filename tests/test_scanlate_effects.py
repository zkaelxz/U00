"""Hand-set lettering effects: shadow, gradient and stretch change only the box that sets them."""

import numpy as np
import pytest

pytest.importorskip("cv2")
from PIL import Image

from scanlate import scanlate_effects
from scanlate.scanlate_text_layout import render_text_in_box

BOX = {"x": 20, "y": 20, "w": 200, "h": 60}


def _plain(target, box, size, mask):
    render_text_in_box(target, box, "BOOM", font_size=size, fill=(250, 250, 250))


def _page():
    return Image.new("RGB", (240, 100), (90, 90, 90))


def test_stored_form_drops_defaults_and_rejects_bad_values():
    assert scanlate_effects.canonical({"shadow": False, "stretch_x": 1.0}) is None
    assert scanlate_effects.canonical(None) is None
    assert scanlate_effects.parse(scanlate_effects.canonical({"shadow": True, "stretch_x": 1.5})) == {
        "shadow": True, "stretch_x": 1.5}
    with pytest.raises(ValueError):
        scanlate_effects.canonical({"gradient": "red"})
    with pytest.raises(ValueError):
        scanlate_effects.canonical({"stretch_y": 9})
    assert scanlate_effects.parse("not json") is None


def test_effects_path_with_nothing_set_matches_the_plain_render_within_rounding():
    plain, boxed = _page(), _page()
    _plain(plain, BOX, 40, None)
    scanlate_effects.draw(boxed, BOX, 40, None, {}, (250, 250, 250), _plain)
    assert np.abs(np.asarray(plain).astype(int) - np.asarray(boxed).astype(int)).max() <= 6


def test_shadow_darkens_beside_light_text_and_leaves_the_text_alone():
    plain, shaded = _page(), _page()
    _plain(plain, BOX, 40, None)
    scanlate_effects.draw(shaded, BOX, 40, None, {"shadow": True}, (250, 250, 250), _plain)
    diff = np.asarray(shaded).astype(int) - np.asarray(plain).astype(int)
    assert diff.min() < -30 and diff.max() <= 1
    assert (np.asarray(shaded) == 250).all(axis=2).sum() >= (np.asarray(plain) == 250).all(axis=2).sum() * 0.95


def test_gradient_runs_from_the_text_colour_to_the_chosen_one():
    page = _page()
    scanlate_effects.draw(page, BOX, 40, None, {"gradient": "#ff0000"}, (250, 250, 250), _plain)
    arr = np.asarray(page).astype(int)
    ink = (np.abs(arr - 90).sum(axis=2) > 60)
    rows = np.flatnonzero(ink.any(axis=1))
    top = arr[rows[0]:rows[0] + 3][ink[rows[0]:rows[0] + 3]].mean(axis=0)
    bottom = arr[rows[-1] - 2:rows[-1] + 1][ink[rows[-1] - 2:rows[-1] + 1]].mean(axis=0)
    assert top[1] > bottom[1] + 60 and bottom[0] > bottom[1] + 60


def test_stretch_widens_the_lettering_inside_the_same_box():
    plain, wide = _page(), _page()
    scanlate_effects.draw(plain, BOX, 40, None, {}, (250, 250, 250), _plain)
    scanlate_effects.draw(wide, BOX, 40, None, {"stretch_x": 2.0}, (250, 250, 250), _plain)

    def extent(img):
        ink = np.abs(np.asarray(img).astype(int) - 90).sum(axis=2) > 60
        cols, rows = np.flatnonzero(ink.any(axis=0)), np.flatnonzero(ink.any(axis=1))
        return cols[0], cols[-1], rows[-1] - rows[0]
    (p0, p1, ph), (w0, w1, wh) = extent(plain), extent(wide)
    assert (w1 - w0) / wh > (p1 - p0) / ph * 1.3
    assert w0 >= BOX["x"] - 1 and w1 <= BOX["x"] + BOX["w"] + 1


def _lettered(**extra):
    from scanlate import scanlate_render
    page = Image.new("RGB", (260, 120), (200, 200, 200))
    region = dict(BOX, translated_text="Boom boom", kind="sfx", font_size=36, **extra)
    scanlate_render._letter_balloons(page, "x.png", [region], None, None, None, [None])
    return np.asarray(page).astype(int)


def test_only_the_box_that_sets_effects_is_lettered_differently():
    plain = _lettered()
    assert np.array_equal(plain, _lettered(effects=None))
    assert np.array_equal(plain, _lettered(effects="not json"))
    shaded = _lettered(effects=scanlate_effects.canonical({"shadow": True, "gradient": "#aa0000"}))
    assert not np.array_equal(plain, shaded)
    assert (shaded[..., 0] - shaded[..., 1]).max() > 40


def test_effects_follow_a_box_tilt():
    tilted = _lettered(tilt=10.0)
    both = _lettered(tilt=10.0, effects=scanlate_effects.canonical({"stretch_x": 1.6}))
    assert not np.array_equal(tilted, both)
