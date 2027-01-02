"""Owns the opt-in Hi-SAM text mask: which pixels of a page are lettering, used to erase it."""
from __future__ import annotations

import os
import threading
from collections.abc import Iterator

import numpy as np

import model_pins
import vram
from scanlate import scanlate_flat_tone, scanlate_glow_erase, scanlate_halo

TEXT_MASK_REPO = "mayocream/koharu-text-sam-ts-l"
TEXT_MASK_FILE = "model.safetensors"
TEXT_MASK_BYTES = 1_355_824_988
# About 4.7 GB measured in bf16 at 1024 px; the figure is the lower bound check_fits compares.
TEXT_MASK_VRAM_MB = 4800
_SIDE = 1024
_ERASE_DILATION_PX = 13  # 5 left ghosts of anti-aliased edges on the gate pages

_lock = threading.Lock()
_model = None
_model_device = None
_load_error = None
_last_peak_vram_mb = None


MISSING_NOTE = ("The Hi-SAM text model is not downloaded, so the lettering was erased the usual way. "
                "Download it under Packages and installs (Hi-SAM text mask), or turn the setting off.")


class TextMaskUnavailable(RuntimeError):
    """The Hi-SAM mask can't be produced; the caller falls back to the current erase."""


def enabled() -> bool:
    """The Settings toggle (on by default; it only does anything once the model is downloaded),
    or BAIHE_HISAM_ERASE=0 or 1 to force it for a test run. A settings read problem means the
    usual erase: it must not change how pages are erased."""
    forced = os.environ.get("BAIHE_HISAM_ERASE", "").strip().lower()
    if forced in ("1", "true", "yes", "on"):
        return True
    if forced in ("0", "false", "no", "off"):
        return False
    try:
        import db
        if not os.path.exists(db.DB_PATH):
            return True  # no library yet means no saved setting; reading would create one
        import stored_settings
        return stored_settings.read("scanlate_hisam_erase") is not False
    except Exception:
        return False


def weights_path() -> str | None:
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return None
    hit = try_to_load_from_cache(repo_id=TEXT_MASK_REPO, filename=TEXT_MASK_FILE,
                                 revision=model_pins.revision(TEXT_MASK_REPO))
    return hit if isinstance(hit, str) and os.path.exists(hit) else None


def weights_cached() -> bool:
    return weights_path() is not None


def _load(device: str):
    global _model, _model_device, _load_error
    if _model is not None and _model_device == device:
        return _model
    if _load_error:
        raise TextMaskUnavailable(_load_error)
    path = weights_path()
    if path is None:
        raise TextMaskUnavailable("The Hi-SAM text-mask model is not downloaded.")
    try:
        from safetensors.torch import load_file

        from scanlate.hi_sam.build import build_text_sam_vit_l

        model = build_text_sam_vit_l()
        # strict: a partly loaded mask model would erase the wrong pixels silently.
        model.load_state_dict(load_file(path), strict=True)
        model.eval().to(device)
    except Exception as exc:
        _load_error = f"The Hi-SAM text-mask model could not be loaded: {type(exc).__name__}: {exc}"
        raise TextMaskUnavailable(_load_error) from exc
    _model, _model_device = model, device
    return model


def release() -> None:
    """Drops the model so the next page reloads it; called by the idle GPU release."""
    global _model, _model_device, _load_error
    # A load that failed (a full card, a half-written download) is tried again after the idle release.
    _load_error = None
    # No _lock: the idle release holds the comic GPU lock, and text_mask takes it first.
    _model, _model_device = None, None


# The model sees a picture shrunk to _SIDE px, so in a strip taller than this many times its width small letters
# are lost, and stay standing beside the English. Such a strip is looked at in parts.
_TALLEST_VIEW = 3.2
_VIEW_OVERLAP_PX = 200  # a balloon at a cut is seen whole enough from both sides


