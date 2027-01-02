"""Lettering colour: the hand-set colour, the colour or fade sampled from the original lettering, and the automatic fill."""

import numpy as np
from PIL import Image

from scanlate import scanlate_tuning
from scanlate.scanlate_balloons import is_flat_dark_balloon
from scanlate.scanlate_inpaint import background_is_dark


def chosen_color(box: dict):
    """The region's hand-set text_color ("#rrggbb") as RGB, or None when it
    has none (or a malformed one, which falls back to the automatic fill)."""
    value = str(box.get("text_color") or "")
    if len(value) == 7 and value[0] == "#":
        try:
            return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
        except ValueError:
            return None
    return None


# Below this spread between the strongest and weakest channel the ink is grey: anti-aliased black
# or white lettering reads slightly tinted and must stay plain black or white.
_INK_MIN_CHROMA = 48
_INK_MIN_PIXELS = 30
_INK_MIN_DISTANCE = 90


_INK_HSV_MIN_DISTANCE = 50
_INK_HSV_MIN_HUE_DIFF = 15


def sampled_ink_color(page_bgr, box: dict):
    """The typical colour of the region's original lettering as RGB, or None when it is
    plain black or white (or too little ink was found to say). Taken from the page before
    the lettering is erased."""
    import cv2
    h, w = page_bgr.shape[:2]
    x, y = max(0, box["x"]), max(0, box["y"])
    roi = page_bgr[y:min(h, y + box["h"]), x:min(w, x + box["w"])]
    if roi.size == 0:
        return None
    background = np.median(roi.reshape(-1, 3), axis=0)
    distance = np.abs(roi.astype(int) - background.astype(int)).max(axis=2)
    ink = distance > _INK_MIN_DISTANCE
    if int(ink.sum()) < _INK_MIN_PIXELS:
        # On colored balloons RGB distance is small; try HSV where hue separates ink
        # from background even when both are saturated.
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        bg_hue = float(np.median(hsv.reshape(-1, 3)[:, 0]))
        hue_diff = np.minimum(np.abs(hsv[:, :, 0].astype(int) - int(bg_hue)),
                              180 - np.abs(hsv[:, :, 0].astype(int) - int(bg_hue)))
        ink = (hue_diff > _INK_HSV_MIN_HUE_DIFF) & (distance > _INK_HSV_MIN_DISTANCE)
        if int(ink.sum()) < _INK_MIN_PIXELS:
            return None
    core = ink & (distance >= np.median(distance[ink]))
    b, g, r = (int(v) for v in np.median(roi[core], axis=0))
    if max(r, g, b) - min(r, g, b) < _INK_MIN_CHROMA:
        return None
    return (r, g, b)


# A fade needs the lettering's top and bottom halves to differ clearly and both to be a real colour.
_FADE_MIN_DISTANCE = 55
_FADE_MAX_OFF_LINE = 50
_RING_MIN_SPAN = 0.85
_FADE_MIN_END_CHROMA = 30


