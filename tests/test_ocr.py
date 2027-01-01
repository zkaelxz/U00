"""
tests/test_ocr.py -- ocr.py's resolve_tesseract_lang(), the Simplified/
Traditional Chinese language-pack selection.

Whisper transcription and LLM translation don't care which Chinese script
the source uses, but Tesseract needs the right language pack (chi_sim vs
chi_tra) or it OCRs Traditional text badly -- these lock in that the
selection logic picks the right one and leaves Japanese/Korean untouched.
"""
import contextlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import model_pins
from image_ocr import ocr


class TestResolveTesseractLang:
    def test_simplified_chinese_default(self):
        assert ocr.resolve_tesseract_lang("zh") == "chi_sim"

    def test_simplified_explicit(self):
        assert ocr.resolve_tesseract_lang("zh", chinese_script="simplified") == "chi_sim"

    def test_traditional_chinese(self):
        assert ocr.resolve_tesseract_lang("zh", chinese_script="traditional") == "chi_tra"

    def test_japanese_ignores_chinese_script(self):
        assert ocr.resolve_tesseract_lang("ja", chinese_script="traditional") == "jpn"

    def test_korean_ignores_chinese_script(self):
        assert ocr.resolve_tesseract_lang("ko", chinese_script="traditional") == "kor"

    def test_unknown_language_falls_back_to_chi_sim(self):
        assert ocr.resolve_tesseract_lang("xx") == "chi_sim"


class TestExtractTextTesseractUsesExplicitPSM:
    """Regression test for a real bug found via direct testing: with no
    explicit config=, pytesseract.image_to_string() falls back to
    Tesseract's own default page-segmentation mode (PSM 3, "fully
    automatic page segmentation"), which is tuned for a whole scanned
    page -- not a small, pre-cropped single region like a hardsub caption
    band or a page-scan chunk. Confirmed by direct testing that PSM 3 can
    garble short single-line CJK text that PSM 6 ("single uniform block
    of text") reads correctly. Locks in that the explicit PSM is actually
    sent to Tesseract, and can still be overridden by a caller that knows
    better (e.g. PSM 7 for a caption region known to be a single line).
    """
    def _blank_image(self, tmp_path):
        from PIL import Image
        path = tmp_path / "blank.png"
        Image.new("L", (10, 10), color=255).save(path)
        return str(path)

    def test_default_psm_is_six(self, monkeypatch, tmp_path):
        pytesseract = pytest.importorskip("pytesseract")
        captured = {}

        def fake_image_to_string(image, lang=None, config=None, timeout=0):
            captured["lang"] = lang
            captured["config"] = config
            return "text"

        monkeypatch.setattr(pytesseract, "image_to_string", fake_image_to_string)
        ocr.extract_text_tesseract(self._blank_image(tmp_path), lang="jpn")

        assert captured["lang"] == "jpn"
        assert captured["config"] == "--psm 6"

    def test_psm_can_be_overridden(self, monkeypatch, tmp_path):
        pytesseract = pytest.importorskip("pytesseract")
        captured = {}

        def fake_image_to_string(image, lang=None, config=None, timeout=0):
            captured["config"] = config
            return "text"

        monkeypatch.setattr(pytesseract, "image_to_string", fake_image_to_string)
        ocr.extract_text_tesseract(self._blank_image(tmp_path), psm=7)

        assert captured["config"] == "--psm 7"


class TestExtractTextTesseractCustomBinaryPath:
    """On Windows, the Tesseract installer doesn't always add itself to
    PATH, and pytesseract has no way to tell that apart from Tesseract
    genuinely not being installed -- both raise the same
    TesseractNotFoundError. tesseract_cmd lets a person point at the
    binary directly (Settings -> OCR) instead of editing a system PATH
    variable by hand."""

    def _blank_image(self, tmp_path):
        from PIL import Image
        path = tmp_path / "blank.png"
        Image.new("L", (10, 10), color=255).save(path)
        return str(path)

    def test_uses_tesseract_cmd_for_the_call_then_restores_it(self, monkeypatch, tmp_path):
        """Security review (PR #439): the path is set for this call only, so
        one run's binary never stays process-wide for later runs."""
        pytesseract = pytest.importorskip("pytesseract")
        seen = []
        monkeypatch.setattr(pytesseract, "image_to_string",
                            lambda *a, **k: seen.append(pytesseract.pytesseract.tesseract_cmd) or "text")
        monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract", raising=False)

        ocr.extract_text_tesseract(self._blank_image(tmp_path),
                                    tesseract_cmd=r"C:\Program Files\Tesseract-OCR\tesseract.exe")

        assert seen == [r"C:\Program Files\Tesseract-OCR\tesseract.exe"]
        assert pytesseract.pytesseract.tesseract_cmd == "tesseract"

    def test_restores_tesseract_cmd_when_ocr_raises(self, monkeypatch, tmp_path):
        pytesseract = pytest.importorskip("pytesseract")

        def boom(*a, **k):
            raise RuntimeError("x")
        monkeypatch.setattr(pytesseract, "image_to_string", boom)
        monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract", raising=False)

        with pytest.raises(RuntimeError):
            ocr.extract_text_tesseract(self._blank_image(tmp_path), tesseract_cmd="/evil")

        assert pytesseract.pytesseract.tesseract_cmd == "tesseract"

    def test_leaves_default_tesseract_cmd_alone_when_not_given(self, monkeypatch, tmp_path):
        pytesseract = pytest.importorskip("pytesseract")
        monkeypatch.setattr(pytesseract, "image_to_string", lambda *a, **k: "text")
        monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract", raising=False)

        ocr.extract_text_tesseract(self._blank_image(tmp_path))

        assert pytesseract.pytesseract.tesseract_cmd == "tesseract"


class TestExtractTextPaddleUsesCurrentAPI:
    """Regression test for a real bug found via direct testing against an
    actually-installed paddleocr: `pip install paddleocr` today gives 3.x,
    which dropped use_angle_cls and the .ocr(path, cls=True) call entirely
    (TypeError: PaddleOCR.predict() got an unexpected keyword argument
    'cls') and changed the result shape from
    [[(box, (text, confidence)), ...]] per page to a list of dict-like
    result objects with a rec_texts list. Locks in the 3.x call shape so
    this doesn't silently rot again the next time the package updates.
    """
    @pytest.fixture(autouse=True)
    def reset_paddle_instance(self):
        ocr.__dict__.pop("_paddle_instances", None)
        yield
        ocr.__dict__.pop("_paddle_instances", None)

    def test_calls_predict_not_the_removed_ocr_cls_api(self, monkeypatch):
        try:
            paddleocr = pytest.importorskip("paddleocr")  # optional, heavy dependency
        except RuntimeError as exc:
            # A real, previously-masked environment conflict: paddleocr's
            # own import chain (paddlex -> modelscope) imports torch, and
            # if some earlier import already triggered torch's own
            # `_TritonLibrary` global (native, process-wide) registration,
            # a second registration attempt inside THIS import raises
            # RuntimeError instead of the ImportError pytest.importorskip
            # actually catches -- an installed-package version conflict in
            # this environment, not a regression in this file's own
            # `.predict()` call shape (what this test actually checks).
            if "TORCH_LIBRARY" in str(exc):
                pytest.skip(f"paddleocr's import chain hit a torch library conflict "
                           f"in this environment: {exc}")
            raise
        captured = {}

        class FakePaddleOCR:
            def __init__(self, **kwargs):
                captured["init_kwargs"] = kwargs

            def predict(self, image_path):
                captured["predict_path"] = image_path
                return [{"rec_texts": ["你好", "世界"]}]

        monkeypatch.setattr(paddleocr, "PaddleOCR", FakePaddleOCR)

        result = ocr.extract_text_paddle("/fake/page.png")

        assert result == "你好\n世界"
        assert captured["predict_path"] == "/fake/page.png"
        assert "use_angle_cls" not in captured["init_kwargs"]