def text_mask(bgr: np.ndarray) -> np.ndarray:
    """Boolean page-sized mask of lettering pixels (not dilated)."""
    height, tallest = bgr.shape[0], int(bgr.shape[1] * _TALLEST_VIEW)
    if height <= tallest or tallest <= 2 * _VIEW_OVERLAP_PX:
        return _view_mask(bgr)
    count = -(-(height - _VIEW_OVERLAP_PX) // (tallest - _VIEW_OVERLAP_PX))
    cuts = [round(i * height / count) for i in range(count + 1)]
    parts, reach = [], _VIEW_OVERLAP_PX // 2
    for top, bottom in zip(cuts, cuts[1:]):
        first = max(0, top - reach)
        parts.append(_view_mask(bgr[first:bottom + reach])[top - first:bottom - first])
    return np.concatenate(parts)


def _view_mask(bgr: np.ndarray) -> np.ndarray:
    """text_mask for a picture the model looks at whole."""
    import cv2
    import torch

    use_cuda = torch.cuda.is_available()
    if not use_cuda:
        # A ViT-L pass per page on the CPU is too slow to be on by default; the old erase runs.
        raise TextMaskUnavailable("The Hi-SAM text mask needs a GPU; this PC has none available.")
    device = "cuda"
    h, w = bgr.shape[:2]
    scale = _SIDE / max(h, w)
    rh, rw = max(1, round(h * scale)), max(1, round(w * scale))
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    small = cv2.resize(rgb, (rw, rh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((_SIDE, _SIDE, 3), 128, np.float32)
    canvas[:rh, :rw] = small
    with vram.comic_gpu_use(), _lock:
        # Once the model sits on the card, its own weights and cache are what is "missing" from
        # free memory, so the fit check applies only before the first load.
        if use_cuda and not (_model is not None and _model_device == "cuda"):
            try:
                vram.check_fits("Hi-SAM text mask", TEXT_MASK_VRAM_MB)
            except vram.InsufficientVramError as exc:
                raise TextMaskUnavailable(str(exc)) from exc
        model = _load(device)
        if use_cuda:
            torch.cuda.reset_peak_memory_stats()
        tensor = torch.from_numpy(canvas).permute(2, 0, 1).to(device)
        try:
            with torch.inference_mode(), torch.autocast(device, dtype=torch.bfloat16, enabled=use_cuda):
                out = model([{"image": tensor, "original_size": (_SIDE, _SIDE)}],
                            multimask_output=False)
        except Exception as exc:
            raise TextMaskUnavailable(f"Hi-SAM failed: {type(exc).__name__}: {exc}") from exc
        if use_cuda:
            global _last_peak_vram_mb
            _last_peak_vram_mb = torch.cuda.max_memory_allocated() / (1024 * 1024)
        mask = (out[4][0, 0, :rh, :rw] > 0.5).cpu().numpy().astype(np.uint8)
    return cv2.resize(mask, (w, h), interpolation=cv2.INTER_NEAREST) > 0


def region_erase_mask(page_mask: np.ndarray, box: dict) -> np.ndarray:
    """The page mask dilated and cut to `box`, in box-local coordinates."""
    import cv2

    h, w = page_mask.shape[:2]
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    x1, y1 = min(w, int(box["x"] + box["w"])), min(h, int(box["y"] + box["h"]))
    local = np.zeros((max(0, y1 - y0), max(0, x1 - x0)), bool)
    if local.size == 0:
        return local
    pad = _ERASE_DILATION_PX
    ya, xa = max(0, y0 - pad), max(0, x0 - pad)
    near = cv2.dilate(page_mask[ya:min(h, y1 + pad), xa:min(w, x1 + pad)].astype(np.uint8),
                      np.ones((pad, pad), np.uint8)) > 0
    return near[y0 - ya:y0 - ya + local.shape[0], x0 - xa:x0 - xa + local.shape[1]]


_CONTEXT_PX = 12  # untouched art round the lettering that the fill continues from
_ART_CONTEXT_PX = 90  # the same for the model on art, which it can't go on with when it sees less
_WIDE_VIEW_MIN_PX = 1300  # letters that hide less than this leave enough of the picture beside them
_MIN_MASK_PX = 20  # fewer pixels are specks, not lettering
_LOOSE_BOX_SHARE = 0.5  # a box the grown lettering covers less of than this holds something else too
_EFFECT_SPAN = 0.75  # along the box's longer side, which a sound effect's letters follow
_SMALL_EFFECT_SPAN = 0.4  # the same with every letter found: the box can be a whole balloon round small ones
_LOOSE_BOX_SPAN = 0.8  # of the box's width and height, from the first letter to the last
_ALONE_PAD_PX = 6  # past a sign's box, which can cut the rim of its letters
_ALONE_RING_PX = 4  # of that, what has to be one flat colour
_RIM_SHARE = 0.35  # of the box's short side: a rim, or a furigana the model missed, reaches no further
_RIM_MAX_PX = 20  # a drawing can stand between large letters
_PLATE_SHARE = 0.8  # of its own extent; what fills more is a plate or a ribbon that the lettering is on
_NOISE_SHARE = 0.005
_STRAY_LETTERS_SHARE = 0.05  # of a region's letters; more of them on a traced balloon, and it is theirs
_WHOLE_TEXT_SHARE = 0.02  # of its box, and as much of the box's height or width, is a text and not a stray mark
_WHOLE_TEXT_SPAN = 0.5
_SPECKS_SHARE = 0.2  # of the dark pixels of a letter or a word; the model has most of a letter it knows
_SOLID_RADIUS_SHARE = 0.2  # of the box's short side; even a single bold character's strokes are thinner


_STROKE_CONTRAST = 60  # an ink mark differs from its flat ground by at least this
_STROKE_MAX_PX = 40  # longer marks in a balloon are art or its outline
_BIG_STROKE_SHARE = 0.5  # of the short side of a box without a balloon
_STROKE_MIN_COVERED = 0.5  # less of it under the mask is a passing outline or a neighbour's letter
_STROKE_GROW_PX = 2  # covers a stroke's soft edge
_CUT_FOOT_SHARE = 0.1  # of a letter that a panel's edge cuts off lies on that edge; a drawn line runs along it
_CUT_LETTER_MAX_PX = 60
_CUT_EDGE_PX = 6
_CUT_MIN_COVERED = 0.85  # with less, a mark that ends on the outline can be a drawing
_ISLAND_PX = 40  # a hole this small in a balloon's inside is a bit of a letter, not its outline


def _cut_strokes(roi: np.ndarray, mask: np.ndarray, blocked: np.ndarray, in_box, longest: float) -> np.ndarray:
    """The rest of every ink mark up to `longest` px that `mask` covers for the most part. The model often
    finds part of a stroke, and the fill then continues a half-covered one instead of removing it. A
    mark that touches `blocked` (a balloon's outline) or runs off `roi` is art, and stays. The ground is
    read in the box alone: round a small balloon the rest of `roi` is mostly the panel behind it."""
    import cv2

    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.int16)
    ink = np.abs(gray - int(np.median(gray[in_box][~blocked[in_box]]))) > _STROKE_CONTRAST
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    x, y, w, h = (stats[:, i] for i in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT))
    small = (np.maximum(w, h) <= longest) & (x > 0) & (y > 0) & (x + w < ink.shape[1]) & (y + h < ink.shape[0])
    small[0] = False
    small[np.unique(labels[blocked])] = False
    covered = np.bincount(labels[mask].astype(np.intp), minlength=count) \
        >= _STROKE_MIN_COVERED * stats[:, cv2.CC_STAT_AREA]
    whole = (small & covered)[labels]
    if blocked.any():
        # What a tight box ends on is cut off there too: the panel's edge lies just past it.
        past = np.ones(ink.shape, bool)
        past[in_box] = False
        whole |= _cut_letters(ink, mask, blocked, in_box) | _cut_letters(ink, mask, blocked | past, in_box)
    grown = cv2.dilate(whole.astype(np.uint8), np.ones((2 * _STROKE_GROW_PX + 1,) * 2, np.uint8)) > 0
    return whole | (grown & ~ink & ~blocked)


def _cut_letters(ink: np.ndarray, mask: np.ndarray, blocked: np.ndarray, in_box) -> np.ndarray:
    """The marks of `ink`, no larger than a letter, that `mask` covers nearly whole and that only end on what is
    `blocked` at the edge of the box: the letters of a balloon that a panel's edge cuts off. One that ends on the
    outline further in is a sound effect or a drawing that runs over the balloon."""
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats(blocked.astype(np.uint8), connectivity=8)
    outside = blocked & (stats[:, cv2.CC_STAT_AREA] > _ISLAND_PX)[labels.astype(np.intp)]
    inner = ink & ~outside
    count, labels, stats, _ = cv2.connectedComponentsWithStats(inner.astype(np.uint8), connectivity=8)
    size = stats[:, cv2.CC_STAT_AREA]
    short = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) <= _CUT_LETTER_MAX_PX
    middle = np.zeros(ink.shape, bool)
    middle[in_box][_CUT_EDGE_PX:-_CUT_EDGE_PX, _CUT_EDGE_PX:-_CUT_EDGE_PX] = True
    ends = inner & _grown(outside, 1)
    foot = np.bincount(labels[ends].astype(np.intp), minlength=count)
    within = np.bincount(labels[ends & middle].astype(np.intp), minlength=count) == 0
    covered = np.bincount(labels[mask & inner].astype(np.intp), minlength=count) >= _CUT_MIN_COVERED * size
    cut = short & covered & within & (foot <= _CUT_FOOT_SHARE * size)
    cut[0] = False
    return cut[labels]


_ART_CONTRAST = 45  # a drawn mark differs from the ground round it by at least this
_ART_REACH_PX = 16  # a mark that gets this far from all lettering is art; a letter's halo stays closer
_ART_WINDOW_PX = 32  # page round the box that is looked at, so a mark can show how far it goes
_BOX_SLACK_PX = 12  # a letter runs out of a tight box by less than this
_EDGE_PAPER_SHARE = 0.5  # of the ring round a letter; art or a neighbour's letter has less of the balloon's paper
_FRINGE_PX = 2  # a letter's own soft edge, which goes with the letter
_GROUND_PX = 31  # wider than a stroke or outline, narrower than most drawn shapes
_PLAIN_CONTRAST = 4  # a pixel this close to the ground holds nothing of a letter
_HALO_PX = 5  # a halo or glow shows at least this far round a letter
_HALO_CONTRAST = 15
_HALO_SHARE = 0.4  # of the ring round the lettering; a drawn mark passing by touches less of it


def ground_without(window: np.ndarray, taken: np.ndarray) -> np.ndarray:
    """`window` as it would be without the pixels in `taken`: each takes its nearest other pixel's colour,
    and marks narrower than _GROUND_PX are smoothed out."""
    import cv2

    _, nearest = cv2.distanceTransformWithLabels(taken.astype(np.uint8), cv2.DIST_L2, 5,
                                                 labelType=cv2.DIST_LABEL_PIXEL)
    nearest = nearest.astype(np.intp)
    source = np.zeros(int(nearest.max()) + 1, np.int64)
    source[nearest[~taken]] = np.flatnonzero(~taken)
    return cv2.medianBlur(window.reshape(-1, 3)[source[nearest]], _GROUND_PX)


