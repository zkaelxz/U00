"""
scanlate_art_text.py -- lettering drawn straight onto the artwork (titles,
narration over a splash page): find it, paint it out and set English over it.

The bubble detector never sees this text, so the page's other steps leave it
Chinese. Finding it needs the OCR detector (a brightness rule also matches
lightning and highlights); painting it out needs the LaMa-manga model, because
plain OpenCV inpainting leaves ghosts of the letters on busy art.
"""

import re

import numpy as np

from scanlate import scanlate_outlined, scanlate_tuning
from scanlate.scanlate_inpaint import background_is_dark
from scanlate.scanlate_watermark import looks_like_site_mark

# Paddle's detector runs out of memory on a full-height webtoon page, so the page is read in
# tiles whose scaled longest side is this (its own detection cap), each shrunk by a scale set by
# the page's width alone (a page up to _TILE_SLACK taller than one tile is read whole and shrunk
# a little more by the reader). A taller strip of the same art was shrunk further, and its big display
# lettering was read, or missed, differently.
_DETECT_LIMIT_SIDE = 1280
# A caption cut by a tile edge is read whole in the next tile, which starts this far back: a share
# of the tile, never under the height of the tallest display line.
_TILE_OVERLAP_SHARE = 0.15
_TILE_OVERLAP_MIN_PX = 400
# A page this little taller than a tile is read as one tile rather than twice for a few rows.
_TILE_SLACK = 1.1

_MIN_LINE_HEIGHT = 28          # px; smaller marks are watermarks, not captions
_MIN_CONFIDENCE = 0.6
_NEUTRAL_INK_SATURATION = 50   # below this channel spread, ink is black or grey
_NEUTRAL_INK_SHARE = 0.4       # the share of neutral ink from which the lettering counts as neutral
_TAG_SATURATION = 100          # decoration this colourful is kept when the lettering is neutral
_MASK_GROW = 27                # covers the glow around the letters
# Coloured display lettering (gold, red, green strokes with a white or dark rim) has parts the
# brightness cut misses; pixels this far from the colour of their surroundings (the median over
# _CONTRAST_WINDOW_RATIO of the line height) count as ink when they touch ink already found.
_CONTRAST_DISTANCE = 70
_CONTRAST_WINDOW_RATIO = 1.5
_CONTRAST_WINDOW_MIN, _CONTRAST_WINDOW_MAX = 31, 121
_CONTRAST_MASK_GROW = 9
# Lettering that is mostly one strong colour (a gold title) takes that colour for its English;
# the median of every ink pixel was the pale rim round it.
_COLOURED_INK_SPREAD = 70
_COLOURED_INK_SHARE = 0.25
_COLOURED_INK_AGREE = 0.6
_ENCLOSED_MAX_SHARE = 0.02      # of the crop: larger enclosed areas are art, not a glyph's body
_DENSE_COLOUR_SHARE = 0.3       # added ink share from which only a thin margin is grown
_DENSE_COLOUR_SATURATED = 0.5   # of the added ink that must be strongly coloured
_WRAPPED_BY_INK = 0.35          # share of the ring round a block that is lettering ink
_WRAP_RING_PX = 6
# A ground whose median gray is below this but not dark (a dim wall, an overcast sky) can carry
# lettering darker and lighter than itself in one title; only the dark part was erased, and
# white or pale-grey words stayed under the English.
_MID_GROUND_MAX_GRAY = 200
_MID_GROUND_LIGHT_INK_LIFT = 50
_HAIRLINE_PX = 5               # strokes thinner than this are rays and rules, not lettering
# Stroke thickness over line height from which lettering counts as bold. CJK
# print strokes run about 0.07-0.08 of the glyph height, heavy weights 0.12+.
_BOLD_STROKE_RATIO = 0.10
# A caption cut by a page break ends this close to the edge; OCR boxes rarely
# reach the last pixel row.
_EDGE_PX = 24
# Fewer than this many letters or characters is a speck the detector read as a
# glyph ("0", "4", one stray kanji), never a caption worth painting over.
_MIN_CAPTION_CHARS = 3
_KANA = re.compile("[\u3041-\u30ff]+")
_FURIGANA_WIDTH = 0.7           # of its column's width; it is printed at half the size
_FURIGANA_GAP = 0.25            # of its column's width
_COLUMN_GAP_SHARE = 0.3         # of a column's width, between two columns of one sign
_COLUMN_BESIDE_SHARE = 0.8      # of the shorter column's height
# A glyph this tall is a title character, not a speck, however few there are (one 呪 on a cover).
_BIG_GLYPH_PX = 4 * _MIN_LINE_HEIGHT
# One read character is taken from the art on surer reading only: a big shape of the art misread
# as a simple kanji would have its box erased.
_BIG_GLYPH_MIN_CONFIDENCE = 0.75
# Lettering is drawn to be read, so it stands well apart from its ground; a pale cross or bow of
# the art read as 十 or 六 (surely, 0.999) does not. CIELAB distance (OpenCV's 8-bit scale) from the
# box's median colour that its farthest 3% of pixels reach, so a thin stroke or a glyph as light as
# its ground in another hue still counts: title glyphs on covers measured 79-133, pastel shapes 29-38.
_BIG_GLYPH_INK_SHARE = 0.03
_BIG_GLYPH_MIN_INK_CONTRAST = 55


def _overlap(a: dict, b: dict) -> float:
    """Share of box `a` that lies inside box `b`."""
    ox = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    oy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    if ox <= 0 or oy <= 0:
        return 0.0
    return ox * oy / float(a["w"] * a["h"])


def _stands_beside(line: dict, near: dict) -> bool:
    """Whether the column `line` stands all but against the left side of the column `near`, as wide and as high."""
    shared = min(line["y"] + line["h"], near["y"] + near["h"]) - max(line["y"], near["y"])
    return all(l["h"] > 1.4 * l["w"] for l in (line, near)) and 0.7 < line["w"] / near["w"] < 1.4 \
        and near["x"] - (line["x"] + line["w"]) < _COLUMN_GAP_SHARE * min(line["w"], near["w"]) \
        and shared >= _COLUMN_BESIDE_SHARE * min(line["h"], near["h"])


def _joined_columns(lines: list) -> list:
    """`lines` with the vertical columns of one sign, side by side and all but touching, as one line read from the
    right: their English was set twice in the same place, one over the other."""
    out: list = []
    for line in sorted(lines, key=lambda l: -l["x"]):
        last = out[-1] if out else {}
        if not last or not _stands_beside(line, last.get("columns", [last])[-1]):
            out.append(line)
            continue
        x0, y0 = line["x"], min(line["y"], last["y"])
        x1, y1 = (max(l[at] + l[size] for l in (line, last)) for at, size in (("x", "w"), ("y", "h")))
        conf = [l["conf"] for l in (line, last) if "conf" in l]
        out[-1] = {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0, "text": last["text"] + line["text"],
                   "columns": [*last.get("columns", [last]), line], **({"conf": min(conf)} if conf else {})}
    return out


