"""Owns the extra erase for the coloured glow that hugs a caption's light lettering: the model marks only the strokes, so the glow would be left behind the English."""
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
