"""Lettering drawn with a light outline of its own (black strokes in a white rim) on dark or toned art: finding all
of it, rim included, so that none of it stays behind the English."""

from collections.abc import Iterator

import numpy as np

_STROKE_LEVEL = 110  # a stroke is at least this dark
_READING_LEVEL = 165  # so is a reading beside it, whose thin strokes are blurred into their rim
_READING_RIM_LEVEL = 210  # the grain of a toned wall has such strokes too, but no white round them
_RIM_LEVEL = 180  # the mean of the pixels round a stroke that is in a rim; a screen's dots have a greyer one
_RIM_MAX_PX = 14
_RIM_MAX_SIZE = 0.4  # of a letter
_RIM_SOFT_PX = 2  # its blurred edge, which a saved picture spreads
_MIN_STROKE_PX = 8
_GROUND_GAP_PX = 6  # beyond the rim: past the frame line of a sign board, whose paper lies round its letters like a rim
_GROUND_RING_PX = 8  # from there: what the lettering was drawn on
_GROUND_LIGHT_SHARE = 0.55  # of it; on lighter ground the "rim" is the paper itself
_AGREED_SHARE = 0.5  # of a stroke, and of all of them, that the text mask has found too
# A letter the mask missed is about as big as the ones it found; smaller marks are specks of the art unless
# they lie at a found letter, as its dots do.
_DOT_GAP_PX = 4
_READING_MAX_SIZE = 0.6
_MISSED_MIN_SIZE = 0.4
_MISSED_MAX_SIZE = 1.5
_EXPLAINED_SHARE = 0.75  # of the text mask in the box, that the strokes and their rim cover
_PAPER_SOLIDITY = 0.85  # of its convex outline that the light round some letters fills: a balloon or a sign board
_PAPER_MIN_SIZE = 3  # letters across; two whose rims meet can be as solid
_MARGIN_SHARE = 0.25  # of the box's shorter side: a tight box cuts the rim and the last letter


def _strokes(gray: np.ndarray, level: int, rim_level: int) -> Iterator[np.ndarray]:
    """Index arrays (rows, columns) of each dark mark of `gray` that lies in a light rim on every side."""
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats((gray < level).astype(np.uint8), connectivity=4)
    h, w = gray.shape
    for i in range(1, count):
        x, y, bw, bh, area = (int(v) for v in stats[i])
        # What runs to the edge of the area is the ground or a drawing.
        if area < _MIN_STROKE_PX or x == 0 or y == 0 or x + bw == w or y + bh == h:
            continue
        part = np.s_[max(0, y - 3):y + bh + 3, max(0, x - 3):x + bw + 3]
        mark = (labels[part] == i).astype(np.uint8)
        near = cv2.dilate(mark, np.ones((3, 3), np.uint8))
        ring = (cv2.dilate(near, np.ones((5, 5), np.uint8)) > 0) & (near == 0) & (labels[part] == 0)
        if ring.any() and float(gray[part][ring].mean()) >= rim_level:
            rows, columns = np.nonzero(mark)
            yield np.stack((rows + part[0].start, columns + part[1].start))


def _length(mark) -> int:
    return max(int(np.ptp(mark[0])), int(np.ptp(mark[1]))) + 1


