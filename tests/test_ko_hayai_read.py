"""Korean comic balloons read by Hayai OCR beside RapidOCR, and the Japanese stamp second look."""
import numpy as np
import pytest

from image_ocr import ocr as ocr_module
from scanlate import scanlate

PAGE = np.full((300, 400, 3), 255, np.uint8)


def _readers(monkeypatch, rapid, hayai, conf=0.93, size=(100, 80)):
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
    box = {"x": 100, "y": 100, "w": size[0], "h": size[1]}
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


@pytest.mark.parametrize("lone", ["그", "그."])
def test_a_lone_syllable_only_hayai_sees_in_a_thin_sliver_is_not_taken_for_text(monkeypatch, lone):
    text, _box = _readers(monkeypatch, "", lone, size=(38, 94))
    assert text == ""


def test_a_lone_syllable_only_hayai_sees_in_a_roundish_box_is_a_real_balloon(monkeypatch):
    text, _box = _readers(monkeypatch, "", "네")
    assert text == "네"


def test_a_lone_syllable_both_readers_see_is_kept(monkeypatch):
    text, _box = _readers(monkeypatch, "응", "응")
    assert text == "응"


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
    """Nine stamp boxes on consecutive pages, as v2.7-cjk read them: the stamp as drawn or three kanji
    ending in 村. Today's reader read all nine the same, so none may come out unflagged."""
    from scanlate import scanlate_watermark
    reads = ["量面村", "量面村", "清画村", "量面村", "清面村", "清面村", "清面村", "清面村", "清画村"]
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


class TestPageReadNeverWaitsOnDownload:
    """The phone's page reads use the older reader while Hayai's weights download in the background."""

    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        import threading
        from lib import model_offline
        monkeypatch.setattr(ocr_module, "backend_problem", lambda *a, **k: None)
        monkeypatch.setattr(ocr_module, "hayai_code_refused", lambda: False)
        monkeypatch.setattr(model_offline, "active", lambda: False)
        monkeypatch.setitem(ocr_module._hub_down_until, ocr_module.HAYAI_OCR_REPO, 0.0)
        monkeypatch.setattr(ocr_module, "_hayai_fetch_thread", None)
        self.fetches = []
        self.fetched = threading.Event()

        def fetch():
            self.fetches.append(1)
            self.fetched.set()
        monkeypatch.setattr(ocr_module, "ensure_hayai_weights", fetch)

    def test_weights_present_changes_nothing_and_fetches_nothing(self, monkeypatch):
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: True)
        assert ocr_module.reader_while_hayai_downloads("ko") is None
        assert ocr_module.reader_while_hayai_downloads("ja") is None
        assert self.fetches == []

    def test_weights_missing_reads_with_the_older_reader_and_starts_one_download(self, monkeypatch):
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: False)
        assert ocr_module.reader_while_hayai_downloads("ko") == "rapidocr"
        assert ocr_module.reader_while_hayai_downloads("ja") == "manga_ocr"
        assert self.fetched.wait(5)
        ocr_module._hayai_fetch_thread.join(5)
        assert len(self.fetches) >= 1

    def test_a_failed_download_is_logged_and_does_not_raise_into_the_page(self, monkeypatch):
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: False)
        monkeypatch.setattr(ocr_module, "ensure_hayai_weights", lambda: (_ for _ in ()).throw(OSError("down")))
        assert ocr_module.reader_while_hayai_downloads("ja") == "manga_ocr"
        ocr_module._hayai_fetch_thread.join(5)
        assert not ocr_module._hayai_fetch_thread.is_alive()

    def test_korean_without_rapidocr_starts_no_download(self, monkeypatch):
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: False)
        monkeypatch.setattr(ocr_module, "backend_problem", lambda name, *a, **k: "missing" if name == "rapidocr" else None)
        assert ocr_module.reader_while_hayai_downloads("ko") is None
        assert self.fetches == []

    def test_other_languages_are_not_touched(self, monkeypatch):
        monkeypatch.setattr(ocr_module, "hayai_ocr_on_disk", lambda: False)
        assert ocr_module.reader_while_hayai_downloads("zh") is None
        assert self.fetches == []


