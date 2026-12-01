"""Tests for the YOLO-based Japanese manga detector (scanlate_detect)."""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
import numpy as np
cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_detect


class TestYoloLetterbox:
    def test_square_image(self):
        img = np.zeros((512, 512, 3), np.uint8)
        padded, scale, pad_left, pad_top = scanlate_detect._yolo_letterbox(img, 1024)
        assert padded.shape == (1024, 1024, 3)
        assert scale == 2.0
        assert pad_left == 0
        assert pad_top == 0

    def test_landscape_image(self):
        img = np.zeros((400, 800, 3), np.uint8)
        padded, scale, pad_left, pad_top = scanlate_detect._yolo_letterbox(img, 1024)
        assert padded.shape == (1024, 1024, 3)
        assert scale == pytest.approx(1024 / 800)
        new_h = int(400 * scale)
        assert pad_top == (1024 - new_h) // 2

    def test_portrait_image(self):
        img = np.zeros((1000, 600, 3), np.uint8)
        padded, scale, pad_left, pad_top = scanlate_detect._yolo_letterbox(img, 1024)
        assert padded.shape == (1024, 1024, 3)
        assert scale == pytest.approx(1024 / 1000)
        new_w = int(600 * scale)
        assert pad_left == (1024 - new_w) // 2

    def test_pad_value(self):
        img = np.zeros((100, 200, 3), np.uint8)
        padded, _, _, _ = scanlate_detect._yolo_letterbox(img, 256, pad_value=114)
        # Corner should be pad value.
        assert padded[0, 0, 0] == 114


class TestYoloNms:
    def test_no_boxes(self):
        boxes = np.zeros((0, 4), np.float32)
        scores = np.zeros(0, np.float32)
        assert scanlate_detect._yolo_nms(boxes, scores, 0.5) == []

    def test_single_box(self):
        boxes = np.array([[100, 100, 50, 50]], np.float32)
        scores = np.array([0.9], np.float32)
        assert scanlate_detect._yolo_nms(boxes, scores, 0.5) == [0]

    def test_suppresses_overlapping(self):
        boxes = np.array([
            [100, 100, 50, 50],
            [105, 105, 50, 50],  # nearly identical
        ], np.float32)
        scores = np.array([0.9, 0.8], np.float32)
        kept = scanlate_detect._yolo_nms(boxes, scores, 0.5)
        assert len(kept) == 1
        assert kept[0] == 0  # higher score kept

    def test_keeps_distant(self):
        boxes = np.array([
            [100, 100, 50, 50],
            [300, 300, 50, 50],  # far apart
        ], np.float32)
        scores = np.array([0.9, 0.8], np.float32)
        kept = scanlate_detect._yolo_nms(boxes, scores, 0.5)
        assert len(kept) == 2


class TestYoloClassMapping:
    def test_keep_classes(self):
        """Panel class (3) should be excluded."""
        assert 3 not in scanlate_detect._YOLO_KEEP_CLASSES
        assert 0 in scanlate_detect._YOLO_KEEP_CLASSES  # text
        assert 1 in scanlate_detect._YOLO_KEEP_CLASSES  # onomatopoeia
        assert 2 in scanlate_detect._YOLO_KEEP_CLASSES  # bubble


class TestYoloWeightsCached:
    def test_returns_false_without_huggingface_hub(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "huggingface_hub", None)
        # Clearing cached module so importorskip fails inside.
        assert scanlate_detect.yolo_weights_cached() is False