def _spare_art(page: np.ndarray, page_mask: np.ndarray, found: np.ndarray, x0: int, y0: int,
               box: dict | None = None) -> tuple:
    """(mask, art): `found` (the grown lettering mask of the `page` area at x0, y0) without the drawn
    marks it only grew over: an outline, a tongue, a strand of hair. The fill drags a mark that is cut
    there across the whole erased area. Where there is such a mark, the clean ground round the letters
    is kept too, so the fill has its colours to go on from. `art` is those marks. Without one in the way,
    and for lettering with a halo, which needs the whole growth: (`found`, None). With `box`, only a
    mark that leaves it is art: one inside it can be a letter the model missed."""
    import cv2

    h, w = page.shape[:2]
    y1, x1, pad = y0 + found.shape[0], x0 + found.shape[1], _ART_WINDOW_PX
    wx0, wy0, wx1, wy1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
    window, letters = page[wy0:wy1, wx0:wx1], page_mask[wy0:wy1, wx0:wx1].astype(np.uint8)
    here = np.s_[y0 - wy0:y1 - wy0, x0 - wx0:x1 - wx0]
    distance = cv2.distanceTransform(1 - letters, cv2.DIST_L2, 5)
    fringe = distance <= _FRINGE_PX
    if not letters.any() or (distance <= _ERASE_DILATION_PX).all():
        return found, None
    off_ground = cv2.absdiff(window, ground_without(window, fringe)).max(axis=2)
    count, labels = cv2.connectedComponents(((off_ground > _ART_CONTRAST) & ~fringe).astype(np.uint8), connectivity=8)
    labels = labels.astype(np.intp)
    reach = np.zeros(count)
    np.maximum.at(reach, labels.ravel(), distance.ravel())
    far = reach >= _ART_REACH_PX
    far[0] = False
    if box is not None:
        beyond = np.ones(labels.shape, bool)
        beyond[max(0, box["y"] - _BOX_SLACK_PX - wy0):max(0, box["y"] + box["h"] + _BOX_SLACK_PX - wy0),
               max(0, box["x"] - _BOX_SLACK_PX - wx0):max(0, box["x"] + box["w"] + _BOX_SLACK_PX - wx0)] = False
        far &= np.bincount(labels[beyond], minlength=count) > 0
    art = far[labels][here]
    if not (art & found).any():
        return found, None
    ring = ~fringe & (distance <= _HALO_PX)
    halo = cv2.absdiff(window, ground_without(window, distance <= _ERASE_DILATION_PX)).max(axis=2) > _HALO_CONTRAST
    if halo[ring].mean() > _HALO_SHARE:
        return found, None
    soiled = cv2.dilate(((off_ground > _PLAIN_CONTRAST) | fringe).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    if box is not None:  # the grown mask of a caption is wide enough to reach the shading inside a drawing
        lettering = (letters | ((labels > 0) & ~far[labels])).astype(np.uint8)
        to_lettering = cv2.distanceTransform(1 - lettering, cv2.DIST_L2, 5)
        to_art = cv2.distanceTransform(1 - far[labels].astype(np.uint8), cv2.DIST_L2, 5)
        soiled &= (to_lettering <= _HALO_PX) | (to_lettering < to_art)
    return found & ~art & soiled[here], art


_TONE_REACH_PX = 8  # ground this close to the erased lettering is what it was drawn on
_TONE_SPREAD = 12  # one flat colour varies less than this, JPEG noise included
_TONE_SHARE = 0.95  # of that ground must be one of the two colours, on the right side of the edge
_TONE_ART_GAP_PX = 2  # a mark's soft edge, which only the model can draw


def _fill_two_tones(roi: np.ndarray, erase: np.ndarray, art: np.ndarray) -> tuple:
    """(roi, erase) with the lettering that lay across the edge between two flat colours already painted
    in those colours, because the model drags streaks along such an edge. Only the rim beside `art`
    is left to erase. Both come back unchanged when the ground is anything else."""
    import cv2

    def grown(mask, px):
        return cv2.dilate(mask.astype(np.uint8), np.ones((2 * px + 1, 2 * px + 1), np.uint8)) > 0

    beside_art = grown(art, _TONE_ART_GAP_PX)
    ground = grown(erase, _TONE_REACH_PX) & ~grown(erase, 1) & ~beside_art
    colours = roi[ground].astype(np.float32)
    if len(colours) < 100:
        return roi, erase
    order = np.argsort(colours.sum(axis=1), kind="stable")
    tones = colours[order[[len(order) // 10, -len(order) // 10]]]
    for _ in range(4):
        off = np.linalg.norm(colours[:, None] - tones[None], axis=2)
        light = off[:, 1] < off[:, 0]
        if not 0.1 < light.mean() < 0.9:
            return roi, erase
        tones = np.stack([np.median(colours[~light], axis=0), np.median(colours[light], axis=0)])
    if np.linalg.norm(tones[1] - tones[0]) < 2 * _TONE_SPREAD:
        return roi, erase
    h, w = erase.shape
    y, x = np.mgrid[0:h, 0:w].astype(np.float32) / max(h, w)
    terms = np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], axis=2)
    bend = np.linalg.lstsq(terms[ground], np.where(light, 1.0, -1.0), rcond=None)[0]
    side = (terms @ bend).astype(np.float32)
    if ((off.min(axis=1) <= _TONE_SPREAD) & ((side[ground] > 0) == light)).mean() < _TONE_SHARE:
        return roi, erase
    share = cv2.GaussianBlur((side > 0).astype(np.float32), (0, 0), 0.8)[..., None]
    redraw = erase & ~beside_art
    filled = roi.copy()
    filled[redraw] = (tones[0] * (1 - share) + tones[1] * share)[redraw].round().astype(np.uint8)
    return filled, erase & ~redraw


def whole_letters(page_mask: np.ndarray, box: dict, grow: int | None = None) -> np.ndarray:
    """region_erase_mask() of only the letters that lie wholly inside `box`: one cut by the box's edge
    can belong to the balloon beside it. `grow`: px to grow them by, instead of the erase's own."""
    import cv2

    local = region_erase_mask(page_mask, box)
    own = _box_of(page_mask, box)
    if own.shape != local.shape or not own.any():
        return np.zeros(local.shape, bool)
    count, labels = cv2.connectedComponents(own.astype(np.uint8), connectivity=8)
    whole = np.ones(count, bool)
    whole[np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]).astype(np.intp)] = False
    kept = whole[labels.astype(np.intp)] & own
    if grow is not None:
        return cv2.dilate(kept.astype(np.uint8), np.ones((2 * grow + 1,) * 2, np.uint8)) > 0
    alone = np.zeros(page_mask.shape, bool)
    _box_of(alone, box)[:] = kept
    return region_erase_mask(alone, box)


def _letters_in_the_edge(page_mask: np.ndarray, box: dict, inside: np.ndarray) -> np.ndarray:
    """The letters of `box`, a little grown, that have a balloon's paper round most of them. `inside` is the paper
    itself, so it leaves out a letter that touches the outline or the art behind the text. What the box cuts can
    belong to the balloon beside it, or be a frame; not where the page itself ends, or round floating text."""
    import cv2

    own = _box_of(page_mask, box)
    kept = np.zeros(inside.shape, bool)
    if own.shape != inside.shape:
        return kept
    count, labels, stats, _ = cv2.connectedComponentsWithStats(own.astype(np.uint8), connectivity=8)
    ground = ~_grown(own, _STROKE_GROW_PX)
    page_h, page_w = page_mask.shape[:2]
    floating = box.get("kind_rule") == "light"
    for i in range(1, count):
        x, y, w, h, size = (int(v) for v in stats[i])
        if not floating and (x == 0 < box["x"] or y == 0 < box["y"] or x + w == own.shape[1] < page_w - box["x"]
                             or y + h == own.shape[0] < page_h - box["y"]):
            continue
        area = np.s_[max(0, y - _HALO_PX):y + h + _HALO_PX, max(0, x - _HALO_PX):x + w + _HALO_PX]
        letter = labels[area] == i
        if size < _MIN_MASK_PX or inside[area][letter].all():
            continue
        ring = _grown(letter, _HALO_PX) & ground[area]
        if ring.any() and inside[area][ring].mean() >= _EDGE_PAPER_SHARE:
            kept[area] |= _grown(letter, _STROKE_GROW_PX)
    return kept


_LINE_MIN_ON_BALLOON = 0.5  # of the letters' pixels; with less the balloon is not theirs
_LINE_MIN_OFF_SHARE = 0.1  # of them, on a line off the balloon; a few are a drawing's marks beside it
_LINE_GAP_SHARE = 0.6  # of a letter's size, between two that follow each other in a line
_LINE_OVERLAP = 0.7  # of the narrower letter, across the line
_LINE_CROSSING_SHARE = 0.1  # of a letter on the balloon and off it, where a line runs over the balloon's edge
_LINE_MIN_SIZE = 0.6  # of the text's usual letter; a smaller mark is part of a drawing
_LINE_INK_SPREAD = 60  # one text's letters differ in colour by less than this; a sound effect has its own


