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
        out.extend(_without_lettering_across_its_edge(box, gray) or _parts(box, gray))
    return out


def _without_lettering_across_its_edge(box: dict, gray) -> list | None:
    """The balloons of `box` and, as lettering of its own, each sound effect or stamp drawn over its
    edge, which was folded into the balloon and read as part of its speech. None when there is none,
    or when it can't be kept out of a balloon's box and would be read twice."""
    bounds = (box["x"], box["y"], box["x"] + box["w"], box["y"] + box["h"])
    rects = [_as_rect(t) for t in box.get("text_boxes") or ()]
    own = [r for r in rects if _share_in(r, bounds) >= scanlate_tuning.JOINED_BALLOON_TEXT_INSIDE]
    across = [r for r in rects if scanlate_tuning.JOINED_BALLOON_TEXT_ACROSS <= _share_in(r, bounds)
              < scanlate_tuning.JOINED_BALLOON_TEXT_INSIDE
              and all(_share_in(r, o) < scanlate_tuning.JOINED_BALLOON_SAME_TEXT for o in own)]
    if not own or not across:
        return None
    across = _one_each(across)
    balloons = []
    for part in _parts(dict(box, text_boxes=[_as_box(r) for r in own]), gray):
        rect = _clear_of(_as_rect(part), _around([_as_rect(t) for t in part["text_boxes"]]), across)
        if any(_share_in(r, rect) >= scanlate_tuning.JOINED_BALLOON_SAME_TEXT for r in across):
            return None
        balloons.append(dict(part, **_as_box(rect)))
    return balloons + [_loose(box, r) for r in across]


def _as_rect(box: dict) -> tuple:
    return (box["x"], box["y"], box["x"] + box["w"], box["y"] + box["h"])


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
    between_notches = pieces is None
    if between_notches:
        # A box drawn tight round slanted lettering has its corners past the outline, and paper filled in
        # there runs on into the art.
        middles = [tuple(int(v) for v in _trimmed(t, scanlate_tuning.JOINED_BALLOON_TIGHT_TRIM)) for t in texts]
        inner = _paper(gray, (x0, y0, x1, y1), middles)
        pieces = _cut_between_notches(inner[np.ix_(ys, xs)], small)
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
        a, b, c, d = _clear_of(_around([extent, *own]), _around(own), others, corner_to_corner=between_notches)
        held = max(_share_in(t, (a, b, c, d)) for t in others)
        if between_notches and held >= scanlate_tuning.JOINED_BALLOON_SAME_TEXT:
            return [box]  # The other balloon's text would be read twice.
        part = dict(box, x=a, y=b, w=c - a, h=d - b, text_boxes=[_as_box(t) for t in own])
        parts.extend(_parts(part, gray))
    return parts


def _around(rects) -> tuple:
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def _separate_texts(text_boxes, bounds: tuple) -> list:
    """The text boxes as (x0, y0, x1, y1) inside `bounds`, those of one text as one, slivers left out."""
    a, b, c, d = bounds
    inside = [(max(a, t["x"]), max(b, t["y"]), min(c, t["x"] + t["w"]), min(d, t["y"] + t["h"])) for t in text_boxes]
    return _one_each([r for r in inside if r[2] - r[0] >= 4 and r[3] - r[1] >= 4])


def _one_each(found: list) -> list:
    """`found` with those lying on each other as one: a detector reports the same lines under two classes."""
    rects = []
    for rect in sorted(found, key=lambda r: -(r[2] - r[0]) * (r[3] - r[1])):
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
    height, width = paper.shape
    texts = _on_the_copy(texts, height, width)
    sheet_of = [int(np.bincount(labels[b:d, a:c].ravel()).argmax()) for a, b, c, d in texts]
    if len(set(sheet_of)) > 1:
        return _by_outline(labels, sheet_of, texts)
    sheet, _outline = _filled(labels == sheet_of[0])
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
    if not _is_a_neck(sheet, xs, ys, np.abs(xs * dx + ys * dy - at) < 1):
        return None
    rows, cols = np.mgrid[:paper.shape[0], :paper.shape[1]]
    side = cols * dx + rows * dy < at
    return [(sheet & side, before), (sheet & ~side, after)]


def _on_the_copy(texts: list, height: int, width: int) -> list:
    """`texts` at least a pixel wide and high: a thin one at the far edge shrinks to a sliver past it in
    the small copy."""
    return [(a, b, max(c, a + 1), max(d, b + 1)) for a, b, c, d in
            ((min(a, width - 1), min(b, height - 1), c, d) for a, b, c, d in texts)]


