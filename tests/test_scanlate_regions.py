"""
Tests for Step 12d: structured text regions, editable OCR text before
translation, shape-aware text fitting, whole-chapter batch processing,
glossary/honorifics in Scanlate's translate call, and SFX skip-by-default.

Every image here is a synthetic shape drawn in the test -- no real comic
pages. OCR, detection models and translation engines are all faked.
"""
import json
import os

import numpy as np
import pytest

import db
from scanlate import scanlate
from scanlate import scanlate_balloons
from scanlate import scanlate_watermark
from scanlate import scanlate_censor
from scanlate import scanlate_regions
from scanlate import scanlate_tuning
from scanlate import scanlate_fonts
from scanlate import scanlate_render
from scanlate import scanlate_text_gate
from scanlate import scanlate_text_layout
from scanlate import scanlate_translate
from scanlate import scanlate_balloons
from scanlate import scanlate_panels
from engine_backends import llm_tasks


@pytest.fixture
def cv2():
    # requirements-media.txt, not core. Only the image tests need it: the
    # id-matching translation tests must still run on an install without it.
    return pytest.importorskip("cv2")


def _write(path, img):
    pytest.importorskip("cv2").imwrite(str(path), img)
    return str(path)


@pytest.fixture
def bubble_page(tmp_path, cv2):
    """Dark page, one white rectangular bubble with horizontal scribble lines."""
    img = np.full((400, 600, 3), 50, dtype=np.uint8)
    cv2.rectangle(img, (100, 80), (400, 220), (255, 255, 255), -1)
    cv2.rectangle(img, (100, 80), (400, 220), (0, 0, 0), 3)
    for i in range(6):
        cv2.line(img, (130, 110 + i * 15), (350, 110 + i * 15), (10, 10, 10), 4)
    return _write(tmp_path / "page.png", img)


@pytest.fixture
def oval_page(tmp_path, cv2):
    """White page, one white oval bubble with a black outline, no text."""
    img = np.full((400, 600, 3), 255, dtype=np.uint8)
    img[:, :] = (90, 90, 90)
    cv2.ellipse(img, (300, 200), (200, 110), 0, 0, 360, (255, 255, 255), -1)
    cv2.ellipse(img, (300, 200), (200, 110), 0, 0, 360, (0, 0, 0), 3)
    return _write(tmp_path / "oval.png", img)


class _RecordingMT:
    """Pure-MT engine double: records exactly what it was asked to translate."""
    supports_reference = False

    def __init__(self):
        self.calls = []

    def translate_batch(self, texts, context):
        self.calls.append((list(texts), context))
        return [f"EN<{t}>" for t in texts]


# ---------------------------------------------------------------------------
# Item 1: one structured object per region
# ---------------------------------------------------------------------------

class TestStructuredRegions:
    def test_region_carries_every_field_as_one_object(self, bubble_page):
        boxes = [{"x": 100, "y": 80, "w": 300, "h": 140, "confidence": 0.87, "label": "bubble"}]
        regions = scanlate_regions.analyze_page_regions(bubble_page, boxes, "zh", page_id=7)
        assert len(regions) == 1
        r = regions[0]
        assert isinstance(r, scanlate_regions.TextRegion)
        assert r.bbox == (100, 80, 300, 140)
        assert r.reading_order == 0
        assert r.language == "zh"
        assert r.confidence == pytest.approx(0.87)
        assert r.orientation in ("horizontal", "vertical")
        assert r.panel_id is None or isinstance(r.panel_id, int)
        assert r.kind in scanlate_balloons.TEXT_REGION_KINDS
        assert r.page_id == 7

    def test_to_bubble_is_the_flat_shape_save_bubbles_takes(self, bubble_page):
        r = scanlate_regions.analyze_page_regions(
            bubble_page, [{"x": 100, "y": 80, "w": 300, "h": 140}], "ja")[0]
        d = r.to_bubble()
        for key in ("x", "y", "w", "h", "reading_order", "language", "confidence",
                    "orientation", "panel_id", "kind", "kind_confidence"):
            assert key in d
        assert "page_id" not in d

    def test_heuristic_detector_has_no_invented_confidence(self, bubble_page):
        r = scanlate_regions.analyze_page_regions(
            bubble_page, [{"x": 100, "y": 80, "w": 300, "h": 140}], "zh")[0]
        assert r.confidence is None

    def test_horizontal_lines_read_as_horizontal(self, bubble_page):
        r = scanlate_regions.analyze_page_regions(
            bubble_page, [{"x": 100, "y": 80, "w": 300, "h": 140}], "ja")[0]
        assert r.orientation == "horizontal"

    def test_vertical_columns_read_as_vertical_for_cjk(self, tmp_path, cv2):
        img = np.full((400, 400, 3), 255, dtype=np.uint8)
        for i in range(5):
            x = 120 + i * 30
            cv2.line(img, (x, 80), (x, 320), (0, 0, 0), 6)
        path = _write(tmp_path / "vert.png", img)
        gray = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        box = {"x": 90, "y": 60, "w": 200, "h": 280}
        assert scanlate_regions.estimate_text_orientation(gray, box, "ja") == "vertical"
        # Latin-script languages are never laid out vertically.
        assert scanlate_regions.estimate_text_orientation(gray, box, "en") == "horizontal"

    def test_panel_id_and_reading_order_follow_panels(self, tmp_path, cv2):
        # Two side-by-side panels; manga order reads the RIGHT one first.
        img = np.full((600, 800, 3), 255, dtype=np.uint8)
        cv2.rectangle(img, (20, 20), (380, 580), (0, 0, 0), 4)
        cv2.rectangle(img, (420, 20), (780, 580), (0, 0, 0), 4)
        path = _write(tmp_path / "panels.png", img)
        left_box = {"x": 60, "y": 60, "w": 100, "h": 80}
        right_box = {"x": 460, "y": 300, "w": 100, "h": 80}
        panels = scanlate_panels.detect_panels(path)
        assert len(panels) >= 2
        regions = scanlate_regions.analyze_page_regions(path, [left_box, right_box], "ja")
        by_x = {r.x: r for r in regions}
        assert by_x[460].panel_id is not None and by_x[60].panel_id is not None
        assert by_x[460].panel_id != by_x[60].panel_id
        assert by_x[460].reading_order < by_x[60].reading_order

    def _two_panel_page(self, tmp_path, cv2):
        img = np.full((600, 800, 3), 255, dtype=np.uint8)
        cv2.rectangle(img, (20, 20), (380, 580), (0, 0, 0), 4)
        cv2.rectangle(img, (420, 20), (780, 580), (0, 0, 0), 4)
        return (_write(tmp_path / "panels.png", img), {"x": 60, "y": 60, "w": 100, "h": 80},
                {"x": 460, "y": 300, "w": 100, "h": 80})

    def test_an_explicit_right_to_left_reads_the_right_panel_first_in_any_language(self, tmp_path, cv2):
        path, left_box, right_box = self._two_panel_page(tmp_path, cv2)
        by_x = {r.x: r for r in scanlate_regions.analyze_page_regions(
            path, [left_box, right_box], "zh", right_to_left=True)}
        assert by_x[460].reading_order < by_x[60].reading_order

    def test_chinese_with_no_flag_still_reads_the_left_panel_first(self, tmp_path, cv2):
        path, left_box, right_box = self._two_panel_page(tmp_path, cv2)
        by_x = {r.x: r for r in scanlate_regions.analyze_page_regions(path, [left_box, right_box], "zh")}
        assert by_x[60].reading_order < by_x[460].reading_order

    @pytest.mark.parametrize("language,media_type,expected", [
        ("zh", "manga", True), ("zh", "manhua", False), ("ko", "manga", True),
        ("ja", None, True), ("ja", "manhua", True), ("ko", None, False)])
    def test_a_manga_title_reads_right_to_left_otherwise_the_language_decides(self, language, media_type, expected):
        assert scanlate_tuning.reads_right_to_left(language, media_type) is expected

    @pytest.mark.parametrize("text,fallback,expected", [
        ("こんにちは", "zh", "ja"),
        ("안녕하세요", "zh", "ko"),
        ("你好", "zh", "zh"),
        ("先輩", "ja", "ja"),       # all-kanji Japanese keeps the drama's language
        ("BOOM", "ja", "en"),
        ("", "ko", "ko"),
    ])
    def test_detect_script_language(self, text, fallback, expected):
        assert scanlate_regions.detect_script_language(text, fallback) == expected

    def test_detect_and_ocr_page_returns_structured_bubbles(self, bubble_page, monkeypatch):
        monkeypatch.setattr(scanlate, "detect_bubbles",
                            lambda path, backend="auto", **kw: [{"x": 100, "y": 80, "w": 300, "h": 140}])
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **kw: "こんにちは")
        bubbles, notes = scanlate.detect_and_ocr_page(bubble_page, "zh", page_id=3)
        assert notes == []
        b = bubbles[0]
        assert b["source_text"] == "こんにちは"
        assert b["language"] == "ja"  # refined from the OCR'd script
        assert b["translated_text"] == "" and b["skip"] is False and b["include_sfx"] is False
        assert {"kind", "orientation", "panel_id", "confidence", "reading_order"} <= set(b)

    @pytest.mark.parametrize("limit,expected_reads", [(None, 1), (1, 1), (0, 0)])
    def test_art_caption_pass_is_skipped_on_pages_with_more_balloons_than_the_limit(
            self, bubble_page, monkeypatch, limit, expected_reads):
        monkeypatch.setattr(scanlate, "detect_bubbles",
                            lambda path, backend="auto", **kw: [{"x": 100, "y": 80, "w": 300, "h": 140}])
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **kw: "こんにちは")
        reads = []
        monkeypatch.setattr(scanlate, "_art_caption_regions",
                            lambda *a, **kw: reads.append(1) or [])
        scanlate.detect_and_ocr_page(bubble_page, "zh", art_captions=True,
                                     art_captions_max_regions=limit)
        assert len(reads) == expected_reads


class TestRegionFieldsPersist:
    def test_save_and_load_round_trip_every_region_field(self, isolated_db):
        did = isolated_db.create_drama(title_en="Comic")
        pid = isolated_db.create_page(did, 0, "pages/p.png", 600, 400)
        isolated_db.save_bubbles(pid, [{
            "x": 1, "y": 2, "w": 30, "h": 40, "source_text": "ドン", "translated_text": "",
            "kind": "sfx", "kind_confidence": 0.5, "confidence": 0.9, "language": "ja",
            "orientation": "vertical", "panel_id": 2, "include_sfx": True,
        }, {"x": 5, "y": 6, "w": 30, "h": 40}])
        first, second = isolated_db.load_bubbles(pid)
        assert first["kind"] == "sfx" and first["include_sfx"] == 1
        assert first["confidence"] == pytest.approx(0.9)
        assert first["language"] == "ja" and first["orientation"] == "vertical"
        assert first["panel_id"] == 2 and first["idx"] == 0
        # A bubble saved without region fields defaults to a plain speech bubble.
        assert second["kind"] == "bubble" and second["include_sfx"] == 0


# ---------------------------------------------------------------------------
# Item 2: edited OCR text is what gets translated
# ---------------------------------------------------------------------------

class TestEditedSourceTextIsTranslated:
    def test_edit_changes_what_is_sent_to_the_engine(self):
        bubbles = [{"source_text": "你妤", "translated_text": ""},
                   {"source_text": "再见", "translated_text": ""}]
        bubbles[0]["source_text"] = "你好"  # the person fixes an OCR mistake
        engine = _RecordingMT()
        scanlate_translate.translate_page_bubbles(bubbles, engine, {})
        assert [c[0] for c in engine.calls] == [["你好"], ["再见"]]      # one region per call
        assert bubbles[0]["translated_text"] == "EN<你好>"

    def test_skipped_and_empty_regions_are_not_sent_and_keep_their_text(self):
        bubbles = [{"source_text": "一", "translated_text": "keep", "skip": True},
                   {"source_text": "  ", "translated_text": ""},
                   {"source_text": "二", "translated_text": ""}]
        engine = _RecordingMT()
        scanlate_translate.translate_page_bubbles(bubbles, engine, {})
        assert engine.calls[0][0] == ["二"]
        assert bubbles[0]["translated_text"] == "keep"

    def test_mismatched_result_count_is_rejected_not_assigned_by_position(self, monkeypatch):
        monkeypatch.setattr(llm_tasks, "call_llm_json", lambda *a, **kw: json.dumps(
            {"translations": ["only one"], "context_summary": "s"}))
        bubbles = [{"source_text": "一"}, {"source_text": "二"}]
        with pytest.raises(ValueError):
            scanlate_translate.translate_page_bubbles(bubbles, _FakeLLM(), {})
        assert "translated_text" not in bubbles[0]

    @pytest.mark.parametrize("answer", [
        {"translations": {"1": "B", "0": "A", "2": "extra"}},       # padded: unknown id
        {"translations": {"0": "A"}},                                # short
        {"translations": ["A", "B"]},                                # positional list
    ])
    def test_padded_short_or_positional_answer_applies_nothing(self, monkeypatch, answer):
        monkeypatch.setattr(llm_tasks, "call_llm_json",
                            lambda *a, **kw: json.dumps(answer))
        bubbles = [{"source_text": "一"}, {"source_text": "二"}]
        with pytest.raises(ValueError):
            scanlate_translate.translate_page_bubbles(bubbles, _FakeLLM(), {})
        assert all("translated_text" not in b for b in bubbles)

    def test_reordered_answer_is_matched_by_id(self, monkeypatch):
        monkeypatch.setattr(llm_tasks, "call_llm_json", lambda *a, **kw: json.dumps(
            {"translations": {"1": "Two", "0": "One"}, "context_summary": "s"}))
        bubbles = [{"source_text": "一"}, {"source_text": "二"}]
        assert scanlate_translate.translate_page_bubbles(bubbles, _FakeLLM(), {}) == "s"
        assert [b["translated_text"] for b in bubbles] == ["One", "Two"]


# ---------------------------------------------------------------------------
# Step 25n: a failed page translation must not silently blank every bubble
# ---------------------------------------------------------------------------

class TestFailedTranslationDoesNotBlankBubbles:
    def _bubbles_with_a_hand_edit(self):
        return [{"source_text": "师姐", "translated_text": "Senior Sister (hand-edited)"}]

    def test_unparseable_json_is_not_applied(self, monkeypatch):
        monkeypatch.setattr(llm_tasks, "call_llm_json",
                            lambda *a, **kw: "not json at all, truncated by max_tok")
        bubbles = self._bubbles_with_a_hand_edit()
        with pytest.raises(ValueError):
            scanlate_translate.translate_page_bubbles(bubbles, _FakeLLM(), {})
        assert bubbles[0]["translated_text"] == "Senior Sister (hand-edited)"

    def test_response_missing_the_translations_key_is_not_applied(self, monkeypatch):
        monkeypatch.setattr(llm_tasks, "call_llm_json",
                            lambda *a, **kw: json.dumps({"context_summary": "s"}))
        bubbles = self._bubbles_with_a_hand_edit()
        with pytest.raises(ValueError):
            scanlate_translate.translate_page_bubbles(bubbles, _FakeLLM(), {})
        assert bubbles[0]["translated_text"] == "Senior Sister (hand-edited)"

    def test_no_response_at_all_is_not_applied(self, monkeypatch):
        monkeypatch.setattr(llm_tasks, "call_llm_json", lambda *a, **kw: None)
        bubbles = self._bubbles_with_a_hand_edit()
        with pytest.raises(ValueError):
            scanlate_translate.translate_page_bubbles(bubbles, _FakeLLM(), {})
        assert bubbles[0]["translated_text"] == "Senior Sister (hand-edited)"


# ---------------------------------------------------------------------------
# Item 3: text fitted to the bubble's real shape
# ---------------------------------------------------------------------------