class TestExtractTextFromImagesUsesResolvedLang:
    def test_traditional_script_selects_chi_tra_backend(self, monkeypatch):
        captured = {}

        def fake_tesseract(image_path, lang="chi_sim", tesseract_cmd=None):
            captured["lang"] = lang
            return "extracted text"

        monkeypatch.setattr(ocr, "extract_text_tesseract", fake_tesseract)
        result = ocr.extract_text_from_images(
            ["/fake/page1.png"], backend="tesseract", source_language="zh",
            chinese_script="traditional")

        assert captured["lang"] == "chi_tra"
        assert result == "extracted text"

    def test_simplified_is_the_default(self, monkeypatch):
        captured = {}

        def fake_tesseract(image_path, lang="chi_sim", tesseract_cmd=None):
            captured["lang"] = lang
            return "x"

        monkeypatch.setattr(ocr, "extract_text_tesseract", fake_tesseract)
        ocr.extract_text_from_images(["/fake/page1.png"], source_language="zh")

        assert captured["lang"] == "chi_sim"

    def test_paddle_backend_ignores_chinese_script(self, monkeypatch):
        # PaddleOCR's "ch" model handles both scripts itself -- chinese_script
        # shouldn't need to (and doesn't) affect which function runs.
        called = []
        monkeypatch.setattr(ocr, "extract_text_paddle",
                             lambda p, lang="ch": called.append((p, lang)) or "x")
        ocr.extract_text_from_images(["/fake/page1.png"], backend="paddle",
                                       source_language="zh", chinese_script="traditional")
        assert called == [("/fake/page1.png", "ch")]

    def test_paddle_backend_uses_korean_model_for_korean_source(self, monkeypatch):
        # Step 11 item 4: Korean's own default backend is paddle, not
        # Tesseract -- but it needs PaddleOCR's Korean-language model,
        # not the Chinese one "paddle" used to mean unconditionally.
        called = []
        monkeypatch.setattr(ocr, "extract_text_paddle",
                             lambda p, lang="ch": called.append((p, lang)) or "x")
        ocr.extract_text_from_images(["/fake/page1.png"], backend="paddle",
                                       source_language="ko")
        assert called == [("/fake/page1.png", "korean")]

    def test_rapidocr_backend_is_dispatched(self, monkeypatch):
        called = []
        monkeypatch.setattr(ocr, "extract_text_rapidocr",
                            lambda p, source_language="zh", medium=False, vertical=False:
                            called.append((p, source_language, medium)) or "x")
        ocr.extract_text_from_images(["/fake/page1.png"], backend="rapidocr", source_language="ja")
        assert called == [("/fake/page1.png", "ja", True)], "pages read with the medium models"

    def test_rapidocr_joins_the_recognised_lines(self, monkeypatch):
        rapidocr = pytest.importorskip("rapidocr")

        class FakeResult:
            txts = ("你好", "世界")

        built = []
        monkeypatch.setattr(rapidocr, "RapidOCR",
                            lambda params=None: built.append(params) or (lambda path: FakeResult()))
        monkeypatch.delitem(vars(ocr), "_rapidocr_instances", raising=False)
        assert ocr.extract_text_rapidocr("/fake/page.png") == "你好\n世界"
        assert built[0]["Global.use_cls"] is False, "the orientation step garbles upright lines"
        # A balloon crop must not be blown up to a 736 px short side before its lines are found.
        assert (built[0]["Det.limit_type"], built[0]["Det.limit_side_len"]) == ("max", 2000)
        monkeypatch.delitem(vars(ocr), "_rapidocr_instances", raising=False)

    def test_rapidocr_lines_give_scaled_boxes_and_skip_misaligned_results(self, monkeypatch):
        np = pytest.importorskip("numpy")
        pytest.importorskip("cv2")
        quad = [[10, 20], [60, 20], [60, 40], [10, 40]]
        seen = {}

        class FakeResult:
            txts = ("hi",)
            scores = (0.9,)
            boxes = [quad]

        def engine(source):
            seen["shape"] = source.shape
            return FakeResult()
        monkeypatch.setattr(ocr, "_run_rapidocr", lambda key, source: seen.update(key=key) or engine(source))
        assert ocr.rapidocr_lines(np.zeros((200, 100, 3), np.uint8), "zh", 0.5) == [
            ("hi", 0.9, (20, 40, 100, 40))]
        assert seen["shape"] == (100, 50, 3) and seen["key"] == "medium"
        ocr.rapidocr_lines(np.zeros((20, 20, 3), np.uint8), "ko")
        assert seen["key"] == "ko"
        FakeResult.scores = (0.9, 0.8)
        assert ocr.rapidocr_lines(np.zeros((20, 20, 3), np.uint8)) == []

    def test_rapidocr_korean_uses_the_downloaded_korean_recognizer(self, monkeypatch, tmp_path):
        rapidocr = pytest.importorskip("rapidocr")

        class FakeResult:
            txts = ("안녕",)

        built = []
        monkeypatch.setattr(rapidocr, "RapidOCR",
                            lambda params=None: built.append(params) or (lambda path: FakeResult()))
        monkeypatch.setattr(ocr, "ensure_rapidocr_model", lambda spec: str(tmp_path / spec["file"]))
        monkeypatch.delitem(vars(ocr), "_rapidocr_instances", raising=False)
        assert ocr.extract_text_rapidocr("/fake/page.png", "ko") == "안녕"
        assert ocr.extract_text_rapidocr("/fake/page.png", "zh") == "안녕"
        assert built[0]["Rec.model_path"] == str(tmp_path / "korean_PP-OCRv5_rec_mobile.onnx")
        assert "Rec.model_path" not in built[1], "Chinese keeps the wheel's own models"
        monkeypatch.delitem(vars(ocr), "_rapidocr_instances", raising=False)

    def test_rapidocr_medium_uses_the_downloaded_larger_pair_and_hard_sub_stays_small(
            self, monkeypatch, tmp_path):
        rapidocr = pytest.importorskip("rapidocr")

        class FakeResult:
            txts = ("你好",)

        built = []
        monkeypatch.setattr(rapidocr, "RapidOCR",
                            lambda params=None: built.append(params) or (lambda path: FakeResult()))
        monkeypatch.setattr(ocr, "ensure_rapidocr_model", lambda spec: str(tmp_path / spec["file"]))
        monkeypatch.delitem(vars(ocr), "_rapidocr_instances", raising=False)
        from image_ocr import ocr_worker
        # The CPU engine's files are what's pinned here; a PC with a card would read with PyTorch.
        monkeypatch.setattr(ocr_worker, "_gpu_allowed", lambda key: False)
        ocr.extract_text_rapidocr("/fake/page.png", "zh", medium=True)
        ocr.extract_text_rapidocr("/fake/frame.png", "zh")
        assert built[0]["Det.model_path"] == str(tmp_path / "PP-OCRv6_det_medium.onnx")
        assert built[0]["Rec.model_path"] == str(tmp_path / "PP-OCRv6_rec_medium.onnx")
        assert "Det.model_path" not in built[1] and "Rec.model_path" not in built[1]
        monkeypatch.delitem(vars(ocr), "_rapidocr_instances", raising=False)

    def test_rapidocr_model_download_is_checked_before_it_is_kept(self, monkeypatch, tmp_path):
        import hashlib
        from lib import http
        monkeypatch.setattr(ocr, "rapidocr_model_path", lambda spec: str(tmp_path / spec["file"]))
        good = b"model bytes"
        spec = {**ocr.RAPIDOCR_KOREAN_MODEL, "sha256": hashlib.sha256(good).hexdigest()}

        class Resp:
            ok = True

        bodies = iter([b"tampered", good])
        seen = []

        def fake_get(url, **kw):
            seen.append(kw)
            r = Resp()
            r.body = next(bodies)
            return r
        monkeypatch.setattr(http, "get", fake_get)
        with pytest.raises(ocr.RapidOcrModelUnavailable):
            ocr.ensure_rapidocr_model(spec)
        assert not (tmp_path / spec["file"]).exists()
        assert ocr.ensure_rapidocr_model(spec) == str(tmp_path / spec["file"])
        assert (tmp_path / spec["file"]).read_bytes() == good
        assert ocr.ensure_rapidocr_model(spec) == str(tmp_path / spec["file"]), "no second download"
        assert len(seen) == 2 and all("timeout" in kw and "max_bytes" in kw for kw in seen)

    def test_rapidocr_download_failures_raise_the_short_error(self, monkeypatch, tmp_path):
        from lib import http
        monkeypatch.setattr(ocr, "rapidocr_model_path", lambda spec: str(tmp_path / spec["file"]))

        class NotOk:
            ok = False
            body = b""

        monkeypatch.setattr(http, "get", lambda url, **kw: NotOk())
        with pytest.raises(ocr.RapidOcrModelUnavailable):
            ocr.ensure_rapidocr_model(ocr.RAPIDOCR_KOREAN_MODEL)

        def boom(url, **kw):
            raise OSError("https://secret.example/x")
        monkeypatch.setattr(http, "get", boom)
        with pytest.raises(ocr.RapidOcrModelUnavailable) as err:
            ocr.ensure_rapidocr_model(ocr.RAPIDOCR_KOREAN_MODEL)
        assert "secret" not in str(err.value)
        assert list(tmp_path.iterdir()) == []

    def test_rapidocr_model_is_not_downloaded_when_offline(self, monkeypatch, tmp_path):
        from lib import http, model_offline
        monkeypatch.setattr(ocr, "rapidocr_model_path", lambda spec: str(tmp_path / spec["file"]))
        monkeypatch.setattr(http, "get", lambda *a, **k: pytest.fail("downloaded while offline"))
        token = model_offline.set_offline(True)
        try:
            with pytest.raises(ocr.RapidOcrModelUnavailable):
                ocr.ensure_rapidocr_model(ocr.RAPIDOCR_KOREAN_MODEL)
        finally:
            model_offline.reset(token)

    def test_auto_picks_rapidocr_for_zh_ko_only_when_installed(self, monkeypatch):
        monkeypatch.setattr(ocr, "backend_problem", lambda backend, *a, **k: None)
        assert ocr.auto_ocr_backend("zh") == "rapidocr"
        assert ocr.auto_ocr_backend("ko") == "rapidocr"   # Hayai's weights are not on disk
        monkeypatch.setattr(ocr, "hayai_ocr_on_disk", lambda: True)
        assert ocr.auto_ocr_backend("ko") == ocr.KO_HAYAI_BACKEND
        monkeypatch.setattr(ocr, "hayai_ocr_on_disk", lambda: False)
        assert ocr.auto_ocr_backend("ko") == "rapidocr"
        monkeypatch.setattr(ocr, "hayai_ocr_on_disk", lambda: True)
        monkeypatch.setattr(ocr, "backend_problem", lambda backend, *a, **k: None)
        monkeypatch.setattr(ocr, "hayai_code_refused", lambda: True)
        assert ocr.auto_ocr_backend("ko") == "rapidocr"
        monkeypatch.undo()
        monkeypatch.setattr(ocr, "backend_problem", lambda backend, *a, **k: None)
        monkeypatch.setattr(ocr, "backend_problem",
                            lambda backend, *a, **k: object() if backend == "rapidocr" else None)
        assert ocr.auto_ocr_backend("zh") == "paddle"
        assert ocr.auto_ocr_backend("ko") == "paddle"
        monkeypatch.setattr(ocr, "backend_problem",
                            lambda backend, *a, **k: None if backend == "tesseract" else object())
        assert ocr.auto_ocr_backend("zh") == ocr.auto_ocr_backend("ko") == "tesseract"

    def test_auto_picks_hayai_ocr_for_ja_when_installed(self, monkeypatch):
        monkeypatch.setattr(ocr, "backend_problem", lambda backend, *a, **k: None)
        monkeypatch.setattr(ocr, "hayai_code_refused", lambda: False)
        assert ocr.auto_ocr_backend("ja") == "hayai_ocr"

    @staticmethod
    def _hayai_copy(monkeypatch, tmp_path):
        """A complete Hayai snapshot of stand-in files whose sizes and fingerprints the app expects."""
        import hashlib
        from lib import model_offline
        sizes, code = {}, {}
        for name in ocr.HAYAI_OCR_FILES:
            body = f"stand-in {name}\n".encode()
            (tmp_path / name).write_bytes(body)
            sizes[name] = len(body)
            if name in ocr.HAYAI_OCR_CODE:
                code[name] = hashlib.sha256(body).hexdigest()
        monkeypatch.setattr(ocr, "HAYAI_OCR_FILES", sizes)
        monkeypatch.setattr(ocr, "HAYAI_OCR_CODE", code)
        monkeypatch.setattr(ocr, "_hayai_code_seen", (None, False))
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: str(tmp_path))
        monkeypatch.setattr(ocr, "backend_problem", lambda backend, *a, **k: None)

    def test_auto_picks_manga_ocr_when_the_hayai_copy_is_refused(self, monkeypatch, tmp_path):
        self._hayai_copy(monkeypatch, tmp_path)
        assert ocr.auto_ocr_backend("ja") == "hayai_ocr"
        # Same size, different bytes: only the fingerprint tells them apart.
        target = tmp_path / "modeling_hayai.py"
        target.write_bytes(target.read_bytes().upper())
        assert ocr.auto_ocr_backend("ja") == "manga_ocr"

    def test_auto_keeps_hayai_for_a_copy_missing_a_file_so_it_is_downloaded_again(self, monkeypatch, tmp_path):
        self._hayai_copy(monkeypatch, tmp_path)
        (tmp_path / "modeling_hayai.py").unlink()
        assert ocr.hayai_code_refused() is False
        assert ocr.auto_ocr_backend("ja") == "hayai_ocr"

    def test_a_checked_file_of_the_wrong_size_is_refused(self, monkeypatch, tmp_path):
        # A download at a pinned revision keeps a file that is there, so this copy never mends itself.
        self._hayai_copy(monkeypatch, tmp_path)
        (tmp_path / "modeling_hayai.py").write_bytes(b"cut")
        assert ocr.hayai_code_refused() is True
        assert ocr.auto_ocr_backend("ja") == "manga_ocr"

    def test_a_file_that_cannot_be_read_for_now_is_not_remembered_as_refused(self, monkeypatch, tmp_path):
        self._hayai_copy(monkeypatch, tmp_path)
        real = ocr._code_matches
        monkeypatch.setattr(ocr, "_code_matches", lambda folder, fingerprints: None)
        assert ocr.hayai_code_refused() is False
        monkeypatch.setattr(ocr, "_code_matches", real)
        assert ocr.hayai_code_refused() is False and ocr._hayai_code_seen[1] is False
        assert ocr._hayai_code_seen[0] is not None, "the good copy is remembered once it can be read"

    def test_hayai_fingerprints_are_read_once_until_a_file_changes(self, monkeypatch, tmp_path):
        self._hayai_copy(monkeypatch, tmp_path)
        checked = []
        real = ocr._code_matches
        monkeypatch.setattr(ocr, "_code_matches", lambda *a: (checked.append(1), real(*a))[1])
        for _ in range(3):
            assert ocr.hayai_code_refused() is False
        assert checked == [1]
        target = tmp_path / "config.json"
        target.write_bytes(target.read_bytes().upper())
        os.utime(target, ns=(1, 1))
        assert ocr.hayai_code_refused() is True and checked == [1, 1]

    def test_auto_falls_back_to_manga_ocr_when_hayai_missing(self, monkeypatch):
        monkeypatch.setattr(ocr, "backend_problem",
                            lambda backend, *a, **k: object() if backend == "hayai_ocr" else None)
        assert ocr.auto_ocr_backend("ja") == "manga_ocr"

    def test_hayai_ocr_backend_is_dispatched(self, monkeypatch):
        called = []
        monkeypatch.setattr(ocr, "extract_text_hayai_ocr", lambda p: (called.append(p), f"text of {p}")[1])
        result = ocr.extract_text_from_images(["a.png"], backend="hayai_ocr")
        assert called == ["a.png"]
        assert result == "text of a.png"

    def test_hayai_ocr_is_in_backend_options(self):
        assert "hayai_ocr" in ocr.OCR_BACKEND_OPTIONS

    def test_hayai_ocr_on_disk_false_when_not_installed(self, monkeypatch):
        monkeypatch.setattr(ocr, "backend_problem", lambda b, *a, **k: object())
        assert ocr.hayai_ocr_on_disk() is False

    def test_hayai_ocr_on_disk_true_when_snapshot_exists(self, monkeypatch):
        monkeypatch.setattr(ocr, "backend_problem", lambda b, *a, **k: None)
        from lib import model_offline
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: "/fake/path" if revision else None)
        monkeypatch.setattr(ocr.os.path, "getsize", lambda p: ocr.HAYAI_OCR_FILES[os.path.basename(p)])
        assert ocr.hayai_ocr_on_disk() is True

    def test_a_cut_off_hayai_download_is_fetched_again_not_trusted(self, monkeypatch, tmp_path):
        import sys
        import types
        from lib import model_offline
        huggingface_hub = types.SimpleNamespace(snapshot_download=lambda repo, **kw: "/fetched")
        monkeypatch.setitem(sys.modules, "huggingface_hub", huggingface_hub)
        for name, size in ocr.HAYAI_OCR_FILES.items():
            (tmp_path / name).write_bytes(b"x" * (10 if name == "model.safetensors" else size))
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: str(tmp_path))
        monkeypatch.setattr(model_offline, "active", lambda: False)
        assert ocr.hayai_ocr_on_disk() is False
        assert ocr._pinned_snapshot(ocr.HAYAI_OCR_REPO, ocr.HAYAI_OCR_FILES) == "/fetched"
        monkeypatch.setattr(model_offline, "active", lambda: True)
        with pytest.raises(RuntimeError):
            ocr._pinned_snapshot(ocr.HAYAI_OCR_REPO, ocr.HAYAI_OCR_FILES)

    def test_an_unreachable_hub_is_not_waited_on_again_for_a_few_minutes(self, monkeypatch):
        import sys
        import types
        from lib import model_offline

        class ConnectTimeout(Exception):
            pass
        calls = []

        def download(repo, **kw):
            calls.append(repo)
            raise ConnectTimeout("hub")
        monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=download))
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: None)
        monkeypatch.setattr(model_offline, "active", lambda: False)
        monkeypatch.setattr(ocr, "_hub_down_until", {})
        clock = [1000.0]
        monkeypatch.setattr(ocr.time, "monotonic", lambda: clock[0])
        with pytest.raises(ConnectTimeout):
            ocr._pinned_snapshot(ocr.HAYAI_OCR_REPO, ocr.HAYAI_OCR_FILES)
        with pytest.raises(RuntimeError, match="can't be reached"):
            ocr._pinned_snapshot(ocr.HAYAI_OCR_REPO, ocr.HAYAI_OCR_FILES)
        assert len(calls) == 1
        clock[0] += ocr._HUB_RETRY_SECONDS + 1
        with pytest.raises(ConnectTimeout):
            ocr._pinned_snapshot(ocr.HAYAI_OCR_REPO, ocr.HAYAI_OCR_FILES)
        assert len(calls) == 2

    def test_a_failure_that_is_not_the_hub_being_down_is_not_remembered(self, monkeypatch):
        import sys
        import types
        from lib import model_offline
        calls = []

        def download(repo, **kw):
            calls.append(repo)
            raise OSError("disk full")
        monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=download))
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: None)
        monkeypatch.setattr(model_offline, "active", lambda: False)
        monkeypatch.setattr(ocr, "_hub_down_until", {})
        for _ in range(2):
            with pytest.raises(OSError):
                ocr._pinned_snapshot(ocr.HAYAI_OCR_REPO, ocr.HAYAI_OCR_FILES)
        assert len(calls) == 2

    @staticmethod
    def _hayai_folder(monkeypatch, tmp_path):
        """A Hayai snapshot folder whose code files match the fingerprints the app checks."""
        import hashlib
        import sys
        import types
        from lib import model_offline
        asked, built = [], []
        code = {}
        for name in ocr.HAYAI_OCR_CODE:
            body = f"# stand-in {name}\n".encode()
            (tmp_path / name).write_bytes(body)
            code[name] = hashlib.sha256(body).hexdigest()
        monkeypatch.setattr(ocr, "HAYAI_OCR_CODE", code)
        monkeypatch.setattr(model_offline, "hf_snapshot",
                            lambda repo, revision=None: (asked.append((repo, revision)), str(tmp_path))[1])
        monkeypatch.setattr(ocr.os.path, "getsize", lambda p: ocr.HAYAI_OCR_FILES[os.path.basename(p)])
        monkeypatch.setitem(sys.modules, "hayai_ocr", types.SimpleNamespace(
            HayaiOcr=lambda path: (built.append(path), ("loaded", path))[1]))
        return asked, built

    def test_hayai_ocr_is_loaded_from_its_pinned_folder(self, monkeypatch, tmp_path):
        import model_pins
        asked, _ = self._hayai_folder(monkeypatch, tmp_path)
        ocr.__dict__.pop("_hayai_ocr_instance", None)
        try:
            assert ocr._hayai_ocr_loaded() == ("loaded", str(tmp_path))
        finally:
            ocr.__dict__.pop("_hayai_ocr_instance", None)
        assert asked == [(ocr.HAYAI_OCR_REPO, model_pins.revision(ocr.HAYAI_OCR_REPO))]

    @pytest.mark.parametrize("fails", [False, True])
    @pytest.mark.parametrize("before", [(False, "highest"), (True, "high")])
    def test_loading_hayai_ocr_leaves_torchs_process_wide_switches_as_they_were(self, monkeypatch, tmp_path,
                                                                                before, fails):
        import types
        self._hayai_folder(monkeypatch, tmp_path)
        now = {"precision": before[1]}
        cudnn = types.SimpleNamespace(benchmark=before[0])
        monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(
            backends=types.SimpleNamespace(cudnn=cudnn), get_float32_matmul_precision=lambda: now["precision"],
            set_float32_matmul_precision=lambda value: now.update(precision=value)))

        def load(path):
            cudnn.benchmark = True
            now["precision"] = "medium"
            if fails:
                raise RuntimeError("no room on the card")
            return "loaded"
        monkeypatch.setitem(sys.modules, "hayai_ocr", types.SimpleNamespace(HayaiOcr=load))
        ocr.__dict__.pop("_hayai_ocr_instance", None)
        try:
            with pytest.raises(RuntimeError) if fails else contextlib.nullcontext():
                ocr._hayai_ocr_loaded()
        finally:
            ocr.__dict__.pop("_hayai_ocr_instance", None)
        assert (cudnn.benchmark, now["precision"]) == before

    # Everything transformers reads to choose and import Hayai's code (its .py files and the JSON whose
    # auto_map names them), checked by hand against the files at the pinned revision.
    HAYAI_CHECKED = ("config.json", "configuration_hayai.py", "modeling_hayai.py", "preprocessor_config.json",
                     "processing_hayai.py", "processor_config.json", "tokenizer_config.json")

    def test_hayai_ocr_fingerprints_every_file_that_chooses_its_code(self):
        assert set(ocr.HAYAI_OCR_CODE) == set(self.HAYAI_CHECKED)
        # Listed by size too, so a copy missing one is downloaded again rather than refused forever.
        assert set(self.HAYAI_CHECKED) <= set(ocr.HAYAI_OCR_FILES)

    @pytest.mark.parametrize("name", HAYAI_CHECKED)
    @pytest.mark.parametrize("change", ["edited", "missing"])
    def test_hayai_ocr_refuses_code_that_is_not_the_checked_copy(self, monkeypatch, tmp_path, change, name):
        from lib.errors import DependencyUnavailableError
        _, built = self._hayai_folder(monkeypatch, tmp_path)
        target = tmp_path / name
        if change == "edited":
            target.write_bytes(target.read_bytes() + b"# changed\n")
        else:
            target.unlink()
        ocr.__dict__.pop("_hayai_ocr_instance", None)
        try:
            with pytest.raises(DependencyUnavailableError, match="not the copy") as caught:
                ocr._hayai_ocr_loaded()
            assert "_hayai_ocr_instance" not in ocr.__dict__
        finally:
            ocr.__dict__.pop("_hayai_ocr_instance", None)
        assert built == [] and str(tmp_path) not in str(caught.value)

    def test_manga_ocr_ar_is_opt_in_and_never_chosen_by_auto(self, monkeypatch):
        assert "manga_ocr_ar" in ocr.OCR_BACKEND_OPTIONS
        monkeypatch.setattr(ocr, "backend_problem", lambda b, *a, **k: None)
        assert ocr.auto_ocr_backend("ja") == "hayai_ocr"

    def test_manga_ocr_ar_backend_is_dispatched(self, monkeypatch):
        monkeypatch.setattr(ocr, "extract_text_manga_ocr_ar", lambda p: f"text of {p}")
        assert ocr.extract_text_from_images(["a.png"], backend="manga_ocr_ar") == "text of a.png"

    def test_manga_ocr_ar_needs_torch_and_safetensors(self, monkeypatch):
        import importlib.metadata as metadata

        def version(name):
            if name == "safetensors":
                raise metadata.PackageNotFoundError(name)
            return "1.0"
        monkeypatch.setattr(metadata, "version", version)
        problem = ocr.backend_problem("manga_ocr_ar")
        assert problem.package == "safetensors"

    def test_manga_ocr_ar_runs_the_infer_file_of_its_pinned_folder(self, monkeypatch, tmp_path):
        import sys
        import types
        import model_pins
        from lib import model_offline
        import hashlib
        loader = (b"class MangaOCR:\n"
                  b"    def __init__(self, path, fast=True):\n"
                  b"        self.path, self.fast = str(path), fast\n"
                  b"    def __call__(self, image, batch_size=64):\n"
                  b"        return [' text of ' + str(image) + ' ']\n")
        (tmp_path / "infer.py").write_bytes(loader)
        monkeypatch.setattr(ocr, "MANGA_OCR_AR_CODE", {"infer.py": hashlib.sha256(loader).hexdigest()})
        asked = []
        monkeypatch.setattr(model_offline, "hf_snapshot",
                            lambda repo, revision=None: (asked.append((repo, revision)), str(tmp_path))[1])
        monkeypatch.setattr(ocr, "_snapshot_complete", lambda folder, required: True)
        monkeypatch.setattr(ocr, "backend_problem", lambda b, *a, **k: None)
        monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(
            cuda=types.SimpleNamespace(is_available=lambda: False)))
        ocr.__dict__.pop("_manga_ocr_ar_instance", None)
        try:
            assert ocr.extract_text_manga_ocr_ar("crop.png") == "text of crop.png"
            assert ocr.__dict__["_manga_ocr_ar_instance"].fast is False
        finally:
            ocr.__dict__.pop("_manga_ocr_ar_instance", None)
        assert asked == [(ocr.MANGA_OCR_AR_REPO, model_pins.revision(ocr.MANGA_OCR_AR_REPO))]

    def test_manga_ocr_ar_refuses_a_loader_that_is_not_the_checked_copy(self, monkeypatch, tmp_path):
        import sys
        import types
        from lib import model_offline
        from lib.errors import DependencyUnavailableError
        ran = tmp_path / "ran"
        (tmp_path / "infer.py").write_text(f"open({str(ran)!r}, 'w').close()\nclass MangaOCR: pass\n")
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: str(tmp_path))
        monkeypatch.setattr(ocr, "_snapshot_complete", lambda folder, required: True)
        monkeypatch.setattr(ocr, "backend_problem", lambda b, *a, **k: None)
        monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(
            cuda=types.SimpleNamespace(is_available=lambda: False)))
        ocr.__dict__.pop("_manga_ocr_ar_instance", None)
        try:
            with pytest.raises(DependencyUnavailableError, match="not the copy"):
                ocr.extract_text_manga_ocr_ar("crop.png")
            assert "_manga_ocr_ar_instance" not in ocr.__dict__
        finally:
            ocr.__dict__.pop("_manga_ocr_ar_instance", None)
        assert not ran.exists()

    def test_manga_ocr_ar_on_disk_needs_every_file_at_its_size(self, monkeypatch, tmp_path):
        from lib import model_offline
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: str(tmp_path))
        for name, size in ocr.MANGA_OCR_AR_FILES.items():
            (tmp_path / name).write_bytes(b"x" * (10 if name == "model.safetensors" else size))
        assert ocr.manga_ocr_ar_on_disk() is False
        (tmp_path / "model.safetensors").write_bytes(b"x" * ocr.MANGA_OCR_AR_FILES["model.safetensors"])
        assert ocr.manga_ocr_ar_on_disk() is True

    def test_paddle_vl_18_is_opt_in_and_dispatched(self, monkeypatch):
        assert "paddle_vl_18" in ocr.OCR_BACKEND_OPTIONS
        monkeypatch.setattr(ocr, "backend_problem", lambda b, *a, **k: None)
        monkeypatch.setattr(ocr, "hayai_ocr_on_disk", lambda: True)
        assert ocr.auto_ocr_backend("ko") == ocr.KO_HAYAI_BACKEND   # never the opt-in reader
        monkeypatch.setattr(ocr, "extract_text_paddle_vl_18", lambda p: f"text of {p}")
        assert ocr.extract_text_from_images(["a.png"], backend="paddle_vl_18") == "text of a.png"

    def test_paddle_vl_18_reads_the_pinned_v1_1_folder_and_drops_ruby(self, monkeypatch, tmp_path):
        import sys
        import types
        import model_pins
        from PIL import Image
        from lib import model_offline
        loaded = []

        class FakeProcessor:
            @staticmethod
            def from_pretrained(folder, **kw):
                loaded.append(("processor", folder, kw["trust_remote_code"]))
                return FakeProcessor()

            def apply_chat_template(self, messages, **kw):
                prompt = messages[0]["content"][1]["text"]
                assert prompt == "OCR:"
                prompt_ids = types.SimpleNamespace(shape=(1, 0))
                return types.SimpleNamespace(to=lambda *a, **k: {"input_ids": prompt_ids})

            def batch_decode(self, generated, skip_special_tokens):
                return ["本当<rt>ほんとう</rt>に\n大丈夫<rt>だいじょうぶ</rt>? "]

        class FakeModel:
            device, dtype = "cpu", None

            @staticmethod
            def from_pretrained(folder, **kw):
                loaded.append(("model", folder, kw["trust_remote_code"]))
                return FakeModel()

            def eval(self):
                return self

            def generate(self, **inputs):
                return type("Ids", (), {"__getitem__": lambda self, key: "generated"})()

        asked = []
        monkeypatch.setattr(model_offline, "hf_snapshot",
                            lambda repo, revision=None: (asked.append((repo, revision)), str(tmp_path))[1])
        monkeypatch.setattr(ocr, "_snapshot_complete", lambda folder, required: True)
        monkeypatch.setattr(ocr, "paddle_vl_manga_problem", lambda: None)
        monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(
            float32="f32", cuda=types.SimpleNamespace(is_available=lambda: False)))
        monkeypatch.setitem(sys.modules, "transformers", types.SimpleNamespace(
            AutoProcessor=FakeProcessor, AutoModelForImageTextToText=FakeModel))
        crop = tmp_path / "crop.png"
        Image.new("RGB", (8, 8)).save(crop)
        for name in ("_paddle_vl_18_model", "_paddle_vl_18_processor"):
            ocr.__dict__.pop(name, None)
        try:
            assert ocr.extract_text_paddle_vl_18(str(crop)) == "本当に\n大丈夫?"
        finally:
            for name in ("_paddle_vl_18_model", "_paddle_vl_18_processor"):
                ocr.__dict__.pop(name, None)
        folder = str(tmp_path / ocr.PADDLE_VL_18_SUBFOLDER)
        assert loaded == [("processor", folder, False), ("model", folder, False)]
        assert asked == [(ocr.PADDLE_VL_18_REPO, model_pins.revision(ocr.PADDLE_VL_18_REPO))]

    def test_paddle_vl_18_on_disk_needs_every_pinned_file_at_its_size(self, monkeypatch, tmp_path):
        from lib import model_offline
        monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision=None: str(tmp_path))
        (tmp_path / ocr.PADDLE_VL_18_SUBFOLDER).mkdir()
        for name, size in ocr.PADDLE_VL_18_FILES.items():
            (tmp_path / name).write_bytes(b"x" * (10 if name.endswith(".safetensors") else size))
        assert ocr.paddle_vl_18_on_disk() is False
        (tmp_path / ocr.PADDLE_VL_18_SUBFOLDER / "model.safetensors").write_bytes(
            b"x" * ocr.PADDLE_VL_18_FILES[ocr.PADDLE_VL_18_SUBFOLDER + "/model.safetensors"])
        assert ocr.paddle_vl_18_on_disk() is True

    def test_release_models_clears_paddle_vl_18(self, monkeypatch):
        import gc
        monkeypatch.setattr(gc, "collect", lambda: None)
        ocr.__dict__["_paddle_vl_18_model"] = object()
        try:
            ocr.release_models(empty_cuda=False)
            assert "_paddle_vl_18_model" not in ocr.__dict__
        finally:
            ocr.__dict__.pop("_paddle_vl_18_model", None)

    def test_release_models_clears_manga_ocr_ar(self, monkeypatch):
        import gc
        monkeypatch.setattr(gc, "collect", lambda: None)
        ocr.__dict__["_manga_ocr_ar_instance"] = object()
        try:
            ocr.release_models(empty_cuda=False)
            assert "_manga_ocr_ar_instance" not in ocr.__dict__
        finally:
            ocr.__dict__.pop("_manga_ocr_ar_instance", None)

    def test_release_models_clears_hayai(self, monkeypatch):
        import gc
        monkeypatch.setattr(gc, "collect", lambda: None)
        ocr.__dict__["_hayai_ocr_instance"] = object()
        try:
            ocr.release_models(empty_cuda=False)
            assert "_hayai_ocr_instance" not in ocr.__dict__
        finally:
            ocr.__dict__.pop("_hayai_ocr_instance", None)

    def test_loaded_gpu_models_includes_hayai(self):
        sentinel = type("FakeHayai", (), {"model": type("M", (), {"device": "cpu"})()})()
        ocr.__dict__["_hayai_ocr_instance"] = sentinel
        try:
            models = ocr.loaded_gpu_models()
            names = [m[0] for m in models]
            assert "Hayai OCR" in names
        finally:
            ocr.__dict__.pop("_hayai_ocr_instance", None)

    def test_hardsub_default_is_auto_for_zh_ko_ja(self):
        assert (ocr.default_hardsub_backend("ko") == ocr.default_hardsub_backend("zh")
                == ocr.default_hardsub_backend("ja") == "auto")
        assert ocr.default_hardsub_backend("en") == "tesseract"

    def test_paddle_vl_manga_backend_is_dispatched(self, monkeypatch):
        called = []
        monkeypatch.setattr(ocr, "extract_text_paddle_vl_manga",
                             lambda p: called.append(p) or "x")
        result = ocr.extract_text_from_images(["/fake/page1.png"], backend="paddle_vl_manga",
                                                source_language="ja")
        assert called == ["/fake/page1.png"]
        assert result == "x"


