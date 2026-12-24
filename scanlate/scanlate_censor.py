"""Finds censor bars and mosaic on a comic page so that nothing reads, erases or letters over them."""

import numpy as np

from scanlate import scanlate_hand_erase, scanlate_tuning

# The page is looked at in tiles this wide for a mosaic's grid: finer costs time, coarser misses small patches.
_TILE = 8


class Protected:
    """The censored pixels of one page as it was drawn, less those a person chose to change: under a brush
    stroke (`erase_marks`), and in a box they drew or locked."""

    def __init__(self, page, regions: list, erase_marks: list | None = None):
        import cv2
        # Every channel of a black bar is dark. A JPEG keeps colours blurred across a mosaic's cells, but not their light.
        gray, light = page.max(axis=2), cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
        # The straight strokes of large lettering are bars too.
        bars = [found for found in _bars(gray) if not any(_holds(b, *found) or _is_caption_with_room(gray, b, *found) for b in regions)]
        mask = np.zeros(gray.shape, np.uint8)
        self.boxes = []
        for x, y, patch in (*bars, *_mosaics(light)):
            h, w = patch.shape
            mask[y:y + h, x:x + w] |= patch
            self.boxes.append({"x": x, "y": y, "w": w, "h": h})
        self._bar_boxes = self.boxes[:len(bars)]
        for b in regions:
            if _set_by_hand(b):
                mask[_spot(b)] = 0
        if erase_marks:
            mask[scanlate_hand_erase.stroke_mask(mask.shape, erase_marks) > 0] = 0
        self.mask = mask > 0
        self._pixels = page[self.mask]

    def covers(self, b: dict) -> bool:
        """Whether at least half of the box `b` is censored, or it is the box round one censored patch, which a
        turned bar does not half fill: there is no lettering to read in it."""
        inside = self.mask[_spot(b)]
        return bool(inside.any()) and (2 * int(inside.sum()) >= b["w"] * b["h"]
                                       or any(_much_the_same(b, bar) for bar in self._bar_boxes))

    def room(self, b: dict, room):
        """`room` (a mask in the frame of the box `b`, None for all of it) less what is censored."""
        if not self.mask[_spot(b)].any():
            return room
        x, y = b["x"], b["y"]
        framed = np.zeros((b["h"], b["w"]) if room is None else room.shape, bool)
        inside = self.mask[max(0, y):max(0, y + framed.shape[0]), max(0, x):max(0, x + framed.shape[1])]
        framed[max(0, -y):max(0, -y) + inside.shape[0], max(0, -x):max(0, -x) + inside.shape[1]] = inside
        left = ~framed if room is None else room & ~framed
        return left if left.any() else room

    def clear_box(self, b: dict) -> dict:
        """`b` cut to the largest part of it beside, above or below every censored patch it reaches."""
        for patch in self.boxes:
            left, top, right, bottom = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
            x0, y0, x1, y1 = patch["x"], patch["y"], patch["x"] + patch["w"], patch["y"] + patch["h"]
            if min(right, x1) <= max(left, x0) or min(bottom, y1) <= max(top, y0) or not self.mask[_spot(b)].any():
                continue
            left, top, right, bottom = max(((left, top, min(right, x0), bottom), (max(left, x1), top, right, bottom),
                                            (left, top, right, min(bottom, y0)), (left, max(top, y1), right, bottom)),
                                           key=lambda s: max(0, s[2] - s[0]) * max(0, s[3] - s[1]))
            if right > left and bottom > top:
                b = {**b, "x": left, "y": top, "w": right - left, "h": bottom - top}
        return b

    def put_back(self, page) -> None:
        """Gives the censored pixels of the BGR array `page` the colours they had."""
        page[self.mask] = self._pixels

    def put_back_image(self, image) -> None:
        """The same for the RGB PIL `image`."""
        from PIL import Image
        if self.mask.any():
            drawn = np.zeros((*self.mask.shape, 3), np.uint8)
            drawn[self.mask] = self._pixels[:, ::-1]
            image.paste(Image.fromarray(drawn), (0, 0), Image.fromarray(self.mask))