class TestShapeAwareFitting:
    BOX = {"x": 100, "y": 90, "w": 400, "h": 220}  # the oval's bounding box

    def _ink_outside(self, oval_page, mask):
        from PIL import Image
        cv2 = pytest.importorskip("cv2")
        canvas = Image.new("RGB", (600, 400), (255, 255, 255))
        text = " ".join(["word"] * 40)
        scanlate_text_layout.render_text_in_box(canvas, self.BOX, text, font_size=22, mask=mask)
        ink = np.array(canvas.convert("L")) < 128
        oval = np.zeros((400, 600), dtype=np.uint8)
        cv2.ellipse(oval, (300, 200), (200, 110), 0, 0, 360, 1, -1)
        assert ink.any()
        return int((ink & (oval == 0)).sum())

    def test_mask_follows_the_oval_not_the_rectangle(self, oval_page):
        mask = scanlate_balloons.bubble_shape_mask(oval_page, self.BOX)
        assert mask is not None and mask.shape == (220, 400)
        assert not mask[0, 0] and not mask[-1, -1]   # rectangle corners are outside
        assert mask[110, 200]                         # centre is inside

    @staticmethod
    def _grey_balloon_page(tmp_path, art_level=60, canvas=(400, 600)):
        cv2 = pytest.importorskip("cv2")
        h, w = canvas
        img = np.full((h, w, 3), art_level, np.uint8)
        yy, xx = np.mgrid[:h, :w]
        dist = np.hypot(xx - w // 2, yy - h // 2)
        img[dist <= 140] = 0
        # Shaded to grey right out to the outline: nothing is as light as the usual floor.
        grey = np.clip(255 - 130 * np.clip(1 - dist / 400, 0, 1) ** 0.8, 0, 255)
        for c in range(3):
            img[..., c] = np.where(dist <= 137, grey, img[..., c])
        path = str(tmp_path / "grey.png")
        cv2.imwrite(path, img)
        return path

    def test_a_balloon_shaded_grey_inside_is_still_found_as_an_oval(self, tmp_path):
        page = self._grey_balloon_page(tmp_path)
        box = {"x": 150, "y": 60, "w": 300, "h": 280}
        mask = scanlate_balloons.bubble_shape_mask(page, box)
        assert mask is not None
        assert mask[140, 150] and not mask[0, 0] and not mask[-1, -1]
        assert scanlate_balloons.bubble_erase_mask(page, box)[0, 0] == 0

    def test_a_grey_shaded_balloon_is_classified_as_a_bubble_not_a_sign(self, tmp_path):
        page = self._grey_balloon_page(tmp_path, canvas=(800, 1000))
        box = {"x": 350, "y": 250, "w": 300, "h": 300}
        assert scanlate_balloons.classify_text_regions(page, [box])[0]["kind"] == "bubble"

    def test_a_grey_patch_of_art_without_an_outline_is_not_a_balloon(self, tmp_path):
        cv2 = pytest.importorskip("cv2")
        img = np.full((400, 600, 3), 60, np.uint8)
        cv2.circle(img, (300, 200), 140, (150, 150, 150), -1)
        img = cv2.GaussianBlur(img, (0, 0), 25)
        path = str(tmp_path / "fade.png")
        cv2.imwrite(path, img)
        assert scanlate_balloons.bubble_shape_mask(path, {"x": 150, "y": 60, "w": 300, "h": 280}) is None

    def test_text_stays_inside_an_oval_bubble(self, oval_page):
        mask = scanlate_balloons.bubble_shape_mask(oval_page, self.BOX)
        # Rectangle layout spills into the corners outside the oval...
        assert self._ink_outside(oval_page, None) > 0
        # ...the shape-aware layout doesn't.
        assert self._ink_outside(oval_page, mask) == 0

    def test_all_words_are_still_drawn_with_a_mask(self, oval_page):
        from PIL import Image, ImageDraw
        mask = scanlate_balloons.bubble_shape_mask(oval_page, self.BOX)
        font = scanlate_fonts._find_font(None)
        from PIL import ImageFont
        draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        text = "one two three four five six seven eight nine ten"
        laid = scanlate_text_layout._layout_in_mask(
            draw, text, mask, 22,
            lambda sz: ImageFont.truetype(font, sz) if font else ImageFont.load_default())
        assert laid is not None
        assert " ".join(line for line, *_ in laid[1]) == text

    def test_no_light_region_means_no_mask(self, tmp_path):
        dark = _write(tmp_path / "dark.png", np.full((200, 200, 3), 20, dtype=np.uint8))
        assert scanlate_balloons.bubble_shape_mask(dark, {"x": 20, "y": 20, "w": 100, "h": 100}) is None


# ---------------------------------------------------------------------------
# Item 4: batch detect + OCR + translate over every page
# ---------------------------------------------------------------------------


HONORIFIC = [{"term_original": "师姐", "term_translation": "Senior Sister",
              "category": "honorific", "policy": "translate", "notes": ""}]


class _FakeLLM:
    supports_reference = True


class TestOcrNoteInScanlateTranslation:
    def _prompt_for(self, monkeypatch, source_language):
        prompts = []

        def fake_call(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None):
            prompts.append(prompt)
            return json.dumps({"translations": {"0": "x"}, "context_summary": "s"})
        monkeypatch.setattr(llm_tasks, "call_llm_json", fake_call)
        scanlate_translate.translate_regions_by_id(
            {"0": "학교에붙이났던그날"}, _FakeLLM(), {"source_language": source_language})
        return prompts[0]

    def test_korean_prompt_warns_that_the_text_is_ocr(self, monkeypatch):
        assert "read by OCR" in self._prompt_for(monkeypatch, "ko")

    def test_other_languages_keep_the_prompt_unchanged(self, monkeypatch):
        assert "read by OCR" not in self._prompt_for(monkeypatch, "en")


class TestHonorificsInComicTranslation:
    def _run(self, monkeypatch, reply, glossary=None):
        prompts = []

        def fake_call(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None):
            prompts.append(prompt)
            return json.dumps({"translations": {"0": reply}, "context_summary": "s"})
        monkeypatch.setattr(llm_tasks, "call_llm_json", fake_call)
        got, _ = scanlate_translate.translate_regions_by_id(
            {"0": "旦那様"}, _FakeLLM(), {"source_language": "ja"}, glossary_terms=glossary)
        return got["0"], prompts[0]

    def test_the_prompt_keeps_name_honorifics_and_politely_rewrites_role_words(self, monkeypatch):
        _, prompt = self._run(monkeypatch, "Husband")
        assert "A person's name keeps its honorific suffix" in prompt
        assert "my dear husband" in prompt and "never given a suffix" in prompt
        assert "Never write romanised" not in prompt

    def test_an_english_title_is_never_stripped(self, monkeypatch):
        assert self._run(monkeypatch, "Lady Roselotte, Mr. Tanaka and Master Lord X")[0] == \
            "Lady Roselotte, Mr. Tanaka and Master Lord X"

    def test_a_name_keeps_its_honorific(self, monkeypatch):
        assert self._run(monkeypatch, "Tanaka-san, Roselotte-sama!")[0] == "Tanaka-san, Roselotte-sama!"

    def test_a_suffix_left_on_a_role_word_is_dropped(self, monkeypatch):
        assert self._run(monkeypatch, "Husband-sama, my young master-sama!")[0] == "Husband, my young master!"

    def test_words_that_only_look_like_a_suffix_are_left_alone(self, monkeypatch):
        assert self._run(monkeypatch, "Saint Sanchez sang")[0] == "Saint Sanchez sang"

    def test_a_form_the_glossary_names_is_kept(self, monkeypatch):
        glossary = [{"term_original": "旦那様", "term_translation": "Master-sama",
                     "category": "honorific", "policy": "translate", "notes": ""}]
        assert self._run(monkeypatch, "Master-sama!", glossary)[0] == "Master-sama!"


class TestGlossaryInScanlateTranslation:
    def _fake_llm_that_follows_the_glossary(self, monkeypatch, prompts):
        def fake_call(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None):
            prompts.append(prompt)
            use = "Senior Sister" if "师姐 → Senior Sister" in prompt else "Shijie"
            return json.dumps({"translations": {"0": f"Wait, {use}!"}, "context_summary": "s"})
        monkeypatch.setattr(llm_tasks, "call_llm_json", fake_call)

    def test_honorific_term_is_applied_in_the_output(self, monkeypatch):
        prompts = []
        self._fake_llm_that_follows_the_glossary(monkeypatch, prompts)
        translations, _ = scanlate_translate.translate_regions_by_id(
            {"0": "等等，师姐！"}, _FakeLLM(), {}, glossary_terms=HONORIFIC)
        assert translations == {"0": "Wait, Senior Sister!"}
        assert "TERM GLOSSARY" in prompts[0]

    def test_without_the_glossary_the_term_is_not_applied(self, monkeypatch):
        prompts = []
        self._fake_llm_that_follows_the_glossary(monkeypatch, prompts)
        translations, _ = scanlate_translate.translate_regions_by_id({"0": "等等，师姐！"}, _FakeLLM(), {})
        assert translations == {"0": "Wait, Shijie!"}
        assert "TERM GLOSSARY" not in prompts[0]

    def test_pure_mt_engine_is_handed_the_glossary_too(self):
        engine = _RecordingMT()
        scanlate_translate.translate_page_bubbles([{"source_text": "师姐"}], engine, {},
                                        glossary_terms=HONORIFIC)
        assert engine.calls[0][1]["glossary_terms"] == HONORIFIC

    def test_a_page_picture_is_sent_with_the_regions_scaled_to_it(self, monkeypatch):
        seen = {}

        def with_image(regions, image, mime, engine, drama_meta, **kwargs):
            seen.update(regions=regions, image=image, mime=mime, engine=engine, kwargs=kwargs)
            return {"0": "Hello"}, "ctx"
        monkeypatch.setattr(scanlate_translate, "translate_regions_with_image", with_image)
        bubbles = [{"source_text": "你好", "x": 10, "y": 20, "w": 30, "h": 40}]
        picture_engine = object()
        context = scanlate_translate.translate_page_bubbles(
            bubbles, _FakeLLM(), {}, character_notes="Mei: she/her",
            page_image={"data": b"jpg", "mime": "image/jpeg", "scale": 0.5, "engine": picture_engine})
        assert context == "ctx" and bubbles[0]["translated_text"] == "Hello"
        assert seen["regions"][0]["box"] == {"x": 5, "y": 10, "w": 15, "h": 20}
        assert seen["engine"] is picture_engine
        assert seen["kwargs"]["character_notes"] == "Mei: she/her"

    def test_a_failed_picture_request_falls_back_to_the_text(self, monkeypatch):
        def broken(*args, **kwargs):
            raise RuntimeError("the provider refused the picture")
        monkeypatch.setattr(scanlate_translate, "translate_regions_with_image", broken)
        engine = _RecordingMT()
        bubbles = [{"source_text": "师姐", "x": 1, "y": 2, "w": 3, "h": 4}]
        scanlate_translate.translate_page_bubbles(
            bubbles, engine, {}, page_image={"data": b"jpg", "mime": "image/jpeg", "scale": 1.0})
        assert engine.calls, "the text-only request was not made"

    def test_glossary_block_matches_workspace_style_guidelines(self):
        from translate import translation_guide
        block = translation_guide.build_glossary_block(HONORIFIC)
        assert block in translation_guide.build_style_guidelines(glossary_terms=HONORIFIC)
        assert translation_guide.build_glossary_block([]) == ""


# ---------------------------------------------------------------------------
# Item 6: SFX left alone by default, per-region override
# ---------------------------------------------------------------------------

class TestSfxSkipByDefault:
    SFX = {"x": 100, "y": 80, "w": 300, "h": 140, "translated_text": "BANG",
           "source_text": "ドン", "kind": "sfx"}

    def _render(self, bubble_page, tmp_path, monkeypatch, bubbles):
        inpainted, drawn = [], []
        monkeypatch.setattr(scanlate_render, "inpaint_region",
                            lambda path, box, out_path=None, **kw: inpainted.append(box) or out_path)
        def draw(img, box, text, report=None, **kw):
            # The fitting pass (balance=False, on a scratch copy) only measures; the real pass may also
            # take a report, which collects where its lines went.
            if kw.get("balance", True):
                drawn.append(text)
            return img
        monkeypatch.setattr(scanlate_render, "render_text_in_box", draw)
        # The halo draws floating text twice (a mask pass, then the page); these tests count what is set.
        _, skipped_blank = scanlate_render.process_page(bubble_page, bubbles, str(tmp_path / "out.png"),
                                                        look=scanlate_fonts.TypesetStyle(halo=False))
        return inpainted, drawn, skipped_blank

    def test_sfx_is_not_inpainted_or_replaced_by_default(self, bubble_page, tmp_path, monkeypatch):
        dialogue = dict(self.SFX, kind="bubble", translated_text="Hello")
        inpainted, drawn, skipped_blank = self._render(
            bubble_page, tmp_path, monkeypatch, [dict(self.SFX), dialogue])
        assert drawn == ["Hello"]
        assert len(inpainted) == 1 and inpainted[0]["kind"] == "bubble"
        assert skipped_blank == []

    def test_override_includes_the_sfx(self, bubble_page, tmp_path, monkeypatch):
        inpainted, drawn, _ = self._render(
            bubble_page, tmp_path, monkeypatch, [dict(self.SFX, include_sfx=True)])
        assert drawn == ["BANG"] and len(inpainted) == 1

    def test_blank_sfx_is_not_reported_as_a_missing_translation(self, bubble_page, tmp_path,
                                                                monkeypatch):
        _, _, skipped_blank = self._render(
            bubble_page, tmp_path, monkeypatch, [dict(self.SFX, translated_text="")])
        assert skipped_blank == []

    def test_sfx_is_not_sent_for_translation_unless_included(self):
        engine = _RecordingMT()
        bubbles = [{"source_text": "ドン", "kind": "sfx"}, {"source_text": "やめて", "kind": "bubble"}]
        scanlate_translate.translate_page_bubbles(bubbles, engine, {})
        assert engine.calls[0][0] == ["やめて"]
        assert "translated_text" not in bubbles[0]

        engine = _RecordingMT()
        bubbles[0]["include_sfx"] = True
        scanlate_translate.translate_page_bubbles(bubbles, engine, {})
        assert [c[0] for c in engine.calls] == [["ドン"], ["やめて"]]

    def test_region_excluded_from_auto(self):
        assert scanlate_regions.region_excluded_from_auto({"kind": "sfx"})
        assert not scanlate_regions.region_excluded_from_auto({"kind": "sfx", "include_sfx": 1})
        assert not scanlate_regions.region_excluded_from_auto({"kind": "bubble"})
        assert not scanlate_regions.region_excluded_from_auto({})


# ---------------------------------------------------------------------------
# A dense page is translated in id-checked chunks
# ---------------------------------------------------------------------------

class TestChunkedPageTranslation:
    @staticmethod
    def _sent_ids(prompt):
        payload = prompt.split("(JSON):\n", 1)[1].split("\n\n", 1)[0]
        return [item["id"] for item in json.loads(payload)]

    def _fake_llm(self, monkeypatch, answer_for):
        calls = []

        def fake_call(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None):
            ids = self._sent_ids(prompt)
            calls.append({"ids": ids, "max_tokens": max_tokens, "prompt": prompt})
            return answer_for(len(calls), ids)
        monkeypatch.setattr(llm_tasks, "call_llm_json", fake_call)
        return calls

    @staticmethod
    def _shuffled_answer(ids, n):
        reordered = list(reversed(ids))
        return json.dumps({"translations": {i: f"EN{i}" for i in reordered},
                           "context_summary": f"after chunk {n}"})

    def test_a_hundred_regions_go_out_in_three_bounded_calls(self, monkeypatch):
        calls = self._fake_llm(monkeypatch, lambda n, ids: self._shuffled_answer(ids, n))
        texts = {str(i): f"台词{i}" for i in range(100)}
        got, context = scanlate_translate.translate_regions_by_id(texts, _FakeLLM(), {})
        assert len(calls) == 3
        assert all(len(c["ids"]) <= 40 for c in calls)
        assert sorted((i for c in calls for i in c["ids"]), key=int) == list(texts)
        assert all(c["max_tokens"] <= 8192 for c in calls)
        assert got == {i: f"EN{i}" for i in texts}      # reversed answers, applied by id
        assert context == "after chunk 3"

    def test_each_chunk_carries_the_previous_chunks_context(self, monkeypatch):
        calls = self._fake_llm(monkeypatch, lambda n, ids: self._shuffled_answer(ids, n))
        scanlate_translate.translate_regions_by_id({str(i): "字" for i in range(81)}, _FakeLLM(), {},
                                         previous_context="page before")
        assert "page before" in calls[0]["prompt"]
        assert "after chunk 1" in calls[1]["prompt"]
        assert "after chunk 2" in calls[2]["prompt"]

    def test_a_garbage_chunk_leaves_only_its_own_ids_untranslated(self, monkeypatch):
        calls = self._fake_llm(monkeypatch, lambda n, ids: (
            "not json, cut off mid-answer" if n == 2 else self._shuffled_answer(ids, n)))
        texts = {str(i): f"台词{i}" for i in range(100)}
        got, context = scanlate_translate.translate_regions_by_id(texts, _FakeLLM(), {})
        failed = set(calls[1]["ids"])
        assert failed and set(got) == set(texts) - failed
        assert all(got[i] == f"EN{i}" for i in got)
        assert context == "after chunk 3"

    def test_page_bubbles_keep_the_good_chunks_and_report_the_rest(self, monkeypatch):
        calls = self._fake_llm(monkeypatch, lambda n, ids: (
            json.dumps({"translations": {ids[0]: "only one"}}) if n == 1
            else self._shuffled_answer(ids, n)))
        bubbles = [{"source_text": f"台词{i}", "translated_text": "old"} for i in range(100)]
        with pytest.raises(ValueError, match="40 of 100"):
            scanlate_translate.translate_page_bubbles(bubbles, _FakeLLM(), {})
        first_chunk = {int(i) for i in calls[0]["ids"]}
        for i, b in enumerate(bubbles):
            if i in first_chunk:
                assert b["translated_text"] == "old"           # a short chunk applies nothing
            else:
                assert b["translated_text"] == f"EN{i}"

    def test_every_chunk_failing_is_the_same_as_one_failed_answer(self, monkeypatch):
        self._fake_llm(monkeypatch, lambda n, ids: None)
        got, context = scanlate_translate.translate_regions_by_id(
            {str(i): "字" for i in range(50)}, _FakeLLM(), {}, previous_context="kept")
        assert got is None and context == "kept"


def test_windows_fonts_are_looked_for_in_the_real_windows_folder():
    import subprocess
    import sys
    code = ("from scanlate import scanlate_fonts as r; "
            "print('\\n'.join(c for v in r._SYSTEM_FONT_CANDIDATES.values() for c in v))")
    env = {**os.environ, "WINDIR": "D:\\WinOS"}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                         timeout=60, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert out.returncode == 0, out.stderr
    windows = [c for c in out.stdout.splitlines() if "arial" in c.lower() or "comic" in c.lower()]
    assert windows and all(c.startswith("D:\\WinOS") for c in windows if not c.startswith("/"))
    assert not any("C:\\Windows" in c for c in out.stdout.splitlines())


class TestWordySfxBecomesSign:
    def test_a_two_stanza_caption_is_translated_like_a_sign(self):
        caption = {"kind": "sfx", "source_text": "달빛이 내리는 밤\n그대를 기다리며\n나는 걷는다"}
        assert scanlate_regions.reclassify_wordy_sfx([caption]) == 1
        assert caption["kind"] == "sign"
        assert not scanlate_regions.region_excluded_from_auto(caption)

    def test_a_long_single_line_is_a_sign(self):
        region = {"kind": "sfx", "source_text": "あなたをずっと待っていました"}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 1

    def test_a_short_vertical_sentence_on_dark_art_is_a_sign(self):
        region = {"kind": "sfx", "source_text": "いいのか？任せても"}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 1
        assert region["kind"] == "sign"

    def test_a_sentence_is_still_known_as_one_once_saved(self):
        region = {"kind": "sfx", "kind_confidence": 0.5, "source_text": "いいのか？任せても"}
        scanlate_regions.reclassify_wordy_sfx([region])
        saved = {key: region[key] for key in ("kind", "kind_confidence", "source_text")}
        assert scanlate_balloons.with_kind_rule(saved)["kind_rule"] == "wordy_sfx"

    @pytest.mark.parametrize("text", ["하지만언니가\n이렇게우니까", "아주 슬픈 일인가 봐", "왜냐하면", "어쩐지", "울고있지?"])
    def test_glowing_korean_narration_taken_for_an_effect_is_a_sign(self, text):
        region = {"kind": "sfx", "source_text": text}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 1
        assert region["kind"] == "sign"

    @pytest.mark.parametrize("text", ["쿵", "두근두근", "크아아악!!", "쿵 쿵", "우르르", "콰아앙"])
    def test_a_korean_sound_effect_stays(self, text):
        region = {"kind": "sfx", "source_text": text}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 0

    @pytest.mark.parametrize("text", ["我知道了。", "好吧，我去。", "你不要过来", "不是吧，真的", "眼睛。", "什么？不会吧"])
    def test_a_chinese_sentence_taken_for_an_effect_is_a_sign(self, text):
        region = {"kind": "sfx", "source_text": text}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 1
        assert region["kind"] == "sign"

    @pytest.mark.parametrize("text", ["轰隆隆", "砰砰", "啪", "咚咚咚！", "嘶——", "咔嚓", "哈!?", "吧唧吧唧", "吧嗒吧嗒", "滴答，滴答", "轰隆，轰隆", "嘀，嗒"])
    def test_a_chinese_sound_effect_stays(self, text):
        region = {"kind": "sfx", "source_text": text}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 0

    def test_a_kanji_sound_effect_without_hiragana_stays(self):
        region = {"kind": "sfx", "source_text": "斬"}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 0

    def test_a_short_sound_effect_stays(self):
        region = {"kind": "sfx", "source_text": "ドドド"}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 0
        assert region["kind"] == "sfx"

    def test_an_included_sfx_and_other_kinds_are_left_alone(self):
        wordy = "달빛이 내리는 밤\n그대를 기다리며\n나는 걷는다"
        included = {"kind": "sfx", "include_sfx": True, "source_text": wordy}
        bubble = {"kind": "bubble", "source_text": wordy}
        assert scanlate_regions.reclassify_wordy_sfx([included, bubble]) == 0
        assert included["kind"] == "sfx" and bubble["kind"] == "bubble"


class TestSeriesCastInScanlateTranslation:
    CAST = "KNOWN CHARACTER PRONOUNS:\n  Lin: she/her"

    def _capture(self, monkeypatch, prompts):
        def fake_call(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None):
            prompts.append(prompt)
            return json.dumps({"translations": {"0": "ok"}, "context_summary": "s"})
        monkeypatch.setattr(llm_tasks, "call_llm_json", fake_call)

    def test_character_notes_reach_the_prompt(self, monkeypatch):
        prompts = []
        self._capture(monkeypatch, prompts)
        got, _ = scanlate_translate.translate_regions_by_id(
            {"0": "她来了"}, _FakeLLM(), {}, character_notes=self.CAST)
        assert got == {"0": "ok"}
        assert self.CAST in prompts[0]

    def test_without_character_notes_the_prompt_is_unchanged(self, monkeypatch):
        prompts = []
        self._capture(monkeypatch, prompts)
        scanlate_translate.translate_regions_by_id({"0": "她来了"}, _FakeLLM(), {})
        assert "CHARACTER" not in prompts[0] and "PRONOUNS" not in prompts[0]

    def test_run_guide_carries_series_characters_and_gender(self, isolated_db):
        from services import scanlate_run_service as run_svc
        series_id = db.create_series("Cast")
        db.insert_series_character(series_id, "Lin", gender="she/her", notes="blunt, short sentences")
        glossary, notes = run_svc.load_translation_guide({"series_id": series_id})
        assert glossary == []
        assert "Lin: she/her" in notes and "blunt, short sentences" in notes

    def test_title_without_a_series_has_no_guide(self, isolated_db):
        from services import scanlate_run_service as run_svc
        assert run_svc.load_translation_guide({"series_id": None}) == (None, "")


class TestSkippedSfxNote:
    def test_says_how_many_sound_effects_are_left_alone(self):
        sfx = {"kind": "sfx"}
        included = {"kind": "sfx", "include_sfx": True}
        bubble = {"kind": "bubble"}
        notes = []
        scanlate._note_skipped_sfx([sfx, dict(sfx), included, bubble], notes)
        assert notes == [("info", "2 sound-effect regions left as they are.")]
        notes = []
        scanlate._note_skipped_sfx([sfx, bubble], notes)
        assert notes == [("info", "1 sound-effect region left as it is.")]

    def test_silent_without_sound_effects(self):
        notes = []
        scanlate._note_skipped_sfx([{"kind": "bubble"}, {"kind": "sfx", "include_sfx": True}], notes)
        assert notes == []


class TestStrayMarkBeforeSoundEffect:
    @pytest.mark.parametrize("text,kind,expected", [
        ("0啾", "sfx", "啾"),
        ("0 啾 啾", "sfx", "啾 啾"),
        ("Oドン", "sfx", "ドン"),
        ("0啾", "sign", "0啾"),
        ("0", "sfx", "0"),
        ("Fzzt", "sfx", "Fzzt"),
        ("啾0", "sfx", "啾0"),
    ])
    def test_only_a_leading_mark_on_an_effect_is_dropped(self, text, kind, expected):
        assert scanlate_regions.strip_stray_sfx_mark(text, kind) == expected

def _glyph_page(blocks, size=(700, 800)):
    cv2 = pytest.importorskip("cv2")
    page = np.full(size, 250, np.uint8)
    for bx, by in blocks:
        for row in range(2):
            for col in range(6):
                cv2.rectangle(page, (bx + col * 30, by + row * 40),
                              (bx + col * 30 + 22, by + row * 40 + 26), 40, -1)
    return page


def test_two_blocks_of_lettering_far_apart_become_two_regions_inside_the_box():
    page = _glyph_page([(60, 60), (420, 480)])
    box = {"x": 0, "y": 0, "w": 800, "h": 700, "kind": "sign"}
    parts = scanlate_regions.split_separate_lettering(page, box)
    assert len(parts) == 2
    assert parts[0]["x"] < 160 and parts[0]["y"] < 160 and parts[1]["x"] > 300 and parts[1]["y"] > 400
    assert all(0 <= p["x"] and p["x"] + p["w"] <= 800 and p["y"] + p["h"] <= 700 for p in parts)


def _line_in_two_blocks(rule: bool = False):
    """One row of letters in a big balloon, split in two blocks whose padded boxes overlap."""
    cv2 = pytest.importorskip("cv2")
    page = np.full((700, 800), 255, np.uint8)
    for x in list(range(150, 290, 28)) + list(range(390, 530, 28)):
        cv2.rectangle(page, (x, 330), (x + 20, 356), 40, -1)
    if rule:
        cv2.line(page, (340, 250), (340, 440), 40, 3)
    return page


def test_blocks_close_enough_on_one_line_stay_one_region_unless_a_line_parts_them():
    box = {"x": 0, "y": 0, "w": 800, "h": 700}
    assert len(scanlate_regions.split_separate_lettering(_line_in_two_blocks(), box)) == 1
    assert len(scanlate_regions.split_separate_lettering(_line_in_two_blocks(rule=True), box)) == 2


def test_overlapping_blocks_of_unlike_height_or_stacked_are_not_joined():
    pytest.importorskip("cv2")
    page = np.full((700, 800), 255, np.uint8)
    joined = scanlate_regions._join_pieces_of_one_line
    assert joined([(100, 200, 400, 330), (380, 205, 600, 330)], page) == [(100, 200, 600, 330)]
    assert len(joined([(100, 0, 940, 214), (929, 0, 1031, 74)], page)) == 2
    assert len(joined([(125, 0, 941, 214), (125, 208, 945, 392)], page)) == 2


def test_one_block_of_lettering_and_a_small_box_stay_one_region():
    page = _glyph_page([(300, 300)])
    box = {"x": 0, "y": 0, "w": 800, "h": 700}
    assert scanlate_regions.split_separate_lettering(page, box) == [box]
    two = _glyph_page([(20, 20), (150, 120)], size=(260, 400))
    small = {"x": 0, "y": 0, "w": 400, "h": 260}
    assert scanlate_regions.split_separate_lettering(two, small) == [small]


def test_light_lettering_on_dark_art_stays_one_region():
    """A glowing caption on dark art: the dark gaps inside its letters were taken
    for glyphs, and the caption was cut into pieces that each covered part of it."""
    cv2 = pytest.importorskip("cv2")
    page = np.full((700, 800), 25, np.uint8)
    for bx, by, count in ((60, 100, 6), (160, 300, 4), (60, 500, 6)):
        for col in range(count):
            x = bx + col * 100
            cv2.rectangle(page, (x, by), (x + 80, by + 90), 235, -1)
            cv2.rectangle(page, (x + 15, by + 15), (x + 35, by + 75), 25, -1)
            cv2.rectangle(page, (x + 45, by + 15), (x + 65, by + 75), 25, -1)
    box = {"x": 0, "y": 0, "w": 800, "h": 700, "kind": "sign"}
    assert scanlate_regions.split_separate_lettering(page, box) == [box]


def _frame_with_curls_and_a_caption(size=(700, 800)):
    """Small corner curls (many, so their height is the page's median) and a line
    of tall lettering with a dash after it, as in a captioned frame."""
    cv2 = pytest.importorskip("cv2")
    page = np.full(size, 250, np.uint8)
    for cx, cy in ((40, 40), (700, 40), (40, 600), (700, 600)):
        for k in range(4):
            cv2.rectangle(page, (cx + k * 26, cy), (cx + k * 26 + 12, cy + 12), 40, -1)
    for left, width, top, height in ((300, 24, 300, 36), (332, 26, 296, 44), (366, 20, 304, 30)):
        cv2.rectangle(page, (left, top), (left + width, top + height), 40, -1)
    cv2.rectangle(page, (404, 318), (440, 321), 40, -1)
    return page


def test_lettering_taller_than_the_frames_ornament_curls_is_still_found_as_a_block():
    page = _frame_with_curls_and_a_caption()
    parts = scanlate_regions.split_separate_lettering(page, {"x": 0, "y": 0, "w": 800, "h": 700})
    caption = [p for p in parts if p["x"] <= 300 and p["x"] + p["w"] >= 386 and p["y"] <= 296
               and p["y"] + p["h"] >= 340]
    assert caption, parts


def test_a_dash_ending_the_line_is_inside_its_block():
    page = _frame_with_curls_and_a_caption()
    parts = scanlate_regions.split_separate_lettering(page, {"x": 0, "y": 0, "w": 800, "h": 700})
    assert any(p["x"] <= 300 and p["x"] + p["w"] >= 440 for p in parts), parts


def test_marks_that_stand_alone_are_not_taken_for_a_row_of_letters():
    cv2 = pytest.importorskip("cv2")
    page = np.full((700, 800), 250, np.uint8)
    for x, y in ((40, 40), (700, 60), (60, 620), (690, 600), (360, 340)):
        cv2.rectangle(page, (x, y), (x + 14, y + 14), 40, -1)
    assert scanlate_regions._in_a_row(*_stats_of(page)) == []


def _stats_of(page):
    cv2 = pytest.importorskip("cv2")
    _, _, stats, _ = cv2.connectedComponentsWithStats((page < 150).astype(np.uint8), connectivity=8)
    return stats, list(range(1, len(stats)))


class TestKatakanaEffects:
    @pytest.mark.parametrize("text,becomes", [
        ("キュルルル・", "sfx"),
        ("ゴゴゴゴ", "sfx"),
        ("ドン！", "bubble"),
        ("アメリカ", "bubble"),
        ("ルルル、行こう", "bubble"),
        ("もしかして", "bubble"),
    ])
    def test_only_a_stretched_katakana_effect_is_marked(self, text, becomes):
        region = {"kind": "bubble", "source_text": text}
        scanlate_regions.flag_katakana_effects([region])
        assert region["kind"] == becomes

    def test_a_region_the_person_included_is_left_alone(self):
        region = {"kind": "bubble", "source_text": "ゴゴゴ", "include_sfx": True}
        assert scanlate_regions.flag_katakana_effects([region]) == 0


class TestKanaOnThePage:
    """On a 1000 x 1000 px page, where a box over 173 px square is larger than a translated effect may be."""

    @staticmethod
    def _flagged(*texts, side=250, **kw):
        regions = [{"kind": "bubble", "kind_rule": "light", "detector_labels": ("text_free",), "source_text": text,
                    "skip": False, "x": 300 * i, "y": 0, "w": side, "h": side, **kw} for i, text in enumerate(texts)]
        scanlate_regions.flag_kana_on_the_page(regions, 1000 * 1000)
        return [(r["kind"], r["skip"]) for r in regions]

    def test_a_large_word_in_kana_outside_the_balloons_is_a_sound_effect(self):
        assert self._flagged("バビュン") == [("sfx", False)]

    @pytest.mark.parametrize("kind_rule", ["blends", "fallback"])
    def test_a_small_word_in_kana_on_the_art_is_a_sound_effect(self, kind_rule):
        assert self._flagged("ガタッ", side=60, kind_rule=kind_rule, kind="sign") == [("sfx", False)]

    @pytest.mark.parametrize("text,changed", [
        ("ばっさり", {"side": 60}),                           # a small word beside a figure can be speech
        ("本当に?", {}),                                      # so can anything with kanji
        ("こんにちは", {"kind_rule": "detector"}),
        ("バビュン", {"detector_labels": ()}),                # a finder that doesn't tell balloons from the rest
        ("バビュン", {"detector_labels": ("text_bubble",)}),  # a balloon it isn't sure of
        ("やめてええ", {}),                                    # a cry
        ("バビュン", {"include_sfx": True}),
    ])
    def test_what_can_be_speech_stays_as_it_is(self, text, changed):
        assert self._flagged(text, **changed) == [("bubble", False)]

    @pytest.mark.parametrize("held,left_as_drawn", [("りま", True), ("ごめんなさいもうしない", False)])
    def test_a_single_kana_stays_as_drawn_with_the_word_round_it_but_not_with_a_whole_line(self, held, left_as_drawn):
        assert self._flagged("あ", side=60) == [("sign", True)]
        loose = {"kind": "bubble", "kind_rule": "light", "detector_labels": ("text_free",), "skip": False}
        word = {**loose, "source_text": held, "x": 0, "y": 0, "w": 200, "h": 100}
        single = {**loose, "source_text": "ま", "x": 80, "y": 20, "w": 30, "h": 30}
        scanlate_regions.flag_kana_on_the_page([word, single], 1000 * 1000)
        assert single["skip"] and word["skip"] is left_as_drawn

    def test_the_same_kana_all_over_the_page_is_a_shout(self):
        assert self._flagged("わ", "わ", "わ", side=60) == [("bubble", False)] * 3

    @pytest.mark.parametrize("side,label,kind", [
        (170, "text_free", "sfx"),
        (100, "text_free", "bubble"),    # small enough to be erased cleanly
        (170, "text_bubble", "bubble"),  # a laugh in a pale balloon
    ])
    def test_one_kana_over_and_over_in_large_letters_is_left_as_drawn(self, side, label, kind):
        assert self._flagged("ははは", side=side, detector_label=label, detector_labels=(label, "text_bubble")) == [
            (kind, False)]

    @pytest.mark.parametrize("side,left_as_drawn", [(150, True), (100, False)])
    def test_a_short_sound_word_in_large_letters_is_not_erased(self, side, left_as_drawn):
        word = {"kind": "sfx", "source_text": "ザッ", "x": 0, "y": 0, "w": side, "h": side}
        scanlate_regions.include_small_sfx([word], 1000 * 1000)
        assert word.get("include_sfx", False) is not left_as_drawn

    def test_a_kana_word_among_letters_strewn_over_the_picture_is_left_as_drawn(self):
        loose = {"kind": "bubble", "kind_rule": "light", "detector_labels": ("text_free",), "skip": False}
        word = {**loose, "source_text": "ひくの6", "x": 200, "y": 200, "w": 90, "h": 90}
        speech = {**loose, "source_text": "ねぇ", "x": 700, "y": 700, "w": 70, "h": 70}
        letters = [{**loose, "source_text": text, "x": x, "y": y, "w": 30, "h": 30}
                   for text, x, y in (("か", 150, 150), ("す", 320, 210), ("け", 180, 330))]
        regions = [word, speech, *letters]
        scanlate_regions.flag_kana_on_the_page(regions, 1000 * 1000)
        assert scanlate_regions.flag_scattered_kana(regions, np.full((1000, 1000), 255, np.uint8)) == 1
        assert word["skip"] and not speech["skip"]

    @pytest.mark.parametrize("gap", [True, False])
    def test_a_kana_box_over_the_gap_between_two_panels_is_left_as_drawn(self, gap):
        gray = np.full((1000, 1000), 255, np.uint8)
        gray[:600, 500:502] = 0
        if gap:
            gray[:600, 508:510] = 0
        loose = {"kind": "bubble", "kind_rule": "light", "detector_labels": ("text_free", "text_bubble"), "skip": False}
        across = {**loose, "source_text": "りきぁくや", "x": 400, "y": 100, "w": 200, "h": 150}
        beside = {**loose, "source_text": "そるゆん", "x": 400, "y": 240, "w": 90, "h": 100}
        line = {**loose, "source_text": "本当に", "x": 400, "y": 500, "w": 200, "h": 80}
        scanlate_regions.flag_scattered_kana([across, beside, line], gray)
        assert [r["skip"] for r in (across, beside, line)] == [gap, gap, False]

    @pytest.mark.parametrize("text,w,kind", [
        ("ウウウウン", 400, "sfx"),
        ("1チ7チ7パチ7パチ", 420, "sfx"),   # its strokes read as digits
        ("デテレーン", 190, "caption"),    # small enough to be translated
        ("立入禁止", 400, "caption"),
        ("やめてええ", 400, "caption"),
    ])
    def test_large_katakana_read_off_the_art_is_a_sound_effect(self, text, w, kind):
        caption = {"kind": "caption", "source_text": text, "x": 0, "y": 0, "w": w, "h": 100}
        scanlate_regions.flag_kana_captions([caption], 1000 * 1000)
        assert caption["kind"] == kind

    def test_a_mark_in_the_corner_of_the_page_is_no_sound_effect(self):
        mark = {"kind": "sign", "kind_rule": "blends", "detector_labels": ("text_free",), "source_text": "コミ",
                "skip": False, "x": 968, "y": 978, "w": 30, "h": 20}
        scanlate._post_classify_flags([mark], "ja", [], np.zeros((1000, 1000), np.uint8))
        assert mark["skip"] and mark["kind"] == "sign"


def test_a_block_cut_from_a_frame_that_reads_as_nothing_is_not_a_region(tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    page = _glyph_page([(60, 60), (420, 480)])
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, page)
    monkeypatch.setattr(scanlate, "detect_bubbles",
                        lambda p, backend="auto", **kw: [{"x": 0, "y": 0, "w": 800, "h": 700}])
    monkeypatch.setattr(scanlate, "ocr_box_region",
                        lambda p, b, *a, **kw: "こんにちは" if b["x"] < 200 else "")
    bubbles, _ = scanlate.detect_and_ocr_page(path, "ja")
    assert [b["source_text"] for b in bubbles] == ["こんにちは"]


def test_a_box_that_was_not_split_keeps_its_empty_region_for_hand_entry(tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, _glyph_page([(300, 300)]))
    # Labelled, because the blocks standing in for letters would not pass a guess's look at its lettering.
    monkeypatch.setattr(scanlate, "detect_bubbles",
                        lambda p, backend="auto", **kw: [{"x": 0, "y": 0, "w": 800, "h": 700, "label": "bubble", "confidence": 0.9}])
    monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **kw: "")
    bubbles, _ = scanlate.detect_and_ocr_page(path, "ja")
    assert len(bubbles) == 1