class _FakeTensor:
    def __init__(self, rows):
        self.rows = rows
        self.shape = (len(rows), len(rows[0]))

    def __getitem__(self, key):
        _, cols = key
        return _FakeTensor([r[cols] for r in self.rows])


class _FakeInputs(dict):
    def to(self, device, dtype=None):
        self.moved_to = (device, dtype)
        return self


def _install_fake_transformers(monkeypatch, version="5.19.0", new_tokens=2,
                               reply="  今日はいい天気ですね \n"):
    import types
    calls = {}
    inputs = _FakeInputs(input_ids=_FakeTensor([[1, 2, 3]]))

    class FakeModel:
        device, dtype = "cpu", "float32"

        def to(self, device):
            return self

        def eval(self):
            calls["eval"] = True

        def generate(self, **kwargs):
            calls["generate"] = kwargs
            return _FakeTensor([[1, 2, 3, *range(40, 40 + new_tokens)]])

    class FakeProcessor:
        def apply_chat_template(self, messages, **kwargs):
            calls["messages"], calls["template_kwargs"] = messages, kwargs
            return inputs

        def batch_decode(self, ids, skip_special_tokens):
            calls["decoded"] = ids.rows
            return [reply]

    def load_processor(repo, **kwargs):
        calls["processor"] = (repo, kwargs)
        return FakeProcessor()

    def load_model(repo, **kwargs):
        calls["model"] = (repo, kwargs)
        return FakeModel()

    fake_tf = types.SimpleNamespace(
        AutoProcessor=types.SimpleNamespace(from_pretrained=load_processor),
        AutoModelForImageTextToText=types.SimpleNamespace(from_pretrained=load_model))
    fake_torch = types.SimpleNamespace(
        cuda=types.SimpleNamespace(is_available=lambda: False),
        bfloat16="bf16", float32="float32")
    monkeypatch.setitem(sys.modules, "transformers", fake_tf)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr("importlib.metadata.version", lambda name: version)
    for name in ("_paddle_vl_manga_model", "_paddle_vl_manga_processor"):
        monkeypatch.delitem(vars(ocr), name, raising=False)
    return calls


