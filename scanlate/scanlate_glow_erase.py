"""Owns the erase beyond the strokes the model marks for text on art: the coloured glow that hugs light lettering, and the trailing dots a tight box leaves outside."""
import cv2
import numpy as np

from scanlate import scanlate_tuning

# How far past the already grown lettering mask a glow is followed.
GLOW_REACH_PX = 14
# A glow pixel's hue differs from the sampled glow's by less than this (OpenCV hue, 0..179).
GLOW_HUE_TOLERANCE = 14


def glow_beyond(roi_bgr: np.ndarray, found: np.ndarray, glow_rgb: tuple) -> np.ndarray:
    """The pixels of `roi_bgr` to erase beyond `found` (the grown lettering mask): saturated pixels
    of the sampled glow's hue within GLOW_REACH_PX of it, only those joined to it, so a drawing of the
    same colour that does not touch the lettering's glow is left alone."""
    hsv = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2HSV)
    glow_hue = int(cv2.cvtColor(np.uint8([[glow_rgb[::-1]]]), cv2.COLOR_BGR2HSV)[0, 0, 0])
    hue_gap = np.abs(hsv[:, :, 0].astype(np.int16) - glow_hue)
    hue_gap = np.minimum(hue_gap, 180 - hue_gap)
    tinted = (hsv[:, :, 1] >= scanlate_tuning.HALO_GLOW_MIN_SAT) & (hue_gap <= GLOW_HUE_TOLERANCE)
    reach = cv2.dilate(found.astype(np.uint8), np.ones((2 * GLOW_REACH_PX + 1,) * 2, np.uint8)) > 0
    candidates = tinted & reach & ~found
    count, labels = cv2.connectedComponents((candidates | found).astype(np.uint8), connectivity=8)
    touching = np.zeros(count, bool)
    touching[np.unique(labels[found])] = True
    return candidates & touching[labels]


# A trailing dot (the end of "...") is a small, squarish mark of the lettering's own colour in line with the
# text, within this many px of the box or of the dot before it; a mark taller than this share of the box is art.
DOT_GAP_PX = 16
DOT_MAX_HEIGHT_SHARE = 0.25
DOT_MAX_COUNT = 3
DOT_MIN_AREA_PX = 6
DOT_VALUE_SPREAD = 35   # a dot is about as bright as the strokes (HSV value, 0..255)


def trailing_dots(page_bgr: np.ndarray, box: dict, letters: np.ndarray) -> list:
    """[(x0, y0, x1, y1), ...] in page pixels: the dots of an ellipsis that lie just past the right edge of
    a tight `box`, in the grey of its lettering (the page pixels of the mask `letters`), so the erase
    takes them with the text. Nothing for a mark that touches the edge of what is looked at, which is art
    running on."""
    height, width = page_bgr.shape[:2]
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    x1, y1 = min(width, int(box["x"] + box["w"])), min(height, int(box["y"] + box["h"]))
    reach = min(width, x1 + DOT_MAX_COUNT * 2 * DOT_GAP_PX)
    own = letters[y0:y1, x0:x1]
    if x1 - x0 < 8 or y1 - y0 < 8 or reach <= x1 or int(own.sum()) < scanlate_tuning.HALO_GLOW_MIN_INK_PX:
        return []
    hsv = cv2.cvtColor(page_bgr[y0:y1, x0:reach], cv2.COLOR_BGR2HSV)
    ink_value = float(np.median(hsv[:, :x1 - x0, 2][own]))
    ink = (hsv[:, :, 1] < scanlate_tuning.HALO_GLOW_INK_MAX_SAT) & (np.abs(hsv[:, :, 2].astype(np.int16) - ink_value) <= DOT_VALUE_SPREAD)
    edge = x1 - x0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    limit = DOT_MAX_HEIGHT_SHARE * (y1 - y0)
    found = []
    candidates = sorted((i for i in range(1, count) if stats[i, cv2.CC_STAT_LEFT] >= edge),
                        key=lambda i: stats[i, cv2.CC_STAT_LEFT])
    for i in candidates:
        left, top, w, h, area = (int(v) for v in stats[i])
        if area < DOT_MIN_AREA_PX or max(w, h) > limit or left - edge > DOT_GAP_PX or top <= 0 or top + h >= y1 - y0:
            break
        if left + w >= reach - x0:
            break
        found.append((x0 + left - 2, y0 + top - 2, x0 + left + w + 2, y0 + top + h + 2))
        edge = left + w
        if len(found) == DOT_MAX_COUNT:
            break
    return found
