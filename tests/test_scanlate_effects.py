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


def _extent(img):
    ink = np.abs(np.asarray(img).astype(int) - 90).sum(axis=2) > 60
    cols, rows = np.flatnonzero(ink.any(axis=0)), np.flatnonzero(ink.any(axis=1))
    return cols[0], cols[-1], rows[0], rows[-1]


def test_stretch_in_a_roomy_box_widens_the_letters_and_keeps_their_height():
    plain, wide = _page(), _page()
    scanlate_effects.draw(plain, BOX, 24, None, {}, (250, 250, 250), _plain)
    report = {}
    scanlate_effects.draw(wide, BOX, 24, None, {"stretch_x": 1.6}, (250, 250, 250), _plain, report)
    p0, p1, pt, pb = _extent(plain)
    w0, w1, wt, wb = _extent(wide)
    assert (w1 - w0) == pytest.approx((p1 - p0) * 1.6, rel=0.08)
    assert abs((wb - wt) - (pb - pt)) <= 2
    assert not report


def test_stretch_in_a_tight_box_stops_at_the_box_and_says_so():
    tight = dict(BOX, w=60)
    page, report = _page(), {}
    scanlate_effects.draw(page, tight, 40, None, {"stretch_x": 2.0}, (250, 250, 250), _plain, report)
    w0, w1, _t, _b = _extent(page)
    assert w0 >= tight["x"] - 1 and w1 <= tight["x"] + tight["w"] + 1
    assert report == {"limited": True}


def test_stretch_tall_keeps_the_width_and_grows_in_a_tall_box():
    tall = dict(BOX, h=120)
    plain, high = Image.new("RGB", (240, 160), (90, 90, 90)), Image.new("RGB", (240, 160), (90, 90, 90))
    scanlate_effects.draw(plain, tall, 24, None, {}, (250, 250, 250), _plain)
    scanlate_effects.draw(high, tall, 24, None, {"stretch_y": 1.8}, (250, 250, 250), _plain)
    p0, p1, pt, pb = _extent(plain)
    w0, w1, wt, wb = _extent(high)
    assert (wb - wt) == pytest.approx((pb - pt) * 1.8, rel=0.1)
    assert abs((w1 - w0) - (p1 - p0)) <= 2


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


def test_an_outlined_effect_keeps_its_outline_unless_the_box_turns_it_off():
    shadow = scanlate_effects.canonical({"shadow": True, "gradient": "#ffd400"})
    with_outline = _lettered(effects=shadow, outline="on")
    none = _lettered(effects=shadow, outline="off")
    assert not np.array_equal(with_outline, none)
    # the outline colour (black under light text) is present only when it is on
    assert (with_outline.sum(axis=2) < 60).sum() > (none.sum(axis=2) < 60).sum()


def test_effects_follow_a_box_tilt():
    tilted = _lettered(tilt=10.0)
    both = _lettered(tilt=10.0, effects=scanlate_effects.canonical({"stretch_x": 1.6}))
    assert not np.array_equal(tilted, both)
