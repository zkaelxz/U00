"""Owns the fixes to what the erase takes for text on art beyond the model's own mask: the glow that hugs light lettering, the trailing dots a tight box leaves outside, and drawn marks of another colour the mask caught."""
import numpy as np

from scanlate import scanlate_tuning

# How far past the already grown lettering mask a glow is followed.
GLOW_REACH_PX = 14
# A glow pixel's hue differs from the sampled glow's by less than this (OpenCV hue, 0..179).
GLOW_HUE_TOLERANCE = 14
# The haze of a glow fades out: its outer pixels are less saturated than the ring it was sampled from, and
# the hue match and the join to the lettering keep this lower floor from taking art.
GLOW_FADE_MIN_SAT = 55
# A glow pixel is at least this bright (HSV value, 0..255).
GLOW_MIN_VALUE = 40


# The grown mask can end inside the faded rim of a wide glow, where the ring is still this much more saturated
# than the ground and the fill would carry that tint into the hole as a ghost of the lettering. The rim is
# followed this far, only for lettering whose glow was sampled.
_GLOW_RIM_SAT_GAP = 8
_GLOW_RIM_REACH_PX = 6
_GLOW_MIN_GROUND_PX = 40
# A glow on flat pale ground: the ground is at least this bright (HSV value) and varies by at most this much in
# value and saturation; the ring within _PALE_RING_PX of the letters is this much darker or more saturated.
_PALE_GROUND_MIN_VALUE = 200
_FLAT_GROUND_SPREAD = 8
_PALE_RING_PX = 5
_PALE_GLOW_GAP = 12
# Pale glow on art that is not flat: read by hue (see _tinted_band).
_TINT_RING_PX = 8
_TINT_REACH_PX = 20
_TINT_MAX_HUE_SPREAD = 0.1
_TINT_MIN_SAT = 30
_TINT_HUE_TOLERANCE = 22
_TINT_SAT_SHARE = 0.3
_TINT_GROW_PX = 5
_TINT_MIN_VALUE = 170
_TINT_DARK_BELOW = 140
# A dark glow is followed out to where a band of the ring is within this much (HSV value) of the ground, which is
# read this far from the letters; the reach is never less or more than these.
_DARK_HALO_FADED_GAP = 4
_DARK_HALO_GROUND_PX = 16
_DARK_HALO_MIN_REACH_PX = 4
_DARK_HALO_MAX_REACH_PX = 14
# The fill still copies the last faint tone of the glow, so the erase goes this far past where it looks faded.
_DARK_HALO_MARGIN_PX = 4


def glow_beyond(roi_bgr: np.ndarray, found: np.ndarray, glow_rgb: tuple) -> np.ndarray:
    """The pixels of `roi_bgr` to erase beyond `found` (the grown lettering mask): saturated pixels
    of the sampled glow's hue within GLOW_REACH_PX of it, and its faded rim within _GLOW_RIM_REACH_PX, only
    those joined to it, so a drawing of the same colour that does not touch the lettering's glow is left alone."""
    import cv2
    hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
    glow_hue = int(cv2.cvtColor(np.array([[glow_rgb[::-1]]], np.uint8), cv2.COLOR_BGR2HSV)[0, 0, 0])
    hue_gap = np.abs(hsv[:, :, 0].astype(np.int16) - glow_hue)
    hue_gap = np.minimum(hue_gap, 180 - hue_gap)
    on_hue = hue_gap <= GLOW_HUE_TOLERANCE
    tinted = (hsv[:, :, 1] >= GLOW_FADE_MIN_SAT) & on_hue
    reach = cv2.dilate(found.astype(np.uint8), np.ones((2 * GLOW_REACH_PX + 1,) * 2, np.uint8)) > 0
    away = cv2.distanceTransform((~found).astype(np.uint8), cv2.DIST_L2, 5)
    ground = away > GLOW_REACH_PX
    if int(ground.sum()) >= _GLOW_MIN_GROUND_PX:
        floor = float(np.median(hsv[:, :, 1][ground]))
        # Dark outline and line pixels show noisy saturation; a glow is lit.
        tinted |= ((hsv[:, :, 1] >= floor + _GLOW_RIM_SAT_GAP) & (hsv[:, :, 2] >= GLOW_MIN_VALUE) & on_hue
                   & (away <= _GLOW_RIM_REACH_PX))
    candidates = tinted & reach & ~found
    count, labels = cv2.connectedComponents((candidates | found).astype(np.uint8), connectivity=8)
    touching = np.zeros(count, bool)
    touching[np.unique(labels[found]).astype(np.intp)] = True
    return candidates & touching[labels.astype(np.intp)]


