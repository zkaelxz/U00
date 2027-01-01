"""Balloon shapes: sorting text regions into kinds, and the masks of a balloon's inside, outside and erase area."""

import numpy as np

from scanlate import scanlate_tuning
from scanlate.scanlate_page_decode import page_bgr, page_gray


# ---------------------------------------------------------------------------
# Text region classification: bubbles vs signs vs SFX
# ---------------------------------------------------------------------------

TEXT_REGION_KINDS = {
    "bubble": "Dialogue inside a speech balloon",
    "narration": "Narration or caption box (usually rectangular)",
    "sign": "Text that's part of the artwork -- signs, banners, letters, screens",
    "sfx": "Sound effect lettering",
    "thought": "Thought bubble (cloud-shaped or dashed outline)",
}


# The ML detector's classes for a balloon and the lettering inside one; "text_free" is lettering
# outside any balloon, which the pixel rules below still sort into captions, signs and effects.
DETECTOR_BALLOON_LABELS = ("bubble", "text_bubble")
_LOOSE_TEXT_LABEL = "text_free"


def detector_calls_balloon(box: dict) -> bool:
    """True when the ML detector named the box a balloon with some certainty. A merged region takes
    the "bubble" label whenever one of its boxes had it, so lettering the model itself called
    text_free (outside any balloon) in a balloon-shaped box (a ribbon, a frame) does not count. An
    unsure box (a stamp under a balloon, a small effect) keeps the pixel rules' kind."""
    if (box.get("label") not in DETECTOR_BALLOON_LABELS
            or (box.get("confidence") or 0.0) < scanlate_tuning.GUESS_MAX_CONFIDENCE):
        return False
    labels = box.get("member_labels") or (box["label"],)
    return not (_LOOSE_TEXT_LABEL in labels and "text_bubble" not in labels)


def ink_floor(roi) -> float:
    """The darkest 1% of a box's pixels: near black for printed lettering however sparse, mid grey
    for a site's semi-transparent watermark."""
    return round(float(np.percentile(roi, 1)), 1)


def classify_text_regions(image_path: str, boxes, image=None):
    """
    Sorts detected text regions into bubbles, narration boxes, signs and sound effects, each with
    the kind_rule that decided it (see decide_kind() for the order the rules are tried in).

    Why it matters: these want different treatment. Bubbles get clean inpaint-and-replace. Signs
    are part of the art and are usually better served by a small overlay or a margin note than by
    painting over the artwork. SFX often shouldn't be touched at all, since the lettering IS the
    art. `image`: the page already decoded as BGR (see page_bgr()).
    """
    import cv2

    img = page_bgr(image_path, image)
    if img is None:
        return [dict(b, kind="bubble", kind_confidence=0.0) for b in boxes]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return [_classified(gray, b) for b in boxes]


def _classified(gray, b: dict) -> dict:
    h, w = gray.shape[:2]
    x, y = max(0, b["x"]), max(0, b["y"])
    bw, bh = min(b["w"], w - x), min(b["h"], h - y)
    if bw <= 0 or bh <= 0:
        return dict(b, kind="bubble", kind_confidence=0.0)
    roi = gray[y:y + bh, x:x + bw]
    light_share = float((roi > scanlate_tuning.CLASSIFY_LIGHT_LEVEL).mean())
    # Logged for gate runs: a site's watermark is grey lettering, where a balloon's ink stands out.
    b = dict(b, ink_contrast=round(float(np.percentile(roi, 95) - np.percentile(roi, 5)), 1),
             ink_floor=ink_floor(roi), light_share=round(light_share, 3))
    kind, conf, rule = decide_kind(b, gray, roi, (x, y, bw, bh), light_share)
    out = dict(b, kind=kind, kind_confidence=conf, kind_rule=rule)
    if rule == "unsure_no_balloon":
        out["skip"] = True
    return out


LIGHT_KIND_CONFIDENCE = 0.75
_FALLBACK_KIND_CONFIDENCE = 0.35
# Of a sentence first taken for a sound effect; no other rule gives a sign this one, so it names the rule.
# Under ART_SIGN_MAX_CONFIDENCE, so lettering too tangled in the drawing to be erased is still left as drawn.
SENTENCE_SIGN_CONFIDENCE = 0.45
# kind_confidence of a balloon by the shape that showed it. No other shape may share the guessed outline's:
# saved boxes keep only this number, and the lettering tells a guess by it.
_SHAPE_CONFIDENCE = {"outlined_interior": scanlate_tuning.GUESSED_OUTLINE_CONFIDENCE, "flat_dark": 0.58,
                     "outlined_dark": 0.55, "burst": 0.5}