def _in_line(one, other, size: float) -> bool:
    """Whether two letters, as (x, y, w, h), follow each other in a column or a row of a text of that letter `size`."""
    for along, across in ((1, 0), (0, 1)):
        gap = max(one[along], other[along]) - min(one[along] + one[along + 2], other[along] + other[along + 2])
        shared = min(one[across] + one[across + 2], other[across] + other[across + 2]) - max(one[across], other[across])
        if gap <= _LINE_GAP_SHARE * size and shared >= _LINE_OVERLAP * min(one[across + 2], other[across + 2]):
            return True
    return False


def _runs_over_the_edge(page: np.ndarray, page_mask: np.ndarray, box: dict, inside: np.ndarray) -> bool:
    """Whether a line of `box`'s letters goes on off the traced balloon `inside`: no balloon of theirs then, but a
    light part of the art that some of them lie on. Erased and lettered as one, half a sentence stayed standing."""
    import cv2

    # With some of the page round it, so a letter that the box cuts shows how much of it lies outside.
    x0, y0 = (max(0, int(box[k]) - _CONTEXT_PX) for k in "xy")
    around = page_mask[y0:int(box["y"]) + int(box["h"]) + _CONTEXT_PX, x0:int(box["x"]) + int(box["w"]) + _CONTEXT_PX]
    own = _box_of(page_mask, box)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(around.astype(np.uint8), connectivity=8)
    here, area = _box_of(labels, {**box, "x": max(0, box["x"]) - x0, "y": max(0, box["y"]) - y0}), _box_of(page, box)
    here = here[:own.shape[0], :own.shape[1]]
    within = np.bincount(here.ravel(), minlength=count)
    on = np.bincount(here[inside].ravel(), minlength=count) / np.maximum(1, within)
    letters = [i for i in range(1, count) if within[i] >= max(_MIN_MASK_PX, _CUT_MIN_COVERED * stats[i][4])]
    held = [i for i in letters if on[i] >= _CUT_MIN_COVERED]
    if not held or (own & inside).sum() < _LINE_MIN_ON_BALLOON * own.sum():
        return False
    # The darker part of a letter, which the model's outline does not always meet.
    ink = np.percentile(area[np.isin(here, held)], 10, axis=0)
    size = float(np.percentile([max(stats[i][2:4]) for i in held], 75))
    rest = [i for i in letters if i not in held and max(stats[i][2:4]) >= _LINE_MIN_SIZE * size
            and np.abs(np.percentile(area[here == i], 10, axis=0) - ink).max() < _LINE_INK_SPREAD]
    edge = _letters_in_the_edge(page_mask, box, inside)
    line = [i for i in rest if (edge[here == i].mean() >= _CUT_MIN_COVERED or on[i] >= _LINE_CROSSING_SHARE)
            and any(_in_line(stats[i][:4], stats[j][:4], size) for j in held)]
    while more := [i for i in (*rest, *held) if i not in line
                   and any(_in_line(stats[i][:4], stats[j][:4], size) for j in line)]:
        line += more
    off = [i for i in line if i not in held]
    return within[off].sum() >= _LINE_MIN_OFF_SHARE * own.sum() \
        and any(edge[here == i].mean() < _CUT_MIN_COVERED for i in off)


_FIGURE_CUTS_IN = 0.87  # of the hull of a balloon's inside; a burst's spikes leave more of it
_OPEN_SIDE_SHARE = 0.8  # of a side of the box, which a balloon's round outline leaves sooner


def _open_beside_a_figure(inside: np.ndarray) -> bool:
    """Whether the `inside` traced in a box is the light ground beside a figure, not a balloon: it runs on past a
    whole side of the box, and hair or a sleeve cuts deep into it. English set across it lay on the hair."""
    import cv2

    if max(side.mean() for side in (inside[0], inside[-1], inside[:, 0], inside[:, -1])) < _OPEN_SIDE_SHARE:
        return False
    pieces, _ = cv2.findContours(inside.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    piece = max(pieces, key=cv2.contourArea)
    return cv2.contourArea(piece) < _FIGURE_CUTS_IN * cv2.contourArea(cv2.convexHull(piece))


def _holes_in_letters(letters: np.ndarray, inside: np.ndarray) -> np.ndarray:
    """The holes in a balloon's `inside` that its `letters` cover: bits of the letters, whatever cuts these off.
    What runs off the box lies past the balloon, and can be a neighbour's letter."""
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats((~inside).astype(np.uint8), connectivity=8)
    covered = np.bincount(labels[letters].astype(np.intp), minlength=count)
    held = covered >= _CUT_MIN_COVERED * stats[:, cv2.CC_STAT_AREA]
    held[np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]).astype(np.intp)] = False
    held[0] = False
    return held[labels.astype(np.intp)]


_END_MARKS = "…・.!?！？‥"
_END_MARK_PIECES = {"…": 3, "‥": 2, "!": 2, "?": 2, "！": 2, "？": 2}
_END_MARK_MIN_PX = 4  # smaller ones are specks of a saved picture
_END_MARK_SIZE = 1.2  # of a letter's width, for the longer side of a dot or a "!"


def _unread_end(page: np.ndarray, page_mask: np.ndarray, box: dict) -> np.ndarray:
    """The "...!!" that closes a column of loose text and that the mask does not have, as a mask of `box`: marks
    under the last letter, in line with the column and as dark. The model takes them for the picture's."""
    import cv2

    own, area = _box_of(page_mask, box), _box_of(page, box)
    end, none = np.zeros(own.shape, bool), np.zeros(own.shape, bool)
    text = (box.get("source_text") or "").strip()
    closing = text[len(text.rstrip(_END_MARKS)):]
    if not closing or box["h"] < 2 * box["w"] or not own.any():
        return none
    # The column's own letters: furigana beside them is narrower, and ends elsewhere.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(own.astype(np.uint8), connectivity=8)
    widest = max(stats[i][2] for i in range(1, count))
    column = [stats[i] for i in range(1, count) if stats[i][2] >= widest / 2]
    left, right = min(s[0] for s in column), max(s[0] + s[2] for s in column)
    last = max(s[1] + s[3] for s in column)
    gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
    ink = float(np.percentile(gray[own], 10))
    count, labels, stats, centres = cv2.connectedComponentsWithStats(
        (gray < ink + _LINE_INK_SPREAD).astype(np.uint8), connectivity=8)
    left_to_find = sum(_END_MARK_PIECES.get(c, 1) for c in closing)
    for i in range(1, count):
        x, y, w, h, area_px = stats[i]
        if y >= last - 1 and left <= centres[i][0] <= right and max(w, h) <= _END_MARK_SIZE * widest \
                and x > 0 and x + w < own.shape[1]:
            end |= labels == i
            left_to_find -= area_px >= _END_MARK_MIN_PX
    # More of them than the text closes with is a drawing.
    return none if left_to_find < 0 else end


def _box_of(page_mask: np.ndarray, box: dict) -> np.ndarray:
    y, x = max(0, int(box["y"])), max(0, int(box["x"]))
    return page_mask[y:int(box["y"]) + int(box["h"]), x:int(box["x"]) + int(box["w"])]


def at_its_letters(page: np.ndarray, page_mask: np.ndarray, box: dict, inside) -> dict:
    """`box`, or the box of its letters alone, as floating text, when hardly any of them lie on `inside`, the
    balloon traced in it, or their line runs on past its edge: a white dog's head above the sign it holds was erased
    and lettered as its balloon, and so was the light sky behind the middle of a cry."""
    own = _box_of(page_mask, box)
    by_hand = box.get("locked") or ("kind_confidence" in box and box["kind_confidence"] is None)
    if inside is None or by_hand or np.shape(inside) != own.shape or own.mean() < _WHOLE_TEXT_SHARE \
            or ((own & np.asarray(inside, bool)).sum() > _STRAY_LETTERS_SHARE * own.sum()
                and not _runs_over_the_edge(page, page_mask, box, np.asarray(inside, bool))
                and (box.get("kind_rule") == "light" or not _open_beside_a_figure(np.asarray(inside, bool)))):
        return box
    rows, columns = np.flatnonzero(own.any(axis=1)), np.flatnonzero(own.any(axis=0))
    # A few letters in a corner are a neighbour's, beside a text of its own that the mask missed.
    if max(np.ptp(rows) / own.shape[0], np.ptp(columns) / own.shape[1]) < _WHOLE_TEXT_SPAN:
        return box
    top, left = max(0, int(rows[0]) - _ALONE_PAD_PX), max(0, int(columns[0]) - _ALONE_PAD_PX)
    bottom = min(own.shape[0], int(rows[-1]) + 1 + _ALONE_PAD_PX)
    right = min(own.shape[1], int(columns[-1]) + 1 + _ALONE_PAD_PX)
    return {**box, "kind_rule": "light", "no_balloon": True, "x": max(0, box["x"]) + left, "y": max(0, box["y"]) + top,
            "w": right - left, "h": bottom - top}


