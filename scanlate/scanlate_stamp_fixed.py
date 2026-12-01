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
OPAQUE_ALPHA = 0.85
# Outside the stamp the chapter's art reaches both black and white, which is what the learning
# relies on; a window where it doesn't says nothing about a stamp.
MIN_CLEAR_SPREAD = 235
MIN_REGION_FRACTION = 0.01
MAX_REGION_FRACTION = 0.65
MIN_FILL = 0.55
# A stamped page keeps every region pixel inside the learned range; a clean one has white
# or black art the stamp would have dimmed.
IN_RANGE_SLACK = 14
IN_RANGE_SHARE = 0.995

Inpaint = Callable[[np.ndarray, np.ndarray], "np.ndarray | None"]


def _window(width: int, height: int) -> int:
    return max(MIN_WINDOW, round(min(width, height) * WINDOW_FRACTION))


def _corner(page: np.ndarray, corner: int, size: int) -> np.ndarray:
    """Corner 0 top-left, 1 top-right, 2 bottom-left, 3 bottom-right."""
    h, w = page.shape[:2]
    y = 0 if corner < 2 else h - size
    x = 0 if corner % 2 == 0 else w - size
    return page[y:y + size, x:x + size]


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

    def _fits(self, page: np.ndarray) -> bool:
        h, w = page.shape[:2]
        return w == self.width and h >= self.size

    def is_stamped(self, page: np.ndarray) -> bool:
        if not self._fits(page):
            return False
        crop = _corner(page, self.corner, self.size).astype(np.float32)
        inside = (crop >= self.low - IN_RANGE_SLACK) & (crop <= self.high + IN_RANGE_SLACK)
        return float(inside[self.mask].mean()) >= IN_RANGE_SHARE

    def apply(self, page: np.ndarray, inpaint: Inpaint | None = None) -> np.ndarray | None:
        """The page with the art under the stamp restored, or None when it shows no stamp or
        the result would change a pixel outside the stamp's shape."""
        if not self.is_stamped(page):
            return None
        crop = _corner(page, self.corner, self.size)
        span = np.maximum(self.high - self.low, 1.0)
        restored = np.clip((crop.astype(np.float32) - self.low) * 255.0 / span, 0, 255)
        out = np.where(self.mask[..., None], restored, crop).astype(np.uint8)
        opaque = self.mask & (span.mean(axis=2) < 255 * (1 - OPAQUE_ALPHA))
        if opaque.any() and inpaint is not None:
            filled = inpaint(out, opaque.astype(np.uint8) * 255)
            if filled is not None and filled.shape == out.shape:
                out[opaque] = filled[opaque]
        result = page.copy()
        _corner(result, self.corner, self.size)[:] = out
        return result if _only_mask_changed(page, result, self) else None


def _only_mask_changed(page: np.ndarray, result: np.ndarray, stamp: FixedStamp) -> bool:
    if result.shape != page.shape or result.dtype != page.dtype:
        return False
    changed = (result != page).any(axis=2)
    allowed = np.zeros(changed.shape, bool)
    _corner(allowed, stamp.corner, stamp.size)[:] = stamp.mask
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
    use = [p for p in pages if p.shape[1] == width and p.shape[0] >= _window(width, p.shape[0])]
    if len(use) < MIN_PAGES:
        return None
    if len(use) > SAMPLE_PAGES:
        use = use[::-(-len(use) // SAMPLE_PAGES)]
    size = _window(width, min(p.shape[0] for p in use))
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
    return FixedStamp(corner, size, width, low, high, region)