def _ground(cv2, name, w=220, h=120):
    page = np.full((h, w), 235, np.uint8)
    if name == "hatched":
        for x in range(-h, w, 9):
            cv2.line(page, (x, h), (x + h, 0), 90, 1)
    elif name == "toned":
        page[::4, ::4] = page[1::4, ::4] = page[::4, 1::4] = page[1::4, 1::4] = 120
    elif name == "dark":
        page[:] = 40
    return page


def _with_letters(cv2, text, size, ground, margin=8):
    from PIL import Image, ImageDraw, ImageFont

    from tools.scanlate_bench import BUNDLED_FONT
    font = ImageFont.truetype(str(BUNDLED_FONT), size)
    left, top, right, bottom = font.getbbox(text)
    image = Image.fromarray(_ground(cv2, ground, right - left + 2 * margin, bottom - top + 2 * margin))
    ImageDraw.Draw(image).text((margin - left, margin - top), text, font=font, fill=235 if ground == "dark" else 15)
    return np.asarray(image)


def _whole(page):
    return {"x": 0, "y": 0, "w": page.shape[1], "h": page.shape[0]}


def _drawing(cv2, name):
    page = _ground(cv2, "hatched" if name == "hatching" else "flat")
    if name == "shadow":
        cv2.ellipse(page, (110, 60), (80, 40), 10, 0, 360, 60, -1)
    elif name == "speed lines":
        for y in range(8, 118, 11):
            cv2.line(page, (4, y), (216, y + 3), 30, 2)
    return page


