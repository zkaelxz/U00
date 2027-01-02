"""Owns the hand-set lettering effects of one text box (drop shadow, gradient of one chosen colour, stretched width or height)."""
import json
import re

import numpy as np
from PIL import Image

MIN_STRETCH, MAX_STRETCH = 0.5, 2.5
_HEX = re.compile(r"^#[0-9a-f]{6}$")
# A lettering pixel this close to the text colour takes the gradient; the outline keeps its own colour.
_FILL_MATCH_DISTANCE = 80
_SHADOW_STRENGTH = 0.6
# How far the top of a gradient is lightened toward white, and how far the bottom is darkened.
_GRADIENT_LIGHTEN, _GRADIENT_DARKEN = 0.55, 0.6
# Share of the lettering's ink allowed outside the box or balloon shape after a stretch.
_OUTSIDE_SHARE = 0.02
# Smallest share of its fitted size a stretched lettering is shrunk to.
_MIN_SHRINK = 0.4


def canonical(values) -> str | None:
    """The stored form of an effects setting: sorted-key JSON of only what differs from no effect,
    or None when nothing is set. Raises ValueError for a value the render could not use."""
    if values is None:
        return None
    if not isinstance(values, dict):
        raise ValueError("effects must be an object")
    out: dict = {}
    if values.get("shadow"):
        out["shadow"] = True
    gradient = values.get("gradient")
    if gradient:
        if not isinstance(gradient, str) or not _HEX.match(gradient.lower()):
            raise ValueError("gradient must be a #rrggbb colour")
        out["gradient"] = gradient.lower()
    for key in ("stretch_x", "stretch_y"):
        value = values.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not MIN_STRETCH <= value <= MAX_STRETCH:
            raise ValueError(f"{key} must be between {MIN_STRETCH} and {MAX_STRETCH}")
        if abs(value - 1.0) > 1e-6:
            out[key] = round(float(value), 3)
    return json.dumps(out, sort_keys=True, separators=(",", ":")) if out else None


def parse(raw) -> dict | None:
    """A box's stored effects as a dict, or None for none or anything unreadable (the render then
    letters the box as it always did)."""
    if not raw:
        return None
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
        return json.loads(canonical(values) or "null")
    except (ValueError, TypeError):
        return None


def _hex_rgb(value: str) -> np.ndarray:
    return np.array([int(value[i:i + 2], 16) for i in (1, 3, 5)], np.float32)


def _ground_layers(size: tuple, box: dict, font_size: int, mask, render) -> tuple:
    """(coverage 0..1, colour*coverage) of the text `render` draws in `box` inside a `size` frame.
    Drawn once on white and once on black, which gives exact coverage and colour without fringes."""
    layers = []
    for ground in (255, 0):
        layer = Image.new("RGB", size, (ground,) * 3)
        render(layer, box, font_size, mask)
        layers.append(np.asarray(layer).astype(np.float32))
    white, black = layers
    return np.clip(1.0 - (white - black).mean(axis=2) / 255.0, 0.0, 1.0), black


def draw(target, box: dict, font_size: int, mask, effects: dict, fill, render, report: dict | None = None) -> None:
    """Letters `box` onto `target` with `effects`. `render(target, box, size, mask)` draws the plain
    text. A stretch gives the asked proportions: the letters keep their size while the box (and the
    balloon's shape) has room, and are made smaller, in proportion, only as far as the box needs;
    `report["limited"]` is set when they were."""
    pad = max(2, round(font_size / 4)) if effects.get("shadow") else 0
    x0, y0 = max(0, int(box["x"] - pad)), max(0, int(box["y"] - pad))
    x1, y1 = min(target.width, int(box["x"] + box["w"] + pad)), min(target.height, int(box["y"] + box["h"] + pad))
    if x1 <= x0 or y1 <= y0:
        return
    frame = (x1 - x0, y1 - y0)
    frame_box = dict(box, x=box["x"] - x0, y=box["y"] - y0)
    coverage, premult = _ground_layers(frame, frame_box, font_size, mask, render)
    if not (coverage > 0.02).any():
        return
    room = _room(frame_box, mask, frame)
    coverage, premult, limited = _stretched(coverage, premult, effects.get("stretch_x", 1.0),
                                            effects.get("stretch_y", 1.0), room)
    if limited and report is not None:
        report["limited"] = True
    ink = coverage > 0.02
    colour = np.where(ink[..., None], premult / np.maximum(coverage, 1e-3)[..., None], 0.0).clip(0, 255)
    base_colour = (np.array(fill[:3], np.float32) if isinstance(fill, tuple)
                   else np.median(colour[coverage > 0.9], axis=0) if (coverage > 0.9).any() else np.zeros(3, np.float32))
    if effects.get("gradient"):
        colour = _with_gradient(colour, coverage, base_colour, _hex_rgb(effects["gradient"]))
    out = np.asarray(target.crop((x0, y0, x1, y1))).astype(np.float32)
    if effects.get("shadow"):
        out = _with_shadow(out, coverage, font_size, base_colour)
    a = coverage[..., None]
    out = out * (1.0 - a) + colour * a
    target.paste(Image.fromarray(out.round().astype(np.uint8)), (x0, y0))