def decide_kind(b: dict, gray, roi, box: tuple, light_share: float) -> tuple:
    """(kind, kind_confidence, kind_rule) for one box, by the first of these that holds:
    1. detector: the ML detector named it a balloon with some certainty (detector_calls_balloon());
       its pixels can't tell a burst, spiky or dark balloon from art, and text inside a balloon is
       never a caption.
    2. too_large: over 30% of the page is no balloon.
    3. light: a light ground, a balloon or floating text, both translated; narration when wide and at
       the page's edge. An unsure ML box also needs a balloon shape here (an object in the art is
       light too).
    4. a balloon shape found in the pixels (balloon_shape()): outlined_interior, flat_dark,
       outlined_dark, burst.
    5. dark_busy (sfx) or blends (sign): lettering on the art.
    6. unsure_no_balloon: an ML box under GUESS_MAX_CONFIDENCE with none of the above, such as an
       English tag on an object read as kana: a sign, left as drawn.
    7. fallback: a bubble."""
    x, y, bw, bh = box
    h, w = gray.shape[:2]
    if detector_calls_balloon(b):
        return "bubble", scanlate_tuning.CLASSIFY_DETECTOR_KIND_CONFIDENCE, "detector"
    if (bw * bh) / (h * w) > 0.30:
        return "sign", 0.4, "too_large"
    unsure = b.get("confidence") is not None and b["confidence"] < scanlate_tuning.GUESS_MAX_CONFIDENCE
    light = light_share >= scanlate_tuning.CLASSIFY_MIN_LIGHT_SHARE
    shape = None if light and not unsure else balloon_shape(gray, roi, x, y, bw, bh)
    if light:
        if unsure and not shape:
            return "sign", 0.35, "unsure_no_balloon"
        edge_aligned = x < w * 0.05 or (x + bw) > w * 0.95
        return ("narration" if bw / max(bh, 1) > 3.0 and edge_aligned else "bubble"), LIGHT_KIND_CONFIDENCE, "light"
    if shape:
        return "bubble", _SHAPE_CONFIDENCE[shape], shape
    mean_val = float(roi.mean())
    if mean_val < 140 and 1.0 - min(float(roi.std()) / 80.0, 1.0) < 0.4:
        return "sfx", 0.5, "dark_busy"
    pad = 6
    outer = gray[max(0, y - pad):min(h, y + bh + pad), max(0, x - pad):min(w, x + bw + pad)]
    if abs(mean_val - (float(outer.mean()) if outer.size else mean_val)) < 12:
        return "sign", scanlate_tuning.ON_ART_SIGN_CONFIDENCE, "blends"
    if unsure:
        return "sign", 0.35, "unsure_no_balloon"
    return "bubble", _FALLBACK_KIND_CONFIDENCE, "fallback"


def balloon_shape(gray, roi, x: int, y: int, w: int, h: int):
    """The kind of outlined balloon the box (x, y, w, h) of `gray` holds, or None: shaded grey
    inside (outlined_interior), flat dark, dark with a light outline (outlined_dark), or a burst
    whose points leave art in the box's corners. Light pixels alone don't count: a pale object in
    the art has them too."""
    if roi.size == 0:
        return None
    if _holds_balloon_interior(roi):
        return "outlined_interior"
    if is_flat_dark_balloon(roi):
        return "flat_dark"
    if dark_balloon_inside(gray, x, y, w, h) is not None:
        return "outlined_dark"
    if _holds_burst_interior(roi):
        return "burst"
    return None