# A haze is what the grown lettering mask leaves of a glow: a ring round it that is this much more saturated
# than the ground beyond, of one hue and fading. Its rim is followed until it is this close to the ground.
_HAZE_SAT_GAP = 20
_HAZE_RIM_SAT_GAP = 8
# How far out its three bands lie in px, and the most the outer two keep of the first one's extra saturation.
_HAZE_BANDS = ((0, scanlate_tuning.HALO_GLOW_REACH_PX), (scanlate_tuning.HALO_GLOW_REACH_PX, 8), (8, GLOW_REACH_PX))
_HAZE_FADED = (0.75, 0.5)
_HAZE_HUE_SPREAD = 10   # median distance in OpenCV hue (0..179) from the ring's own hue


def haze_beyond(roi_bgr: np.ndarray, found: np.ndarray) -> np.ndarray:
    """The pixels to erase beyond `found` (the grown lettering mask) of a glow whose strong part that mask
    already took. Too pale for `sample_glow`, what is left still tints whatever the hole is filled from."""
    import cv2
    none = np.zeros(found.shape, bool)
    hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
    away = cv2.distanceTransform((~found).astype(np.uint8), cv2.DIST_L2, 5)
    ring = (away > 0) & (away <= scanlate_tuning.HALO_GLOW_REACH_PX)
    ground = away > GLOW_REACH_PX
    least = scanlate_tuning.HALO_GLOW_MIN_RING_PX
    if min(int(ring.sum()), int(ground.sum())) < least:
        return none
    sat, floor = hsv[:, :, 1], float(np.median(hsv[:, :, 1][ground]))
    # A glow fades with every step away; coloured art, a coloured balloon or a plate stays as it is.
    over = [float(np.median(sat[band])) - floor if (band := (away > a) & (away <= b)).any() else 0.0
            for a, b in _HAZE_BANDS]
    if over[1] > _HAZE_FADED[0] * over[0] or over[2] > _HAZE_FADED[1] * over[0]:
        return none
    # Hue and saturation of near-black are noise.
    if over[0] < _HAZE_SAT_GAP or float(np.median(hsv[:, :, 2][ring])) < GLOW_MIN_VALUE:
        return none
    vivid = ring & (sat >= floor + _HAZE_SAT_GAP)
    b, g, r = (float(np.median(roi_bgr[:, :, c][vivid])) for c in range(3))
    hue = int(cv2.cvtColor(np.array([[(b, g, r)]], np.uint8), cv2.COLOR_BGR2HSV)[0, 0, 0])
    gap = np.abs(hsv[:, :, 0].astype(np.int16) - hue)
    gap = np.minimum(gap, 180 - gap)
    if float(np.median(gap[ring])) > _HAZE_HUE_SPREAD / 2 or float((gap[ring] <= _HAZE_HUE_SPREAD).mean()) < 0.75:
        return none
    haze = (sat >= floor + _HAZE_RIM_SAT_GAP) & (gap <= GLOW_HUE_TOLERANCE) & (away <= GLOW_REACH_PX) & ~found
    count, labels = cv2.connectedComponents((haze | found).astype(np.uint8), connectivity=8)
    touching = np.zeros(count, bool)
    touching[np.unique(labels[found]).astype(np.intp)] = True
    return haze & touching[labels.astype(np.intp)]


