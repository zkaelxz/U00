"""The opt-in Koharu high-res detector: its boxes in the live detector's format, and the live
detector standing in whenever it can't run. The model itself is never loaded."""
import numpy as np
import pytest

import vram
from scanlate import scanlate, scanlate_koharu as koharu
from services import scanlate_run_service as run_svc
from services import settings_service
from lib.errors import InvalidInputError
from tests.saved_settings import patch_setting


def _det(cls, x1, y1, x2, y2, score=0.9):
    return {"cls": cls, "score": score, "box": (x1, y1, x2, y2)}


def _labels(boxes):
    return sorted(b["label"] for b in boxes)


def test_a_balloon_carries_the_text_lines_inside_it():
    boxes = koharu.to_detector_boxes([
        _det("bubble", 100, 100, 300, 400),
        _det("text", 150, 120, 190, 380),
        _det("text", 200, 120, 240, 380),
        # Sticks out past the outline, but mostly inside: still this balloon's lettering.
        _det("text", 250, 90, 320, 380, score=0.3),
    ], 1000, 1500)
    assert len(boxes) == 1
    balloon = boxes[0]
    assert (balloon["x"], balloon["y"], balloon["w"], balloon["h"]) == (100, 100, 200, 300)
    assert balloon["label"] == "bubble" and set(balloon["member_labels"]) == {"bubble", "text_bubble"}
    assert len(balloon["text_boxes"]) == 3
    assert all(t["x"] >= 100 and t["x"] + t["w"] <= 300 and t["y"] >= 100 for t in balloon["text_boxes"])


def test_text_outside_balloons_is_floating_text_and_panels_are_dropped():
    boxes = koharu.to_detector_boxes([
        _det("bubble", 100, 100, 300, 400),
        _det("text", 500, 600, 540, 900, score=0.4),
        _det("panel", 0, 0, 1000, 1400),
    ], 1000, 1500)
    assert _labels(boxes) == ["bubble", "text_free"]
    free = next(b for b in boxes if b["label"] == "text_free")
    assert (free["x"], free["y"], free["w"], free["h"], free["confidence"]) == (500, 600, 40, 300, 0.4)


def test_a_sound_effect_outside_balloons_is_free_text_and_one_inside_is_lettering():
    boxes = koharu.to_detector_boxes([
        _det("bubble", 100, 100, 300, 400),
        _det("onomatopoeia", 150, 150, 250, 250),
        _det("onomatopoeia", 600, 100, 900, 500),
    ], 1000, 1500)
    assert _labels(boxes) == ["bubble", "text_free"]
    assert set(next(b for b in boxes if b["label"] == "bubble")["member_labels"]) == {"bubble", "text_bubble"}


def test_a_sound_effect_half_over_the_balloons_edge_keeps_its_whole_box():
    boxes = koharu.to_detector_boxes([
        _det("bubble", 100, 100, 300, 400),
        _det("text", 150, 150, 250, 250),
        _det("onomatopoeia", 278, 300, 318, 370),
    ], 1000, 1500)
    balloon = next(b for b in boxes if b["label"] == "bubble")
    assert {"x": 278, "y": 300, "w": 40, "h": 70} in [*balloon["text_boxes"], *(
        {k: b[k] for k in "xywh"} for b in boxes if b is not balloon)]


def test_boxes_are_cut_to_the_page_and_slivers_dropped():
    boxes = koharu.to_detector_boxes([
        _det("text", -20, -10, 60, 300),
        _det("text", 999.6, 10, 1005, 300),
    ], 1000, 1500)
    assert [(b["x"], b["y"], b["w"], b["h"]) for b in boxes] == [(0, 0, 60, 300)]


def test_nothing_found_is_no_boxes():
    assert koharu.to_detector_boxes([_det("panel", 0, 0, 10, 10)], 100, 100) == []