def _room(frame_box: dict, mask, frame: tuple) -> np.ndarray:
    """Where the lettering may go, in frame coordinates: the balloon's shape, or the box."""
    room = np.zeros((frame[1], frame[0]), bool)
    top, left = max(0, frame_box["y"]), max(0, frame_box["x"])
    bottom, right = min(frame[1], frame_box["y"] + frame_box["h"]), min(frame[0], frame_box["x"] + frame_box["w"])
    if mask is None:
        room[top:bottom, left:right] = True
    else:
        m = np.asarray(mask)[top - frame_box["y"]:bottom - frame_box["y"], left - frame_box["x"]:right - frame_box["x"]]
        room[top:bottom, left:right] = m
    return room


def _stretched(coverage, premult, want_x: float, want_y: float, room):
    """The lettering scaled about its centre by `want_x` across and `want_y` down, then smaller by one
    factor until it stays inside `room`. Returns (coverage, premult, shrunk)."""
    import cv2
    if abs(want_x - 1.0) < 1e-6 and abs(want_y - 1.0) < 1e-6:
        return coverage, premult, False
    rows, cols = np.flatnonzero((coverage > 0.02).any(axis=1)), np.flatnonzero((coverage > 0.02).any(axis=0))
    top, bottom, left, right = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    ink_h, ink_w = bottom - top, right - left
    cy, cx = (top + bottom) / 2, (left + right) / 2
    ys, xs = np.flatnonzero(room.any(axis=1)), np.flatnonzero(room.any(axis=0))

    def scaled(fx: float, fy: float):
        nh, nw = max(1, round(ink_h * fy)), max(1, round(ink_w * fx))
        new_top, new_left = round(cy - nh / 2), round(cx - nw / 2)
        # Kept inside the room's extent; a shape that cannot take the move is caught by the ink test below.
        new_top = int(min(max(new_top, ys[0]), max(ys[0], ys[-1] + 1 - nh)))
        new_left = int(min(max(new_left, xs[0]), max(xs[0], xs[-1] + 1 - nw)))
        cov, pre = np.zeros_like(coverage), np.zeros_like(premult)
        t0, l0 = max(0, new_top), max(0, new_left)
        t1, l1 = min(coverage.shape[0], new_top + nh), min(coverage.shape[1], new_left + nw)
        if t1 <= t0 or l1 <= l0:
            return cov, pre
        patch = (slice(top, bottom), slice(left, right))
        small_cov = cv2.resize(coverage[patch], (nw, nh), interpolation=cv2.INTER_AREA if nw * nh < ink_w * ink_h else cv2.INTER_CUBIC)
        small_pre = cv2.resize(premult[patch], (nw, nh), interpolation=cv2.INTER_AREA if nw * nh < ink_w * ink_h else cv2.INTER_CUBIC)
        cov[t0:t1, l0:l1] = small_cov[t0 - new_top:t1 - new_top, l0 - new_left:l1 - new_left].clip(0.0, 1.0)
        pre[t0:t1, l0:l1] = small_pre[t0 - new_top:t1 - new_top, l0 - new_left:l1 - new_left].clip(0.0, 255.0)
        return cov, pre

    def fits(cov) -> bool:
        ink = cov > 0.2
        return ink.sum() == 0 or (ink & ~room).sum() <= _OUTSIDE_SHARE * ink.sum()

    # The asked proportions win over the largest fitting size: when the lettering already fills the
    # box, it is made smaller by the same factor in both directions until the stretched shape fits.
    room_w, room_h = xs[-1] + 1 - xs[0], ys[-1] + 1 - ys[0]
    k = min(1.0, room_w / (ink_w * want_x), room_h / (ink_h * want_y))
    for _ in range(20):
        cov, pre = scaled(k * want_x, k * want_y)
        if k <= _MIN_SHRINK or fits(cov):
            return cov, pre, k < 0.999
        k *= 0.95
    return cov, pre, True


def _with_gradient(colour, coverage, text_colour, end):
    """`colour` with the text's own fill replaced by a ramp of the chosen colour, light at the top of the
    lettering to dark at the bottom. The ramp uses only the chosen colour: a ramp that starts at black or
    white text colour hid most of the chosen colour in the upper half."""
    rows = np.flatnonzero((coverage > 0.02).any(axis=1))
    top, bottom = rows[0], rows[-1]
    t = np.clip((np.arange(coverage.shape[0]) - top) / max(1, bottom - top), 0.0, 1.0)[:, None, None]
    ramp = (end + (255 - end) * _GRADIENT_LIGHTEN) * (1.0 - t) + end * _GRADIENT_DARKEN * t
    is_fill = np.abs(colour - text_colour).mean(axis=2, keepdims=True) < _FILL_MATCH_DISTANCE
    return np.where(is_fill, np.broadcast_to(ramp, colour.shape), colour)


def _with_shadow(base, coverage, font_size: int, fill):
    """`base` darkened under the lettering, offset down and right and softened, in the colour that
    contrasts with the text (black under light text, grey under dark text)."""
    import cv2
    d = max(1, round(font_size / 14))
    shifted = np.zeros_like(coverage)
    shifted[d:, d:] = coverage[:-d, :-d] if coverage.shape[0] > d and coverage.shape[1] > d else 0
    shifted = cv2.GaussianBlur(shifted, (0, 0), max(0.5, d / 2))
    light = float(np.mean(fill)) > 127
    colour = np.zeros(3, np.float32) if light else np.full(3, 110.0, np.float32)
    a = (shifted * _SHADOW_STRENGTH)[..., None]
    return base * (1.0 - a) + colour * a