def group_lines(lines: list) -> list:
    """Joins text lines that belong to one caption (stacked closely, of one size,
    sharing horizontal extent, or the columns of one sign) into one box with the
    lines' texts in reading order. lines: [{"x","y","w","h","text"}, ...]."""
    ordered = sorted(_joined_columns(lines), key=lambda l: (l["y"], l["x"]))
    groups = []
    for line in ordered:
        for g in groups:
            last = g["lines"][-1]
            gap = line["y"] - (last["y"] + last["h"])
            overlap_x = min(line["x"] + line["w"], g["x"] + g["w"]) - max(line["x"], g["x"])
            same_size = 0.7 < line["h"] / float(last["h"]) < 1.4
            horizontal = all(l["w"] >= l["h"] and "columns" not in l for l in (line, last))
            if (same_size and horizontal and gap < 0.8 * max(line["h"], last["h"])
                    and overlap_x > 0.3 * min(line["w"], g["w"])):
                g["lines"].append(line)
                x0, y0 = min(g["x"], line["x"]), min(g["y"], line["y"])
                x1 = max(g["x"] + g["w"], line["x"] + line["w"])
                y1 = max(g["y"] + g["h"], line["y"] + line["h"])
                g.update(x=x0, y=y0, w=x1 - x0, h=y1 - y0)
                break
        else:
            groups.append({"x": line["x"], "y": line["y"], "w": line["w"], "h": line["h"],
                           "lines": [line]})
    return [{"x": g["x"], "y": g["y"], "w": g["w"], "h": g["h"],
             "source_text": "".join(l["text"] for l in g["lines"]),
             "line_boxes": [{k: l[k] for k in ("x", "y", "w", "h")} for g_line in g["lines"]
                            for l in g_line.get("columns", [g_line])],
             # The weakest line decides: one misread line makes the caption worth a second look.
             "ocr_confidence": min((l["conf"] for l in g["lines"] if "conf" in l), default=None)}
            for g in groups]


def continues_across_pages(upper: dict, lower: dict, upper_page_h: int) -> bool:
    """True when `lower` (a caption box on the next page, top first) carries on
    `upper` (a caption box on the previous page): the upper one ends at the
    page's bottom edge, the lower one starts at the next page's top edge and
    they share horizontal extent. Vertical columns are left alone."""
    if upper["h"] > 1.4 * upper["w"] or lower["h"] > 1.4 * lower["w"]:
        return False
    if upper["y"] + upper["h"] < upper_page_h - _EDGE_PX or lower["y"] > _EDGE_PX:
        return False
    overlap_x = min(upper["x"] + upper["w"], lower["x"] + lower["w"]) - max(upper["x"], lower["x"])
    return overlap_x > 0.5 * min(upper["w"], lower["w"])


def split_by_source_share(text: str, upper_src: str, lower_src: str):
    """Cuts `text` at a word boundary so the two halves follow the share of the
    source each page's fragment held. Returns None when either half would be
    empty: the caller then keeps the per-page translations."""
    words = text.split()
    total = len(upper_src) + len(lower_src)
    if len(words) < 2 or not total:
        return None
    cut = min(max(1, round(len(words) * len(upper_src) / total)), len(words) - 1)
    return " ".join(words[:cut]), " ".join(words[cut:])


def _is_caption_text(text: str, big: bool = False) -> bool:
    """False for a speck ("0", "4") and for Latin-only text, which is already
    English (a jacket's printed words) and is only damaged by being painted over.
    A `big` line (a title glyph several lines tall) is a caption with a single character."""
    significant = [c for c in text if c.isalpha() or "\u3040" <= c <= "\u9fff"]
    if len(significant) < (1 if big else _MIN_CAPTION_CHARS):
        return False
    return not all(c.isascii() for c in significant)


def _lines_with_stamps(read_lines, page, lang: str, scale: float, backend: str | None,
                       find_stamps: bool = True) -> list:
    """The OCR lines of `read_lines`, plus the site-stamp lines PaddleOCR finds
    when RapidOCR is the reader. RapidOCR's detector misses a site's faint
    overlay stamp on art that Paddle's finds; Paddle is not needed otherwise, so
    a missing install leaves the RapidOCR lines alone. `find_stamps=False` skips
    Paddle: its whole-page read runs on the CPU in the app's own process (about
    20 s a page, the GPU idle), which a Quick read cannot afford on every page."""
    lines = list(read_lines(page, lang, scale))
    if backend != "rapidocr" or not find_stamps:
        return lines
    from image_ocr import ocr
    from memory_headroom import HeadroomError
    try:
        extra = ocr.paddle_lines(page, lang, scale)
    except HeadroomError:
        raise
    except Exception:
        return lines
    known = [{"x": x, "y": y, "w": w, "h": h} for _, _, (x, y, w, h) in lines]
    for text, conf, (x, y, w, h) in extra:
        box = {"x": x, "y": y, "w": w, "h": h}
        if looks_like_site_mark(text) and not any(_overlap(box, k) > 0.5 for k in known):
            lines.append((text, conf, (x, y, w, h)))
    return lines