def _filled(sheet) -> tuple:
    """(`sheet` with its holes counted as paper, its outline): tone dots or a small drawing in a balloon
    are no waist."""
    import cv2

    whole = sheet.astype(np.uint8)
    outlines, _ = cv2.findContours(whole, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    cv2.drawContours(whole, outlines, -1, 1, thickness=-1)
    return whole > 0, max(outlines, key=cv2.contourArea)


def _cut_between_notches(paper, texts: list):
    """_cut()'s answer for two balloons that lie so far into each other that no straight strip between
    their lines is clearly narrower: the cut runs from the notch on one side to the notch on the other.
    None when there is no such pair of notches with the texts on either side."""
    import cv2

    _count, labels = cv2.connectedComponents(paper.astype(np.uint8), connectivity=4)
    texts = _on_the_copy(texts, *paper.shape)
    sheets = {int(np.bincount(labels[b:d, a:c].ravel()).argmax()) for a, b, c, d in texts}
    if len(sheets) != 1 or sheets == {0}:
        return None
    sheet, outline = _filled(labels == sheets.pop())
    # The foot of a tail and the points of a shout are notches of one balloon.
    thin = 2 * int(scanlate_tuning.JOINED_BALLOON_THIN * np.sqrt(cv2.contourArea(outline)) / 2) + 1
    body = cv2.morphologyEx(np.pad(sheet, thin).astype(np.uint8), cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (thin, thin)))[thin:-thin, thin:-thin]
    if not body.any():
        return None
    _body, outline = _filled(body)
    notches = _notches(outline)
    size = np.sqrt(cv2.contourArea(outline))
    rows, cols = np.mgrid[:sheet.shape[0], :sheet.shape[1]]
    best = None
    for i, (_depth, start) in enumerate(notches):
        for j in range(i + 1, len(notches)):
            depth, end = notches[j]
            others = max((d for k, (d, _p) in enumerate(notches) if k not in (i, j)), default=0)
            if (depth < scanlate_tuning.JOINED_BALLOON_NOTCH * size
                    or others > scanlate_tuning.JOINED_BALLOON_OTHER_NOTCH * depth):
                continue
            across = np.subtract(end, start, dtype=float)
            length = float(np.hypot(*across))
            side = (rows - start[1]) * across[0] - (cols - start[0]) * across[1] > 0
            shares = [float(side[b:d, a:c].mean()) for a, b, c, d in texts]
            over = [s >= scanlate_tuning.JOINED_BALLOON_NOTCH_SIDE for s in shares]
            under = [s <= 1 - scanlate_tuning.JOINED_BALLOON_NOTCH_SIDE for s in shares]
            if not (any(over) and any(under) and sum(over) + sum(under) == len(texts)):
                continue
            # Each lobe's reach along the cut: a notch pair on one balloon is as far apart as it is wide.
            along = (cols * across[0] + rows * across[1]) / max(1.0, length)
            reach = min(float(np.ptp(along[lobe])) if lobe.any() else 0.0 for lobe in (sheet & side, sheet & ~side))
            share = length / max(1.0, reach)
            if share <= scanlate_tuning.JOINED_BALLOON_NOTCH_WAIST and (best is None or share < best[0]):
                best = (share, side, over)
    if best is None:
        return None
    _share, side, inside = best
    return [(sheet & side, [i for i, own in enumerate(inside) if own]),
            (sheet & ~side, [i for i, own in enumerate(inside) if not own])]


def _notches(outline) -> list:
    """[(depth, (x, y)), ...] of the dents in `outline`, deepest first."""
    import cv2

    corners = np.sort(cv2.convexHull(outline, returnPoints=False), axis=0)
    found = cv2.convexityDefects(outline, corners) if len(corners) > 3 else None
    dents = [] if found is None else found.reshape(-1, 4)
    return sorted(((depth / 256, tuple(int(v) for v in outline.reshape(-1, 2)[deepest]))
                   for _start, _end, deepest, depth in dents), reverse=True)


def _is_a_neck(sheet, xs, ys, on_the_cut) -> bool:
    """False when the notch at the cut is one of many alike round the outline: the bumps of a thought
    cloud and the points of a shout make one balloon just as narrow between two of its lines."""
    import cv2

    outlines, _ = cv2.findContours(sheet.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    outline = max(outlines, key=cv2.contourArea)
    hull = cv2.convexHull(outline)
    cut_x, cut_y = xs[on_the_cut], ys[on_the_cut]
    # The cut's two ends: the pixels furthest apart along it.
    along = cut_x if np.ptp(cut_x) >= np.ptp(cut_y) else cut_y
    ends = [(float(cut_x[k]), float(cut_y[k])) for k in (along.argmin(), along.argmax())]
    depth = max(cv2.pointPolygonTest(hull, end, True) for end in ends)
    near = scanlate_tuning.JOINED_BALLOON_SAME_NOTCH * np.sqrt(cv2.contourArea(outline))
    others = [notch for notch, (x, y) in _notches(outline) if min(np.hypot(x - ex, y - ey) for ex, ey in ends) >= near]
    # A tail and a head drawn over the balloon make a few deep notches too, never as many as this.
    many = scanlate_tuning.JOINED_BALLOON_OTHER_NOTCHES
    return len(others) < many or depth >= scanlate_tuning.JOINED_BALLOON_NECK * others[many - 1]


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


def _trimmed(rect: tuple, share: float) -> tuple:
    a, b, c, d = rect
    return a + share * (c - a), b + share * (d - b), c - share * (c - a), d - share * (d - b)


def _span(text: tuple, dx: float, dy: float, start: float) -> tuple:
    """Where `text` begins and ends along a direction. Its corners are mostly empty, and counting
    them whole left no room for a slanted cut between two balloons set corner to corner."""
    a, b, c, d = _trimmed(text, scanlate_tuning.JOINED_BALLOON_TEXT_TRIM)
    ends = [x * dx + y * dy - start for x in (a, c) for y in (b, d)]
    return min(ends), max(ends)


def _clear_of(part: tuple, own: tuple, others: list, corner_to_corner: bool = False) -> tuple:
    """`part` cut back so it holds none of the other balloon's text, which would be read with its own.
    The side that loses least is moved, and never into its own text. With `corner_to_corner`, texts whose
    boxes overlap at a corner, where no one side is clear of the other, are both cut back to their own."""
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
        elif corner_to_corner:
            a, c = (max(a, own[0]) if oa + oc < 2 * own[0] else a), (min(c, own[2]) if oa + oc > 2 * own[2] else c)
            b, d = (max(b, own[1]) if ob + od < 2 * own[1] else b), (min(d, own[3]) if ob + od > 2 * own[3] else d)
    return a, b, c, d
