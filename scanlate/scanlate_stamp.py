"""
scanlate_stamp.py -- learns a site's repeating page stamp from one chapter and erases it from the pages that show it.

A reader site overlays the same translucent mark (a logo or mascot) at one of nine fixed
positions on most pages. Pages whose stamp can't be proven are returned untouched, and on a
stamped page only pixels inside the stamp's own shape may change, so the art is never repainted.
"""

import threading
from collections.abc import Callable, Sequence

import cv2
import numpy as np

from scanlate import scanlate_stamp_fixed

REF_WIDTH = 760
# Page height over width the anchors were measured on; a strip or spread has no anchor grid.
REF_ASPECT = 1100 / 760
ASPECT_TOLERANCE = 0.15
FRAME = (190, 210)
ANCHORS = tuple((x, y) for y in (0, 435, 885) for x in (15, 280, 560))
SEARCH_RADIUS = 10
SHIFT_RADIUS = 2
BLUR_SIGMA = 14
# Too few pages cannot tell a stamp from a page's own art, and a chapter that shows the
# stamp on only a few pages isn't worth a template.
MIN_PAGES = 20
MIN_SUPPORT = 5
MIN_DETECT_SCORE = 5.0
MAX_GAIN = 1.6
RELEARN_ROUNDS = 2
# Learning holds a float32 detail layer per page, so a long chapter is learned from an even
# sample; the template then cleans every page.
MAX_LEARN_PAGES = 40
# The pipeline refuses pictures over 12 MB; a lossless page that big is kept as downloaded.
MAX_PNG_BYTES = 12 * 1024 * 1024
MAX_RAW_PAGE_BYTES = 2 * 1024 * 1024
# A page this large decoded is hundreds of MB; such strips are left as downloaded.
MAX_PAGE_PIXELS = 40_000_000
CLUSTER_CORR = 0.3
MAX_SEEDS = 150
# The real overlay measured p95 28 against p95 138 for a printed header; opaque ink is page art.
MAX_STAMP_AMPLITUDE = 60
MIN_STAMP_AMPLITUDE = 8
# A site stamps its pages at several of the nine spots; a pattern found at one spot only is
# the page's own art (a panel edge, a halftone patch) repeating.
MIN_ANCHORS = 3
MIN_HITS_PER_ANCHOR = 2

# A fill over drawn detail (a face, hair, screentone) invents strokes the artist never drew; the
# owner prefers a visible stamp to a smeared drawing. Local grey spread (7x7) above BUSY_SPREAD
# marks a pixel of the erase mask as detailed; a page with more than BUSY_MASK_SHARE of its mask
# on detail keeps its stamp.
BUSY_SPREAD = 14
BUSY_MASK_SHARE = 0.12

TextMask = Callable[[np.ndarray], "np.ndarray | None"]
Inpaint = Callable[[np.ndarray, np.ndarray], "np.ndarray | None"]


def _scale(width: int) -> float:
    return width / REF_WIDTH


def _frame_size(width: int) -> tuple[int, int]:
    s = _scale(width)
    return max(8, round(FRAME[0] * s)), max(8, round(FRAME[1] * s))


def _anchors(width: int, height: int) -> list[tuple[int, int]]:
    s = _scale(width)
    fw, fh = _frame_size(width)
    return [(min(max(0, round(x * s)), width - fw), min(max(0, round(y * s)), height - fh))
            for x, y in ANCHORS]


def page_fits_grid(page: np.ndarray) -> bool:
    h, w = page.shape[:2]
    if w < 200 or h < 200 or h < _frame_size(w)[1] * 3:
        return False
    return abs(h / w / REF_ASPECT - 1) <= ASPECT_TOLERANCE


def detail_layer(page: np.ndarray) -> np.ndarray:
    """The page minus its own blur: a flat translucent stamp lives in this layer."""
    f = page.astype(np.float32)
    s = max(1.0, BLUR_SIGMA * _scale(page.shape[1]))
    return f - cv2.GaussianBlur(f, (0, 0), s)


def _local_match(detail: np.ndarray, template: np.ndarray, ax: int, ay: int, rad: int):
    h, w = detail.shape[:2]
    th, tw = template.shape[:2]
    x0, y0 = max(0, ax - rad), max(0, ay - rad)
    x1, y1 = min(w, ax + tw + rad), min(h, ay + th + rad)
    win = detail[y0:y1, x0:x1]
    if win.shape[0] < th or win.shape[1] < tw:
        return -1.0, (ax, ay)
    res = np.mean([cv2.matchTemplate(win[..., c], template[..., c], cv2.TM_CCOEFF_NORMED)
                   for c in range(3)], axis=0)
    _, best, _, loc = cv2.minMaxLoc(res)
    return float(best), (x0 + loc[0], y0 + loc[1])