@pytest.mark.parametrize("ground", ["flat", "hatched", "toned", "dark"])
@pytest.mark.parametrize("text, size", [("です", 60), ("行", 80), ("い", 60), ("아", 70), ("もう行くよ", 22)])
def test_lettering_on_the_art_is_always_worth_reading(cv2, text, size, ground):
    page = _with_letters(cv2, text, size, ground)
    assert scanlate_text_gate.looks_like_text(page, _whole(page))


def test_a_letter_of_two_straight_strokes_is_worth_reading(cv2):
    page = _ground(cv2, "flat", 80, 80)      # a リ, which the bundled font has no glyph for
    cv2.line(page, (25, 15), (25, 45), 15, 6)
    cv2.line(page, (55, 15), (48, 65), 15, 6)
    assert scanlate_text_gate.looks_like_text(page, _whole(page))


def test_a_letter_alone_in_a_box_far_bigger_than_it_is_worth_reading(cv2):
    page = _with_letters(cv2, "い", 60, "hatched", margin=60)
    assert scanlate_text_gate.looks_like_text(page, _whole(page))


@pytest.mark.parametrize("name", ["bare paper", "hatching", "shadow", "speed lines"])
def test_a_drawing_is_not_taken_for_lettering(cv2, name):
    page = _drawing(cv2, name)
    assert not scanlate_text_gate.looks_like_text(page, _whole(page))


def test_an_effect_of_straight_strokes_only_is_worth_reading(cv2):
    page = _ground(cv2, "flat", 260, 100)      # ハハハ, which the bundled font has no glyphs for
    for x in (30, 105, 180):
        cv2.line(page, (x + 14, 20), (x, 75), 15, 8)
        cv2.line(page, (x + 32, 20), (x + 48, 75), 15, 8)
    assert scanlate_text_gate.looks_like_text(page, _whole(page))


@pytest.mark.parametrize("label, score, read", [
    ("text_free", 0.4, ["sign"]), ("text_free", 0.7, ["sign", "drawing"]), ("bubble", 0.7, ["sign", "drawing"])])
def test_only_a_guessed_area_with_no_lettering_is_left_out_before_it_is_read(
        tmp_path, monkeypatch, cv2, label, score, read):
    page = np.full((600, 800), 235, np.uint8)
    word = _with_letters(cv2, "です", 60, "flat")
    page[60:60 + word.shape[0], 60:60 + word.shape[1]], page[400:520, 500:720] = word, _drawing(cv2, "hatching")
    path = _write(tmp_path / "p.png", (page * 0.6).astype(np.uint8))   # on grey: a light box reads as a balloon
    monkeypatch.setattr(scanlate, "detect_bubbles", lambda p, backend="auto", **kw: [
        {"x": 60, "y": 60, "w": word.shape[1], "h": word.shape[0], "label": "text_free", "confidence": 0.4},
        {"x": 500, "y": 400, "w": 220, "h": 120, "label": label, "confidence": score}])
    sent = []
    monkeypatch.setattr(scanlate, "ocr_box_region",
                        lambda p, b, *a, **kw: sent.append("sign" if b["x"] < 300 else "drawing") or "です")
    bubbles, notes = scanlate.detect_and_ocr_page(path, "ja")
    assert sorted(set(sent)) == sorted(read) and len(bubbles) == len(read)
    assert [b["reading_order"] for b in bubbles] == list(range(len(read)))
    assert (("info", "Left out 1 area that does not look like text.") in notes) == (len(read) == 1)


@pytest.mark.parametrize("kind, face", [
    ("bubble", "bold"), ("thought", "regular"), ("narration", "bold"),
    ("sign", "handwritten"), ("sfx", "handwritten"),
])
def test_a_balloons_kind_sets_its_face_and_art_lettering_keeps_its_guess(tmp_path, monkeypatch, kind, face):
    """Furigana makes a balloon's glyph heights vary, which the style guess reads as handwriting;
    a page's balloons then swapped between two faces."""
    cv2 = pytest.importorskip("cv2")
    path = str(tmp_path / "p.png")
    cv2.imwrite(path, _glyph_page([(300, 300)]))
    monkeypatch.setattr(scanlate, "detect_bubbles",
                        lambda p, backend="auto", **kw: [{"x": 0, "y": 0, "w": 800, "h": 700}])

    class _Region:
        def to_bubble(self):
            return {"x": 0, "y": 0, "w": 800, "h": 700, "kind": kind, "language": "ja"}
    monkeypatch.setattr(scanlate, "analyze_page_regions", lambda *a, **kw: [_Region()])
    monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **kw: "見えない")
    monkeypatch.setattr(scanlate, "sample_text_style",
                        lambda *a, **kw: {"suggested_style": "handwritten", "irregular": True})
    bubbles, _ = scanlate.detect_and_ocr_page(path, "ja")
    assert [b["font_category"] for b in bubbles] == [face]


def _two_lobe_balloon():
    """One speech balloon drawn as two overlapping lobes, three lines of lettering in each, at the
    size and position of a real Naver page where the detector gave the pair a single region."""
    cv2 = pytest.importorskip("cv2")
    page = np.full((900, 690), 245, np.uint8)
    for center, axes in (((220, 500), (175, 130)), ((430, 690), (170, 140))):
        cv2.ellipse(page, center, axes, 0, 0, 360, 255, -1)
        cv2.ellipse(page, center, axes, 0, 0, 360, 0, 3)
    first = [(103, 458, 8), (165, 503, 4), (128, 550, 6)]
    second = [(395, 640, 4), (330, 690, 7), (325, 735, 7)]
    for left, top, glyphs in first + second:
        for k in range(glyphs):
            cv2.rectangle(page, (left + k * 31, top), (left + k * 31 + 24, top + 34), 30, -1)
    return page


