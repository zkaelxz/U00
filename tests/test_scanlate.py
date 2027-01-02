"""
tests/test_scanlate.py -- tests for scanlate.py using real synthetic
manga-page-like images built with OpenCV, not mocks. This exercises
the actual image processing (detection, inpainting, rendering).
"""

import sys
import os
import tempfile
import shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
import numpy as np
cv2 = pytest.importorskip("cv2")  # requirements-media.txt, not core -- skip cleanly without it

import model_pins
from scanlate import scanlate
from scanlate import scanlate_fonts
from scanlate import scanlate_ink
from scanlate import scanlate_render
from scanlate import scanlate_text_layout
from scanlate import scanlate_detect
from scanlate import scanlate_box_merge
from scanlate import scanlate_panels
from scanlate import scanlate_inpaint
from scanlate import scanlate_lama
@pytest.fixture
def temp_dir():
    d = tempfile.mkdtemp(prefix="baihe_scanlate_test_")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def synthetic_page(temp_dir):
    """A synthetic 'manga page': dark background, one white speech
    bubble with scribble marks simulating text -- entirely generated
    shapes, no copyrighted content of any kind."""
    img = np.full((400, 600, 3), 50, dtype=np.uint8)
    cv2.rectangle(img, (100, 80), (400, 220), (255, 255, 255), -1)
    cv2.rectangle(img, (100, 80), (400, 220), (0, 0, 0), 3)
    for i in range(6):
        y = 110 + i * 15
        cv2.line(img, (130, y), (350, y), (10, 10, 10), 4)
    path = os.path.join(temp_dir, "page.png")
    cv2.imwrite(path, img)
    return path


class TestDetectBubblesCv:
    def test_detects_the_synthetic_bubble(self, synthetic_page):
        boxes = scanlate_detect.detect_bubbles_cv(synthetic_page)
        assert len(boxes) >= 1

    def test_detected_box_roughly_matches_drawn_bubble(self, synthetic_page):
        boxes = scanlate_detect.detect_bubbles_cv(synthetic_page)
        box = boxes[0]
        # bubble was drawn at (100,80)-(400,220): 300 wide, 140 tall
        assert 250 < box["w"] < 320
        assert 100 < box["h"] < 160

    def test_blank_image_finds_nothing(self, temp_dir):
        blank = np.full((200, 200, 3), 128, dtype=np.uint8)
        path = os.path.join(temp_dir, "blank.png")
        cv2.imwrite(path, blank)
        boxes = scanlate_detect.detect_bubbles_cv(path)
        assert boxes == []

    def test_missing_file_raises_clear_error(self):
        with pytest.raises(ValueError):
            scanlate_detect.detect_bubbles_cv("/nonexistent/path/does_not_exist.png")


class TestInsetBoxForOcr:
    """Regression coverage for a real bug found via direct testing: OCRing
    a detected bubble box exactly as drawn -- border included -- can make
    Tesseract return nothing at all (confirmed directly: an ellipse-shaped
    bubble's outline read as an enclosing shape it couldn't segment past,
    going from a correct '你好世界' with a few pixels trimmed off each
    side to an empty string with none trimmed at all)."""

    def test_shrinks_a_typical_box_on_all_sides(self):
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        inset = scanlate_detect.inset_box_for_ocr(box)
        assert inset["x"] > box["x"]
        assert inset["y"] > box["y"]
        assert inset["x"] + inset["w"] < box["x"] + box["w"]
        assert inset["y"] + inset["h"] < box["y"] + box["h"]

    def test_never_collapses_a_small_box_to_zero_or_negative_size(self):
        box = {"x": 10, "y": 10, "w": 6, "h": 6}
        inset = scanlate_detect.inset_box_for_ocr(box)
        assert inset["w"] > 0
        assert inset["h"] > 0

    def test_inset_is_capped_so_a_huge_box_still_loses_only_a_border(self):
        box = {"x": 0, "y": 0, "w": 2000, "h": 2000}
        inset = scanlate_detect.inset_box_for_ocr(box)
        # Losing a fixed max, not a fraction, of a very large box.
        assert box["w"] - inset["w"] <= 30
        assert box["h"] - inset["h"] <= 30


class TestInpaintRegion:
    def test_inpaint_produces_valid_image(self, synthetic_page, temp_dir):
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        out_path = os.path.join(temp_dir, "cleaned.png")
        result_path = scanlate_inpaint.inpaint_region(synthetic_page, box, out_path=out_path)
        assert os.path.exists(result_path)
        result_img = cv2.imread(result_path)
        assert result_img is not None
        assert result_img.shape == (400, 600, 3)

    def test_inpaint_without_out_path_returns_array(self, synthetic_page):
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        result = scanlate_inpaint.inpaint_region(synthetic_page, box, out_path=None)
        assert isinstance(result, np.ndarray)


class TestInpaintDarkBalloon:
    def _dark_page(self, temp_dir):
        img = np.full((300, 400, 3), (40, 90, 160), np.uint8)
        img[60:240, 80:320] = (15, 10, 10)
        cv2.putText(img, "HELLO", (110, 160), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 4)
        path = os.path.join(temp_dir, "dark.png")
        cv2.imwrite(path, img)
        return path, img

    def test_light_text_on_dark_balloon_keeps_the_balloon_dark(self, temp_dir):
        path, original = self._dark_page(temp_dir)
        box = {"x": 80, "y": 60, "w": 240, "h": 180}
        out = scanlate_inpaint.inpaint_region(path, box, backend="cv")
        inside = out[70:230, 90:310]
        assert inside.mean() < 60
        assert not (inside > 150).any()

    def test_text_fill_is_white_on_dark_and_black_on_light(self):
        from PIL import Image
        dark = Image.new("RGB", (50, 50), (10, 10, 10))
        light = Image.new("RGB", (50, 50), (240, 240, 240))
        box = {"x": 0, "y": 0, "w": 50, "h": 50}
        assert scanlate_ink._text_fill(dark, box) == (255, 255, 255)
        assert scanlate_ink._text_fill(light, box) == (0, 0, 0)


class TestRenderTextInBox:
    def test_render_produces_correctly_sized_image(self, synthetic_page):
        from PIL import Image
        img = Image.open(synthetic_page).convert("RGB")
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        result = scanlate_text_layout.render_text_in_box(img, box, "A reasonably short test line.")
        assert result.size == (600, 400)  # unchanged canvas size

    def test_render_handles_empty_text_without_crashing(self, synthetic_page):
        from PIL import Image
        img = Image.open(synthetic_page).convert("RGB")
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        # should not raise even with nothing to draw
        scanlate_text_layout.render_text_in_box(img, box, "")

    def test_render_shrinks_font_for_long_text_in_small_box(self, synthetic_page):
        from PIL import Image
        img = Image.open(synthetic_page).convert("RGB")
        small_box = {"x": 100, "y": 80, "w": 80, "h": 30}
        long_text = "This is a much longer sentence than the tiny box can comfortably fit."
        # should not raise -- font auto-shrink should handle it gracefully
        scanlate_text_layout.render_text_in_box(img, small_box, long_text, font_size=24)

    def test_custom_font_is_actually_used_for_rendering(self, synthetic_page):
        from PIL import Image
        img = Image.open(synthetic_page).convert("RGB")
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        real_font = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        if not os.path.exists(real_font):
            pytest.skip("DejaVu fonts not present on this system")
        # Doesn't raise, and the custom font (not a system fallback) is
        # what actually gets resolved for this render.
        scanlate_text_layout.render_text_in_box(img, box, "Hi", font_category="handwritten",
                                     custom_fonts={"handwritten": real_font})
        assert scanlate_fonts._find_font(category="handwritten",
                                    custom_fonts={"handwritten": real_font}) == real_font


class TestFindFont:
    def test_the_comic_face_in_the_data_folder_is_the_default_for_regular_and_bold(self, tmp_path, monkeypatch):
        for name in ("AnimeAce-Regular.ttf", "AnimeAce-Bold.ttf"):
            (tmp_path / name).write_bytes(b"x")
        monkeypatch.setattr(scanlate_fonts, "user_fonts_dir", lambda: str(tmp_path))
        assert scanlate_fonts._find_font(category="regular") == str(tmp_path / "AnimeAce-Regular.ttf")
        assert scanlate_fonts._find_font(category="bold") == str(tmp_path / "AnimeAce-Bold.ttf")

    def test_a_copy_without_the_comic_faces_falls_back_to_a_system_face(self, tmp_path, monkeypatch):
        monkeypatch.setattr(scanlate_fonts, "user_fonts_dir", lambda: str(tmp_path))
        found = scanlate_fonts._find_font(category="bold")
        assert found is None or "AnimeAce" not in found
        assert scanlate_fonts.TypesetStyle(font="wild_words").font_file() is None

    def test_faces_an_older_version_left_in_its_app_folder_are_adopted_into_the_data_folder(self, tmp_path, monkeypatch):
        import portable
        app = tmp_path / "install" / "app"
        old = tmp_path / "install" / "app-0.3.6" / "assets" / "fonts"
        old.mkdir(parents=True)
        app.mkdir()
        (old / "CCWildWords-Regular.ttf").write_bytes(b"wild")
        monkeypatch.setattr(portable, "APP_DIR", str(app))
        data = tmp_path / "data" / "fonts"
        missing = scanlate_fonts._adopt_older_fonts(str(data))
        assert (data / "CCWildWords-Regular.ttf").read_bytes() == b"wild"
        assert "CCWildWords-Regular.ttf" not in missing and "AnimeAce-Bold.ttf" in missing
        (old / "CCWildWords-Regular.ttf").write_bytes(b"newer")
        scanlate_fonts._adopt_older_fonts(str(data))
        assert (data / "CCWildWords-Regular.ttf").read_bytes() == b"wild"

    def test_startup_keeps_a_face_already_in_the_data_folder_and_says_when_none_is_found(self, tmp_path, monkeypatch, caplog):
        import logging
        import portable
        monkeypatch.setenv(portable.DATA_DIR_ENV, str(tmp_path / "data"))
        monkeypatch.setattr(portable, "APP_DIR", str(tmp_path / "install" / "app"))
        fonts = tmp_path / "data" / "fonts"
        fonts.mkdir(parents=True)
        (fonts / "CCWildWords-Regular.ttf").write_bytes(b"mine")
        with caplog.at_level(logging.INFO, logger="scanlate.scanlate_fonts"):
            scanlate_fonts.adopt_older_fonts_at_startup()
        assert (fonts / "CCWildWords-Regular.ttf").read_bytes() == b"mine"
        assert "AnimeAce-Regular.ttf" in caplog.text and "CCWildWords-Regular.ttf" not in caplog.text

    def test_the_chosen_wild_words_face_is_read_from_the_data_folder(self, tmp_path, monkeypatch):
        (tmp_path / "CCWildWords-Regular.ttf").write_bytes(b"x")
        monkeypatch.setattr(scanlate_fonts, "user_fonts_dir", lambda: str(tmp_path))
        assert scanlate_fonts.TypesetStyle(font="wild_words").font_file() == str(tmp_path / "CCWildWords-Regular.ttf")

    def test_a_bundled_font_covers_the_punctuation_the_typesetter_draws(self):
        from PIL import ImageFont
        font = ImageFont.truetype(scanlate_fonts._find_font(category="regular"), 20)
        for ch in "…—’“”é!?":
            assert font.getmask(ch).getbbox() is not None, ch

    def test_explicit_font_path_always_wins(self, tmp_path):
        real_font = tmp_path / "custom.ttf"
        real_font.write_bytes(b"fake ttf bytes")
        result = scanlate_fonts._find_font(str(real_font), category="handwritten",
                                      custom_fonts={"handwritten": "/nonexistent/other.ttf"})
        assert result == str(real_font)

    def test_a_nonexistent_explicit_path_falls_through_to_the_rest(self, tmp_path):
        custom = tmp_path / "custom_bold.ttf"
        custom.write_bytes(b"fake")
        result = scanlate_fonts._find_font("/nonexistent/explicit.ttf", category="bold",
                                      custom_fonts={"bold": str(custom)})
        assert result == str(custom)

    def test_custom_font_for_the_category_is_used_before_system_fallbacks(self, tmp_path):
        custom = tmp_path / "my_handwriting.ttf"
        custom.write_bytes(b"fake")
        result = scanlate_fonts._find_font(category="handwritten", custom_fonts={"handwritten": str(custom)})
        assert result == str(custom)

    def test_custom_font_for_a_different_category_is_ignored(self, tmp_path):
        custom = tmp_path / "my_bold.ttf"
        custom.write_bytes(b"fake")
        # A handwritten custom font must not leak into a "bold" lookup.
        result = scanlate_fonts._find_font(category="bold", custom_fonts={"handwritten": str(custom)})
        assert result != str(custom)

    def test_unknown_category_falls_back_to_regular_system_fonts(self):
        # Doesn't crash on a category with no dedicated candidates list.
        result = scanlate_fonts._find_font(category="not_a_real_category")
        assert result is None or os.path.exists(result)

    def test_categories_constant_matches_sample_text_style_output(self):
        assert set(scanlate_fonts.FONT_CATEGORIES) == {"regular", "bold", "handwritten"}