def detect(detail: np.ndarray, template: np.ndarray):
    """(score, (x, y), best correlation): how far the best anchor stands out from the
    other eight, so a page whose art resembles the template everywhere scores low."""
    h, w = detail.shape[:2]
    rad = max(2, round(SEARCH_RADIUS * _scale(w)))
    found = [_local_match(detail, template, ax, ay, rad) for ax, ay in _anchors(w, h)]
    order = sorted(range(len(found)), key=lambda k: -found[k][0])
    rest = np.array([found[k][0] for k in order[1:]])
    best = found[order[0]]
    return (best[0] - rest.mean()) / (rest.std() + 1e-3), best[1], best[0]


def _crop(detail: np.ndarray, x: int, y: int, size: tuple[int, int]) -> np.ndarray:
    return detail[y:y + size[1], x:x + size[0]]


def _not_a_translucent_stamp(template: np.ndarray) -> bool:
    """Opaque ink is page art; a template with no structure is only the median of noise."""
    amplitude = float(np.percentile(np.abs(template).max(axis=2), 95))
    return not MIN_STAMP_AMPLITUDE <= amplitude <= MAX_STAMP_AMPLITUDE


def _anchors_hit(hits: dict[int, tuple[int, int]], width: int, height: int) -> int:
    spots = _anchors(width, height)
    counts: dict[int, int] = {}
    for x, y in hits.values():
        nearest = min(range(len(spots)), key=lambda k: abs(spots[k][0] - x) + abs(spots[k][1] - y))
        counts[nearest] = counts.get(nearest, 0) + 1
    return sum(1 for n in counts.values() if n >= MIN_HITS_PER_ANCHOR)