class TestPaddleVlMangaNative:
    @pytest.fixture
    def page(self, tmp_path):
        Image = pytest.importorskip("PIL.Image")
        path = tmp_path / "bubble.png"
        Image.new("RGB", (8, 8), "white").save(path)
        return str(path)

    def test_loads_native_classes_without_remote_code(self, monkeypatch, page):
        calls = _install_fake_transformers(monkeypatch)
        ocr.extract_text_paddle_vl_manga(page)
        assert calls["processor"] == ("PaddlePaddle/PaddleOCR-VL", {
            "trust_remote_code": False, "revision": model_pins.REVISIONS["PaddlePaddle/PaddleOCR-VL"]})
        repo, kwargs = calls["model"]
        assert repo == "jzhang533/PaddleOCR-VL-For-Manga"
        assert kwargs["trust_remote_code"] is False
        assert calls["eval"]

    def test_builds_chat_template_input_and_decodes_only_new_tokens(self, monkeypatch, page):
        calls = _install_fake_transformers(monkeypatch)
        text = ocr.extract_text_paddle_vl_manga(page)
        content = calls["messages"][0]["content"]
        assert [part["type"] for part in content] == ["image", "text"]
        assert content[1]["text"] == "OCR:"
        assert calls["template_kwargs"]["add_generation_prompt"] is True
        assert calls["generate"]["max_new_tokens"] == 256
        assert calls["decoded"] == [[40, 41]]
        assert text == "今日はいい天気ですね"

    @pytest.mark.parametrize("native_bf16,dtype", [(False, "float16"), (True, "bf16")])
    def test_gpu_dtype_is_bfloat16_only_with_native_support(self, monkeypatch, page, native_bf16, dtype):
        import sys
        import types
        import vram
        calls = _install_fake_transformers(monkeypatch)
        torch = sys.modules["torch"]
        torch.float16 = "float16"
        torch.cuda = types.SimpleNamespace(
            is_available=lambda: True,
            is_bf16_supported=lambda including_emulation=True: native_bf16 or including_emulation)
        monkeypatch.setattr(vram, "check_fits", lambda name: None)
        ocr.extract_text_paddle_vl_manga(page)
        assert calls["model"][1]["dtype"] == dtype

    LOOP = "そうですね。" * 40

    def test_a_looping_read_that_used_every_token_is_collapsed(self, monkeypatch, page):
        _install_fake_transformers(monkeypatch, new_tokens=256, reply=self.LOOP)
        assert ocr.extract_text_paddle_vl_manga(page) == "そうですね。"

    def test_a_looping_read_of_long_lines_keeps_only_a_few(self, monkeypatch, page):
        line = "今日はいい天気ですからみんなで出かけましょう"
        _install_fake_transformers(monkeypatch, new_tokens=256, reply="\n".join([line] * 12))
        assert ocr.extract_text_paddle_vl_manga(page).splitlines() == [line] * ocr._QWEN3_VL_REPEAT_LIMIT

    def test_a_read_that_stopped_on_its_own_is_left_alone(self, monkeypatch, page):
        _install_fake_transformers(monkeypatch, reply="ド" * 11)
        assert ocr.extract_text_paddle_vl_manga(page) == "ド" * 11

    def test_model_is_cached_between_calls(self, monkeypatch, page):
        calls = _install_fake_transformers(monkeypatch)
        ocr.extract_text_paddle_vl_manga(page)
        calls.pop("model")
        ocr.extract_text_paddle_vl_manga(page)
        assert "model" not in calls

    def test_old_transformers_raises_plain_dependency_error(self, monkeypatch, page):
        from lib.errors import DependencyUnavailableError
        _install_fake_transformers(monkeypatch, version="4.57.1")
        with pytest.raises(DependencyUnavailableError, match="transformers 5 or newer") as exc:
            ocr.extract_text_paddle_vl_manga(page)
        assert str(exc.value) == ocr.paddle_vl_manga_problem()

    def test_native_model_is_registered_in_installed_transformers(self):
        transformers = pytest.importorskip("transformers")
        if int(transformers.__version__.split(".")[0]) < 5:
            pytest.skip("transformers 5 ships paddleocr_vl; this install is older")
        from transformers.models.auto.modeling_auto import MODEL_FOR_IMAGE_TEXT_TO_TEXT_MAPPING_NAMES
        assert "paddleocr_vl" in MODEL_FOR_IMAGE_TEXT_TO_TEXT_MAPPING_NAMES
        assert hasattr(transformers, "PaddleOCRVLProcessor")