def sampled_ink_fade(page_bgr, box: dict):
    """(top, bottom) RGB colours of the region's original lettering when it fades from one real
    colour to another down its height, else None. Read from the page before the erase, like
    sampled_ink_color; a single colour, black or white lettering, or too little ink gives None."""
    h, w = page_bgr.shape[:2]
    x, y = max(0, box["x"]), max(0, box["y"])
    roi = page_bgr[y:min(h, y + box["h"]), x:min(w, x + box["w"])]
    if roi.size == 0:
        return None
    import cv2
    background = np.median(roi.reshape(-1, 3), axis=0)
    distance = np.abs(roi.astype(int) - background.astype(int)).max(axis=2)
    # Art, a leaf or an outline around the lettering reaches the box edge; lettering strokes
    # sit inside it, so any stroke component touching the edge is not counted.
    ink = _without_border_components(distance > _INK_MIN_DISTANCE)
    if int(ink.sum()) < 2 * _INK_MIN_PIXELS:
        return None
    rows = np.where(ink.any(axis=1))[0]
    # The outer thirds, not the halves: each half of a fade already averages over half the change.
    third = max(1, (rows.max() - rows.min() + 1) // 3)
    top_end, bottom_end = rows.min() + third, rows.max() + 1 - third
    bands = [slice(0, top_end), slice(top_end, bottom_end), slice(bottom_end, roi.shape[0])]
    colours = []
    for part in bands:
        d, px = distance[part], roi[part]
        # Stroke interiors only: thin marks (a balloon outline, a glow) have none, and an
        # outline of another colour hugs the stroke's edge.
        m = cv2.erode(ink[part].astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        if int(m.sum()) < _INK_MIN_PIXELS:
            # A two-line balloon has no ink in the middle third; that is a step, not a gap to reject.
            colours.append(None)
            continue
        core = m & (d >= np.median(d[m]))
        b, g, r = (int(v) for v in np.median(px[core], axis=0))
        colours.append((r, g, b))
    top, middle, bottom = colours
    if top is None or bottom is None:
        return None
    chromas = [max(c) - min(c) for c in (top, bottom)]
    # A dark end of a real fade is duller than the light end (dark purple to lavender), but a
    # grey end is plain black or white lettering.
    if max(chromas) < _INK_MIN_CHROMA or min(chromas) < _FADE_MIN_END_CHROMA:
        return None
    span = np.array(bottom, float) - np.array(top, float)
    if np.abs(span).max() < _FADE_MIN_DISTANCE:
        return None
    # A real fade passes smoothly through the middle; two unrelated colours (a red rose over a
    # green leaf) do not land between each other.
    if middle is not None:
        along = float(np.dot(np.array(middle, float) - top, span) / np.dot(span, span))
        off = np.abs(np.array(middle, float) - (np.array(top, float) + along * span)).max()
        if not 0.1 <= along <= 0.9 or off > _FADE_MAX_OFF_LINE:
            return None
    return top, bottom


def _without_border_components(ink):
    """`ink` (bool array) minus every connected component that touches the array's edge, and
    minus specks (stray ornament fragments) far smaller than the largest stroke component."""
    import cv2
    _, labels = cv2.connectedComponents(ink.astype(np.uint8), connectivity=8)
    edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    inside = ink & ~np.isin(labels, edge[edge > 0])
    # A balloon outline is one component reaching nearly all the way round the box; lettering
    # is many small ones, so such a ring is not lettering however far it sits from the edge.
    for label in np.unique(labels[inside]):
        ys, xs = np.where(labels == label)
        if (ys.max() - ys.min() + 1) >= _RING_MIN_SPAN * ink.shape[0] and \
                (xs.max() - xs.min() + 1) >= _RING_MIN_SPAN * ink.shape[1]:
            inside &= labels != label
    sizes = np.bincount(labels[inside])
    if sizes.size > 1:
        sizes[0] = 0
        specks = np.where(sizes < 0.08 * sizes.max())[0]
        inside &= ~np.isin(labels, specks)
    return inside


def _fade_lettering(before, after, top, bottom) -> None:
    """Recolours, in place, the lettering drawn between `before` and `after` (the same region
    of the page, PIL images) from the solid `top` colour it was drawn in to a vertical fade
    from `top` to `bottom`. The lettering's own coverage is kept, so its anti-aliased edges
    stay soft."""
    b = np.asarray(before.convert("RGB")).astype(float)
    a = np.asarray(after.convert("RGB")).astype(float)
    away = np.array(top, float) - b
    weight = (a - b) * away
    share = np.clip(weight.sum(axis=2) / np.maximum((away * away).sum(axis=2), 1.0), 0.0, 1.0)
    rows = np.where((share > 0.1).any(axis=1))[0]
    if rows.size < 2:
        return
    t = np.clip((np.arange(b.shape[0]) - rows.min()) / max(rows.max() - rows.min(), 1), 0.0, 1.0)
    colour = np.array(top, float)[None, :] * (1 - t[:, None]) + np.array(bottom, float)[None, :] * t[:, None]
    out = b + share[:, :, None] * (colour[:, None, :] - b)
    after.paste(Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8)))


def _sampled_inks(page, regions: list, match_color: bool):
    """Per region, the colour its original lettering was drawn in and the (top, bottom) pair
    when it faded; both None unless `match_color`. A fade starts from its top colour."""
    inks = [sampled_ink_color(page, b) if match_color else None for b in regions]
    fades = [sampled_ink_fade(page, b) if match_color and chosen_color(b) is None else None
             for b in regions]
    fades = [_readable_fade(fade, _ground_median_bgr(page, b)) for fade, b in zip(fades, regions)]
    return [fade[0] if fade else ink for ink, fade in zip(inks, fades)], fades