def paper_balloon_in(box) -> bool:
    """True when the gray `box` holds a light balloon with lettering in it. On a black panel framed by
    the page's gutter the panel passes for a dark balloon and the light balloon for its lettering, and
    the erase painted the whole balloon black. A dark balloon must not match: its light rim and the
    page round it leave the middle dark, and a heavy light glyph has only a few holes."""
    import cv2

    t = scanlate_tuning
    if box.size == 0:
        return False
    n, labels, stats, _ = cv2.connectedComponentsWithStats((box > t.CLASSIFY_LIGHT_LEVEL).astype(np.uint8),
                                                           connectivity=8)
    if n < 2:
        return False
    paper = (labels == 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax())).astype(np.uint8)
    h, w = paper.shape
    if paper[h // 4:h - h // 4, w // 4:w - w // 4].mean() < t.PAPER_BALLOON_MIN_CENTRE:
        return False
    contours, _ = cv2.findContours(paper, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = cv2.drawContours(np.zeros_like(paper), contours, -1, 1, thickness=-1)
    if paper.sum() < t.PAPER_BALLOON_MIN_SOLID * filled.sum():
        return False
    marks = cv2.connectedComponentsWithStats(filled & (1 - paper), connectivity=8)[2][1:, cv2.CC_STAT_AREA]
    return int((marks >= t.PAPER_BALLOON_MARK_PX).sum()) >= t.PAPER_BALLOON_MIN_MARKS


def dark_balloon_inside(gray, x: int, y: int, w: int, h: int, tinted: bool = False):
    """(mask, x0, y0) of the dark inside of the balloon that holds the box (x, y, w, h) of `gray`,
    the mask in the coordinates of the area starting at (x0, y0); None when the box lies in no such
    balloon. The balloon is dark and closed, with a light outline. The inside is the dark region round the lettering; it must not reach the edge of the
    area looked at, must cover nearly all of the box (a box may stick out a few pixels past a
    balloon's own outline), and must be ringed by light pixels, which is what tells it from a
    dark patch of art. A light outline that runs into the page's paper does not matter: only the
    inside is traced. `tinted` also takes a see-through balloon of one grey or brown tone, which only
    the ML detector's word tells from outlined lettering on a flat wall."""
    import cv2

    t = scanlate_tuning
    ph, pw = gray.shape[:2]
    x0, y0 = max(0, x - int(w * t.CLASSIFY_OUTLINE_SEARCH_PAD)), max(0, y - int(h * t.CLASSIFY_OUTLINE_SEARCH_PAD))
    x1 = min(pw, x + w + int(w * t.CLASSIFY_OUTLINE_SEARCH_PAD))
    y1 = min(ph, y + h + int(h * t.CLASSIFY_OUTLINE_SEARCH_PAD))
    roi = gray[y0:y1, x0:x1]
    if roi.size == 0 or paper_balloon_in(gray[max(0, y):y + h, max(0, x):x + w]):
        return None
    # A thin outline has small gaps where the dark inside would run out into a dark page, so the
    # light pixels are grown to seal them before the inside is traced, and the inside grown back.
    seal = int(t.CLASSIFY_OUTLINE_SEAL_PX)
    seal_kernel = np.ones((2 * seal + 1, 2 * seal + 1), np.uint8)
    light = (roi > t.CLASSIFY_LIGHT_LEVEL).astype(np.uint8)
    dark = (cv2.dilate(light, seal_kernel) == 0).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=4)
    bx0, by0 = max(0, x - x0), max(0, y - y0)
    bx1, by1 = min(roi.shape[1], bx0 + w), min(roi.shape[0], by0 + h)
    in_box = labels[by0:by1, bx0:bx1]
    if in_box.size == 0 or not (in_box > 0).any():
        return None
    label = int(np.bincount(in_box[in_box > 0]).argmax())
    cx, cy, cw, ch = stats[label, :4]
    cx, cy, cw, ch = cx - seal, cy - seal, cw + 2 * seal, ch + 2 * seal
    # A side of the search area that is the page's own border is no sign of dark art running on: a
    # balloon cut off by the page's edge reaches it too.
    if ((cx <= 0 and x0 > 0) or (cy <= 0 and y0 > 0)
            or (cx + cw >= roi.shape[1] and x1 < pw) or (cy + ch >= roi.shape[0] and y1 < ph)):
        return None
    body = (labels == label).astype(np.uint8)
    _close_along_page_edge(body, light, t.CUT_LETTERING_MAX_STROKE * min(w, h), (y0 == 0, y1 == ph, x0 == 0, x1 == pw))
    contours, _ = cv2.findContours(body, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(dark)
    cv2.drawContours(filled, contours, -1, 1, thickness=-1)
    hull = cv2.contourArea(cv2.convexHull(max(contours, key=cv2.contourArea)))
    if hull <= 0 or filled.sum() / hull < t.DARK_BALLOON_SOLIDITY:
        return None
    # Off-white paper below CLASSIFY_LIGHT_LEVEL (a halftone balloon with a spiky outline) traces as a
    # "dark" inside; a dark balloon's inside, lettering included, is dark.
    if float(np.median(roi[filled > 0])) > (t.TINTED_BALLOON_MAX_TONE if tinted else t.CLASSIFY_DARK_GRAY):
        return None
    filled = cv2.dilate(filled, seal_kernel)
    # The inside's bounding box, not its pixels: an oval balloon's corners are outside it however
    # well the box fits.
    overlap = (max(0, min(cx + cw, bx1) - max(cx, bx0)) * max(0, min(cy + ch, by1) - max(cy, by0)))
    paper = (filled > 0) & (roi <= t.CLASSIFY_LIGHT_LEVEL)
    tinted = tinted and one_tone(roi[paper])
    cover = t.TINTED_BALLOON_BOX_COVER if tinted else t.CLASSIFY_OUTLINE_BOX_COVER
    if overlap < cover * (bx1 - bx0) * (by1 - by0):
        return None
    ring = (cv2.dilate(filled, np.ones((5, 5), np.uint8)) > 0) & (filled == 0)
    if not ring.any() or float((roi[ring] > t.CLASSIFY_LIGHT_LEVEL).mean()) < t.CLASSIFY_OUTLINE_RING_LIGHT:
        return None
    if not tinted and not _near_black_or_smooth_gradient(roi, paper):
        return None
    return filled, x0, y0


def _close_along_page_edge(body, light, thickest: float, cut: tuple) -> None:
    """Joins a balloon's inside `body` (0/1, in place) across the lettering that the page's own edge cuts, which
    would count as outside the balloon: it is open to that edge. `cut`: whether the top, bottom, left and right side
    are the page's edge. `light`: the light marks; one with strokes over `thickest` px is art, and stays outside."""
    import cv2

    if not any(cut):
        return
    count, labels = cv2.connectedComponents(light, connectivity=8)
    thickness = np.zeros(count)
    # Bordered: at the edge a mark is cut, not thicker.
    bordered = cv2.copyMakeBorder(light, 1, 1, 1, 1, cv2.BORDER_CONSTANT)
    inner = cv2.distanceTransform(bordered, cv2.DIST_L2, 5)[1:-1, 1:-1]
    np.maximum.at(thickness, labels.ravel(), 2 * inner.ravel())
    sides = (np.s_[0, :], np.s_[-1, :], np.s_[:, 0], np.s_[:, -1])
    for side in (s for s, on_edge in zip(sides, cut) if on_edge):
        edge, marks = body[side], labels[side]
        at = np.flatnonzero(edge)
        for start, end in zip(at[:-1], at[1:]):
            if thickness[marks[start:end]].max() <= thickest:
                edge[start:end] = 1


def one_tone(body) -> bool:
    """Whether the pixels `body` of a balloon's inside, dark lettering among them, are mostly one flat tone."""
    t = scanlate_tuning
    off = np.abs(body.astype(np.int16) - float(np.median(body)))
    return float((off <= t.TINTED_BALLOON_SPREAD).mean()) >= t.TINTED_BALLOON_MIN_SHARE


def with_kind_rule(b: dict) -> dict:
    """`b` with the rule that set its kind. The library keeps only the kind and its confidence, which names the
    rules that the erase and the lettering ask for."""
    kind, confidence = b.get("kind") or "bubble", b.get("kind_confidence") or 0.0
    if b.get("kind_rule") or kind not in ("bubble", "narration", "sign"):
        return b
    rules = ({SENTENCE_SIGN_CONFIDENCE: "wordy_sfx"} if kind == "sign" else
             {scanlate_tuning.CLASSIFY_DETECTOR_KIND_CONFIDENCE: "detector", LIGHT_KIND_CONFIDENCE: "light",
              _FALLBACK_KIND_CONFIDENCE: "fallback"})
    rule = rules.get(confidence)
    return dict(b, kind_rule=rule) if rule else b


def _near_black_or_smooth_gradient(roi, inside) -> bool:
    """True when the balloon's inside (the mask `inside` of `roi`, lettering left out) is near black,
    or fades smoothly from near black: its darkest rows are near black and each row is even across
    its width. Outlined lettering on flat grey has no near-black end, and an uneven patch of art
    is uneven along its rows."""
    t = scanlate_tuning
    rows = [roi[r][inside[r]] for r in range(roi.shape[0]) if inside[r].sum() >= 8]
    if not rows:
        return False
    tones = np.array([np.median(r) for r in rows])
    if float(np.percentile(tones, 10)) > t.CLASSIFY_OUTLINE_MAX_TONE:
        return False
    if float(np.median(tones)) <= t.CLASSIFY_OUTLINE_MAX_TONE:
        return True
    spread = float(np.median([np.median(np.abs(r - np.median(r))) for r in rows]))
    return spread <= t.CLASSIFY_OUTLINE_GRADIENT_ROW_SPREAD



def is_flat_dark_balloon(roi) -> bool:
    """True for a flat dark body with a minority of light lettering. Its light share is below
    CLASSIFY_MIN_LIGHT_SHARE, so it was taken for lettering on art (a sound effect or sign)."""
    t = scanlate_tuning
    dark = roi[roi < t.CLASSIFY_DARK_GRAY]
    if dark.size < t.CLASSIFY_DARK_BALLOON_MIN_SHARE * roi.size:
        return False
    low, high = t.CLASSIFY_DARK_BALLOON_LIGHT_SHARE
    light = float((roi > t.CLASSIFY_LIGHT_LEVEL).mean())
    return (low <= light <= high and float(dark.std()) < t.CLASSIFY_DARK_BALLOON_MAX_SPREAD
            and float(np.median(dark)) >= t.CLASSIFY_DARK_BALLOON_MIN_TONE)


def _holds_balloon_interior(roi) -> bool:
    """True when an outlined balloon interior fills most of `roi` (gray)."""
    found = _balloon_interior(roi)
    return found is not None and float(found[0].mean()) >= scanlate_tuning.CLASSIFY_BALLOON_FILL


def _holds_burst_interior(roi) -> bool:
    """True when a light balloon interior ringed by a dark outline fills at least
    CLASSIFY_BURST_MIN_FILL of `roi` (gray): a burst or spiky balloon's points leave art in the
    corners of its box, so it fills too little of it for _holds_balloon_interior()."""
    found = _balloon_interior(roi)
    if found is None:
        return False
    filled = found[0]
    return (float(filled.mean()) >= scanlate_tuning.CLASSIFY_BURST_MIN_FILL
            and float(np.median(roi[filled > 0])) > scanlate_tuning.CLASSIFY_LIGHT_LEVEL
            and _ringed_by_dark(roi, filled))


def _balloon_interior(roi):
    """(filled interior, light-outside mask) of the balloon under the centre
    of `roi` (gray), or None. The interior is the light region, labelled with
    its outline intact, whose outline (holes filled) encloses the centre;
    the centre usually falls on a letter, so the region itself rarely covers
    it. When the box is wider than the balloon, the paper around it is a
    ring that also "encloses" the centre, so a region touching the box edge
    loses to a nested one that doesn't, if that one is big enough to be the
    balloon. The outside mask is the light paper that touches the box
    edge and isn't the interior.

    A balloon shaded to grey (a gradient inside) has no pixel as light as
    CV_LIGHT_FLOOR, so when that finds nothing the search repeats at the grey
    level, accepting only a region ringed by dark pixels (its outline, or dark
    art against it)."""
    import cv2

    otsu_val, _ = cv2.threshold(roi, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    found = _interior_above(roi, max(otsu_val, scanlate_tuning.CV_LIGHT_FLOOR))
    if found is not None:
        return found
    found = _interior_above(roi, scanlate_tuning.CV_GREY_PAPER_FLOOR)
    if found is not None and _ringed_by_dark(roi, found[0]):
        return found
    return None


def _ringed_by_dark(roi, filled) -> bool:
    """True when the dark pixels hug `filled` where it is not cut by the box edge:
    an outline, as opposed to a mid-grey patch of art fading into its surroundings."""
    import cv2

    rim = cv2.dilate(filled, np.ones((2 * 3 + 1, 2 * 3 + 1), np.uint8)) & (1 - filled)
    rim[0, :] = rim[-1, :] = 0
    rim[:, 0] = rim[:, -1] = 0
    if not rim.any():
        return False
    return float((roi[rim > 0] < scanlate_tuning.CV_GREY_RIM_LEVEL).mean()) >= scanlate_tuning.CV_GREY_RIM_DARK_SHARE


def _interior_above(roi, level):
    """_balloon_interior()'s search with the light paper being gray >= `level`."""
    import cv2

    _, light = cv2.threshold(roi, level - 1, 255, cv2.THRESH_BINARY)
    seal = int(scanlate_tuning.CV_SEAL_PX)
    kernel = np.ones((2 * seal + 1, 2 * seal + 1), np.uint8)
    if seal > 0:
        light = cv2.erode(light, kernel)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=4)
    rh, rw = labels.shape
    cy, cx = rh // 2, rw // 2

    def touches_edge(i):
        x, y, w, h = stats[i, :4]
        return x == 0 or y == 0 or x + w == rw or y + h == rh

    chosen = None
    for i in sorted(range(1, n), key=lambda k: -stats[k, cv2.CC_STAT_AREA]):
        x, y, w, h = stats[i, :4]
        # Only a region whose bounding box holds the centre can enclose it;
        # checking that first keeps tone and art (thousands of tiny regions) cheap.
        if not (x <= cx < x + w and y <= cy < y + h):
            continue
        if chosen is not None and stats[i, cv2.CC_STAT_AREA] < 0.3 * rh * rw:
            break
        region = (labels[y:y + h, x:x + w] == i).astype(np.uint8)
        contours, _ = cv2.findContours(region, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        candidate = np.zeros_like(region)
        cv2.drawContours(candidate, contours, -1, 1, thickness=-1)
        if not candidate[cy - y, cx - x]:
            continue
        filled = np.zeros((rh, rw), np.uint8)
        filled[y:y + h, x:x + w] = candidate
        if chosen is not None:
            chosen = (filled, i)
            break
        chosen = (filled, i)
        if not touches_edge(i):
            break
    if chosen is None:
        return None
    filled, label = chosen
    on_edge = set(np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])))
    outside = np.isin(labels, [k for k in on_edge if k not in (0, label)]).astype(np.uint8)
    if seal > 0:
        filled = cv2.dilate(filled, kernel)
        outside = cv2.dilate(outside, kernel)
    return np.asarray(filled, np.uint8), np.asarray(outside, np.uint8)