def _spot(b: dict) -> tuple:
    return (slice(max(0, b["y"]), max(0, b["y"] + b["h"])), slice(max(0, b["x"]), max(0, b["x"] + b["w"])))


def _set_by_hand(b: dict) -> bool:
    # A box drawn in the editor is stored without the classifier's confidence.
    return bool(b.get("locked")) or ("kind_confidence" in b and b["kind_confidence"] is None)


def _holds(b: dict, x: int, y: int, patch) -> bool:
    """Whether the patch lies inside the box `b`, with room for more beside it. A detector's box may end a
    little inside the lettering it is round."""
    h, w = patch.shape
    slack = scanlate_tuning.CENSOR_BOX_SLACK_PX
    return (b["x"] <= x + slack and b["y"] <= y + slack
            and x + w <= b["x"] + b["w"] + slack and y + h <= b["y"] + b["h"] + slack
            and not _much_the_same(b, {"x": x, "y": y, "w": w, "h": h}))


def _is_caption_with_room(gray, b: dict, x: int, y: int, patch) -> bool:
    """Whether the patch is the empty part of a black caption `b`: what is left of the box is black too, with light
    lettering on it."""
    h, w = patch.shape
    rest = np.zeros(gray.shape, bool)
    rest[_spot(b)] = True
    rest[y:y + h, x:x + w] = False
    level, t = gray[rest], scanlate_tuning
    return (level.size > 0 and (level <= t.CENSOR_BAR_MAX_LEVEL).mean() >= 0.5
            and int((level > 2 * t.CENSOR_BAR_MAX_LEVEL).sum()) >= t.CENSOR_BAR_LIGHT_PIXELS)


def _much_the_same(a: dict, b: dict) -> bool:
    """Whether two boxes share at least half of the area they cover together."""
    w = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    h = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    shared = max(w, 0) * max(h, 0)
    return 3 * shared >= a["w"] * a["h"] + b["w"] * b["h"]


def _bars(gray) -> list:
    """(x, y, mask) of each solid dark bar or block with straight edges that lies on the drawing."""
    import cv2
    t = scanlate_tuning
    page_h, page_w = gray.shape
    dark = (gray <= t.CENSOR_BAR_MAX_LEVEL).astype(np.uint8)
    # Pen lines that run into a bar are as black as it is. A round kernel, which keeps a turned bar's corners.
    least = t.CENSOR_BAR_MIN_SIDE
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (least, least)))
    count, labels, stats, _centres = cv2.connectedComponentsWithStats(dark, connectivity=4)
    found = []
    for i in range(1, count):
        x, y, w, h, _area = (int(v) for v in stats[i])
        if w == page_w or h == page_h or max(w, h) < 2 * least:
            continue
        rect = _straight_edged((labels[y:y + h, x:x + w] == i).astype(np.uint8))
        if rect is None:
            continue
        side, length = sorted(rect[1])
        block = t.CENSOR_BLOCK_MIN_SHARE <= side * length / (page_w * page_h) <= t.CENSOR_BLOCK_MAX_SHARE
        if length < t.CENSOR_BAR_MIN_STRETCH * side and not block:
            continue
        rect = (rect[0][0] + x, rect[0][1] + y), rect[1], rect[2]
        if _is_censor_bar(gray, rect):
            corners = np.round(cv2.boxPoints(rect)).astype(np.int32)
            left, top = np.maximum(corners.min(axis=0) - 1, 0)
            right, bottom = corners.max(axis=0) + 2
            patch = np.zeros(gray[top:bottom, left:right].shape, np.uint8)
            cv2.fillConvexPoly(patch, corners - (left, top), 1)
            found.append((int(left), int(top), patch))
    return found