def _seed_template(details: Sequence[np.ndarray], size: tuple[int, int]) -> np.ndarray | None:
    """Pages that share the stamp match each other's windows around the anchors, even when the
    stamp sits a few pixels differently on each. The seed with the most matches wins; a seed
    that is opaque ink (a printed header, a panel border) is skipped, because a translucent
    overlay is all this removes."""
    rad = max(2, round(SEARCH_RADIUS * _scale(details[0].shape[1])))
    windows = []
    for d in details:
        h, w = d.shape[:2]
        for ax, ay in _anchors(w, h):
            x0, y0 = max(0, ax - rad), max(0, ay - rad)
            win = d[y0:min(h, ay + size[1] + rad), x0:min(w, ax + size[0] + rad)]
            if win.shape[0] >= size[1] and win.shape[1] >= size[0]:
                windows.append((win, (ax - x0, ay - y0)))
    if len(windows) < MIN_SUPPORT:
        return None
    # Every window is tried as the seed, at quarter size so that stays cheap; the winner is
    # then registered against all windows at half size.
    def shrink(win, f):
        return cv2.resize(win.mean(axis=2), None, fx=f, fy=f, interpolation=cv2.INTER_AREA)

    def matches(f, si):
        win, (ox, oy) = windows[si]
        ref = shrink(win, f)[round(oy * f):round(oy * f) + round(size[1] * f),
                             round(ox * f):round(ox * f) + round(size[0] * f)]
        if ref.shape[0] < 4 or ref.shape[1] < 4 or ref.std() < 1e-3:
            return []
        found = []
        for wi, g in grays[f].items():
            res = cv2.matchTemplate(g, ref, cv2.TM_CCOEFF_NORMED)
            _, best, _, loc = cv2.minMaxLoc(res)
            if best > CLUSTER_CORR:
                found.append((wi, loc))
        return found

    grays = {0.25: {i: shrink(w, 0.25) for i, (w, _) in enumerate(windows)}}
    stride = max(1, len(windows) // MAX_SEEDS)
    ranked = sorted(((len(matches(0.25, si)), si) for si in range(0, len(windows), stride)),
                    reverse=True)
    grays[0.5] = {i: shrink(w, 0.5) for i, (w, _) in enumerate(windows)}
    for support, si in ranked[:5]:
        if support < MIN_SUPPORT:
            return None
        found = matches(0.5, si)
        if len(found) < MIN_SUPPORT:
            continue
        crops = []
        for wi, (lx, ly) in found:
            win = windows[wi][0]
            x, y = min(lx * 2, win.shape[1] - size[0]), min(ly * 2, win.shape[0] - size[1])
            crops.append(win[y:y + size[1], x:x + size[0]])
        template = np.median(np.stack(crops), axis=0).astype(np.float32)
        # Only the best-supported pattern is judged: a header printed on every page outranks a
        # fainter stamp, and falling through to a weaker pattern would learn noise.
        return None if _not_a_translucent_stamp(template) else template
    return None


class StampTemplate:
    """The learned stamp (detail layer, 3 channels) plus where each confirmed page shows it."""

    def __init__(self, template: np.ndarray, width: int, hits: dict[int, tuple[int, int]],
                 crops: dict[int, np.ndarray]):
        self.template = template
        self.width = width
        self.hits = hits
        self.crops = crops


def learn(pages: Sequence[np.ndarray]) -> StampTemplate | None:
    """None when the chapter has no stamp that shows on enough pages at one page size."""
    widths = [p.shape[1] for p in pages if page_fits_grid(p)]
    if len(widths) < MIN_PAGES:
        return None
    width = max(set(widths), key=widths.count)
    use = [i for i, p in enumerate(pages) if page_fits_grid(p) and p.shape[1] == width]
    if len(use) < MIN_PAGES:
        return None
    everyone = use
    if len(use) > MAX_LEARN_PAGES:
        use = use[::-(-len(use) // MAX_LEARN_PAGES)]
    details = {i: detail_layer(pages[i]) for i in use}
    size = _frame_size(width)
    template = _seed_template([details[i] for i in use], size)
    if template is None:
        return None
    for _ in range(RELEARN_ROUNDS + 1):
        hits, crops = {}, {}
        for i in use:
            score, (x, y), _ = detect(details[i], template)
            if score >= MIN_DETECT_SCORE:
                hits[i] = (x, y)
                crops[i] = _crop(details[i], x, y, size).copy()
        if len(hits) < MIN_SUPPORT:
            return None
        template = np.median(np.stack(list(crops.values())), axis=0).astype(np.float32)
    if _not_a_translucent_stamp(template):
        return None
    # Spots are counted over every page, not just the learning sample, which can thin one spot out.
    seen = dict(hits)
    for i in everyone:
        if i not in details:
            score, xy, _ = detect(detail_layer(pages[i]), template)
            if score >= MIN_DETECT_SCORE:
                seen[i] = xy
    if _anchors_hit(seen, width, pages[use[0]].shape[0]) < MIN_ANCHORS:
        return None
    return StampTemplate(template, width, hits, crops)


def learn_any(pages: Sequence[np.ndarray]) -> "StampTemplate | scanlate_stamp_fixed.FixedStamp | None":
    """A stamp at one corner of every page is tried first, then the nine-spot grid."""
    return scanlate_stamp_fixed.learn_fixed(pages) or learn(pages)


def erase(page: np.ndarray, learned, index: int, inpaint: Inpaint,
          text_mask_fn: TextMask | None = None) -> np.ndarray | None:
    if isinstance(learned, scanlate_stamp_fixed.FixedStamp):
        return learned.apply(page, inpaint)
    return remove_stamp(page, learned, index, inpaint, text_mask_fn)


def _shift(a: np.ndarray, dx: int, dy: int) -> np.ndarray:
    return np.roll(np.roll(a, dy, axis=0), dx, axis=1)


def _correlation(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    return float((a * b).sum() / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-6))


def _protected(roi: np.ndarray, text_mask: np.ndarray | None) -> np.ndarray:
    """Real lettering and line art inside the frame, found after the stamp is subtracted.
    Without a text mask every high-contrast shape is kept: that only ever erases less."""
    lum = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    if float(np.median(lum)) < 45:
        strong = lum > 170
    else:
        strong = np.abs(roi.astype(int) - cv2.medianBlur(roi, 21).astype(int)).max(axis=2) > 70
    strong = cv2.dilate(strong.astype(np.uint8), np.ones((3, 3), np.uint8))
    if text_mask is None:
        return strong.astype(bool)
    text = cv2.dilate(text_mask.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
    count, labels = cv2.connectedComponents(strong)
    keep = np.zeros(strong.shape, bool)
    for k in range(1, count):
        comp = labels == k
        if (comp & text).sum() >= 0.25 * comp.sum():
            keep |= comp
    return keep


def _erase_mask(tmpl: np.ndarray, dark: bool) -> np.ndarray:
    amp = np.abs(cv2.GaussianBlur(tmpl, (0, 0), 1)).max(axis=2)
    # The frame is mostly bare page, so the median amplitude is the template's own noise:
    # a fixed cutoff would paint that noise into the erase mask on pages with busy art.
    floor = max(6.0, 2.5 * float(np.median(amp)))
    mask = cv2.dilate((amp > floor).astype(np.uint8) * 255, np.ones((5, 5), np.uint8))
    if dark:
        sil = (cv2.GaussianBlur(amp, (0, 0), 2) > 1.2).astype(np.uint8) * 255
        sil = cv2.morphologyEx(sil, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
        mask = np.maximum(mask, cv2.dilate(sil, np.ones((5, 5), np.uint8)))
    return mask > 0


def remove_stamp(page: np.ndarray, learned: StampTemplate, index: int, inpaint: Inpaint,
                 text_mask_fn: TextMask | None = None) -> np.ndarray | None:
    """The page with the stamp erased, or None when it shows none, can't be erased safely,
    or the art-safety check fails. A returned page differs from `page` only at stamp-shaped pixels."""
    if page.shape[1] != learned.width or not page_fits_grid(page):
        return None
    detail = detail_layer(page)
    score, (x, y), _ = detect(detail, learned.template)
    if score < MIN_DETECT_SCORE:
        return None
    size = _frame_size(page.shape[1])
    others = [c for j, c in learned.crops.items() if j != index]
    if len(others) < MIN_SUPPORT - 1:
        return None
    # Leave one out so the page's own art can't leak into the template it is cleaned with.
    tmpl = np.median(np.stack(others), axis=0).astype(np.float32)
    h = _crop(detail, x, y, size)
    best = max(((_correlation(h, _shift(tmpl, dx, dy)), _shift(tmpl, dx, dy))
                for dy in range(-SHIFT_RADIUS, SHIFT_RADIUS + 1)
                for dx in range(-SHIFT_RADIUS, SHIFT_RADIUS + 1)), key=lambda c: c[0])
    t = best[1]
    gain = float(np.clip((h * t).sum() / ((t * t).sum() + 1e-6), 0, MAX_GAIN))
    subtracted = page.astype(np.float32).copy()
    subtracted[y:y + size[1], x:x + size[0]] -= gain * t
    fixed = np.clip(subtracted, 0, 255).astype(np.uint8)
    roi = fixed[y:y + size[1], x:x + size[0]]
    dark = float(np.median(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY))) < 45
    mask_full = text_mask_fn(fixed) if text_mask_fn else None
    text = None if mask_full is None else mask_full[y:y + size[1], x:x + size[0]]
    keep = _protected(roi, text)
    mask = _erase_mask(t, dark) & ~keep
    if not mask.any():
        return None
    if _mask_on_detail(roi, mask):
        return None
    blanked = roi.copy()
    background = (np.median(roi.reshape(-1, 3), axis=0).astype(np.uint8) if dark
                  else cv2.medianBlur(roi, 21))
    blanked[keep] = background if dark else background[keep]
    filled = inpaint(blanked, mask.astype(np.uint8) * 255)
    if filled is None or filled.shape != roi.shape:
        return None
    result = page.copy()
    frame = result[y:y + size[1], x:x + size[0]]
    frame[mask] = filled[mask]
    return result if _art_safe(page, result, mask, (x, y, *size)) else None


def _mask_on_detail(roi: np.ndarray, mask: np.ndarray) -> bool:
    """Whether too much of the erase mask lies on drawn detail rather than flat ground or a gradient."""
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float32)
    mean = cv2.blur(gray, (7, 7))
    spread = np.sqrt(np.maximum(cv2.blur(gray * gray, (7, 7)) - mean * mean, 0))
    return float((spread[mask] > BUSY_SPREAD).mean()) > BUSY_MASK_SHARE


def _art_safe(page: np.ndarray, result: np.ndarray, mask: np.ndarray, frame) -> bool:
    x, y, w, h = frame
    if result.shape != page.shape or result.dtype != page.dtype:
        return False
    allowed = np.zeros(page.shape[:2], bool)
    allowed[y:y + h, x:x + w] = mask
    return not (result[~allowed] != page[~allowed]).any()


def default_inpaint(roi: np.ndarray, mask: np.ndarray) -> np.ndarray | None:
    """LaMa-manga when its weights are cached; None otherwise, because a plain OpenCV fill
    would smear the art around the stamp and an untouched page is the safer result."""
    from scanlate import scanlate_lama
    if not scanlate_lama.lama_ml_weights_cached():
        return None
    return scanlate_lama._run_ml_inpaint(roi, mask, allow_download=False)


def clean_chapter(pages: Sequence[np.ndarray], inpaint: Inpaint | None = None,
                  text_mask_fn: TextMask | None = None) -> list[np.ndarray | None]:
    """One entry per page: the cleaned page, or None to keep the original as it was.
    A chapter with no learnable stamp, or any failure, returns all None."""
    nothing: list[np.ndarray | None] = [None] * len(pages)
    try:
        learned = learn_any(pages)
        if learned is None:
            return nothing
        fill = inpaint or default_inpaint
        out: list[np.ndarray | None] = []
        for i, page in enumerate(pages):
            try:
                out.append(erase(page, learned, i, fill, text_mask_fn))
            except Exception:
                out.append(None)
        return out
    except Exception:
        return nothing


def _decode(data: bytes) -> np.ndarray | None:
    try:
        page = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error:
        return None
    return None if page is None or page.shape[0] * page.shape[1] > MAX_PAGE_PIXELS else page


def clean_images(images: Sequence[tuple[bytes, str]], inpaint: Inpaint | None = None,
                 text_mask_fn: TextMask | None = None) -> list[tuple[bytes, str]]:
    """(bytes, ext) pairs in reading order, as a chapter file takes them. A cleaned page is
    re-encoded as PNG because re-compressing a JPEG would alter pixels outside the stamp;
    every other page keeps its original bytes. The stamp is learned from an even sample and
    pages are then decoded one at a time, so a long chapter never sits in memory decoded."""
    if len(images) < MIN_PAGES:
        return list(images)
    step = -(-len(images) // MAX_LEARN_PAGES)
    sample_at = list(range(0, len(images), step))
    sample = [(i, _decode(images[i][0])) for i in sample_at]
    sample = [(i, p) for i, p in sample if p is not None]
    if len(sample) < MIN_PAGES:
        return list(images)
    position = {i: k for k, (i, _) in enumerate(sample)}
    try:
        learned = learn_any([p for _, p in sample])
    except Exception:
        return list(images)
    del sample
    if learned is None:
        return list(images)
    fill = inpaint or default_inpaint
    out = []
    for i, item in enumerate(images):
        cleaned = None
        page = _decode(item[0])
        if page is not None:
            try:
                cleaned = erase(page, learned, position.get(i, -1), fill, text_mask_fn)
            except Exception:
                cleaned = None
        ok, buf = cv2.imencode(".png", cleaned) if cleaned is not None else (False, None)
        if ok and buf is not None and buf.nbytes <= MAX_PNG_BYTES:
            out.append((buf.tobytes(), ".png"))
        else:
            out.append(item)
    return out


MAX_RUN_PAGES = 40
# Each attempt costs seconds, and a chapter with no stamp fails every one: two tries, not four.
RETRY_EVERY = 20


class RunStamp:
    """Learns a stamp from pages that arrive a few at a time (a phone sends a chapter in several
    requests). Pages that came before the stamp was learned have already gone on as downloaded."""

    def __init__(self, inpaint: Inpaint | None = None, text_mask_fn: TextMask | None = None):
        self._raw: list[bytes] = []
        self._learned: StampTemplate | scanlate_stamp_fixed.FixedStamp | None = None
        self._next_try = MIN_PAGES
        self._done = False
        self._inpaint = inpaint
        self._text_mask_fn = text_mask_fn
        self._lock = threading.Lock()

    def _try_learn(self) -> int | None:
        pages = [cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR) for b in self._raw]
        # A page that did not decode is a gap in the numbering, not a reason to drop the chapter.
        blank = np.zeros((1, 1, 3), np.uint8)
        try:
            self._learned = learn_any([p if p is not None else blank for p in pages])
        except Exception:
            # Counted as a failed attempt, or every later page would repeat the whole learn.
            self._learned = None
        if self._learned is not None:
            self._raw = []
            return len(pages) - 1
        self._next_try += RETRY_EVERY
        if self._next_try > MAX_RUN_PAGES:
            self._done = True
            self._raw = []
        return None

    def clean(self, content: bytes) -> bytes | None:
        """PNG bytes of the page with the stamp erased, or None to keep the page as it came."""
        try:
            if self._done and self._learned is None:
                return None
            page = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
            if page is None:
                return None
            with self._lock:
                index = -1
                if self._learned is None and not self._done:
                    # A huge page is cleaned once the stamp is known but never held for learning.
                    if len(content) <= MAX_RAW_PAGE_BYTES:
                        self._raw.append(content)
                    if len(self._raw) >= self._next_try:
                        index = self._try_learn() or -1
                learned = self._learned
            if learned is None:
                return None
            cleaned = erase(page, learned, index, self._inpaint or default_inpaint,
                            self._text_mask_fn)
            if cleaned is None:
                return None
            ok, buf = cv2.imencode(".png", cleaned)
            return buf.tobytes() if ok and buf is not None and buf.nbytes <= MAX_PNG_BYTES else None
        except Exception:
            return None