class TestSampleTextStyle:
    def test_always_includes_suggested_style_even_on_early_return(self, tmp_path):
        # Regression test: the two early-return paths (unreadable image,
        # degenerate box) used to omit "suggested_style" entirely, so a
        # caller doing result["suggested_style"] could KeyError depending
        # on which path was hit -- .get() masked this rather than fixing it.
        missing_path = str(tmp_path / "does_not_exist.png")
        result = scanlate_fonts.sample_text_style(missing_path, {"x": 0, "y": 0, "w": 10, "h": 10})
        assert result["suggested_style"] == "regular"

    def test_degenerate_box_also_includes_suggested_style(self, synthetic_page):
        result = scanlate_fonts.sample_text_style(synthetic_page, {"x": 0, "y": 0, "w": 0, "h": 0})
        assert result["suggested_style"] == "regular"

    def test_a_dense_bold_looking_region_is_flagged_bold(self, temp_dir):
        img = np.full((100, 100), 255, dtype=np.uint8)
        # A large, uniformly dark filled block -- high, consistent ink
        # ratio, the signature this function reads as "bold".
        cv2.rectangle(img, (10, 10), (90, 90), 0, -1)
        path = os.path.join(temp_dir, "bold.png")
        cv2.imwrite(path, img)
        result = scanlate_fonts.sample_text_style(path, {"x": 0, "y": 0, "w": 100, "h": 100})
        assert result["suggested_style"] == "bold"

    def test_a_light_sparse_region_is_flagged_regular(self, temp_dir):
        img = np.full((100, 100), 255, dtype=np.uint8)
        cv2.rectangle(img, (45, 45), (55, 55), 0, -1)  # tiny mark, low ink ratio
        path = os.path.join(temp_dir, "regular.png")
        cv2.imwrite(path, img)
        result = scanlate_fonts.sample_text_style(path, {"x": 0, "y": 0, "w": 100, "h": 100})
        assert result["suggested_style"] == "regular"