def _straight_edged(part):
    """The rotated rectangle ((cx, cy), (w, h), degrees) that the outline of `part` follows, or None."""
    import cv2
    t = scanlate_tuning
    outline = max(cv2.findContours(part, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=len).reshape(-1, 2)
    corners = cv2.approxPolyDP(outline, t.CENSOR_EDGE_SLACK_PX, True).reshape(-1, 2)
    edges = np.roll(corners, -1, axis=0) - corners
    dx, dy = edges[np.hypot(*edges.T).argmax()]
    a = np.arctan2(dy, dx)
    axes = np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]])
    along = outline @ axes.T
    # Its sides are where most of the outline runs: a pen line or a shadow that touches the bar sticks out of it.
    sides = np.array([[_busiest(v, v < middle), _busiest(v, v >= middle)]
                      for v, middle in zip(along.T, (along.min(axis=0) + along.max(axis=0)) / 2)])
    w, h = sides[:, 1] - sides[:, 0]
    if min(w, h) < t.CENSOR_BAR_MIN_SIDE - 1:
        return None
    centre = sides.mean(axis=1)
    out = np.abs(along - centre) - (w / 2, h / 2)
    on_a_side = np.abs(out.max(axis=1)) <= t.CENSOR_EDGE_SLACK_PX
    steps = np.hypot(*(np.roll(outline, -1, axis=0) - outline).T)
    if steps[on_a_side].sum() < t.CENSOR_BAR_STRAIGHT_SHARE * 2 * (w + h):
        return None
    return tuple(float(v) for v in centre @ axes), (float(w), float(h)), float(np.degrees(a))


def _busiest(values, among) -> float:
    """The value that most of `values[among]` are within a pixel of."""
    values = values[among]
    counts = np.convolve(np.bincount(np.round(values - values.min()).astype(np.int64)), (1, 1, 1), mode="same")
    near = np.abs(values - values.min() - counts.argmax()) <= 1.5
    return float(np.median(values[near]))