class TestDetectBubblesDispatcherYolo:
    """The dispatcher should select YOLO for Japanese when weights are cached."""

    def test_auto_selects_yolo_for_ja(self, monkeypatch):
        """When YOLO is cached and language is 'ja', auto should try YOLO."""
        monkeypatch.setattr(scanlate_detect, "yolo_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: False)
        called = {}

        def fake_yolo(image_path, image=None, **kw):
            called["yolo"] = True
            return [{"x": 10, "y": 10, "w": 50, "h": 50, "confidence": 0.9, "label": "bubble"}]

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo", fake_yolo)
        boxes = scanlate_detect.detect_bubbles("test.png", backend="auto",
                                                source_language="ja",
                                                image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("yolo")
        assert len(boxes) == 1

    def test_auto_does_not_use_hayai_for_zh(self, monkeypatch):
        """Chinese pages should not use the hayai YOLO (Japanese-only) detector."""
        monkeypatch.setattr(scanlate_detect, "yolo_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "yolo8m_weights_cached", lambda: False)
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: False)
        called = {}

        def fake_cv(image_path, image=None, **kw):
            called["cv"] = True
            return []

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_cv", fake_cv)
        scanlate_detect.detect_bubbles("test.png", backend="auto",
                                       source_language="zh",
                                       image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("cv")

    def test_yolo_fallback_on_import_error(self, monkeypatch):
        """When YOLO fails to import onnxruntime, fall through to CV."""
        monkeypatch.setattr(scanlate_detect, "yolo_weights_cached", lambda: True)

        def fake_yolo_fail(*a, **kw):
            raise ImportError("onnxruntime not installed")

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo", fake_yolo_fail)
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: False)

        called = {}

        def fake_cv(image_path, image=None, **kw):
            called["cv"] = True
            return []

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_cv", fake_cv)
        scanlate_detect.detect_bubbles("test.png", backend="auto",
                                       source_language="ja",
                                       image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("cv")


class TestReleaseYoloModel:
    def test_release_clears_session(self, monkeypatch):
        import scanlate.scanlate_detect as mod
        mod._yolo_session = "dummy"
        scanlate_detect.release_yolo_model()
        assert "_yolo_session" not in vars(mod)

    def test_release_bubble_model_includes_yolo(self, monkeypatch):
        import scanlate.scanlate_detect as mod
        mod._yolo_session = "dummy"
        scanlate_detect.release_bubble_model()
        assert "_yolo_session" not in vars(mod)


# ---------------------------------------------------------------------------
# YOLOv8m colour-page text segmenter tests
# ---------------------------------------------------------------------------

class TestYolo8mWeightsCached:
    def test_returns_false_without_huggingface_hub(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "huggingface_hub", None)
        assert scanlate_detect.yolo8m_weights_cached() is False


class TestYolo8mDispatcher:
    """The dispatcher should select YOLOv8m for zh/ko when weights are cached."""

    def test_auto_selects_yolo8m_for_zh(self, monkeypatch):
        monkeypatch.setattr(scanlate_detect, "yolo8m_weights_cached", lambda: True)
        called = {}

        def fake_yolo8m(image_path, image=None, **kw):
            called["yolo8m"] = True
            return [{"x": 10, "y": 10, "w": 50, "h": 50, "confidence": 0.8, "label": "text_free"}]

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo8m", fake_yolo8m)
        boxes = scanlate_detect.detect_bubbles("test.png", backend="auto",
                                                source_language="zh",
                                                image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("yolo8m")
        assert len(boxes) == 1
        assert boxes[0]["label"] == "text_free"

    def test_auto_selects_yolo8m_for_ko(self, monkeypatch):
        monkeypatch.setattr(scanlate_detect, "yolo8m_weights_cached", lambda: True)
        called = {}

        def fake_yolo8m(image_path, image=None, **kw):
            called["yolo8m"] = True
            return []

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo8m", fake_yolo8m)
        scanlate_detect.detect_bubbles("test.png", backend="auto",
                                        source_language="ko",
                                        image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("yolo8m")

    def test_ja_prefers_hayai_over_yolo8m(self, monkeypatch):
        """Japanese pages should use hayai YOLO, not yolo8m."""
        monkeypatch.setattr(scanlate_detect, "yolo_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "yolo8m_weights_cached", lambda: True)
        called = {}

        def fake_yolo(image_path, image=None, **kw):
            called["hayai"] = True
            return []

        def fake_yolo8m(image_path, image=None, **kw):
            called["yolo8m"] = True
            return []

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo", fake_yolo)
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo8m", fake_yolo8m)
        scanlate_detect.detect_bubbles("test.png", backend="auto",
                                        source_language="ja",
                                        image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("hayai")
        assert "yolo8m" not in called

    def test_yolo8m_fallback_on_import_error(self, monkeypatch):
        monkeypatch.setattr(scanlate_detect, "yolo8m_weights_cached", lambda: True)

        def fake_yolo8m_fail(*a, **kw):
            raise ImportError("ultralytics not installed")

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo8m", fake_yolo8m_fail)
        called = {}

        def fake_cv(image_path, image=None, **kw):
            called["cv"] = True
            return []

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_cv", fake_cv)
        scanlate_detect.detect_bubbles("test.png", backend="auto",
                                        source_language="zh",
                                        image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("cv")

    def test_explicit_yolo8m_backend(self, monkeypatch):
        called = {}

        def fake_yolo8m(image_path, image=None, **kw):
            called["yolo8m"] = True
            return []

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo8m", fake_yolo8m)
        scanlate_detect.detect_bubbles("test.png", backend="yolo8m",
                                        image=np.zeros((64, 64, 3), np.uint8))
        assert called.get("yolo8m")


class TestReleaseYolo8mModel:
    def test_release_clears_model(self):
        import scanlate.scanlate_detect as mod
        mod._yolo8m_model = "dummy"
        scanlate_detect.release_yolo8m_model()
        assert "_yolo8m_model" not in vars(mod)

    def test_release_bubble_model_includes_yolo8m(self):
        import scanlate.scanlate_detect as mod
        mod._yolo8m_model = "dummy"
        scanlate_detect.release_bubble_model()
        assert "_yolo8m_model" not in vars(mod)


class TestYolo8mModelPin:
    def test_pin_exists(self):
        import model_pins
        assert model_pins.revision("ogkalu/comic-text-segmenter-yolov8m")


class TestPageFurniture:
    def test_margin_text_and_specks_are_dropped(self):
        from scanlate.scanlate_detect import _is_page_furniture
        assert _is_page_furniture(10, 300, 30, 400, 1000, 1500)       # spine
        assert _is_page_furniture(300, 5, 400, 40, 1000, 1500)        # header
        assert _is_page_furniture(500, 700, 8, 8, 1000, 1500)         # speck
        assert not _is_page_furniture(400, 600, 80, 120, 1000, 1500)  # ordinary lettering


def test_the_detectors_effect_class_makes_the_region_an_effect(tmp_path):
    from scanlate.scanlate_balloons import classify_text_regions
    page = np.full((200, 200, 3), 255, np.uint8)
    box = {"x": 40, "y": 40, "w": 80, "h": 80, "label": "sfx"}
    assert classify_text_regions("", [box], image=page)[0]["kind"] == "sfx"


class TestRunBoth:
    @staticmethod
    def _box(x, y, w, h, label):
        return {"x": x, "y": y, "w": w, "h": h, "confidence": 0.9, "label": label}

    def test_japanese_auto_keeps_the_ml_boxes_and_adds_only_what_they_missed(self, monkeypatch):
        monkeypatch.setattr(scanlate_detect, "yolo_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)
        ml = [self._box(0, 0, 100, 100, "bubble")]
        hayai = [self._box(10, 10, 40, 40, "text_bubble"), self._box(300, 300, 50, 50, "sfx")]
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", lambda *a, **k: ml)
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo", lambda *a, **k: hayai)
        boxes = scanlate_detect.detect_bubbles("p.png", source_language="ja",
                                               image=np.zeros((64, 64, 3), np.uint8))
        assert [b["label"] for b in boxes] == ["bubble", "sfx"]

    def test_if_the_ml_detector_cannot_run_hayai_alone_stands(self, monkeypatch):
        monkeypatch.setattr(scanlate_detect, "yolo_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)

        def broken(*a, **k):
            raise ImportError("no transformers")

        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", broken)
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_yolo",
                            lambda *a, **k: [self._box(5, 5, 30, 30, "bubble")])
        monkeypatch.setattr(scanlate_detect, "_ml_failure", None)
        boxes = scanlate_detect.detect_bubbles("p.png", source_language="ja",
                                               image=np.zeros((64, 64, 3), np.uint8))
        assert [b["label"] for b in boxes] == ["bubble"]
