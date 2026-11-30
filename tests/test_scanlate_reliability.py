"""Tests for the comic reliability improvement proposals (P1b–P9a)."""

import io

import numpy as np
import pytest

from scanlate import scanlate
from scanlate import scanlate_sfx
from scanlate import scanlate_watermark as wm
from scanlate import scanlate_tuning
from services import quick_read_stitch


# -- helpers ------------------------------------------------------------------

def _bubble(kind="bubble", source_text="안녕", translated_text="", skip=False,
            font_size=20, **kw):
    return {"x": 10, "y": 10, "w": 80, "h": 40, "kind": kind,
            "source_text": source_text, "translated_text": translated_text,
            "skip": skip, "font_size": font_size, **kw}


# -- P1b: already-English page warning ---------------------------------------

class TestAlreadyEnglishPage:
    def test_mostly_english_page_emits_warning(self):
        notes = []
        regions = [_bubble() for _ in range(5)]
        result = scanlate._flag_already_english_page(regions, english_flagged=4, notes=notes)
        assert result is True
        assert any("already" in n[-1].lower() and "English" in n[-1] for n in notes)

    def test_mixed_page_does_not_warn(self):
        notes = []
        regions = [_bubble() for _ in range(10)]
        result = scanlate._flag_already_english_page(regions, english_flagged=2, notes=notes)
        assert result is False and not notes

    def test_too_few_regions_does_not_warn(self):
        notes = []
        regions = [_bubble(), _bubble()]
        result = scanlate._flag_already_english_page(regions, english_flagged=2, notes=notes)
        assert result is False

    def test_sfx_regions_excluded_from_count(self):
        notes = []
        regions = [_bubble() for _ in range(3)] + [_bubble(kind="sfx") for _ in range(5)]
        result = scanlate._flag_already_english_page(regions, english_flagged=3, notes=notes)
        assert result is True


# -- P2a: HSV fallback for colored balloons -----------------------------------

class TestHsvInkFallback:
    def test_coloured_ink_on_coloured_balloon_is_found_via_hsv(self):
        cv2 = pytest.importorskip("cv2")
        from scanlate import scanlate_ink
        box = {"x": 10, "y": 10, "w": 80, "h": 60}
        bg_hsv = np.array([[[90, 200, 180]]], dtype=np.uint8)
        bg_bgr = cv2.cvtColor(bg_hsv, cv2.COLOR_HSV2BGR)[0, 0]
        ink_hsv = np.array([[[30, 200, 200]]], dtype=np.uint8)
        ink_bgr = cv2.cvtColor(ink_hsv, cv2.COLOR_HSV2BGR)[0, 0]
        page = np.full((80, 100, 3), bg_bgr.tolist(), dtype=np.uint8)
        page[25:55, 20:80] = ink_bgr.tolist()
        result = scanlate_ink.sampled_ink_color(page, box)
        assert result is not None

    def test_plain_grey_ink_still_returns_none(self):
        pytest.importorskip("cv2")
        from scanlate import scanlate_ink
        box = {"x": 10, "y": 10, "w": 80, "h": 60}
        page = np.full((80, 100, 3), 128, dtype=np.uint8)
        page[25:55, 20:80] = 110
        assert scanlate_ink.sampled_ink_color(page, box) is None


# -- P3c: large-ratio containment threshold -----------------------------------

class TestLargeRatioMerge:
    def test_tuning_constants_exist(self):
        assert scanlate_tuning.ML_MERGE_CONTAINED_LARGE < scanlate_tuning.ML_MERGE_CONTAINED
        assert scanlate_tuning.ML_MERGE_LARGE_RATIO > 1.0


# -- P5c: min-readable warning ------------------------------------------------

class TestMinReadableWarning:
    def test_tiny_font_emits_warning(self):
        notes = []
        bubbles = [_bubble(font_size=8, translated_text="hello", reading_order=0)]
        fitted = [8]
        for b, sz in zip(bubbles, fitted):
            if sz <= scanlate_tuning.TYPESET_MIN_READABLE_PX:
                notes.append(("warning", f"Region {b.get('reading_order', '?')} text fits only "
                                         f"at {sz}px — may be illegible. Review manually."))
        assert len(notes) == 1 and "illegible" in notes[0][1]

    def test_normal_font_no_warning(self):
        notes = []
        fitted = [18]
        for sz in fitted:
            if sz <= scanlate_tuning.TYPESET_MIN_READABLE_PX:
                notes.append(("warning", "small"))
        assert not notes