def holds_lettering(page_mask: np.ndarray, box: dict) -> bool:
    """False when the model found nothing in `box`."""
    return int(_box_of(page_mask, box).sum()) >= _MIN_MASK_PX


def _span(own: np.ndarray) -> tuple:
    """The share of the box's height and of its width that its lettering `own` reaches across."""
    rows, columns = np.flatnonzero(own.any(axis=1)), np.flatnonzero(own.any(axis=0))
    return np.ptp(rows) / own.shape[0], np.ptp(columns) / own.shape[1]


def only_specks(page: np.ndarray, page_mask: np.ndarray, box: dict) -> bool:
    """Whether `page_mask` has something of the dark marks in `box`, but next to nothing."""
    import cv2

    own, gray = _box_of(page_mask, box), cv2.cvtColor(_box_of(page, box), cv2.COLOR_BGR2GRAY).astype(np.int16)
    ink = gray < np.median(gray) - _STROKE_CONTRAST
    return bool(own.any() and (own & ink).sum() < _SPECKS_SHARE * ink.sum())


def found_an_effect(page_mask: np.ndarray, box: dict, letters: int) -> bool:
    """Whether `page_mask` has all of a sound effect's `letters` (their count) in `box`, not just one of them:
    the rest would stay standing."""
    import cv2

    own = _box_of(page_mask, box)
    if int(own.sum()) < _MIN_MASK_PX:
        return False
    down, across = _span(own)
    reach = down if box["h"] >= box["w"] else across
    marks = cv2.connectedComponents(own.astype(np.uint8), connectivity=8)[0] - 1
    return reach >= _EFFECT_SPAN or (marks >= letters and reach >= _SMALL_EFFECT_SPAN)


def lettering_beside_a_drawing(page: np.ndarray, page_mask: np.ndarray, box: dict) -> bool:
    """Whether `box` holds a drawing as well as lettering, and the mask can be trusted to have all of the
    lettering: it spans the box, or the rest of the box is too solid to be letters. Anything less can be
    a word the model missed, which only an erase of the whole box removes."""
    import cv2

    own, area = _box_of(page_mask, box), _box_of(page, box)
    if int(own.sum()) < _MIN_MASK_PX or region_erase_mask(page_mask, box).mean() >= _LOOSE_BOX_SHARE:
        return False
    if min(_span(own)) >= _LOOSE_BOX_SPAN:
        return True
    _level, dark = cv2.threshold(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY), 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    same_tone = dark if dark[own].mean() >= 0.5 else 1 - dark
    radius = float(cv2.distanceTransform(same_tone, cv2.DIST_L2, 5).max())
    return radius >= _SOLID_RADIUS_SHARE * min(own.shape)


def clear_on_flat_ground(page: np.ndarray, page_mask: np.ndarray, box: dict) -> bool:
    """Paints the whole of a sign's or sound effect's `box` in the one flat colour all round it (in place).
    False, with nothing painted, when the ground is not flat or the box holds more than lettering and its rim."""
    pad, h, w = _ALONE_PAD_PX, *page.shape[:2]
    y0, x0 = max(0, int(box["y"]) - pad), max(0, int(box["x"]) - pad)
    area = np.s_[y0:min(h, int(box["y"]) + int(box["h"]) + pad), x0:min(w, int(box["x"]) + int(box["w"]) + pad)]
    letters, edge = page_mask[area], np.ones(page_mask[area].shape, bool)
    edge[_ALONE_RING_PX:-_ALONE_RING_PX, _ALONE_RING_PX:-_ALONE_RING_PX] = False
    if int(letters.sum()) < _MIN_MASK_PX:
        return False
    colour = np.median(page[area][edge], axis=0)
    off = np.abs(page[area].astype(np.int16) - colour).max(axis=2)
    reach = min(_RIM_MAX_PX, max(_FRINGE_PX, round(_RIM_SHARE * min(int(box["w"]), int(box["h"])))))
    marks = off > _FLAT_ART_CONTRAST
    if marks[edge].mean() > _NOISE_SHARE or (marks & ~_grown(letters, reach)).any():
        return False
    rows, columns = np.flatnonzero(marks.any(axis=1)), np.flatnonzero(marks.any(axis=0))
    if not rows.size or marks.sum() > _PLATE_SHARE * np.ptp(rows) * np.ptp(columns):
        return False
    page[area] = colour
    return True


_GLYPH_FILL = 0.6  # share of a solid coloured block the model reads as lettering when the block is a glyph


def caption_letters(page_mask: np.ndarray, mask: np.ndarray, box: dict, blocks=()) -> np.ndarray:
    """`mask` (0/255, page-sized), or the model's own where `mask` misses most of the lettering in `box`:
    it is read from brightness, and pale coloured letters do not stand out in that. Where the model
    found far less than `mask` holds, it is the one that missed the lettering. `blocks`: solid coloured
    rectangles (x0, y0, x1, y1) in the box; one with letters on it is a tag, which stays."""
    import cv2

    own, letters = _box_of(page_mask, box), region_erase_mask(page_mask, box)
    if own.sum() < _MIN_MASK_PX or letters.sum() < 0.5 * np.count_nonzero(mask) \
            or (_box_of(mask, box) > 0)[own].mean() >= 0.5:
        return mask
    out = np.zeros_like(mask)
    _box_of(out, box)[:] = letters * np.uint8(255)
    # A tip of a letter in a gap between the others is what the fill would go on from.
    out = np.asarray(cv2.morphologyEx(out, cv2.MORPH_CLOSE, np.ones((_ERASE_DILATION_PX,) * 2, np.uint8)))
    for x0, y0, x1, y1 in blocks:
        if page_mask[y0:y1, x0:x1].mean() < _GLYPH_FILL:
            out[y0:y1, x0:x1] = 0
    return out