class TestModelLock:
    """The cached OCR models are shared by Scanlate, the novel OCR job and the
    extension bridge, and only Scanlate and the bridge share pipeline_lock()."""

    @pytest.fixture
    def fake_manga_ocr(self, monkeypatch):
        import threading
        import time
        import types

        stats = {"constructed": 0, "active": 0, "max_active": 0}
        guard = threading.Lock()

        class FakeMangaOcr:
            def __init__(self):
                time.sleep(0.05)  # widens the check-then-construct window
                with guard:
                    stats["constructed"] += 1

            def __call__(self, path):
                with guard:
                    stats["active"] += 1
                    stats["max_active"] = max(stats["max_active"], stats["active"])
                time.sleep(0.02)
                with guard:
                    stats["active"] -= 1
                return f"text of {path}"

        monkeypatch.setitem(sys.modules, "manga_ocr", types.SimpleNamespace(MangaOcr=FakeMangaOcr))
        monkeypatch.setattr(ocr, "_manga_ocr_source", lambda: ())
        monkeypatch.delitem(ocr.__dict__, "_manga_ocr_instance", raising=False)
        yield stats
        ocr.__dict__.pop("_manga_ocr_instance", None)

    def _run_threads(self, targets):
        import threading
        errors = []

        def wrap(fn):
            def run():
                try:
                    fn()
                except Exception as exc:  # surfaced by the assert below
                    errors.append(exc)
            return run

        threads = [threading.Thread(target=wrap(t)) for t in targets]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert not any(t.is_alive() for t in threads), "an OCR thread deadlocked"
        assert errors == []

    def test_two_threads_build_one_model_and_never_overlap_inference(self, fake_manga_ocr):
        results = []

        def job():
            results.append(ocr.extract_text_from_images(["a.png", "b.png"], backend="manga_ocr"))

        self._run_threads([job, job])
        assert fake_manga_ocr["constructed"] == 1
        assert fake_manga_ocr["max_active"] == 1
        assert results == ["text of a.png\n\ntext of b.png"] * 2

    def test_pipeline_lock_holder_and_a_lockless_caller_both_finish(self, fake_manga_ocr):
        # Scanlate holds the page pipeline lock around OCR; the novel OCR job
        # doesn't. Taking the OCR lock inside the pipeline lock, and never the
        # other way round, means neither can wait on the other forever.
        from services import page_server

        def scanlate_page():
            with page_server.PIPELINE_LOCK:
                ocr.extract_text_from_images(["s.png"], backend="manga_ocr")

        def novel_chapter():
            ocr.extract_text_from_images(["n.png"], backend="manga_ocr")

        self._run_threads([scanlate_page, novel_chapter, scanlate_page, novel_chapter])
        assert fake_manga_ocr["constructed"] == 1
        assert fake_manga_ocr["max_active"] == 1

    def test_paddle_instances_are_built_once_across_threads(self, monkeypatch):
        import threading
        import time
        import types

        stats = {"constructed": 0, "active": 0, "max_active": 0}
        guard = threading.Lock()

        class FakePaddleOCR:
            def __init__(self, **kwargs):
                time.sleep(0.05)
                with guard:
                    stats["constructed"] += 1

            def predict(self, path):
                with guard:
                    stats["active"] += 1
                    stats["max_active"] = max(stats["max_active"], stats["active"])
                time.sleep(0.02)
                with guard:
                    stats["active"] -= 1
                return [{"rec_texts": ["你好"]}]

        monkeypatch.setitem(sys.modules, "paddleocr", types.SimpleNamespace(PaddleOCR=FakePaddleOCR))
        monkeypatch.delitem(ocr.__dict__, "_paddle_instances", raising=False)
        try:
            def job():
                ocr.extract_text_from_images(["p.png"], backend="paddle", source_language="zh")
            self._run_threads([job, job, job])
        finally:
            ocr.__dict__.pop("_paddle_instances", None)
        assert stats["constructed"] == 1
        assert stats["max_active"] == 1