def _paper_under(strokes: np.ndarray, light: np.ndarray, size: float) -> np.ndarray:
    """The paper that some of the `strokes` stand on: a small balloon or a sign board, which is as `light` round its
    letters as a rim but does not follow them. Round a single letter of `size` a rim is as solid as paper."""
    import cv2

    _, labels = cv2.connectedComponents(light.astype(np.uint8), connectivity=4)
    paper = np.zeros(strokes.shape, np.uint8)
    for i in np.unique(labels[strokes]):
        edges, _ = cv2.findContours((labels == i).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        edge = max(edges, key=cv2.contourArea)
        hull = cv2.contourArea(cv2.convexHull(edge))
        if hull > (_PAPER_MIN_SIZE * size) ** 2 and cv2.contourArea(edge) >= _PAPER_SOLIDITY * hull:
            cv2.drawContours(paper, [edge], -1, 1, -1)
    return paper > 0


def _rim_width(light: np.ndarray, away: np.ndarray, most: int) -> int:
    """How far from the strokes the rim goes, up to `most`: `light` by the distance `away` from them. It ends where
    the light has dropped halfway to what the ground farther out has."""
    ground = (away > most + _GROUND_GAP_PX) & (away <= most + _GROUND_GAP_PX + _GROUND_RING_PX)
    halfway = (1 + (float(light[ground].mean()) if ground.any() else 0.0)) / 2
    width = 0
    for d in range(1, most + 1):
        at = (away > d - 0.5) & (away <= d + 0.5)
        if d > 1 and (not at.any() or float(light[at].mean()) < halfway):
            break
        width = d
    return width


def outlined_letters(page: np.ndarray, box: dict, page_mask: np.ndarray) -> np.ndarray | None:
    """Page-sized mask of the lettering of `box` with its rim, or None when it is not lettering with a rim of
    its own. `page_mask`: the page's text mask, which takes only parts of the rim and can miss a letter."""
    import cv2

    h, w = page.shape[:2]
    margin = max(_RIM_MAX_PX, round(_MARGIN_SHARE * min(box["w"], box["h"])))
    area = np.s_[max(0, int(box["y"]) - margin):min(h, int(box["y"] + box["h"]) + margin),
                 max(0, int(box["x"]) - margin):min(w, int(box["x"] + box["w"]) + margin)]
    own = page_mask[area]
    if not own.any():
        return None
    top, left = int(box["y"]) - area[0].start, int(box["x"]) - area[1].start
    found = _with_rim(cv2.cvtColor(page[area], cv2.COLOR_BGR2GRAY), own,
                      (left, top, left + int(box["w"]), top + int(box["h"])))
    if found is None:
        return None
    out = np.zeros((h, w), bool)
    out[area] = found
    return out


def may_have_rim(box: dict) -> bool:
    """Whether the text of `box` stands on the picture. A sound effect's drawn letters are hollow or shaded and a
    small balloon's paper lies close round its letters: both read as a rim where there is none."""
    return box.get("kind") in ("sign", "caption") or box.get("kind_rule") in ("light", "fallback")


def erase(page: np.ndarray, box: dict, page_mask: np.ndarray) -> bool:
    """Paints out the lettering of `box` in `page` (BGR, in place) together with its rim. False, with nothing
    changed, when it has none or the art model can't draw the ground: the caller's own erase goes on."""
    from scanlate.scanlate_lama import lama_ml_weights_cached
    from scanlate.scanlate_text_mask import _model_fill, fill_flat_ground_round

    found = outlined_letters(page, box, page_mask) if may_have_rim(box) and lama_ml_weights_cached() else None
    if found is None:
        return False
    drawn = page.copy()
    rest = fill_flat_ground_round(drawn, found.astype(np.uint8) * 255)
    if rest.any():
        try:
            drawn = _model_fill(drawn, drawn, rest, 0, 0)
        except Exception:
            return False
    page[found] = drawn[found]
    return True


def _with_rim(gray: np.ndarray, own: np.ndarray, box: tuple) -> np.ndarray | None:
    import cv2

    def away_from(marks: np.ndarray) -> np.ndarray:
        return cv2.distanceTransform((~marks).astype(np.uint8), cv2.DIST_L2, 5)

    def in_box(level: int, rim_level: int) -> list:
        # The margin round the box is there for a letter it cuts; a mark wholly outside is another text's or the art's.
        return [m for m in _strokes(gray, level, rim_level)
                if m[0].min() < y1 and m[0].max() >= y0 and m[1].min() < x1 and m[1].max() >= x0]

    x0, y0, x1, y1 = box
    marks = in_box(_STROKE_LEVEL, _RIM_LEVEL)
    known = [m for m in marks if float(own[m[0], m[1]].mean()) >= _AGREED_SHARE]
    if not known:
        return None
    strokes = np.zeros(gray.shape, bool)
    for rows, columns in known:
        strokes[rows, columns] = True
    sure, size = strokes.copy(), float(np.median([_length(m) for m in known]))
    away, deep = away_from(strokes), cv2.distanceTransform((gray < _STROKE_LEVEL).astype(np.uint8), cv2.DIST_L2, 5)
    thickest = float(deep[strokes].max()) + 1
    for rows, columns in marks:
        length = _length((rows, columns))
        near = _DOT_GAP_PX if length < _MISSED_MIN_SIZE * size else size
        if length <= _MISSED_MAX_SIZE * size and deep[rows, columns].max() <= thickest \
                and float(away[rows, columns].min()) <= near:
            strokes[rows, columns] = True
    light = gray >= _RIM_LEVEL
    paper = _paper_under(strokes, light | (away_from(strokes) <= 1.5), size)
    sure, strokes = sure & ~paper, strokes & ~paper
    if not strokes.any():
        return None
    away = away_from(strokes)
    rim = _rim_width(light, away, min(_RIM_MAX_PX, round(_RIM_MAX_SIZE * size)))
    found = away <= rim + _RIM_SOFT_PX
    if paper.any():                               # a small balloon in the same box keeps its paper and its outline
        found = (found & ~paper) | (paper & (away_from(paper & ~light) <= _RIM_SOFT_PX + 1))
    beyond = (away > rim + _GROUND_GAP_PX) & (away <= rim + _GROUND_GAP_PX + _GROUND_RING_PX)
    inside = np.zeros_like(own)
    here = np.s_[max(0, y0):y1, max(0, x0):x1]
    inside[here] = own[here]
    if rim < 2 or int(sure.sum()) < _AGREED_SHARE * int(strokes.sum()) or not beyond.any() \
            or float(light[beyond].mean()) > _GROUND_LIGHT_SHARE \
            or not inside.any() or float(found[inside].mean()) < _EXPLAINED_SHARE:
        return None
    readings = np.zeros_like(strokes)
    for rows, columns in in_box(_READING_LEVEL, _READING_RIM_LEVEL):
        if _length((rows, columns)) <= _READING_MAX_SIZE * size and 0 < float(away[rows, columns].min()) <= 2 * rim + 1:
            readings[rows, columns] = True
    # What else the mask found here goes as well: a reading too thin to have a stroke left.
    for more, reach in ((readings, rim + 2 * _RIM_SOFT_PX), (inside & ~found, rim)):
        if more.any():
            found = found | (away_from(more) <= reach)
    return found
