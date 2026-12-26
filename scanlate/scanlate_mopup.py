"""Paints out what an erase left of a region's lettering (ghosts, specks, inpaint blots) where the ground is flat."""
import numpy as np

from scanlate import scanlate_tuning


def box_pixels(page, box: dict):
    """A copy of the page's pixels under `box`, taken before the erase so clean() can tell where it worked."""
    h, w = page.shape[:2]
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    return page[y0:min(h, int(box["y"]) + int(box["h"])), x0:min(w, int(box["x"]) + int(box["w"]))].copy()


def clean(page, box: dict, before, inside=None) -> int:
    """Paints the leftovers inside `box` of `page` (BGR, in place) with the ground's own colour and
    returns how many pixels it painted. `before` is box_pixels() from before the erase: only leftovers
    within MOPUP_REACH_PX of what the erase changed are painted, so the page beyond a balloon in the box's
    corners is never taken for a ghost. `inside`, when it has the box's shape, limits the clean-up to a
    balloon's inside. Nothing is touched unless the ground is flat: a gradient, screentone or art would
    be smeared by a flat fill."""
    import cv2

    t = scanlate_tuning
    h, w = page.shape[:2]
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    x1, y1 = min(w, int(box["x"]) + int(box["w"])), min(h, int(box["y"]) + int(box["h"]))
    if x1 <= x0 or y1 <= y0:
        return 0
    roi = page[y0:y1, x0:x1]
    if before is None or before.shape != roi.shape:
        return 0
    area = np.ones(roi.shape[:2], bool)
    if inside is not None and np.shape(inside) == (int(box["h"]), int(box["w"])) \
            and (x0, y0) == (int(box["x"]), int(box["y"])):
        area = np.asarray(inside, bool)[:roi.shape[0], :roi.shape[1]]
    if int(area.sum()) < t.MOPUP_MIN_AREA_PX:
        return 0
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float32)
    worked = (before != roi).any(axis=2)
    if not worked.any():
        return 0
    near = cv2.dilate(worked.astype(np.uint8), np.ones((2 * t.MOPUP_REACH_PX + 1,) * 2, np.uint8)) > 0
    off_ground = (np.abs(gray - float(np.median(gray[area]))) > t.MOPUP_DEVIATION) & area
    # Judged on everything in the area that is off the ground, not only what is near the erase: the page
    # beyond a balloon or a picture in the box is large, and then nothing here is a ghost.
    if not off_ground.any() or off_ground.sum() > t.MOPUP_MAX_SHARE * area.sum():
        return 0
    count, labels, stats, _centres = cv2.connectedComponentsWithStats(off_ground.astype(np.uint8), connectivity=8)
    if stats[1:, cv2.CC_STAT_AREA].max() > t.MOPUP_MAX_PATCH_SHARE * area.sum():
        return 0
    # A patch reaching the box edge goes on beyond it (the page outside a balloon, a picture): not a ghost.
    border = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    # A mark the erase left as it was is a drawing (a balloon's outline, a line behind the lettering) unless
    # it is small for the area, clear of its edge and mostly beside the erase, which is lettering the erase missed.
    longest = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT])
    edge = np.unique(labels[cv2.erode(area.astype(np.uint8), np.ones((3, 3), np.uint8), borderValue=1) == 0])
    drawn = longest > max(t.MOPUP_SPECK_PX, t.MOPUP_SPECK_SHARE * min(area.shape))
    drawn[edge] = True
    drawn |= np.bincount(labels[near].astype(np.intp), minlength=count) < t.MOPUP_BESIDE_SHARE * stats[:, cv2.CC_STAT_AREA]
    changed = np.bincount(labels[worked].astype(np.intp), minlength=count)
    untouched = changed < 0.5 * stats[:, cv2.CC_STAT_AREA]
    drawn &= untouched
    # A missed letter goes whole, also the end of it that is out of reach.
    left = off_ground & (near | untouched[labels]) & ~np.isin(labels, border[border > 0]) & ~drawn[labels]
    if not left.any():
        return 0
    grown = cv2.dilate(left.astype(np.uint8), np.ones((2 * t.MOPUP_GROW_PX + 1,) * 2, np.uint8)) > 0
    grown &= area
    ground = ~grown & area
    if not ground.any():
        return 0
    colour = np.median(roi[ground], axis=0)
    alpha = cv2.GaussianBlur(grown.astype(np.float32), (0, 0), 1.0)[..., None] * area[..., None]
    roi[:] = (roi * (1 - alpha) + colour * alpha).astype(roi.dtype)
    return int(grown.sum())
