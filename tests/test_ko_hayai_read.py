"""Korean comic balloons read by Hayai OCR beside RapidOCR, and the Japanese stamp second look."""
import numpy as np
import pytest

from image_ocr import ocr as ocr_module
from scanlate import scanlate

PAGE = np.full((300, 400, 3), 255, np.uint8)


def _readers(monkeypatch, rapid, hayai, conf=0.93):
    """Fakes the two readers of one Korean box; `hayai` may be an exception to raise."""
    state = {}

    def fake(paths, backend=None, **kwargs):
        if backend == "hayai_ocr":
            if isinstance(hayai, Exception):
                raise hayai
            return hayai
        state["conf"] = conf
        return rapid
    monkeypatch.setattr(ocr_module, "extract_text_from_images", fake)
    monkeypatch.setattr(scanlate, "take_read_confidence", lambda: state.pop("conf", None))
    monkeypatch.setattr(scanlate, "_read_without_hangul", lambda page, box: None)
    box = {"x": 100, "y": 100, "w": 100, "h": 80}
    text = scanlate._ocr_scored("", box, "ko", backend=ocr_module.KO_HAYAI_BACKEND, image=PAGE)
    return text, box


def test_hayai_wording_replaces_rapidocrs_and_the_box_keeps_rapidocrs_confidence(monkeypatch):
    text, box = _readers(monkeypatch, "안녕하세요오늘은", "안녕하세요 오늘은")
    assert text == "안녕하세요 오늘은" and box["ocr_confidence"] == 0.93


def test_a_read_rapidocr_found_to_be_a_site_mark_is_kept(monkeypatch):
    text, _box = _readers(monkeypatch, "HTTPS://EXAMPLE.COM", "하하하")
    assert text == "HTTPS://EXAMPLE.COM"


def test_latin_lettering_rapidocr_read_is_kept(monkeypatch):
    text, _box = _readers(monkeypatch, "HOSPITAL", "병원")
    assert text == "HOSPITAL"


@pytest.mark.parametrize("junk", ["ー", "ワー", "...", "イ"])
def test_a_box_rapidocr_finds_empty_stays_empty_when_hayai_writes_no_hangul(monkeypatch, junk):
    text, _box = _readers(monkeypatch, "", junk)
    assert text == ""


def test_a_box_rapidocr_finds_empty_takes_hayais_hangul_read(monkeypatch):
    text, _box = _readers(monkeypatch, "", "움찔")
    assert text == "움찔"


def test_a_hayai_that_cannot_load_leaves_the_rapidocr_read(monkeypatch):
    text, _box = _readers(monkeypatch, "안녕하세요", OSError("no weights"))
    assert text == "안녕하세요"


def test_a_headroom_refusal_from_hayai_is_not_swallowed(monkeypatch):
    from memory_headroom import HeadroomError
    with pytest.raises(HeadroomError):
        _readers(monkeypatch, "안녕하세요", HeadroomError("low memory"))


def test_a_drawn_region_read_on_its_own_uses_rapidocr_alone(monkeypatch):
    seen = []
    monkeypatch.setattr(ocr_module, "extract_text_from_images",
                        lambda paths, backend=None, **kw: seen.append(backend) or "안녕")
    scanlate.ocr_box_region("", {"x": 100, "y": 100, "w": 100, "h": 80}, "ko",
                            backend=ocr_module.KO_HAYAI_BACKEND, image=PAGE)
    assert seen == ["rapidocr"]


def test_the_art_captions_of_a_korean_page_still_use_rapidocr():
    assert scanlate.caption_line_backend("ko", ocr_module.KO_HAYAI_BACKEND) == "rapidocr"