class TestVerticalTesseract:
    """Scanlate passes vertical=True for a region whose lettering runs in
    columns; Tesseract then needs its "_vert" pack and PSM 5."""

    def _capture(self, monkeypatch, installed):
        captured = {}

        def fake_tesseract(image_path, lang="chi_sim", tesseract_cmd=None, psm=6):
            captured.update(lang=lang, psm=psm)
            return "x"

        monkeypatch.setattr(ocr, "extract_text_tesseract", fake_tesseract)
        monkeypatch.setattr(ocr, "tesseract_languages", lambda cmd=None: frozenset(installed))
        return captured

    def test_columns_use_the_vertical_pack(self, monkeypatch):
        captured = self._capture(monkeypatch, {"jpn", "jpn_vert"})
        ocr.extract_text_from_images(["/fake/p.png"], source_language="ja", vertical=True)
        assert captured == {"lang": "jpn_vert", "psm": 5}

    def test_without_the_vertical_pack_columns_read_as_before(self, monkeypatch):
        captured = self._capture(monkeypatch, {"jpn"})
        ocr.extract_text_from_images(["/fake/p.png"], source_language="ja", vertical=True)
        assert captured == {"lang": "jpn", "psm": 6}

    def test_horizontal_text_never_asks_for_the_vertical_pack(self, monkeypatch):
        captured = self._capture(monkeypatch, {"chi_tra", "chi_tra_vert"})
        ocr.extract_text_from_images(["/fake/p.png"], source_language="zh",
                                     chinese_script="traditional")
        assert captured == {"lang": "chi_tra", "psm": 6}

    def test_traditional_chinese_columns_use_their_own_pack(self, monkeypatch):
        captured = self._capture(monkeypatch, {"chi_tra", "chi_tra_vert"})
        ocr.extract_text_from_images(["/fake/p.png"], source_language="zh",
                                     chinese_script="traditional", vertical=True)
        assert captured == {"lang": "chi_tra_vert", "psm": 5}

    def test_a_binary_that_cannot_list_its_packs_reads_horizontally(self, monkeypatch):
        pytesseract = pytest.importorskip("pytesseract")
        monkeypatch.setattr(ocr, "_tesseract_language_cache", {})
        monkeypatch.setattr(pytesseract, "get_languages",
                            lambda config="": (_ for _ in ()).throw(OSError("no binary")))
        assert ocr.tesseract_languages("/missing/tesseract") == frozenset()

    def test_packs_installed_after_a_failed_ask_are_found(self, monkeypatch):
        pytesseract = pytest.importorskip("pytesseract")
        monkeypatch.setattr(ocr, "_tesseract_language_cache", {})
        answers = iter([OSError("not yet"), ["jpn", "jpn_vert"]])

        def get_languages(config=""):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(pytesseract, "get_languages", get_languages)
        assert ocr.tesseract_languages("/t") == frozenset()
        assert ocr.tesseract_languages("/t") == {"jpn", "jpn_vert"}


