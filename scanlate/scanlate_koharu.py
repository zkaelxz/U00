"""Owns the opt-in Koharu high-res layout detector: balloons, text lines and sound effects on a page."""
from __future__ import annotations

import os
import threading
import time

import numpy as np

import model_pins
import vram
from lib import device_use

KOHARU_REPO = "mayocream/koharu-layout-highres"
KOHARU_FILES = ("config.json", "model.safetensors")
_WEIGHTS_FILE = "model.safetensors"
# The settings the checkpoint was trained and gated with (its config.json).
_RESOLUTION = 1920
_NUM_SELECT = 160
_CLASSES = {0: "text", 1: "onomatopoeia", 2: "bubble", 3: "panel"}
_THRESHOLDS = {"text": 0.25, "onomatopoeia": 0.3, "bubble": 0.5, "panel": 0.4}
# Not measured on a card yet: the 186 MB weights plus a 1920 px page's activations, kept generous;
# the stats line records the real peak so this can be tightened.
KOHARU_VRAM_MB = 3000
# A text line counts as a balloon's lettering when this share of it lies inside the balloon.
_IN_BALLOON_SHARE = 0.5
# A sound effect drawn across a balloon's outline lies half in its box and is not its speech.
_SFX_IN_BALLOON_SHARE = 0.75

_lock = threading.Lock()
_model = None
_load_error = None
_last_peak_vram_mb = None

# Ends every fallback note, so the run's detector line can tell the live detector stood in.
FALLBACK_SENTENCE = "This page was read with the live detector."
MISSING_NOTE = ("The Koharu high-res detector needs the rfdetr package and its model (Packages and "
                "installs, Koharu high-res layout). " + FALLBACK_SENTENCE)
# Measured on 4 CPU cores: 26 to 41 s a page after a 2 to 4 minute first load, against about 0.9 s
# a page on a V100, so a page is never left waiting on the CPU for it.
NEEDS_GPU_NOTE = "The Koharu high-res detector runs only on the GPU, and GPU use is off or there is none."
STATS_PREFIX = "detector=koharu_highres;"


class KoharuUnavailable(RuntimeError):
    """The Koharu detector can't run on this page; the caller reads it with the live detector."""


def package_installed() -> bool:
    import importlib.util
    return importlib.util.find_spec("rfdetr") is not None


def weights_path(filename: str = _WEIGHTS_FILE) -> str | None:
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return None
    hit = try_to_load_from_cache(repo_id=KOHARU_REPO, filename=filename,
                                 revision=model_pins.revision(KOHARU_REPO))
    return hit if isinstance(hit, str) and os.path.exists(hit) else None


def weights_cached() -> bool:
    return all(weights_path(name) is not None for name in KOHARU_FILES)


def ready() -> bool:
    return package_installed() and weights_cached()


def usable() -> bool:
    """Ready and a GPU to run on: what it takes for the Auto detector pick to choose Koharu
    without a note on every page. Cheap when the package or weights are missing (no torch import)."""
    if not ready():
        return False
    try:
        import torch
        return _use_cuda(torch)
    except Exception:
        return False


def _build(path: str, device: str):
    import torch
    from rfdetr import RFDETRSeg2XLarge
    from safetensors.torch import load_file

    # positional_encoding_size follows the 1920 px input (patch 12); the class default would not
    # match the checkpoint's position embeddings.
    wrapper = RFDETRSeg2XLarge(pretrain_weights=None, resolution=_RESOLUTION,
                               positional_encoding_size=_RESOLUTION // 12, num_classes=len(_CLASSES),
                               num_select=_NUM_SELECT, device=device)
    # strict: a partly loaded detector would find the wrong boxes without any error.
    wrapper.model.model.load_state_dict(load_file(path), strict=True)
    wrapper.model.model.to(device).eval()
    with torch.inference_mode():
        wrapper.optimize_for_inference()
    return wrapper


