"""Paints out the areas a person brushed over in the comic editor (Remove brush), after the automatic erase."""
import numpy as np

# Bounds what one page's saved strokes, and so every render of it, can grow to, whatever a client sends.
MAX_STROKES_PER_PAGE = 300
MAX_POINTS_PER_STROKE = 400
MIN_RADIUS_PX, MAX_RADIUS_PX = 1, 200
# The model repaints from the pixels the mask leaves clear; a crop cut tight round a mark has few.
_CONTEXT_PX = 32


def stroke_mask(shape, strokes: list):
    """uint8 mask (255 where brushed) of `strokes`, each {"r": radius, "p": [[x, y], ...]} in page pixels."""
    import cv2
    mask = np.zeros(shape[:2], np.uint8)
    for stroke in strokes:
        r = int(stroke["r"])
        pts = np.array(stroke["p"], np.int32).reshape(-1, 1, 2)
        if len(pts) > 1:
            cv2.polylines(mask, [pts], False, 255, 2 * r + 1, cv2.LINE_8)
        for x, y in pts.reshape(-1, 2):
            cv2.circle(mask, (int(x), int(y)), r, 255, -1)
    return mask


def _runs(strokes: list):
    """Consecutive strokes of one kind, in the order they were brushed, as (is_restore, strokes)."""
    runs: list = []
    for stroke in strokes:
        restore = stroke.get("m") == "restore"
        if runs and runs[-1][0] == restore:
            runs[-1][1].append(stroke)
        else:
            runs.append((restore, [stroke]))
    return runs


def copy_for_restore(page, strokes: list | None):
    """A copy of the untouched page when any stroke restores, else None (no copy cost for most pages)."""
    return page.copy() if any(m.get("m") == "restore" for m in strokes or []) else None


def apply_strokes(page, strokes: list, original=None) -> bool:
    """Applies the brushed strokes in order: erase runs through `paint_out`, restore runs copy the
    matching pixels of `original` (the page as downloaded, same size) back. Order matters so a
    restore can be brushed over a bad erase, and an erase over a restore. Returns paint_out's flag
    (False when any erase fell back to OpenCV). Restore strokes are ignored without an `original`."""
    clean = True
    for restore, run in _runs(strokes):
        if not restore:
            clean = paint_out(page, run) and clean
        elif original is not None and original.shape == page.shape:
            mask = stroke_mask(page.shape, run) > 0
            page[mask] = original[mask]
    return clean


def paint_out(page, strokes: list) -> bool:
    """Repaints the brushed pixels of `page` (a BGR array, changed in place), one crop per separate
    mark so a stroke far from another never costs a page-sized model call. Returns False when OpenCV
    painted any of it (the model is missing, failed or the mark was too large for it): the result is
    plainer, and the caller shows a note. Nothing is raised."""
    import cv2
    from scanlate.scanlate_inpaint import _resolve_inpaint_backend
    mask = stroke_mask(page.shape, strokes)
    if not mask.any():
        return True
    model_usable = _resolve_inpaint_backend("auto") == "ml"
    all_by_model = model_usable
    # Strokes a few pixels apart are one mark to the model, which needs the clear pixels between them.
    joined = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_CONTEXT_PX, _CONTEXT_PX)))
    found = cv2.connectedComponentsWithStats(joined, connectivity=8)
    count, stats = found[0], found[2]
    h, w = page.shape[:2]
    for i in range(1, count):
        x, y, bw, bh = (int(v) for v in stats[i, :4])
        x0, y0 = max(0, x - _CONTEXT_PX), max(0, y - _CONTEXT_PX)
        x1, y1 = min(w, x + bw + _CONTEXT_PX), min(h, y + bh + _CONTEXT_PX)
        roi, roi_mask = page[y0:y1, x0:x1], mask[y0:y1, x0:x1]
        if not roi_mask.any():
            continue
        if model_usable:
            try:
                from scanlate.scanlate_lama import _run_ml_inpaint
                painted = _run_ml_inpaint(roi, roi_mask, allow_download=False)
                roi[roi_mask > 0] = painted[roi_mask > 0]
                continue
            except ValueError:
                pass  # too large for the model: OpenCV for this mark only
            except Exception:
                model_usable = False
        all_by_model = False
        roi[:] = cv2.inpaint(roi, roi_mask, 5, cv2.INPAINT_TELEA)
    return all_by_model