def without_art(page: np.ndarray, page_mask: np.ndarray, mask: np.ndarray, box: dict) -> np.ndarray:
    """`mask` (0/255, page-sized, over the lettering of `box`) without the drawings that run out of the
    box and that the model read no lettering in."""
    ys, xs = np.nonzero(mask)
    area = np.s_[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    spared, _ = _spare_art(page, page_mask, mask[area] > 0, int(xs.min()), int(ys.min()), box)
    out = np.zeros_like(mask)
    out[area] = spared.astype(mask.dtype) * 255
    return out


_FLAT_RING_PX = 6  # page round the lettering that shows what it was drawn on
_FLAT_SPREAD = 8  # one flat colour varies less than this, JPEG noise included
_FLAT_SHARE = 0.95  # of the ring; faint print next to the lettering can take the rest
_FLAT_ART_CONTRAST = 20  # a drawn mark, even a pale one, differs from the flat colour by at least this
_FLAT_ART_PX = 3
_FLAT_CLEAR_SHARE = 0.6  # of the ring; with more of it drawn on, the lettering lies on a picture
_FREE_CLEAR_SHARE = 0.4  # both where no mark meets the lettering: it stands on paper, close to a drawing
_FREE_FLAT_SHARE = 0.9
_STRETCH_PX = 30  # of floating lettering, looked at on its own where the whole of it stands on no flat ground
_LETTER_END_PX = 3  # a letter cut by its box sticks out of the patch by no more
_LETTER_ENDS_SHARE = 0.03  # of the patch; more of them are a pattern or a drawing it lies on
_SHADE_STEP = 3  # between the two halves of the ring
_MARKED_SHARE = 0.25  # of a balloon's paper; its outline and loose bits of letters take less
_LOOSE_MARKS_MAX = 4  # beside lettering: as many can be missed bits of letters, more are dots or hatching
_PX_PER_MARK = 300  # beside long lettering there can be more of them, but a screen has a dot every 150 px or less
_PX_PER_SPECK = 150  # the same for the pale specks of a saved picture, which come closer together
_FRAME_SHARE = 0.7  # of the height or width; a letter can hide a part of it
_FRAME_MAX_LINES = 3  # in one direction: the frames of two panels, and one that has a double line
_LOOSE_MARKS_SHARE = 0.1  # of the lettering's own patch
_SPECK_PX = 4  # a mark no larger is noise from a saved picture, not a dot of a pattern
_LETTER_INK_SHARE = 0.5  # of the lettering's own contrast, which any bit of it reaches somewhere
_OUTLINE_PX = 8  # a mark this close to what lies outside a balloon can be its outline


def _grown(mask: np.ndarray, px: int) -> np.ndarray:
    import cv2

    return cv2.dilate(mask.astype(np.uint8), np.ones((2 * px + 1,) * 2, np.uint8)) > 0


def _balloon_marks(roi: np.ndarray, mask: np.ndarray, blocked: np.ndarray) -> tuple | None:
    """(outline, loose): the marks beside the lettering `mask` (0/255) of a balloon that are no drawing in
    it. `blocked` is all but the balloon's inside, and seldom covers its outline in full. A small mark that
    touches nothing of `blocked` is a bit of a letter that the mask missed. None for a balloon whose paper
    has no one colour to tell a mark by."""
    import cv2

    own = ~blocked & (mask == 0)
    if not own.any():
        return None
    off = np.abs(roi.astype(np.int16) - np.median(roi[own], axis=0)).max(axis=2)
    marks = own & (off > _FLAT_ART_CONTRAST)
    if marks.sum() > _MARKED_SHARE * own.sum():
        return None
    count, labels, stats, _ = cv2.connectedComponentsWithStats((marks | blocked).astype(np.uint8), connectivity=8)
    loose = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) <= _STROKE_MAX_PX
    # Between two letters, a pale line drawn behind them is as small as a bit of a letter.
    ink = off > _LETTER_INK_SHARE * np.percentile(off[mask > 0], 90) if mask.any() else marks
    loose &= (stats[:, cv2.CC_STAT_AREA] <= _SPECK_PX) | np.isin(np.arange(count), labels[ink])
    loose[0] = False
    loose[np.unique(labels[blocked])] = False
    near_edge = cv2.distanceTransform((~blocked).astype(np.uint8), cv2.DIST_L2, 5) <= _OUTLINE_PX
    return marks & near_edge, loose[labels]


def _letter_ends(off: np.ndarray, patch: np.ndarray, ring: np.ndarray) -> np.ndarray:
    """The ends of letters that stick out of `patch`, whose box cut them, with their soft edge: marks of `ring`,
    by their contrast `off`, that touch it and soon end. The line of a drawing goes on."""
    import cv2

    marks = ring & (off > _FLAT_ART_CONTRAST)
    count, labels = cv2.connectedComponents(marks.astype(np.uint8), connectivity=8)
    ends = np.isin(np.arange(count), labels[_grown(patch, 1) & marks])
    ends[np.unique(labels[marks & ~_grown(patch, _LETTER_END_PX)]).astype(np.intp)] = False
    ends[0] = False
    found = ends[labels.astype(np.intp)]
    if found.sum() > _LETTER_ENDS_SHARE * patch.sum():
        return np.zeros(patch.shape, bool)
    return _grown(found, 1) & ring


def _patterned(off: np.ndarray, around: np.ndarray) -> bool:
    """Whether the marks of `around`, by their contrast `off`, are the dots or lines of a screen and not a few
    missed bits of letters and specks of noise. Between them the ground is as flat as blank paper."""
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats((around & (off > _FLAT_ART_CONTRAST)).astype(np.uint8),
                                                               connectivity=4)
    clear = (stats[:, cv2.CC_STAT_AREA] > _SPECK_PX) | np.isin(np.arange(count), labels[off > _ART_CONTRAST])
    area = around.sum()
    return bool(clear[1:].sum() > max(_LOOSE_MARKS_MAX, area / _PX_PER_MARK)
                or count - 1 > max(_LOOSE_MARKS_MAX, area / _PX_PER_SPECK))


def _frame_lines(marks: np.ndarray) -> np.ndarray:
    """The straight lines of `marks` that run from one side of its area to the other, with the parts that letters
    hide: a panel's frame. A dash ends short of the sides, and many lines side by side are drawn ones."""
    lines = np.zeros(marks.shape, bool)
    for across, part in ((marks, lines), (marks.T, lines.T)):
        ends = across[:, :_FRINGE_PX].any(axis=1) & across[:, -_FRINGE_PX:].any(axis=1)
        rows = ends & (across.mean(axis=1) >= _FRAME_SHARE)
        if np.count_nonzero(np.diff(rows.astype(np.int8), prepend=0) == 1) <= _FRAME_MAX_LINES:
            part[rows] = True
    return _grown(lines, _FRINGE_PX)


def _missed_letters(page: np.ndarray, labels: np.ndarray, i: int, area: tuple, ring: np.ndarray, colour) -> np.ndarray:
    """The few small marks of `ring` (a part of `area`) that are bits of letters which the mask missed, a
    little grown. `labels` == `i`: the lettering that the ring goes round, `colour`: its ground."""
    import cv2

    # Seen whole: the end of a long line beside the lettering is as small as a letter.
    y0, x0 = max(0, area[0].start - _STROKE_MAX_PX), max(0, area[1].start - _STROKE_MAX_PX)
    wide = np.s_[y0:area[0].stop + _STROKE_MAX_PX, x0:area[1].stop + _STROKE_MAX_PX]
    patch = labels[wide] == i
    off = np.abs(page[wide].astype(np.int16) - colour).max(axis=2)
    marks = (off > _FLAT_ART_CONTRAST) & ~patch
    whole, stats = cv2.connectedComponentsWithStats(marks.astype(np.uint8), connectivity=8)[1:3]
    top, left = area[0].start - y0, area[1].start - x0
    found = whole[top:top + ring.shape[0], left:left + ring.shape[1]]
    size = stats[:, cv2.CC_STAT_AREA]
    speck = size <= _SPECK_PX
    inked = np.isin(np.arange(len(size)), whole[off > _STROKE_CONTRAST])  # a patch of soft tone is pale
    short = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) <= _STROKE_MAX_PX
    beside = np.unique(found[ring])
    beside = beside[(speck | (inked & short))[beside] & (beside > 0)]
    # Beside a stray dot of the mask, a small mark is a drawing.
    if (~speck[beside]).sum() > _LOOSE_MARKS_MAX or size[beside].sum() > _LOOSE_MARKS_SHARE * patch.sum():
        return np.zeros(ring.shape, bool)
    return _grown(np.isin(found, beside), _FRINGE_PX)


def _shaded(area: np.ndarray, ground: np.ndarray) -> bool:
    """Whether `ground` gets darker from one side of `area` to the other. A slow gradient passes for one flat
    colour round a single column of lettering, and a flat fill shows on it as a stripe."""
    grey = area.max(axis=2)
    for axis in (0, 1):
        at = np.nonzero(ground)[axis]
        middle = np.median(at)
        first, second = grey[ground][at < middle], grey[ground][at > middle]
        if first.size and second.size and abs(float(np.median(first)) - float(np.median(second))) > _SHADE_STEP:
            return True
    return False


def _stretches(labels: np.ndarray, i: int, whole: tuple) -> Iterator[tuple]:
    """`labels` == `i`, with the box `whole`, cut across its longer side into pieces of about a letter: for
    each its own labels and its box. None when it is no longer than two."""
    x, y, w, h = whole
    count = max(w, h) // _STRETCH_PX
    cuts = [round(k * max(w, h) / count) for k in range(count + 1)] if count > 1 else []
    for a, b in zip(cuts, cuts[1:]):
        at = (x, y + a, w, b - a) if h >= w else (x + a, y, b - a, h)
        part = np.s_[at[1]:at[1] + at[3], at[0]:at[0] + at[2]]
        piece = np.zeros_like(labels)
        piece[part] = np.where(labels[part] == i, i, 0)
        yield piece, at