def _load():
    global _model, _load_error
    if _model is not None:
        return _model
    if _load_error:
        raise KoharuUnavailable(_load_error)
    path = weights_path()
    if path is None or not weights_cached():
        raise KoharuUnavailable("The Koharu high-res model is not downloaded.")
    try:
        model = _build(path, "cuda")
    except Exception as exc:
        # The type only: the exception text can name the model's path on this PC.
        _load_error = f"The Koharu high-res model could not be loaded ({type(exc).__name__})."
        _log_detail("load", exc)
        raise KoharuUnavailable(_load_error) from exc
    _model = model
    return model


def release() -> None:
    """Drops the model so the next page reloads it; called by the idle GPU release."""
    global _model, _load_error
    # A load that failed (a full card, a half-written download) is tried again after the idle release.
    _load_error = None
    # No _lock: the idle release holds the comic GPU lock, and predict takes it first.
    _model = None


def _log_detail(stage: str, exc: Exception) -> None:
    from applog import get_logger
    from engine_backends.redaction import redact_secrets
    get_logger().warning("Koharu detector %s failed: %s", stage, redact_secrets(f"{type(exc).__name__}: {exc}"))


def _use_cuda(torch) -> bool:
    if not torch.cuda.is_available():
        return False
    try:
        import stored_settings
        return bool(stored_settings.read("use_gpu"))
    except Exception:
        return False


def predict(bgr: np.ndarray) -> list:
    """The page's detections over their class thresholds, panels included, as
    {"cls", "score", "box": (x1, y1, x2, y2)} in page pixels."""
    import torch
    from PIL import Image

    global _last_peak_vram_mb
    if not _use_cuda(torch):
        raise KoharuUnavailable(NEEDS_GPU_NOTE)
    image = Image.fromarray(np.ascontiguousarray(bgr[:, :, ::-1]))
    with vram.comic_gpu_use(), _lock:
        # Once the model sits on the card its own weights are what is "missing" from free memory,
        # so the fit check applies only before the first load.
        if _model is None:
            try:
                vram.check_fits("Koharu high-res detector", KOHARU_VRAM_MB)
            except vram.InsufficientVramError as exc:
                raise KoharuUnavailable(str(exc)) from exc
        model = _load()
        torch.cuda.reset_peak_memory_stats()
        try:
            found = model.predict(image, threshold=min(_THRESHOLDS.values()), include_source_image=False)
        except Exception as exc:
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass
            _log_detail("page", exc)
            raise KoharuUnavailable(f"The Koharu detector failed ({type(exc).__name__}).") from exc
        _last_peak_vram_mb = torch.cuda.max_memory_allocated() / (1024 * 1024)
    device_use.note("Koharu detector", "GPU")
    out = []
    for box, score, class_id in zip(np.asarray(found.xyxy), np.asarray(found.confidence),
                                    np.asarray(found.class_id)):
        name = _CLASSES.get(int(class_id))
        if name is not None and float(score) >= _THRESHOLDS[name]:
            out.append({"cls": name, "score": float(score), "box": tuple(float(v) for v in box)})
    return out


def _clip(box: tuple, w: int, h: int) -> dict | None:
    x1, y1 = max(0, int(round(box[0]))), max(0, int(round(box[1])))
    x2, y2 = min(w, int(round(box[2]))), min(h, int(round(box[3])))
    if x2 - x1 < 2 or y2 - y1 < 2:
        return None
    return {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1}


def _share_inside(inner: dict, outer: dict) -> float:
    ix = min(inner["x"] + inner["w"], outer["x"] + outer["w"]) - max(inner["x"], outer["x"])
    iy = min(inner["y"] + inner["h"], outer["y"] + outer["h"]) - max(inner["y"], outer["y"])
    if ix <= 0 or iy <= 0:
        return 0.0
    return ix * iy / float(max(inner["w"] * inner["h"], 1))