# A soft shadow on a balloon's white paper: how far from the grown lettering mask it is followed, the faintest and
# the strongest it differs from the paper, and the share of the ring beside the letters that it tints.
_SHADOW_REACH_PX = 14
_SHADOW_RING_PX = 6
_SHADOW_MIN_OFF, _SHADOW_MAX_OFF = 2, 45
_SHADOW_CLEAR_OFF = 8
_SHADOW_MIN_SHARE = 0.1
_SHADOW_FADED_SHARE = 0.5  # of its strength that is left past that ring; a drawn patch of tone is as strong there
_WHITE_PAPER_MIN = 240    # on grey tone the pale edge round the letters is a halo, and art can run under them
_PAPER_MIN_SHARE = 0.95   # of the paper beyond the shadow that has one colour
_SHADOW_ART_GAP_PX = 3    # a drawn line's soft edge is as pale as a shadow
_OUTSIDE_MIN_PX = 9       # a line drawn on the paper is thinner than what lies outside a balloon
_SHADOW_HOLE_PX = 12      # between two strokes: a bit of them that the mask missed


def _lines_into_the_letters(marks: np.ndarray, solid: np.ndarray, away: np.ndarray) -> bool:
    """Whether a line of `marks`, however pale, comes from beyond a shadow's reach right up to the lettering, so
    that only the model can draw it on. `solid`: what is drawn and all outside the balloon, `away`: the distance
    from the lettering. The balloon's own outline is none: it runs along the thick area outside it."""
    import cv2
    opened = cv2.morphologyEx(solid.astype(np.uint8), cv2.MORPH_OPEN, np.ones((_OUTSIDE_MIN_PX,) * 2, np.uint8))
    outline = cv2.dilate(opened, np.ones((2 * _SHADOW_RING_PX + 1,) * 2, np.uint8)) > 0
    lines = marks & ~outline
    labels = cv2.connectedComponents(lines.astype(np.uint8), connectivity=8)[1]
    return np.intersect1d(labels[lines & (away > _SHADOW_REACH_PX)], labels[lines & (away <= _SHADOW_RING_PX)]).size > 0


def shadow_on_paper(roi_bgr: np.ndarray, found: np.ndarray, outside: np.ndarray) -> np.ndarray | None:
    """The pixels beyond `found` (the grown lettering mask) of a soft shadow round lettering on a balloon's plain
    white paper, or None. `outside`: all but the balloon. The shadow is too pale for a glow, yet it keeps the paper from
    counting as flat, and the model then draws a grey blot of the letters from it."""
    import cv2
    away = cv2.distanceTransform((~found).astype(np.uint8), cv2.DIST_L2, 5)
    beyond = (away > _SHADOW_REACH_PX) & ~outside
    if int(beyond.sum()) < _GLOW_MIN_GROUND_PX:
        return None
    white = np.median(roi_bgr[beyond], axis=0)
    if white.min() < _WHITE_PAPER_MIN:
        return None
    off = np.abs(roi_bgr.astype(np.int16) - white).max(axis=2)
    drawn = (off > _SHADOW_MAX_OFF) & ~found
    near_art = cv2.dilate((drawn | outside).astype(np.uint8), np.ones((2 * _SHADOW_ART_GAP_PX + 1,) * 2, np.uint8)) > 0
    paper, ring = beyond & ~near_art, (away > 0) & (away <= _SHADOW_RING_PX) & ~near_art
    if not paper.any() or not ring.any() or (off[paper] <= _SHADOW_CLEAR_OFF).mean() < _PAPER_MIN_SHARE \
            or (off[ring] > _SHADOW_CLEAR_OFF).mean() < _SHADOW_MIN_SHARE:
        return None
    near, far = (ring & (away <= _SHADOW_RING_PX / 2)), (away > _SHADOW_RING_PX) & (away <= _SHADOW_REACH_PX) & ~near_art
    if not near.any() or not far.any() \
            or np.percentile(off[far], 95) > _SHADOW_FADED_SHARE * np.percentile(off[near], 95):
        return None
    if _lines_into_the_letters((off > _SHADOW_CLEAR_OFF) & ~found, drawn | outside, away):
        return None
    shadow = (off > _SHADOW_MIN_OFF) & (away <= _SHADOW_REACH_PX) & ~near_art & ~found
    labels = cv2.connectedComponents((shadow | found).astype(np.uint8), connectivity=8)[1]
    return shadow & np.isin(labels, np.unique(labels[found]))