class TestProcessPage:
    # process_page returns (out_path, skipped_blank) -- skipped_blank lists
    # bubbles that had no translated text and were left untouched rather
    # than erased-with-nothing-put-back. These tests went stale when that
    # signature changed (it used to return a bare path) and weren't
    # updated at the time -- caught only by actually running the full
    # suite, not by the fix's own standalone verification.
    def test_full_pipeline_produces_output_file(self, synthetic_page, temp_dir):
        bubbles = [{"x": 100, "y": 80, "w": 300, "h": 140, "translated_text": "Hello world",
                    "font_size": 16, "skip": False}]
        out_path = os.path.join(temp_dir, "final.png")
        result, skipped_blank = scanlate_render.process_page(synthetic_page, bubbles, out_path)
        assert os.path.exists(result)
        assert skipped_blank == []  # real translated text -- nothing should be reported blank

    def test_skipped_bubble_is_not_rendered(self, synthetic_page, temp_dir):
        bubbles = [{"x": 100, "y": 80, "w": 300, "h": 140, "translated_text": "Should not appear",
                    "font_size": 16, "skip": True}]
        out_path = os.path.join(temp_dir, "final_skip.png")
        # should complete without error even though the only bubble is skipped
        result, skipped_blank = scanlate_render.process_page(synthetic_page, bubbles, out_path)
        assert os.path.exists(result)
        assert skipped_blank == []  # explicitly skipped, not blank -- different category

    def test_empty_bubbles_list_still_produces_output(self, synthetic_page, temp_dir):
        out_path = os.path.join(temp_dir, "final_empty.png")
        result, skipped_blank = scanlate_render.process_page(synthetic_page, [], out_path)
        assert os.path.exists(result)
        assert skipped_blank == []

    def test_blank_translated_text_is_reported_and_left_untouched(self, synthetic_page, temp_dir):
        bubbles = [{"x": 100, "y": 80, "w": 300, "h": 140, "translated_text": "",
                    "font_size": 16, "skip": False}]
        out_path = os.path.join(temp_dir, "final_blank.png")
        result, skipped_blank = scanlate_render.process_page(synthetic_page, bubbles, out_path)
        assert os.path.exists(result)
        assert len(skipped_blank) == 1

    def test_cleans_up_temp_working_file(self, synthetic_page, temp_dir):
        bubbles = [{"x": 100, "y": 80, "w": 300, "h": 140, "translated_text": "Hi",
                    "font_size": 16, "skip": False}]
        out_path = os.path.join(temp_dir, "final.png")
        scanlate_render.process_page(synthetic_page, bubbles, out_path)
        assert not os.path.exists(out_path + ".tmp.png")  # working file cleaned up

    def test_per_bubble_font_category_and_custom_fonts_are_threaded_through(self, synthetic_page, temp_dir):
        bubbles = [{"x": 100, "y": 80, "w": 300, "h": 140, "translated_text": "Hello",
                    "font_size": 16, "skip": False, "font_category": "handwritten"}]
        out_path = os.path.join(temp_dir, "final_style.png")
        custom_fonts = {"handwritten": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"}
        # Must not raise even though "handwritten" has no reliable system
        # fallback of its own -- the custom font (or the regular fallback,
        # if no custom one were given) covers that.
        result, skipped_blank = scanlate_render.process_page(synthetic_page, bubbles, out_path,
                                                        custom_fonts=custom_fonts)
        assert os.path.exists(result)
        assert skipped_blank == []

    def test_missing_font_category_defaults_to_regular(self, synthetic_page, temp_dir):
        bubbles = [{"x": 100, "y": 80, "w": 300, "h": 140, "translated_text": "Hello",
                    "font_size": 16, "skip": False}]  # no font_category key at all
        out_path = os.path.join(temp_dir, "final_default.png")
        result, skipped_blank = scanlate_render.process_page(synthetic_page, bubbles, out_path)
        assert os.path.exists(result)


class TestRealisticPageDetection:
    """Regression cover for a real failure: the detector was only ever
    validated against a white-bubble-on-dark-background synthetic image.
    Actual manga pages are mostly white, so thresholding for 'bright'
    grabbed the whole page as one blob and discarded it -- zero bubbles
    found on every real page."""

    def _realistic_page(self, d):
        import numpy as np, cv2, os
        page = np.full((1200, 850, 3), 250, dtype=np.uint8)
        cv2.rectangle(page, (40, 40), (810, 560), (30, 30, 30), 3)
        cv2.rectangle(page, (40, 600), (810, 1160), (30, 30, 30), 3)
        cv2.rectangle(page, (60, 60), (790, 540), (170, 170, 170), -1)
        cv2.rectangle(page, (60, 620), (790, 1140), (150, 150, 150), -1)
        for cx, cy, rx, ry in [(250, 170, 150, 80), (560, 760, 170, 95)]:
            cv2.ellipse(page, (cx, cy), (rx, ry), 0, 0, 360, (255, 255, 255), -1)
            cv2.ellipse(page, (cx, cy), (rx, ry), 0, 0, 360, (20, 20, 20), 3)
        p = os.path.join(d, "real.png")
        cv2.imwrite(p, page)
        return p

    def test_finds_bubbles_on_a_white_background_page(self, temp_dir):
        boxes = scanlate_detect.detect_bubbles_cv(self._realistic_page(temp_dir))
        assert len(boxes) == 2, f"expected 2 bubbles, got {len(boxes)}"

    def test_page_background_is_not_returned_as_a_bubble(self, temp_dir):
        for b in scanlate_detect.detect_bubbles_cv(self._realistic_page(temp_dir)):
            assert b["x"] > 1 and b["y"] > 1        # never the page itself
            assert b["w"] < 850 and b["h"] < 1200

    def test_still_works_on_dark_background_pages(self, synthetic_page):
        assert len(scanlate_detect.detect_bubbles_cv(synthetic_page)) >= 1

    def test_blank_page_finds_nothing(self, temp_dir):
        import numpy as np, cv2, os
        p = os.path.join(temp_dir, "blank.png")
        cv2.imwrite(p, np.full((400, 400, 3), 250, dtype=np.uint8))
        assert scanlate_detect.detect_bubbles_cv(p) == []

    def test_debug_mode_returns_rejection_reasons(self, temp_dir):
        boxes, rejected = scanlate_detect.detect_bubbles_cv(
            self._realistic_page(temp_dir), debug=True)
        assert isinstance(boxes, list) and isinstance(rejected, list)
        for r in rejected:
            assert isinstance(r[4], str) and r[4]


class TestMlBackendFallback:
    def test_unavailable_model_raises_typed_error(self):
        assert issubclass(scanlate_detect.BubbleModelUnavailable, RuntimeError)

    def test_error_records_that_fallback_happened(self):
        exc = scanlate_detect.BubbleModelUnavailable("nope")
        assert exc.fell_back_to_cv is True

    def test_cv_backend_never_raises_model_error(self, synthetic_page):
        assert isinstance(scanlate_detect.detect_bubbles(synthetic_page, backend="cv"), list)

    def test_ml_backend_falls_back_cleanly_when_the_model_isnt_installed(self, synthetic_page):
        # No mocking here -- exercises the real code path with whatever's
        # actually installed. Where torch/transformers are genuinely
        # absent, this hits the real ImportError -> BubbleModelUnavailable
        # fallback rather than a simulated one; where they ARE installed,
        # this only confirms detect_bubbles_ml() doesn't hang trying a
        # real network download against a fake path -- it still must
        # raise (and fall back), just via a different exception branch.
        # Asked with `find_spec`, which answers "is it installed?" from
        # the import system without executing the module. Importing torch
        # here would re-run its module body whenever an earlier test has
        # left it evicted from sys.modules, and torch registers C++
        # operators at import, so the second run dies on duplicate
        # registration -- failing this test for a reason that has nothing
        # to do with what it checks. (tests/conftest.py now keeps the real
        # module in place as well; this probe simply has no need to
        # import anything.)
        import importlib.util

        def installed(name):
            try:
                return importlib.util.find_spec(name) is not None
            except (ImportError, ValueError):
                return False

        if installed("torch") and installed("transformers"):
            pytest.skip("torch and transformers are both installed -- see the mocked "
                        "TestHfTokenInScanlateMlDetector tests for the loads-and-runs path")
        with pytest.raises(scanlate_detect.BubbleModelUnavailable) as exc_info:
            scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
        assert exc_info.value.fell_back_to_cv is True


class TestAutoBackendSelection:
    """Step 11 item 5: 'auto' uses the ML backend whenever its weights
    are already cached locally, the free heuristic otherwise -- and
    never triggers a fresh download just because auto mode is on."""

    def test_bubble_ml_weights_cached_true_when_cache_hit(self, monkeypatch, tmp_path):
        huggingface_hub = pytest.importorskip("huggingface_hub")
        cached_file = tmp_path / "model.safetensors"
        cached_file.write_bytes(b"x")
        monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache",
                             lambda repo_id, filename, revision=None: str(cached_file))
        assert scanlate_detect.bubble_ml_weights_cached() is True

    def test_bubble_ml_weights_cached_false_when_no_cache_hit(self, monkeypatch):
        huggingface_hub = pytest.importorskip("huggingface_hub")
        monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache",
                             lambda repo_id, filename, revision=None: None)
        assert scanlate_detect.bubble_ml_weights_cached() is False

    def test_lama_ml_weights_cached_true_when_cache_hit(self, monkeypatch, tmp_path):
        huggingface_hub = pytest.importorskip("huggingface_hub")
        cached_file = tmp_path / "lama.safetensors"
        cached_file.write_bytes(b"x")
        monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache",
                             lambda repo_id, filename, revision=None: str(cached_file))
        assert scanlate_lama.lama_ml_weights_cached() is True

    def test_lama_ml_weights_cached_false_when_no_cache_hit(self, monkeypatch):
        huggingface_hub = pytest.importorskip("huggingface_hub")
        monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache",
                             lambda repo_id, filename, revision=None: None)
        assert scanlate_lama.lama_ml_weights_cached() is False

    def test_detect_bubbles_auto_never_calls_ml_when_not_cached(self, monkeypatch, synthetic_page):
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: False)
        called = {}
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml",
                             lambda *a, **k: called.setdefault("ml", True) or [])
        boxes = scanlate_detect.detect_bubbles(synthetic_page, backend="auto")
        assert "ml" not in called
        assert isinstance(boxes, list)

    def test_detect_bubbles_auto_uses_ml_when_cached(self, monkeypatch, synthetic_page):
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)
        fake_boxes = [{"x": 1, "y": 1, "w": 2, "h": 2, "confidence": 0.9}]
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", lambda *a, **k: fake_boxes)
        assert scanlate_detect.detect_bubbles(synthetic_page, backend="auto") == fake_boxes

    def test_inpaint_region_auto_uses_cv_when_lama_not_cached(self, monkeypatch, synthetic_page, temp_dir):
        monkeypatch.setattr(scanlate_inpaint, "lama_ml_weights_cached", lambda: False)
        called = {}
        monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint",
                             lambda *a, **k: called.setdefault("ml", True))
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        out_path = os.path.join(temp_dir, "auto_cv.png")
        result = scanlate_inpaint.inpaint_region(synthetic_page, box, out_path=out_path, backend="auto")
        assert "ml" not in called
        assert os.path.exists(result)

    def test_inpaint_region_auto_uses_ml_when_cached(self, monkeypatch, synthetic_page, temp_dir):
        monkeypatch.setattr(scanlate_inpaint, "lama_ml_weights_cached", lambda: True)
        called = {}

        def fake_ml_inpaint(roi, mask, hf_token=None, **kwargs):
            called["used"] = True
            return roi  # identity -- still a valid image array

        monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint", fake_ml_inpaint)
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        out_path = os.path.join(temp_dir, "auto_ml.png")
        result = scanlate_inpaint.inpaint_region(synthetic_page, box, out_path=out_path, backend="auto")
        assert called.get("used") is True
        assert os.path.exists(result)

    def test_inpaint_region_ml_unavailable_falls_back_to_cv_and_raises(
            self, monkeypatch, synthetic_page, temp_dir):
        monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint",
                             lambda *a, **k: (_ for _ in ()).throw(ImportError("no torch")))
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        out_path = os.path.join(temp_dir, "fallback.png")
        with pytest.raises(scanlate_inpaint.InpaintModelUnavailable) as exc_info:
            scanlate_inpaint.inpaint_region(synthetic_page, box, out_path=out_path, backend="ml")
        assert exc_info.value.fell_back_to_cv is True
        # The CV-inpainted result was still produced and written, not lost.
        assert os.path.exists(out_path)


class TestDedupeOverlappingBoxes:
    """Step 35 bug 1: detect_bubbles_ml()'s 3-class model
    (bubble/text_bubble/text_free -- real id2label values, checked
    directly against the checkpoint's config.json) reports every balloon
    once per class, so two or three near-identical boxes survive for the
    same physical bubble unless merged."""

    def test_a_bubble_and_text_bubble_pair_for_one_balloon_merges_to_one(self, monkeypatch, synthetic_page):
        pair = [
            {"x": 100, "y": 80, "w": 300, "h": 140, "confidence": 0.9, "label": "bubble"},
            {"x": 102, "y": 82, "w": 296, "h": 136, "confidence": 0.95, "label": "text_bubble"},
        ]
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", lambda *a, **k: pair)
        boxes = scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
        assert len(boxes) == 1
        # Keeps the box literally labeled "bubble" for the cleaner crop
        # boundary, even though the other box had higher confidence.
        assert boxes[0]["label"] == "bubble"

    def test_two_separate_non_overlapping_bubbles_are_both_kept(self, monkeypatch, synthetic_page):
        distinct = [
            {"x": 10, "y": 10, "w": 50, "h": 50, "confidence": 0.9, "label": "bubble"},
            {"x": 400, "y": 300, "w": 60, "h": 40, "confidence": 0.8, "label": "bubble"},
        ]
        monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", lambda *a, **k: distinct)
        boxes = scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
        assert len(boxes) == 2

    def test_three_overlapping_classes_for_one_balloon_still_merge_to_one(self):
        triple = [
            {"x": 50, "y": 50, "w": 200, "h": 100, "confidence": 0.6, "label": "text_free"},
            {"x": 51, "y": 51, "w": 198, "h": 98, "confidence": 0.99, "label": "text_bubble"},
            {"x": 49, "y": 49, "w": 202, "h": 101, "confidence": 0.7, "label": "bubble"},
        ]
        merged = scanlate_box_merge.dedupe_overlapping_boxes(triple)
        assert len(merged) == 1
        assert merged[0]["label"] == "bubble"

    def test_boxes_without_a_label_fall_back_to_confidence(self):
        # The free CV heuristic never sets "label" -- dedupe must not
        # crash or misbehave on boxes shaped like that.
        pair = [
            {"x": 10, "y": 10, "w": 50, "h": 50, "confidence": 0.4},
            {"x": 11, "y": 11, "w": 49, "h": 49, "confidence": 0.8},
        ]
        merged = scanlate_box_merge.dedupe_overlapping_boxes(pair)
        assert len(merged) == 1
        assert merged[0]["confidence"] == 0.8

    def test_below_threshold_overlap_is_not_merged(self):
        # Two boxes that only partly overlap (nearby panels, adjacent
        # bubbles) must survive as distinct regions.
        barely_touching = [
            {"x": 0, "y": 0, "w": 100, "h": 100, "label": "bubble"},
            {"x": 90, "y": 90, "w": 100, "h": 100, "label": "bubble"},
        ]
        assert len(scanlate_box_merge.dedupe_overlapping_boxes(barely_touching)) == 2

    def test_empty_list_returns_empty_list(self):
        assert scanlate_box_merge.dedupe_overlapping_boxes([]) == []