def _clipped_to(inner: dict, outer: dict) -> dict:
    x1, y1 = max(inner["x"], outer["x"]), max(inner["y"], outer["y"])
    x2 = min(inner["x"] + inner["w"], outer["x"] + outer["w"])
    y2 = min(inner["y"] + inner["h"], outer["y"] + outer["h"])
    return dict(inner, x=x1, y=y1, w=x2 - x1, h=y2 - y1)


def to_detector_boxes(detections: list, page_w: int, page_h: int) -> list:
    """Koharu's detections in the live detector's box format and labels (detect_bubbles_ml):
    a balloon is "bubble"; a text line mostly inside a balloon, or a sound effect well inside it, is that balloon's
    lettering ("text_bubble", cut to the balloon so dedupe_overlapping_boxes folds it in); other
    text lines and sound effects are "text_free", which merge_fragment_boxes joins into blocks and the
    classifier then judges by pixels as for the live detector (Koharu's sound-effect class also covers
    ordinary floating text, so it is not trusted as a kind); panels are dropped."""
    from scanlate.scanlate_box_merge import dedupe_overlapping_boxes
    from scanlate.scanlate_detect import _reading_order

    balloons, letters = [], []
    for det in detections:
        if det["cls"] == "panel":
            continue
        box = _clip(det["box"], page_w, page_h)
        if box is None:
            continue
        box["confidence"] = det["score"]
        (balloons if det["cls"] == "bubble" else letters).append((det["cls"], box))
    boxes = [dict(b, label="bubble") for _, b in balloons]
    for cls, box in letters:
        best = max(((_share_inside(box, b), b) for _, b in balloons), default=(0.0, None),
                   key=lambda t: t[0])
        needed = _SFX_IN_BALLOON_SHARE if cls == "onomatopoeia" else _IN_BALLOON_SHARE
        if best[1] is not None and best[0] >= needed:
            boxes.append(dict(_clipped_to(box, best[1]), label="text_bubble"))
        else:
            boxes.append(dict(box, label="text_free"))
    boxes.sort(key=_reading_order)
    return dedupe_overlapping_boxes(boxes) if boxes else []


def stats_line(detections: list, boxes: list, seconds: float) -> str:
    """One line for the page's run notes: time (a first page includes the load), peak VRAM and box counts.
    Numbers only, no page content, so it is safe to paste into a bug report."""
    counts = {name: 0 for name in _CLASSES.values()}
    for det in detections:
        counts[det["cls"]] += 1
    vram_part = f", peak VRAM {_last_peak_vram_mb:.0f} MB" if _last_peak_vram_mb else ""
    return (f"{STATS_PREFIX} {seconds:.2f}s{vram_part}; found {counts['bubble']} balloons, "
            f"{counts['text']} text lines, {counts['onomatopoeia']} sound effects, "
            f"{counts['panel']} panels (dropped); {len(boxes)} regions")


def detect_boxes(bgr, notes: list) -> list | None:
    """The page's boxes from the Koharu detector, with a stats note, or None after a note saying
    why the live detector must read the page instead. Never raises for a missing or broken model."""
    if bgr is None:
        notes.append(("warning", "The Koharu detector could not decode the page. " + FALLBACK_SENTENCE))
        return None
    if not ready():
        notes.append(("warning", MISSING_NOTE))
        return None
    started = time.monotonic()
    try:
        detections = predict(bgr)
    except KoharuUnavailable as exc:
        notes.append(("warning", f"{exc} {FALLBACK_SENTENCE}"))
        return None
    except Exception as exc:
        _log_detail("page", exc)
        notes.append(("warning", f"The Koharu detector failed ({type(exc).__name__}). {FALLBACK_SENTENCE}"))
        return None
    h, w = bgr.shape[:2]
    boxes = to_detector_boxes(detections, w, h)
    notes.append(("info", stats_line(detections, boxes, time.monotonic() - started)))
    return boxes