def fill_with_paper(roi_bgr: np.ndarray, erase: np.ndarray, outside: np.ndarray) -> np.ndarray:
    """Paints `erase` with the paper's colour (in place) where shadow_on_paper() has shown that the paper is plain,
    and returns what it painted. Beside a drawn line or `outside` the lettering is left to the model."""
    import cv2
    grown = {px: np.ones((2 * px + 1,) * 2, np.uint8) for px in (_SHADOW_ART_GAP_PX, _SHADOW_RING_PX)}
    labels, stats = cv2.connectedComponentsWithStats((~erase).astype(np.uint8), connectivity=4)[1:3]
    erase = erase | (stats[:, cv2.CC_STAT_AREA] <= _SHADOW_HOLE_PX)[np.asarray(labels, np.int32)]
    near = cv2.dilate(erase.astype(np.uint8), grown[_SHADOW_RING_PX]) > 0
    ring = near & ~erase & ~outside
    if not ring.any():
        return np.zeros(erase.shape, bool)
    paper = np.median(roi_bgr[ring], axis=0)
    drawn = (np.abs(roi_bgr.astype(np.int16) - paper).max(axis=2) > _SHADOW_MAX_OFF) & ~erase
    painted = erase & ~(cv2.dilate((drawn | outside).astype(np.uint8), grown[_SHADOW_ART_GAP_PX]) > 0)
    roi_bgr[painted] = paper
    return painted


def _halo_reach(away: np.ndarray, off_ground: np.ndarray, gap: float) -> int:
    """How far out from the letters the glow goes: the first ring whose median `off_ground` is within `gap` of
    the ground, and a little more, since the fill still copies the last faint tone. Within the caps."""
    for reach in range(_DARK_HALO_MIN_REACH_PX, _DARK_HALO_MAX_REACH_PX + 1):
        band = (away > reach - 1) & (away <= reach)
        if band.any() and float(np.median(off_ground[band])) <= gap:
            break
    return min(reach + _DARK_HALO_MARGIN_PX, _DARK_HALO_MAX_REACH_PX)


def dark_halo_beyond(roi_bgr: np.ndarray, letters: np.ndarray) -> np.ndarray:
    """The pixels round the `letters` mask (the model's own, not grown) out to where a dark glow has faded back
    to the ground. The mask's growth stops inside such a glow, and the fill then copies what is left of it as a
    blurred ghost of the lettering. The reach is measured per sign, brightness band by band, up to a cap."""
    import cv2
    none = np.zeros(letters.shape, bool)
    value = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)[:, :, 2].astype(np.float32)
    away = cv2.distanceTransform((~letters).astype(np.uint8), cv2.DIST_L2, 5)
    ground = (away > _DARK_HALO_GROUND_PX) & (away <= 2 * _DARK_HALO_GROUND_PX)
    if int(ground.sum()) < _GLOW_MIN_GROUND_PX or not letters.any():
        return none
    reach = _halo_reach(away, float(np.median(value[ground])) - value, _DARK_HALO_FADED_GAP)
    return (away <= reach) & ~letters


