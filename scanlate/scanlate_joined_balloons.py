"""Cutting a detected balloon box in two where it holds two balloons drawn into each other."""

import numpy as np

from scanlate import scanlate_tuning

_BALLOON_LABEL = "bubble"
_LOOSE_TEXT_LABEL = "text_free"


def split_joined_balloons(boxes: list, gray) -> list:
    """`boxes` with each balloon box that holds two or more joined balloons replaced by one box per
    balloon. Speech in two touching balloons is drawn with no outline between them, and a detector
    may box the pair as one: their lines were then translated as one passage and lettered across the
    waist. The detector's text boxes say where each balloon's lines are; the paper between them says
    whether it is one balloon, which is nowhere narrower between two of its lines than round them."""
    if gray is None:
        return list(boxes)
    out = []
    for box in boxes:
        if box.get("label") != _BALLOON_LABEL:
            out.append(box)
            continue
        balloon, across = _without_lettering_across_its_edge(box)
        out.extend([*_parts(balloon, gray), *across])
    return out


def _without_lettering_across_its_edge(box: dict) -> tuple:
    """(box, loose text boxes): a sound effect or stamp drawn over a balloon's edge was folded into the
    balloon and read as part of its speech; it comes back as lettering of its own."""
    bounds = (box["x"], box["y"], box["x"] + box["w"], box["y"] + box["h"])
    rects = [(t["x"], t["y"], t["x"] + t["w"], t["y"] + t["h"]) for t in box.get("text_boxes") or ()]
    own = [r for r in rects if _share_in(r, bounds) >= scanlate_tuning.JOINED_BALLOON_TEXT_INSIDE]
    across = [r for r in rects if scanlate_tuning.JOINED_BALLOON_TEXT_ACROSS <= _share_in(r, bounds)
              < scanlate_tuning.JOINED_BALLOON_TEXT_INSIDE
              and all(_share_in(r, o) < scanlate_tuning.JOINED_BALLOON_SAME_TEXT for o in own)]
    if not own or not across:
        return box, []
    a, b, c, d = _clear_of(bounds, _around(own), across)
    return dict(box, x=a, y=b, w=c - a, h=d - b, text_boxes=[_as_box(r) for r in own]), [_loose(box, r) for r in across]


def _loose(box: dict, rect: tuple) -> dict:
    return dict(box, **_as_box(rect), label=_LOOSE_TEXT_LABEL, member_labels=(_LOOSE_TEXT_LABEL,), text_boxes=[_as_box(rect)])


def _as_box(rect: tuple) -> dict:
    return {"x": rect[0], "y": rect[1], "w": rect[2] - rect[0], "h": rect[3] - rect[1]}


def _share_in(rect: tuple, other: tuple) -> float:
    """The share of `rect` that lies in `other`."""
    shared = (max(0, min(rect[2], other[2]) - max(rect[0], other[0]))
              * max(0, min(rect[3], other[3]) - max(rect[1], other[1])))
    return shared / max(1, (rect[2] - rect[0]) * (rect[3] - rect[1]))


def _parts(box: dict, gray) -> list:
    height, width = gray.shape[:2]
    x0, y0 = max(0, box["x"]), max(0, box["y"])
    x1, y1 = min(width, box["x"] + box["w"]), min(height, box["y"] + box["h"])
    texts = _separate_texts(box.get("text_boxes") or (), (x0, y0, x1, y1))
    if len(texts) < 2:
        return [box]
    paper = _paper(gray, (x0, y0, x1, y1), texts)
    # The cut is a proportion, so a small copy gives the same answer at a fraction of the time.
    scale = min(1.0, scanlate_tuning.JOINED_BALLOON_WORK_SIDE / max(paper.shape))
    ys = (np.arange(max(1, int(paper.shape[0] * scale))) / scale).astype(int)
    xs = (np.arange(max(1, int(paper.shape[1] * scale))) / scale).astype(int)
    small = [tuple(int(v * scale) for v in (a - x0, b - y0, c - x0, d - y0)) for a, b, c, d in texts]
    pieces = _cut(paper[np.ix_(ys, xs)], small)
    if pieces is None:
        return [box]
    parts = []
    for lobe, members in pieces:
        if lobe is None:
            parts.append(_loose(box, texts[members[0]]))
            continue
        rows, cols = np.nonzero(lobe)
        own = [texts[i] for i in members]
        others = [t for i, t in enumerate(texts) if i not in members]
        extent = (x0 + int(cols.min() / scale), y0 + int(rows.min() / scale),
                  min(x1, x0 + int((cols.max() + 1) / scale) + 1), min(y1, y0 + int((rows.max() + 1) / scale) + 1))
        a, b, c, d = _clear_of(_around([extent, *own]), _around(own), others)
        part = dict(box, x=a, y=b, w=c - a, h=d - b, text_boxes=[_as_box(t) for t in own])
        parts.extend(_parts(part, gray))
    return parts


def _around(rects) -> tuple:
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def _separate_texts(text_boxes, bounds: tuple) -> list:
    """The text boxes as (x0, y0, x1, y1) inside `bounds`, those lying on each other as one: a
    detector reports the same lines under two classes."""
    rects = []
    for t in sorted(text_boxes, key=lambda t: -t["w"] * t["h"]):
        rect = (max(bounds[0], t["x"]), max(bounds[1], t["y"]),
                min(bounds[2], t["x"] + t["w"]), min(bounds[3], t["y"] + t["h"]))
        if rect[2] - rect[0] < 4 or rect[3] - rect[1] < 4:
            continue
        for i, other in enumerate(rects):
            if _share_in(rect, other) >= scanlate_tuning.JOINED_BALLOON_SAME_TEXT:
                rects[i] = _around((rect, other))
                break
        else:
            rects.append(rect)
    return rects


