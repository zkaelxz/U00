"""Owns the opt-in Hi-SAM text mask: which pixels of a page are lettering, used to erase it."""
from __future__ import annotations

import os
import threading

import numpy as np

import model_pins
import vram
from scanlate import scanlate_glow_erase, scanlate_halo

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


def text_mask(bgr: np.ndarray) -> np.ndarray:
    """Boolean page-sized mask of lettering pixels (not dilated)."""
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
_MIN_MASK_PX = 20  # fewer pixels are specks, not lettering
_LOOSE_BOX_SHARE = 0.5  # a box the grown lettering covers less of than this holds something else too
_LOOSE_BOX_SPAN = 0.8  # of the box's width and height, from the first letter to the last
_SOLID_RADIUS_SHARE = 0.2  # of the box's short side; even a single bold character's strokes are thinner


_STROKE_CONTRAST = 60  # an ink mark differs from its flat ground by at least this
_STROKE_MAX_PX = 40  # longer marks in a balloon are art or its outline
_BIG_STROKE_SHARE = 0.5  # of the short side of a box without a balloon
_STROKE_MIN_COVERED = 0.5  # less of it under the mask is a passing outline or a neighbour's letter
_STROKE_GROW_PX = 2  # covers a stroke's soft edge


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
    covered = np.bincount(labels[mask].astype(np.intp), minlength=count) >= _STROKE_MIN_COVERED * stats[:, cv2.CC_STAT_AREA]
    whole = (small & covered)[labels]
    grown = cv2.dilate(whole.astype(np.uint8), np.ones((2 * _STROKE_GROW_PX + 1,) * 2, np.uint8)) > 0
    return whole | (grown & ~ink & ~blocked)


_ART_CONTRAST = 45  # a drawn mark differs from the ground round it by at least this
_ART_REACH_PX = 16  # a mark that gets this far from all lettering is art; a letter's halo stays closer
_ART_WINDOW_PX = 32  # page round the box that is looked at, so a mark can show how far it goes
_BOX_SLACK_PX = 12  # a letter runs out of a tight box by less than this
_FRINGE_PX = 2  # a letter's own soft edge, which goes with the letter
_GROUND_PX = 31  # wider than a stroke or outline, narrower than most drawn shapes
_PLAIN_CONTRAST = 4  # a pixel this close to the ground holds nothing of a letter
_HALO_PX = 5  # a halo or glow shows at least this far round a letter
_HALO_CONTRAST = 15
_HALO_SHARE = 0.4  # of the ring round the lettering; a drawn mark passing by touches less of it


def _ground_without(window: np.ndarray, taken: np.ndarray) -> np.ndarray:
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
    off_ground = cv2.absdiff(window, _ground_without(window, fringe)).max(axis=2)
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
    halo = cv2.absdiff(window, _ground_without(window, distance <= _ERASE_DILATION_PX)).max(axis=2) > _HALO_CONTRAST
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


def _box_of(page_mask: np.ndarray, box: dict) -> np.ndarray:
    y, x = max(0, int(box["y"])), max(0, int(box["x"]))
    return page_mask[y:int(box["y"]) + int(box["h"]), x:int(box["x"]) + int(box["w"])]


def holds_lettering(page_mask: np.ndarray, box: dict) -> bool:
    """False when the model found nothing in `box`."""
    return int(_box_of(page_mask, box).sum()) >= _MIN_MASK_PX


def lettering_beside_a_drawing(page: np.ndarray, page_mask: np.ndarray, box: dict) -> bool:
    """Whether `box` holds a drawing as well as lettering, and the mask can be trusted to have all of the
    lettering: it spans the box, or the rest of the box is too solid to be letters. Anything less can be
    a word the model missed, which only an erase of the whole box removes."""
    import cv2

    own, area = _box_of(page_mask, box), _box_of(page, box)
    if int(own.sum()) < _MIN_MASK_PX or region_erase_mask(page_mask, box).mean() >= _LOOSE_BOX_SHARE:
        return False
    rows, columns = np.flatnonzero(own.any(axis=1)), np.flatnonzero(own.any(axis=0))
    if min(np.ptp(rows) / own.shape[0], np.ptp(columns) / own.shape[1]) >= _LOOSE_BOX_SPAN:
        return True
    _level, dark = cv2.threshold(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY), 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    same_tone = dark if dark[own].mean() >= 0.5 else 1 - dark
    radius = float(cv2.distanceTransform(same_tone, cv2.DIST_L2, 5).max())
    return radius >= _SOLID_RADIUS_SHARE * min(own.shape)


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