def test_a_missing_model_or_package_falls_back_with_a_note(monkeypatch):
    monkeypatch.setattr(koharu, "ready", lambda: False)
    notes = []
    assert koharu.detect_boxes(np.zeros((10, 10, 3), np.uint8), notes) is None
    assert notes == [("warning", koharu.MISSING_NOTE)]
    assert koharu.FALLBACK_SENTENCE in koharu.MISSING_NOTE


def test_without_the_gpu_the_live_detector_reads_the_page(monkeypatch):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(koharu, "ready", lambda: True)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    notes = []
    assert koharu.detect_boxes(np.zeros((10, 10, 3), np.uint8), notes) is None
    assert notes == [("warning", f"{koharu.NEEDS_GPU_NOTE} {koharu.FALLBACK_SENTENCE}")]


@pytest.mark.parametrize("failure", [koharu.KoharuUnavailable("The Koharu detector failed (OSError)."),
                                     ValueError("C:\\Users\\someone\\model.safetensors")])
def test_a_failing_model_falls_back_without_naming_paths(monkeypatch, failure):
    def predict(bgr):
        raise failure
    monkeypatch.setattr(koharu, "ready", lambda: True)
    monkeypatch.setattr(koharu, "predict", predict)
    notes = []
    assert koharu.detect_boxes(np.zeros((10, 10, 3), np.uint8), notes) is None
    assert len(notes) == 1 and notes[0][0] == "warning"
    assert koharu.FALLBACK_SENTENCE in notes[0][1] and "Users" not in notes[0][1]


def test_a_failed_load_is_remembered_until_the_idle_release(monkeypatch):
    monkeypatch.setattr(koharu, "weights_path", lambda filename="model.safetensors": "/weights")
    monkeypatch.setattr(koharu, "weights_cached", lambda: True)
    builds = []

    def build(path, device):
        builds.append(device)
        raise RuntimeError("Missing key(s) in state_dict")
    monkeypatch.setattr(koharu, "_build", build)
    for _ in range(2):
        with pytest.raises(koharu.KoharuUnavailable):
            koharu._load()
    assert builds == ["cuda"]
    vram.release_comic_gpu_copies()
    assert koharu._load_error is None and koharu._model is None


def test_a_read_page_gets_a_stats_line(monkeypatch):
    monkeypatch.setattr(koharu, "ready", lambda: True)
    monkeypatch.setattr(koharu, "predict", lambda bgr: [_det("bubble", 1, 1, 50, 50),
                                                         _det("text", 5, 5, 20, 40),
                                                         _det("panel", 0, 0, 100, 100)])
    notes = []
    boxes = koharu.detect_boxes(np.zeros((100, 100, 3), np.uint8), notes)
    assert len(boxes) == 1
    assert notes[0][0] == "info" and notes[0][1].startswith(koharu.STATS_PREFIX)
    assert "1 balloons, 1 text lines, 0 sound effects, 1 panels (dropped); 1 regions" in notes[0][1]


def test_the_weights_are_looked_up_at_the_pinned_revision(monkeypatch, tmp_path):
    hub = pytest.importorskip("huggingface_hub")
    import model_pins
    asked = []
    weights = tmp_path / "w"
    weights.write_bytes(b"x")

    def lookup(repo_id, filename, revision):
        asked.append((repo_id, filename, revision))
        return str(weights)
    monkeypatch.setattr(hub, "try_to_load_from_cache", lookup)
    assert koharu.weights_cached()
    assert {a[1] for a in asked} == {"config.json", "model.safetensors"}
    assert {a[2] for a in asked} == {model_pins.revision(koharu.KOHARU_REPO)}


def _page_detect(monkeypatch, koharu_boxes):
    seen = []
    monkeypatch.setattr(koharu, "detect_boxes",
                        lambda page, notes: (notes.append(("warning", koharu.FALLBACK_SENTENCE))
                                             if koharu_boxes is None else None) or koharu_boxes)

    def live(image_path, backend="auto", **kw):
        seen.append(backend)
        return []
    monkeypatch.setattr(scanlate, "detect_bubbles", live)
    return seen