class TestInpaintMaskRegion:
    """Step 11 item 10: the manual erase/heal brush -- inpaints exactly
    the painted pixels, independent of any bubble box."""

    def test_erases_masked_pixels_and_produces_valid_image(self, synthetic_page, temp_dir):
        mask = np.zeros((400, 600), dtype=np.uint8)
        mask[100:150, 150:250] = 1
        out_path = os.path.join(temp_dir, "brush.png")
        result_path = scanlate_inpaint.inpaint_mask_region(synthetic_page, mask, out_path=out_path)
        assert os.path.exists(result_path)
        img = cv2.imread(result_path)
        assert img.shape == (400, 600, 3)

    def test_empty_mask_leaves_the_image_unchanged(self, synthetic_page, temp_dir):
        mask = np.zeros((400, 600), dtype=np.uint8)
        out_path = os.path.join(temp_dir, "brush_empty.png")
        result_path = scanlate_inpaint.inpaint_mask_region(synthetic_page, mask, out_path=out_path)
        original = cv2.imread(synthetic_page)
        result = cv2.imread(result_path)
        assert (original == result).all()

    def test_mismatched_mask_shape_raises(self, synthetic_page):
        mask = np.zeros((10, 10), dtype=np.uint8)
        with pytest.raises(ValueError):
            scanlate_inpaint.inpaint_mask_region(synthetic_page, mask)

    def test_without_out_path_returns_array(self, synthetic_page):
        mask = np.zeros((400, 600), dtype=np.uint8)
        mask[100:150, 150:250] = 1
        result = scanlate_inpaint.inpaint_mask_region(synthetic_page, mask, out_path=None)
        assert isinstance(result, np.ndarray)

    def test_ml_backend_unavailable_falls_back_and_attaches_result(
            self, monkeypatch, synthetic_page, temp_dir):
        monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint",
                             lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        mask = np.zeros((400, 600), dtype=np.uint8)
        mask[100:150, 150:250] = 1
        out_path = os.path.join(temp_dir, "brush_fallback.png")
        with pytest.raises(scanlate_inpaint.InpaintModelUnavailable) as exc_info:
            scanlate_inpaint.inpaint_mask_region(synthetic_page, mask, out_path=out_path, backend="ml")
        assert exc_info.value.fell_back_to_cv is True
        assert os.path.exists(out_path)

    def test_auto_uses_cv_when_lama_not_cached(self, monkeypatch, synthetic_page, temp_dir):
        # Same shared auto-select as inpaint_region() (Step 11 item 5) --
        # the brush uses the exact same backend logic, not a separate copy.
        monkeypatch.setattr(scanlate_inpaint, "lama_ml_weights_cached", lambda: False)
        called = {}
        monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint",
                             lambda *a, **k: called.setdefault("ml", True))
        mask = np.zeros((400, 600), dtype=np.uint8)
        mask[100:150, 150:250] = 1
        out_path = os.path.join(temp_dir, "brush_auto_cv.png")
        result = scanlate_inpaint.inpaint_mask_region(synthetic_page, mask, out_path=out_path, backend="auto")
        assert "ml" not in called
        assert os.path.exists(result)

    def test_auto_uses_ml_when_cached(self, monkeypatch, synthetic_page, temp_dir):
        monkeypatch.setattr(scanlate_inpaint, "lama_ml_weights_cached", lambda: True)
        called = {}

        def fake_ml_inpaint(roi, mask, hf_token=None, **kwargs):
            called["used"] = True
            return roi

        monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint", fake_ml_inpaint)
        mask = np.zeros((400, 600), dtype=np.uint8)
        mask[100:150, 150:250] = 1
        out_path = os.path.join(temp_dir, "brush_auto_ml.png")
        result = scanlate_inpaint.inpaint_mask_region(synthetic_page, mask, out_path=out_path, backend="auto")
        assert called.get("used") is True
        assert os.path.exists(result)


class TestAutoOcrBackend:
    """Step 11 item 4: default OCR backend by source language, always
    overridable manually."""

    def test_japanese_defaults_to_manga_ocr(self):
        assert scanlate.auto_ocr_backend("ja") == "manga_ocr"

    def test_chinese_defaults_to_rapidocr(self, monkeypatch):
        monkeypatch.setattr(__import__("image_ocr.ocr", fromlist=["ocr"]), "backend_problem", lambda *a, **k: None)
        assert scanlate.auto_ocr_backend("zh") == "rapidocr"

    def test_korean_defaults_to_rapidocr_with_hayai_beside_it(self, monkeypatch):
        monkeypatch.setattr(__import__("image_ocr.ocr", fromlist=["ocr"]), "backend_problem", lambda *a, **k: None)
        assert scanlate.auto_ocr_backend("ko") == "rapidocr+hayai"

    def test_korean_falls_back_to_rapidocr_alone_when_hayai_cannot_read(self, monkeypatch):
        from image_ocr import ocr
        monkeypatch.setattr(ocr, "backend_problem",
                            lambda backend, *a, **k: object() if backend == "hayai_ocr" else None)
        assert scanlate.auto_ocr_backend("ko") == "rapidocr"

    def test_unknown_language_falls_back_to_tesseract(self):
        assert scanlate.auto_ocr_backend("fr") == "tesseract"


class TestOcrBoxRegion:
    def test_crops_and_routes_to_the_auto_backend(self, monkeypatch, synthetic_page):
        from image_ocr import ocr
        captured = {}

        def fake_extract(paths, backend, source_language, chinese_script="simplified",
                          tesseract_cmd=None):
            captured["backend"] = backend
            captured["path_exists"] = os.path.exists(paths[0])
            return "detected text"

        monkeypatch.setattr(ocr, "extract_text_from_images", fake_extract)
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        result = scanlate.ocr_box_region(synthetic_page, box, "ja")
        assert result == "detected text"
        assert captured["backend"] == "manga_ocr"
        assert captured["path_exists"] is True

    def test_explicit_backend_overrides_auto_routing(self, monkeypatch, synthetic_page):
        from image_ocr import ocr
        captured = {}
        monkeypatch.setattr(ocr, "extract_text_from_images",
                             lambda paths, backend, source_language, chinese_script="simplified",
                                    tesseract_cmd=None: captured.setdefault("backend", backend) or "x")
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        scanlate.ocr_box_region(synthetic_page, box, "ja", backend="tesseract")
        assert captured["backend"] == "tesseract"

    def test_temp_crop_file_is_cleaned_up_afterward(self, monkeypatch, synthetic_page):
        from image_ocr import ocr
        seen_paths = []

        def fake_extract(paths, backend, source_language, chinese_script="simplified",
                          tesseract_cmd=None):
            seen_paths.append(paths[0])
            return "x"

        monkeypatch.setattr(ocr, "extract_text_from_images", fake_extract)
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        scanlate.ocr_box_region(synthetic_page, box, "zh")
        assert not os.path.exists(seen_paths[0])


class TestBulkFindReplacePreview:
    """Step 11 item 9. Pure preview logic -- no database involved (see
    tests/test_db.py's TestPagesAndBubbles for the apply-by-id path,
    which confirms only translated_text ever changes)."""

    def _bubbles(self):
        return [
            {"id": 1, "page_idx": 0, "translated_text": "Hello Bob"},
            {"id": 2, "page_idx": 0, "translated_text": "Bob said hi"},
            {"id": 3, "page_idx": 1, "translated_text": "Nothing to see here"},
        ]

    def test_finds_and_previews_matches_without_mutating_input(self):
        bubbles = self._bubbles()
        matches = scanlate.bulk_find_replace_preview(bubbles, "Bob", "Alice")
        assert len(matches) == 2
        assert {m["id"] for m in matches} == {1, 2}
        assert bubbles[0]["translated_text"] == "Hello Bob"  # preview only, no mutation

    def test_case_insensitive_by_default(self):
        bubbles = [{"id": 1, "page_idx": 0, "translated_text": "bob and BOB"}]
        matches = scanlate.bulk_find_replace_preview(bubbles, "bob", "Alice")
        assert matches[0]["new_text"] == "Alice and Alice"

    def test_case_sensitive_when_requested(self):
        bubbles = [{"id": 1, "page_idx": 0, "translated_text": "bob and BOB"}]
        matches = scanlate.bulk_find_replace_preview(bubbles, "bob", "Alice", case_sensitive=True)
        assert matches[0]["new_text"] == "Alice and BOB"

    def test_regex_mode(self):
        bubbles = [{"id": 1, "page_idx": 0, "translated_text": "line1 line2"}]
        matches = scanlate.bulk_find_replace_preview(bubbles, r"line\d", "X", use_regex=True)
        assert matches[0]["new_text"] == "X X"

    def test_literal_mode_does_not_treat_find_as_a_regex(self):
        bubbles = [{"id": 1, "page_idx": 0, "translated_text": "a.b.c"}]
        matches = scanlate.bulk_find_replace_preview(bubbles, ".", "-", use_regex=False)
        assert matches[0]["new_text"] == "a-b-c"

    def test_no_matches_when_find_is_empty(self):
        assert scanlate.bulk_find_replace_preview(self._bubbles(), "", "x") == []

    def test_invalid_regex_raises_value_error(self):
        with pytest.raises(ValueError):
            scanlate.bulk_find_replace_preview(self._bubbles(), "(unclosed", "x", use_regex=True)

    def test_bubbles_with_no_match_are_excluded(self):
        matches = scanlate.bulk_find_replace_preview(self._bubbles(), "zzz_not_present", "x")
        assert matches == []

    def test_text_field_generalizes_to_line_shaped_items(self):
        """Step 23c item 2: the same preview logic reused for a
        novel/workspace drama's line text instead of a Scanlate bubble's,
        just pointed at a different dict key."""
        lines = [
            {"idx": 0, "en": "Hello Bob"},
            {"idx": 1, "en": "Bob said hi"},
            {"idx": 2, "en": "Nothing to see here"},
        ]
        matches = scanlate.bulk_find_replace_preview(lines, "Bob", "Alice", text_field="en")
        assert {m["idx"] for m in matches} == {0, 1}
        assert all(m["new_text"].count("Alice") >= 1 for m in matches)
        assert lines[0]["en"] == "Hello Bob"  # preview only, no mutation

    def test_match_carries_through_every_original_field(self):
        bubbles = self._bubbles()
        matches = scanlate.bulk_find_replace_preview(bubbles, "Bob", "Alice")
        assert matches[0]["page_idx"] == 0
        assert matches[0]["translated_text"] == "Hello Bob"  # original field untouched


@pytest.fixture
def ten_bubble_page(temp_dir):
    """Dark page with a 5x2 grid of white bubbles, each with scribble 'text'."""
    img = np.full((900, 1000, 3), 50, dtype=np.uint8)
    boxes = []
    for row in range(5):
        for col in range(2):
            x, y = 80 + col * 480, 40 + row * 170
            cv2.rectangle(img, (x, y), (x + 360, y + 120), (255, 255, 255), -1)
            cv2.rectangle(img, (x, y), (x + 360, y + 120), (0, 0, 0), 3)
            for i in range(4):
                cv2.line(img, (x + 30, y + 30 + i * 20), (x + 300, y + 30 + i * 20), (10, 10, 10), 4)
            boxes.append({"x": x, "y": y, "w": 360, "h": 120})
    path = os.path.join(temp_dir, "ten.png")
    cv2.imwrite(path, img)
    return path, boxes