def test_a_two_lobe_balloon_becomes_one_region_per_lobe():
    page = _two_lobe_balloon()
    box = {"x": 41, "y": 339, "w": 570, "h": 514, "kind": "bubble"}
    parts = scanlate_regions.split_separate_lettering(page, box)
    assert len(parts) == 2
    upper, lower = sorted(parts, key=lambda p: p["y"])

    def holds(part, left, top, right, bottom):
        return (part["x"] <= left and part["y"] <= top and part["x"] + part["w"] >= right
                and part["y"] + part["h"] >= bottom)

    assert holds(upper, 103, 458, 340, 584) and holds(lower, 325, 640, 551, 769)
    assert not holds(upper, 325, 640, 551, 769) and not holds(lower, 103, 458, 340, 584)
    assert all(p["kind"] == "bubble" for p in parts)


def test_tall_balloon_of_vertical_lettering_stays_one_region():
    cv2 = pytest.importorskip("cv2")
    page = np.full((1000, 450), 70, np.uint8)
    cv2.ellipse(page, (225, 500), (215, 480), 0, 0, 360, 0, -1)
    cv2.ellipse(page, (225, 500), (211, 476), 0, 0, 360, 250, -1)
    # Two columns of characters with a long gap inside each.
    for left in (170, 250):
        for top, count in ((120, 5), (560, 7)):
            for k in range(count):
                cv2.rectangle(page, (left, top + k * 45), (left + 24, top + k * 45 + 30), 40, -1)
    box = {"x": 0, "y": 0, "w": 450, "h": 1000}
    assert scanlate_regions.split_separate_lettering(page, box) == [box]


def _line_over_specks():
    """One line whose left letters are thin strokes (they fail the glyph test, as
    letters on a noisy cloud do), compact letters on its right, and compact specks
    well below it: the split cuts the line where its compact letters start."""
    cv2 = pytest.importorskip("cv2")
    page = np.full((400, 520), 245, np.uint8)
    for k in range(4):
        x = 60 + k * 40
        cv2.line(page, (x, 150), (x + 25, 150), 30, 2)
        cv2.line(page, (x + 25, 150), (x + 25, 185), 30, 2)
    for k in range(4):
        cv2.rectangle(page, (240 + k * 30, 160), (256 + k * 30, 176), 30, -1)
        cv2.rectangle(page, (300 + k * 26, 300), (316 + k * 26, 316), 30, -1)
    return page, {"x": 0, "y": 0, "w": 520, "h": 400, "kind": "bubble"}


def test_a_split_piece_takes_in_the_whole_text_box_it_cuts():
    page, box = _line_over_specks()
    assert min(p["x"] for p in scanlate_regions.split_separate_lettering(page, box)) > 200
    line = {"x": 55, "y": 145, "w": 320, "h": 45}
    parts = scanlate_regions.split_separate_lettering(page, dict(box, text_boxes=[line]))
    assert len(parts) == 2
    upper = min(parts, key=lambda p: p["y"])
    assert upper["x"] <= 55 and upper["x"] + upper["w"] >= 375
    assert upper["y"] <= 145 and upper["y"] + upper["h"] >= 190


def test_a_split_piece_grows_only_as_far_as_the_text_box():
    # Grown further, the erase reached the specks round the line on a noisy
    # cloud and left a grey patch beside the English.
    page, box = _line_over_specks()
    line = {"x": 55, "y": 145, "w": 320, "h": 45}
    parts = scanlate_regions.split_separate_lettering(page, dict(box, text_boxes=[line]))
    assert min(p["x"] for p in parts) == 55


def test_a_text_box_shared_by_two_pieces_is_left_split():
    page, box = _line_over_specks()
    both = {"x": 230, "y": 150, "w": 180, "h": 180}
    parts = scanlate_regions.split_separate_lettering(page, dict(box, text_boxes=[both]))
    assert sorted((p["x"], p["y"]) for p in parts) == sorted(
        (p["x"], p["y"]) for p in scanlate_regions.split_separate_lettering(page, box))


def _caption_page(stamp: bool):
    """Pale frame with a dark lettering block left of centre and, optionally,
    a faint watermark stamp near the right end of the box."""
    page = np.full((200, 700), 235, np.uint8)
    for row in range(40, 160, 30):
        page[row:row + 18, 40:420] = 40
    if stamp:
        page[80:100, 500:640] = 120
    return page


def test_caption_box_over_a_watermark_is_cut_to_the_lettering():
    box = {"x": 0, "y": 20, "w": 700, "h": 160}
    out = scanlate_regions.trim_to_lettering(_caption_page(stamp=True), box)
    assert out["x"] == 0 and 455 <= out["w"] <= 465
    assert (out["y"], out["h"]) == (20, 160)


def test_centred_caption_box_is_left_alone():
    page = _caption_page(stamp=False)
    box = {"x": 0, "y": 20, "w": 460, "h": 160}
    assert scanlate_regions.trim_to_lettering(page, box) == box


class TestKoreanEffectsStayEffects:
    @pytest.mark.parametrize("text", ["와다다다", "우다다다", "쿵 쾅", "우르릉 쾅", "쿠구구"])
    def test_repeated_syllable_and_two_word_effects_stay(self, text):
        region = {"kind": "sfx", "source_text": text}
        assert scanlate_regions.reclassify_wordy_sfx([region]) == 0


def _dark_balloon_page(cv2):
    """A flat dark balloon with pale paper round it and two blocks of white glyphs."""
    page = np.full((1000, 1000), 235, np.uint8)
    cv2.rectangle(page, (30, 40), (370, 360), 105, -1)
    for top in (110, 270):
        for left in range(60, 330, 30):
            cv2.rectangle(page, (left, top), (left + 20, top + 30), 255, -1)
            cv2.rectangle(page, (left + 5, top + 8), (left + 15, top + 22), 105, -1)
    return page


def test_dark_balloon_is_one_region_not_split_into_blocks(cv2):
    page = _dark_balloon_page(cv2)
    box = {"x": 20, "y": 30, "w": 360, "h": 340}
    assert scanlate_regions.split_separate_lettering(page, box) == [box]


def test_flat_dark_balloon_with_white_lettering_is_read_as_a_balloon(cv2):
    page = _dark_balloon_page(cv2)
    assert scanlate_balloons.is_flat_dark_balloon(page[30:370, 20:380])
    rng = np.random.default_rng(1)
    art = rng.integers(0, 120, (340, 360), dtype=np.uint8)
    art[100:130, 100:300] = 255
    assert not scanlate_balloons.is_flat_dark_balloon(art)
    assert not scanlate_balloons.is_flat_dark_balloon(np.full((340, 360), 235, np.uint8))


def test_toned_balloon_with_black_lettering_is_not_a_dark_balloon(cv2):
    toned = np.full((340, 360), 112, np.uint8)
    toned[100:130, 60:300] = 10
    assert not scanlate_balloons.is_flat_dark_balloon(toned)


def test_white_lettering_on_a_black_panel_is_not_classed_as_a_balloon(cv2):
    page = np.full((1000, 1000), 15, np.uint8)
    for left in range(60, 330, 30):
        cv2.rectangle(page, (left, 110), (left + 20, 140), 255, -1)
        cv2.rectangle(page, (left, 200), (left + 20, 230), 255, -1)
    kinds = scanlate_balloons.classify_text_regions("", [{"x": 20, "y": 30, "w": 360, "h": 340}], image=cv2.cvtColor(page, cv2.COLOR_GRAY2BGR))
    assert kinds[0]["kind"] != "bubble"


def test_text_is_white_on_a_flat_dark_balloon_and_black_on_a_toned_one(cv2):
    from PIL import Image
    from scanlate.scanlate_ink import _text_fill
    box = {"x": 20, "y": 30, "w": 360, "h": 340}
    dark = Image.fromarray(_dark_balloon_page(cv2)).convert("RGB")
    assert _text_fill(dark, box) == (255, 255, 255)
    toned = np.full((1000, 1000), 235, np.uint8)
    toned[30:370, 20:380] = 112
    toned[100:130, 60:300] = 10
    assert _text_fill(Image.fromarray(toned).convert("RGB"), box) == (0, 0, 0)


def test_a_balloon_of_three_lines_of_big_letters_stays_one_region(cv2):
    # Letters a sixth of the box's side were over the glyph size, so only their stray strokes
    # counted and one balloon was cut into five pieces, each translated apart.
    page = np.full((400, 600), 255, np.uint8)
    cv2.ellipse(page, (300, 200), (290, 190), 0, 0, 360, 0, 3)
    for row in range(3):
        for col in range(7):
            x, y = 110 + col * 56, 110 + row * 66
            cv2.rectangle(page, (x, y), (x + 48, y + 52), 30, 4)
            cv2.line(page, (x, y + 26), (x + 48, y + 26), 30, 4)
    for comma in ((512, 152), (512, 284), (94, 216)):   # small marks far apart
        cv2.circle(page, comma, 7, 30, -1)
    box = {"x": 0, "y": 0, "w": 600, "h": 400}
    assert scanlate_regions.split_separate_lettering(page, box) == [box]


def _three_lines_of_big_letters(cv2, ground, glow, outline_gap=None, note=False):
    page = np.full((400, 600), ground, np.uint8)
    if outline_gap is not None:     # a white balloon on grey, its outline this close to the letters
        cv2.rectangle(page, (110 - outline_gap, 110 - outline_gap), (494 + outline_gap, 294 + outline_gap), 255, -1)
        cv2.rectangle(page, (110 - outline_gap, 110 - outline_gap), (494 + outline_gap, 294 + outline_gap), 0, 3)
    for row in range(3):
        for col in range(7):
            x, y = 110 + col * 56, 110 + row * 66
            for colour, width in ((255, 10), (30, 4)) if glow else ((30, 4),):
                cv2.rectangle(page, (x, y), (x + 48, y + 52), colour, width)
                cv2.line(page, (x, y + 26), (x + 48, y + 26), colour, width)
    if note:                        # a small line of lettering of its own in the corner
        for col in range(5):
            cv2.rectangle(page, (20 + col * 16, 360), (32 + col * 16, 374), 30, 2)
    return page


def test_big_letters_glowing_on_a_tinted_frame_do_not_count_as_a_balloons_letters(cv2):
    # A narration in a lace frame, black letters with a white glow on pink, counted as a balloon's
    # big letters: the frame was kept whole as one balloon, erased and lettered huge, where the
    # caption pass reads the narration as the line it is.
    box = {"x": 0, "y": 0, "w": 600, "h": 400}
    plain = _three_lines_of_big_letters(cv2, 255, glow=False, note=True)
    assert len(scanlate_regions.split_separate_lettering(plain, box)) == 2
    glowing = _three_lines_of_big_letters(cv2, 230, glow=True, note=True)
    assert scanlate_regions.split_separate_lettering(glowing, box) == [box]


def test_a_white_balloon_tight_round_big_letters_on_grey_is_not_taken_for_glow(cv2):
    # Past the outline lies other, darker paper; the letters still count as the balloon's.
    page = _three_lines_of_big_letters(cv2, 225, glow=False, outline_gap=10, note=True)
    box = {"x": 0, "y": 0, "w": 600, "h": 400}
    assert len(scanlate_regions.split_separate_lettering(page, box)) == 2


class TestSiblingSoundEffects:
    def _box(self, x, kind, text="点赞", w=142, h=248, y=1203):
        return {"x": x, "y": y, "w": w, "h": h, "kind": kind, "source_text": text, "include_sfx": False}

    def test_a_speech_box_in_a_row_of_identical_effect_ribbons_is_page_furniture(self):
        # Replaces join_sibling_sfx: the whole row is left as drawn, not just relabelled.
        from scanlate.scanlate_regions import flag_furniture_rows
        regions = [self._box(160, "sfx"), self._box(480, "sfx", "收藏"), self._box(799, "bubble", "评论", w=144, h=252)]
        assert flag_furniture_rows(regions) == 3
        assert {(r["kind"], r["kind_rule"]) for r in regions} == {("sign", "furniture_row")}

    def test_a_balloon_of_another_size_or_a_long_line_is_not_furniture(self):
        from scanlate.scanlate_regions import flag_furniture_rows
        regions = [self._box(160, "sfx"), self._box(480, "bubble", w=300, h=120),
                   self._box(799, "bubble", "这是一句很长的话要说完而且还没有说完", w=142)]
        assert flag_furniture_rows(regions) == 0

    def test_display_size_sound_effects_are_not_auto_included_but_small_ones_are(self):
        from scanlate.scanlate_regions import include_small_sfx
        regions = [self._box(0, "sfx", w=100, h=100), self._box(0, "sfx", w=900, h=600), self._box(0, "bubble")]
        assert include_small_sfx(regions, 1000 * 1400) == 1
        assert [r["include_sfx"] for r in regions] == [True, False, False]


