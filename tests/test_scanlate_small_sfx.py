import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate, scanlate_small_sfx

BLUE = (160, 90, 30)  # BGR


def _page():
    return np.full((600, 400, 3), 255, np.uint8)


def _word(page, x, y, w, h, colour=BLUE):
    cv2.putText(page, "W", (x + 5, y + h - 5), cv2.FONT_HERSHEY_SIMPLEX, h / 30, colour, 6)
    return {"x": x, "y": y, "w": w, "h": h, "confidence": 0.15, "label": "text_free"}


def _read(text, conf=0.95):
    def read(box):
        box["ocr_confidence"] = conf
        return text
    return read


def _regions(page, found, regions=(), read=None):
    return scanlate_small_sfx.small_sound_word_regions(page, found, list(regions), read or _read("크흠"))


def test_a_coloured_word_the_reader_returns_is_a_sound_word():
    page = _page()
    words = _regions(page, [_word(page, 100, 300, 90, 70)])
    assert [w["source_text"] for w in words] == ["크흠"]


@pytest.mark.parametrize("text,conf", [("", 0.95), ("크흠크흠크", 0.95), ("hmm", 0.95), ("크흠!", 0.95),
                                       ("크흠", 0.6), ("크흠", None)])
def test_a_box_the_reader_does_not_return_as_a_short_korean_word_is_left_untouched(text, conf):
    page = _page()
    assert _regions(page, [_word(page, 100, 300, 90, 70)], read=_read(text, conf)) == []


def test_ink_that_is_grey_is_a_form_or_a_sign_not_a_sound_word():
    page = _page()
    assert _regions(page, [_word(page, 100, 300, 90, 70, (90, 90, 90))]) == []


def test_a_box_in_or_touching_a_region_the_page_has_is_left_to_that_region():
    page = _page()
    box = _word(page, 100, 300, 90, 70)
    inside = {"x": 80, "y": 280, "w": 200, "h": 150}
    touching = {"x": 192, "y": 300, "w": 100, "h": 70}
    assert _regions(page, [box], [inside]) == []
    assert _regions(page, [box], [touching]) == []


def test_a_wide_box_is_a_big_sound_word_and_stays_as_drawn():
    page = _page()
    assert _regions(page, [_word(page, 10, 300, 200, 70)]) == []


def test_only_loose_text_boxes_count():
    page = _page()
    assert _regions(page, [{**_word(page, 100, 300, 90, 70), "label": "bubble"}]) == []


def test_a_word_found_at_two_scores_is_one_word():
    page = _page()
    box = _word(page, 100, 300, 90, 70)
    assert len(_regions(page, [box, {**box, "x": 104, "y": 304, "w": 80, "h": 60, "confidence": 0.09}])) == 1


def _ko_page(monkeypatch, tmp_path, found, read):
    page = _page()
    word = _word(page, 100, 300, 90, 70)
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, page)
    calls = []
    monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [
        {"x": 20, "y": 20, "w": 120, "h": 60, "confidence": 0.9, "label": "bubble"}])
    monkeypatch.setattr(scanlate.scanlate_detect, "bubble_ml_weights_cached", lambda: True)
    monkeypatch.setattr(scanlate.scanlate_detect, "detect_bubbles_ml",
                        lambda *a, **k: calls.append(k["confidence"]) or (found(word) if callable(found) else found))
    monkeypatch.setattr(scanlate, "_ocr_scored", lambda _p, box, *_a, **_k: read(box))
    return path, calls


def test_a_korean_page_gets_its_sound_word_as_a_caption_and_other_pages_do_not(monkeypatch, tmp_path):
    path, calls = _ko_page(monkeypatch, tmp_path, lambda word: [word], _read("크흠"))
    bubbles, _ = scanlate.detect_and_ocr_page(path, "ko", small_sound_words=True)
    assert [b["source_text"] for b in bubbles if b["kind"] == "caption"] == ["크흠"]
    assert calls == [scanlate_small_sfx.LOW_CONFIDENCE]
    calls.clear()
    scanlate.detect_and_ocr_page(path, "ko")
    scanlate.detect_and_ocr_page(path, "ja", small_sound_words=True)
    assert calls == []


def test_a_failed_second_finder_pass_leaves_the_page_as_the_normal_read_made_it(monkeypatch, tmp_path):
    def broken(_word):
        raise RuntimeError("no model")
    path, _ = _ko_page(monkeypatch, tmp_path, broken, _read("크흠"))
    bubbles, _ = scanlate.detect_and_ocr_page(path, "ko", small_sound_words=True)
    assert not [b for b in bubbles if b["kind"] == "caption"]


def test_a_one_syllable_word_must_read_surer_and_a_page_end_mark_is_never_one():
    page = _page()
    box = _word(page, 100, 300, 90, 70)
    assert len(_regions(page, [box], read=_read("탁", 0.95))) == 1
    assert _regions(page, [box], read=_read("탁", 0.9)) == []
    assert _regions(page, [box], read=_read("끝", 0.99)) == []
    assert _regions(page, [box], read=_read("다음화", 0.99)) == []


def test_at_most_eight_boxes_are_read_and_the_most_colourful_come_first():
    page = _page()
    found = [_word(page, 10 + 40 * i, 20 + 60 * i, 30, 40) for i in range(12)]
    reads = []

    def read(box):
        reads.append(box)
        box["ocr_confidence"] = 0.95
        return "크흠"
    _regions(page, found, read=read)
    assert len(reads) == scanlate_small_sfx.MAX_CANDIDATES


def test_a_box_the_normal_read_dropped_is_not_read_again():
    page = _page()
    box = _word(page, 100, 300, 90, 70)
    dropped = {"x": 98, "y": 298, "w": 94, "h": 74}
    assert _regions(page, [box], [dropped]) == []


def test_without_the_finder_model_no_second_pass_is_tried(monkeypatch, tmp_path):
    path, calls = _ko_page(monkeypatch, tmp_path, lambda word: [word], _read("크흠"))
    monkeypatch.setattr(scanlate.scanlate_detect, "bubble_ml_weights_cached", lambda: False)
    scanlate.detect_and_ocr_page(path, "ko", small_sound_words=True)
    assert calls == []


def test_a_box_on_a_balloons_rim_that_reads_the_balloons_words_is_not_a_second_word():
    page = _page()
    box = _word(page, 300, 100, 40, 60)
    balloon = {"x": 20, "y": 90, "w": 250, "h": 90, "source_text": "나랑 같아."}
    assert _regions(page, [box], [balloon], _read("나랑같아")) == []
    far = {"x": 20, "y": 500, "w": 250, "h": 90, "source_text": "나랑 같아."}
    assert [w["source_text"] for w in _regions(page, [box], [far], _read("나랑같아"))] == ["나랑같아"]
