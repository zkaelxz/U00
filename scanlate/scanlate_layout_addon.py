"""Owns the Koharu layout 3 add-on: extra lettering boxes the live detector missed on Korean and Chinese pages."""
from __future__ import annotations

import importlib.util
import os
import threading

import numpy as np

import memory_headroom
import model_pins
import vram
from lib import device_use

ADDON_REPO = "mayocream/koharu-layout-3-rc"
_WEIGHTS = "apexH1.safetensors"
_CODE = "koharu_layout.py"
# Sizes at the pinned revision: a cut-off download leaves a file that exists but would fail every load.
ADDON_FILES = {_WEIGHTS: 887734530, _CODE: 44519}
# The repo's own model code is imported, so only the copy read and checked when the add-on was added runs.
ADDON_CODE = {_CODE: "06c8b3bebcbf5de9c42804057828e73c41d24ba556eb85f80c552502340d697a"}
# Measured on a V100 in fp32: 4.7 GB peak on every test page.
ADDON_VRAM_MB = 5000
# A box mostly covered by the live detector's boxes, or mostly holding one of them, is the same
# lettering: it is read once already, and adding it would read, translate and letter it twice.
_ALREADY_FOUND_SHARE = 0.5

_lock = threading.Lock()
_model = None
_load_failed = False


def _folder() -> str | None:
    from lib import model_offline
    return model_offline.hf_snapshot(ADDON_REPO, model_pins.revision(ADDON_REPO))


def weights_cached() -> bool:
    folder = _folder()
    if folder is None:
        return False
    from image_ocr.ocr import _code_matches, _snapshot_complete
    return _snapshot_complete(folder, ADDON_FILES) and _code_matches(folder, ADDON_CODE) is True


def ready() -> bool:
    return importlib.util.find_spec("torchvision") is not None and weights_cached()


def _use_cuda(torch) -> bool:
    if not torch.cuda.is_available():
        return False
    try:
        import stored_settings
        return bool(stored_settings.read("use_gpu"))
    except Exception:
        return False


def _build(folder: str):
    import torch
    spec = importlib.util.spec_from_file_location("koharu_layout_addon_model", os.path.join(folder, _CODE))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The weights ship in bf16. A card before compute 8.0 (the V100) has no bf16 convolutions and in
    # fp16 the model finds nothing (overflow), so it runs in fp32 there.
    fp32 = torch.cuda.get_device_capability()[0] < 8
    if fp32:
        vars(module)["HALF"] = torch.float32
    model = module.KoharuLayout.from_pretrained(os.path.join(folder, _WEIGHTS), device="cuda")
    if fp32:
        for t in list(model.parameters()) + list(model.buffers()):
            if t.dtype == torch.bfloat16:
                t.data = t.data.to(torch.float32)
    return model


def release() -> None:
    """Drops the model so the next page reloads it; called by the idle GPU release."""
    global _model, _load_failed
    _load_failed = False
    _model = None


def _log(stage: str, exc: Exception) -> None:
    from applog import get_logger
    from engine_backends.redaction import redact_secrets
    get_logger().warning("Layout add-on %s failed: %s", stage, redact_secrets(f"{type(exc).__name__}: {exc}"))


def _detections(bgr: np.ndarray) -> list:
    """The add-on's lettering boxes on the page as ((x1, y1, x2, y2), score), or [] when it can't run."""
    global _model, _load_failed
    try:
        import torch
        from PIL import Image
        if not _use_cuda(torch):
            return []
    except Exception as exc:
        # A broken torch install must not fail a page the live detector already read.
        _log("start", exc)
        return []
    with vram.comic_gpu_use(), _lock:
        if _model is None:
            # A model that failed to load is not tried again on every page, only after the idle release.
            if _load_failed:
                return []
            try:
                vram.check_fits("Layout add-on", ADDON_VRAM_MB)
                folder = _folder()
                if folder is None:
                    return []
                _model = _build(folder)
            except (vram.InsufficientVramError, memory_headroom.HeadroomError):
                # A momentary shortage, not a broken model: tried again on the next page.
                return []
            except Exception as exc:
                _load_failed = True
                _log("load", exc)
                return []
        try:
            page = _model(Image.fromarray(np.ascontiguousarray(bgr[:, :, ::-1])))
        except Exception as exc:
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass
            _log("page", exc)
            return []
    device_use.note("Layout add-on", "GPU")
    return [(tuple(float(v) for v in box), float(score))
            for box, score in zip(np.asarray(page.boxes), np.asarray(page.scores))]


def _share_inside(box: dict, other: dict) -> float:
    ix = min(box["x"] + box["w"], other["x"] + other["w"]) - max(box["x"], other["x"])
    iy = min(box["y"] + box["h"], other["y"] + other["h"]) - max(box["y"], other["y"])
    if ix <= 0 or iy <= 0:
        return 0.0
    return ix * iy / float(max(box["w"] * box["h"], 1))


def _already_found(box: dict, found: list) -> bool:
    covered = sum(_share_inside(box, f) for f in found)
    return covered >= _ALREADY_FOUND_SHARE or any(_share_inside(f, box) >= _ALREADY_FOUND_SHARE for f in found)


def extra_boxes(bgr, found: list) -> list:
    """The add-on's boxes for lettering the live detector's `found` boxes don't already cover, as
    "text_free" boxes so the rest of the pipeline (merge, classifier, text gate, OCR, site-mark
    checks) judges them like any detector box. [] when the add-on is not downloaded or can't run:
    the page is then read exactly as before, with no note, since it is an extra and not a detector."""
    if bgr is None or not ready():
        return []
    h, w = bgr.shape[:2]
    out = []
    for (x1, y1, x2, y2), score in _detections(bgr):
        x1, y1 = max(0, int(round(x1))), max(0, int(round(y1)))
        x2, y2 = min(w, int(round(x2))), min(h, int(round(y2)))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        box = {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1}
        if not _already_found(box, found):
            out.append(dict(box, confidence=score, label="text_free"))
    return out