def _paper(gray, bounds: tuple, texts: list):
    """The balloon's ground inside `bounds`, True where it is paper (or, in a dark balloon, its flat
    dark), with the lettering counted as paper."""
    x0, y0, x1, y1 = bounds
    ground = float(np.median(np.concatenate([gray[b:d, a:c].ravel() for a, b, c, d in texts])))
    crop = gray[y0:y1, x0:x1]
    if ground < scanlate_tuning.JOINED_BALLOON_DARK_GROUND:
        crop, ground = 255 - crop, 255 - ground
    paper = crop >= min(ground - scanlate_tuning.JOINED_BALLOON_TONE, scanlate_tuning.JOINED_BALLOON_LIGHT)
    for a, b, c, d in texts:
        paper[b - y0:d - y0, a - x0:c - x0] = True
    return paper


def _cut(paper, texts: list):
    """[(lobe, text indices), ...], or None when it is one balloon. The cut is the straight one between
    two groups of the texts at which the paper is narrowest."""
    import cv2

    _count, labels = cv2.connectedComponents(paper.astype(np.uint8), connectivity=4)
    sheet_of = [int(np.bincount(labels[b:max(d, b + 1), a:max(c, a + 1)].ravel()).argmax()) for a, b, c, d in texts]
    if len(set(sheet_of)) > 1:
        return _by_outline(labels, sheet_of, texts)
    # Its holes count as paper: tone dots or a small drawing in a balloon are no waist.
    sheet = (labels == sheet_of[0]).astype(np.uint8)
    outlines, _ = cv2.findContours(sheet, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    cv2.drawContours(sheet, outlines, -1, 1, thickness=-1)
    sheet = sheet > 0
    ys, xs = np.nonzero(sheet)
    best = None
    for degrees in range(0, 180, 10):
        dx, dy = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
        along = xs * dx + ys * dy
        start = along.min()
        # Paper on each line across this direction; three lines averaged, since a slanted line
        # crosses the pixel grid unevenly.
        widths = np.convolve(np.bincount(np.rint(along - start).astype(int)).astype(float), np.ones(3) / 3, "same")
        spans = [_span(t, dx, dy, start) for t in texts]
        order = sorted(range(len(texts)), key=lambda i: spans[i][0])
        for k in range(1, len(texts)):
            lo = max(1, int(max(spans[i][1] for i in order[:k])))
            hi = min(len(widths) - 1, int(np.ceil(min(spans[i][0] for i in order[k:]))))
            if hi - lo < 2:
                continue
            at = lo + int(widths[lo:hi + 1].argmin())
            share = widths[at] / max(1.0, min(widths[:at + 1].max(), widths[at:].max()))
            if best is None or share < best[0]:
                best = (share, dx, dy, at + start, order[:k], order[k:])
    if best is None or best[0] > scanlate_tuning.JOINED_BALLOON_MAX_WAIST:
        return None
    _share, dx, dy, at, before, after = best
    rows, cols = np.mgrid[:paper.shape[0], :paper.shape[1]]
    side = cols * dx + rows * dy < at
    return [(sheet & side, before), (sheet & ~side, after)]


def _by_outline(labels, sheet_of: list, texts: list):
    """_cut()'s answer where outlines already part the paper: a lobe per sheet. A text without paper
    all round it is lettering on the art that the box took in, and comes back with no lobe."""
    height, width = labels.shape
    pieces, loose = {}, []
    for i, ((a, b, c, d), sheet) in enumerate(zip(texts, sheet_of)):
        reach = max(2, int(scanlate_tuning.JOINED_BALLOON_RING * min(c - a, d - b)))
        x0, y0, x1, y1 = max(0, a - reach), max(0, b - reach), min(width, c + reach), min(height, d + reach)
        around = labels[y0:y1, x0:x1] == sheet
        text_area = (c - a) * (d - b)
        ring = (around.sum() - text_area) / max(1, around.size - text_area)
        if ring >= scanlate_tuning.JOINED_BALLOON_MIN_RING:
            pieces.setdefault(sheet, []).append(i)
        else:
            loose.append(i)
    if not pieces:
        return None
    return [(labels == sheet, members) for sheet, members in pieces.items()] + [(None, [i]) for i in loose]


def _span(text: tuple, dx: float, dy: float, start: float) -> tuple:
    """Where `text` begins and ends along a direction. Its corners are mostly empty, and counting
    them whole left no room for a slanted cut between two balloons set corner to corner."""
    a, b, c, d = text
    trim_x, trim_y = scanlate_tuning.JOINED_BALLOON_TEXT_TRIM * (c - a), scanlate_tuning.JOINED_BALLOON_TEXT_TRIM * (d - b)
    ends = [x * dx + y * dy - start for x in (a + trim_x, c - trim_x) for y in (b + trim_y, d - trim_y)]
    return min(ends), max(ends)


def _clear_of(part: tuple, own: tuple, others: list) -> tuple:
    """`part` cut back so it holds none of the other balloon's text, which would be read with its own.
    The side that loses least is moved, and never into its own text."""
    a, b, c, d = part
    for oa, ob, oc, od in others:
        if min(c, oc) <= max(a, oa) or min(d, od) <= max(b, ob):
            continue
        moves = []
        if oc <= own[0]:
            moves.append(((oc - a) / (c - a), (oc, b, c, d)))
        if oa >= own[2]:
            moves.append(((c - oa) / (c - a), (a, b, oa, d)))
        if od <= own[1]:
            moves.append(((od - b) / (d - b), (a, od, c, d)))
        if ob >= own[3]:
            moves.append(((d - ob) / (d - b), (a, b, c, ob)))
        if moves:
            a, b, c, d = min(moves)[1]
    return a, b, c, d
