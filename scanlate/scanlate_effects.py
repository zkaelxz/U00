"""Owns the hand-set lettering effects of one text box (drop shadow, two-colour gradient, stretched width or height)."""
import json
import re

import numpy as np
from PIL import Image

MIN_STRETCH, MAX_STRETCH = 0.5, 2.5
_HEX = re.compile(r"^#[0-9a-f]{6}$")
# A lettering pixel this close to the text colour takes the gradient; the outline keeps its own colour.
_FILL_MATCH_DISTANCE = 80
_SHADOW_STRENGTH = 0.6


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


def draw(target, box: dict, font_size: int, mask, effects: dict, fill, render) -> None:
    """Letters `box` onto `target` with `effects`. `render(target, box, size, mask)` draws the plain
    text. A stretch lays the text out in the box shrunk by that factor and scales the lettering back
    up to the box, so the stretched letters still stay inside it."""
    import cv2  # optional dependency, so the stored-form helpers above work without it
    sx, sy = effects.get("stretch_x", 1.0), effects.get("stretch_y", 1.0)
    pad = max(2, round(font_size / 4)) if effects.get("shadow") else 0
    x0, y0 = max(0, box["x"] - pad), max(0, box["y"] - pad)
    x1, y1 = min(target.width, box["x"] + box["w"] + pad), min(target.height, box["y"] + box["h"] + pad)
    if x1 <= x0 or y1 <= y0:
        return
    frame_w, frame_h = x1 - x0, y1 - y0
    small = (max(1, round(frame_w / sx)), max(1, round(frame_h / sy)))
    small_box = dict(box, x=round((box["x"] - x0) / sx), y=round((box["y"] - y0) / sy),
                     w=max(1, round(box["w"] / sx)), h=max(1, round(box["h"] / sy)))
    small_mask = None
    if mask is not None:
        small_mask = cv2.resize(np.asarray(mask).astype(np.uint8), (small_box["w"], small_box["h"]),
                                interpolation=cv2.INTER_NEAREST) > 0
    coverage, premult = _ground_layers(small, small_box, font_size, small_mask, render)
    if small != (frame_w, frame_h):
        coverage = cv2.resize(coverage, (frame_w, frame_h), interpolation=cv2.INTER_CUBIC).clip(0.0, 1.0)
        premult = cv2.resize(premult, (frame_w, frame_h), interpolation=cv2.INTER_CUBIC).clip(0.0, 255.0)
    ink = coverage > 0.02
    if not ink.any():
        return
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


def _with_gradient(colour, coverage, start, end):
    """`colour` with the text's own colour blended from `start` at the top of the lettering to `end` at the bottom."""
    rows = np.flatnonzero((coverage > 0.02).any(axis=1))
    top, bottom = rows[0], rows[-1]
    t = np.clip((np.arange(coverage.shape[0]) - top) / max(1, bottom - top), 0.0, 1.0)[:, None, None]
    ramp = start * (1.0 - t) + end * t
    is_fill = np.abs(colour - start).mean(axis=2, keepdims=True) < _FILL_MATCH_DISTANCE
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