def fill_flat_ground(page: np.ndarray, mask: np.ndarray, blocked: np.ndarray | None = None,
                     art: np.ndarray | None = None, floating: bool = False) -> np.ndarray:
    """Fills each patch of `mask` (0/255) that lies on one flat colour with that colour (in place), and
    returns the rest of `mask` for the model: that goes on from any print touching the patch, or draws a
    faint scribble or a grey blot in the middle of a wide one. `blocked`: what lies outside a balloon.
    `art`: marks that were kept out of `mask`; only the rim beside them is left to the model. `floating`:
    the lettering stands on the page, so a mark it touches is a drawing or a panel's frame, never its own outline."""
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    rest, r = mask.copy(), _FLAT_RING_PX
    ground, kept = mask == 0, np.zeros(mask.shape, bool)
    # Paper found round floating text goes up to its drawings, so what meets the lettering there is one of them.
    on_paper = floating and blocked is not None
    if art is not None and not on_paper:
        kept = art
    if floating:
        blocked = None
    if blocked is None and ground.any():
        off = np.abs(page.astype(np.int16) - np.median(page[ground], axis=0)).max(axis=2)
        kept = kept | _frame_lines(off > _ART_CONTRAST)
    if blocked is not None:
        marks = _balloon_marks(page, mask, blocked)
        if marks is None:
            return rest
        outline, loose = marks
        ground &= ~blocked & ~_grown(loose, _FRINGE_PX)
        kept = kept | outline
    rim = _grown(kept, _TONE_ART_GAP_PX)
    ground &= ~rim
    beside = (mask == 0) & ~rim
    if blocked is not None:
        beside &= ~blocked
        rim |= blocked  # a letter over the outline: the model draws the outline on

    def flat(labels: np.ndarray, i: int, at: tuple, most: int) -> tuple | None:
        """(area, the pixels to fill there, their colour) where the patch lies on one flat colour and at
        `most` as many marks meet it, or () on a shaded ground or a screen."""
        x, y, w, h = at
        area = np.s_[max(0, y - r):y + h + r, max(0, x - r):x + w + r]
        patch = labels[area] == i
        ring = _grown(patch, r) & ground[area]
        if not ring.any():
            return None
        colour = np.median(page[area][ring], axis=0)
        off = np.abs(page[area].astype(np.int16) - colour).max(axis=2)
        # Beside a drawing's lines, a faint end or a small mark is as likely one of them.
        apart = floating and (art is None or not (art[area] & _grown(patch, r)).any())
        if apart:
            patch = patch | _letter_ends(off, patch, ring)
            ring &= ~patch
        around = _grown(patch, r) & beside[area] & ~patch
        if _patterned(off, around):
            return ()
        if on_paper or apart:
            ring &= ~_missed_letters(page, labels, i, area, ring, colour)
        # Only the model can continue a mark that runs into the patch. A pale one that meets it in a
        # single place does not run through it: it is print that begins beside the lettering.
        meets = _grown(patch, _FRINGE_PX) & ring & (off > _FLAT_ART_CONTRAST)
        places = cv2.connectedComponents(_grown(meets, r).astype(np.uint8))[0] - 1
        clear = ring & ~_grown(ring & (off > _FLAT_ART_CONTRAST), _FRINGE_PX)
        clear_share, flat_share = _FLAT_CLEAR_SHARE, _FLAT_SHARE
        if not meets.any() and (floating or not (patch & rim[area]).any()):
            clear_share, flat_share = _FREE_CLEAR_SHARE if floating else clear_share, _FREE_FLAT_SHARE
        if clear.any() and _shaded(page[area], clear):
            return ()
        # Of a line that runs from a plain pane over its frame onto a mottled wall, the letters on the pane are
        # still looked at on their own. Where no mark meets the line it can be a soft gradient, which that would stripe.
        if clear.any() and (off[clear] <= _FLAT_SPREAD).mean() < flat_share:
            return None if floating and places else ()
        if clear.any() and clear.sum() >= clear_share * ring.sum() and places <= most \
                and (meets & (off > _STROKE_CONTRAST)).sum() <= _FLAT_ART_PX:
            return area, patch & ~rim[area], colour
        return None

    for i in range(1, count):
        whole = tuple(int(v) for v in stats[i, :4])
        fills = [flat(labels, i, whole, 0 if on_paper else 1)]
        if fills == [None] and (floating or blocked is None):
            # A long line of letters that meets a drawing at one end stands on blank paper for the rest of it.
            # Between two such places the drawing can run on under the letters.
            fills = [flat(piece, i, at, 0) for piece, at in _stretches(labels, i, whole)]
            met = [n for n, fill in enumerate(fills) if not fill]
            fills = [fill for n, fill in enumerate(fills) if not met or not met[0] <= n <= met[-1]]
        for area, patch, colour in filter(None, fills):
            page[area][patch] = colour
            rest[area][patch] = 0
    return rest


