"""
scanlate_detect.py -- find speech bubbles and text regions on a comic page image.

Pure page-geometry detection: reads an image, returns boxes, writes nothing to
the database. Joining boxes lives in scanlate_box_merge, balloon kinds and masks
in scanlate_balloons, panels and webtoon slicing in scanlate_panels, and page
decoding in scanlate_page_decode. Inpainting, rendering, OCR and the page
pipeline live in scanlate.py.
"""

import os
import threading
import time
from typing import Literal, overload

import numpy as np

import model_activity
from lib import device_use
from scanlate import scanlate_tuning
from scanlate.scanlate_box_merge import _LOOSE_TEXT_LABEL, _form_cells, dedupe_overlapping_boxes
from scanlate.scanlate_page_decode import page_bgr, page_gray


@overload
def detect_bubbles_cv(image_path: str, min_area_frac: float | None = None,
                      max_area_frac: float | None = None, debug: Literal[False] = False,
                      image=None, threshold_floor: int | None = None) -> list: ...
@overload
def detect_bubbles_cv(image_path: str, min_area_frac: float | None = None,
                      max_area_frac: float | None = None, *, debug: Literal[True],
                      image=None, threshold_floor: int | None = None) -> tuple[list, list]: ...
def detect_bubbles_cv(image_path: str, min_area_frac: float | None = None,
                       max_area_frac: float | None = None, debug: bool = False, image=None,
                       threshold_floor: int | None = None):
    """
    Heuristic speech-bubble detector for a typical comic page.

    A speech bubble is an ENCLOSED light region: its own outline cuts it off
    from the panel and the page, which reach the page edge. Each light region
    is labelled as it is, with its outline intact (closing the gaps text
    strokes punch through used to erase thin outlines too, so a bubble merged
    with the white page around it and was thrown out). Text strokes then show
    up as holes; filling them gives the bubble's real shape.

    What survives the size, aspect and fill checks must also look like a
    lettered balloon: some ink inside, and none near its outline (screentone,
    hatching and line art reach the edge of a region; lettering keeps clear of
    it). A region with no lettering is kept only when it stands out lighter than
    what surrounds it, as an empty balloon on a toned panel does; an empty white
    shape on a white panel is artwork. The thresholds live in scanlate_tuning.

    Returns boxes sorted top-to-bottom, then right-to-left; the page's reading
    order is decided later (scanlate_regions). Pass debug=True to get the
    rejection reasons back. `image`: the page already decoded as BGR (see
    page_bgr()).
    """
    import cv2
    tune = scanlate_tuning

    min_area_frac = tune.CV_MIN_AREA_FRAC if min_area_frac is None else min_area_frac
    max_area_frac = tune.CV_MAX_AREA_FRAC if max_area_frac is None else max_area_frac
    img = page_bgr(image_path, image)
    if img is None:
        raise ValueError(f"Could not read image: {image_path}")
    h, w = img.shape[:2]
    total_area = float(h * w)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    otsu_val, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    floor = threshold_floor if threshold_floor is not None else tune.CV_LIGHT_FLOOR
    _, light = cv2.threshold(gray, max(otsu_val, floor), 255, cv2.THRESH_BINARY)
    seal = int(tune.CV_SEAL_PX)
    if seal > 0:
        light = cv2.erode(light, np.ones((2 * seal + 1, 2 * seal + 1), np.uint8))
    # 4-connectivity: a diagonal step must not leak a bubble through its outline.
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=4)

    boxes, rejected = [], []
    for i in range(1, n_labels):          # 0 is the dark ink
        x, y, bw, bh = (int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP]),
                        int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT]))
        if bw * bh < total_area * min_area_frac:
            continue                      # specks and letter counters: not worth a reason each
        at_edge = (x <= 1 + seal or y <= 1 + seal
                   or (x + bw) >= (w - 1 - seal) or (y + bh) >= (h - 1 - seal))
        aspect = bw / max(bh, 1)
        if aspect > tune.CV_MAX_ASPECT or aspect < 1.0 / tune.CV_MAX_ASPECT:
            rejected.append((x, y, bw, bh, "implausible aspect ratio"))
            continue
        if bw < tune.CV_MIN_W or bh < tune.CV_MIN_H:
            rejected.append((x, y, bw, bh, "smaller than readable text"))
            continue
        region = (labels[y:y + bh, x:x + bw] == i).astype(np.uint8)
        contours, _ = cv2.findContours(region, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        filled = np.zeros_like(region)
        cv2.drawContours(filled, contours, -1, 1, thickness=-1)
        area = int(filled.sum())
        if area < total_area * min_area_frac:
            rejected.append((x, y, bw, bh, "too small"))
            continue
        if area > total_area * max_area_frac:
            rejected.append((x, y, bw, bh, "too large"))
            continue
        # A bubble fills most of its bounding box; ragged highlights don't.
        if area / float(bw * bh) < tune.CV_MIN_FILL:
            rejected.append((x, y, bw, bh, "too sparse to be a bubble"))
            continue
        outline = max(contours, key=cv2.contourArea)
        hull_len = cv2.arcLength(cv2.convexHull(outline), True)
        if (hull_len and cv2.arcLength(outline, True) / hull_len > tune.CV_MAX_RAGGEDNESS
                and not _burst_rim(filled, outline)):
            rejected.append((x, y, bw, bh, "ragged outline"))
            continue
        problem = _not_lettered(gray, region, filled, contours, x, y)
        if problem:
            rejected.append((x, y, bw, bh, problem))
            continue
        x0, y0 = max(0, x - seal), max(0, y - seal)
        box = {"x": x0, "y": y0, "w": min(w, x + bw + seal) - x0,
               "h": min(h, y + bh + seal) - y0}
        if at_edge:
            box["page_cut"] = True
        boxes.append(box)

    boxes = _split_pinched_boxes(boxes, gray)
    boxes.sort(key=lambda b: (b["y"] // max(int(h * 0.08), 1), -b["x"]))
    if debug:
        return boxes, rejected
    return boxes


_CV_EXTRA_THRESHOLDS = (150, 120)


def detect_bubbles_cv_multi(image_path: str, image=None) -> list:
    """Runs the CV detector at multiple light-floor thresholds (default + lower)
    and merges the results.  Lower thresholds catch tinted/grey balloons the
    high threshold misses."""
    from scanlate.scanlate_box_merge import dedupe_overlapping_boxes
    primary = detect_bubbles_cv(image_path, image=image)
    for floor in _CV_EXTRA_THRESHOLDS:
        extra = detect_bubbles_cv(image_path, image=image, threshold_floor=floor)
        primary.extend(extra)
    if len(primary) <= 1:
        return primary
    return dedupe_overlapping_boxes(primary, iou_threshold=0.3)


_CV_PINCH_THRESHOLDS = (0.35, 0.45, 0.55, 0.65)


def _split_pinched_boxes(boxes: list, gray) -> list:
    """Split CV boxes that contain two touching bubbles joined at a narrow neck.

    The distance transform of a filled bubble shape peaks at the centre; two
    bubbles touching through a pinch have two peaks with a valley between them.
    Thresholding the transform at rising fractions of the peak finds the first
    level where the core splits into 2+ substantial components."""
    import cv2
    tune = scanlate_tuning

    h, w = gray.shape[:2]
    total_area = float(h * w)
    min_area = total_area * tune.CV_PINCH_MIN_BOX_AREA_FRAC
    out = []
    for box in boxes:
        bx, by, bw, bh = box["x"], box["y"], box["w"], box["h"]
        if bw * bh < min_area:
            out.append(box)
            continue
        crop = gray[by:by + bh, bx:bx + bw]
        otsu_val, _ = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        _, light = cv2.threshold(crop, max(otsu_val, 180), 255, cv2.THRESH_BINARY)
        contours, _ = cv2.findContours(light, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            out.append(box)
            continue
        filled = np.zeros_like(light)
        cv2.drawContours(filled, contours, -1, 255, thickness=-1)
        dist = cv2.distanceTransform(filled, cv2.DIST_L2, 5)
        peak = dist.max()
        if peak < 4:
            out.append(box)
            continue
        split_children = None
        split_stats = None
        for frac in _CV_PINCH_THRESHOLDS:
            _, core = cv2.threshold(dist, frac * peak, 255, cv2.THRESH_BINARY)
            core = core.astype(np.uint8)
            n_labels, _, stats, _ = cv2.connectedComponentsWithStats(core, connectivity=8)
            children = []
            for i in range(1, n_labels):
                area_i = int(stats[i, cv2.CC_STAT_AREA])
                if area_i < tune.CV_PINCH_MIN_CHILD_SHARE * bw * bh:
                    continue
                children.append(i)
            if len(children) >= 2:
                split_children = children
                split_stats = stats
                break
        if split_children is None:
            out.append(box)
            continue
        for i in split_children:
            cx = int(split_stats[i, cv2.CC_STAT_LEFT])
            cy = int(split_stats[i, cv2.CC_STAT_TOP])
            cw = int(split_stats[i, cv2.CC_STAT_WIDTH])
            ch = int(split_stats[i, cv2.CC_STAT_HEIGHT])
            pad = int(peak * 0.5)
            nx = max(0, bx + cx - pad)
            ny = max(0, by + cy - pad)
            nx2 = min(w, bx + cx + cw + pad)
            ny2 = min(h, by + cy + ch + pad)
            out.append({"x": nx, "y": ny, "w": nx2 - nx, "h": ny2 - ny})
    return out


def _burst_rim(filled, outline) -> bool:
    """True for a burst (starburst) balloon: its rim is a ring of hairline notches, so the outline
    is ragged, yet there are many of them all round and with them filled in the shape is an oval.
    A white panel that line art cuts has a few notches, or a shape that is not oval."""
    import cv2
    tune = scanlate_tuning
    hull = cv2.convexHull(outline, returnPoints=False)
    if len(outline) < 5 or hull is None or len(hull) < 4:
        return False
    defects = cv2.convexityDefects(outline, hull)
    if defects is None:
        return False
    deep = [d for d in defects.reshape(-1, 4) if d[3] / 256.0 >= tune.CV_BURST_NOTCH_PX]
    if len(deep) < tune.CV_BURST_MIN_NOTCHES:
        return False
    closed = np.zeros_like(filled)
    cv2.drawContours(closed, [cv2.convexHull(outline)], -1, 1, thickness=-1)
    return _oval(closed, [cv2.convexHull(outline)])


def _not_lettered(gray, region, filled, contours, x, y):
    """Why a bubble-shaped light region doesn't hold a balloon's lettering,
    or None when it does. Its marks are the holes in the region: lettering
    keeps clear of the outline and sits in a block, where tone, hatching and
    line art reach the outline or spread across the whole region."""
    import cv2
    tune = scanlate_tuning
    area = int(filled.sum())
    holes = (filled > 0) & (region == 0)
    dist = cv2.distanceTransform(filled, cv2.DIST_L2, 3)
    rim = (filled > 0) & (dist < tune.CV_RIM_FRAC * float(dist.max()))
    if rim.any() and holes[rim].mean() > tune.CV_MAX_RIM_INK:
        return "artwork reaches its outline"
    ys, xs = np.nonzero(holes)
    if len(xs) and ((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1)
                    > tune.CV_MAX_INK_SPREAD * area):
        return "marks spread across it"
    if holes.sum() / float(area) < tune.CV_MIN_INK and not (
            _oval(filled, contours) and _stands_out(gray, filled, x, y)):
        return "no lettering inside"
    return None


def _oval(filled, contours) -> bool:
    """True when the region is close to the ellipse fitted to its outline:
    an empty balloon is oval, a patch of white sky above a dark fill is not."""
    import cv2
    biggest = max(contours, key=cv2.contourArea)
    if len(biggest) < 5:
        return False
    ellipse = np.zeros_like(filled)
    cv2.ellipse(ellipse, cv2.fitEllipse(biggest), 1, thickness=-1)
    inter = float(np.logical_and(ellipse, filled).sum())
    union = float(np.logical_or(ellipse, filled).sum())
    return union > 0 and inter / union >= scanlate_tuning.CV_EMPTY_OVAL_IOU


def _stands_out(gray, filled, x: int, y: int) -> bool:
    """True when the region `filled` (a mask at (x, y)) is clearly lighter
    than a ring a few pixels outside it, past its outline."""
    import cv2
    pad = 14
    ph, pw = gray.shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(pw, x + filled.shape[1] + pad), min(ph, y + filled.shape[0] + pad)
    local = np.zeros((y1 - y0, x1 - x0), np.uint8)
    local[y - y0:y - y0 + filled.shape[0], x - x0:x - x0 + filled.shape[1]] = filled
    near = cv2.dilate(local, np.ones((9, 9), np.uint8))
    far = cv2.dilate(local, np.ones((2 * pad + 1, 2 * pad + 1), np.uint8))
    ring = (far > 0) & (near == 0)
    if not ring.any():
        return False
    roi = gray[y0:y1, x0:x1]
    return float(roi[local > 0].mean()) - float(roi[ring].mean()) >= scanlate_tuning.CV_EMPTY_CONTRAST


def inset_box_for_ocr(box: dict, frac: float | None = None, min_inset: int | None = None,
                      max_inset: int | None = None) -> dict:
    """
    Shrinks a detected bubble box slightly before it's cropped for OCR.

    Found by direct testing: OCRing the box exactly as detected -- border
    included -- can make Tesseract return nothing at all, or a few stray
    characters instead of the real text, because the bubble's own outline
    reads as a large enclosing shape it can't segment past. Trimming a
    small margin off each side keeps the outline out of the crop for the
    common case (straight or gently-curved bubble edges); an unusually
    round bubble can still leave some curve in the corners, since this is
    a plain rectangular inset, not a shape-aware mask -- OCR text is
    already meant to be checked/edited before it's used, same as any
    other auto-detected box or translation in this pipeline.
    """
    frac = scanlate_tuning.OCR_INSET_FRAC if frac is None else frac
    min_inset = scanlate_tuning.OCR_INSET_MIN if min_inset is None else min_inset
    max_inset = scanlate_tuning.OCR_INSET_MAX if max_inset is None else max_inset
    inset_x = max(min_inset, min(int(box["w"] * frac), max_inset))
    inset_y = max(min_inset, min(int(box["h"] * frac), max_inset))
    # Never inset past the box's own center -- a box smaller than 2x the
    # inset would otherwise collapse to zero or negative size.
    inset_x = min(inset_x, box["w"] // 2 - 1) if box["w"] > 2 else 0
    inset_y = min(inset_y, box["h"] // 2 - 1) if box["h"] > 2 else 0
    inset_x, inset_y = max(inset_x, 0), max(inset_y, 0)
    return {
        "x": box["x"] + inset_x, "y": box["y"] + inset_y,
        "w": box["w"] - 2 * inset_x, "h": box["h"] - 2 * inset_y,
    }


_BUBBLE_ML_REPO = "ogkalu/comic-text-and-bubble-detector"


def detect_bubbles_ml(image_path: str, confidence: float | None = None, hf_token: str | None = None,
                      image=None):
    """
    Real trained bubble/text detector, as an upgrade over
    detect_bubbles_cv()'s free heuristic. Uses
    ogkalu/comic-text-and-bubble-detector (Hugging Face, Apache-2.0, 3
    classes: bubble / text-in-bubble / text-outside-bubble, boxes only
    -- the same class of model koharu and manga-image-translator use
    under the hood).

    Requires: `pip install transformers huggingface_hub`
    Downloads the model checkpoint from Hugging Face on first use
    (needs internet once; cached locally after).

    Loads through `transformers`'s own RT-DETR-v2 support: the model is
    RT-DETR-v2, not a YOLO architecture, so `ultralytics.YOLO` can never
    load it.

    NOTE: written against the documented transformers/huggingface_hub
    APIs, not verified end-to-end against the real model. Sanity-check
    on one page before relying on it for a whole batch --
    if the checkpoint ID below has moved or been renamed, swap in
    whatever comic/manga text-detection checkpoint you find current on
    Hugging Face; the rest of this function (box extraction, confidence
    filtering, reading-order sort) stays the same.
    """
    import os as _os
    from PIL import Image as _PILImage
    import torch
    from transformers import AutoImageProcessor, AutoModelForObjectDetection

    # Same gap that hit Whisper's downloads: without a token, every request
    # is anonymous and rate-limited (the "unauthenticated requests" warning).
    _tok = hf_token or _os.environ.get("HF_TOKEN") or _os.environ.get("HUGGINGFACE_TOKEN")

    global _bubble_ml_model, _bubble_ml_processor
    if "_bubble_ml_model" not in globals():
        try:
            import qwen3_native
            offline = qwen3_native._offline_kwargs()
            import model_pins
            revision = model_pins.revision(_BUBBLE_ML_REPO)
            with model_pins.fetching(_BUBBLE_ML_REPO):
                globals()["_bubble_ml_processor"] = AutoImageProcessor.from_pretrained(
                    _BUBBLE_ML_REPO, revision=revision, token=_tok, **offline)
                model = AutoModelForObjectDetection.from_pretrained(
                    _BUBBLE_ML_REPO, revision=revision, token=_tok, **offline)
            model.eval()
            globals()["_bubble_ml_model"] = model
        except Exception as exc:
            # detect_bubbles remembers only failures to load the model, never a
            # per-page inference error.
            setattr(exc, "ml_load_failure", True)
            raise

    model = globals()["_bubble_ml_model"]
    processor = globals()["_bubble_ml_processor"]
    if confidence is None:
        confidence = scanlate_tuning.ML_CONFIDENCE

    image = (_PILImage.fromarray(np.ascontiguousarray(image[:, :, ::-1])) if image is not None
             else _PILImage.open(image_path).convert("RGB"))
    inputs = processor(images=image, return_tensors="pt")
    outputs = _detector_outputs(model, inputs, torch)
    # target_sizes takes (height, width); PIL's .size is (width, height).
    results = processor.post_process_object_detection(
        outputs, threshold=confidence, target_sizes=torch.tensor([image.size[::-1]])
    )[0]

    boxes = []
    for score, label, box in zip(results["scores"], results["labels"], results["boxes"]):
        x1, y1, x2, y2 = [float(v) for v in box.tolist()]
        boxes.append({
            "x": int(x1), "y": int(y1),
            "w": int(x2 - x1), "h": int(y2 - y1),
            "confidence": float(score),
            "label": model.config.id2label.get(int(label), str(int(label))),
        })

    boxes.sort(key=_reading_order)
    return boxes


# The detector's copy on the GPU under "cuda", made on the first page when the GPU has room. The
# CPU copy stays the master, as LaMa's does (scanlate_lama): a full GPU costs one page its speed,
# a broken one goes back to the CPU for a few minutes. Measured on the V100 PC (2026-11-23), the CPU
# run was about 0.8 s of a page's 0.9 s of reading.
_bubble_ml_gpu: dict = {}
_bubble_ml_gpu_broken: list = []
# A fault sends pages to the CPU for this long only, like the text reader's GPU pause.
_GPU_OFF_SECONDS = 300
_bubble_ml_gpu_off_until = 0.0
# Quick read and Scanlate can detect at once; one thread's fault must not clear the copy the other is using.
_bubble_ml_gpu_lock = threading.Lock()
# The weights, CUDA's own share and one page's working memory, generous like LaMa's first load.
_GPU_DETECTOR_MB = 800


def _detector_on_gpu(model, torch):
    """The GPU copy when Settings allows GPU use and it fits (or is already there), else None."""
    cuda = getattr(torch, "cuda", None)
    if time.monotonic() < _bubble_ml_gpu_off_until or cuda is None or not cuda.is_available():
        return None
    import stored_settings
    if not stored_settings.read("use_gpu"):
        return None
    if "cuda" not in _bubble_ml_gpu:
        import vram
        try:
            # Also honours Settings > Keep free memory for the GPU.
            vram.check_fits("Balloon detector", required_mb=_GPU_DETECTOR_MB)
        except Exception:
            return None
        import copy
        _bubble_ml_gpu["cuda"] = copy.deepcopy(model).to("cuda")
        model_activity.loaded(_bubble_ml_gpu["cuda"])
    model_activity.used(_bubble_ml_gpu["cuda"])
    return _bubble_ml_gpu["cuda"]


def _detector_outputs(model, inputs, torch):
    """The model's outputs for `inputs`, run on the GPU when it can be, with the tensors the
    post-processing reads on the CPU either way."""
    import vram
    with torch.no_grad(), vram.comic_gpu_use():
        with _bubble_ml_gpu_lock:
            try:
                gpu = _detector_on_gpu(model, torch)
                if gpu is not None:
                    outputs = gpu(**{key: value.to("cuda") for key, value in inputs.items()})
                    for key, value in outputs.items():
                        if hasattr(value, "cpu"):
                            outputs[key] = value.cpu()
                    device_use.note("balloon detector", "GPU")
                    return outputs
            except Exception as exc:
                # A GPU that filled up since (Ollama, a transcription) costs only this page; any
                # other fault would repeat on every page, so the CPU is kept for a while.
                if not isinstance(exc, getattr(torch.cuda, "OutOfMemoryError", ())):
                    global _bubble_ml_gpu_off_until
                    _bubble_ml_gpu_broken.append(type(exc).__name__)
                    _bubble_ml_gpu_off_until = time.monotonic() + _GPU_OFF_SECONDS
                    _bubble_ml_gpu.clear()
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass
        device_use.note("balloon detector", "CPU")
        return model(**inputs)


def _reading_order(box: dict) -> tuple:
    return box["y"] // 50, -box["x"]


def bubble_ml_weights_cached() -> bool:
    """True if the ML bubble detector's weights are already in the local
    Hugging Face cache. Lets detect_bubbles(backend="auto") pick the better backend automatically once someone's
    installed it, without the auto mode itself ever triggering a
    surprise first-run download -- that only happens when "ml" is
    picked explicitly."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    import model_pins
    for filename in ("model.safetensors", "pytorch_model.bin"):
        hit = try_to_load_from_cache(repo_id=_BUBBLE_ML_REPO, filename=filename,
                                     revision=model_pins.revision(_BUBBLE_ML_REPO))
        if isinstance(hit, str) and os.path.exists(hit):
            return True
    return False


class BubbleModelUnavailable(RuntimeError):
    """The ML detector couldn't be loaded. Carries whether the free
    heuristic already ran as a fallback, so the UI can say what happened
    instead of showing a stack trace."""

    def __init__(self, message, fell_back_to_cv=True):
        super().__init__(message)
        self.fell_back_to_cv = fell_back_to_cv


# A model that failed to load fails again the same way on the next page, after
# another network timeout. A run forgets this on start (forget_ml_failure), and
# it lapses by itself so a fixed connection is not blocked for long. Only the
# fixed message text is kept: an exception object would keep the decoded page
# alive through its traceback.
_ML_FAILURE_MEMORY_SECONDS = 300
_ml_failure = None            # (monotonic time, message)

# Ends every BubbleModelUnavailable message, so a caller can tell this fallback
# apart from the page's other warnings (no bubbles found, captions unread).
ML_FALLBACK_SENTENCE = "Falling back to the free heuristic for this page."


# ---------------------------------------------------------------------------
# YOLO detector (hayai-yolo26l-segmentation, ONNX).  Japanese-only: the
# RT-DETR-v2 model above stays the default for zh/ko/colour pages.
# ---------------------------------------------------------------------------

_YOLO_ML_REPO = "JustANormalTinkerer/hayai-yolo26l-segmentation"
_YOLO_ML_FILE = "model.onnx"
# Classes from the model card; "panel" is dropped.
_YOLO_CLASSES = {0: "text", 1: "onomatopoeia", 2: "bubble", 3: "panel"}
_YOLO_KEEP_CLASSES = {0, 1, 2}
_yolo_lock = threading.Lock()


def _yolo_letterbox(img, target_size: int, pad_value: int = 114):
    """Resize with aspect-ratio-preserving padding (letterbox) to target_size square."""
    h, w = img.shape[:2]
    scale = target_size / max(h, w)
    new_w, new_h = int(w * scale), int(h * scale)
    import cv2
    resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    padded = np.full((target_size, target_size, 3), pad_value, dtype=np.uint8)
    pad_top = (target_size - new_h) // 2
    pad_left = (target_size - new_w) // 2
    padded[pad_top:pad_top + new_h, pad_left:pad_left + new_w] = resized
    return padded, scale, pad_left, pad_top


def _yolo_nms(boxes_xywh, scores, iou_threshold: float) -> list[int]:
    """Greedy NMS on centre-format boxes, returning kept indices."""
    if len(boxes_xywh) == 0:
        return []
    x1 = boxes_xywh[:, 0] - boxes_xywh[:, 2] / 2
    y1 = boxes_xywh[:, 1] - boxes_xywh[:, 3] / 2
    x2 = boxes_xywh[:, 0] + boxes_xywh[:, 2] / 2
    y2 = boxes_xywh[:, 1] + boxes_xywh[:, 3] / 2
    areas = (x2 - x1) * (y2 - y1)
    order = scores.argsort()[::-1]
    keep = []
    while len(order) > 0:
        i = order[0]
        keep.append(int(i))
        if len(order) == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
        iou = inter / (areas[i] + areas[rest] - inter + 1e-6)
        order = rest[iou <= iou_threshold]
    return keep


def _load_yolo_session():
    """Load the ONNX session for the YOLO detector, downloading from HF if needed."""
    import model_pins
    from huggingface_hub import hf_hub_download
    revision = model_pins.revision(_YOLO_ML_REPO)
    with model_pins.fetching(_YOLO_ML_REPO):
        path = hf_hub_download(repo_id=_YOLO_ML_REPO, filename=_YOLO_ML_FILE,
                               revision=revision)
    import onnxruntime as ort
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    try:
        session = ort.InferenceSession(path, providers=providers)
    except Exception:
        session = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    return session


def detect_bubbles_yolo(image_path: str, confidence: float | None = None, image=None):
    """YOLO-based detector for Japanese manga pages.  Returns the same box-dict
    format as detect_bubbles_ml().

    The model outputs 4 box coords + 4 class scores + 32 mask coefficients per
    anchor; only the box and class scores are used here (segmentation masks are
    not needed for the typesetting pipeline)."""
    tune = scanlate_tuning

    conf = confidence if confidence is not None else tune.YOLO_CONFIDENCE
    target = tune.YOLO_INPUT_SIZE
    pad_val = tune.YOLO_PAD_VALUE

    img = page_bgr(image_path, image)
    if img is None:
        raise ValueError(f"Could not read image: {image_path}")
    orig_h, orig_w = img.shape[:2]

    # Letterbox to model input size.
    lb, scale, pad_left, pad_top = _yolo_letterbox(img, target, pad_val)
    # HWC BGR uint8 → NCHW RGB float32 [0,1].
    blob = lb[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[np.newaxis] / 255.0

    global _yolo_session
    with _yolo_lock:
        if "_yolo_session" not in globals():
            try:
                globals()["_yolo_session"] = _load_yolo_session()
            except Exception as exc:
                setattr(exc, "ml_load_failure", True)
                raise
    session = globals()["_yolo_session"]

    # Output shape: [batch, 40, num_anchors] = 4 box + 4 class + 32 mask.
    outputs = session.run(None, {session.get_inputs()[0].name: blob})
    pred = outputs[0][0]  # shape (40, num_anchors)
    # Transpose to (num_anchors, 40) for easier indexing.
    pred = pred.T

    box_cxcywh = pred[:, :4]
    class_scores = pred[:, 4:8]  # 4 classes

    # Per-anchor: best class and its score.
    class_ids = class_scores.argmax(axis=1)
    max_scores = class_scores[np.arange(len(class_scores)), class_ids]

    # Filter by confidence and class.
    mask = (max_scores >= conf) & np.isin(class_ids, list(_YOLO_KEEP_CLASSES))
    if not mask.any():
        return []

    filt_boxes = box_cxcywh[mask]
    filt_scores = max_scores[mask]
    filt_classes = class_ids[mask]

    # NMS per class.
    keep_indices = []
    for cls_id in _YOLO_KEEP_CLASSES:
        cls_mask = filt_classes == cls_id
        if not cls_mask.any():
            continue
        cls_indices = np.where(cls_mask)[0]
        cls_keep = _yolo_nms(filt_boxes[cls_mask], filt_scores[cls_mask], tune.YOLO_NMS_IOU)
        keep_indices.extend(cls_indices[k] for k in cls_keep)
    keep_indices.sort()

    # Map back to original image coordinates.
    boxes = []
    for idx in keep_indices:
        cx, cy, w, h = filt_boxes[idx]
        x1 = (cx - w / 2 - pad_left) / scale
        y1 = (cy - h / 2 - pad_top) / scale
        x2 = (cx + w / 2 - pad_left) / scale
        y2 = (cy + h / 2 - pad_top) / scale
        # Clip to image bounds.
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(orig_w, x2), min(orig_h, y2)
        bw, bh = x2 - x1, y2 - y1
        if bw < 5 or bh < 5:
            continue
        cls_name = _YOLO_CLASSES[int(filt_classes[idx])]
        label = {"text": "text_bubble", "onomatopoeia": "sfx", "bubble": "bubble"}[cls_name]
        if label == "text_bubble" and _is_page_furniture(x1, y1, bw, bh, orig_w, orig_h):
            continue
        boxes.append({
            "x": int(x1), "y": int(y1), "w": int(bw), "h": int(bh),
            "confidence": float(filt_scores[idx]),
            "label": label,
        })

    boxes.sort(key=_reading_order)
    return dedupe_overlapping_boxes(boxes)


def in_page_margin(x: float, y: float, w: float, h: float, page_w: int, page_h: int) -> bool:
    """True when the box lies wholly in the page-edge strip where magazine headers,
    spines and folios sit."""
    tune = scanlate_tuning
    mx, my = tune.PAGE_MARGIN_STRIP_X * page_w, tune.PAGE_MARGIN_STRIP_Y * page_h
    return x + w <= mx or x >= page_w - mx or y + h <= my or y >= page_h - my


def _is_page_furniture(x: float, y: float, w: float, h: float, page_w: int, page_h: int) -> bool:
    """True for a plain text box too small to be lettering or lying in the page margin.
    Only the text class is asked: balloons and effects are never page furniture."""
    return (w * h < scanlate_tuning.YOLO_MIN_BOX_AREA_FRAC * page_w * page_h
            or in_page_margin(x, y, w, h, page_w, page_h))


def yolo_weights_cached() -> bool:
    """True if the YOLO detector's ONNX weights are in the local HF cache."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    import model_pins
    hit = try_to_load_from_cache(repo_id=_YOLO_ML_REPO, filename=_YOLO_ML_FILE,
                                 revision=model_pins.revision(_YOLO_ML_REPO))
    return isinstance(hit, str) and os.path.exists(hit)


def release_yolo_model() -> None:
    """Drops the cached YOLO session so it reloads on the next page."""
    globals().pop("_yolo_session", None)


def release_bubble_model() -> None:
    """Drops the cached ML bubble detector and its GPU copy; it reloads on the next ML page."""
    _bubble_ml_gpu.clear()
    globals().pop("_bubble_ml_model", None)
    globals().pop("_bubble_ml_processor", None)
    release_yolo_model()
    release_yolo8m_model()


# ---------------------------------------------------------------------------
# YOLOv8m colour-page text segmenter (ogkalu/comic-text-segmenter-yolov8m).
# Text-only: finds lettering on painted backgrounds where the RT-DETR-v2
# model (trained mostly on clean manga) struggles.  No balloon class, so
# every detection is "text_free" and the downstream pipeline assigns kinds.
# ---------------------------------------------------------------------------

_YOLO8M_REPO = "ogkalu/comic-text-segmenter-yolov8m"
_YOLO8M_FILE = "comic-text-segmenter.pt"
_yolo8m_lock = threading.Lock()


def _load_yolo8m_model():
    """Load the YOLOv8m model, downloading from HF if needed."""
    from ultralytics import YOLO
    import model_pins
    from huggingface_hub import hf_hub_download
    revision = model_pins.revision(_YOLO8M_REPO)
    with model_pins.fetching(_YOLO8M_REPO):
        path = hf_hub_download(repo_id=_YOLO8M_REPO, filename=_YOLO8M_FILE,
                               revision=revision)
    return YOLO(path, task="detect")


def detect_bubbles_yolo8m(image_path: str, confidence: float | None = None, image=None):
    """YOLOv8m text detector for colour/webtoon pages.  Returns the same
    box-dict format as detect_bubbles_ml().

    The model finds text regions on painted art — webtoons, manhua and
    full-colour Western comics — where the RT-DETR-v2 bubble detector
    trained on clean manga underperforms.  It has no balloon class, so
    every detection is labeled ``text_free``."""
    tune = scanlate_tuning
    conf = confidence if confidence is not None else tune.YOLO8M_CONFIDENCE

    img = page_bgr(image_path, image)
    if img is None:
        raise ValueError(f"Could not read image: {image_path}")
    orig_h, orig_w = img.shape[:2]

    global _yolo8m_model
    with _yolo8m_lock:
        if "_yolo8m_model" not in globals():
            try:
                globals()["_yolo8m_model"] = _load_yolo8m_model()
            except Exception as exc:
                setattr(exc, "ml_load_failure", True)
                raise
    model = globals()["_yolo8m_model"]

    from PIL import Image as _PILImage
    pil = _PILImage.fromarray(np.ascontiguousarray(img[:, :, ::-1]))
    results = model.predict(pil, imgsz=tune.YOLO8M_INPUT_SIZE, conf=conf, verbose=False)

    boxes = []
    for r in results:
        for box in r.boxes:
            x1, y1, x2, y2 = (float(v) for v in box.xyxy[0].tolist())
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(orig_w, x2), min(orig_h, y2)
            bw, bh = x2 - x1, y2 - y1
            if bw < 5 or bh < 5:
                continue
            boxes.append({
                "x": int(x1), "y": int(y1), "w": int(bw), "h": int(bh),
                "confidence": float(box.conf[0].item()),
                "label": "text_free",
            })

    boxes.sort(key=_reading_order)
    return dedupe_overlapping_boxes(boxes)


def yolo8m_weights_cached() -> bool:
    """True if the YOLOv8m colour-page detector weights are in the local HF cache."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    import model_pins
    hit = try_to_load_from_cache(repo_id=_YOLO8M_REPO, filename=_YOLO8M_FILE,
                                 revision=model_pins.revision(_YOLO8M_REPO))
    return isinstance(hit, str) and os.path.exists(hit)


def release_yolo8m_model() -> None:
    """Drops the cached YOLOv8m model so it reloads on the next page."""
    globals().pop("_yolo8m_model", None)


def forget_ml_failure() -> None:
    global _ml_failure
    _ml_failure = None


def _inside_any(box: dict, others: list, share: float = 0.5) -> bool:
    area = float(box["w"] * box["h"]) or 1.0
    for o in others:
        ox = min(box["x"] + box["w"], o["x"] + o["w"]) - max(box["x"], o["x"])
        oy = min(box["y"] + box["h"], o["y"] + o["h"]) - max(box["y"], o["y"])
        if ox > 0 and oy > 0 and ox * oy / area > share:
            return True
    return False


def _detect_both(image_path: str, image, source_language, **kwargs) -> list:
    """RT-DETR's boxes, plus the hayai boxes it did not find. On real Japanese pages hayai alone
    found barely half the balloons and none of the lettering on the art that RT-DETR sorts into
    signs and effects; RT-DETR alone missed some of hayai's small effects and text. If either
    detector cannot run, the other's boxes stand."""
    try:
        base = detect_bubbles(image_path, backend="ml", image=image, **kwargs)
    except BubbleModelUnavailable:
        return detect_bubbles(image_path, backend="yolo", image=image, **kwargs)
    try:
        extra = detect_bubbles_yolo(image_path, image=image)
    except Exception:
        return base
    merged = base + [b for b in extra if not _inside_any(b, base)]
    merged.sort(key=_reading_order)
    return merged


def detect_bubbles(image_path: str, backend: str = "auto", image=None,
                    source_language: str | None = None, **kwargs):
    """Dispatcher: backend='cv' (free heuristic), 'ml' (trained model,
    better accuracy, heavier install), 'yolo' (YOLO segmentation model,
    Japanese pages), 'yolo8m' (YOLOv8m colour-page text segmenter,
    zh/ko/colour pages), 'yolo+ml' (both, for Japanese), or 'auto' (default).

    'auto' never triggers a fresh multi-hundred-MB download on its own;
    pick 'ml'/'yolo'/'yolo8m' explicitly for that.  Language preferences:
    ja → RT-DETR-v2 plus hayai YOLO, zh/ko → YOLOv8m colour segmenter, else RT-DETR-v2.

    If the ML backend can't run -- not installed, or the model can't be
    downloaded -- this falls back to the heuristic and raises
    BubbleModelUnavailable with the boxes still attached, so a network
    problem degrades to a working-but-rougher result rather than failing
    the page entirely.

    The ML model's own boxes are deduped before being
    returned -- its 3-class output otherwise reports the same balloon
    twice, once as "bubble" and once as "text_bubble"/"text_free".

    `image`: the page already decoded as BGR (see page_bgr()).
    """
    global _ml_failure
    if backend == "auto":
        if source_language == "ja" and yolo_weights_cached():
            backend = "yolo+ml" if bubble_ml_weights_cached() else "yolo"
        elif source_language in ("zh", "ko") and yolo8m_weights_cached():
            backend = "yolo8m"
        elif bubble_ml_weights_cached():
            backend = "ml"
        else:
            backend = "cv"
    if backend == "yolo+ml":
        return _detect_both(image_path, image, source_language, **kwargs)
    if backend == "yolo8m":
        try:
            return detect_bubbles_yolo8m(image_path, image=image, **kwargs)
        except ImportError:
            return detect_bubbles_cv(image_path, image=image)
        except Exception as exc:
            if getattr(exc, "ml_load_failure", False):
                _ml_failure = (time.monotonic(), f"YOLOv8m detector failed to load: {exc}")
            return detect_bubbles_cv(image_path, image=image)
    if backend == "yolo":
        try:
            return detect_bubbles_yolo(image_path, image=image, **kwargs)
        except ImportError:
            return detect_bubbles_cv(image_path, image=image)
        except Exception as exc:
            if getattr(exc, "ml_load_failure", False):
                _ml_failure = (time.monotonic(), f"YOLO detector failed to load: {exc}")
            return detect_bubbles_cv(image_path, image=image)
    if backend != "ml":
        return detect_bubbles_cv(image_path, image=image)

    remembered = _ml_failure          # one read: forget_ml_failure() may clear it meanwhile
    if remembered and time.monotonic() - remembered[0] < _ML_FAILURE_MEMORY_SECONDS:
        raise BubbleModelUnavailable(remembered[1])
    try:
        threshold = kwargs.pop("confidence", None) or scanlate_tuning.ML_CONFIDENCE
        found = detect_bubbles_ml(image_path, image=image,
                                  confidence=min(threshold, scanlate_tuning.ML_FORM_CELL_CONFIDENCE),
                                  **kwargs)
        kept = [b for b in found if b.get("confidence", 1.0) >= threshold]
        weak = [b for b in found if b.get("confidence", 1.0) < threshold]
        gray = (page_gray(image_path, image)
                if weak and any(b.get("label") == _LOOSE_TEXT_LABEL for b in kept) else None)
        cells = _form_cells(weak, kept, gray) if gray is not None else []
        if cells:
            kept = sorted(kept + cells, key=_reading_order)
        return dedupe_overlapping_boxes(kept)
    except ImportError as exc:
        message = ("The ML detector needs extra packages:\n"
                   "    pip install transformers huggingface_hub\n\n" + ML_FALLBACK_SENTENCE)
        cause, remember = exc, True
    except Exception as exc:
        from whisper_models import is_network_error
        cause = exc
        if is_network_error(exc):
            message = ("Couldn't download the bubble-detection model -- this is a network "
                       "problem, not a problem with your image.\n\n"
                       "If huggingface.co is blocked by a DNS blocker on your network "
                       "(Pi-hole, AdGuard), whitelist:\n"
                       "  huggingface.co\n  cdn-lfs.huggingface.co\n  cdn-lfs-us-1.hf.co\n  hf.co\n\n"
                       + ML_FALLBACK_SENTENCE)
            remember = getattr(exc, "ml_load_failure", False)
        else:
            message = (f"The ML detector failed: {type(exc).__name__}: {exc}\n\n"
                       + ML_FALLBACK_SENTENCE)
            remember = False
    if remember:
        _ml_failure = (time.monotonic(), message)
    raise BubbleModelUnavailable(message) from cause