def _is_censor_bar(gray, rect: tuple) -> bool:
    """Whether the rectangle holds one flat tone with no lettering in it, with art right up to two of its sides."""
    import cv2
    t = scanlate_tuning
    (cx, cy), (w, h), degrees = rect
    around = t.CENSOR_AROUND_PX
    size = int(round(w)) + 2 * around, int(round(h)) + 2 * around
    turn = cv2.getRotationMatrix2D((cx, cy), degrees, 1.0)
    turn[:, 2] += (size[0] - 1) / 2 - cx, (size[1] - 1) / 2 - cy
    flat = cv2.warpAffine(gray, turn, size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    inside = flat[around + 2:-around - 2, around + 2:-around - 2]
    low, middle, high = np.percentile(inside, (10, 50, 90))
    if high - middle > t.CENSOR_BAR_MAX_SPREAD or middle - low > t.CENSOR_BAR_MAX_SPREAD:
        return False
    # A word in a long caption is a tiny share of it, so its pixels are counted; art that runs into a bar is at its edge.
    light = inside > middle + t.CENSOR_BAR_MAX_LEVEL
    if light.mean() >= t.CENSOR_BAR_MAX_LIGHT or light[3:-3, 3:-3].sum() >= t.CENSOR_BAR_LIGHT_PIXELS:
        return False
    # The pixels right at the edge are the bar's own blur.
    sides = flat[:around - 2], flat[-around + 2:], flat[:, :around - 2], flat[:, -around + 2:]
    # The black between the lettering and the rim of a dark balloon has straight edges, and goes on past them.
    if np.mean([(side <= t.CENSOR_BAR_MAX_LEVEL).mean() for side in sides]) > t.CENSOR_BAR_MAX_DARK_AROUND:
        return False
    return sum(side.std() >= t.CENSOR_BUSY_SPREAD for side in sides) >= 2


def _mosaics(gray) -> list:
    """(x, y, mask) of each patch of flat square cells on one regular grid, each a tone of its own."""
    import cv2
    t = scanlate_tuning
    level = gray.astype(np.float32)
    # How far each pixel is from the one before it: between two cells it is large, inside a cell it is nothing.
    down, across = np.zeros_like(level), np.zeros_like(level)
    down[:, 1:], across[1:] = np.abs(np.diff(level, axis=1)), np.abs(np.diff(level, axis=0))
    height, width = level.shape
    tall, wide = height // _TILE, width // _TILE
    if min(tall, wide) < 4:
        return []
    by_row = _Steps(cv2.blur(cv2.resize(down, (width, tall), interpolation=cv2.INTER_AREA), (1, 2)))
    by_column = _Steps(cv2.blur(cv2.resize(across, (wide, height), interpolation=cv2.INTER_AREA), (2, 1)).T)
    candidates = []
    # One size at a time: a screentone round a mosaic is a grid too, and would swallow it.
    for cell in t.CENSOR_MOSAIC_CELLS:
        rows, columns = by_row.on_grid(cell, wide), by_column.on_grid(cell, tall).T
        both, either = np.minimum(rows, columns), np.maximum(rows, columns)
        # A balloon over the patch can leave it whole rows on one side and whole columns on another.
        for loose, spots in enumerate((both, either)):
            count, labels, stats, _centres = cv2.connectedComponentsWithStats((spots > 0).astype(np.uint8), connectivity=8)
            scores = np.bincount(labels.ravel().astype(np.int64), weights=both.ravel(), minlength=count)
            for i in np.flatnonzero(scores[1:]) + 1:
                x, y, w, h, _area = stats[i].tolist()
                if min(w, h) * _TILE >= 2 * cell:
                    candidates.append((loose, -scores[i], cell, (x, y, x + w, y + h)))
    found, taken = [], np.zeros((tall, wide), bool)
    # The strongest first: a wrong size fits part of a mosaic now and then.
    for _loose, _score, cell, (x0, y0, x1, y1) in sorted(candidates):
        if taken[y0:y1, x0:x1].mean() > 0.5:
            continue
        patch = _patch(level, down, across, (x0 * _TILE, y0 * _TILE, x1 * _TILE, y1 * _TILE), cell)
        if patch is not None:
            found.append(patch)
            left, top, mask = patch
            h, w = mask.shape
            taken[top // _TILE:(top + h) // _TILE + 1, left // _TILE:(left + w) // _TILE + 1] = True
    return found


class _Steps:
    """The change between neighbouring pixels, averaged over short stretches across one direction."""

    def __init__(self, steps):
        import cv2
        self.steps = np.ascontiguousarray(steps)
        # A grid line may be a pixel off, or blurred over three.
        self.lines = cv2.blur(self.steps, (3, 1)) * 3
        self.total = np.cumsum(np.pad(self.steps, ((0, 0), (1, 0))), axis=1)

    def on_grid(self, cell: float, tiles: int):
        """Per stretch and per tile along it: how much of the change falls on lines `cell` px apart, over
        the best four cells that cover the tile; 0 where there is no such grid."""
        import cv2
        t = scanlate_tuning
        reach = 1 if cell >= 6 else 0      # three pixels would be the whole of a smaller cell
        lines = self.lines if reach else self.steps
        offsets = [int(round(k * cell)) for k in range(5)]
        span = offsets[-1] + 1 + 2 * reach
        n = lines.shape[1] - span + 1
        if n < 1:
            return np.zeros((lines.shape[0], tiles), np.float32)
        on_lines = [lines[:, reach + o:reach + o + n] for o in offsets]
        share = sum(on_lines) / np.maximum(self.total[:, span:] - self.total[:, :n], 1e-3)
        by_chance = 5 * (1 + 2 * reach) / span
        share[np.minimum.reduce(on_lines) < t.CENSOR_MOSAIC_STEP] = 0
        share[share < by_chance + t.CENSOR_MOSAIC_GRID * (1 - by_chance)] = 0
        starts = np.zeros((lines.shape[0], tiles * _TILE), np.float32)
        starts[:, :n] = share[:, :starts.shape[1]]
        reached = max(1, round(span / _TILE))
        return cv2.dilate(starts.reshape(-1, tiles, _TILE).max(axis=2), np.ones((1, reached), np.uint8),
                          anchor=(reached - 1, 0))


def _patch(level, down, across, spot: tuple, cell: float):
    """(x, y, mask) of the mosaic of `cell`-px squares round `spot` (x0, y0, x1, y1), or None."""
    t = scanlate_tuning
    x0, y0, x1, y1 = spot
    xs = _grid(down[y0:y1, x0:x1].mean(axis=0), cell, x0, level.shape[1])
    ys = _grid(across[y0:y1, x0:x1].mean(axis=1), cell, y0, level.shape[0])
    tone, spread = _cell_tones(level, xs, ys)
    flat = spread <= t.CENSOR_MOSAIC_RESIDUAL
    steps, changes, one_tone = [], np.zeros(flat.shape, bool), []
    for axis in (1, 0):
        step, beside = np.abs(np.diff(tone, axis=axis)), _pairs(flat, axis)
        steps.append(np.where(beside, step, 0))
        differs = _either(steps[-1] > t.CENSOR_MOSAIC_STEP / 2, axis)
        changes |= differs
        one_tone.append(_either(beside, axis) & ~differs)
    cells = _largest(changes)
    if not cells.any():
        return None
    # Past the patch a row or column of the grid crosses art or paper: its cells are not flat, or all of one tone.
    seen = ~(flat & (tone >= t.CENSOR_PAPER_LEVEL))
    down_to, right_to = (np.flatnonzero(cells.any(axis=axis)) for axis in (1, 0))
    inside = np.s_[int(down_to[0]):int(down_to[-1]) + 1], np.s_[int(right_to[0]):int(right_to[-1]) + 1]
    for axis in (1, 0, 1):
        own = (cells & ~one_tone[1 - axis])[inside].sum(axis=axis)
        kept = np.flatnonzero((own >= 2) & (2 * own >= seen[inside].sum(axis=axis))) + inside[1 - axis].start
        if len(kept) < t.CENSOR_MOSAIC_MIN_CELLS:
            return None
        inside = tuple(np.s_[int(kept[0]):int(kept[-1]) + 1] if a == 1 - axis else inside[a] for a in (0, 1))
    rows, columns = inside
    between = np.concatenate([step[_pairs(cells, axis)] for step, axis in zip(steps, (1, 0))])
    if cells[inside].mean() < t.CENSOR_MOSAIC_MIN_FILL or np.median(between) <= t.CENSOR_MOSAIC_STEP:
        return None
    if _two_tones(tone[cells]):
        return None
    left, right, top, bottom = (int(v) for v in (xs[columns.start], xs[columns.stop], ys[rows.start], ys[rows.stop]))
    if min(right - left, bottom - top) < t.CENSOR_MOSAIC_MIN_SIDE:
        return None
    left, right = _with_cut_cells(down[top:bottom], left, right, cell)
    top, bottom = _with_cut_cells(across[:, left:right].T, top, bottom, cell)
    return left, top, 1 - _balloons_over(level[top:bottom, left:right], cell)


def _grid(profile, cell: float, start: int, end: int):
    """Where the lines of a grid of about `cell` px lie, for the change `profile` that begins at `start`; to six
    cells past it, within 0 to `end`."""
    best = 0.0, 0.0, cell
    # Whole pixels first: a size a little off hits the same lines in a small spot, and misses the ones past it.
    for size in sorted(np.arange(cell - 0.5, cell + 0.51, 0.05), key=lambda v: abs(v - round(v))):
        phases = np.arange(0, size, 0.5)
        at = np.round(phases[:, None] + np.arange(0, len(profile) - 1, size)).astype(int)
        there = at < len(profile)
        strength = np.where(there, profile[np.minimum(at, len(profile) - 1)], 0).sum(axis=1) / there.sum(axis=1)
        i = int(strength.argmax())
        if strength[i] > best[0]:
            best = float(strength[i]), float(phases[i]), float(size)
    _strength, phase, size = best
    count = int(len(profile) / size)
    lines = np.round(start + phase + size * np.arange(-7, count + 8)).astype(int)
    return lines[(lines >= 0) & (lines <= end)]


def _cell_tones(level, xs, ys) -> tuple:
    """The mean and the spread of the inside of each cell; its outer pixels carry the blur and ringing of its edges."""
    import cv2
    window = level[ys[0]:ys[-1], xs[0]:xs[-1]]
    total, squares = cv2.integral2(window, sdepth=cv2.CV_64F, sqdepth=cv2.CV_64F)
    (x0, x1), (y0, y1) = ((v[:-1] + 1 - v[0], np.maximum(v[:-1] + 2, v[1:] - 1) - v[0]) for v in (xs, ys))
    count = np.outer(y1 - y0, x1 - x0)

    def mean_of(table):
        return (table[y1][:, x1] - table[y0][:, x1] - table[y1][:, x0] + table[y0][:, x0]) / count
    tone = mean_of(total)
    return tone, np.sqrt(np.maximum(mean_of(squares) - tone ** 2, 0))


def _pairs(cells, axis: int):
    """For each two cells next to each other along `axis`: whether both are in `cells`."""
    return cells[:, 1:] & cells[:, :-1] if axis else cells[1:] & cells[:-1]


def _either(pairs, axis: int):
    """The cells that are in one of `pairs` at least."""
    before, after = (((0, 0), side) if axis else (side, (0, 0)) for side in ((1, 0), (0, 1)))
    return np.pad(pairs, before) | np.pad(pairs, after)


def _largest(cells):
    """The largest group of cells of `cells` that lie side by side."""
    import cv2
    count, labels, stats, _centres = cv2.connectedComponentsWithStats(cells.astype(np.uint8), connectivity=4)
    return labels == 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax()) if count > 1 else np.zeros(cells.shape, bool)


def _with_cut_cells(steps, start: int, end: int, cell: float) -> tuple:
    """`start` and `end` moved out to where the patch really ends: it may cut through the last cells of the grid."""
    least = scanlate_tuning.CENSOR_MOSAIC_STEP
    reach = int(np.ceil(cell)) - 1
    before = np.median(steps[:, max(0, start - reach):start], axis=0)
    after = np.median(steps[:, end + 1:end + 1 + reach], axis=0)
    if len(before) and before.max() >= least:
        start -= len(before) - int(before.argmax())
    if len(after) and after.max() >= least:
        end += 1 + int(after.argmax())
    return start, end


def _balloons_over(level, cell: float):
    """uint8 mask of the paper that lies over a mosaic, a balloon with its lettering: white over more than a cell."""
    import cv2
    paper = (level >= scanlate_tuning.CENSOR_PAPER_LEVEL).astype(np.uint8)
    size = int(round(cell * 1.5))
    wide = cv2.erode(np.pad(paper, size, mode="edge"), np.ones((size, size), np.uint8))[size:-size, size:-size]
    _count, labels = cv2.connectedComponents(paper, connectivity=4)
    kept = np.isin(labels, np.unique(labels[(wide > 0) & (paper > 0)])) & (paper > 0)
    # The lettering is not paper, but it is inside it.
    framed = np.pad(kept.astype(np.uint8), 1)
    outlines = cv2.findContours(framed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]
    cv2.drawContours(framed, outlines, -1, 1, cv2.FILLED)
    return framed[1:-1, 1:-1]


def _two_tones(tone) -> bool:
    """True for the dots of a screentone and the paper between them, which are as regular as a mosaic."""
    dark = tone < (tone.min() + tone.max()) / 2
    off = np.concatenate([part - part.mean() for part in (tone[dark], tone[~dark]) if len(part)])
    return bool(off.std() <= scanlate_tuning.CENSOR_MOSAIC_STEP)