def _tinted_band(hsv: np.ndarray, away: np.ndarray, letters: np.ndarray) -> np.ndarray:
    """A pale glow of one clear hue round light lettering on art that is not flat (lavender round white letters
    over pink speckle): the pixels within reach of the letters that keep the hue of the ring beside them. Hue
    alone tells the band from the art here, so nothing unless the ring is tinted, bright and of one hue, and
    never a pixel next to dark art (hair shares the band's blue at its rim)."""
    import cv2
    none = np.zeros(letters.shape, bool)
    ring = (away > 0) & (away <= _TINT_RING_PX)
    if int(ring.sum()) < _GLOW_MIN_GROUND_PX:
        return none
    hue = hsv[:, :, 0] * 2.0
    sat, value = hsv[:, :, 1], hsv[:, :, 2]
    angle = np.deg2rad(hue[ring])
    spread = 1.0 - float(np.hypot(np.sin(angle).mean(), np.cos(angle).mean()))
    ring_sat = float(np.median(sat[ring]))
    if spread > _TINT_MAX_HUE_SPREAD or ring_sat < _TINT_MIN_SAT or float(np.median(value[ring])) < _PALE_GROUND_MIN_VALUE:
        return none
    if float(np.median(value[letters])) < float(np.median(value[ring])):
        return none     # a glow is round light lettering; dark letters on a tinted ground are that ground
    mean_hue = float(np.rad2deg(np.arctan2(np.sin(angle).mean(), np.cos(angle).mean())) % 360)
    off_hue = np.abs((hue - mean_hue + 180) % 360 - 180)
    band = (off_hue < _TINT_HUE_TOLERANCE) & (sat >= _TINT_SAT_SHARE * ring_sat) & (value >= _TINT_MIN_VALUE) \
        & (away <= _TINT_REACH_PX) & ~letters
    near_dark = cv2.dilate((value < _TINT_DARK_BELOW).astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    # The band fades out; what is left of its rim would be what the art model continues into the gap.
    band = cv2.dilate(band.astype(np.uint8), np.ones((2 * _TINT_GROW_PX + 1,) * 2, np.uint8)) > 0
    return band & ~near_dark & (away <= _TINT_REACH_PX + _TINT_GROW_PX)


def pale_halo_beyond(roi_bgr: np.ndarray, letters: np.ndarray) -> np.ndarray:
    """Like `dark_halo_beyond` for a faint tinted glow on flat pale ground (a blue-grey sentence in a white
    balloon): the ring beside the letters is more saturated or darker than the ground, though nowhere near a
    dark edge. Nothing on ground that is not flat, where art could pass for the glow."""
    import cv2
    none = np.zeros(letters.shape, bool)
    hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
    away = cv2.distanceTransform((~letters).astype(np.uint8), cv2.DIST_L2, 5)
    ground = (away > _DARK_HALO_GROUND_PX) & (away <= 2 * _DARK_HALO_GROUND_PX)
    if int(ground.sum()) < _GLOW_MIN_GROUND_PX or not letters.any():
        return none
    sat, value = hsv[:, :, 1], hsv[:, :, 2]
    sat_g, value_g = float(np.median(sat[ground])), float(np.median(value[ground]))
    if value_g < _PALE_GROUND_MIN_VALUE or max(float(sat[ground].std()), float(value[ground].std())) > _FLAT_GROUND_SPREAD:
        return _tinted_band(hsv, away, letters)
    off = np.maximum(value_g - value, sat - sat_g)
    ring = (away > 0) & (away <= _PALE_RING_PX)
    if not ring.any() or float(np.median(off[ring])) < _PALE_GLOW_GAP:
        return none
    reach = _halo_reach(away, off, _DARK_HALO_FADED_GAP)
    return (away <= reach) & ~letters


# A trailing dot (the end of "...") is a small, squarish mark of the lettering's own colour in line with the
# text, within this many px of the box or of the dot before it; a mark taller than this share of the box is art.
DOT_GAP_PX = 16
DOT_MAX_HEIGHT_SHARE = 0.25
DOT_MAX_COUNT = 3
DOT_MIN_AREA_PX = 6
DOT_VALUE_SPREAD = 35   # a dot is about as bright as the strokes (HSV value, 0..255)


def trailing_dots(page_bgr: np.ndarray, box: dict, letters: np.ndarray) -> list:
    """[(x0, y0, x1, y1), ...] in page pixels: the dots of an ellipsis that lie just past the right edge of
    a tight `box`, in the grey of its lettering (the page pixels of the mask `letters`), so the erase
    takes them with the text. Nothing for a mark that touches the edge of what is looked at, which is art
    running on."""
    import cv2
    height, width = page_bgr.shape[:2]
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    x1, y1 = min(width, int(box["x"] + box["w"])), min(height, int(box["y"] + box["h"]))
    reach = min(width, x1 + DOT_MAX_COUNT * 2 * DOT_GAP_PX)
    own = letters[y0:y1, x0:x1]
    if x1 - x0 < 8 or y1 - y0 < 8 or reach <= x1 or int(own.sum()) < scanlate_tuning.HALO_GLOW_MIN_INK_PX:
        return []
    hsv = cv2.cvtColor(page_bgr[y0:y1, x0:reach], cv2.COLOR_BGR2HSV)
    ink_value = float(np.median(hsv[:, :x1 - x0, 2][own]))
    ink = (hsv[:, :, 1] < scanlate_tuning.HALO_GLOW_INK_MAX_SAT) & (np.abs(hsv[:, :, 2].astype(np.int16) - ink_value) <= DOT_VALUE_SPREAD)
    edge = x1 - x0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    limit = DOT_MAX_HEIGHT_SHARE * (y1 - y0)
    found = []
    candidates = sorted((i for i in range(1, count) if stats[i, cv2.CC_STAT_LEFT] >= edge),
                        key=lambda i: stats[i, cv2.CC_STAT_LEFT])
    for i in candidates:
        left, top, w, h, area = (int(v) for v in stats[i])
        if area < DOT_MIN_AREA_PX or max(w, h) > limit or left - edge > DOT_GAP_PX or top <= 0 or top + h >= y1 - y0:
            break
        if left + w >= reach - x0:
            break
        found.append((x0 + left - 2, y0 + top - 2, x0 + left + w + 2, y0 + top + h + 2))
        edge = left + w
        if len(found) == DOT_MAX_COUNT:
            break
    return found


# A mark in the lettering mask that runs on outside the box and is of another colour than the lettering
# (a tongue under a sign) is drawing, not a letter: it keeps this much of its size outside the box, and
# differs from the lettering's colour by more than this (distance in RGB).
OTHER_MARK_OUTSIDE_SHARE = 0.25
OTHER_MARK_COLOUR_GAP = 90


def drawn_marks(page_bgr: np.ndarray, letters: np.ndarray, box: dict) -> np.ndarray:
    """A bool mask, the shape of `letters`, of the marks in `letters` that touch `box` and are drawing
    rather than lettering: they run on outside the box and are of another colour than the lettering inside
    it. Letters that touch a balloon's edge are the lettering's own colour, so they stay."""
    import cv2
    height, width = letters.shape[:2]
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    x1, y1 = min(width, int(box["x"] + box["w"])), min(height, int(box["y"] + box["h"]))
    marks = np.zeros_like(letters, bool)
    inside = np.zeros_like(letters, bool)
    inside[y0:y1, x0:x1] = True
    if not (letters & inside).any():
        return marks
    count, labels, stats, _ = cv2.connectedComponentsWithStats(letters.astype(np.uint8), connectivity=8)
    touching = np.unique(labels[inside & letters])
    reference = np.median(page_bgr[letters & inside].astype(np.float32), axis=0)
    for i in touching:
        if i == 0:
            continue
        piece = labels == i
        outside = int((piece & ~inside).sum())
        if outside < OTHER_MARK_OUTSIDE_SHARE * int(piece.sum()):
            continue
        colour = np.median(page_bgr[piece].astype(np.float32), axis=0)
        if float(np.linalg.norm(colour - reference)) > OTHER_MARK_COLOUR_GAP:
            marks |= piece
    return marks
