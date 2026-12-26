"""Measures a rendered comic page against the original: fill leaking past a balloon, text off-centre, tiny or colliding with a neighbour's, source lettering left behind."""
import numpy as np

# A balloon's own outline is dark and sits just inside the mask's edge; changes within this many
# pixels of the interior are the antialiased edge of the fill, not a leak.
EDGE_SLACK_PX = 3
# Share of a box's area that may change outside its balloon before it counts as a leak.
MAX_LEAK_SHARE = 0.015
# Text may sit this far (share of the balloon's width or height) from the balloon's centre.
MAX_OFF_CENTRE = 0.15
# A letter this short is unreadable on a phone at 900 px page width.
MIN_LETTER_PX = 9
# Dark pixels left in the interior of an erase-only render, as a share of the interior.
MAX_LEFTOVER_SHARE = 0.004
# Two balloons' lettering collides when the area they share is this share of the smaller one.
MAX_TEXT_OVERLAP = 0.1
_DARK = 110
_CHANGED = 40


def _crop(arr, box):
    x, y, w, h = (int(box[k]) for k in ("x", "y", "w", "h"))
    return arr[max(0, y):y + h, max(0, x):x + w]


def leak_share(original, rendered, box: dict, interior) -> float:
    """Share of the box's pixels that changed between `original` and `rendered` outside the
    balloon interior (grown by EDGE_SLACK_PX). Text that overflows the outline and a fill that
    follows the box instead of the balloon both show up here."""
    import cv2

    a, b = _crop(original, box), _crop(rendered, box)
    if a.size == 0 or interior is None:
        return 0.0
    mask = (np.asarray(interior)[:a.shape[0], :a.shape[1]] > 0).astype(np.uint8)
    grown = cv2.dilate(mask, np.ones((2 * EDGE_SLACK_PX + 1,) * 2, np.uint8))
    changed = cv2.absdiff(a, b) > _CHANGED
    return float((changed & (grown == 0)).sum()) / max(a.size, 1)


def _own_area(own, shape):
    """`own` (the area this balloon's lettering was drawn in) grown by the edge slack, cut to `shape`, or None."""
    import cv2

    if own is None:
        return None
    grown = cv2.dilate((np.asarray(own)[:shape[0], :shape[1]] > 0).astype(np.uint8),
                       np.ones((2 * EDGE_SLACK_PX + 1,) * 2, np.uint8))
    return grown > 0


def _dark_in(rendered, erased_only, box: dict, inner, own=None):
    """Dark pixels of `rendered` inside `inner`. With `erased_only`, only those the render added:
    art, a tail or screentone that is dark on the erased page too is not lettering, and counting it
    put text that sat in the middle at a fifth of the balloon off it."""
    b = _crop(rendered, box)
    ink = (b < _DARK) & (inner > 0)
    area = _own_area(own, ink.shape)
    if area is not None:
        ink &= area
    if erased_only is None:
        return ink
    # English drawn over lettering the erase left is not "added" where they overlap, so its
    # measured extent shrinks to the part on clean paper and looks off-centre. A balloon with
    # leftovers is already reported as source-left; it keeps the all-dark measure.
    left = _crop(erased_only, box)[:b.shape[0], :b.shape[1]] < _DARK
    if inner.any() and (left & (inner > 0)).sum() / float((inner > 0).sum()) > MAX_LEFTOVER_SHARE:
        return ink
    return ink & ~left


def text_offset(rendered, box: dict, interior, erased_only=None, own=None):
    """(dx, dy) of the dark text's bounding box centre from the interior's, as shares of the
    interior's width and height, or None when the interior holds no text."""
    import cv2

    b = _crop(rendered, box)
    mask = (np.asarray(interior)[:b.shape[0], :b.shape[1]] > 0).astype(np.uint8)
    inner = cv2.erode(mask, np.ones((2 * EDGE_SLACK_PX + 5,) * 2, np.uint8))
    ink = _dark_in(rendered, erased_only, box, inner, own)
    if not ink.any() or not mask.any():
        return None
    ys, xs = np.nonzero(ink)
    my, mx = np.nonzero(mask)
    mw, mh = mx.max() - mx.min() + 1, my.max() - my.min() + 1
    dx = ((xs.min() + xs.max()) / 2 - (mx.min() + mx.max()) / 2) / mw
    dy = ((ys.min() + ys.max()) / 2 - (my.min() + my.max()) / 2) / mh
    return float(dx), float(dy)