def _count_page_decodes(monkeypatch, page_path):
    from PIL import Image
    decodes = []
    real_imread, real_open = cv2.imread, Image.open

    def imread(path, *a, **kw):
        if os.path.abspath(str(path)) == os.path.abspath(page_path):
            decodes.append(("cv2.imread", a))
        return real_imread(path, *a, **kw)

    def pil_open(fp, *a, **kw):
        if isinstance(fp, (str, os.PathLike)) and os.path.abspath(str(fp)) == os.path.abspath(page_path):
            decodes.append(("Image.open", a))
        return real_open(fp, *a, **kw)

    monkeypatch.setattr(cv2, "imread", imread)
    monkeypatch.setattr(Image, "open", pil_open)
    return decodes


class TestPageIsDecodedOnce:
    def test_detect_decodes_the_page_once(self, ten_bubble_page, monkeypatch):
        from image_ocr import ocr
        page, _ = ten_bubble_page
        monkeypatch.setattr(ocr, "extract_text_from_images", lambda paths, **kw: "テキスト")
        decodes = _count_page_decodes(monkeypatch, page)
        bubbles, notes = scanlate.detect_and_ocr_page(page, "ja", detect_backend="cv")
        assert len(bubbles) == 10, notes
        assert all(b["source_text"] == "テキスト" for b in bubbles)
        assert len(decodes) <= 1, decodes

    def test_render_decodes_the_page_once_and_writes_once(self, ten_bubble_page, temp_dir,
                                                         monkeypatch):
        from PIL import Image
        page, boxes = ten_bubble_page
        bubbles = [dict(b, translated_text=f"Line {i}", font_size=16, kind="bubble")
                   for i, b in enumerate(boxes)]
        decodes = _count_page_decodes(monkeypatch, page)
        writes = []
        real_save, real_imwrite = Image.Image.save, cv2.imwrite
        monkeypatch.setattr(Image.Image, "save",
                            lambda self, fp, *a, **kw: writes.append(fp) or real_save(self, fp, *a, **kw))
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, img, *a: writes.append(path) or real_imwrite(path, img, *a))
        out = os.path.join(temp_dir, "out.png")
        scanlate_render.process_page(page, bubbles, out)
        assert len(decodes) <= 1, decodes
        assert len(writes) == 1
        # The scribbles were erased in memory: the band they sat in is light
        # now except where the new text was drawn.
        result = cv2.cvtColor(np.array(Image.open(out).convert("RGB")), cv2.COLOR_RGB2GRAY)
        x, y = boxes[0]["x"], boxes[0]["y"]
        assert (result[y + 28:y + 92, x + 300:x + 302] > 200).all()

    def test_render_output_matches_inpainting_each_box_from_the_file(self, synthetic_page,
                                                                    temp_dir):
        # Erasing in memory must give the same pixels the file round trip did.
        box = {"x": 100, "y": 80, "w": 300, "h": 140}
        expected = scanlate_inpaint.inpaint_region(synthetic_page, box, backend="cv")
        page = cv2.imread(synthetic_page)
        got = scanlate_inpaint.inpaint_region(synthetic_page, box, backend="cv", image=page)
        assert got is page
        assert np.array_equal(got, expected)


class TestHfTokenIsNotWrittenToTheEnvironment:
    def test_bubble_detector_load_leaves_the_environment_alone(self, monkeypatch, temp_dir):
        import contextlib
        import types
        from PIL import Image
        seen = {}
        fake_torch = types.ModuleType("torch")
        fake_torch.no_grad = lambda: contextlib.nullcontext()
        fake_torch.tensor = lambda x: x
        monkeypatch.setitem(sys.modules, "torch", fake_torch)

        class FakeProcessor:
            def __call__(self, images, return_tensors):
                return {}

            def post_process_object_detection(self, outputs, threshold, target_sizes):
                return [{"scores": [], "labels": [], "boxes": []}]

        class FakeModel:
            config = types.SimpleNamespace(id2label={})

            def eval(self):
                pass

            def __call__(self, **kwargs):
                return None

        def loader(result):
            def from_pretrained(repo_id, revision=None, token=None):
                seen.setdefault("tokens", []).append(token)
                return result
            return types.SimpleNamespace(from_pretrained=from_pretrained)

        fake_transformers = types.ModuleType("transformers")
        fake_transformers.AutoImageProcessor = loader(FakeProcessor())
        fake_transformers.AutoModelForObjectDetection = loader(FakeModel())
        monkeypatch.setitem(sys.modules, "transformers", fake_transformers)
        monkeypatch.delenv("HF_TOKEN", raising=False)
        monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
        monkeypatch.delitem(scanlate_detect.__dict__, "_bubble_ml_model", raising=False)
        monkeypatch.delitem(scanlate_detect.__dict__, "_bubble_ml_processor", raising=False)
        img_path = os.path.join(temp_dir, "tiny.png")
        Image.new("RGB", (10, 10)).save(img_path)
        try:
            scanlate_detect.detect_bubbles_ml(img_path, hf_token="secret-token")
        finally:
            scanlate_detect.__dict__.pop("_bubble_ml_model", None)
            scanlate_detect.__dict__.pop("_bubble_ml_processor", None)
        assert seen["tokens"] == ["secret-token", "secret-token"]
        assert "HF_TOKEN" not in os.environ

    def test_lama_load_leaves_the_environment_alone(self, monkeypatch):
        import types
        seen = {}

        def hf_hub_download(repo_id, filename, revision=None, token=None, etag_timeout=None):
            seen["token"] = token
            return "/fake/model.safetensors"

        class FakeGenerator:
            def state_dict(self):
                return {"w": 0}

            def load_state_dict(self, state, strict=False):
                return [], []

            def eval(self):
                pass

        monkeypatch.setitem(sys.modules, "huggingface_hub",
                            types.SimpleNamespace(hf_hub_download=hf_hub_download))
        monkeypatch.setitem(sys.modules, "safetensors", types.ModuleType("safetensors"))
        monkeypatch.setitem(sys.modules, "safetensors.torch",
                            types.SimpleNamespace(load_file=lambda path: {"w": 0}))
        monkeypatch.setattr(scanlate_lama, "_build_lama_generator", FakeGenerator)
        monkeypatch.delenv("HF_TOKEN", raising=False)
        monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
        monkeypatch.delitem(scanlate_lama.__dict__, "_lama_model", raising=False)
        try:
            scanlate_lama._load_lama_generator(hf_token="secret-token")
        finally:
            scanlate_lama.__dict__.pop("_lama_model", None)
        assert seen["token"] == "secret-token"
        assert "HF_TOKEN" not in os.environ


class TestLamaGeneratorLayout:
    def test_generator_uses_the_checkpoint_key_names(self):
        pytest.importorskip("torch")
        keys = set(scanlate_lama._build_lama_generator().state_dict())
        # Names and shapes the big-lama-manga checkpoint stores (minus its "model." prefix).
        assert "1.ffc.convl2l.weight" in keys
        assert "4.ffc.convl2g.weight" in keys
        assert "22.conv2.ffc.convg2g.fu.conv_layer.weight" in keys
        assert "23.conv1.bn_l.weight" not in keys
        assert "34.weight" in keys

    def test_checkpoint_with_the_published_key_names_loads_and_runs(self, monkeypatch):
        import types
        torch = pytest.importorskip("torch")
        # One residual block keeps the in-memory "checkpoint" small; the layer
        # names and shapes are the real ones.
        monkeypatch.setattr(scanlate_lama, "_LAMA_BLOCKS", 1)
        source = scanlate_lama._build_lama_generator()
        published = {f"model.{k}": v for k, v in source.state_dict().items()}
        monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(
            hf_hub_download=lambda repo_id, filename, token=None, **kw: "/fake/" + filename))
        monkeypatch.setitem(sys.modules, "safetensors", types.ModuleType("safetensors"))
        monkeypatch.setitem(sys.modules, "safetensors.torch",
                            types.SimpleNamespace(load_file=lambda path: published))
        monkeypatch.delitem(scanlate_lama.__dict__, "_lama_model", raising=False)
        try:
            generator = scanlate_lama._load_lama_generator()
            with torch.no_grad():
                out = generator(torch.zeros(1, 4, 64, 64))
        finally:
            scanlate_lama.__dict__.pop("_lama_model", None)
        assert out.shape == (1, 3, 64, 64)

    def test_a_region_over_the_size_cap_is_refused_before_the_model_loads(self, monkeypatch):
        def must_not_load(*a, **k):
            raise AssertionError("the model must not load for an oversized region")
        monkeypatch.setattr(scanlate_lama, "_load_lama_generator", must_not_load)
        roi = np.zeros((2000, 2000, 3), np.uint8)
        with pytest.raises(ValueError, match="megapixels"):
            scanlate_lama._run_ml_inpaint(roi, np.ones((2000, 2000), np.uint8))

    def test_an_oversized_box_falls_back_to_opencv(self, monkeypatch, temp_dir):
        monkeypatch.setattr(scanlate_inpaint, "lama_ml_weights_cached", lambda: True)
        path = os.path.join(temp_dir, "big.png")
        page = np.full((1800, 1800, 3), 255, np.uint8)
        cv2.putText(page, "A", (800, 900), cv2.FONT_HERSHEY_SIMPLEX, 3, (0, 0, 0), 6)
        cv2.imwrite(path, page)
        with pytest.raises(scanlate_inpaint.InpaintModelUnavailable) as exc_info:
            scanlate_inpaint.inpaint_region(path, {"x": 0, "y": 0, "w": 1800, "h": 1800},
                                            backend="auto")
        assert exc_info.value.fell_back_to_cv is True
        assert exc_info.value.result.shape == (1800, 1800, 3)

    def test_auto_never_asks_the_hub_for_anything_but_the_cached_file(self, monkeypatch):
        import types
        seen = {}

        def hf_hub_download(repo_id, filename, token=None, **kwargs):
            seen.update(kwargs)
            raise OSError("not cached")
        monkeypatch.setitem(sys.modules, "huggingface_hub",
                            types.SimpleNamespace(hf_hub_download=hf_hub_download))
        monkeypatch.setitem(sys.modules, "safetensors", types.ModuleType("safetensors"))
        monkeypatch.setitem(sys.modules, "safetensors.torch",
                            types.SimpleNamespace(load_file=lambda path: {}))
        monkeypatch.delitem(scanlate_lama.__dict__, "_lama_model", raising=False)
        with pytest.raises(OSError):
            scanlate_lama._load_lama_generator(allow_download=False)
        assert seen == {"local_files_only": True, "etag_timeout": 30,
                        "revision": model_pins.REVISIONS[scanlate_lama._LAMA_ML_REPO]}

    def test_an_unusable_checkpoint_is_read_once_per_process(self, monkeypatch):
        import types
        reads = []

        def load_file(path):
            reads.append(path)
            return {"unrelated.weight": 0}
        monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(
            hf_hub_download=lambda repo_id, filename, token=None, **kw: "/fake/ckpt"))
        monkeypatch.setitem(sys.modules, "safetensors", types.ModuleType("safetensors"))
        monkeypatch.setitem(sys.modules, "safetensors.torch",
                            types.SimpleNamespace(load_file=load_file))
        pytest.importorskip("torch")
        monkeypatch.setattr(scanlate_lama, "_LAMA_BLOCKS", 1)
        monkeypatch.delitem(scanlate_lama.__dict__, "_lama_model", raising=False)
        monkeypatch.setattr(scanlate_lama, "_lama_load_error", None)
        for _ in range(3):
            with pytest.raises(RuntimeError):
                scanlate_lama._load_lama_generator()
        assert len(reads) == 1

    def test_a_transient_load_error_is_not_remembered(self, monkeypatch):
        import types
        calls = []

        def load_file(path):
            calls.append(path)
            raise MemoryError("not enough memory")
        monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(
            hf_hub_download=lambda repo_id, filename, token=None, **kw: "/fake/ckpt"))
        monkeypatch.setitem(sys.modules, "safetensors", types.ModuleType("safetensors"))
        monkeypatch.setitem(sys.modules, "safetensors.torch",
                            types.SimpleNamespace(load_file=load_file))
        monkeypatch.delitem(scanlate_lama.__dict__, "_lama_model", raising=False)
        monkeypatch.setattr(scanlate_lama, "_lama_load_error", None)
        for _ in range(2):
            with pytest.raises(MemoryError):
                scanlate_lama._load_lama_generator()
        assert len(calls) == 2 and scanlate_lama._lama_load_error is None

    def test_the_weights_file_is_the_one_the_repo_publishes(self):
        assert scanlate_lama._LAMA_ML_FILE == "lama-manga.safetensors"