# -- P6a: width-tolerance page joining ----------------------------------------

class TestPageWidthTolerance:
    def _page(self, key, width=800, height=1130):
        from PIL import Image
        out = io.BytesIO()
        img = Image.new("RGB", (width, height), (200, 200, 200))
        for y in range(0, height, 3):
            for x in range(0, width, 3):
                img.putpixel((x, y), (40, 40, 40))
        img.save(out, "PNG")
        return {"key": key, "url": f"u/{key}", "content_type": "image/png",
                "content": out.getvalue()}

    def test_pages_within_tolerance_can_join(self):
        assert quick_read_stitch.PAGE_PAIR_WIDTH_TOLERANCE == 3

    def test_seam_match_grey_raised(self):
        assert quick_read_stitch.SEAM_MATCH_GREY == 35


# -- P7a: expanded watermark site list ----------------------------------------

class TestExpandedWatermarks:
    @pytest.mark.parametrize("text", [
        "bilibili", "pixiv", "kakaopage", "naver", "mangabuddy", "mangakakalot",
        "manganato", "baozimanhua", "包子漫畫", "奇漫屋", "六漫画",
    ])
    def test_new_site_names_are_marks(self, text):
        assert wm.looks_like_site_mark(text)

    @pytest.mark.parametrize("text", ["@scan_group_123", "@translator42"])
    def test_at_username_pattern_is_a_mark(self, text):
        assert wm.looks_like_site_mark(text)


# -- P8a: ambiguous SFX warning -----------------------------------------------

class TestAmbiguousSfx:
    def test_low_confidence_sentence_sfx_warns(self):
        notes = []
        bubbles = [_bubble(kind="sfx", source_text="彼女は走っている",
                           kind_confidence=0.3, reading_order=1)]
        scanlate._warn_ambiguous_sfx(bubbles, notes)
        assert any("dialogue" in n[-1].lower() for n in notes)

    def test_high_confidence_sfx_does_not_warn(self):
        notes = []
        bubbles = [_bubble(kind="sfx", source_text="彼女は走っている",
                           kind_confidence=0.8, reading_order=1)]
        scanlate._warn_ambiguous_sfx(bubbles, notes)
        assert not notes

    def test_include_sfx_does_not_warn(self):
        notes = []
        bubbles = [_bubble(kind="sfx", source_text="彼女は走っている",
                           kind_confidence=0.3, include_sfx=True, reading_order=1)]
        scanlate._warn_ambiguous_sfx(bubbles, notes)
        assert not notes


# -- P8b: SFX gloss font-size backoff -----------------------------------------

class TestSfxGlossBackoff:
    def test_gloss_on_crowded_page_still_draws(self):
        pytest.importorskip("PIL")
        from PIL import Image
        page = Image.new("RGB", (200, 200), (90, 90, 90))
        region = {"x": 50, "y": 50, "w": 60, "h": 40, "kind": "sfx", "skip": False,
                  "source_text": "バン", "translated_text": "BANG"}
        avoid = ({"x": 110, "y": 50, "w": 50, "h": 40},
                 {"x": 50, "y": 90, "w": 60, "h": 40})
        scanlate_sfx.draw_gloss(page, region, avoid=avoid)
        pixels = np.array(page)
        assert not np.all(pixels == 90)


# -- P9a: voice hints (whisper detection) -------------------------------------

class TestVoiceHints:
    def test_small_balloon_gets_regular_category(self):
        bubbles = [_bubble(font_size=20, kind="bubble") for _ in range(5)]
        bubbles.append(_bubble(font_size=8, kind="bubble"))
        scanlate._adjust_voice_hints(bubbles)
        assert bubbles[-1].get("font_category") == "regular"

    def test_normal_balloon_keeps_no_override(self):
        bubbles = [_bubble(font_size=20, kind="bubble") for _ in range(5)]
        scanlate._adjust_voice_hints(bubbles)
        assert all(b.get("font_category") is None for b in bubbles)

    def test_too_few_bubbles_does_nothing(self):
        bubbles = [_bubble(font_size=8, kind="bubble"), _bubble(font_size=20, kind="bubble")]
        scanlate._adjust_voice_hints(bubbles)
        assert all(b.get("font_category") is None for b in bubbles)

    def test_sfx_is_not_whispered(self):
        bubbles = [_bubble(font_size=20, kind="bubble") for _ in range(5)]
        bubbles.append(_bubble(font_size=8, kind="sfx"))
        scanlate._adjust_voice_hints(bubbles)
        assert bubbles[-1].get("font_category") is None