def _with_page_cut_lettering(filled, outside, area, page_shape):
    """(filled, outside) of _balloon_interior() for a balloon the page's edge cuts. The balloon
    runs on past that edge, so paper meeting the box's edge only there, between the places
    where the balloon itself meets it, is its own, not outside it: the gaps in a line of
    lettering the page cuts off, which as outside paper kept that line from being erased.
    Paper reaching the page's edge beside the balloon stays out."""
    import cv2

    x0, y0, x1, y1 = area
    ph, pw = page_shape[:2]
    on_page_edge = (y0 == 0, y1 == ph, x0 == 0, x1 == pw)
    if not any(on_page_edge):
        return filled, outside

    def sides(a):
        return a[0], a[-1], a[:, 0], a[:, -1]

    spans = []
    for line in sides(filled):
        cut = np.flatnonzero(line)
        spans.append((cut[0], cut[-1]) if cut.size else (1, 0))

    def held(labels: np.ndarray) -> np.ndarray:
        out = np.zeros(labels.max() + 1, bool)
        for side, page_edge, (lo, hi) in zip(sides(labels), on_page_edge, spans):
            if page_edge:
                beside = np.ones(side.size, bool)
                beside[lo + 1:hi] = False
                out[np.unique(side[beside])] = True
            else:
                out[np.unique(side)] = True
        return out

    paper = np.asarray(cv2.connectedComponents(np.asarray(outside, np.uint8), connectivity=8)[1], np.int32)
    page_cut = (paper > 0) & ~held(paper)[paper]
    return ((filled > 0) | page_cut).astype(np.uint8), ((np.asarray(outside) > 0) & ~page_cut).astype(np.uint8)


