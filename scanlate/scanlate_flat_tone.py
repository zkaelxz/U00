"""The inside of a balloon whose outline is too pale to trace, found by where its flat paper ends."""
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
