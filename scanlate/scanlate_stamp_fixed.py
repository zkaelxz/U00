"""
scanlate_stamp_fixed.py -- learns and undoes a translucent stamp that sits at one corner of every page.

Under such a stamp each pixel is page = (1-a)*art + a*c. Over a chapter the darkest and brightest
value a pixel takes (art black, art white) are a*c and 255(1-a)+a*c, so a stretch back from that
range restores the art beneath the stamp without painting over it.
"""

from collections.abc import Callable, Sequence

import cv2
import numpy as np

MIN_PAGES = 20
SAMPLE_PAGES = 60
# The search window per corner; larger than the stamps seen so far (about 230 px on 1280 pages).
WINDOW_FRACTION = 0.36
MIN_WINDOW = 160
LOW_PERCENTILE, HIGH_PERCENTILE = 1, 99
# Below this the pixel's range is too narrow to be a stamp; above it the stamp is nearly opaque.
MIN_ALPHA = 0.08
# A stamp that dims the page by at least this much in the middle; fainter marks cannot be told
# from a page with little ink, and an almost flat block (alpha near 1) is page furniture, not an overlay.
MIN_MEDIAN_ALPHA = 0.2
MAX_MEDIAN_ALPHA = 0.7
MAX_OPAQUE_SHARE = 0.05
OPAQUE_ALPHA = 0.85
# Outside the stamp the chapter's art reaches both black and white, which is what the learning
# relies on; a window where it doesn't says nothing about a stamp.
MIN_CLEAR_SPREAD = 235
MIN_REGION_FRACTION = 0.08
# A stamp is a sizeable logo (about half the window on the pages seen); a smaller blob is page art
# that happens to repeat.
MIN_REGION_SIDE = 0.2
EDGE_MARGIN = 4
MAX_REGION_FRACTION = 0.65
MIN_FILL = 0.55
# A stamped page keeps every region pixel inside the learned range; a clean one has white
# or black art the stamp would have dimmed.
IN_RANGE_SLACK = 14
IN_RANGE_SHARE = 0.985
# Pages that are not the ones the range was learned from overshoot its percentile edges a little;
# a clean page has art the stamp would have dimmed, which lands far outside.
FAR_SLACK = 40
MAX_FAR_SHARE = 0.01

Inpaint = Callable[[np.ndarray, np.ndarray], "np.ndarray | None"]


def _window(width: int) -> int:
    return max(MIN_WINDOW, round(width * WINDOW_FRACTION))


def _corner(page: np.ndarray, corner: int, size: int) -> np.ndarray:
    """The size x size block at a corner (a shorter block when the page is less than size tall).
    Corner 0 top-left, 1 top-right, 2 bottom-left, 3 bottom-right."""
    h, w = page.shape[:2]
    rows = min(size, h)
    y = 0 if corner < 2 else h - rows
    x = 0 if corner % 2 == 0 else w - size
    return page[y:y + rows, x:x + size]