class TestReadAgainFragments:
    def _r(self, x, y, w, h, text, kind="bubble"):
        return {"x": x, "y": y, "w": w, "h": h, "source_text": text, "kind": kind}

    def test_a_line_read_again_inside_its_balloon_is_dropped(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        regions = [self._r(563, 742, 474, 257, "A B\nC D"), self._r(627, 802, 282, 77, "AB")]
        assert drop_read_again_fragments(regions) == 1
        assert [r["source_text"] for r in regions] == ["A B\nC D"]

    def test_another_balloon_inside_the_box_stays(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        regions = [self._r(563, 742, 474, 257, "A B\nC D"), self._r(627, 802, 282, 77, "XY")]
        assert drop_read_again_fragments(regions) == 0
        assert len(regions) == 2

    def test_a_line_half_outside_its_balloon_box_is_dropped_too(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        regions = [self._r(0, 1330, 560, 280, "A B\nC D"), self._r(400, 1400, 281, 164, "CD")]
        assert drop_read_again_fragments(regions) == 1

    def test_a_balloon_boxed_twice_with_the_second_box_over_only_part_of_it_keeps_the_whole_line(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        whole = self._r(438, 0, 326, 211, "既然碰巧粉丝\n也在桐城，\n不如……")
        half = self._r(384, 109, 380, 199, "也在桐城，\n不如……")
        assert half["w"] * half["h"] > whole["w"] * whole["h"]
        regions = [whole, half]
        assert drop_read_again_fragments(regions) == 1
        assert regions == [whole]

    def test_two_balloons_that_overlap_a_little_stay_whatever_they_repeat(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        long_line = self._r(100, 100, 400, 200, "不，我不会的")
        for text, x in (("不会", 420), ("我不会的", 420), ("我不会的", 440)):
            reply = self._r(x, 250, 300, 200, text)
            regions = [long_line, reply]
            assert drop_read_again_fragments(regions) == 0, (text, x)
            assert len(regions) == 2

    def test_a_refrain_a_middle_piece_and_a_box_just_under_the_limit_stay(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        line = "我不知道你在说什么吧"
        for whole_text, part_text, y in (("哈哈哈哈哈哈", "哈哈哈哈", 100),   # a refrain, not a half read
                                         (line, "知道你在", 100),               # a middle piece, not a head or tail
                                         (line, "我不知道你", 250)):            # a quarter of its box inside
            regions = [self._r(100, 100, 400, 200, whole_text), self._r(100, y, 400, 200, part_text)]
            assert drop_read_again_fragments(regions) == 0, part_text

    def test_a_head_of_the_line_in_a_box_over_a_third_inside_is_the_same_balloon_boxed_twice(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        regions = [self._r(100, 100, 400, 200, "我不知道你在说什么吧"), self._r(100, 220, 400, 200, "我不知道你")]
        assert drop_read_again_fragments(regions) == 1

    def test_a_balloon_that_is_the_head_of_a_sign_box_covering_it_is_the_same_caption_boxed_twice(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        sign = self._r(302, 0, 371, 405, "南默无情，\n观者", kind="sign")
        balloon = self._r(313, 6, 359, 144, "南默无情，")
        regions = [sign, balloon]
        assert drop_read_again_fragments(regions) == 1
        assert regions == [sign]

    def test_a_title_a_sound_word_or_a_sign_that_does_not_cover_the_balloon_leaves_both(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        balloon = self._r(313, 6, 359, 144, "南默无情，")
        for other in (self._r(700, 6, 300, 400, "南默无情，\n观者", kind="sign"),     # beside it
                      self._r(313, 90, 359, 300, "南默无情，\n观者", kind="sign"),    # covers a third of it
                      self._r(302, 0, 371, 405, "南默无情，\n观者", kind="sfx"),      # a sound word
                      self._r(302, 0, 371, 405, "南默无情，\n观者", kind="title")):
            regions = [dict(other), dict(balloon)]
            assert drop_read_again_fragments(regions) == 0, other["kind"]

    def test_a_short_reply_repeating_a_word_is_never_a_half_read_balloon(self):
        from scanlate.scanlate_regions import drop_read_again_fragments
        for share_x in (200, 300, 380):
            regions = [self._r(100, 100, 400, 200, "No, I won't"), self._r(share_x, 100, 400, 200, "No")]
            assert drop_read_again_fragments(regions) == 0


class TestOutlinelessGuesses:
    """Unsure ML boxes, decided in classify_text_regions (rule unsure_no_balloon)."""

    def _page(self):
        cv2 = pytest.importorskip("cv2")
        page = np.full((300, 400), 120, np.uint8)               # grey art
        cv2.ellipse(page, (290, 150), (80, 60), 0, 0, 360, 0, -1)
        cv2.ellipse(page, (290, 150), (76, 56), 0, 0, 360, 255, -1)   # an outlined balloon
        return cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)

    def _region(self, box):
        return scanlate_balloons.classify_text_regions("", [box], image=self._page())[0]

    def test_an_unsure_box_on_a_pale_object_without_an_outline_is_left_as_drawn(self):
        page = self._page()
        rng = np.random.default_rng(0)
        page[60:220, 10:150] = rng.integers(150, 256, (160, 140, 1))   # a pale, textured object, no outline
        page[115:135, 40:110] = 30                                     # lettering on it (a tag read as kana)
        box = {"x": 30, "y": 100, "w": 90, "h": 50, "label": "text_free", "confidence": 0.4}
        region = scanlate_balloons.classify_text_regions("", [box], image=page)[0]
        assert (region["kind"], region["kind_rule"], region["skip"]) == ("sign", "unsure_no_balloon", True)
        sure = scanlate_balloons.classify_text_regions("", [dict(box, confidence=0.9)], image=page)[0]
        assert sure["kind"] == "bubble" and not sure.get("skip")

    def test_the_left_as_drawn_choice_survives_reading_the_page(self, tmp_path, monkeypatch):
        cv2 = pytest.importorskip("cv2")
        page = self._page()
        rng = np.random.default_rng(0)
        page[60:220, 10:150] = rng.integers(150, 256, (160, 140, 1))
        page[115:135, 40:110] = 30
        path = tmp_path / "p.png"
        cv2.imwrite(str(path), page)
        box = {"x": 30, "y": 100, "w": 90, "h": 50, "label": "text_free", "confidence": 0.4}
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [dict(box)])
        monkeypatch.setattr(scanlate, "_ocr_scored", lambda *a, **k: "ギルド")
        bubbles, _ = scanlate.detect_and_ocr_page(str(path), "ja")
        assert [(b["kind_rule"], b["skip"]) for b in bubbles] == [("unsure_no_balloon", True)]

    def test_an_unsure_box_in_a_balloon_and_a_sure_box_on_art_stay(self):
        inside = self._region({"x": 240, "y": 120, "w": 100, "h": 60, "label": "text_free", "confidence": 0.4})
        sure = self._region({"x": 20, "y": 90, "w": 100, "h": 80, "label": "text_free", "confidence": 0.9})
        assert inside["kind"] == "bubble" and not inside.get("skip")
        assert not sure.get("skip")

def _burst_balloon_on_hatching(cv2):
    """A star-shaped balloon (light, black outline) on hatched art: its points leave art in the corners
    of its box, so the box is mostly not light. Box (100, 100, 300, 300) on a 600x900 page."""
    page = np.full((900, 600), 255, np.uint8)
    for y in range(0, 900, 4):
        page[y:y + 3, :] = 30
    points = []
    for k in range(24):
        angle, radius = np.pi * k / 12, (150 if k % 2 == 0 else 85)
        points.append((int(250 + radius * np.cos(angle)), int(250 + radius * np.sin(angle))))
    points = np.array(points)
    cv2.fillPoly(page, [points], 255)
    cv2.polylines(page, [points], True, 0, 3)
    for row in range(3):
        page[220 + row * 22:232 + row * 22, 200:300] = 20
    return page


class TestDetectorBalloonLabel:
    BURST_BOX = {"x": 100, "y": 100, "w": 300, "h": 300}

    def _kind(self, cv2, page, box):
        img = cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)
        return scanlate_balloons.classify_text_regions("", [box], image=img)[0]

    def test_a_box_the_detector_calls_a_balloon_stays_one_on_dark_busy_art(self, cv2):
        page = np.full((900, 600), 255, np.uint8)
        for y in range(0, 900, 4):
            page[y:y + 3, :] = 30                       # dark and busy: the pixel rules say effect
        for label in ("bubble", "text_bubble"):
            region = self._kind(cv2, page, dict(self.BURST_BOX, label=label, confidence=0.9))
            assert (region["kind"], region["kind_rule"]) == ("bubble", "detector")
        assert self._kind(cv2, page, dict(self.BURST_BOX, label="text_free"))["kind"] != "bubble"

    def test_an_unsure_balloon_label_keeps_the_pixel_rules_kind(self, cv2):
        page = np.full((900, 600), 255, np.uint8)
        for y in range(0, 900, 4):
            page[y:y + 3, :] = 30
        region = self._kind(cv2, page, dict(self.BURST_BOX, label="bubble", confidence=0.32))
        assert region["kind_rule"] != "detector" and region["kind"] != "bubble"

    def test_a_burst_balloon_without_a_label_is_a_balloon_by_its_outline(self, cv2):
        region = self._kind(cv2, _burst_balloon_on_hatching(cv2), dict(self.BURST_BOX))
        assert (region["kind"], region["kind_rule"]) == ("bubble", "burst")

    def test_a_big_balloon_the_detector_names_is_not_turned_into_a_sign(self, cv2):
        page = np.full((400, 400), 255, np.uint8)
        whole = {"x": 0, "y": 0, "w": 380, "h": 380}
        assert self._kind(cv2, page, dict(whole, label="bubble", confidence=0.9))["kind"] == "bubble"
        assert self._kind(cv2, page, dict(whole))["kind_rule"] == "too_large"

    def test_a_wide_light_edge_box_the_detector_calls_a_balloon_is_a_balloon_not_a_caption(self, cv2):
        page = np.full((900, 600), 255, np.uint8)
        region = self._kind(cv2, page, {"x": 0, "y": 10, "w": 400, "h": 60, "label": "bubble", "confidence": 0.9})
        assert (region["kind"], region["kind_rule"]) == ("bubble", "detector")

    def test_lettering_the_detector_called_free_in_a_balloon_shaped_box_is_not_trusted(self, cv2):
        page = np.full((900, 600), 255, np.uint8)
        for y in range(0, 900, 4):
            page[y:y + 3, :] = 30
        ribbon = dict(self.BURST_BOX, label="bubble", confidence=0.9, member_labels=("bubble", "text_free"))
        assert self._kind(cv2, page, ribbon)["kind_rule"] != "detector"
        inside = dict(ribbon, member_labels=("bubble", "text_free", "text_bubble"))
        assert self._kind(cv2, page, inside)["kind_rule"] == "detector"

    def test_the_rule_and_the_detector_classes_reach_the_saved_region(self, cv2):
        page = np.full((900, 600), 255, np.uint8)
        for y in range(0, 900, 4):
            page[y:y + 3, :] = 30
        img = cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)
        boxes = [dict(self.BURST_BOX, label="bubble", confidence=0.9, member_labels=("bubble", "text_bubble")),
                 {"x": 450, "y": 600, "w": 100, "h": 100}]
        first, second = (r.to_bubble() for r in scanlate_regions.analyze_page_regions("", boxes, "ko", image=img))
        assert (first["kind_rule"], first["detector_label"], first["detector_labels"]) == (
            "detector", "bubble", ("bubble", "text_bubble"))
        assert second["kind_rule"] and second["detector_label"] is None and second["detector_labels"] == ()
        assert first["ink_contrast"] > 150    # dark hatching on white


class TestStampsAndPageFurnitureAreNeverBalloons:
    def _region(self, cv2, page, box):
        img = cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)
        return scanlate_regions.analyze_page_regions("", [box], "ko", image=img)[0].to_bubble()

    def _page_with_lettering(self, ink):
        page = np.full((900, 600), 245, np.uint8)
        for x in range(110, 290, 30):
            page[720:760, x:x + 18] = ink            # strokes of a stamp's lettering
        return page

    def test_a_grey_watermark_ocr_could_not_read_is_left_as_drawn(self, cv2):
        box = {"x": 100, "y": 700, "w": 200, "h": 80, "label": "text_free", "confidence": 0.6}
        region = dict(self._region(cv2, self._page_with_lettering(170), box), source_text="")
        assert scanlate_regions.flag_grey_stamps([region]) == 1
        assert (region["kind"], region["kind_rule"], region["skip"]) == ("sign", "grey_stamp", True)

    @pytest.mark.parametrize("text,ocr_confidence", [("あなたが", None), ("え？", None), ("バファ", None),
                                                     ("지금 어디야", 0.93)])
    def test_grey_floating_text_that_reads_is_kept_for_translation(self, cv2, text, ocr_confidence):
        # Gate run 4: grey lettering with no balloon round it (webtoon floating text) on ja and ko
        # pages, ink floor 106-155; the owner says it is real text to translate, not a stamp.
        box = {"x": 100, "y": 700, "w": 200, "h": 80, "label": "text_free", "confidence": 0.6}
        region = dict(self._region(cv2, self._page_with_lettering(140), box),
                      source_text=text, ocr_confidence=ocr_confidence)
        assert scanlate_regions.flag_grey_stamps([region]) == 0
        assert region["kind"] == "bubble" and not region.get("skip")

    def test_black_lettering_on_the_same_light_ground_stays_a_balloon(self, cv2):
        box = {"x": 100, "y": 700, "w": 200, "h": 80, "label": "text_free", "confidence": 0.6}
        region = self._region(cv2, self._page_with_lettering(20), box)
        assert scanlate_regions.flag_grey_stamps([region]) == 0
        assert region["kind"] == "bubble" and not region.get("skip")

    def test_a_grey_box_the_detector_calls_a_balloon_is_not_taken_for_a_stamp(self, cv2):
        box = {"x": 100, "y": 700, "w": 200, "h": 80, "label": "text_bubble", "confidence": 0.9}
        region = self._region(cv2, self._page_with_lettering(170), box)
        assert scanlate_regions.flag_grey_stamps([region]) == 0

    def test_a_site_stamp_the_text_check_finds_becomes_a_sign(self):
        region = {"x": 0, "y": 0, "w": 90, "h": 30, "kind": "bubble", "kind_rule": "detector",
                  "source_text": "example-comics.com"}
        assert scanlate_watermark.flag_site_marks([region]) == 1
        assert (region["kind"], region["kind_rule"], region["skip"]) == ("sign", "site_mark", True)

    def test_a_row_of_same_size_buttons_is_page_furniture(self):
        row = [{"x": 60 + 160 * i, "y": 1200, "w": 120, "h": 50, "kind": "bubble", "source_text": t}
               for i, t in enumerate(("点赞", "收藏", "评论"))]
        assert scanlate_regions.flag_furniture_rows(row) == 3
        assert {(r["kind"], r["kind_rule"], r["skip"]) for r in row} == {("sign", "furniture_row", True)}

    def test_two_balloons_side_by_side_are_not_furniture(self):
        pair = [{"x": 60 + 160 * i, "y": 300, "w": 120, "h": 50, "kind": "bubble", "source_text": "好"}
                for i in range(2)]
        assert scanlate_regions.flag_furniture_rows(pair) == 0
        assert all(r["kind"] == "bubble" for r in pair)


class TestUnsureBalloonsOfEveryShape:
    def test_an_unsure_box_on_a_burst_balloon_is_kept(self, cv2):
        img = cv2.cvtColor(_burst_balloon_on_hatching(cv2), cv2.COLOR_GRAY2BGR)
        box = {"x": 100, "y": 100, "w": 300, "h": 300, "label": "text_free", "confidence": 0.3}
        region = scanlate_balloons.classify_text_regions("", [box], image=img)[0]
        assert (region["kind"], region["kind_rule"]) == ("bubble", "burst") and not region.get("skip")

    def test_an_unsure_box_on_plain_hatching_is_not_a_balloon(self, cv2):
        page = np.full((900, 600), 255, np.uint8)
        for y in range(0, 900, 4):
            page[y:y + 3, :] = 30
        box = {"x": 100, "y": 100, "w": 300, "h": 300, "label": "text_free", "confidence": 0.3}
        region = scanlate_balloons.classify_text_regions("", [box], image=cv2.cvtColor(page, cv2.COLOR_GRAY2BGR))[0]
        assert region["kind"] != "bubble"


class TestOcrCropPadding:
    def _crop_size(self, monkeypatch, backend, box=None):
        from image_ocr import ocr as ocr_module
        seen = []

        def fake(paths, **kwargs):
            from PIL import Image
            with Image.open(paths[0]) as im:
                seen.append(im.size)
            return "x"
        monkeypatch.setattr(ocr_module, "extract_text_from_images", fake)
        page = np.full((300, 400, 3), 255, np.uint8)
        scanlate.ocr_box_region("", box or {"x": 100, "y": 100, "w": 100, "h": 80}, "ja", backend=backend, image=page)
        return seen[0]

    def test_a_reader_other_than_tesseract_gets_the_detector_box_padded_not_inset(self, monkeypatch):
        pad = scanlate.scanlate_tuning.OCR_PAD_PX
        assert self._crop_size(monkeypatch, "manga_ocr") == (100 + 2 * pad, 80 + 2 * pad)

    def test_tesseract_keeps_the_inset_that_keeps_a_border_out_of_the_crop(self, monkeypatch):
        assert self._crop_size(monkeypatch, "tesseract") == (80, 64)

    def test_a_pad_at_the_page_edge_is_clipped_to_the_page(self, monkeypatch):
        pad = scanlate.scanlate_tuning.OCR_PAD_PX
        assert self._crop_size(monkeypatch, "manga_ocr", {"x": 0, "y": 0, "w": 50, "h": 50}) == (50 + pad, 50 + pad)


class TestWatermarkReadingSurvivesThePad:
    """The 6 px pad garbled faint site watermarks (confidence 0.72 to 0.84) and made a grey stamp
    read text where the inset read nothing, so neither skip rule fired."""

    def _read(self, monkeypatch, padded, inset, conf=0.75, box_extra=None, backend="rapidocr"):
        pytest.importorskip("cv2")
        from image_ocr import ocr as ocr_module
        reads = {"padded": (padded, conf), "inset": (inset, 0.95)}
        calls = []
        state = {}

        def fake(paths, **kwargs):
            from PIL import Image
            with Image.open(paths[0]) as im:
                kind = "padded" if im.size[0] > 100 else "inset"
            calls.append(kind)
            state["conf"] = reads[kind][1]
            return reads[kind][0]
        monkeypatch.setattr(ocr_module, "extract_text_from_images", fake)
        monkeypatch.setattr(scanlate, "take_read_confidence", lambda: state.pop("conf", None))
        box = {"x": 100, "y": 100, "w": 100, "h": 80, **(box_extra or {})}
        page = np.full((300, 400, 3), 255, np.uint8)
        text = scanlate._ocr_scored("", box, "ko", backend=backend, image=page)
        return text, box, calls

    def test_a_low_confidence_read_that_the_inset_read_shows_to_be_a_site_mark_uses_the_inset_read(self, monkeypatch):
        text, box, calls = self._read(monkeypatch, "HITPS:/NENTOK468", "468 HTTPS://NEWTOKI468")
        assert text == "468 HTTPS://NEWTOKI468" and calls == ["padded", "inset"]
        assert box["ocr_confidence"] == 0.95

    def test_a_grey_stamp_candidate_the_inset_read_found_empty_stays_empty(self, monkeypatch):
        text, _box, _calls = self._read(monkeypatch, "인툰왕국뉴토", "",
                                        box_extra={"ink_floor": 167, "light_share": 0.8, "kind_rule": "light"})
        assert text == ""

    def test_real_dialogue_the_pad_recovered_keeps_the_padded_read(self, monkeypatch):
        text, _box, calls = self._read(monkeypatch, "저는언니의과자를 몰래 먹었습니다", "", conf=0.954,
                                       box_extra={"ink_floor": 0, "light_share": 0.67, "kind_rule": "light"})
        assert text.startswith("저는") and calls == ["padded"]

    def test_a_low_confidence_dark_ink_box_with_an_empty_inset_read_keeps_the_padded_read(self, monkeypatch):
        text, _box, _calls = self._read(monkeypatch, "저는언니", "", conf=0.8,
                                        box_extra={"ink_floor": 0, "light_share": 0.67, "kind_rule": "light"})
        assert text == "저는언니"

    def test_a_memory_refusal_in_the_inset_re_read_is_not_swallowed(self, monkeypatch):
        from image_ocr import ocr as ocr_module
        from memory_headroom import HeadroomError
        state = {}

        def fake(paths, **kwargs):
            from PIL import Image
            with Image.open(paths[0]) as im:
                if im.size[0] <= 100:
                    raise HeadroomError("no room")
            state["conf"] = 0.8
            return "저는언니"
        monkeypatch.setattr(ocr_module, "extract_text_from_images", fake)
        monkeypatch.setattr(scanlate, "take_read_confidence", lambda: state.pop("conf", None))
        with pytest.raises(HeadroomError):
            scanlate._ocr_scored("", {"x": 100, "y": 100, "w": 100, "h": 80}, "ko", backend="rapidocr",
                                 image=np.full((300, 400, 3), 255, np.uint8))

    def test_a_reader_with_no_confidence_is_not_read_twice(self, monkeypatch):
        from image_ocr import ocr as ocr_module
        calls = []
        monkeypatch.setattr(ocr_module, "extract_text_from_images", lambda p, **k: calls.append(1) or "ねえ")
        monkeypatch.setattr(scanlate, "take_read_confidence", lambda: None)
        scanlate._ocr_scored("", {"x": 100, "y": 100, "w": 100, "h": 80}, "ja", backend="manga_ocr",
                             image=np.full((300, 400, 3), 255, np.uint8))
        assert len(calls) == 1


def test_an_empty_inset_re_read_gets_the_other_recognizer_so_a_garbled_address_is_still_a_site_mark(monkeypatch):
    """ko-01 on the gate: the padded read garbled the address, the inset read was empty, and the
    other recognizer read the address cleanly, as it did before the pad."""
    from image_ocr import ocr as ocr_module
    state = {}

    def fake(paths, **kwargs):
        from PIL import Image
        with Image.open(paths[0]) as im:
            padded = im.size[0] > 100
        state["conf"] = 0.734
        return "가장사이트\n웹툰왕국뉴토까468" if padded else ""
    monkeypatch.setattr(ocr_module, "extract_text_from_images", fake)
    monkeypatch.setattr(scanlate, "take_read_confidence", lambda: state.pop("conf", None))
    monkeypatch.setattr(scanlate, "_read_without_hangul", lambda page, box: ("468 HTTPS://NEWTOKI468.COM", 0.989))
    box = {"x": 100, "y": 100, "w": 100, "h": 80}
    text = scanlate._ocr_scored("", box, "ko", backend="rapidocr", image=np.full((300, 400, 3), 255, np.uint8))
    assert text == "468 HTTPS://NEWTOKI468.COM" and box["ocr_confidence"] == 0.989


def test_the_erase_stops_short_of_the_balloon_outline():
    pytest.importorskip("cv2")
    from scanlate.scanlate_inpaint import _erase_mask
    gray = np.full((60, 80), 230, dtype=np.uint8)
    gray[6:10, 30:40] = 40  # a lettering stroke touching the outline
    gray[30:34, 30:40] = 40  # one well inside
    keep = np.zeros((60, 80), dtype=bool)
    keep[5:55, 10:70] = True
    mask, _ = _erase_mask(gray, keep, spare_art=False, on_art=False)
    rim = keep.copy()
    rim[7:53, 12:68] = False
    assert not mask[rim].any()
    assert mask[30:34, 30:40].any()


def test_the_watermark_re_read_is_korean_only_and_survives_a_failing_second_read(monkeypatch):
    pytest.importorskip("cv2")
    from image_ocr import ocr as ocr_module
    calls = []
    state = {}

    def fake(paths, **kwargs):
        from PIL import Image
        with Image.open(paths[0]) as im:
            padded = im.size[0] > 100
        calls.append(padded)
        if not padded:
            raise RuntimeError("reader failed")
        state["conf"] = 0.7
        return "こんにちは"
    monkeypatch.setattr(ocr_module, "extract_text_from_images", fake)
    monkeypatch.setattr(scanlate, "take_read_confidence", lambda: state.pop("conf", None))
    page = np.full((300, 400, 3), 255, np.uint8)
    box = {"x": 100, "y": 100, "w": 100, "h": 80}
    assert scanlate._ocr_scored("", box, "ja", backend="rapidocr", image=page) == "こんにちは"
    assert calls == [True]
    box = {"x": 100, "y": 100, "w": 100, "h": 80}
    assert scanlate._ocr_scored("", box, "ko", backend="rapidocr", image=page) == "こんにちは"
    assert calls == [True, True, False]


def test_the_other_recognizer_is_asked_on_a_korean_box_unless_the_caller_turns_it_off(monkeypatch):
    pytest.importorskip("cv2")
    asked = []
    monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: "..")
    monkeypatch.setattr(scanlate, "take_read_confidence", lambda: 0.3)
    monkeypatch.setattr(scanlate, "_read_without_hangul", lambda page, box: asked.append(box) or None)
    page = np.full((300, 400, 3), 255, np.uint8)
    box = {"x": 100, "y": 100, "w": 100, "h": 80}
    scanlate._ocr_scored("", dict(box), "ko", backend="rapidocr", image=page)
    assert len(asked) == 2  # the padded read and the watermark re-read
    asked.clear()
    scanlate._ocr_scored("", dict(box), "ko", backend="rapidocr", image=page, other_script=False)
    assert asked == []


def test_a_read_the_sound_word_pass_would_keep_still_gets_the_inset_other_script_check(monkeypatch):
    pytest.importorskip("cv2")
    asked = []
    monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: "탁")
    monkeypatch.setattr(scanlate, "take_read_confidence", lambda: 0.87)
    monkeypatch.setattr(scanlate, "_read_without_hangul", lambda page, box: asked.append(box) or None)
    page = np.full((300, 400, 3), 255, np.uint8)
    scanlate._ocr_scored("", {"x": 100, "y": 100, "w": 100, "h": 80}, "ko", backend="rapidocr", image=page,
                         other_script=False)
    assert asked == []  # Hangul read: no fallback on the padded read
    monkeypatch.setattr(scanlate, "_hangul_fallback_read", lambda *a, **k: asked.append(a[-1]) or None)
    scanlate._ocr_scored("", {"x": 100, "y": 100, "w": 100, "h": 80}, "ko", backend="rapidocr", image=page,
                         other_script=False)
    assert asked == [False, True]  # padded read skipped, the inset re-read still asks


def test_the_sound_word_pass_turns_the_other_recognizer_off(monkeypatch):
    seen = []
    monkeypatch.setattr(scanlate.scanlate_detect, "bubble_ml_weights_cached", lambda: True)
    monkeypatch.setattr(scanlate.scanlate_detect, "detect_bubbles_ml", lambda *a, **k: [{"x": 1}])
    monkeypatch.setattr(scanlate, "_ocr_scored", lambda *a, **k: seen.append(k.get("other_script")) or "")
    monkeypatch.setattr(scanlate.scanlate_small_sfx, "small_sound_word_regions",
                        lambda page, found, regions, read: read({"x": 1, "y": 1, "w": 1, "h": 1}) and [])
    scanlate._with_small_sound_words("p", np.zeros((10, 10, 3), np.uint8), [], [], "rapidocr", None)
    assert seen == [False]


class TestCornerMarks:
    def _r(self, x, y, w, h, **kw):
        return {"x": x, "y": y, "w": w, "h": h, "kind": "caption", "skip": False, **kw}

    def test_a_tiny_box_in_a_page_corner_is_left_as_drawn(self):
        from scanlate.scanlate_regions import flag_corner_marks
        corner, far = self._r(0, 1, 42, 31), self._r(758, 1068, 40, 30)
        assert flag_corner_marks([corner, far], 800, 1100) == 2
        assert corner["skip"] and corner["kind"] == "sign" and corner["kind_rule"] == "corner_mark"

    def test_a_box_that_is_big_or_not_in_a_corner_is_kept(self):
        from scanlate.scanlate_regions import flag_corner_marks
        regions = [self._r(0, 1, 200, 31), self._r(0, 500, 42, 31), self._r(400, 0, 42, 31),
                   self._r(0, 1, 42, 31, kind_rule="detector")]
        assert flag_corner_marks(regions, 800, 1100) == 0
        assert not any(r["skip"] for r in regions)


def test_a_corner_mark_found_as_an_art_caption_is_left_as_drawn(monkeypatch):
    from scanlate import scanlate_art_text
    found = [{"x": 0, "y": 1, "w": 42, "h": 31, "source_text": "ab"},
             {"x": 300, "y": 400, "w": 200, "h": 60, "source_text": "cd"}]
    monkeypatch.setattr(scanlate_art_text, "find_art_captions", lambda *a, **k: found)
    page = np.full((1100, 800, 3), 255, np.uint8)
    regions = scanlate._art_caption_regions("", "ja", [], page, [], "rapidocr", False)
    assert [(r["skip"], r["kind"]) for r in regions] == [(True, "sign"), (False, "caption")]


class TestPageGlossaryIsTrimmed:
    TERMS = [{"term_original": "ジョー", "term_translation": "Joe"},
             {"term_original": "ミラ", "term_translation": "Mira"}]

    def _prompts(self, monkeypatch, texts):
        prompts = []

        def fake_call(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None):
            prompts.append(prompt)
            sent = json.loads(prompt[prompt.index("(JSON):\n") + 8:prompt.index("\n\nReturn ONLY")])
            return json.dumps({"translations": {i["id"]: "x" for i in sent}, "context_summary": "s"})
        monkeypatch.setattr(llm_tasks, "call_llm_json", fake_call)
        scanlate_translate.translate_regions_by_id(
            {str(n): t for n, t in enumerate(texts)}, _FakeLLM(), {"source_language": "ja"},
            glossary_terms=self.TERMS)
        return prompts

    def test_only_the_pages_terms_are_sent(self, monkeypatch):
        prompt, = self._prompts(monkeypatch, ["ミラ、待って"])
        assert "ミラ → Mira" in prompt and "Joe" not in prompt

    def test_an_ocr_variant_still_carries_its_term(self, monkeypatch):
        prompt, = self._prompts(monkeypatch, ["ジヨ一じゃなくてジヨ-"])
        assert "ジョー → Joe" in prompt

    def test_no_term_on_the_page_sends_no_glossary(self, monkeypatch):
        prompt, = self._prompts(monkeypatch, ["おはよう"])
        assert "TERM GLOSSARY" not in prompt

    def test_each_chunk_gets_its_own_terms(self, monkeypatch):
        texts = ["ミラ"] + ["はい"] * (scanlate_translate.REGIONS_PER_CALL - 1) + ["ジョー"]
        first, second = self._prompts(monkeypatch, texts)
        assert "Mira" in first and "Joe" not in first
        assert "Joe" in second and "Mira" not in second

    def test_the_picture_request_is_trimmed_too(self, monkeypatch):
        from engine_backends import vision
        prompts = []

        def fake_ask(engine, prompt, image, mime, usage_cb=None, **kw):
            prompts.append(prompt)
            return json.dumps({"translations": {"0": "x"}, "context_summary": "s"}), None
        monkeypatch.setattr(vision, "ask_about_image_logged", fake_ask)
        scanlate_translate.translate_regions_with_image(
            [{"id": "0", "text": "ミラ！", "box": {"x": 0, "y": 0, "w": 1, "h": 1}}], b"jpg", "image/jpeg",
            _FakeLLM(), {"source_language": "ja"}, glossary_terms=self.TERMS)
        assert "ミラ → Mira" in prompts[0] and "Joe" not in prompts[0]


def _censor_page(cv2):
    """Hatched art with a turned black bar at (150, 150) and a mosaic of 12 px squares at (450, 90), 121 x 97 px."""
    page = np.full((400, 700, 3), 235, np.uint8)
    for x in range(-400, 700, 14):
        cv2.line(page, (x, 400), (x + 400, 0), (120, 120, 120), 1)
    cv2.fillConvexPoly(page, np.round(cv2.boxPoints(((150, 150), (150, 30), 12))).astype(np.int32), (8, 8, 8))
    tones = np.clip(np.random.default_rng(3).integers(70, 200, (9, 11, 1)) + (0, 20, 50), 0, 255).astype(np.uint8)
    page[90:187, 450:571] = np.kron(tones, np.ones((12, 12, 1), np.uint8))[:97, :121]
    return page


BAR, MOSAIC = {"x": 76, "y": 119, "w": 148, "h": 62}, {"x": 450, "y": 90, "w": 121, "h": 97}


def _english(box, **more):
    return {**box, "kind": "bubble", "kind_confidence": 0.35, "language": "ja", "skip": False, "include_sfx": False,
            "font_category": "regular", "font_size": 18, "translated_text": "Who is that?", **more}


@pytest.mark.parametrize("quality", [None, 85])
def test_a_censor_bar_and_a_mosaic_are_found_whole(cv2, quality):
    page = _censor_page(cv2)
    if quality:
        page = cv2.imdecode(cv2.imencode(".jpg", page, [cv2.IMWRITE_JPEG_QUALITY, quality])[1], 1)
    mask = scanlate_censor.Protected(page, []).mask
    assert mask[92:185, 452:569].all() and mask[150, 80:220].all()
    mask[78:199, 438:583] = mask[115:185, 72:228] = False      # compressed, the outline may be a cell off
    assert not mask.any()


@pytest.mark.parametrize("name", ["screentone", "black panel", "black blob", "dark box with lettering", "dark balloon", "lines"])
def test_dark_and_toned_art_is_not_censored(cv2, name):
    page = np.full((400, 700, 3), 235, np.uint8)
    if name == "screentone":
        for y in range(40, 360, 6):
            for x in range(40, 660, 6):
                cv2.circle(page, (x, y), 1, (120, 120, 120), -1)
    elif name == "black panel":
        page[20:380, 20:680] = 5
    elif name == "black blob":
        cv2.ellipse(page, (300, 200), (90, 40), 15, 0, 360, (8, 8, 8), -1)
        cv2.line(page, (0, 150), (700, 260), (30, 30, 30), 3)
    elif name == "dark box with lettering":
        page[100:200, 150:450] = 10
        cv2.putText(page, "NARRATION", (170, 165), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 4)
        cv2.line(page, (0, 150), (700, 160), (30, 30, 30), 3)
    elif name == "dark balloon":
        cv2.ellipse(page, (300, 200), (120, 45), 0, 0, 360, (10, 10, 10), -1)
        cv2.ellipse(page, (300, 200), (124, 49), 0, 0, 360, (30, 30, 30), 2)
        cv2.putText(page, "HELLO", (215, 212), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (255, 255, 255), 5)
    else:
        for y in range(20, 380, 12):
            cv2.line(page, (10, y), (690, y + 9), (20, 20, 20), 3)
    assert not scanlate_censor.Protected(page, []).mask.any()


@pytest.mark.parametrize("h, w", [(20, 30), (120, 78), (40, 2000)])
def test_a_tiny_page_has_nothing_censored(h, w, cv2):
    assert not scanlate_censor.Protected(np.full((h, w, 3), 235, np.uint8), []).mask.any()


def test_a_straight_stroke_inside_a_text_box_is_lettering(cv2):
    page = _censor_page(cv2)
    around = {"x": 60, "y": 60, "w": 200, "h": 180}
    assert not scanlate_censor.Protected(page, [around]).mask[:, :300].any()


def test_an_area_on_a_censor_bar_or_mosaic_is_not_read(tmp_path, monkeypatch, cv2):
    path = _write(tmp_path / "p.png", _censor_page(cv2))
    clear = {"x": 300, "y": 250, "w": 90, "h": 90}
    monkeypatch.setattr(scanlate, "detect_bubbles", lambda p, backend="auto", **kw: [
        {**b, "label": "bubble", "confidence": 0.9} for b in (BAR, MOSAIC, clear)])
    monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **kw: "です")
    bubbles, notes = scanlate.detect_and_ocr_page(path, "ja")
    assert [(b["x"], b["y"]) for b in bubbles] == [(300, 250)]
    assert ("info", "Left 2 censored areas alone.") in notes


def _typeset(tmp_path, page, regions, cv2, **more):
    out = str(tmp_path / "out.png")
    scanlate_render.process_page(_write(tmp_path / "p.png", page), regions, out, **more)
    return cv2.imread(out)


def test_erasing_and_lettering_leave_censored_pixels_as_they_were(tmp_path, cv2):
    page = _censor_page(cv2)
    # The third box only reaches into the mosaic, so it is still lettered, clear of it.
    out = _typeset(tmp_path, page, [_english(BAR), _english(MOSAIC),
                                    _english({"x": 500, "y": 120, "w": 190, "h": 150}, kind="sign")], cv2)
    mask = scanlate_censor.Protected(page, []).mask
    assert (out[mask] == page[mask]).all()
    ys, xs = np.nonzero((out != page).any(axis=2))
    assert len(xs) and not ((ys.min() < 187) & (ys.max() >= 90) & (xs.min() < 571) & (xs.max() >= 450))


def test_a_black_caption_elsewhere_does_not_unprotect_a_bar(cv2):
    page = _censor_page(cv2)
    page[300:340, 100:400] = 12
    cv2.putText(page, "LATER", (110, 330), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
    caption = {"x": 100, "y": 300, "w": 300, "h": 40}
    assert scanlate_censor.Protected(page, [caption, BAR]).covers(BAR)


def test_a_caption_that_reaches_into_a_censored_area_is_set_beside_it(cv2):
    room = scanlate_censor.Protected(_censor_page(cv2), []).clear_box({"x": 300, "y": 100, "w": 250, "h": 60})
    assert (room["x"], room["w"]) == (300, 150)


@pytest.mark.parametrize("caption, words, at, size", [
    ((200, 300, 200, 34), "もう行くよ", (208, 306), 18),  # most of the caption is empty
    ((200, 300, 400, 80), "です", (385, 330), 14),       # the words are a tiny share of it
])
def test_a_black_caption_is_not_a_censor_bar(cv2, caption, words, at, size):
    from PIL import Image, ImageDraw, ImageFont

    from tools.scanlate_bench import BUNDLED_FONT
    page = np.full((600, 800, 3), 235, np.uint8)
    for x in range(-600, 800, 14):
        cv2.line(page, (x, 600), (x + 600, 0), (110,) * 3, 1)
    x, y, w, h = caption
    page[y:y + h, x:x + w] = 12
    image = Image.fromarray(page)
    ImageDraw.Draw(image).text(at, words, font=ImageFont.truetype(str(BUNDLED_FONT), size), fill=(255,) * 3)
    page = np.array(image)
    for box in (dict(zip("xywh", caption)), {"x": at[0] - 4, "y": at[1] - 4, "w": len(words) * size + 8, "h": size + 10}):
        assert not scanlate_censor.Protected(page, [box]).covers(box)


@pytest.mark.parametrize("by_hand", [{"kind_confidence": None}, {"locked": True}])
def test_a_box_set_by_hand_is_lettered_over_a_censored_area(tmp_path, cv2, by_hand):
    page = _censor_page(cv2)
    out = _typeset(tmp_path, page, [_english(MOSAIC, **by_hand)], cv2)
    assert (out[95:180, 455:565] != page[95:180, 455:565]).any()


def test_the_remove_brush_works_over_a_censored_area(tmp_path, cv2):
    page = _censor_page(cv2)
    out = _typeset(tmp_path, page, [], cv2, erase_marks=[{"r": 10, "p": [[500, 130], [530, 130]]}])
    assert (out[125:136, 500:531] != page[125:136, 500:531]).any()
    assert (out[160:185, 455:565] == page[160:185, 455:565]).all()


class TestMarginBlurbsLeftAsDrawn:
    """Print in a magazine's outer margin is left as drawn; the same box beside the story is not."""

    def _page(self, paper=250, gap=True):
        page = np.full((1200, 800), paper, np.uint8)
        page[60:1140, 100 if gap else 60:720] = 120  # the panels
        return page

    def _skipped(self, page, x=30, y=300, w=40, h=300, **kw):
        from scanlate.scanlate_regions import flag_margin_blurbs
        region = {"x": x, "y": y, "w": w, "h": h, "kind": "bubble", "kind_rule": "light", "skip": False,
                  "source_text": "\u6b21\u306e\u6226\u3044\u3078", **kw}
        count = flag_margin_blurbs([region], page)
        assert count == int(region["skip"])
        return region["skip"]

    def test_a_word_of_a_header_read_once_more_is_left_with_it(self):
        from scanlate.scanlate_regions import flag_margin_blurbs
        header = {"x": 100, "y": 0, "w": 400, "h": 50, "kind": "caption", "source_text": "A 1", "skip": True}
        word = {"x": 95, "y": 5, "w": 40, "h": 40, "kind": "caption", "source_text": "A", "skip": False}
        story = {**word, "y": 300}
        assert flag_margin_blurbs([word, header, story], self._page()) == 1
        assert word["skip"] and not story["skip"]

    def test_a_tall_strip_outside_the_panels_is_left_on_either_side(self):
        assert self._skipped(self._page())
        assert self._skipped(self._page()[:, ::-1], x=730)

    @pytest.mark.parametrize("h, confidence, left", [(300, 0.6, True), (300, 0.9, False), (160, 0.6, False)])
    def test_a_thin_column_the_detector_doubts_is_a_balloon_is_left(self, h, confidence, left):
        assert self._skipped(self._page(), h=h, kind_rule="detector", confidence=confidence) == left

    def test_a_dark_date_block_in_the_strip_is_left_too(self):
        page = self._page()
        page[300:600, 30:70] = 20
        assert self._skipped(page, kind="sfx", kind_rule="dark_busy", include_sfx=True)

    def test_story_text_over_a_panel_at_the_page_edge_is_kept(self):
        assert not self._skipped(self._page(gap=False))

    def test_a_gap_that_ends_at_the_next_panel_is_not_a_margin(self):
        page = self._page()
        page[700:1140, 0:100] = 120
        assert not self._skipped(page)

    def test_a_line_on_a_black_margin_is_kept(self):
        page = self._page()
        page[:, :100] = 0
        assert not self._skipped(page)

    def test_a_page_with_no_paper_white_is_left_alone(self):
        assert not self._skipped(np.full((1200, 800), 90, np.uint8))

    def test_narration_in_a_white_panel_is_kept(self):
        page = np.full((1200, 800), 250, np.uint8)
        for top in (30, 430, 830):
            page[top:top + 340, [20, 21, 778, 779]] = page[[top, top + 339], 20:780] = 0
            page[top + 20:top + 320, 250:600] = 120
        assert not self._skipped(page, y=60, h=240)

    def test_a_column_of_a_monologue_on_a_blank_page_is_kept(self):
        page = np.full((1200, 800), 250, np.uint8)
        page[300:800, 640:676] = page[300:800, 690:726] = 60
        assert not self._skipped(page, x=740, w=36, h=500)

    def test_art_that_breaks_into_the_gap_beside_the_text_keeps_it(self):
        page = self._page()
        page[400:440, 60:100] = 120
        assert not self._skipped(page)

    def test_a_scrolling_strip_is_left_alone(self):
        assert not self._skipped(np.vstack([self._page()] * 2))

    @pytest.mark.parametrize("box", [{"x": 60}, {"h": 45}, {"kind_rule": "detector"}, {"kind_rule": "outlined_interior"}])
    def test_text_further_in_a_squarish_box_and_a_found_balloon_are_kept(self, box):
        assert not self._skipped(self._page(), **box)

    @pytest.mark.parametrize("h,left_as_drawn", [(900, True), (400, False)])
    def test_the_strip_joined_with_lettering_in_the_panels_is_left(self, h, left_as_drawn):
        assert self._skipped(self._page(), y=100, w=140, h=h) is left_as_drawn

    HEADER = {"x": 110, "y": 8, "w": 200, "h": 44, "source_text": "\u9031\u520a\u30b3\u30df\u30c3\u30af50"}

    @pytest.mark.parametrize("box", [
        {"kind": "sfx", "kind_rule": "dark_busy", "include_sfx": True},  # a drawn name reads as an effect
        {"h": 60},                                                       # a loose box over the panels' edge
        {"w": 500, "kind_rule": "outlined_interior"},
    ])
    def test_the_magazines_name_above_the_panels_is_left(self, box):
        page = self._page()
        page[0:200, 480:600] = 250  # a balloon that rises over the panels' top edge
        assert self._skipped(page, **{**self.HEADER, **box})

    @pytest.mark.parametrize("box", [
        {"y": 90}, {"w": 60}, {"kind_rule": "detector"}, {"kind_rule": "outlined_interior"},
        {"source_text": "\u305d\u308c\u304b\u3089\u4e09\u5e74\u5f8c\u2026"}])
    def test_text_in_the_panels_a_short_word_and_a_balloon_at_the_top_are_kept(self, box):
        assert not self._skipped(self._page(), **{**self.HEADER, **box})

    def test_a_line_at_the_top_of_a_page_without_a_panel_edge_under_it_is_kept(self):
        page = np.full((1200, 800), 250, np.uint8)
        page[300:1140, 100:720] = 120
        assert not self._skipped(page, **self.HEADER)


class TestCreditsAndTitlesLeftAsDrawn:
    """What is printed round the story is left as drawn; what is told in it never is."""

    def _skipped(self, *texts, rule: str | None = "light", w=200, h=60, width=800, **kw):
        from scanlate.scanlate_regions import flag_credits_and_titles
        regions = [{"x": 10, "y": 10, "w": w, "h": h, "kind": "bubble", "kind_rule": rule, "skip": False,
                    "source_text": text, **kw} for text in texts]
        count = flag_credits_and_titles(regions, width)
        assert count == sum(r["skip"] for r in regions)
        return [r["skip"] for r in regions]

    @pytest.mark.parametrize("text", [
        "主笔：甲\n编剧：乙\n线稿：丙", "【辅助人员】\n勾线助理:甲\n责编：乙", "原作：甲\n漫画：乙", "글/그림: 갑\n채색: 을", "美术：甲\n作画者：乙",
        "本作品禁止任何形式转载，一经发现，将追究其法律责任。", "無断転載を禁じます", "무단 전재 및 재배포 금지",
        "第20号は5月8日(月)発売!", "来週月曜日\n12日発売", "次号、センターカラー!", "大好評発売中", "待望のコミカライズ!", "漫画の持ち込み、大歓迎!!"])
    def test_credits_copyright_and_magazine_ads(self, text):
        assert self._skipped(text) == [True]

    def test_credits_read_as_one_box_a_line_count_together(self):
        assert self._skipped("主笔：甲", "编剧：乙", "他来了") == [True, True, False]

    @pytest.mark.parametrize("text", [
        "作者：谢谢大家的支持", "未经许可不得入内", "3号室", "第1号室", "今日発売だって!", "連載が決まった!", "댓글: 재밌다",
        "他是主笔", "週刊誌に撮られた", "持ち込み禁止",
        "週刊少年の漫画読んだ？", "新刊もう発売中だよ", "新刊は3日発売だよ", "新連載が決まったんです！", "次号が待ちきれない", "俺は第1号の弟子だ",
        "第3号车厢出事了", "第13号台風が来る", "コミカライズおめでとう！", "作者：你稿子呢\n编辑：明天一定要交", "助理：好的\n助理：马上来"])
    def test_story_text_with_the_same_words_is_kept(self, text):
        assert self._skipped(text) == [False]

    def test_lettering_as_wide_as_a_title_is_left_and_narration_is_not(self):
        for kind, rule in (("sign", "too_large"), ("sign", "blends"), ("caption", None)):
            assert self._skipped("夏日祭", w=180, h=500, kind=kind, rule=rule) == [True]
            assert self._skipped("오늘은날씨가좋네", w=491, h=130, kind=kind, rule=rule) == [False]

    @pytest.mark.parametrize("rule", ["light", "flat_dark", "burst", "fallback"])
    def test_a_big_shout_in_what_may_be_a_balloon_is_kept(self, rule):
        assert self._skipped("滚！", w=220, h=220, rule=rule) == [False]

    @pytest.mark.parametrize("rule", ["detector", "outlined_interior", "outlined_dark"])
    def test_a_balloon_is_never_skipped(self, rule):
        assert self._skipped("啊", w=400, h=400, rule=rule) == [False]
        assert self._skipped("主笔：甲\n编剧：乙", "禁止转载", rule=rule) == [False, False]

    def test_a_page_of_unknown_width_and_a_box_without_text_are_left_alone(self):
        assert self._skipped("啊", w=400, h=400, width=0, kind="sign") == [False]
        assert self._skipped("", w=400, h=400, kind="sign") == [False]

    def test_a_sound_effect_already_left_to_the_art_is_not_touched(self):
        assert self._skipped("ドン", w=600, h=600, kind="sfx") == [False]


class TestCoverSentence:
    @pytest.mark.parametrize("text,told", [
        ("标题", False), ("标题\n副标题", False), ("最快最稳最好看的漫画！", False),
        ("当你在夜空中寻觅许久后，\n突然发现——", True), ("自己曾经仰慕的那颗明星", False),
        ("", False), ("第1话 重逢，在雨中", False), ("Part 1, Chapter 2", False), ("Story by Kim, Art by Lee", False),
        ("原作：某某、作画：某某", False), ("最快、最稳、最好看的漫画", False),
        ("© 2020 某某工作室，保留所有权利。", False), ("Re:Zero, Starting Life", False),
    ])
    def test_only_a_clause_of_ten_or_more_letters_reads_as_told(self, text, told):
        from scanlate.scanlate_regions import reads_as_story_sentence
        assert reads_as_story_sentence(text) is told