def test_a_page_the_koharu_detector_cant_read_goes_to_the_live_detector(monkeypatch, tmp_path):
    cv2 = pytest.importorskip("cv2")
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, np.full((60, 60, 3), 255, np.uint8))
    seen = _page_detect(monkeypatch, None)
    _, notes = scanlate.detect_and_ocr_page(path, "ja", detect_backend="koharu")
    assert seen == ["auto"]
    assert any(koharu.FALLBACK_SENTENCE in n[1] for n in notes)


def test_a_page_the_koharu_detector_read_skips_the_live_detector(monkeypatch, tmp_path):
    cv2 = pytest.importorskip("cv2")
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, np.full((60, 60, 3), 255, np.uint8))
    seen = _page_detect(monkeypatch, [])
    scanlate.detect_and_ocr_page(path, "ja", detect_backend="koharu")
    assert seen == []


def test_the_detector_setting_defaults_to_auto_and_rejects_unknown_values(isolated_db):
    assert settings_service.get_preferences()["scanlate_detector"] == "auto"
    assert settings_service.resolve_detect_backend("auto") == "auto"
    settings_service.set_settings({"scanlate_detector": "koharu_highres"})
    assert settings_service.get_preferences()["scanlate_detector"] == "koharu_highres"
    with pytest.raises(InvalidInputError):
        settings_service.set_settings({"scanlate_detector": "yolo"})


@pytest.mark.parametrize("run_pick, expected", [("auto", "koharu"), ("ml", "koharu"), ("cv", "cv")])
def test_the_koharu_pick_replaces_only_the_ml_detector(monkeypatch, run_pick, expected):
    patch_setting(monkeypatch, "scanlate_detector", "koharu_highres")
    assert settings_service.resolve_detect_backend(run_pick) == expected


@pytest.mark.parametrize("language, expected", [("ja", "koharu"), (None, "koharu"), ("ko", "auto"), ("zh", "auto")])
def test_a_hand_picked_koharu_is_kept_for_japanese_pages_only(monkeypatch, language, expected):
    patch_setting(monkeypatch, "scanlate_detector", "koharu_highres")
    assert settings_service.resolve_detect_backend("auto", language) == expected


@pytest.mark.parametrize("language, usable, expected", [
    ("ja", True, "koharu"), ("ja", False, "auto"), ("ko", True, "auto"), ("zh", True, "auto"), (None, True, "auto")])
def test_auto_uses_koharu_only_for_japanese_pages_it_can_run_on(monkeypatch, language, usable, expected):
    patch_setting(monkeypatch, "scanlate_detector", "auto")
    monkeypatch.setattr(koharu, "usable", lambda: usable)
    assert settings_service.resolve_detect_backend("auto", language) == expected
    assert settings_service.resolve_detect_backend("cv", language) == "cv"


def test_the_live_pick_never_uses_koharu(monkeypatch):
    patch_setting(monkeypatch, "scanlate_detector", "live")
    monkeypatch.setattr(koharu, "usable", lambda: True)
    assert settings_service.resolve_detect_backend("auto", "ja") == "auto"


def test_usable_needs_the_package_the_weights_and_the_gpu(monkeypatch):
    monkeypatch.setattr(koharu, "ready", lambda: False)
    assert koharu.usable() is False


def test_the_run_note_names_the_detector_that_read_the_page(monkeypatch):
    from scanlate import scanlate_detect
    monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)
    assert run_svc._detector_note("koharu", [("info", koharu.STATS_PREFIX + " 1.00s")]) == (
        "info", "Detector: Koharu high-res (experimental).")
    assert run_svc._detector_note("koharu", [("warning", koharu.MISSING_NOTE)]) == (
        "info", "Detector: ML model.")
