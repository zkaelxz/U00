"""The room a text may fill, once the page is erased: off the drawings in its balloon, and out over blank paper."""
import numpy as np

from scanlate import scanlate_tuning as t


def clear_of_drawings(gray, b: dict, mask):
    """`mask`, a balloon's room, without the small drawings in it (a face beside the speech). `gray` is the page
    after the erase, so what still stands out from the paper is no lettering."""
    import cv2

    y0, x0 = max(0, b["y"]), max(0, b["x"])
    area = gray[y0:b["y"] + b["h"], x0:b["x"] + b["w"]]
    if area.shape != mask.shape or not mask.any():
        return mask
    ink = mask & (np.abs(area.astype(int) - int(np.median(area[mask]))) > t.BALLOON_DRAWING_CONTRAST)
    stats = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)[2][1:]
    clear, gap = mask.copy(), t.BALLOON_DRAWING_GAP_PX
    for x, y, w, h, size in stats:
        if min(w, h) >= t.BALLOON_DRAWING_MIN_PX and size >= t.BALLOON_DRAWING_MIN_FILL * w * h:
            clear[max(0, y - gap):y + h + gap, max(0, x - gap):x + w + gap] = False
    return clear if clear.sum() >= t.BALLOON_DRAWING_MIN_ROOM * mask.sum() else mask


def on_blank_paper(gray, b: dict, mask, others: list) -> list:
    """The (box, mask) pairs that floating lettering `b` may use, grown over the blank paper round it: the finder
    draws that box tight round the original's letters, which English seldom fits. `gray` is the page after the
    erase. Each stops short of any drawing or outline, and of the boxes in `others`. A column of letters also
    gets a pair for its middle, top and bottom half, and a long one for its top and bottom third, which can
    grow where a drawing lies beside the rest."""
    import cv2

    left, top, right, bottom = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
    here = np.s_[top:bottom, left:right]
    if left < 0 or top < 0 or gray[here].shape != mask.shape or not mask.any():
        return []
    blank = np.abs(gray.astype(int) - int(np.median(gray[here][mask]))) <= t.FLOATING_ROOM_PAPER_SPREAD
    blank |= _stray_specks(~blank)
    for o in others:
        blank[max(0, o["y"]):max(0, o["y"] + o["h"]), max(0, o["x"]):max(0, o["x"] + o["w"])] = False
    # The margin that `mask` keeps to the edge of the box would part the new room from the old.
    size = 2 * t.TYPESET_OUTLINE_MARGIN_PX + 1
    clear = cv2.erode(blank.astype(np.uint8), np.ones((size, size), np.uint8)) > 0
    clear[here] |= mask
    half, third = b["h"] // 2, b["h"] // 3
    bands = [(top, bottom)]
    if b["h"] >= t.FLOATING_ROOM_COLUMN * b["w"]:
        bands += [(top + half // 2, top + half // 2 + half), (top, top + half), (bottom - half, bottom)]
    if b["h"] >= t.FLOATING_ROOM_LONG_COLUMN * b["w"]:
        bands += [(top, top + third), (bottom - third, bottom)]
    found = []
    for y0, y1 in bands:
        x0, y0, x1, y1 = _grown_over(blank, left, y0, right, y1, int(t.FLOATING_ROOM_MAX_SHARE * max(b["w"], b["h"])))
        # A part of a guessed outline helps even when it can't grow: the rest of it is drawn on.
        if x1 - x0 > b["w"] or y1 - y0 > b["h"] or y1 - y0 < b["h"] and is_guessed_outline(b):
            found.append(({**b, "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}, clear[y0:y1, x0:x1]))
    return found


def _stray_specks(marks):
    """The few single specks of `marks` that the erase leaves on blank paper; the dots of a screen are many."""
    import cv2

    labels, stats = cv2.connectedComponentsWithStats(marks.astype(np.uint8), connectivity=8)[1:3]
    small = stats[:, cv2.CC_STAT_AREA] <= t.FLOATING_ROOM_SPECK_PX
    small[0] = False
    specks = small[labels]
    near = cv2.blur(specks.astype(np.float32), (t.FLOATING_ROOM_SPECK_VIEW_PX,) * 2)
    return specks & (near <= t.FLOATING_ROOM_SPECK_SHARE)


def is_guessed_outline(b: dict) -> bool:
    """Whether the balloon `b` was only guessed from the picture. That is as often the art round floating text,
    which got the scraps of room between the lines of a drawing."""
    return b.get("kind_confidence") == t.GUESSED_OUTLINE_CONFIDENCE


def is_column_over_art(b: dict) -> bool:
    """Whether `b` is one long column of letters drawn on the picture, which English fits only at its smallest."""
    on_art = b.get("own_rim") or b.get("kind_confidence") == t.ON_ART_SIGN_CONFIDENCE
    return bool(b.get("kind") == "sign" and on_art) and not b.get("locked") \
        and b["h"] >= t.FLOATING_ROOM_LONG_COLUMN * b["w"]


def widened(b: dict, page_width: int) -> dict:
    """The box `b` with more of the picture on both sides, as far as the page goes."""
    more = int(t.FLOATING_COLUMN_WIDER * b["w"])
    x0, x1 = max(0, b["x"] - more), min(page_width, b["x"] + b["w"] + more)
    return {**b, "x": x0, "w": x1 - x0}


def beside(b: dict, others: list) -> dict | None:
    """The box `b` cut back on the side where it loses least, once for each of `others` it overlaps. None when
    less than FLOATING_BOX_MIN_SHARE of its width or height is left."""
    x0, y0, x1, y1 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
    for o in others:
        ox0, oy0, ox1, oy1 = o["x"], o["y"], o["x"] + o["w"], o["y"] + o["h"]
        if min(x1, ox1) > max(x0, ox0) and min(y1, oy1) > max(y0, oy0):
            x0, y0, x1, y1 = max(((ox1, y0, x1, y1), (x0, y0, ox0, y1), (x0, oy1, x1, y1), (x0, y0, x1, oy0)),
                                 key=lambda c: max(0, c[2] - c[0]) * max(0, c[3] - c[1]))
    if min((x1 - x0) / b["w"], (y1 - y0) / b["h"]) < t.FLOATING_BOX_MIN_SHARE:
        return None
    return {**b, "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


def _grown_over(blank, left: int, top: int, right: int, bottom: int, most: int) -> tuple:
    """The area grown over `blank` by up to `most` px on each side, short of anything that is not."""
    step, ahead = t.FLOATING_ROOM_STEP_PX, t.FLOATING_ROOM_STEP_PX + t.TYPESET_OUTLINE_MARGIN_PX
    x0, y0, x1, y1 = left, top, right, bottom
    grown = True
    while grown:
        grown = False
        if left - x0 + step <= most and x0 >= ahead and blank[y0:y1, x0 - ahead:x0].all():
            x0, grown = x0 - step, True
        if x1 - right + step <= most and x1 + ahead <= blank.shape[1] and blank[y0:y1, x1:x1 + ahead].all():
            x1, grown = x1 + step, True
        if top - y0 + step <= most and y0 >= ahead and blank[y0 - ahead:y0, x0:x1].all():
            y0, grown = y0 - step, True
        if y1 - bottom + step <= most and y1 + ahead <= blank.shape[0] and blank[y1:y1 + ahead, x0:x1].all():
            y1, grown = y1 + step, True
    return x0, y0, x1, y1