# Lettering sampled from a pale original (tan or yellow on cream) is unreadable once set in the
# balloon's own paper. Below this contrast ratio the colour is deepened toward black (or toward
# white on a dark balloon) until it reads, keeping its hue; the automatic colour is used only
# when no such shade is found.
_MIN_SAMPLED_CONTRAST = 4.5
_DEEPEN_STEP = 0.05
_DEEPEN_LIMIT = 0.85


def _luminance(rgb) -> float:
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
              for c in (float(v) / 255.0 for v in rgb[:3])]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _too_faint(colour, ground) -> bool:
    """Whether `colour` has a contrast ratio under _MIN_SAMPLED_CONTRAST against `ground` (RGB)."""
    a, b = sorted((_luminance(colour), _luminance(ground)))
    return (b + 0.05) / (a + 0.05) < _MIN_SAMPLED_CONTRAST


def _ground_median(pil_img, box: dict):
    """Median RGB of `box` clipped to the page; the part past the page edge is not ground."""
    width, height = pil_img.size
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    x1, y1 = min(width, box["x"] + box["w"]), min(height, box["y"] + box["h"])
    if x1 <= x0 or y1 <= y0:
        return None
    return np.median(np.asarray(pil_img.crop((x0, y0, x1, y1)).convert("RGB")).reshape(-1, 3), axis=0)


def _ground_median_bgr(page_bgr, box: dict):
    h, w = page_bgr.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    roi = page_bgr[y0:min(h, box["y"] + box["h"]), x0:min(w, box["x"] + box["w"])]
    return np.median(roi.reshape(-1, 3), axis=0)[::-1] if roi.size else None


def _readable_fade(fade, ground):
    """`fade` (top, bottom) with both ends deepened to read on `ground`, or None when either end
    cannot be: lettering set in the automatic colour must not be recoloured back to the faint
    fade afterwards."""
    if fade is None or ground is None:
        return fade
    ends = [_readable_on(end, ground) for end in fade]
    return None if None in ends else tuple(ends)


def _readable_on(colour, ground):
    """`colour` as a whole RGB tuple, deepened toward black (or white, when it is the lighter
    of the two) until it has _MIN_SAMPLED_CONTRAST against `ground`; None when even the
    deepest step falls short."""
    if not _too_faint(colour, ground):
        return tuple(int(round(float(c))) for c in colour[:3])
    target = 0.0 if _luminance(ground) >= _luminance(colour) else 255.0
    steps = int(_DEEPEN_LIMIT / _DEEPEN_STEP)
    for i in range(1, steps + 1):
        t = i * _DEEPEN_STEP
        mixed = tuple(int(round(float(c) * (1 - t) + target * t)) for c in colour[:3])
        if not _too_faint(mixed, ground):
            return mixed
    return None


