"""Grounds of one or two flat colours: the inside of a balloon whose outline is too pale to trace, and lettering painted out across the edge between two colours."""
import numpy as np

_TONE_SPREAD = 10  # one flat tone varies less than this, JPEG noise included
_TONE_BIN = 8
_PAD_SHARE = 0.06  # of the box, looked at round it: a balloon ends there, the page's paper goes on
_CENTRE_INSET = 0.2  # of each side; a balloon's own tone is the commonest one in the middle of its box
_SEAL_PX = 1  # a faint outline has gaps that the paper would run out through
_MIN_BOX_SHARE = 0.4
_MIN_SOLIDITY = 0.8
_MIN_FLAT_SHARE = 0.5  # of the inside; lettering, its glow and what shows through take the rest
_MAX_EDGE_SHARE = 0.1  # of the edge of the area looked at


def flat_paper_inside(gray: np.ndarray, box: dict) -> np.ndarray | None:
    """The inside of the balloon of `box` in `gray` without its dents, a boolean array of the box's shape. None when
    the middle of the box has no flat tone that ends within the box or close round it."""
    import cv2

    x, y, w, h = box["x"], box["y"], box["w"], box["h"]
    px, py = int(w * _PAD_SHARE) + 2, int(h * _PAD_SHARE) + 2
    x0, y0, x1, y1 = max(0, x - px), max(0, y - py), min(gray.shape[1], x + w + px), min(gray.shape[0], y + h + py)
    area = gray[y0:y1, x0:x1]
    middle = gray[max(0, y + int(h * _CENTRE_INSET)):y + h - int(h * _CENTRE_INSET),
                  max(0, x + int(w * _CENTRE_INSET)):x + w - int(w * _CENTRE_INSET)].ravel()
    if not middle.size or min(area.shape[:2]) < 8:
        return None
    bins = middle // _TONE_BIN
    tone = float(np.median(middle[bins == np.bincount(bins).argmax()]))
    flat = np.abs(area.astype(np.int16) - tone) <= _TONE_SPREAD
    seal = np.ones((2 * _SEAL_PX + 1,) * 2, np.uint8)
    core = cv2.erode(flat.astype(np.uint8), seal, borderValue=1)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(core, connectivity=4)
    if count < 2:
        return None
    body = (labels == 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax())).astype(np.uint8)
    contours, _ = cv2.findContours(body, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    outer = cv2.convexHull(max(contours, key=cv2.contourArea))
    solid = cv2.drawContours(np.zeros_like(body), contours, -1, 1, thickness=-1) > 0
    # Faint art behind the paper and lettering that meets the outline leave dents in it.
    inside = cv2.dilate(cv2.fillPoly(np.zeros_like(body), [outer], 1), seal) > 0
    # The page's own edge can cut a balloon; any other edge that the paper reaches means that it goes on.
    edges = [e for e, free in ((solid[0], y0 > 0), (solid[-1], y1 < gray.shape[0]),
                               (solid[:, 0], x0 > 0), (solid[:, -1], x1 < gray.shape[1])) if free]
    if (solid.sum() < _MIN_SOLIDITY * inside.sum() or flat[inside].mean() < _MIN_FLAT_SHARE
            or edges and np.concatenate(edges).mean() > _MAX_EDGE_SHARE):
        return None
    found = np.zeros((h, w), bool)
    top, left, bottom, right = max(y, y0), max(x, x0), min(y + h, y1), min(x + w, x1)
    found[top - y:bottom - y, left - x:right - x] = inside[top - y0:bottom - y0, left - x0:right - x0]
    return found if found.mean() >= _MIN_BOX_SHARE else None


_RING_PX = 6  # ground this close to the erased lettering is what it was drawn on
_COLOUR_SPREAD = 12  # one flat colour varies less than this, JPEG noise included
_COLOUR_BIN = 8
_COLOUR_MIN_GAP = 64  # closer colours are as likely one ground that fades, or a soft tone laid on paper
_COLOUR_MIN_SHARE = 0.15  # of the ground, for each of the two
_GROUND_MIN_SHARE = 0.4  # of the ring; drawn lines can take the rest
_GROUND_MIN_FLAT = 0.95
_LINE_EDGE_PX = 2
_BEND_BLURS = (24, 12, 6, 3, 1.5)  # wide first, so that the edge runs on smoothly over the whole gap


def _grown(mask: np.ndarray, px: int) -> np.ndarray:
    import cv2
    return cv2.dilate(mask.astype(np.uint8), np.ones((2 * px + 1,) * 2, np.uint8)) > 0


def _two_colours(pixels: np.ndarray) -> list | None:
    """The two commonest colours of `pixels` (float BGR rows), or None when there is no clear second one."""
    colours, left = [], np.ones(len(pixels), bool)
    for _ in range(2):
        if left.sum() < _COLOUR_MIN_SHARE * _GROUND_MIN_SHARE * len(pixels):
            return None
        bins, index = np.unique((pixels[left] // _COLOUR_BIN).astype(int), axis=0, return_inverse=True)
        middle = np.median(pixels[left][index.ravel() == np.bincount(index.ravel(), minlength=len(bins)).argmax()], axis=0)
        off = np.linalg.norm(pixels - middle, axis=1)
        colours.append(np.median(pixels[left & (off <= _COLOUR_SPREAD)], axis=0))
        left &= off > 2 * _COLOUR_SPREAD
    return colours if np.linalg.norm(colours[1] - colours[0]) >= _COLOUR_MIN_GAP else None


def fill_two_colours(roi: np.ndarray, erase: np.ndarray, letters: np.ndarray) -> tuple:
    """(roi, erase) with lettering that lay across the edge between two flat colours painted out in those
    colours, because the model draws a dark line along such an edge when a drawing's outline is near. A
    drawing that `erase` only grew over, clear of the `letters` found, is kept. Only the rim of a drawn line
    is left to erase. Both come back unchanged when the ground is anything else."""
    import cv2

    ring = _grown(erase, _RING_PX) & ~_grown(erase, 1)
    if ring.sum() < 100:
        return roi, erase
    colours = _two_colours(roi[ring].astype(np.float32))
    if colours is None:
        return roi, erase
    page, step = roi.astype(np.float32), colours[1] - colours[0]
    off = np.stack([np.linalg.norm(page - c, axis=2) for c in colours], axis=2)
    way = ((page - colours[0]) @ step) / float(step @ step)
    # Where the two colours meet there are pixels of a mix of both, which are no drawn line.
    mixed = (way > 0) & (way < 1) & (np.linalg.norm(page - colours[0] - way[..., None] * step, axis=2) <= _COLOUR_SPREAD)
    other = (off.min(axis=2) > 2 * _COLOUR_SPREAD) & ~mixed
    count, marks = cv2.connectedComponents(other.astype(np.uint8), connectivity=8)
    runs_out = np.bincount(marks[~erase], minlength=count) > 0
    drawn = other & (runs_out & (np.bincount(marks[letters], minlength=count) == 0))[marks]
    line = (other & ~erase) | drawn
    ground, second = ring & ~_grown(line, _LINE_EDGE_PX), off[:, :, 1] < off[:, :, 0]
    if (ground.sum() < _GROUND_MIN_SHARE * ring.sum() or (off.min(axis=2)[ground] <= _COLOUR_SPREAD).mean() < _GROUND_MIN_FLAT
            or not _COLOUR_MIN_SHARE < second[ground].mean() < 1 - _COLOUR_MIN_SHARE):
        return roi, erase
    known, area = np.where(second, 1.0, -1.0) * ground, (ring | erase).astype(np.float32)
    side = known.astype(np.float32)
    for sigma in _BEND_BLURS:
        weight = np.maximum(cv2.GaussianBlur(area, (0, 0), sigma), 1e-6)
        for _ in range(12):
            side = np.where(ground, known, cv2.GaussianBlur(side * area, (0, 0), sigma) / weight).astype(np.float32)
    share = cv2.GaussianBlur((side > 0).astype(np.float32), (0, 0), 0.8)[..., None]
    redraw, filled = erase & ~_grown(line, 1), roi.copy()
    filled[redraw] = (colours[0] * (1 - share) + colours[1] * share)[redraw].round().astype(np.uint8)
    return filled, erase & ~redraw & ~_grown(drawn, 1)
