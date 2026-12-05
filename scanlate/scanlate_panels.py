"""Comic panels and slicing a long webtoon strip into pages."""

from scanlate import scanlate_tuning
from scanlate.scanlate_page_decode import page_bgr


def detect_panels(image_path: str, min_panel_frac: float = 0.02, image=None):
    """
    Finds comic panels by looking for the gutters (whitespace channels)
    between them. Returns boxes in reading order.

    Useful for two things: translating only the panels you're actually
    looking at, and giving the translator panel-level context instead of
    a flat list of bubbles with no sense of which are in the same beat.
    `image`: the page already decoded as BGR (see page_bgr()).
    """
    import cv2
    import numpy as np

    img = page_bgr(image_path, image)
    if img is None:
        raise ValueError(f"Could not read image: {image_path}")
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    # Panels are bounded by dark borders on a light page (or vice versa);
    # inverting and closing turns panel interiors into solid blobs. Gutters
    # are the paper's own shade, which on a scan or a yellowed page sits well
    # under pure white: a fixed cut at 240 made the whole page one panel.
    edge = max(2, min(h, w) // 50)
    paper = float(np.median(np.concatenate([gray[:edge].ravel(), gray[-edge:].ravel(),
                                            gray[:, :edge].ravel(), gray[:, -edge:].ravel()])))
    cut = min(240.0, paper - scanlate_tuning.PANEL_PAPER_MARGIN)
    # A median blur first: scan noise in a gutter would otherwise close it up.
    _, thresh = cv2.threshold(cv2.medianBlur(gray, 5), cut, 255, cv2.THRESH_BINARY_INV)
    closed = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8), iterations=2)
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    total_area = h * w
    panels = []
    for c in contours:
        x, y, pw, ph = cv2.boundingRect(c)
        if (pw * ph) < total_area * min_panel_frac:
            continue
        if pw < w * 0.1 or ph < h * 0.03:
            continue
        panels.append({"x": x, "y": y, "w": pw, "h": ph})

    # Manga reading order: top-to-bottom, then right-to-left within a row.
    panels.sort(key=lambda p: (p["y"] // max(int(h * 0.08), 1), -p["x"]))
    return panels


_MAX_WEBTOON_SLICES = 200
_MIN_TAIL_MARGIN_PX = 60


class StripTooLong(ValueError):
    """A strip that would need more than _MAX_WEBTOON_SLICES slices."""


def split_webtoon_strip(image_path: str, target_height: int = 1600, overlap: int = 100):
    """
    Webtoons are single continuous vertical strips, often 10,000+ pixels
    tall. Treating one as a "page" breaks bubble detection (everything
    is tiny relative to the canvas) and blows past image size limits.

    This slices the strip at whitespace gaps near the target height, so
    cuts land between panels rather than through artwork. `overlap`
    keeps a small band shared between adjacent slices so a bubble
    straddling a cut isn't lost.

    Returns a list of {"y_start", "y_end", "index"} describing the
    slices, without writing files -- the caller decides what to save.
    """
    import cv2
    import numpy as np

    img = cv2.imread(image_path)
    if img is None:
        raise ValueError(f"Could not read image: {image_path}")
    h, w = img.shape[:2]
    if h <= target_height:
        return [{"y_start": 0, "y_end": h, "index": 0}]

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    # A row is "empty" if it's nearly uniform -- that's a gutter.
    row_std = gray.std(axis=1)
    empty_rows = row_std < 6

    slices = []
    y = 0
    idx = 0
    while y < h:
        ideal_end = min(y + target_height, h)
        if ideal_end >= h:
            slices.append({"y_start": y, "y_end": h, "index": idx})
            break
        # Search a window around the ideal cut for the emptiest row.
        search_lo = max(y + int(target_height * 0.6), 0)
        search_hi = min(y + int(target_height * 1.25), h - 1)
        window = empty_rows[search_lo:search_hi]
        cut = ideal_end
        at_gutter = bool(window.any())
        if window.any():
            empty_idxs = np.flatnonzero(window)
            # prefer the empty row closest to the ideal cut point
            cut = search_lo + int(empty_idxs[np.argmin(np.abs(
                (empty_idxs + search_lo) - ideal_end))])
        if h - cut <= overlap + min(_MIN_TAIL_MARGIN_PX, target_height // 4):
            # A tail this short would be a page of just the overlap band.
            slices.append({"y_start": y, "y_end": h, "index": idx})
            break
        slices.append({"y_start": y, "y_end": cut, "index": idx})
        # No lettering crosses a gutter row, so nothing is split there; sharing a
        # band would only show the bubble above the cut twice, the second time
        # clipped, and OCR reads that clipped copy as junk. The band is kept for
        # a cut that had to be made through artwork.
        y = cut if (overlap == 0 or at_gutter) else max(cut - overlap, y + 1)
        idx += 1
        if idx >= _MAX_WEBTOON_SLICES:
            # Stopping here would silently drop the rest of the strip.
            raise StripTooLong(f"This strip needs more than {_MAX_WEBTOON_SLICES} slices; "
                             "split it into shorter images before importing it.")
    return slices


# A re-cut of a strip already stored as pages keeps every cut in a gutter: a balloon cut by the
# previous site's slicing is what this repairs, so it must not be cut again.
_RECUT_MIN_TAIL_PX = 400
# A gap this tall between drawings is a panel gutter; a shorter flat band is often the space between
# two lines of one caption, which a cut must not fall in while a real gutter is within reach.
_RECUT_WIDE_GUTTER_PX = 24
_RECUT_INK_SMOOTH_PX = 9
# Between a true gutter and a forced cut: a flat band (sky, tone, paper) is a fair place to cut even
# though it is not one flat grey, but a few rows of it can be a gap inside a drawing.
_RECUT_CALM_MIN_PX = 8
# More than any row's ink share (at most 1), so a row inside a known region loses to every other.
_RECUT_AVOID_COST = 10.0


def _runs(flags):
    """(start, end) of each run of True in `flags`."""
    import numpy as np
    padded = np.concatenate(([False], np.asarray(flags, dtype=bool), [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def _gutter_cut(empty_rows, lo: int, hi: int, ideal: int, minimum: int):
    """The middle of the empty run of at least `minimum` rows in [lo, hi) nearest `ideal`, or None."""
    found = [(max(a, lo) + min(b, hi)) // 2 for a, b in _runs(empty_rows)
             if b > lo and a < hi and b - a >= minimum]
    return min(found, key=lambda y: abs(y - ideal)) if found else None


def gutter_cuts(empty_rows, target_height: int = 1600, max_height: int = 3200, ink=None, avoid=None, calm=None):
    """([(y_start, y_end), ...], forced) cutting a strip whose rows `empty_rows` (a bool per row:
    nothing drawn) into pages near `target_height`, every cut on an empty row, a tall gutter in
    preference to a thin one. The search runs on past the usual window, up to `max_height`, before a
    cut is forced; a forced cut falls on the row with the least `ink` (a float per row, how much is
    drawn there) rather than at a fixed height, and not inside `avoid` (a bool per row: a region
    already read there, such as a balloon, which also hides its rows from the gutters) while any other row will do. `calm` (a bool per row: a
    flat but not blank band) is tried after the gutters and before a cut is forced. `forced` counts them. No overlap: a cut in a gutter
    crosses no lettering."""
    import numpy as np

    empty_rows = np.asarray(empty_rows, dtype=bool)
    h = len(empty_rows)
    calm_rows = None
    if avoid is not None:
        # A blank-looking row inside a balloon already read (its white interior between two lines) is no gutter.
        empty_rows = empty_rows & ~np.asarray(avoid, dtype=bool)
    if calm is not None:
        calm_rows = np.asarray(calm, dtype=bool)
        if avoid is not None:
            calm_rows = calm_rows & ~np.asarray(avoid, dtype=bool)
    slices, forced, y = [], 0, 0
    while True:
        lo = y + int(target_height * 0.6)
        hi = min(y + int(target_height * 1.25), h - _RECUT_MIN_TAIL_PX)
        if hi <= lo:
            slices.append((y, h))
            return slices, forced
        ideal = y + target_height
        far = min(y + max_height, h - _RECUT_MIN_TAIL_PX)
        cut = None
        # The usual window is tried with every kind of place before the search runs on towards
        # max_height, so a page grows tall only when nothing nearer will do.
        for end in (hi, far):
            for rows, minimum in ((empty_rows, _RECUT_WIDE_GUTTER_PX), (calm_rows, _RECUT_CALM_MIN_PX), (empty_rows, 1)):
                if cut is None and rows is not None:
                    cut = _gutter_cut(rows, lo, end, ideal, minimum)
        if cut is None:
            forced += 1
            if ink is not None and far > lo:
                kernel = np.ones(_RECUT_INK_SMOOTH_PX) / _RECUT_INK_SMOOTH_PX
                cost = np.asarray(ink, dtype=float)[lo:far]
                if avoid is not None:
                    cost = cost + _RECUT_AVOID_COST * np.asarray(avoid, dtype=float)[lo:far]
                smooth = np.convolve(cost, kernel, mode="same")
                cut = lo + int(np.argmin(smooth + 1e-6 * np.abs(np.arange(lo, far) - ideal)))
            else:
                cut = min(ideal, hi)
        slices.append((y, cut))
        y = cut