def _text_fill(pil_img, box: dict, sampled=None):
    """The hand-set colour if any, then the colour sampled from the original lettering
    (when the person turned that on); else white lettering on a dark balloon,
    black otherwise."""
    chosen = chosen_color(box)
    if chosen is not None:
        return chosen
    x, y = max(0, box["x"]), max(0, box["y"])
    roi = np.asarray(pil_img.crop((x, y, min(pil_img.width, box["x"] + box["w"]),
                                   min(pil_img.height, box["y"] + box["h"]))).convert("L"))
    ground = _ground_median(pil_img, box)
    if sampled is not None:
        readable = tuple(sampled) if ground is None else _readable_on(sampled, ground)
        if readable is not None:
            return readable
    if roi.size and box.get("kind_rule") in ("detector", "headline"):
        # Its box holds the page round it too, as light as the balloon or the headline's bar is dark.
        h, w = roi.shape
        dark = float(np.median(roi[h // 4:h - h // 4, w // 4:w - w // 4])) < scanlate_tuning.BALLOON_WHITE_TEXT_BELOW
        return (255, 255, 255) if dark else (0, 0, 0)
    if roi.size and (background_is_dark(roi) or is_flat_dark_balloon(roi)):
        return (255, 255, 255)
    return (0, 0, 0)


# The outline the original put round its lettering, found by looking for white or black letters with a ring of one
# other colour just outside them. Letters touching the box's edge are the paper or the balloon, not lettering.
_EDGE_FILLS = ((255, 255, 255), (0, 0, 0))
_EDGE_CORE_DISTANCE = 45
_EDGE_MIN_PART_PX = 40
_EDGE_MAX_CORE_SHARE = 0.35
_EDGE_RING_NEAR_PX, _EDGE_RING_FAR_PX, _EDGE_GROUND_PX = 1, 4, 15
_EDGE_MIN_FROM_FILL = 60
_EDGE_MAX_SPREAD = 35
_EDGE_MIN_RING_SHARE = 0.3
_EDGE_MIN_FROM_GROUND = 20
_EDGE_MIN_CHROMA = 25  # a black, white or grey outline is what the plain rules already give
_EDGE_PAPER_SHARE = 0.85  # of a box this near its median grey, and light: plain paper, see sampled_edge_colour
_EDGE_PAPER_SPREAD, _EDGE_PAPER_LIGHT = 40, 127


def sampled_edge_colour(page_bgr, box: dict):
    """The RGB colour of the outline the original lettering was drawn with, or None when it had none: white
    or black letters ringed by one steady colour that differs from the ground farther out. A plain letter on
    paper has paper round it, so it finds nothing. Taken from the page before the lettering is erased."""
    import cv2
    h, w = page_bgr.shape[:2]
    x, y = max(0, int(box["x"])), max(0, int(box["y"]))
    roi = page_bgr[y:min(h, y + int(box["h"])), x:min(w, x + int(box["w"]))]
    if roi.ndim != 3 or roi.shape[2] != 3 or roi.shape[0] < 16 or roi.shape[1] < 16:
        return None
    grey = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(int)
    median = float(np.median(grey))
    # On flat light paper the white "letters" found are the paper's own islands (the counters of plain letters),
    # and a coloured plain letter looks ringed by its own colour; plain coloured lettering is left plain.
    if median >= _EDGE_PAPER_LIGHT and float((np.abs(grey - median) <= _EDGE_PAPER_SPREAD).mean()) >= _EDGE_PAPER_SHARE:
        return None
    rgb = roi[:, :, ::-1].astype(int)
    for fill in _EDGE_FILLS:
        found = _edge_round(cv2, rgb, fill)
        if found is not None:
            return found
    return None


def _edge_round(cv2, rgb, fill):
    near = (np.abs(rgb - np.array(fill)).max(axis=2) <= _EDGE_CORE_DISTANCE).astype(np.uint8)
    near = cv2.morphologyEx(near, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(near, connectivity=8)
    rows, cols = near.shape
    core = np.zeros(near.shape, np.uint8)
    for i in range(1, count):
        px, py, pw, ph, area = (int(v) for v in stats[i])
        if area >= _EDGE_MIN_PART_PX and px > 0 and py > 0 and px + pw < cols and py + ph < rows:
            core[labels == i] = 1
    if not core.any() or core.mean() > _EDGE_MAX_CORE_SHARE:
        return None

    def grown(px):
        return cv2.dilate(core, np.ones((2 * px + 1, 2 * px + 1), np.uint8)) > 0
    ring = grown(_EDGE_RING_FAR_PX) & ~grown(_EDGE_RING_NEAR_PX)
    ring &= np.abs(rgb - np.array(fill)).max(axis=2) > _EDGE_MIN_FROM_FILL
    ground = ~grown(_EDGE_GROUND_PX)
    if ring.sum() < _EDGE_MIN_RING_SHARE * core.sum() or not ground.any():
        return None
    pixels = rgb[ring]
    colour = np.median(pixels, axis=0)
    if float(np.abs(pixels - colour).max(axis=1).mean()) > _EDGE_MAX_SPREAD:
        return None
    if float(colour.max() - colour.min()) < _EDGE_MIN_CHROMA:
        return None
    if float(np.abs(colour - np.median(rgb[ground], axis=0)).max()) < _EDGE_MIN_FROM_GROUND:
        return None
    return tuple(int(v) for v in colour)