def fill_flat_ground_round(page: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """fill_flat_ground() for a `mask` of the whole `page`, looking only at the area round it: a tall page has too
    many pixels to go through for each caption, and a frame beside one is no line right across the page."""
    rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    area = np.s_[max(0, int(rows[0]) - _CONTEXT_PX):int(rows[-1]) + 1 + _CONTEXT_PX,
                 max(0, int(cols[0]) - _CONTEXT_PX):int(cols[-1]) + 1 + _CONTEXT_PX]
    rest = mask.copy()
    rest[area] = fill_flat_ground(page[area], mask[area])
    return rest


def _model_fill(page: np.ndarray, roi: np.ndarray, mask: np.ndarray, x0: int, y0: int) -> np.ndarray:
    """`roi`, the area of `page` at x0, y0, with its `mask` (0/255) drawn by the model, which sees the picture
    round it, unless that makes the area too large for it."""
    from scanlate.scanlate_lama import _ML_MAX_PIXELS, _run_ml_inpaint

    rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    pad = _ART_CONTEXT_PX
    wy0, wx0 = max(0, y0 + int(rows[0]) - pad), max(0, x0 + int(cols[0]) - pad)
    wide = np.s_[wy0:y0 + int(rows[-1]) + 1 + pad, wx0:x0 + int(cols[-1]) + 1 + pad]
    if page[wide].shape[0] * page[wide].shape[1] > _ML_MAX_PIXELS:
        return _run_ml_inpaint(roi, mask, allow_download=False)
    here = np.s_[y0:y0 + roi.shape[0], x0:x0 + roi.shape[1]]
    seen, erase = page.copy(), np.zeros(page.shape[:2], np.uint8)
    seen[here], erase[here] = roi, mask
    seen[wide] = _run_ml_inpaint(seen[wide], erase[wide], allow_download=False)
    return seen[here]


def erase_region(page: np.ndarray, box: dict, page_mask: np.ndarray, inside=None) -> bool:
    """Paints out the masked lettering of `box` in `page` (BGR, in place). `inside`, when it
    has the box's shape, limits the erase to the balloon so its outline and the art survive.
    False when the box has no lettering mask, so the caller keeps the current erase."""
    import cv2

    from scanlate.scanlate_lama import _run_ml_inpaint, lama_ml_weights_cached

    # A drawn mark of another colour that the model caught with the lettering (a tongue under a sign) stays.
    page_mask = page_mask & ~scanlate_glow_erase.drawn_marks(page, page_mask, box)
    local = region_erase_mask(page_mask, box)
    h, w = page.shape[:2]
    x0, y0 = max(0, int(box["x"])), max(0, int(box["y"]))
    own = page_mask[y0:y0 + local.shape[0], x0:x0 + local.shape[1]]
    balloon = None
    if inside is not None and np.shape(inside) == local.shape:
        balloon = np.asarray(inside, bool)
        inside = balloon | _letters_in_the_edge(page_mask, box, balloon) | _holes_in_letters(local, balloon)
        if box.get("kind_rule") == "light":
            # Floating text mostly, whose "inside" leaves out letters that touch art. Not the whole growth:
            # some of these are balloons, and it reaches over the outline.
            inside = np.asarray(inside, bool) | whole_letters(page_mask, box, _STROKE_GROW_PX)
            if (end := _unread_end(page, page_mask, box)).any():
                end = cv2.dilate(end.astype(np.uint8), np.ones((2 * _STROKE_GROW_PX + 1,) * 2, np.uint8)) > 0
                local, inside = local | end, inside | end
        local = local & np.asarray(inside, bool)
        own = own & np.asarray(inside, bool)
    # The model misses very small lettering ("..."). The grown edge of a neighbour's lettering
    # must not pass for this box's own, or the caller skips the erase that would remove it.
    if not own.any() or int(local.sum()) < _MIN_MASK_PX:
        return False
    # The dots of an ellipsis that a tight box leaves just outside it go with the text.
    dots = scanlate_glow_erase.trailing_dots(page, box, page_mask) if inside is None else []
    ax0, ay0 = max(0, x0 - _CONTEXT_PX), max(0, y0 - _CONTEXT_PX)
    ax1, ay1 = min(w, x0 + local.shape[1] + _CONTEXT_PX), min(h, y0 + local.shape[0] + _CONTEXT_PX)
    if dots:
        ax1 = min(w, max(ax1, max(d[2] for d in dots) + _CONTEXT_PX))
    roi = page[ay0:ay1, ax0:ax1]
    in_box = np.s_[y0 - ay0:y0 - ay0 + local.shape[0], x0 - ax0:x0 - ax0 + local.shape[1]]
    found, blocked = np.zeros(roi.shape[:2], bool), np.zeros(roi.shape[:2], bool)
    found[in_box] = local
    for dx0, dy0, dx1, dy1 in dots:
        found[max(0, dy0 - ay0):dy1 - ay0, max(0, dx0 - ax0):dx1 - ax0] = True
    if inside is not None and np.shape(inside) == local.shape:
        blocked[in_box] = ~np.asarray(inside, bool)
    # Without a balloon's outline to mistake for a stroke, a big title's strokes can be as long as they are.
    longest = _STROKE_MAX_PX if blocked.any() else max(_STROKE_MAX_PX, _BIG_STROKE_SHARE * min(local.shape))
    floating = box.get("kind_rule") == "light"
    # The "inside" of floating text ends at any mark, so it is no outline that a stroke may not touch.
    cut = _cut_strokes(roi, found, np.zeros_like(blocked) if floating else blocked, in_box, longest)
    spared, art = _spare_art(page, page_mask, found, ax0, ay0)
    erase = spared | cut
    beyond = None
    if balloon is not None:
        beyond = np.ones(roi.shape[:2], bool)
        beyond[in_box] = ~balloon
    # After the spare: the glow's own colour reaches far from the letters, which the spare takes for art.
    glow = scanlate_halo.sample_glow_of_lettering(page, box, page_mask)
    extra = scanlate_glow_erase.haze_beyond(roi, found)
    if glow is not None:
        extra |= scanlate_glow_erase.glow_beyond(roi, found, glow)
    own_roi = np.zeros(roi.shape[:2], bool)
    own_roi[in_box] = own
    shadow = None
    if beyond is not None and art is None:
        shadow = scanlate_glow_erase.shadow_on_paper(roi, found, beyond)
    if shadow is not None:
        extra |= shadow
    extra |= (scanlate_glow_erase.dark_halo_beyond if box.get("dark_edge") else scanlate_glow_erase.pale_halo_beyond)(roi, own_roi)
    if extra.any():
        if inside is not None and np.shape(inside) == local.shape:
            # A balloon's outline and the art round it are not glow: only what lies inside the balloon goes.
            within = np.zeros(roi.shape[:2], bool)
            within[in_box] = np.asarray(inside, bool)
            extra &= within
        erase |= extra
    if art is not None:
        roi, erase = _fill_two_tones(roi, erase, art)
    elif not blocked.any() or box.get("kind_rule") == "light":
        roi, erase = scanlate_flat_tone.fill_two_colours(roi, erase, page_mask[ay0:ay1, ax0:ax1])
    roi_mask = erase.astype(np.uint8) * 255
    roi = roi.copy()
    if shadow is not None:
        roi_mask[scanlate_glow_erase.fill_with_paper(roi, erase, blocked)] = 0
    roi_mask = fill_flat_ground(roi, roi_mask, beyond, art, floating)
    erased_px = np.count_nonzero(roi_mask)
    painted = roi if not erased_px else None
    if painted is None and lama_ml_weights_cached():
        try:
            # In a balloon the model would take the art outside it for what its paper goes on with, and it draws
            # a bit of that art into the place of one small letter.
            near = (balloon is not None and not floating) or erased_px < _WIDE_VIEW_MIN_PX
            painted = (_run_ml_inpaint(roi, roi_mask, allow_download=False) if near
                       else _model_fill(page, roi, roi_mask, ax0, ay0))
        except Exception:
            painted = None  # Telea below: one failed fill must not lose the page
    if painted is None:
        painted = cv2.inpaint(roi, roi_mask, 5, cv2.INPAINT_TELEA)
    page[ay0:ay1, ax0:ax1] = painted
    return True


_MISSED_SHARE = 0.5  # of the pixels found; the lines of a hand beside a caption made up 0.35 of them
_LETTER_FILL = 0.2  # of the box round a letter that is ink; a line of the drawing has less


def _missed_a_column(page: np.ndarray, page_mask: np.ndarray, box: dict) -> bool:
    """Whether marks in `box` as large and as dark as the letters in `page_mask` are not in it, and are many: a
    second column that the model passed over. What touches the edge of the box can be the frame of a board."""
    import cv2

    own, area = _box_of(page_mask, box), _box_of(page, box)
    count, _, stats, _ = cv2.connectedComponentsWithStats(own.astype(np.uint8), connectivity=8)
    size = float(np.percentile(stats[1:count, 2:4].max(axis=1), 75))
    ink = np.abs(area.astype(np.int16) - np.percentile(area[own], 10, axis=0)).max(axis=2) < _LINE_INK_SPREAD
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    covered = np.bincount(labels[own].astype(np.intp), minlength=count)
    missed = sum(int(px) for i, (x, y, w, h, px) in enumerate(stats)
                 if i and _LINE_MIN_SIZE * size <= max(w, h) <= min(2 * size, 2 * min(w, h))
                 and covered[i] < _SPECKS_SHARE * px and px >= _LETTER_FILL * w * h
                 and x > 0 and y > 0 and x + w < own.shape[1] and y + h < own.shape[0])
    return missed >= _MISSED_SHARE * int(own.sum())


def erase_plain_letters(page: np.ndarray, box: dict, page_mask: np.ndarray) -> bool:
    """erase_region() for a caption without a glow whose letters the model found from end to end: the wide patch
    that a glow needs took the board or the sheet of paper that the letters stand on. False when it is not one."""
    own = _box_of(page_mask, box)
    return int(own.sum()) >= _MIN_MASK_PX and max(_span(own)) >= _WHOLE_TEXT_SPAN \
        and scanlate_halo.sample_glow_of_lettering(page, box, page_mask) is None and not _missed_a_column(page, page_mask, box) \
        and erase_region(page, {**box, "kind_rule": "light"}, page_mask)


def stats_line(used: bool, regions: int, mask_seconds: float, total_seconds: float) -> str:
    """One line for the page's run notes: which erase ran, timings, peak VRAM, regions.
    Numbers only, no page content, so it is safe to paste into a bug report."""
    method = "hisam" if used else "threshold (Hi-SAM on, no mask made: unavailable or failed)"
    vram_part = f", peak VRAM {_last_peak_vram_mb:.0f} MB" if used and _last_peak_vram_mb else ""
    return (f"erase={method}; mask {mask_seconds:.2f}s, mask+erase {total_seconds:.2f}s, "
            f"{regions} regions{vram_part}")