def median_letter_height(rendered, box: dict, interior, erased_only=None, own=None):
    """Median height in pixels of the dark marks inside the interior, or None without text."""
    import cv2

    b = _crop(rendered, box)
    mask = (np.asarray(interior)[:b.shape[0], :b.shape[1]] > 0).astype(np.uint8)
    inner = cv2.erode(mask, np.ones((2 * EDGE_SLACK_PX + 5,) * 2, np.uint8))
    ink = _dark_in(rendered, erased_only, box, inner, own).astype(np.uint8)
    # A thin font's strokes break into pieces at a pixel's gap where antialiasing leaves them pale;
    # unjoined, a 10 px capital E was measured as three short bars. Joined only up and down, so
    # neighbouring letters stay apart and a word is not measured as one tall letter.
    joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 1), np.uint8))
    ink = ((joined > 0) & (inner > 0)).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    if erased_only is not None:
        # Specks of source lettering the erase missed are dark on the erased page too. _dark_in keeps them
        # when a balloon has leftovers (for the centre measure), and a few of them drag the median of
        # full-size English under the floor; only marks the render touched are letters.
        fresh = (b < _DARK) & (_crop(erased_only, box)[:b.shape[0], :b.shape[1]] >= _DARK)
        keep = np.unique(labels[fresh & (labels > 0)])
    else:
        keep = np.arange(1, n)
    heights = [int(stats[i][cv2.CC_STAT_HEIGHT]) for i in keep if stats[i][cv2.CC_STAT_AREA] >= 4]
    return float(np.median(heights)) if heights else None


def leftover_share(erased_only, box: dict, interior) -> float:
    """Share of the interior still dark in a render that drew no new text: source lettering the
    erase missed."""
    import cv2

    b = _crop(erased_only, box)
    mask = (np.asarray(interior)[:b.shape[0], :b.shape[1]] > 0).astype(np.uint8)
    inner = cv2.erode(mask, np.ones((2 * EDGE_SLACK_PX + 5,) * 2, np.uint8))
    if not inner.any():
        return 0.0
    return float(((b < _DARK) & (inner > 0)).sum()) / float(inner.sum())


_LETTER_LABELS = ("text_bubble", "text_free")


def detector_text_in(boxes: list, box: dict, interior) -> int:
    """How many of the detector's text boxes (found on an erase-only render) have their centre inside the
    balloon's interior: lettering the reader's own detector still sees there. Unlike leftover_share this is judged
    by a model that is not the eraser, so it cannot call a page clean because the eraser missed the same text."""
    mask = np.asarray(interior)
    if mask.size == 0:
        return 0
    count = 0
    for found in boxes:
        if found.get("label") not in _LETTER_LABELS:
            continue
        cx = int(found["x"] + found["w"] / 2) - int(box["x"])
        cy = int(found["y"] + found["h"] / 2) - int(box["y"])
        if 0 <= cy < mask.shape[0] and 0 <= cx < mask.shape[1] and mask[cy, cx] > 0:
            count += 1
    return count


def region_problems(original, rendered, erased_only, box: dict, interior, own=None) -> list:
    """The names of the checks this region fails, for the report and the tests."""
    problems = []
    if leak_share(original, rendered, box, interior) > MAX_LEAK_SHARE:
        problems.append("fill-outside-balloon")
    offset = text_offset(rendered, box, interior, erased_only, own)
    if offset is not None and (abs(offset[0]) > MAX_OFF_CENTRE or abs(offset[1]) > MAX_OFF_CENTRE):
        problems.append("off-centre")
    height = median_letter_height(rendered, box, interior, erased_only, own)
    if height is not None and height < MIN_LETTER_PX:
        problems.append("tiny-text")
    if erased_only is not None and leftover_share(erased_only, box, interior) > MAX_LEFTOVER_SHARE:
        problems.append("source-left")
    return problems


def text_extent(rendered, erased_only, box: dict, interior=None, own=None):
    """(x0, y0, x1, y1) in page pixels of the English drawn in `box`: dark pixels that the render
    added to the erase-only page, or all dark ones when there is none. With `interior`, only those
    in or just round the balloon count, so a neighbour's text inside an overlapping box is not
    taken for this balloon's. `own`: the area the English was drawn in, which keeps a neighbour's text out
    even where the interior bleeds into it. None when nothing was drawn."""
    import cv2

    b = _crop(rendered, box)
    ink = b < _DARK
    if erased_only is not None:
        ink &= _crop(erased_only, box)[:b.shape[0], :b.shape[1]] >= _DARK
    if interior is not None:
        mask = (np.asarray(interior)[:b.shape[0], :b.shape[1]] > 0).astype(np.uint8)
        grown = cv2.dilate(mask, np.ones((2 * EDGE_SLACK_PX + 1,) * 2, np.uint8))
        ink &= grown[:ink.shape[0], :ink.shape[1]] > 0
    area = _own_area(own, ink.shape)
    if area is not None:
        ink &= area
    if not ink.any():
        return None
    ys, xs = np.nonzero(ink)
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    return x0 + int(xs.min()), y0 + int(ys.min()), x0 + int(xs.max()) + 1, y0 + int(ys.max()) + 1