def _line_tiles(h: int, w: int) -> list:
    """(top, bottom) rows of the tiles a page of h x w pixels is read in."""
    tile = max(w, _DETECT_LIMIT_SIDE)
    if h <= tile * _TILE_SLACK:
        return [(0, h)]
    overlap = max(int(tile * _TILE_OVERLAP_SHARE), _TILE_OVERLAP_MIN_PX)
    step = max(1, tile - overlap)
    count = -(-(h - tile) // step) + 1
    # Evenly spaced, so the last tile does not mostly repeat the one before it.
    tops = [round(i * (h - tile) / (count - 1)) for i in range(count)]
    return [(top, top + tile) for top in tops]


def _same_line(box: dict, other: tuple) -> bool:
    """Whether `box` and a kept line (x, y, w, h) are one line seen in two tiles: one lies mostly
    inside the other, since the tile edge cuts the line the earlier tile saw."""
    o = {"x": other[0], "y": other[1], "w": other[2], "h": other[3]}
    return _overlap(box, o) > 0.5 or _overlap(o, box) > 0.5


def _lines_of_page(read_lines, page, lang: str, backend: str | None, find_stamps: bool) -> list:
    """The lines of `_lines_with_stamps` for the whole page, read tile by tile at a scale set by
    the page's width. A line the overlap shows twice is kept once, the whole one a tile edge did not cut."""
    h, w = page.shape[:2]
    scale = min(1.0, _DETECT_LIMIT_SIDE / float(w))
    kept = []
    for top, bottom in _line_tiles(h, w):
        earlier = len(kept)
        for text, conf, (x, y, bw, bh) in _lines_with_stamps(read_lines, page[top:bottom], lang, scale,
                                                             backend, find_stamps):
            line = (text, conf, (x, y + top, bw, bh))
            box = {"x": x, "y": y + top, "w": bw, "h": bh}
            # Only a line an earlier tile read can be the same one; two lines of one tile are two.
            twin = next((i for i, k in enumerate(kept[:earlier]) if _same_line(box, k[2])), None)
            if twin is None:
                kept.append(line)
            elif bw * bh > kept[twin][2][2] * kept[twin][2][3]:
                kept[twin] = line
    return kept


def _is_furigana(text: str, box: dict, columns: list) -> bool:
    """Whether `box` is the small kana that spell the kanji of the column they stand against, one of `columns`.
    A tight box round the column leaves them out, and "wrong" was set over the sentence that says it. The box of a
    balloon is wider than its letters, and what stands beside it is a sound word."""
    return bool(_KANA.fullmatch(text)) and any(
        c.get("kind_rule") != "detector" and c["h"] > 1.4 * c["w"] and box["w"] <= _FURIGANA_WIDTH * c["w"]
        and box["y"] >= c["y"] - box["w"]
        and box["y"] + box["h"] <= c["y"] + c["h"] + box["w"]
        and -0.5 * box["w"] <= box["x"] - (c["x"] + c["w"]) <= _FURIGANA_GAP * c["w"] for c in columns)


def find_art_captions(image_path: str, lang: str, existing_boxes: list, image=None,
                      backend: str | None = None, find_stamps: bool = True) -> list:
    """Caption boxes on the artwork that no existing region covers, as
    {"x","y","w","h","source_text"} in full-page pixels. Lines are read with
    RapidOCR when that is the page OCR backend, else with PaddleOCR."""
    from image_ocr import ocr
    from scanlate.scanlate_page_decode import decode_page
    page = image if image is not None else decode_page(image_path)
    lines = []
    read_lines = ocr.rapidocr_lines if backend == "rapidocr" else ocr.paddle_lines
    for text, conf, (x, y, bw, bh) in _lines_of_page(read_lines, page, lang, backend, find_stamps):
        # A site's overlay stamp is small by design, which is why small marks are
        # ignored; but it has to be found to be skipped and painted out.
        small = bh < _MIN_LINE_HEIGHT and not looks_like_site_mark(text)
        if conf < _MIN_CONFIDENCE or not text.strip() or small:
            continue
        box = {"x": x, "y": y, "w": bw, "h": bh}
        if any(_overlap(box, e) > 0.5 for e in existing_boxes) or _is_furigana(text.strip(), box, existing_boxes):
            continue
        lines.append({**box, "text": text.strip(), "conf": conf})
    return [g for g in group_lines(lines)
            if _is_caption_text(g["source_text"], big=min(g["w"], g["h"]) >= _BIG_GLYPH_PX
                                and (g.get("ocr_confidence") or 0) >= _BIG_GLYPH_MIN_CONFIDENCE
                                and _ink_contrast(page, g) >= _BIG_GLYPH_MIN_INK_CONTRAST)]


def _ink_contrast(page, box: dict) -> float:
    """How far in colour the box's most distinct pixels lie from its ground."""
    import cv2
    crop = page[max(0, box["y"]):box["y"] + box["h"], max(0, box["x"]):box["x"] + box["w"]]
    if crop.size == 0:
        return 0.0
    lab = cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    distance = np.linalg.norm(lab - np.median(lab, axis=0), axis=1)
    return float(np.percentile(distance, 100 * (1 - _BIG_GLYPH_INK_SHARE)))


def _with_connected_contrast(crop, ink, line_size):
    """`ink` plus the pixels of `crop` that differ strongly from the local background and are
    connected to it, so a glyph's coloured body is erased with its rim."""
    import cv2
    if not ink.any():
        return ink
    window = int(min(max(line_size * _CONTRAST_WINDOW_RATIO, _CONTRAST_WINDOW_MIN), _CONTRAST_WINDOW_MAX))
    window = min(window, 2 * (min(crop.shape[:2]) // 2) - 1) | 1
    if window < 3:
        return ink
    local = cv2.medianBlur(crop, window)
    far = np.abs(crop.astype(np.int16) - local.astype(np.int16)).max(axis=2) >= _CONTRAST_DISTANCE
    _, labels = cv2.connectedComponents((far | ink).astype(np.uint8), connectivity=8)
    touching = np.unique(labels[ink])
    return ink | (far & np.isin(labels, touching[touching > 0]))


def _wrapped_by_ink(ink, x0: int, y0: int, x1: int, y1: int) -> bool:
    """Whether the ink surrounds the rectangle (crop coordinates): a coloured glyph sits inside
    its rim, while a tag stands beside the lettering with ink on one side only."""
    h, w = ink.shape
    ring = np.zeros((h, w), bool)
    ring[max(0, y0 - _WRAP_RING_PX):min(h, y1 + _WRAP_RING_PX), max(0, x0 - _WRAP_RING_PX):min(w, x1 + _WRAP_RING_PX)] = True
    ring[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = False
    return bool(ring.any()) and float(ink[ring].mean()) >= _WRAPPED_BY_INK


def _with_enclosed_fill(ink):
    """`ink` plus the small regions it fully encloses: the white body of a glyph with a dark
    outline on a light ground differs little from the ground, so only its outline was ink."""
    import cv2
    count, labels, stats, _ = cv2.connectedComponentsWithStats((~ink).astype(np.uint8), connectivity=4)
    h, w = ink.shape
    out = ink.copy()
    for i in range(1, count):
        x, y, cw, ch, area = stats[i]
        touches_edge = x == 0 or y == 0 or x + cw == w or y + ch == h
        if not touches_edge and area <= _ENCLOSED_MAX_SHARE * h * w:
            out[labels == i] = True
    return out


def caption_mask(page, box: dict, for_erase: bool = False):
    """Boolean (h, w) mask of the lettering pixels in and just around `box`:
    the bright (or, on a light background, dark) pixels, grown to take the glow. `for_erase`
    also takes the coloured body of display lettering the brightness cut misses."""
    import cv2
    ph, pw = page.shape[:2]
    pad = _MASK_GROW
    x0, y0 = max(0, box["x"] - pad), max(0, box["y"] - pad)
    x1, y1 = min(pw, box["x"] + box["w"] + pad), min(ph, box["y"] + box["h"] + pad)
    gray = cv2.cvtColor(page[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    if background_is_dark(gray):
        ink = gray > 180
    else:
        ink = gray < 110
        colour = page[y0:y1, x0:x1].astype(np.int16)
        # Channel spread, not HSV saturation: near-black ink on a blue sky has a high
        # saturation although it is neutral.
        saturation = colour.max(axis=2) - colour.min(axis=2)
        # Neutral lettering over a box that also holds a red tag or rule: the dark red
        # counted as ink and was painted out with the title.
        if ink.any() and float((saturation[ink] < _NEUTRAL_INK_SATURATION).mean()) >= _NEUTRAL_INK_SHARE:
            ink &= saturation <= _TAG_SATURATION
        median = float(np.median(gray[_inside(gray.shape, box, x0, y0)]))
        if median < _MID_GROUND_MAX_GRAY:
            ink |= gray > median + _MID_GROUND_LIGHT_INK_LIFT
            ink = _without_marks_leaving(ink, (x0 > 0, y0 > 0, x1 < pw, y1 < ph))
    brightness_ink = ink
    # Only the erase widens the ink: the style sample and the layout read the original lettering
    # from the plain mask, and its extent decides whether the ground counts as dark.
    if for_erase:
        ink = _with_connected_contrast(page[y0:y1, x0:x1], ink, min(box["w"], box["h"]))
        if not background_is_dark(gray):
            ink = _with_enclosed_fill(ink)
    inside = _inside(gray.shape, box, x0, y0)
    mask = np.zeros((ph, pw), np.uint8)
    # The erase covers at least the plain mask, except under a dense coloured body: its full grow takes the glow round the
    # letters. Where the contrast pass added most of the ink (a coloured body inside its rim)
    # the full grow would fill the whole box and smear the repaint, so only a thin margin goes on.
    added_pixels = ink & ~brightness_ink
    added = int(added_pixels.sum())
    dense_colour = False
    if added > _DENSE_COLOUR_SHARE * max(1, int(ink.sum())):
        colour = page[y0:y1, x0:x1].astype(np.int16)
        spread = colour.max(axis=2) - colour.min(axis=2)
        # Anti-aliased edges and glow are also "added", but they are grey or tinted, not colour.
        dense_colour = float((spread[added_pixels] > _TAG_SATURATION).mean()) >= _DENSE_COLOUR_SATURATED
    grown = np.zeros(gray.shape, np.uint8)
    if not dense_colour:
        grown |= np.asarray(cv2.dilate((brightness_ink & inside).astype(np.uint8) * 255,
                                       np.ones((_MASK_GROW, _MASK_GROW), np.uint8)), np.uint8)
    if added > 0:
        grown |= np.asarray(cv2.dilate((ink & inside).astype(np.uint8) * 255,
                                       np.ones((_CONTRAST_MASK_GROW, _CONTRAST_MASK_GROW), np.uint8)), np.uint8)
    mask[y0:y1, x0:x1] = grown
    for bx0, by0, bx1, by1 in decoration_blocks(page, box):
        # A solid coloured block beside the lettering is a tag to keep, but bold coloured
        # glyphs fill as solidly: a block the lettering's ink wraps round is a glyph, not a tag.
        if not (for_erase and _wrapped_by_ink(brightness_ink, bx0 - x0, by0 - y0, bx1 - x0, by1 - y0)):
            mask[by0:by1, bx0:bx1] = 0
    return mask


def _without_marks_leaving(ink, open_sides):
    """`ink` without the marks that reach the edge of the crop on a side where the page goes
    on (`open_sides`: left, top, right, bottom). The crop is the caption's box plus a margin,
    so lettering stays inside it, while a window rail or the paper of a narration box beside
    the title runs on out of it and is art to keep."""
    import cv2
    h, w = ink.shape
    raw = ink.astype(np.uint8)
    # Marks are told apart without long straight runs (a rail drawn through the lettering)
    # or hairlines (a light ray crossing it): either joins the letters it touches into one
    # mark that leaves the crop, and the whole title stayed.
    runs = (np.asarray(cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((1, max(3, w // 2)), np.uint8)), np.uint8)
            | np.asarray(cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((max(3, h // 2), 1), np.uint8)), np.uint8))
    solid = cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((_HAIRLINE_PX, _HAIRLINE_PX), np.uint8))
    solid[cv2.dilate(runs, np.ones((5, 5), np.uint8)) > 0] = 0
    count, labels = cv2.connectedComponents(solid, connectivity=8)
    left, top, right, bottom = open_sides
    leaving = set()
    for edge, is_open in ((labels[:, 0], left), (labels[0, :], top),
                          (labels[:, -1], right), (labels[-1, :], bottom)):
        if is_open:
            leaving.update(np.unique(edge).tolist())
    leaving.discard(0)
    keep_out = runs
    if leaving:
        keep_out = keep_out | np.isin(labels, list(leaving)).astype(np.uint8)
    return ink & (cv2.dilate(keep_out, np.ones((5, 5), np.uint8)) == 0)


def _inside(shape, box, x0, y0):
    inside = np.zeros(shape, bool)
    inside[max(0, box["y"] - y0):box["y"] + box["h"] - y0,
           max(0, box["x"] - x0):box["x"] + box["w"] - x0] = True
    return inside


# A dark ground this even round the box is a plain banner or notice page, not art: this share of
# it lies within the spread of its median. A share, not a deviation, so lettering in the ring
# (the next line of a notice) does not make the ground look uneven.
_PLAIN_SURROUND_SPREAD = 12
_PLAIN_SURROUND_SHARE = 0.8


def _surround(page, box: dict):
    """The BGR pixels (an N x 3 array) of the _MASK_GROW margin round `box` inside the page, or
    of the box itself when the box fills the page."""
    ph, pw = page.shape[:2]
    x0, y0 = max(0, box["x"] - _MASK_GROW), max(0, box["y"] - _MASK_GROW)
    x1, y1 = min(pw, box["x"] + box["w"] + _MASK_GROW), min(ph, box["y"] + box["h"] + _MASK_GROW)
    crop = page[y0:y1, x0:x1]
    ring = ~_inside(crop.shape[:2], box, x0, y0)
    return crop[ring] if ring.any() else crop.reshape(-1, 3)


def _plain_dark_surround(page, box: dict) -> bool:
    """Whether the art round `box` is a plain, even dark ground. A box of coloured art with one
    dark half (a title logo over a dark coat) read as plain from the box's own median."""
    import cv2
    from scanlate.scanlate_inpaint import _channel_spread, _on_plain_dark_ground
    pixels = _surround(page, box)[None]
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    near = np.abs(gray.astype(np.int16) - int(np.median(gray))) <= _PLAIN_SURROUND_SPREAD
    return _on_plain_dark_ground(gray, _channel_spread(pixels)) and float(near.mean()) >= _PLAIN_SURROUND_SHARE


def _ground_is_dark(page, box: dict) -> bool:
    """Whether the art round `box` is dark, read from the margin outside the box. Big pale
    lettering filling the box pushed the box's own median over the cut-off, so the art itself
    was taken for dark ink and erased while the letters stayed."""
    import cv2
    return background_is_dark(cv2.cvtColor(_surround(page, box)[None], cv2.COLOR_BGR2GRAY))


_BAR_NEAR_PX = 8                # the bar's own ground, this close to its letters
_BAR_DARK_GRAY = 70
_BAR_LIGHT_GRAY = 150
_BAR_DARK_SHARE = 0.4           # of that ground; the letters' neighbours cover part of a narrow bar
_BAR_LETTERS_SHARE = 0.2        # of the loose lettering mask, for the light letters in it
_BAR_PAPER_SHARE = 0.5          # of the rest of the box, which can hold the ends of the bar


def headline_on_bar(page, box: dict, text_mask) -> dict | None:
    """`box` as a sign close round its letters, when they are light on a dark bar on light paper, such as a
    newspaper's headline; else None. Read by brightness alone, the bar is the ink there, and it was erased
    with the letters; the paper in a wider box brings the print round the bar into the erase."""
    import cv2
    area = np.s_[max(0, box["y"]):box["y"] + box["h"], max(0, box["x"]):box["x"] + box["w"]]
    letters, gray = text_mask[area].astype(np.uint8), cv2.cvtColor(page[area], cv2.COLOR_BGR2GRAY)
    if not letters.any():
        return None
    distance = cv2.distanceTransform(1 - letters, cv2.DIST_L2, 5)
    near, rest = (distance > 3) & (distance <= _BAR_NEAR_PX), distance > _BAR_NEAR_PX
    if not (near.any() and rest.any() and (gray[near] < _BAR_DARK_GRAY).mean() >= _BAR_DARK_SHARE
            and (gray[letters > 0] > _BAR_LIGHT_GRAY).mean() >= _BAR_LETTERS_SHARE
            and (gray[rest] > _BAR_LIGHT_GRAY).mean() >= _BAR_PAPER_SHARE):
        return None
    x, y, w, h = cv2.boundingRect(letters)
    return {**box, "kind": "sign", "kind_rule": "headline", "x": max(0, box["x"]) + x, "y": max(0, box["y"]) + y, "w": w, "h": h}


# Lettering strokes are thinner than this; a bright area wider than it is art (a face, a moon).
_STROKE_KERNEL_PX = 21
_STROKE_LIFT = 45               # how much brighter than the ground round it a stroke is
_LETTER_COLOUR_DISTANCE = 22    # Lab a*b* distance from the lettering's colour
_LETTER_GROUND_DISTANCE = 40    # Lab distance the lettering's colour keeps from the art's
_LETTER_MARGIN_PX = 8           # strokes may cross the box edge by this much
_BIG_STROKE_SHARE = 0.3         # of the box's short side
_BIG_STROKE_MAX_PX = 61
_LETTER_GLOW_PX = 17            # neon lettering's glow spreads this far round the strokes


def _neon_letters(crop, stroke_px: int = _STROKE_KERNEL_PX):
    """uint8 mask of thin lettering brighter than the dark art round it, in one colour that
    differs from the art's own (neon pink lettering, too saturated to pass as pale), with its
    pale cores and glow; None when there is none, or when the marks are as wide as art (thick
    outlined display lettering), so the caller falls back to the pale-stroke mask."""
    import cv2
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    brightest = crop.max(axis=2)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (stroke_px, stroke_px))
    thin = cv2.morphologyEx(brightest, cv2.MORPH_TOPHAT, kernel) > _STROKE_LIFT
    if not thin.any():
        return None
    lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    dark = ~thin & (gray < 150)
    ground = np.median(lab[dark] if dark.any() else lab.reshape(-1, 3), axis=0)
    # Highlights on a curtain's folds are thin and bright too, but in the art's own colour.
    thin &= np.linalg.norm(lab - ground, axis=2) >= _LETTER_GROUND_DISTANCE
    if not thin.any():
        return None
    # The median of the thin marks is pulled toward stray hair or rays; re-centring on the
    # marks near it settles on the lettering, which is most of them.
    colour = np.median(lab[thin], axis=0)
    for _ in range(3):
        hue = thin & (np.linalg.norm(lab[..., 1:] - colour[1:], axis=2) < _LETTER_COLOUR_DISTANCE)
        if not hue.any():
            return None
        colour = np.median(lab[hue], axis=0)
    saturation = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[..., 1]
    near_hue = cv2.dilate(hue.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    marks = thin & (hue | ((gray > 200) & (saturation < 60) & near_hue))
    bright_area = cv2.morphologyEx(brightest, cv2.MORPH_OPEN, kernel) > 150
    wide = cv2.dilate(bright_area.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    letters = (marks & ~wide).astype(np.uint8) * 255
    if int((letters > 0).sum()) <= int((marks & wide).sum()):
        return None
    glow = cv2.dilate(letters, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_LETTER_GLOW_PX, _LETTER_GLOW_PX)))
    # The glow's reach stops at wide bright art, or a face beside the lettering was repainted.
    glow[cv2.dilate(bright_area.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0] = 0
    return glow


def _bright_art_leaving(crop, open_sides):
    """Bool mask of bright areas wider than a stroke that run out of the crop on a side where the
    page goes on (`open_sides`: left, top, right, bottom), with a small margin: art such as a face
    that the caption's box cuts through. The crop is the box plus a margin, so lettering, however
    thick, stays inside it, or reaches only the page's own edge."""
    import cv2
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_STROKE_KERNEL_PX, _STROKE_KERNEL_PX))
    bright = (cv2.morphologyEx(crop.max(axis=2), cv2.MORPH_OPEN, kernel) > 150).astype(np.uint8)
    count, labels = cv2.connectedComponents(bright, connectivity=8)
    edges = [labels[:, 0], labels[0], labels[:, -1], labels[-1]]
    leaving = {int(i) for edge, is_open in zip(edges, open_sides) if is_open for i in np.unique(edge) if i}
    if not leaving:
        return np.zeros(bright.shape, bool)
    return cv2.dilate(np.isin(labels, list(leaving)).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0


def _dark_art_letter_mask(page, box: dict):
    """Page-sized uint8 mask (255 = erase) of the lettering over textured dark art, from the box
    plus a small margin so strokes crossing its edge go too: the pale strokes with the fill they
    enclose, except bright art running out of the box, and neon lettering with its glow. None on a
    plain dark ground (the tone fill is exact there) or when there is no lettering to find."""
    from scanlate.scanlate_inpaint import _dark_art_stroke_mask
    ph, pw = page.shape[:2]
    x0, y0 = max(0, box["x"] - _LETTER_MARGIN_PX), max(0, box["y"] - _LETTER_MARGIN_PX)
    x1 = min(pw, box["x"] + box["w"] + _LETTER_MARGIN_PX)
    y1 = min(ph, box["y"] + box["h"] + _LETTER_MARGIN_PX)
    crop = page[y0:y1, x0:x1]
    if crop.size == 0 or _plain_dark_surround(page, box):
        return None
    letters = np.asarray(_dark_art_stroke_mask(crop), np.uint8)
    # Big title glyphs have strokes far wider than body lettering's, so they are looked for again
    # at a stroke width that follows the box's size.
    big_px = min(_BIG_STROKE_MAX_PX, int(_BIG_STROKE_SHARE * min(box["w"], box["h"]))) | 1
    for stroke_px in {_STROKE_KERNEL_PX, max(_STROKE_KERNEL_PX, big_px)}:
        neon = _neon_letters(crop, stroke_px)
        if neon is not None:
            letters |= np.asarray(neon, np.uint8)
    # After the neon search too: at a big glyph's stroke width it takes in art as wide as a sash.
    letters[_bright_art_leaving(crop, (x0 > 0, y0 > 0, x1 < pw, y1 < ph))] = 0
    if not letters.any():
        return None
    mask = np.zeros((ph, pw), np.uint8)
    mask[y0:y1, x0:x1] = letters
    return mask


def _paint_out_over_dark_art(page, box: dict) -> bool:
    """Paints `box`'s outlined lettering out of `page` with the art's own tone,
    and says whether it did. The brightness mask in caption_mask() finds only the
    white outline, so OpenCV drew the glow and the letters' fill back as a grey
    smudge on dark art. The tone is a wide blur, so on textured art it is the
    fallback for when the model can't run."""
    from scanlate.scanlate_inpaint import _dark_art_fill
    ph, pw = page.shape[:2]
    x, y = max(0, box["x"]), max(0, box["y"])
    w, h = min(pw - x, box["w"]), min(ph - y, box["h"])
    if w < 1 or h < 1:
        return False
    filled = _dark_art_fill(page, x, y, w, h)
    if filled is None:
        return False
    page[y:y + h, x:x + w] = filled
    return True


# Untouched art kept round a caption's mask when the model repaints it.
_CAPTION_CONTEXT_PX = 32


def _model_paint(page, mask) -> None:
    """Repaints the `mask` pixels of `page` with the LaMa-manga model from a crop that keeps
    _CAPTION_CONTEXT_PX of untouched art round the mask. Raises what the model raises."""
    from scanlate.scanlate_lama import _run_ml_inpaint
    ys, xs = np.nonzero(mask)
    h, w = mask.shape
    y0, y1 = max(0, ys.min() - _CAPTION_CONTEXT_PX), min(h, ys.max() + 1 + _CAPTION_CONTEXT_PX)
    x0, x1 = max(0, xs.min() - _CAPTION_CONTEXT_PX), min(w, xs.max() + 1 + _CAPTION_CONTEXT_PX)
    roi, roi_mask = page[y0:y1, x0:x1], mask[y0:y1, x0:x1]
    painted = _run_ml_inpaint(roi, roi_mask, allow_download=False)
    roi[roi_mask > 0] = painted[roi_mask > 0]


def paint_out_captions(page, boxes: list, backend: str = "auto", text_mask=None):
    """Erases each caption's lettering from `page` (a BGR array, changed in
    place) with the LaMa-manga model. Returns False when OpenCV painted any
    caption (its result is ghostier): the model isn't downloaded or can't load,
    or a caption off dark art was too large for it. The tone fill on dark art
    doesn't count. Nothing is raised: the caller shows the result with a note. `text_mask`: the page's
    Hi-SAM lettering mask, which tells a drawing beside the caption from its letters."""
    import cv2
    from scanlate.scanlate_inpaint import _resolve_inpaint_backend
    from scanlate.scanlate_text_mask import caption_letters, erase_plain_letters, fill_flat_ground_round, without_art
    model_usable = _resolve_inpaint_backend(backend) == "ml"
    all_by_model = model_usable
    panels = [f for f in (_light_frame_round(page, box) for box in boxes) if f is not None]
    for box in boxes:
        if text_mask is not None and model_usable and scanlate_outlined.erase(page, box, text_mask):
            continue
        if text_mask is not None and not _ground_is_dark(page, box) and erase_plain_letters(page, box, text_mask):
            continue
        mask = caption_mask(page, box, for_erase=True)
        if text_mask is not None:
            mask = caption_letters(text_mask, mask, box, decoration_blocks(page, box))
        if not mask.any():
            continue
        if _ground_is_dark(page, box):
            # On textured dark art the model repaints just the letters and keeps the art's own
            # texture; the tone fill blurred the whole box into a flat patch with the letters'
            # edges showing where they crossed the box's edge.
            letters = _dark_art_letter_mask(page, box) if model_usable else None
            if letters is not None:
                try:
                    _model_paint(page, letters)
                    continue
                except ValueError:
                    pass        # too large for the model: the tone fill for this caption only
                except Exception:
                    model_usable = all_by_model = False
            if _paint_out_over_dark_art(page, box):
                continue
        if text_mask is not None:
            mask = without_art(page, text_mask, mask, box)
            if not mask.any():
                continue
        mask = fill_flat_ground_round(page, mask)
        if not mask.any():
            continue
        # The model repaints from the pixels the mask leaves clear; a crop cut tight round big
        # lettering has few, and it filled the area with a flat pale patch. The margin of
        # untouched art gives it the picture to continue, and only the masked pixels are taken
        # back, so the area round the lettering keeps its own texture.
        if model_usable:
            try:
                _model_paint(page, mask)
                continue
            except ValueError:
                pass            # too large for the model: OpenCV for this caption only
            except Exception:
                model_usable = False
        all_by_model = False
        ys, xs = np.nonzero(mask)
        h, w = mask.shape
        y0, y1 = max(0, ys.min() - _CAPTION_CONTEXT_PX), min(h, ys.max() + 1 + _CAPTION_CONTEXT_PX)
        x0, x1 = max(0, xs.min() - _CAPTION_CONTEXT_PX), min(w, xs.max() + 1 + _CAPTION_CONTEXT_PX)
        page[y0:y1, x0:x1] = cv2.inpaint(page[y0:y1, x0:x1], mask[y0:y1, x0:x1], 5, cv2.INPAINT_TELEA)
    for frame, tint in panels:
        _even_panel(page, frame, tint)
    return all_by_model


# A drawn frame lies within this far of the caption's box, and holds at most this many times its area.
_FRAME_REACH_PX = 120
_FRAME_MAX_AREA = 2.0
_FRAME_LINE_SHARE = 0.6     # of a frame side's length that is dark
_FRAME_PAPER_MIN_GRAY = 200
_FRAME_INSET_PX = 3
# Drawn art inside the frame (a panel border round a caption on line art) has strokes this dark;
# print seen through a box's pale paper does not.
_FRAME_ART_GRAY = 120
_FRAME_ART_MAX_SHARE = 0.005
# How far the frame's inside is taken toward its own tint: the print behind a see-through box
# stays faintly, and the patches where the lettering was are no longer seen.
_PANEL_EVENNESS = 0.75


def _light_frame_round(page, box: dict):
    """((x0, y0, x1, y1) inside a drawn rectangle round `box`, its paper's BGR tint), or None.
    A narration box drawn over printed art lets the print show through its pale paper; the model
    cannot repaint that print under a page of lettering and filled it with flat, patchy blotches."""
    import cv2
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    dark = gray < 90
    h, w = gray.shape
    x0, y0, x1, y1 = box["x"], box["y"], box["x"] + box["w"], box["y"] + box["h"]
    if x0 < 1 or y0 < 1 or x1 >= w or y1 >= h or _ground_is_dark(page, box):
        return None

    def first_line(positions, line_at):
        for pos in positions:
            line = line_at(pos)
            if line.size and float(line.mean()) >= _FRAME_LINE_SHARE:
                return pos
        return None

    top = first_line(range(y0 - 1, max(-1, y0 - _FRAME_REACH_PX), -1), lambda y: dark[y, x0:x1])
    bottom = first_line(range(y1, min(h, y1 + _FRAME_REACH_PX)), lambda y: dark[y, x0:x1])
    left = first_line(range(x0 - 1, max(-1, x0 - _FRAME_REACH_PX), -1), lambda x: dark[y0:y1, x])
    right = first_line(range(x1, min(w, x1 + _FRAME_REACH_PX)), lambda x: dark[y0:y1, x])
    if top is None or bottom is None or left is None or right is None:
        return None
    inner = (left + 1 + _FRAME_INSET_PX, top + 1 + _FRAME_INSET_PX, right - _FRAME_INSET_PX, bottom - _FRAME_INSET_PX)
    if inner[2] <= inner[0] or inner[3] <= inner[1]:
        return None
    if (inner[2] - inner[0]) * (inner[3] - inner[1]) > _FRAME_MAX_AREA * box["w"] * box["h"]:
        return None
    paper = page[inner[1]:inner[3], inner[0]:inner[2]].reshape(-1, 3)
    shade = gray[inner[1]:inner[3], inner[0]:inner[2]].reshape(-1)
    if float(np.median(shade)) < _FRAME_PAPER_MIN_GRAY:
        return None
    lettering = caption_mask(page, box)[inner[1]:inner[3], inner[0]:inner[2]].reshape(-1) > 0
    clear = shade[~lettering]
    if clear.size and float((clear < _FRAME_ART_GRAY).mean()) > _FRAME_ART_MAX_SHARE:
        return None
    tint = np.median(paper[shade >= np.percentile(shade, 40)], axis=0)
    return inner, tint


def _even_panel(page, frame, tint) -> None:
    x0, y0, x1, y1 = frame
    inside = page[y0:y1, x0:x1].astype(np.float32)
    page[y0:y1, x0:x1] = (inside * (1 - _PANEL_EVENNESS) + tint * _PANEL_EVENNESS).round().astype(np.uint8)


# A column with furigana, or a tilted one, is up to 1.6 letters wide; two plain columns are at least 1.7.
_FURIGANA_ALLOWANCE = 0.3


def _column_width(box: dict) -> int:
    """The size of one letter of vertical lettering, from how many letters stand on top of each other. The box
    itself is wider than one column when it takes in furigana, and English of that size ran off the panel."""
    lines = [len(line.strip()) for line in str(box.get("source_text") or "").splitlines() if line.strip()]
    if not lines:
        return box["w"]
    if len(lines) == 1:  # a reader that gives columns as one line
        square = (box["w"] * box["h"] / lines[0]) ** 0.5
        columns = max(1, int(box["w"] / square + _FURIGANA_ALLOWANCE))
        lines = [-(-lines[0] // columns)]
    return min(box["w"], round(box["h"] / max(lines)))


def _line_layout(ink, box: dict) -> tuple:
    """(line height, "left" or "center") of the original lettering, read from its
    ink pixels: the height of one line of glyphs (a column's width for vertical
    text), and whether every line starts at the same left edge."""
    if box["h"] > 1.4 * box["w"]:
        return _column_width(box), "center"
    profile = ink.sum(axis=1).astype(float)
    inked = profile > 0.12 * profile.max()
    edges = np.flatnonzero(np.diff(np.concatenate([[0], inked.view(np.int8), [0]])))
    lines = [(int(s), int(e)) for s, e in zip(edges[::2], edges[1::2]) if e - s >= 12]
    if not lines:
        return box["h"], "center"
    lefts = [int(np.flatnonzero(ink[s:e].any(axis=0))[0]) for s, e in lines]
    left_aligned = len(lines) > 1 and max(lefts) - min(lefts) < 0.05 * box["w"]
    return int(np.median([e - s for s, e in lines])), "left" if left_aligned else "center"


def _stroke_weight(ink, line_h: int) -> str:
    """"bold" or "regular" from the median stroke thickness of the ink pixels
    against the line height. Thickness is twice the distance to the nearest
    background pixel, read along each stroke's centre ridge."""
    import cv2
    dist = cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 3)
    ridge = (dist > 0) & (dist >= cv2.dilate(dist, np.ones((3, 3), np.uint8)))
    if not ridge.any() or line_h <= 0:
        return "bold"
    return "bold" if 2 * float(np.median(dist[ridge])) / line_h >= _BOLD_STROKE_RATIO else "regular"


def caption_style(page, box: dict) -> dict:
    """The original lettering's look, sampled from the page before it is
    painted out: the fill is the typical bright (or dark) ink pixel, the glow the
    colour of the halo just outside the strokes, plus the line height, the
    alignment of the lines and whether the strokes are bold or regular."""
    import cv2
    mask = caption_mask(page, box)
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return {"fill": (255, 255, 255), "glow": None, "line_h": box["h"], "align": "center"}
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    region = page[y0:y1, x0:x1]
    reg_gray, reg_mask = gray[y0:y1, x0:x1], mask[y0:y1, x0:x1] > 0
    dark_bg = background_is_dark(reg_gray)
    ink = reg_mask & ((reg_gray > 180) if dark_bg else (reg_gray < 110))
    if not ink.any():
        return {"fill": (255, 255, 255) if dark_bg else (0, 0, 0), "glow": None,
                "line_h": box["h"], "align": "center"}
    line_h, align = _line_layout(ink, box)
    fill = tuple(int(v) for v in np.median(region[ink][:, ::-1], axis=0))
    spread = region.max(axis=2).astype(np.int16) - region.min(axis=2)
    # The mask spares solid coloured blocks (tags), which bold coloured glyphs resemble, so the
    # body is looked for within reach of the mask rather than inside it.
    near = cv2.dilate(reg_mask.astype(np.uint8), np.ones((_MASK_GROW, _MASK_GROW), np.uint8)) > 0
    body = near & (spread >= _COLOURED_INK_SPREAD) & (reg_gray > 60) & (reg_gray < 235)
    if body.sum() >= _COLOURED_INK_SHARE * (ink | body).sum():
        body_colours = region[body][:, ::-1].astype(np.int16)
        typical = np.median(body_colours, axis=0)
        # A title of several colours has no one colour to follow; its median is a muddy blend.
        if (np.abs(body_colours - typical).max(axis=1) <= _COLOURED_INK_SPREAD).mean() >= _COLOURED_INK_AGREE:
            fill = tuple(int(v) for v in typical)
    ring = cv2.dilate(ink.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    ring &= ~cv2.erode(ink.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
    ring &= ~ink
    glow = None
    if ring.any():
        pix = region[ring][:, ::-1].astype(float)
        brightest = pix[np.argsort(pix.sum(axis=1))[-max(1, len(pix) // 5):]]
        glow = tuple(int(v) for v in brightest.mean(axis=0)) if dark_bg else None
    return {"fill": fill, "glow": glow, "line_h": line_h, "align": align,
            "weight": _stroke_weight(ink, line_h)}


# The title's box also takes in the blank margin and its neighbours' padding, so English that
# filled the whole height ran into the credit line under it.
_CAPTION_MAX_HEIGHT_SHARE = 0.88
_CAPTION_HALO_STRENGTH = 0.6
_CAPTION_HALO_MIN_TEXTURE = 14.0
_DARK_FILL_LUMA = 110
_DECOR_MIN_AREA = 800
_DECOR_MIN_FILL = 0.5
_DECOR_GAP_PX = 8
_RULE_MAX_THICKNESS = 6
_RULE_MIN_LENGTH = 40
_RULE_SAME_COLOUR = 40


def decoration_blocks(page, box: dict) -> list:
    """Bounding rectangles (x0, y0, x1, y1, page pixels) of the solid coloured blocks inside
    `box`, such as the red chapter tag beside a logo title. The title's box spans the whole
    logo, so the tag was painted out with it and the new title was set over it."""
    import cv2
    ph, pw = page.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    x1, y1 = min(pw, box["x"] + box["w"]), min(ph, box["y"] + box["h"])
    if x1 <= x0 or y1 <= y0:
        return []
    crop = page[y0:y1, x0:x1].astype(np.int16)
    coloured = ((crop.max(axis=2) - crop.min(axis=2)) > _TAG_SATURATION).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(coloured, connectivity=8)
    blocks = []
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        if area >= _DECOR_MIN_AREA and area >= _DECOR_MIN_FILL * w * h and w <= 0.5 * (x1 - x0):
            # Plain ints: the edges become box coordinates, and Pillow's crop refuses numpy integers.
            blocks.append((int(x0 + x), int(y0 + y), int(x0 + x + w), int(y0 + y + h)))
    return blocks


def _stands_alone(crop, coloured, x: int, y: int, w: int, h: int) -> bool:
    """True when the strip (a thin coloured component of `crop`) has little of its own colour
    just above and below: a rule has plain ground either side, while a band of a colour fade
    borders rows of nearly the same colour."""
    inside = crop[y:y + h, x:x + w][coloured[y:y + h, x:x + w] > 0]
    colour = np.median(inside, axis=0)
    for side in (crop[max(0, y - 2):y, x:x + w], crop[y + h:y + h + 2, x:x + w]):
        if side.size and (np.abs(side - colour).max(axis=2) <= _RULE_SAME_COLOUR).mean() >= 0.2:
            return False
    return True


def between_rules(page, box: dict) -> dict:
    """`box` cut to its tallest stretch clear of the thin coloured rules inside it (the red lines
    a credit line sits between), or `box` itself with none. The English was set across a rule."""
    import cv2
    ph, pw = page.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    x1, y1 = min(pw, box["x"] + box["w"]), min(ph, box["y"] + box["h"])
    if x1 <= x0 or y1 <= y0:
        return box
    crop = page[y0:y1, x0:x1].astype(np.int16)
    coloured = ((crop.max(axis=2) - crop.min(axis=2)) > _TAG_SATURATION).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(coloured, connectivity=8)
    edges = [(0, 0)]
    for i in range(1, count):
        x, y, w, h, _area = stats[i]
        if h <= _RULE_MAX_THICKNESS and w >= _RULE_MIN_LENGTH and w >= 4 * h \
                and _stands_alone(crop, coloured, x, y, w, h):
            edges.append((y, y + h))
    if len(edges) == 1:
        return box
    edges.sort()
    edges.append((y1 - y0, y1 - y0))
    gaps = [(edges[i][1], edges[i + 1][0]) for i in range(len(edges) - 1)]
    top, bottom = max(gaps, key=lambda g: g[1] - g[0])
    # A box only a few pixels tall has no room left once the gap to the rule is kept.
    if bottom - top < max(0.3 * (y1 - y0), _DECOR_GAP_PX + 1):
        return box
    # Plain ints: the rules' edges are numpy integers, which Pillow's crop refuses.
    return {**box, "y": int(y0 + top + _DECOR_GAP_PX // 2), "h": int(bottom - top - _DECOR_GAP_PX)}


def clear_of_decoration(page, box: dict) -> dict:
    """`box` narrowed so the English stays clear of its decoration blocks; each stays on the
    side it is on. `box` itself is kept when there are none, or when little room would
    be left."""
    left, right = box["x"], box["x"] + box["w"]
    middle = (left + right) / 2
    for bx0, _, bx1, _ in decoration_blocks(page, box):
        if (bx0 + bx1) / 2 >= middle:
            right = min(right, bx0 - _DECOR_GAP_PX)
        else:
            left = max(left, bx1 + _DECOR_GAP_PX)
    if right - left < 0.3 * box["w"]:
        return box
    return {**box, "x": left, "w": right - left}


_CAPTION_EDGE_MARGIN = 2


def _wrapped(words: list, draw, font, max_w: float) -> list:
    lines, cur = [], ""
    for word in words:
        trial = f"{cur} {word}".strip()
        if cur and draw.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return [*lines, cur]


def draw_caption(pil_img, box: dict, text: str, style: dict | None = None, font_path: str | None = None,
                 report: dict | None = None):
    """Sets `text` over a painted-out caption the way the original was lettered:
    same colour and glow, a size matched to the original glyphs (shrunk only to
    fit the box), centred or left-aligned like the original lines, bold only when the
    original strokes were. Without a glow (lettering on a light background) a
    dark outline keeps it readable. `report` as in render_text_in_box."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
    from scanlate.scanlate_text_layout import face_and_text, report_line
    style = style or {"fill": (255, 255, 255), "glow": None}
    align = style.get("align", "center")
    # Bold is the default for a style that carries no measured weight.
    text, path = face_and_text(text, font_path, style.get("weight", "bold"))
    draw = ImageDraw.Draw(pil_img)
    words = text.split()
    line_h0 = style.get("line_h") or box["h"]
    if box["h"] > 1.4 * box["w"]:
        # Vertical CJK column: English can't stack, so it reads across the column's centre.
        max_w = max(box["w"] * 3, 1)
    else:
        max_w = box["w"]
    start = max(12, int(min(line_h0 * 0.85, box["h"])))
    for size in range(start, 11, -2):
        font = ImageFont.truetype(path, size) if path else ImageFont.load_default()
        lines = _wrapped(words, draw, font, max_w)
        line_h = int(size * 1.2)
        room = max(box["h"] * _CAPTION_MAX_HEIGHT_SHARE, line_h)
        if all(draw.textlength(l, font=font) <= max_w for l in lines) and line_h * len(lines) <= room:
            break
    if words and box["h"] > 1.4 * box["w"]:
        # As narrow as the column's height allows: one long line across it ran over the panel's edge.
        for width in range(int(max(draw.textlength(w, font=font) for w in words)) + 1, int(max_w), 4):
            narrow = _wrapped(words, draw, font, width)
            if line_h * len(narrow) <= room:
                lines = narrow
                break
    if report is not None:
        report["size"] = size
    cx = box["x"] + box["w"] / 2
    top = box["y"] + (box["h"] - line_h * len(lines)) // 2
    layer = Image.new("L", pil_img.size, 0)
    layer_draw = ImageDraw.Draw(layer)
    placed = []
    for i, line in enumerate(lines):
        width = draw.textlength(line, font=font)
        x = box["x"] if align == "left" and box["h"] <= 1.4 * box["w"] else cx - width / 2
        # A caption centred on a box at the page edge ran off the page and was cut.
        margin = max(_CAPTION_EDGE_MARGIN, size // 10 + 1)
        if (x < 0 or x + width > pil_img.width) and width + 2 * margin <= pil_img.width:
            x = min(max(x, margin), pil_img.width - width - margin)
        placed.append((x, top + i * line_h, line))
        report_line(report, layer_draw, font, line, x, top + i * line_h)
        layer_draw.text((x, top + i * line_h), line, font=font, fill=255)
    if style.get("glow"):
        halo = layer.filter(ImageFilter.GaussianBlur(max(2, size // 8)))
        halo = ImageChops.add(halo, halo)
        pil_img.paste(Image.new("RGB", pil_img.size, tuple(style["glow"])), (0, 0), halo)
        # The glow alone vanishes where light lettering runs onto pale art; a thin edge in the glow's own colour
        # keeps it readable and the look.
        light = sum(style["fill"][:3]) / 3 >= _DARK_FILL_LUMA
        stroke, stroke_fill = (max(1, size // 14), tuple(style["glow"])) if light else (0, None)
    else:
        fill_luma = sum(style["fill"][:3]) / 3
        ground = np.asarray(pil_img.crop((int(box["x"]), int(box["y"]), int(box["x"] + box["w"]),
                                          int(box["y"] + box["h"]))).convert("L"), dtype=float)
        if fill_luma < _DARK_FILL_LUMA:
            # A dark outline round dark lettering only fattened it into a blob.
            stroke, stroke_fill = max(1, size // 24), (245, 245, 250)
        elif (ground.size and float(ground.std()) < _CAPTION_HALO_MIN_TEXTURE
              and abs(float(np.median(ground)) - fill_luma) >= scanlate_tuning.PLAIN_GROUND_CONTRAST):
            # Mid-tone lettering (purple, grey) inside a balloon's own paper was plain in the original and is
            # readable without help; the heavy outline made a balloon word look like a sound effect.
            stroke, stroke_fill = 0, None
        else:
            stroke, stroke_fill = max(2, size // 10), (20, 20, 30)
        # A soft halo in the outline's colour lifts the lettering off art whose own brightness it
        # shares; the outline alone was thin and vanished on busy ground.
        # Only over art that varies: on a plain ground the outline alone reads cleanly and a halo
        # would change a look that already works.
        if ground.size and float(ground.std()) >= _CAPTION_HALO_MIN_TEXTURE:
            halo = layer.filter(ImageFilter.GaussianBlur(max(2, size // 8)))
            halo = ImageChops.add(halo, halo).point(lambda v: int(v * _CAPTION_HALO_STRENGTH))
            pil_img.paste(Image.new("RGB", pil_img.size, stroke_fill), (0, 0), halo)
    for x, y, line in placed:
        draw.text((x, y), line, font=font, fill=tuple(style["fill"]),
                  stroke_width=stroke, stroke_fill=stroke_fill)
    return pil_img