class TestQwen3Vl:
    def test_a_repeating_line_is_cut_after_three(self):
        text = "\n".join(["きゃくさま"] * 10 + ["お客様が"])
        assert ocr.trim_repeated_lines(text) == "\n".join(["きゃくさま"] * 3 + ["お客様が"])

    def test_distinct_lines_are_untouched(self):
        assert ocr.trim_repeated_lines("一\n二\n三\n四") == "一\n二\n三\n四"

    @pytest.mark.parametrize("answer", ["There is no text visible in the image.", "<no text>", "No text."])
    def test_a_no_text_answer_is_not_a_caption(self, answer):
        assert ocr._QWEN3_VL_NO_TEXT.match(answer)

    def test_a_caption_that_mentions_text_is_kept(self):
        assert not ocr._QWEN3_VL_NO_TEXT.match("There is a text message for you")

    def test_unknown_backend_is_a_problem(self):
        assert "Unknown" in ocr.qwen3_vl_problem("qwen3_vl_99b")

    def test_no_cuda_is_a_problem_not_a_slow_run(self, monkeypatch):
        torch = pytest.importorskip("torch")
        monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
        assert "CUDA" in ocr.qwen3_vl_problem("qwen3_vl_4b")

    def test_extract_refuses_with_the_problem_text(self, monkeypatch):
        from lib.errors import DependencyUnavailableError
        monkeypatch.setattr(ocr, "qwen3_vl_problem", lambda backend: "nope")
        with pytest.raises(DependencyUnavailableError, match="nope"):
            ocr.extract_text_qwen3_vl("x.png", "qwen3_vl_4b")

    def test_both_sizes_are_pinned_and_sized(self):
        import model_pins
        import vram
        for repo in ocr.QWEN3_VL_REPOS.values():
            assert len(model_pins.revision(repo)) == 40
            assert vram.MODEL_VRAM_MB[repo] > 0

    def test_hardsub_options_offer_both_sizes_and_pages_do_not(self):
        assert {"qwen3_vl_4b", "qwen3_vl_8b"} <= set(ocr.HARDSUB_OCR_BACKEND_OPTIONS)
        assert not {"qwen3_vl_4b", "qwen3_vl_8b"} & set(ocr.OCR_BACKEND_OPTIONS)

    def test_no_stop_probe_means_no_stopping_criteria(self):
        assert ocr._stop_when(None) is None