class TestWebtoonOverlapOnlyThroughArt:
    def _noisy_strip(self, temp_dir, height, gutter_rows=()):
        rng = np.random.default_rng(0)
        img = rng.integers(0, 255, (height, 40, 3), dtype=np.uint8)
        for y in gutter_rows:
            img[y] = 255
        path = os.path.join(temp_dir, "noisy.png")
        cv2.imwrite(path, img)
        return path

    def test_a_cut_on_a_gutter_row_shares_no_band(self, temp_dir):
        path = self._noisy_strip(temp_dir, 3000, gutter_rows=range(1590, 1600))
        a, b = scanlate_panels.split_webtoon_strip(path, target_height=1600, overlap=100)[:2]
        assert 1590 <= a["y_end"] <= 1600
        assert b["y_start"] == a["y_end"]

    def test_a_cut_through_artwork_keeps_the_shared_band(self, temp_dir):
        path = self._noisy_strip(temp_dir, 3000)
        a, b = scanlate_panels.split_webtoon_strip(path, target_height=1600, overlap=100)[:2]
        assert b["y_start"] == a["y_end"] - 100


class TestWebtoonSliceCap:
    def _strip(self, temp_dir, height):
        path = os.path.join(temp_dir, f"strip_{height}.png")
        cv2.imwrite(path, np.full((height, 8, 3), 255, dtype=np.uint8))
        return path

    def test_a_strip_needing_more_than_200_slices_raises(self, temp_dir):
        with pytest.raises(ValueError, match="200"):
            scanlate_panels.split_webtoon_strip(self._strip(temp_dir, 2010), target_height=10,
                                                overlap=0)

    def test_two_hundred_slices_still_cover_the_whole_strip(self, temp_dir):
        slices = scanlate_panels.split_webtoon_strip(self._strip(temp_dir, 2000), target_height=10,
                                                     overlap=0)
        assert len(slices) == 200
        assert slices[-1]["y_end"] == 2000


class TestArtCaptionsAlone:
    def test_a_page_of_only_lettering_on_the_art_is_not_reported_as_having_no_bubbles(
            self, tmp_path, monkeypatch):
        from scanlate import scanlate_art_text
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (200, 200), (20, 20, 20)).save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [])
        monkeypatch.setattr(scanlate_art_text, "find_art_captions", lambda *a, **k: [
            {"x": 5, "y": 5, "w": 100, "h": 40, "source_text": "砰"}])
        bubbles, notes = scanlate.detect_and_ocr_page(str(path), "zh", art_captions=True)
        assert [b["kind"] for b in bubbles] == ["caption"]
        assert not any("No bubbles found" in m for _, m in notes)

    def test_a_title_drawn_on_the_art_is_left_as_drawn_and_said_so(self, tmp_path, monkeypatch):
        from scanlate import scanlate_art_text
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (200, 200), (20, 20, 20)).save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [])
        monkeypatch.setattr(scanlate_art_text, "find_art_captions", lambda *a, **k: [
            {"x": 5, "y": 5, "w": 60, "h": 180, "source_text": "夏日祭"},
            {"x": 80, "y": 5, "w": 100, "h": 20, "source_text": "天色渐渐暗了"}])
        bubbles, notes = scanlate.detect_and_ocr_page(str(path), "zh", art_captions=True)
        assert [b["skip"] for b in bubbles] == [True, False]
        assert ("info", "1 title, credit or ad left as drawn.") in notes

    @pytest.mark.parametrize("language, left", [("ja", True), ("ko", False)])
    def test_margin_print_is_left_as_drawn_on_japanese_pages_only(self, tmp_path, monkeypatch, language, left):
        from scanlate import scanlate_art_text
        from PIL import Image
        path = tmp_path / "p.png"
        page = Image.new("RGB", (400, 600), (255, 255, 255))
        page.paste((120, 120, 120), (40, 20, 380, 580))
        page.save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [])
        monkeypatch.setattr(scanlate_art_text, "find_art_captions", lambda *a, **k: [
            {"x": 12, "y": 100, "w": 20, "h": 200, "source_text": "\u6b21\u306e\u6226\u3044\u3078"}])
        bubbles, notes = scanlate.detect_and_ocr_page(str(path), language, art_captions=True)
        assert [b["skip"] for b in bubbles] == [left]
        assert (("info", "1 title, credit or ad left as drawn.") in notes) is left

    def test_the_stamp_search_choice_reaches_the_caption_reader(self, tmp_path, monkeypatch):
        from scanlate import scanlate_art_text
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (200, 200), (20, 20, 20)).save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [])
        seen = []
        monkeypatch.setattr(scanlate_art_text, "find_art_captions",
                            lambda *a, **k: seen.append(k.get("find_stamps")) or [])
        scanlate.detect_and_ocr_page(str(path), "zh", art_captions=True, art_caption_stamps=False)
        scanlate.detect_and_ocr_page(str(path), "zh", art_captions=True)
        assert seen == [False, True]

    def test_no_bubbles_and_no_captions_still_says_so(self, tmp_path, monkeypatch):
        from scanlate import scanlate_art_text
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (200, 200), (20, 20, 20)).save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [])
        monkeypatch.setattr(scanlate_art_text, "find_art_captions", lambda *a, **k: [])
        bubbles, notes = scanlate.detect_and_ocr_page(str(path), "zh", art_captions=True)
        assert bubbles == [] and any("No bubbles found" in m for _, m in notes)


class TestCaptionCutIntoFragments:
    """The ML detector cut a big glowing caption into sign and sfx pieces. The
    caption was found on the art as well, and the pieces' English was set on top
    of the caption's."""

    def _page(self, tmp_path, monkeypatch, caption):
        from scanlate import scanlate_art_text
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (400, 400), (20, 20, 20)).save(path)
        pieces = [{"x": 50, "y": 50, "w": 120, "h": 40, "kind": "sign"},
                  {"x": 180, "y": 50, "w": 60, "h": 40, "kind": "sfx"},
                  {"x": 50, "y": 300, "w": 150, "h": 80, "kind": "bubble"}]
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [dict(p) for p in pieces])
        monkeypatch.setattr(scanlate, "merge_fragment_boxes", lambda boxes, gray: boxes)
        monkeypatch.setattr(scanlate, "_split_frames", lambda boxes, gray: (boxes, set()))

        def regions(image_path, boxes, lang, page_id=None, image=None, right_to_left=None):
            from types import SimpleNamespace
            for b in boxes:
                yield SimpleNamespace(to_bubble=lambda b=b: {**b, "language": lang, "reading_order": 0})
        monkeypatch.setattr(scanlate, "analyze_page_regions", regions)
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: "좋아")
        monkeypatch.setattr(scanlate_art_text, "find_art_captions", lambda *a, **k: [caption])
        return scanlate.detect_and_ocr_page(str(path), "ko", art_captions=True)[0]

    def test_pieces_inside_the_caption_are_dropped_and_the_caption_kept(self, tmp_path, monkeypatch):
        found = self._page(tmp_path, monkeypatch,
                           {"x": 40, "y": 40, "w": 220, "h": 60, "source_text": "너무 좋아서 죽고 싶어"})
        assert [b["kind"] for b in found] == ["bubble", "caption"]
        assert [b["reading_order"] for b in found] == [0, 1]

    def test_a_balloon_under_a_caption_keeps_its_own_lettering(self, tmp_path, monkeypatch):
        found = self._page(tmp_path, monkeypatch,
                           {"x": 40, "y": 290, "w": 220, "h": 100, "source_text": "좋은 곳에 가고 싶어"})
        assert [b["kind"] for b in found] == ["sign", "sfx", "bubble", "caption"]

    def test_lettering_only_brushed_by_a_caption_stays(self, tmp_path, monkeypatch):
        # The caption covers a third of the sign piece and none of the others.
        found = self._page(tmp_path, monkeypatch,
                           {"x": 130, "y": 90, "w": 200, "h": 60, "source_text": "좋은 곳에 가고 싶어"})
        assert [b["kind"] for b in found] == ["sign", "sfx", "bubble", "caption"]


class TestMlLoadFailureIsRemembered:
    def test_a_failed_load_is_not_retried_on_the_next_page_until_forgotten(self, synthetic_page, monkeypatch):
        attempts = []

        def load_fails(*a, **k):
            attempts.append(1)
            exc = ConnectionError("getaddrinfo failed")
            exc.ml_load_failure = True        # as detect_bubbles_ml marks a failure while loading
            raise exc
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", load_fails)
        for _ in range(3):
            with pytest.raises(scanlate_detect.BubbleModelUnavailable) as exc_info:
                scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
            assert "network" in str(exc_info.value)
        assert len(attempts) == 1
        scanlate_detect.forget_ml_failure()
        with pytest.raises(scanlate_detect.BubbleModelUnavailable):
            scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
        assert len(attempts) == 2


