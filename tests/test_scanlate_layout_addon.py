"""The Koharu layout 3 add-on: extra lettering boxes on Korean and Chinese pages read by the live
detector, only where the live detector has no box. The model itself is never loaded."""
import numpy as np
import pytest

import model_pins
import vram
from scanlate import scanlate, scanlate_layout_addon as addon


def _live(x, y, w, h):
    return {"x": x, "y": y, "w": w, "h": h, "label": "bubble"}


def _found(monkeypatch, *boxes):
    monkeypatch.setattr(addon, "ready", lambda: True)
    monkeypatch.setattr(addon, "_detections", lambda bgr: [(b, 0.8) for b in boxes])


def test_only_lettering_the_live_detector_missed_is_added(monkeypatch):
    _found(monkeypatch,
           (110, 110, 190, 190),  # inside a live balloon: the same lettering
           (400, 400, 460, 480),  # nowhere near one: a sound effect it missed
           (180, 100, 260, 200))  # a quarter inside the balloon: still mostly new
    extra = addon.extra_boxes(np.zeros((600, 600, 3), np.uint8), [_live(100, 100, 100, 100)])
    assert [(b["x"], b["y"], b["w"], b["h"]) for b in extra] == [(400, 400, 60, 80), (180, 100, 80, 100)]
    assert {b["label"] for b in extra} == {"text_free"}
    assert all(b["confidence"] == 0.8 for b in extra)


def test_boxes_are_clipped_to_the_page_and_slivers_dropped(monkeypatch):
    _found(monkeypatch, (-20, 50, 30, 90), (99.4, 10, 130, 40))
    extra = addon.extra_boxes(np.zeros((100, 100, 3), np.uint8), [])
    assert [(b["x"], b["y"], b["w"], b["h"]) for b in extra] == [(0, 50, 30, 40)]


def test_without_the_download_the_page_is_read_as_before(monkeypatch):
    monkeypatch.setattr(addon, "ready", lambda: False)
    monkeypatch.setattr(addon, "_detections", lambda bgr: pytest.fail("the model must not run"))
    assert addon.extra_boxes(np.zeros((10, 10, 3), np.uint8), []) == []
    assert addon.extra_boxes(None, []) == []


def test_without_the_gpu_nothing_is_added(monkeypatch):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(addon, "ready", lambda: True)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(addon, "_build", lambda folder: pytest.fail("the model must not load"))
    assert addon.extra_boxes(np.zeros((10, 10, 3), np.uint8), []) == []


def test_a_failed_load_is_logged_once_and_retried_after_the_idle_release(monkeypatch):
    pytest.importorskip("torch")
    monkeypatch.setattr(addon, "ready", lambda: True)
    monkeypatch.setattr(addon, "_use_cuda", lambda t: True)
    monkeypatch.setattr(addon, "_folder", lambda: "/models/addon")
    monkeypatch.setattr(vram, "check_fits", lambda *a, **k: None)
    builds, logged = [], []

    def build(folder):
        builds.append(folder)
        raise RuntimeError("Missing key(s) in state_dict")
    monkeypatch.setattr(addon, "_build", build)
    monkeypatch.setattr(addon, "_log", lambda stage, exc: logged.append(stage))
    page = np.zeros((10, 10, 3), np.uint8)
    assert addon.extra_boxes(page, []) == [] and addon.extra_boxes(page, []) == []
    assert builds == ["/models/addon"] and logged == ["load"]
    vram.release_comic_gpu_copies()
    assert addon._model is None and addon._load_failed is False


def test_the_download_counts_only_at_the_pin_with_the_checked_code(monkeypatch, tmp_path):
    from lib import model_offline
    asked = []
    monkeypatch.setattr(model_offline, "hf_snapshot",
                        lambda repo, revision=None: asked.append((repo, revision)) or str(tmp_path))
    (tmp_path / "apexH1.safetensors").write_bytes(b"x" * 10)
    (tmp_path / "koharu_layout.py").write_bytes(b"print('changed')")
    assert addon.weights_cached() is False
    assert asked[0] == (addon.ADDON_REPO, model_pins.revision(addon.ADDON_REPO))
    # Right sizes but not the copy that was read and checked: still never imported.
    monkeypatch.setattr(addon, "ADDON_FILES", {"apexH1.safetensors": 10, "koharu_layout.py": 16})
    assert addon.weights_cached() is False


def _read(monkeypatch, tmp_path, language, backend="auto"):
    cv2 = pytest.importorskip("cv2")
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, np.full((60, 60, 3), 255, np.uint8))
    asked, merged = [], []
    monkeypatch.setattr(scanlate, "detect_bubbles", lambda image_path, backend="auto", **kw: [_live(1, 1, 20, 20)])
    monkeypatch.setattr(addon, "extra_boxes",
                        lambda page, found: asked.append(len(found)) or [dict(_live(30, 30, 20, 20), label="text_free")])
    monkeypatch.setattr(scanlate, "merge_fragment_boxes", lambda boxes, gray: merged.append(boxes) or [])
    scanlate.detect_and_ocr_page(path, language, detect_backend=backend)
    return asked, [b["label"] for b in merged[0]]


@pytest.mark.parametrize("language", ["ko", "zh"])
def test_korean_and_chinese_pages_get_the_extra_boxes(monkeypatch, tmp_path, language):
    asked, labels = _read(monkeypatch, tmp_path, language)
    assert asked == [1] and labels == ["bubble", "text_free"]


def test_japanese_pages_are_left_as_the_detector_found_them(monkeypatch, tmp_path):
    asked, labels = _read(monkeypatch, tmp_path, "ja")
    assert asked == [] and labels == ["bubble"]


def test_a_run_that_picked_the_opencv_detector_is_left_as_picked(monkeypatch, tmp_path):
    asked, labels = _read(monkeypatch, tmp_path, "ko", backend="cv")
    assert asked == [] and labels == ["bubble"]