def test_the_japanese_page_stamp_is_flagged_on_every_page_whichever_way_hayai_garbles_it():
    """Nine stamp boxes on consecutive pages, as v2.7-cjk read them: one right, the rest three kanji
    ending in 村. Today's reader read all nine the same, so none may come out unflagged."""
    from scanlate import scanlate_watermark
    reads = ["量面村", "量面村", "清画村", "量面村", "漫画村", "漫画村", "漫画村", "漫画村", "清画村"]
    pages = [[{"x": 900, "y": 40, "w": 120, "h": 60, "source_text": text, "skip": False, "kind": "sign"}] for text in reads]
    for page in pages:
        scanlate_watermark.flag_site_marks(page, width=1000, height=1400)
    assert [page[0]["skip"] for page in pages] == [True] * 9


def test_a_balloon_that_reads_as_the_stamp_shape_is_dialogue_not_a_stamp():
    from scanlate import scanlate_watermark
    region = {"x": 900, "y": 40, "w": 120, "h": 60, "source_text": "映画村", "skip": False, "kind": "bubble"}
    scanlate_watermark.flag_site_marks([region], width=1000, height=1400)
    assert not region["skip"]


class TestWeightsAfterTheUpdate:
    """The live PC has the older Hayai weights on disk, not these."""

    def _usable(self, monkeypatch, on_disk, offline=False, down=False):
        from lib import model_offline
        monkeypatch.setattr(ocr_module, "backend_problem", lambda *a, **k: None)
        monkeypatch.setattr(ocr_module, "hayai_code_refused", lambda: False)
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: on_disk)
        monkeypatch.setattr(model_offline, "active", lambda: offline)
        monkeypatch.setitem(ocr_module._hub_down_until, ocr_module.HAYAI_OCR_REPO,
                            __import__("time").monotonic() + 60 if down else 0.0)
        return ocr_module.auto_ocr_backend("ko"), ocr_module.auto_ocr_backend("ja")

    def test_with_the_weights_on_disk_both_languages_use_hayai(self, monkeypatch):
        assert self._usable(monkeypatch, True) == (ocr_module.KO_HAYAI_BACKEND, "hayai_ocr")

    def test_without_weights_and_online_both_still_pick_hayai_so_the_run_fetches_them(self, monkeypatch):
        assert self._usable(monkeypatch, False) == (ocr_module.KO_HAYAI_BACKEND, "hayai_ocr")

    def test_without_weights_and_offline_korean_uses_rapidocr_and_japanese_manga_ocr(self, monkeypatch):
        assert self._usable(monkeypatch, False, offline=True) == ("rapidocr", "manga_ocr")

    def test_after_a_failed_fetch_the_other_readers_are_used_until_the_hub_is_tried_again(self, monkeypatch):
        assert self._usable(monkeypatch, False, down=True) == ("rapidocr", "manga_ocr")

    def test_a_failed_fetch_marks_hayai_down_and_raises(self, monkeypatch):
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: False)
        monkeypatch.setattr(ocr_module, "_pinned_snapshot", lambda *a, **k: (_ for _ in ()).throw(OSError("404")))
        monkeypatch.setitem(ocr_module._hub_down_until, ocr_module.HAYAI_OCR_REPO, 0.0)
        with pytest.raises(OSError):
            ocr_module.ensure_hayai_weights()
        assert ocr_module._hub_down_until[ocr_module.HAYAI_OCR_REPO] > 0.0

    def test_a_run_fetches_missing_weights_first_and_rereads_the_auto_pick_after_a_failure(self, monkeypatch):
        from services import scanlate_run_service as run
        calls = []
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: False)
        monkeypatch.setattr(ocr_module, "ensure_hayai_weights", lambda: (_ for _ in ()).throw(OSError("down")))
        monkeypatch.setattr(run.background_jobs, "update_progress", lambda jid, p, note: calls.append(note))
        assert run._fetch_hayai_weights("j", ocr_module.KO_HAYAI_BACKEND) is True
        assert calls and "Downloading" in calls[0]
        assert run._fetch_hayai_weights("j", "rapidocr") is False