class TestMlFailureMemoryOnlyCoversTheModelLoad:
    def test_a_per_page_error_does_not_make_the_next_page_fall_back(self, synthetic_page, monkeypatch):
        attempts = []

        def inference_fails(*a, **k):
            attempts.append(1)
            if len(attempts) == 1:
                raise ConnectionError("timed out reading this page")   # a network-looking message
            return []
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", inference_fails)
        with pytest.raises(scanlate_detect.BubbleModelUnavailable):
            scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
        assert scanlate_detect.detect_bubbles(synthetic_page, backend="ml") == []
        assert len(attempts) == 2

    def test_only_the_fixed_text_is_kept_for_a_failed_load(self, synthetic_page, monkeypatch):
        def load_fails(*a, **k):
            exc = ConnectionError("getaddrinfo failed for /home/alex/pages/p1.png")
            exc.ml_load_failure = True
            raise exc
        monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", load_fails)
        with pytest.raises(scanlate_detect.BubbleModelUnavailable):
            scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
        with pytest.raises(scanlate_detect.BubbleModelUnavailable) as again:
            scanlate_detect.detect_bubbles(synthetic_page, backend="ml")
        assert "/home/alex" not in str(again.value) and again.value.__cause__ is None


class TestEnglishTextSkipped:
    def test_english_lettering_in_the_art_is_skipped_but_source_text_is_not(self):
        regions = [{"source_text": "CHOOL\n(H\nCHILD", "skip": False},
                   {"source_text": "执行", "skip": False},
                   {"source_text": "OK 알겠어", "skip": False},
                   {"source_text": "88", "skip": False},
                   {"source_text": "", "skip": False}]
        assert scanlate.flag_english_text(regions, "zh") == 1
        assert [r["skip"] for r in regions] == [True, False, False, False, False]

    def test_an_english_source_page_is_left_alone(self):
        regions = [{"source_text": "Hello there", "skip": False}]
        assert scanlate.flag_english_text(regions, "en") == 0
        assert regions[0]["skip"] is False


def test_a_guessed_balloon_with_only_marks_in_it_is_left_as_drawn():
    regions = [{"source_text": text, "kind_rule": rule, "skip": False}
               for text, rule in (("...", "light"), ("\u266a", "light"), ("...", "detector"), ("\u3042...", "light"),
                                  ("", "light"))]
    assert scanlate.flag_marks_only_guesses(regions) == 2
    assert [r["skip"] for r in regions] == [True, True, False, False, False]


def test_a_new_pages_marks_only_guess_is_skipped():
    region = {"x": 10, "y": 10, "w": 60, "h": 60, "source_text": "...", "kind": "bubble", "kind_rule": "light",
              "kind_confidence": 0.75, "confidence": 0.9, "skip": False, "reading_order": 0}
    scanlate._post_classify_flags([region], "ja", [])
    assert region["skip"]


class TestBareNumbersSkipped:
    def test_a_region_that_is_only_a_number_is_skipped(self):
        regions = [{"source_text": "610", "skip": False}, {"source_text": "１００！", "skip": False},
                   {"source_text": "3-2", "skip": False}]
        assert scanlate.flag_bare_numbers(regions, "zh") == 3
        assert all(r["skip"] for r in regions)

    def test_numbers_inside_a_sentence_and_empty_text_are_left_alone(self):
        regions = [{"source_text": "第3拳", "skip": False}, {"source_text": "我有100个", "skip": False},
                   {"source_text": "", "skip": False}, {"source_text": "...", "skip": False},
                   {"source_text": "610", "skip": False}]
        assert scanlate.flag_bare_numbers(regions, "zh") == 1
        assert [r["skip"] for r in regions] == [False, False, False, False, True]

    def test_an_english_source_page_is_left_alone(self):
        regions = [{"source_text": "610", "skip": False}]
        assert scanlate.flag_bare_numbers(regions, "en") == 0


class TestHollowFrames:
    def test_a_sign_erase_keeps_the_frame_round_the_lettering_and_erases_the_lettering(self):
        import cv2
        img = np.full((300, 400, 3), 250, np.uint8)
        cv2.rectangle(img, (20, 20), (380, 280), (120, 40, 40), 3)   # caption frame
        cv2.rectangle(img, (120, 120), (280, 160), (0, 0, 0), -1)    # lettering block
        box = {"x": 10, "y": 10, "w": 380, "h": 280, "kind": "sign"}
        page = img.copy()
        scanlate_inpaint.inpaint_region("unused", box, image=page, backend="cv", on_art=True)
        assert (page[20, 100] == img[20, 100]).all() and (page[150, 20] == img[150, 20]).all()
        assert page[120:160, 120:280].max() > 200


class TestFlattenAroundLettering:
    def _page(self):
        roi = np.full((120, 240, 3), 250, np.uint8)
        roi[40:70, 40:200] = 60          # a dense line of lettering
        roi[5:110, 5] = 30               # a frame line far from it
        mask = np.zeros((120, 240), np.uint8)
        mask[38:72, 38:202] = 255
        return roi, mask

    def test_the_ghost_a_model_leaves_where_lettering_was_is_set_to_paper(self):
        roi, mask = self._page()
        ghost = roi.copy()
        ghost[40:70, 40:200] = 232       # faint copy of the lettering
        out = scanlate_inpaint._flatten_around_lettering(roi, ghost, mask)
        assert (out[40:70, 40:200] == 250).all()
        assert (out[5:110, 5] == 30).all()

    def test_a_sparse_mark_is_left_alone(self):
        roi = np.full((120, 240, 3), 250, np.uint8)
        roi[10:110, 100] = 40            # one thin line of art
        mask = np.zeros((120, 240), np.uint8)
        mask[10:110, 97:104] = 255
        ghost = roi.copy()
        ghost[10:110, 97:104] = 200
        out = scanlate_inpaint._flatten_around_lettering(roi, ghost, mask)
        assert (out == ghost).all()


    def test_dark_art_beside_the_lettering_stops_the_flatten(self):
        roi, mask = self._page()
        roi[10:110, 195:235] = 40        # hair or a rail within reach of the lettering, well over the share limit
        ghost = roi.copy()
        ghost[40:70, 40:200] = 232
        out = scanlate_inpaint._flatten_around_lettering(roi, ghost, mask)
        assert (out == ghost).all()

    def test_a_thin_art_line_beside_the_halo_keeps_its_pixels(self):
        roi, mask = self._page()
        roi[34, 60:120] = 90             # a hair line just outside the mask, under the share limit
        ghost = roi.copy()
        out = scanlate_inpaint._flatten_around_lettering(roi, ghost, mask)
        assert (out[34, 60:120] == 90).all()


class TestLetteringMask:
    def test_pale_gray_strokes_are_masked_and_the_mask_grows_past_a_hard_stroke(self):
        roi = np.full((60, 120), 250, np.uint8)
        roi[20:40, 10:20] = 190   # pale stroke
        roi[20:40, 60:70] = 0     # hard black stroke
        mask = scanlate_inpaint._lettering_mask(roi)
        assert mask.dtype == np.uint8
        assert (mask[20:40, 10:20] == 255).all()
        assert (mask[20:40, 60:70] == 255).all()
        assert (mask[20:40, 58:60] == 255).all() and (mask[20:40, 70:72] == 255).all()
        assert mask[20:40, 40:50].max() == 0   # paper far from any stroke

    def test_the_pale_halo_touching_a_stroke_is_masked_but_shading_far_from_it_is_not(self):
        roi = np.full((60, 160), 235, np.uint8)
        roi[20:40, 20:30] = 60            # stroke
        roi[17:43, 15:35] = np.minimum(roi[17:43, 15:35], 205)   # its halo, over the stroke's edge
        roi[20:40, 20:30] = 60
        roi[:, 120:] = 200                # shading on the paper, apart from the stroke
        mask = scanlate_inpaint._lettering_mask(roi)
        assert (mask[17:43, 16:34] == 255).all()
        assert mask[:, 125:].max() == 0

    def test_a_halo_that_would_flood_the_box_is_left_out(self):
        roi = np.full((60, 120), 235, np.uint8)
        roi[:, :45] = 200                 # a shaded third of the box, touching the stroke
        roi[20:40, 40:50] = 60
        mask = scanlate_inpaint._lettering_mask(roi)
        assert mask[:, :20].max() == 0
        assert (mask[20:40, 40:50] == 255).all()

    def test_light_lettering_on_a_dark_balloon_masks_only_the_lettering(self):
        roi = np.full((60, 120), 20, np.uint8)
        roi[25:35, 50:70] = 255
        mask = scanlate_inpaint._lettering_mask(roi)
        assert (mask[25:35, 50:70] == 255).all()
        assert mask[:, :40].max() == 0 and mask[:, 80:].max() == 0


def test_render_paints_out_a_skipped_site_stamp(tmp_path):
    import cv2
    import numpy as np
    img = np.full((300, 300, 3), (40, 90, 200), np.uint8)
    img[100:180, 20:150] = (255, 255, 255)           # the stamp, a bright square
    src, out = str(tmp_path / "p.png"), str(tmp_path / "o.png")
    cv2.imwrite(src, img)
    strip = {"x": 20, "y": 150, "w": 130, "h": 30, "source_text": "뉴토끼뉴토주소.com",
             "skip": True, "translated_text": ""}
    scanlate_render.process_page(src, [strip], out)
    done = cv2.imread(out)
    assert done[100:180, 20:150].mean() < 200        # no longer white
    assert (done[0:15] == img[0:15]).all()            # the art away from it is untouched