def fill_flat_ground(page: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Fills each patch of `mask` (0/255) that lies on one flat colour with that colour (in place), and
    returns the rest of `mask` for the model: that goes on from any print touching the patch, or draws a
    faint scribble in the middle of a wide one."""
    import cv2

    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    rest, r = mask.copy(), _FLAT_RING_PX
    for i in range(1, count):
        x, y, w, h = (int(v) for v in stats[i, :4])
        area = np.s_[max(0, y - r):y + h + r, max(0, x - r):x + w + r]
        patch = labels[area] == i
        near = cv2.dilate(patch.astype(np.uint8), np.ones((2 * r + 1,) * 2, np.uint8)) > 0
        ring = near & (mask[area] == 0)
        if not ring.any():
            continue
        colour = np.median(page[area][ring], axis=0)
        off = np.abs(page[area].astype(np.int16) - colour).max(axis=2)
        # Only the model can continue a mark that runs into the patch. A pale one that meets it in a
        # single place does not run through it: it is print that begins beside the lettering.
        places = cv2.connectedComponents(cv2.dilate((ring & (off > _FLAT_ART_CONTRAST)).astype(np.uint8),
                                                    np.ones((2 * r + 1,) * 2, np.uint8)))[0] - 1
        if (off[ring] <= _FLAT_SPREAD).mean() >= _FLAT_SHARE and places <= 1 \
                and (off[ring] > _STROKE_CONTRAST).sum() <= _FLAT_ART_PX:
            page[area][patch] = colour
            rest[area][patch] = 0
    return rest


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
    if inside is not None and np.shape(inside) == local.shape:
        if box.get("kind_rule") == "light":
            # Floating text mostly, whose "inside" leaves out letters that touch art. Not the whole growth:
            # some of these are balloons, and it reaches over the outline.
            inside = np.asarray(inside, bool) | whole_letters(page_mask, box, _STROKE_GROW_PX)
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
    cut = _cut_strokes(roi, found, blocked, in_box, longest)
    spared, art = _spare_art(page, page_mask, found, ax0, ay0)
    erase = spared | cut
    # After the spare: the glow's own colour reaches far from the letters, which the spare takes for art.
    glow = scanlate_halo.sample_glow(page, box) or scanlate_glow_erase.glow_round_letters(roi, found)
    extra = scanlate_glow_erase.haze_beyond(roi, found)
    if glow is not None:
        extra |= scanlate_glow_erase.glow_beyond(roi, found, glow)
    if extra.any():
        if inside is not None and np.shape(inside) == local.shape:
            # A balloon's outline and the art round it are not glow: only what lies inside the balloon goes.
            within = np.zeros(roi.shape[:2], bool)
            within[in_box] = np.asarray(inside, bool)
            extra &= within
        erase |= extra
    if art is not None:
        roi, erase = _fill_two_tones(roi, erase, art)
    roi_mask = erase.astype(np.uint8) * 255
    if inside is None:  # a balloon's own flat ground is evened out afterwards (scanlate_mopup)
        roi = roi.copy()
        roi_mask = fill_flat_ground(roi, roi_mask)
    painted = None if roi_mask.any() else roi
    if painted is None and lama_ml_weights_cached():
        try:
            painted = _run_ml_inpaint(roi, roi_mask, allow_download=False)
        except Exception:
            painted = None  # Telea below: one failed fill must not lose the page
    if painted is None:
        painted = cv2.inpaint(roi, roi_mask, 5, cv2.INPAINT_TELEA)
    page[ay0:ay1, ax0:ax1] = painted
    return True


def stats_line(used: bool, regions: int, mask_seconds: float, total_seconds: float) -> str:
    """One line for the page's run notes: which erase ran, timings, peak VRAM, regions.
    Numbers only, no page content, so it is safe to paste into a bug report."""
    method = "hisam" if used else "threshold (Hi-SAM on, no mask made: unavailable or failed)"
    vram_part = f", peak VRAM {_last_peak_vram_mb:.0f} MB" if used and _last_peak_vram_mb else ""
    return (f"erase={method}; mask {mask_seconds:.2f}s, mask+erase {total_seconds:.2f}s, "
            f"{regions} regions{vram_part}")
