"""Decides, from pixels alone, whether a guessed text region can hold text, before OCR is spent on it."""

import numpy as np

from scanlate import scanlate_tuning

# The rules by which scanlate_balloons.decide_kind only guesses what a region is.
_GUESS_RULES = ("fallback", "blends", "unsure_no_balloon", "too_large")
# Where between its darkest and lightest pixels a crop is also cut into ink and ground. One cut is not
# enough: lettering on hatching or on a drawing joins up with it at some and stands clear at others.
_CUTS = (0.2, 0.35, 0.5, 0.65, 0.8)


def is_wrong_guess(gray, region: dict) -> bool:
    """True for a region the classifier only guessed at, on a box the detector was not sure of either, that
    cannot hold text."""
    return (region.get("kind_rule") in _GUESS_RULES
            and (region.get("confidence") or 0.0) < scanlate_tuning.GUESS_MAX_CONFIDENCE
            and region["kind_confidence"] <= scanlate_tuning.GUESS_MAX_CONFIDENCE
            and not looks_like_text(gray, region))


def looks_like_text(gray, box: dict) -> bool:
    """Whether `box` can hold lettering. Real text must never be turned away, so one part built like a
    letter at any cut is enough, and so is a crop too small to judge."""
    import cv2
    t = scanlate_tuning
    height, width = gray.shape[:2]
    crop = gray[max(0, box["y"]):min(height, box["y"] + box["h"]), max(0, box["x"]):min(width, box["x"] + box["w"])]
    if min(crop.shape) < t.TEXT_GATE_MIN_SIDE:
        return True
    # Not the extremes, which one speck sets; nor further in, where a short word in a wide box has no share.
    darkest, lightest = (float(v) for v in np.percentile(crop, (0.5, 99.5)))
    otsu = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0]
    for cut in (otsu, *(darkest + (lightest - darkest) * share for share in _CUTS)):
        for ink in (crop <= cut, crop > cut):
            if not t.TEXT_GATE_MIN_INK <= ink.mean() <= t.TEXT_GATE_MAX_INK:
                continue
            stroke, bend = _build_of_parts(ink.astype(np.uint8))
            width_fits = (stroke >= t.TEXT_GATE_MIN_STROKE) & (stroke <= t.TEXT_GATE_MAX_STROKE)
            few = 2 <= len(stroke) <= t.TEXT_GATE_FEW_PARTS and width_fits.all()
            if few or (width_fits & (bend >= t.TEXT_GATE_MIN_BEND)).any():
                return True
    return False


def _build_of_parts(ink) -> tuple:
    """For each connected part of `ink` that is not a speck: the width of its stroke over its longer side,
    and the length of its stroke over its diagonal (a straight line is 1, a letter bends or branches)."""
    import cv2
    n, labels, stats, _centres = cv2.connectedComponentsWithStats(ink, connectivity=8)
    if n < 2:
        return np.zeros(0), np.zeros(0)
    w, h, area = (stats[1:, column].astype(float)
                  for column in (cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT, cv2.CC_STAT_AREA))
    depth = cv2.distanceTransform(ink, cv2.DIST_L2, 5)
    # A line n pixels wide has a mean depth of about (n + 2) / 4.
    stroke = np.maximum(1.0, 4 * np.bincount(labels.ravel(), weights=depth.ravel(), minlength=n)[1:] / area - 2)
    kept = np.maximum(w, h) >= scanlate_tuning.TEXT_GATE_MIN_PART
    return (stroke / np.maximum(w, h))[kept], (area / stroke / np.hypot(w, h))[kept]