class TestEnglishIsLetteredInAFewSizes:
    def test_the_steps_follow_the_page_width(self):
        assert scanlate_render.size_steps(760) == (32, 23, 18, 14)
        assert scanlate_render.size_steps(1520)[1] == 46

    def test_a_start_takes_the_step_nearest_the_pages_median(self):
        steps = scanlate_render.size_steps(760)
        assert scanlate_render.start_steps(steps, [12, 24, 26, 45]) == [18, 23, 23, 32]

    def test_a_start_already_at_the_normal_step_is_not_pulled_down_by_a_page_of_big_balloons(self):
        steps = scanlate_render.size_steps(690)
        assert steps[1] == 21
        assert scanlate_render.start_steps(steps, [34, 35, 34, 22, 18]) == [21, 21, 21, 21, 17]

    def test_a_caption_on_the_art_larger_than_the_big_step_keeps_it_among_balloons_of_the_same_size(self):
        boxes = [{"kind": k, "font_size": 41 if k == "sign" else 34} for k in ("sign", "bubble", "bubble", "bubble")]
        starts, steps, _ = scanlate_render._starts_on_steps(boxes, 690)
        assert starts == [steps[0], steps[1], steps[1], steps[1]]

    def test_a_sign_blended_into_the_art_is_lettered_across_its_whole_box(self):
        gray = np.full((200, 400), 240, np.uint8)
        gray[80:120, 140:260] = 20
        box = {"x": 0, "y": 0, "w": 400, "h": 200, "kind": "sign", "kind_rule": "blends"}
        assert scanlate_render._lettering_box(gray, box) == box

    def test_a_text_that_does_not_fit_drops_a_whole_step_never_in_between(self):
        steps = scanlate_render.size_steps(760)
        far = [{"x": 0, "y": 0, "w": 100, "h": 100}, {"x": 600, "y": 600, "w": 100, "h": 100}]
        sizes, free = scanlate_render.settle_sizes(steps, [32, 23], [27, 23], far)
        assert (sizes, free) == ([23, 23], 0)

    def test_below_the_last_step_the_fitted_size_is_kept_and_counted(self):
        steps = scanlate_render.size_steps(760)
        sizes, free = scanlate_render.settle_sizes(steps, [23], [11], [{"x": 0, "y": 0, "w": 90, "h": 90}])
        assert (sizes, free) == ([11], 1)

    def test_a_touching_neighbour_pulls_a_text_down_one_step_only(self):
        steps = scanlate_render.size_steps(760)
        pair = [{"x": 0, "y": 0, "w": 100, "h": 100}, {"x": 110, "y": 0, "w": 100, "h": 100}]
        assert scanlate_render.settle_sizes(steps, [32, 18], [32, 18], pair)[0] == [23, 18]

    def test_a_cramped_balloon_does_not_drag_roomy_neighbours_to_a_free_size(self):
        steps = scanlate_render.size_steps(760)
        row = [{"x": 110 * i, "y": 0, "w": 100, "h": 100} for i in range(3)]
        sizes, free = scanlate_render.settle_sizes(steps, [23, 23, 23], [23, 23, 10], row)
        assert sizes == [23, 18, 10] and free == 1

    def test_a_size_typed_in_the_editor_is_kept_and_leaves_its_neighbours_on_their_steps(self, tmp_path):
        from PIL import Image
        page = tmp_path / "page.png"
        Image.new("RGB", (760, 1200), "white").save(page)
        boxes = [{"id": i, "x": 60, "y": 60 + 370 * i, "w": 640, "h": 300, "kind": "bubble", "translated_text": "Hey",
                  "font_size": size} for i, size in enumerate((24, 60, 12))]

        def drawn(regions):
            placed = []
            img = Image.open(page).convert("RGB")
            scanlate_render._letter_balloons(img, str(page), regions, np.asarray(img.convert("L")), None, None,
                                             [None] * 3, placed=placed)
            return [p["size"] for p in placed]
        assert drawn(boxes) == [23, 23, 18]
        assert drawn([boxes[0], {**boxes[1], "size_by_hand": 1}, {**boxes[2], "size_by_hand": 1}]) == [23, 60, 12]


class TestRenderReportsTheDrawnSize:
    def test_the_report_carries_the_fitted_size(self):
        from PIL import Image
        img = Image.new("RGB", (80, 60), "white")
        report = {}
        scanlate_text_layout.render_text_in_box(img, {"x": 0, "y": 0, "w": 80, "h": 60}, "A longer line "
                                           "of text that must shrink", font_size=40, report=report)
        assert 8 <= report["size"] < 40


def test_a_site_stamp_read_as_a_caption_is_skipped_not_translated():
    stamp = {"x": 10, "y": 900, "w": 400, "h": 40, "kind": "caption",
             "source_text": "HTTPS://NEWTOKKI468.COM", "line_boxes": []}
    story = {"x": 10, "y": 100, "w": 300, "h": 60, "kind": "caption",
             "source_text": "그날 밤, 나는 아무 말도 하지 못했다", "line_boxes": []}
    joined = scanlate.with_captions([], [stamp, story])
    assert stamp["skip"] is True
    assert not story.get("skip")
    assert [r["reading_order"] for r in joined] == [0, 1]


class TestKoreanPageReadAgainWithoutHangul:
    """The Korean recognizer reads Hangul alone: a Japanese cover title came out as "3<3"
    and a faint stamp's address as nothing, so neither was translated nor painted out."""

    def _read(self, tmp_path, monkeypatch, korean, other, language="ko"):
        from image_ocr import ocr
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (400, 400), (255, 255, 255)).save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [
            {"x": 20, "y": 20, "w": 200, "h": 200}])
        monkeypatch.setattr(scanlate, "auto_ocr_backend", lambda *a, **k: "rapidocr")
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: korean)
        asked = []
        monkeypatch.setattr(ocr, "rapidocr_lines", lambda image, lang, *a: asked.append(lang) or [
            (text, 0.9, (0, 10 * i, 50, 10)) for i, text in enumerate(other)])
        bubbles, _notes = scanlate.detect_and_ocr_page(str(path), language, detect_backend="cv")
        return bubbles, asked

    def test_a_japanese_title_on_a_korean_page_is_read_by_the_other_recognizer(
            self, tmp_path, monkeypatch):
        bubbles, asked = self._read(tmp_path, monkeypatch, "3<3", ["女友達は", "意外と"])
        assert asked == ["ja"]
        assert bubbles[0]["source_text"] == "女友達は\n意外と"

    def test_a_stamp_address_the_korean_recognizer_missed_is_read_and_skipped(
            self, tmp_path, monkeypatch):
        bubbles, _asked = self._read(tmp_path, monkeypatch, "", ["EWT0K1468.COM"])
        assert bubbles[0]["source_text"] == "EWT0K1468.COM" and bubbles[0]["skip"]

    def test_a_single_misread_stroke_is_not_taken_for_lettering(self, tmp_path, monkeypatch):
        bubbles, _asked = self._read(tmp_path, monkeypatch, "•", ["二"])
        assert bubbles[0]["source_text"] == "•"

    def test_dashes_and_dots_read_as_a_long_vowel_bar_are_not_lettering(self, tmp_path, monkeypatch):
        bubbles, _asked = self._read(tmp_path, monkeypatch, "...", ["ーー・・・"])
        assert bubbles[0]["source_text"] == "..."

    def test_a_vertical_title_is_read_in_columns_from_the_right(self, tmp_path, monkeypatch):
        from image_ocr import ocr
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (400, 400), (255, 255, 255)).save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [{"x": 20, "y": 20, "w": 200, "h": 200}])
        monkeypatch.setattr(scanlate, "auto_ocr_backend", lambda *a, **k: "rapidocr")
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: "")
        monkeypatch.setattr(ocr, "rapidocr_lines", lambda *a: [
            ("左列", 0.9, (10, 0, 20, 90)), ("右列", 0.9, (60, 0, 20, 90))])
        bubbles, _notes = scanlate.detect_and_ocr_page(str(path), "ko", detect_backend="cv")
        assert bubbles[0]["source_text"] == "右列\n左列"

    def test_no_room_for_the_second_reader_keeps_the_korean_read(self, tmp_path, monkeypatch):
        from image_ocr import ocr
        from memory_headroom import HeadroomError

        def refuse(*_a):
            raise HeadroomError("no room")
        bubbles, _asked = self._read(tmp_path, monkeypatch, "3<3", [])
        monkeypatch.setattr(ocr, "rapidocr_lines", refuse)
        bubbles, _notes = scanlate.detect_and_ocr_page(str(tmp_path / "p.png"), "ko", detect_backend="cv")
        assert bubbles[0]["source_text"] == "3<3"

    def test_the_second_recognizer_reads_on_the_cpu_so_the_gpu_korean_engine_stays_loaded(
            self, tmp_path, monkeypatch):
        from image_ocr import ocr
        from image_ocr import ocr_worker
        from PIL import Image
        path = tmp_path / "p.png"
        Image.new("RGB", (400, 400), (255, 255, 255)).save(path)
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [
            {"x": 20, "y": 20, "w": 200, "h": 200}])
        monkeypatch.setattr(scanlate, "auto_ocr_backend", lambda *a, **k: "rapidocr")
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: "3<3")
        on_cpu = []
        monkeypatch.setattr(ocr, "rapidocr_lines", lambda *a: on_cpu.append(
            getattr(ocr_worker._cpu_only, "on", False)) or [("女友達は", 0.9, (0, 0, 50, 10)),
                                                           ("意外と", 0.9, (0, 10, 50, 10))])
        bubbles, _notes = scanlate.detect_and_ocr_page(str(path), "ko", detect_backend="cv")
        assert on_cpu == [True] and bubbles[0]["source_text"] == "女友達は\n意外と"
        assert not getattr(ocr_worker._cpu_only, "on", False)

    def test_english_the_korean_recognizer_already_read_is_not_read_again(self, tmp_path, monkeypatch):
        bubbles, asked = self._read(tmp_path, monkeypatch, "WAIT, WHAT?", ["女友達"])
        assert asked == [] and bubbles[0]["source_text"] == "WAIT, WHAT?"

    def test_a_japanese_title_with_latin_noise_is_still_read_again(self, tmp_path, monkeypatch):
        bubbles, asked = self._read(tmp_path, monkeypatch, "No.12 東京都", ["東京都は", "晴れ"])
        assert asked == ["ja"] and bubbles[0]["source_text"] == "東京都は\n晴れ"
        _bubbles, asked = self._read(tmp_path, monkeypatch, "ll", ["女友達"])
        assert asked == ["ja"]

    def test_a_korean_read_is_kept_without_a_second_read(self, tmp_path, monkeypatch):
        bubbles, asked = self._read(tmp_path, monkeypatch, "나랑 같아.", ["女友達"])
        assert asked == [] and bubbles[0]["source_text"] == "나랑 같아."

    def test_a_chinese_page_is_never_read_twice(self, tmp_path, monkeypatch):
        _bubbles, asked = self._read(tmp_path, monkeypatch, "砰", ["女友達"], language="zh")
        assert asked == []


def test_a_failed_crop_save_leaves_no_temp_file(monkeypatch, tmp_path):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    class Crop:
        def save(self, path):
            raise OSError("disk full")
    with pytest.raises(OSError):
        scanlate._save_temp_png(Crop())
    assert list(tmp_path.iterdir()) == []