def _roi(gray, box):
    ph, pw = gray.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    x1, y1 = min(pw, box["x"] + box["w"]), min(ph, box["y"] + box["h"])
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _to_box_mask(box, area, part):
    x0, y0, x1, y1 = area
    mask = np.zeros((box["h"], box["w"]), dtype=bool)
    mask[y0 - box["y"]:y1 - box["y"], x0 - box["x"]:x1 - box["x"]] = part.astype(bool)
    return mask


def bubble_shape_mask(image_path: str, box: dict, margin: int = 4, image=None):
    """The bubble's real (often oval/irregular) interior inside `box`, as
    a boolean (h, w) array for render_text_in_box(mask=...) -- found the way
    detect_bubbles_cv() finds bubbles (see _balloon_interior()), then eroded
    by `margin` px so text keeps off the outline. None when there's no
    usable light region there (the box sits on artwork, or the region covers
    under 30% of the box) -- callers then keep the plain rectangle layout.
    `image`: the page already decoded, gray or BGR (see page_gray())."""
    import cv2

    gray = page_gray(image_path, image)
    if gray is None or box["w"] <= 2 * margin or box["h"] <= 2 * margin:
        return None
    area = _roi(gray, box)
    if area is None:
        return None
    x0, y0, x1, y1 = area
    found = _balloon_interior(gray[y0:y1, x0:x1])
    if found is None:
        return None
    filled = found[0]
    if margin > 0:
        filled = cv2.erode(filled, np.ones((2 * margin + 1, 2 * margin + 1), np.uint8))
    mask = _to_box_mask(box, area, filled)
    if mask.sum() < 0.3 * box["w"] * box["h"]:
        return None
    return mask