class TestNameMemory:
    """Hayai spells the invented name 서을이 as the common word 서음이; RapidOCR's read is put back once the run has seen it."""

    def _memory_after(self, *rapid_reads):
        from scanlate.ko_name_memory import KoreanNameMemory
        memory = KoreanNameMemory()
        for text in rapid_reads:
            memory.correct(text, text)
        return memory

    def test_repeated_name_is_put_back(self):
        memory = self._memory_after("민우씨와\n서을이를\n만난지도요")
        assert memory.correct("언니분의 바람대로 서음이를 잘 키우기", "언니분의바람대로\n서을이를\n잘키우기") \
            == "언니분의 바람대로 서을이를 잘 키우기"

    def test_first_mention_keeps_hayai(self):
        from scanlate.ko_name_memory import KoreanNameMemory
        assert KoreanNameMemory().correct("서음이도 안녕.", "서을이도 안녕.") == "서음이도 안녕."

    def test_different_length_reads_still_align(self):
        memory = self._memory_after("민우씨와 서을이를")
        assert memory.correct("그런데 또 서음이 얼굴을 보고 이지며", "그런데또\n서을이얼굴을") \
            == "그런데 또 서을이 얼굴을 보고 이지며"

    def test_unbacked_difference_keeps_hayai(self):
        memory = self._memory_after("오늘은 날씨가 좋다")
        assert memory.correct("서음이를 봤다", "서을이를 봤다") == "서음이를 봤다"

    def test_two_syllable_difference_is_left_alone(self):
        memory = self._memory_after("서을이를 만났다")
        assert memory.correct("다믐읻를 만났다", "서을이를 만났다") == "다믐읻를 만났다"

    def test_balloon_read_uses_the_memory(self, monkeypatch):
        from scanlate import scanlate
        from scanlate.ko_name_memory import KoreanNameMemory
        memory = KoreanNameMemory()
        reads = iter([("서을이를 만났다", "서을이를 만났다"), ("서을이를 또 봤다", "서음이를 또 봤다")])
        current = {}

        def fake_scored(path, box, lang, **kw):
            current["hayai"] = next(reads)
            return current["hayai"][0]

        monkeypatch.setattr(scanlate, "_ocr_scored", fake_scored)
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: current["hayai"][1])
        box = {}
        scanlate._korean_balloon_read("p.png", box, {}, memory)
        assert scanlate._korean_balloon_read("p.png", box, {}, memory) == "서을이를 또 봤다"

    def test_glossary_name_fixes_a_first_mention(self):
        from scanlate.ko_name_memory import KoreanNameMemory
        memory = KoreanNameMemory(["서을이"])
        assert memory.correct("서음이도 안녕.", "서을이도 안녕.") == "서을이도 안녕."


class TestNameMemoryAcrossRequests:
    """A phone sends a chapter as several requests: the memory has to belong to the run, not to one call."""

    def test_same_run_shares_one_memory_and_other_runs_do_not(self):
        from services import extension_bridge_service as bridge
        first = bridge._name_memory({"source_language": "ko", "run_id": "run-aaaaaaaa"})
        assert bridge._name_memory({"source_language": "ko", "run_id": "run-aaaaaaaa"}) is first
        assert bridge._name_memory({"source_language": "ko", "run_id": "run-bbbbbbbb"}) is not first

    def test_only_korean_runs_get_one(self):
        from services import extension_bridge_service as bridge
        assert bridge._name_memory({"source_language": "ja", "run_id": "run-cccccccc"}) is None

    def test_a_job_without_run_id_keeps_one_memory_for_its_pages(self):
        from services import extension_bridge_service as bridge
        job = {"source_language": "ko", "run_id": ""}
        assert bridge._name_memory(job) is bridge._name_memory(job)

    def test_fresh_page_passes_the_runs_memory_to_the_read(self, monkeypatch):
        """The recorded fault: the phone path never gave the read a memory, so no name was ever put back."""
        from services import extension_bridge_service as bridge
        seen = {}

        def fake_translate_image(*args, **kwargs):
            seen["memory"] = kwargs.get("name_memory")
            raise bridge.page_turns.Stopped()

        monkeypatch.setattr(bridge.page_server, "translate_image", fake_translate_image)
        monkeypatch.setattr(bridge, "refuse_over_cap", lambda: None)
        job = {"source_language": "ko", "run_id": "run-dddddddd", "drama_id": None, "source_url": "", "store": False,
               "member": False, "typeset": False, "typeset_style": None, "typeset_max_width": None,
               "flat_pages": type("F", (), {"undrawn": lambda self, image: False})()}
        image = {"key": "p1", "url": "", "content": b"x", "content_type": "image/jpeg"}
        bridge._translate_fresh(image, job, None, None, 0.0)
        assert seen["memory"] is bridge._name_memory(job)

    def test_requests_of_one_run_in_recorded_order(self):
        """Two balloons of a later request are put right from a balloon of an earlier one (made-up syllables)."""
        from services import extension_bridge_service as bridge
        reads = [  # (RapidOCR read, Hayai read) per box, in the order the boxes finished
            ("서을이를 만났다", "서음이를 만났다"),
            ("오늘은 날씨가 좋다", "오늘은 날씨가 좋다"),
            ("언니와서을이가\n웃는다", "언니와 서음이가 웃는다"),
            ("그리고서을이만", "그리고 서음이만"),
        ]
        memory = bridge._name_memory({"source_language": "ko", "run_id": "run-eeeeeeee"})
        out = [memory.correct(hayai, rapid) for rapid, hayai in reads]
        assert out == ["서음이를 만났다", "오늘은 날씨가 좋다", "언니와 서을이가 웃는다", "그리고 서을이만"]