class FixedStamp:
    """The learned range of every pixel in one corner window, and the stamp's shape in it."""

    def __init__(self, corner: int, size: int, width: int, low: np.ndarray, high: np.ndarray,
                 mask: np.ndarray):
        self.corner = corner
        self.size = size
        self.width = width
        self.low = low
        self.high = high
        self.mask = mask
        rows = np.nonzero(mask.any(axis=1))[0]
        # Rows the stamp reaches in from the page's top or bottom edge, so a page shorter than the
        # window but tall enough for the stamp (a cropped strip) still counts.
        self.reach = int(rows.max()) + 1 if corner < 2 else size - int(rows.min())

    def _view(self, page: np.ndarray):
        """(crop, low, high, mask) cut to the rows this page has, or None when the page is not
        the learned width or too short to hold the whole stamp."""
        h, w = page.shape[:2]
        if w != self.width or h < self.reach + EDGE_MARGIN:
            return None
        rows = min(self.size, h)
        cut = slice(0, rows) if self.corner < 2 else slice(self.size - rows, self.size)
        return (_corner(page, self.corner, self.size), self.low[cut], self.high[cut], self.mask[cut])

    def is_stamped(self, page: np.ndarray) -> bool:
        view = self._view(page)
        if view is None:
            return False
        crop, low, high, mask = view
        values = crop.astype(np.float32)
        inside = (values >= low - IN_RANGE_SLACK) & (values <= high + IN_RANGE_SLACK)
        far = (values < low - FAR_SLACK) | (values > high + FAR_SLACK)
        return float(inside[mask].mean()) >= IN_RANGE_SHARE and float(far[mask].mean()) <= MAX_FAR_SHARE

    def apply(self, page: np.ndarray, inpaint: Inpaint | None = None) -> np.ndarray | None:
        """The page with the art under the stamp restored, or None when it shows no stamp or
        the result would change a pixel outside the stamp's shape."""
        view = self._view(page)
        if view is None or not self.is_stamped(page):
            return None
        crop, low, high, mask = view
        span = np.maximum(high - low, 1.0)
        restored = np.clip((crop.astype(np.float32) - low) * 255.0 / span, 0, 255)
        out = np.where(mask[..., None], restored, crop).astype(np.uint8)
        opaque = mask & (span.mean(axis=2) < 255 * (1 - OPAQUE_ALPHA))
        if opaque.any():
            filled = inpaint(out, opaque.astype(np.uint8) * 255) if inpaint is not None else None
            # Stretching a nearly flat range only amplifies noise, so without a fill those
            # pixels stay as the page has them.
            if filled is not None and filled.shape == out.shape:
                out[opaque] = filled[opaque]
            else:
                out[opaque] = crop[opaque]
        result = page.copy()
        _corner(result, self.corner, self.size)[:] = out
        return result if _only_mask_changed(page, result, self, mask) else None


def _only_mask_changed(page: np.ndarray, result: np.ndarray, stamp: FixedStamp,
                       mask: np.ndarray) -> bool:
    if result.shape != page.shape or result.dtype != page.dtype:
        return False
    changed = (result != page).any(axis=2)
    allowed = np.zeros(changed.shape, bool)
    _corner(allowed, stamp.corner, stamp.size)[:] = mask
    return not (changed & ~allowed).any()


def _region(alpha: np.ndarray) -> np.ndarray | None:
    """The one compact blob of stamp-like pixels, or None."""
    raw = (alpha > MIN_ALPHA).astype(np.uint8)
    raw = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    raw = cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(raw)
    if count < 2:
        return None
    best = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    x, y, w, h, area = stats[best]
    if min(w, h) < MIN_REGION_SIDE * alpha.shape[1]:
        return None
    total = alpha.shape[0] * alpha.shape[1]
    if not MIN_REGION_FRACTION * total <= area <= MAX_REGION_FRACTION * total:
        return None
    if area < MIN_FILL * w * h:
        return None
    return labels == best


def learn_fixed(pages: Sequence[np.ndarray]) -> FixedStamp | None:
    """None when no corner of the chapter shows a stamp that every page shares."""
    widths = [p.shape[1] for p in pages]
    if len(widths) < MIN_PAGES:
        return None
    width = max(set(widths), key=widths.count)
    size = _window(width)
    use = [p for p in pages if p.shape[1] == width and p.shape[0] >= size]
    if len(use) < MIN_PAGES:
        return None
    if len(use) > SAMPLE_PAGES:
        use = use[::-(-len(use) // SAMPLE_PAGES)]
    best = None
    for corner in range(4):
        stack = np.stack([_corner(p, corner, size) for p in use])
        low = np.percentile(stack, LOW_PERCENTILE, axis=0).astype(np.float32)
        high = np.percentile(stack, HIGH_PERCENTILE, axis=0).astype(np.float32)
        spread = cv2.medianBlur((high - low).mean(axis=2).astype(np.uint8), 5).astype(np.float32)
        region = _region(1 - spread / 255.0)
        if region is None or float(np.median(spread[~region])) < MIN_CLEAR_SPREAD:
            continue
        if best is None or region.sum() > best[0]:
            best = (int(region.sum()), corner, low, high, region)
    if best is None:
        return None
    _, corner, low, high, region = best
    alpha = 1 - (high - low).mean(axis=2)[region] / 255.0
    if not MIN_MEDIAN_ALPHA <= float(np.median(alpha)) <= MAX_MEDIAN_ALPHA:
        return None
    if float((alpha > OPAQUE_ALPHA).mean()) > MAX_OPAQUE_SHARE:
        return None
    return FixedStamp(corner, size, width, low, high, region)