def colliding_texts(extents: list) -> set:
    """Indexes of the extents (None skipped) that share an area with another's of at least
    MAX_TEXT_OVERLAP of the smaller one: two balloons whose English runs into each other."""
    hit = set()
    for i, a in enumerate(extents):
        for j in range(i + 1, len(extents)):
            b = extents[j]
            if a is None or b is None:
                continue
            w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
            smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
            if w > 0 and h > 0 and w * h >= MAX_TEXT_OVERLAP * smaller:
                hit.update((i, j))
    return hit


# Lettering of two balloons runs into each other when this many drawn pixels sit where both set lines.
MIN_SHARED_INK_PX = 20
# Share of a balloon's drawn lettering outside the shape it was fitted to (grown by EDGE_SLACK_PX) before it
# counts as running out of the balloon. A one-line sound word set over the art is left out: it has no outline
# to stay inside, and on 96 test pages every one past this share read fine.
MAX_SPILL_SHARE = 0.2


def _line_area(lines: list, shape) -> tuple | None:
    """(y0, x0, mask) for the rectangles of `lines` cut to an image of `shape`, or None when none is on it."""
    rects = []
    for line in lines:
        x0, y0 = max(0, int(line["x"])), max(0, int(line["y"]))
        x1, y1 = min(shape[1], int(line["x"] + line["w"])), min(shape[0], int(line["y"] + line["h"]))
        if x1 > x0 and y1 > y0:
            rects.append((x0, y0, x1, y1))
    if not rects:
        return None
    left, top = min(r[0] for r in rects), min(r[1] for r in rects)
    area = np.zeros((max(r[3] for r in rects) - top, max(r[2] for r in rects) - left), bool)
    for x0, y0, x1, y1 in rects:
        area[y0 - top:y1 - top, x0 - left:x1 - left] = True
    return top, left, area


def _spilled_share(ink, at: tuple, box: dict, room) -> float:
    """Share of the drawn pixels in the line area `at` that lie outside `room` (box-sized, grown by the edge slack)."""
    import cv2

    top, left, area = at
    mine = ink[top:top + area.shape[0], left:left + area.shape[1]] & area
    total = int(mine.sum())
    if not total:
        return 0.0
    grown = cv2.dilate(np.asarray(room, np.uint8), np.ones((2 * EDGE_SLACK_PX + 1,) * 2, np.uint8)) > 0
    inside = np.zeros(area.shape, bool)
    bx, by = int(box["x"]) - left, int(box["y"]) - top
    y0, x0 = max(0, by), max(0, bx)
    y1, x1 = min(area.shape[0], by + grown.shape[0]), min(area.shape[1], bx + grown.shape[1])
    if y1 > y0 and x1 > x0:
        inside[y0:y1, x0:x1] = grown[y0 - by:y1 - by, x0 - bx:x1 - bx]
    return float((mine & ~inside).sum()) / total


def _shared_ink(ink, a: tuple, b: tuple) -> int:
    top, left = max(a[0], b[0]), max(a[1], b[1])
    bottom = min(a[0] + a[2].shape[0], b[0] + b[2].shape[0])
    right = min(a[1] + a[2].shape[1], b[1] + b[2].shape[1])
    if bottom <= top or right <= left:
        return 0
    both = (a[2][top - a[0]:bottom - a[0], left - a[1]:right - a[1]]
            & b[2][top - b[0]:bottom - b[0], left - b[1]:right - b[1]])
    return int((both & ink[top:bottom, left:right]).sum())


def lettering_problems(before, after, lettered: list) -> tuple:
    """(spilled, collided) for balloons lettered on a page: indexes into `lettered` whose English runs out of the
    balloon, and index pairs whose English runs into each other. `before`/`after`: the page in grey just before
    and after lettering. `lettered`: [{"box", "room", "lines"}], where `room` is the box-sized shape the text
    was fitted to (None: the plain box) and `lines` are the drawn lines in page pixels. Only pixels the
    lettering darkened count, so art under a line's rectangle is not taken for text."""
    after = np.asarray(after)
    ink = (after < _DARK) & (np.asarray(before) >= _DARK)
    areas = [_line_area(item.get("lines") or [], ink.shape) for item in lettered]
    spilled = [i for i, (item, at) in enumerate(zip(lettered, areas))
               if at is not None and item.get("room") is not None and len(item["lines"]) >= 2
               and _spilled_share(ink, at, item["box"], item["room"]) >= MAX_SPILL_SHARE]
    collided = [(i, j) for i in range(len(areas)) for j in range(i + 1, len(areas))
                if areas[i] is not None and areas[j] is not None
                and _shared_ink(ink, areas[i], areas[j]) >= MIN_SHARED_INK_PX]
    return spilled, collided