class TestInterimReadIsNotKept:
    """A page read by the older reader while Hayai downloads is shown, not cached as the new reader's read."""

    def _run(self, monkeypatch, interim):
        from services import extension_bridge_service as bridge
        kept = []
        answer = {"width": 1, "height": 1, "regions": [], "notes": [], "untranslated_lines": 0,
                  "_kept_read": {"notes": [], "regions": []}, **({"_interim_reader": True} if interim else {})}
        monkeypatch.setattr(bridge.page_server, "translate_image", lambda *a, **k: dict(answer))
        monkeypatch.setattr(bridge, "refuse_over_cap", lambda: None)
        monkeypatch.setattr(bridge, "_remember_quick_read", lambda key, result: kept.append(("memory", key)))
        monkeypatch.setattr(bridge, "_remember_on_disk", lambda key, *a, **k: kept.append(("disk", key)))
        monkeypatch.setattr(bridge, "_remember_read", lambda key, *a, **k: kept.append(("read", key)))
        monkeypatch.setattr(bridge, "_log_page_time", lambda *a, **k: None)
        monkeypatch.setattr(bridge, "_record_run_notes", lambda *a, **k: None)
        monkeypatch.setattr(bridge, "_show_original_when_not_redrawn", lambda *a, **k: None)
        monkeypatch.setattr(bridge, "_read_key", lambda *a, **k: "rk")
        job = {"source_language": "ko", "run_id": "run-ffffffff", "drama_id": None, "source_url": "", "store": True,
               "member": False, "typeset": False, "typeset_style": None, "typeset_max_width": None,
               "flat_pages": type("F", (), {"undrawn": lambda self, image: False})()}
        image = {"key": "p1", "url": "", "content": b"x", "content_type": "image/jpeg"}
        status, result = bridge._translate_fresh(image, job, None, "k", 0.0)
        assert status == "page" and "_interim_reader" not in result
        assert job.get("interim_reader", False) is interim
        return kept

    def test_a_page_read_with_the_reader_of_the_moment_is_not_cached(self, monkeypatch):
        assert all(key is None for _, key in self._run(monkeypatch, True))

    def test_a_page_read_with_hayai_is_cached_as_before(self, monkeypatch):
        assert {(name, key) for name, key in self._run(monkeypatch, False)} == {
            ("memory", "k"), ("disk", "k"), ("read", "rk")}


class TestSeamWindowRead:
    """The seam window read is read like a page of its run: with the run's name memory, and not kept when interim."""

    def _read(self, monkeypatch, interim):
        from services import extension_bridge_service as bridge
        seen = {}

        def fake(*args, **kwargs):
            seen.update(kwargs)
            return {"width": 1, "height": 1, "regions": [], "_kept_read": {}, **({"_interim_reader": True} if interim else {})}
        monkeypatch.setattr(bridge.page_server, "translate_image", fake)
        job = {"source_language": "ko", "run_id": "run-seam-window", "drama_id": None, "source_url": "", "member": False,
               "typeset": True, "typeset_style": None, "typeset_max_width": None}
        result = bridge._read_seam_window(job)(b"png")
        return seen, job, result

    def test_the_window_is_read_with_the_runs_name_memory(self, monkeypatch):
        from services import extension_bridge_service as bridge
        seen, job, _ = self._read(monkeypatch, False)
        assert seen["name_memory"] is bridge._name_memory(job)
        assert job.get("interim_reader", False) is False

    def test_an_interim_window_read_marks_the_job_and_is_not_passed_on(self, monkeypatch):
        seen, job, result = self._read(monkeypatch, True)
        assert "_interim_reader" not in result and job["interim_reader"] is True