def balloon_outside_mask(image_path: str, box: dict, image=None):
    """Boolean (h, w) array of `box`: True on the light paper that reaches the box's edge
    outside the balloon under its centre (see _balloon_interior()). None when no balloon
    is found there."""
    gray = page_gray(image_path, image)
    if gray is None:
        return None
    area = _roi(gray, box)
    if area is None:
        return None
    x0, y0, x1, y1 = area
    found = _balloon_interior(gray[y0:y1, x0:x1])
    if found is None:
        return None
    return _to_box_mask(box, area, found[1])


def _spikes_only(ink, interior):
    """None unless the ink outside `interior` is a burst: at least BALLOON_SPIKE_MIN_STROKES separate
    marks, mostly elongated strokes pointing away from the centre (spikes), and none of the others
    big enough to be lettering. Otherwise the mask of those other, small marks (punctuation, specks),
    which an erase limited to `interior` still has to take."""
    import cv2

    t = scanlate_tuning
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    ys, xs = np.nonzero(interior)
    cx, cy = xs.mean(), ys.mean()
    strokes = radial = 0
    others = np.zeros(ink.shape, np.uint8)
    # Each mark is read whole, from its own box: a letter cut at the interior's rim would leave a
    # sliver that passes for a stroke, and scanning the whole box per mark takes seconds on screentone.
    for i in np.unique(labels[ink & (interior == 0)]):
        x, y, w, h, area = stats[i]
        if area < t.BALLOON_SPIKE_MIN_PX:
            continue
        part = labels[y:y + h, x:x + w] == i
        strokes += 1
        py, px = np.nonzero(part)
        px, py = px + x, py + y
        points = np.stack([px - px.mean(), py - py.mean()])
        values, vectors = np.linalg.eigh(np.cov(points))
        if values[1] >= t.BALLOON_SPIKE_ELONGATION ** 2 * max(values[0], 1e-6):
            outward = np.array([px.mean() - cx, py.mean() - cy])
            norm = np.linalg.norm(outward)
            if norm and abs(float(vectors[:, 1] @ outward)) / norm >= np.cos(np.radians(t.BALLOON_SPIKE_MAX_TILT_DEG)):
                radial += 1
                continue
        if max(w, h) >= t.BALLOON_SPIKE_LETTER_PX:
            return None
        others[y:y + h, x:x + w] |= part.astype(np.uint8)
    if strokes < t.BALLOON_SPIKE_MIN_STROKES or radial < t.BALLOON_SPIKE_RADIAL_SHARE * strokes:
        return None
    return others


def _spike_ring_interior(roi):
    """uint8 mask of the paper a ring of thin spikes (a shout balloon) encloses, or None.
    The paper between spikes joins the page's, so the interior search takes the whole box
    and an erase over it wiped the spikes into a rectangle. Closing the ink fuses the spikes
    into a band; the region that band encloses, holes filled, is the balloon."""
    import cv2

    t = scanlate_tuning
    ink = (roi < t.CV_LIGHT_FLOOR).astype(np.uint8)
    rh, rw = ink.shape
    for gap in t.BALLOON_SPIKE_CLOSE_PX:
        closed = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (gap, gap)))
        n, labels, stats, _ = cv2.connectedComponentsWithStats((1 - closed).astype(np.uint8), connectivity=4)
        on_edge = set(np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])))
        enclosed = [i for i in range(1, n) if i not in on_edge
                    and stats[i, cv2.CC_STAT_AREA] >= t.BALLOON_SPIKE_MIN_AREA * rh * rw]
        if not enclosed:
            continue
        best = max(enclosed, key=lambda i: stats[i, cv2.CC_STAT_AREA])
        contours, _ = cv2.findContours((labels == best).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        interior = np.zeros((rh, rw), np.uint8)
        cv2.drawContours(interior, contours, -1, 1, thickness=-1)
        if not (interior[rh // 2, rw // 2] and interior.mean() < t.BALLOON_FILLS_BOX):
            continue
        # A caption's border, or lettering the closing fused into the spikes, is not a spike: erasing
        # only the region would leave that lettering on the page. Losing the spikes is the lesser harm.
        interior = np.asarray(cv2.erode(interior, np.ones((3, 3), np.uint8)), np.uint8)
        others = _spikes_only(ink > 0, interior)
        if others is not None:
            return interior | np.asarray(cv2.dilate(others, np.ones((3, 3), np.uint8)), np.uint8)
    return None


def _tone_from_edge(roi, filled):
    """uint8 mask of `roi`'s flat grey areas (lighter than an outline, darker than
    paper, at least ERASE_FLAT_TONE_PX across) outside `filled` that connect to
    the box edge."""
    import cv2

    t = scanlate_tuning
    tone = ((roi >= t.CV_GREY_RIM_LEVEL) & (roi < t.CV_LIGHT_FLOOR) & (filled == 0)).astype(np.uint8)
    tone = cv2.morphologyEx(tone, cv2.MORPH_OPEN, np.ones((t.ERASE_FLAT_TONE_PX,) * 2, np.uint8))
    _, labels = cv2.connectedComponents(tone, connectivity=4)
    on_edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    return np.isin(labels, on_edge[on_edge > 0]).astype(np.uint8)


def _lettering_in_paper(joined, filled):
    """`joined` without the marks that are art or a thick outline: lettering joined to the
    outline is ringed by the balloon's paper, while a dark patch outside a burst's dent sits
    against the page's art and has little interior around it. Filling those made a straight
    white edge beside the outline."""
    import cv2

    joined = joined & (filled == 0)
    n, labels = cv2.connectedComponents(joined.astype(np.uint8), connectivity=8)
    keep = np.zeros(joined.shape, bool)
    kernel = np.ones((2 * scanlate_tuning.BALLOON_JOINED_RING_PX + 1,) * 2, np.uint8)
    for i in range(1, n):
        part = (labels == i).astype(np.uint8)
        ring = (cv2.dilate(part, kernel) > 0) & (part == 0)
        if ring.any() and (ring & (filled > 0)).sum() >= scanlate_tuning.BALLOON_JOINED_INSIDE_SHARE * ring.sum():
            keep |= part > 0
    return keep


def _art_from_edge(roi, filled, outside):
    """bool mask of `roi`'s solid areas of ink or tone (at least ERASE_SOLID_ART_PX
    across) outside `filled` that connect to the box edge, with their one-pixel
    rim. The outline and lettering are thinner, so they stay out."""
    import cv2

    t = scanlate_tuning
    ink = ((filled == 0) & (outside == 0) & (roi < t.CV_LIGHT_FLOOR)).astype(np.uint8)
    solid = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((t.ERASE_SOLID_ART_PX,) * 2, np.uint8))
    _, labels = cv2.connectedComponents(solid, connectivity=4)
    on_edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    solid = np.isin(labels, on_edge[on_edge > 0]).astype(np.uint8)
    return (cv2.dilate(solid, np.ones((3, 3), np.uint8)) & ink) > 0


def _without_thick_dark_patches(filled, gray, area):
    """All ones except the parts of the box's dark, unfilled area that are the outside of the
    balloon: a disc wider than a stroke fits in them (BALLOON_STROKE_MAX_PX) and the page just
    beyond the box, next to them, is as dark as they are. Heavy lettering cut by the box edge is
    as thick, but the balloon's paper lies beyond it."""
    import cv2

    x0, y0, x1, y1 = area
    pad = scanlate_tuning.BALLOON_OUTSIDE_LOOK_PX
    wide = gray[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]
    oy, ox = y0 - max(0, y0 - pad), x0 - max(0, x0 - pad)
    inner = np.zeros(wide.shape, bool)
    inner[oy:oy + filled.shape[0], ox:ox + filled.shape[1]] = True
    missing = (filled == 0).astype(np.uint8)
    n, labels = cv2.connectedComponents(missing, connectivity=8)
    depth = cv2.distanceTransform(missing, cv2.DIST_L2, 3)
    keep = np.ones_like(filled)
    for i in range(1, n):
        part = labels == i
        if depth[part].max() < scanlate_tuning.BALLOON_STROKE_MAX_PX:
            continue
        grown = np.zeros(wide.shape, np.uint8)
        grown[oy:oy + filled.shape[0], ox:ox + filled.shape[1]] = part
        beyond = (cv2.dilate(grown, np.ones((2 * pad + 1, 2 * pad + 1), np.uint8)) > 0) & ~inner
        if not beyond.any():
            continue
        if abs(float(np.median(wide[beyond])) - float(np.median(gray[y0:y1, x0:x1][part]))) <= scanlate_tuning.BALLOON_OUTSIDE_LIKE:
            keep[part] = 0
    return keep


def haloed_lettering(roi, near=None):
    """bool mask of lettering in `roi` that a thin white halo rings: the halo and the strokes
    inside it. A balloon drawn as a glow of tone on black has no paper to find, so its lettering
    sits in the halo alone. Thick white (paper, hair) and rings around dark patches wider than a
    stroke are not halos. With `near`, only lettering touching that mask counts: a white-outlined
    dark patch of art elsewhere in the box is as thin as a stroke and ringed just the same."""
    import cv2

    t = scanlate_tuning
    white = (roi >= t.BALLOON_HALO_LEVEL).astype(np.uint8)
    size = 2 * t.BALLOON_HALO_MAX_PX + 1
    thick = cv2.dilate(cv2.morphologyEx(white, cv2.MORPH_OPEN, np.ones((size, size), np.uint8)),
                       np.ones((3, 3), np.uint8))
    ring = cv2.morphologyEx(white & (1 - thick), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    outside = (1 - ring).astype(np.uint8)
    _, labels = cv2.connectedComponents(outside, connectivity=4)
    on_edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    holes = (~np.isin(labels, on_edge)) & (ring == 0)
    depth = cv2.distanceTransform(holes.astype(np.uint8), cv2.DIST_L2, 3)
    n, comp = cv2.connectedComponents(holes.astype(np.uint8), connectivity=4)
    keep = np.zeros(roi.shape, bool)
    for i in range(1, n):
        part = comp == i
        if near is not None and not (part & near).any():
            continue
        if depth[part].max() < t.BALLOON_STROKE_MAX_PX and (roi[part] < t.CV_LIGHT_FLOOR).any():
            keep |= part
    near = cv2.dilate(keep.astype(np.uint8), np.ones((size, size), np.uint8)) > 0
    return keep | (near & (ring > 0))


def _leaked_tone(roi, filled):
    """uint8 mask of flat grey tone that `filled` reached through a gap in the outline: tone is
    darker than the balloon's paper yet lighter than CV_LIGHT_FLOOR, so the search counts it as
    paper, and erasing it painted a white block over the art beside the balloon. Only tone that
    touches the box edge and joins the paper through a neck much narrower than itself counts;
    shading inside a balloon meets the paper along its whole width."""
    import cv2

    t = scanlate_tuning
    paper = float(np.median(roi[filled > 0]))
    tone = ((roi < paper - t.BALLOON_TONE_DROP) & (roi >= paper - 4 * t.BALLOON_TONE_DROP)
            & (filled > 0)).astype(np.uint8)
    tone = cv2.morphologyEx(tone, cv2.MORPH_OPEN, np.ones((t.ERASE_FLAT_TONE_PX,) * 2, np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(tone, connectivity=4)
    rh, rw = tone.shape
    leaked = np.zeros_like(tone)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if not (x == 0 or y == 0 or x + w == rw or y + h == rh) or area < t.BALLOON_TONE_MIN_SHARE * rh * rw:
            continue
        blob = (labels == i).astype(np.uint8)
        rim = cv2.dilate(blob, np.ones((3, 3), np.uint8)) & (1 - blob) & filled
        neck = int((rim.astype(bool) & (roi >= paper - t.BALLOON_TONE_DROP)).sum())
        if neck < t.BALLOON_TONE_NECK * np.sqrt(area):
            leaked |= blob
    return np.asarray(leaked, np.uint8)


def bubble_erase_mask(image_path: str, box: dict, image=None):
    """Where cleanup may erase inside `box`: the balloon's interior plus any
    lettering joined to its outline (a stroke touching the outline bends the
    light region's edge around it, so the interior alone would keep that
    stroke). Those strokes are the marks inside the interior's convex hull
    that sit deeper than the outline is thick, measured from the paper or
    tone outside; art beyond the outline is nearer that than this, or
    outside the hull. None as bubble_shape_mask() returns it."""
    import cv2

    gray = page_gray(image_path, image)
    if gray is None:
        return None
    area = _roi(gray, box)
    if area is None:
        return None
    x0, y0, x1, y1 = area
    roi = gray[y0:y1, x0:x1]
    found = _balloon_interior(roi)
    if found is None:
        return None
    filled, outside = found
    if filled.sum() < 0.3 * box["w"] * box["h"]:
        return None
    filled, outside = _with_page_cut_lettering(filled, outside, area, gray.shape)
    filled = filled & (1 - _leaked_tone(roi, filled))
    # A speck of outside paper in a box the balloon fills makes the outline's thickness read
    # as the distance to that speck, so no lettering is deep enough to count as joined to it.
    speck = (filled.mean() >= scanlate_tuning.BALLOON_FILLS_BOX
             and outside.mean() < scanlate_tuning.BALLOON_OUTSIDE_MIN_SHARE)
    ring = None
    if outside.any() and not speck:
        depth = cv2.distanceTransform((1 - outside).astype(np.uint8), cv2.DIST_L2, 3)
        edge = filled - cv2.erode(filled, np.ones((3, 3), np.uint8))
        thickness = float(np.median(depth[edge > 0])) if edge.any() else 0.0
        # A mark must also be that deep from the non-ink tone outside: grey art
        # beside the outline is as far from the paper as lettering, so where a
        # tail makes the hull bridge a dent, that art and the outline along it
        # were erased to a straight white edge. The thickness stays measured
        # from the paper: measured from the tone it shrinks, and dark art
        # against the outline (hair, burst spikes) would then pass as lettering.
        clear = np.logical_or(np.asarray(outside) > 0, _tone_from_edge(roi, filled) > 0)
        depth = cv2.distanceTransform((~clear).astype(np.uint8), cv2.DIST_L2, 3)
        contours, _ = cv2.findContours(filled, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        hull = np.zeros_like(filled)
        cv2.fillPoly(hull, [cv2.convexHull(np.vstack(contours))], 1)
        # Dark art in a dent the hull bridges (a jacket or brick wall between the
        # bumps of a burst) is as far from the paper as lettering, and was erased
        # to a straight white edge; lettering joined to the outline is thinner.
        joined = (hull > 0) & (depth > thickness + 1) & ~_art_from_edge(roi, filled, outside)
        # A balloon the page's edge cuts has its lettering and outline merged with the dark
        # page beyond the edge into one mark, which the ring test cannot tell apart.
        if x0 > 0 and y0 > 0 and x1 < gray.shape[1] and y1 < gray.shape[0]:
            joined = _lettering_in_paper(joined, filled)
        filled = filled | joined.astype(np.uint8)
    elif filled.mean() >= scanlate_tuning.BALLOON_FILLS_BOX:
        # No paper outside the balloon in the box: the box lies within it, so the strokes the
        # interior missed (lettering cut by the box edge) are lettering. A dark patch thicker
        # than any stroke at the box's corner is the art outside the outline; filling it made
        # square white notches on the outline.
        filled = _without_thick_dark_patches(filled, gray, area)
        ring = _spike_ring_interior(roi)
        if ring is not None:
            filled = filled & ring
    reach = 2 * scanlate_tuning.BALLOON_HALO_REACH_PX + 1
    glow = cv2.dilate(filled, np.ones((reach, reach), np.uint8)) > 0
    filled = filled | haloed_lettering(roi, glow).astype(np.uint8)
    if ring is not None:
        # The halo search reads a spike's white edges as lettering.
        filled = filled & ring
    # Otherwise the balloon sits on dark art or tone, so no paper surrounds
    # it, yet part of the box is not balloon: only its interior is cleared.
    # Clearing the whole box wiped the outline and the art along it into a
    # white block.
    return _to_box_mask(box, area, filled)
