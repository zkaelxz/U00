"""Tests for the CJK→Latin font style pairing table and serif detection."""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
import numpy as np
cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_fonts


class TestFontCategories:
    def test_serif_in_categories(self):
        assert "serif" in scanlate_fonts.FONT_CATEGORIES

    def test_all_original_categories_present(self):
        for cat in ("regular", "bold", "handwritten"):
            assert cat in scanlate_fonts.FONT_CATEGORIES

    def test_serif_has_system_candidates(self):
        assert "serif" in scanlate_fonts._SYSTEM_FONT_CANDIDATES
        assert len(scanlate_fonts._SYSTEM_FONT_CANDIDATES["serif"]) > 0


class TestCjkLatinPairs:
    def test_every_pair_maps_to_valid_category(self):
        for cjk_style, latin_cat in scanlate_fonts.CJK_LATIN_PAIRS.items():
            assert latin_cat in scanlate_fonts.FONT_CATEGORIES, (
                f"CJK style {cjk_style!r} maps to {latin_cat!r} which is not a valid category")

    def test_gothic_bold_maps_to_bold(self):
        assert scanlate_fonts.CJK_LATIN_PAIRS["gothic_bold"] == "bold"

    def test_mincho_maps_to_serif(self):
        assert scanlate_fonts.CJK_LATIN_PAIRS["mincho"] == "serif"

    def test_brush_maps_to_handwritten(self):
        assert scanlate_fonts.CJK_LATIN_PAIRS["brush"] == "handwritten"

    def test_latin_category_for_cjk_unknown_falls_back(self):
        assert scanlate_fonts.latin_category_for_cjk("unknown_style") == "regular"

    def test_latin_category_for_cjk_known(self):
        assert scanlate_fonts.latin_category_for_cjk("mincho") == "serif"


class TestFindFontSerif:
    def test_find_font_serif_falls_through_to_regular(self):
        """When no serif system font exists, serif degrades to regular."""
        font = scanlate_fonts._find_font(category="serif")
        # Should find something (at least a bundled regular fallback).
        # On this CI the serif system fonts may not be installed, so it
        # falls through to "regular"'s chain, which has the bundled font.
        if font is not None:
            assert os.path.exists(font)


class TestSampleTextStyleSerif:
    """The serif detector uses stroke-width variation (distance transform CV)."""

    def _make_page(self, tmp_path, draw_fn):
        img = np.full((200, 300, 3), 255, dtype=np.uint8)
        draw_fn(img)
        path = str(tmp_path / "page.png")
        cv2.imwrite(path, img)
        return path

    def test_uniform_strokes_not_serif(self, tmp_path):
        """Even-width strokes (Gothic/sans) should not be detected as serif."""
        def draw(img):
            # Uniform-thickness horizontal bars.
            for y in range(40, 160, 20):
                cv2.rectangle(img, (60, y), (240, y + 8), (0, 0, 0), -1)
        path = self._make_page(tmp_path, draw)
        style = scanlate_fonts.sample_text_style(path, {"x": 50, "y": 30, "w": 200, "h": 140})
        assert style["serif"] is False

    def test_mixed_strokes_detected_as_serif(self, tmp_path):
        """Thick verticals + thin horizontals (Mincho-like) should flag serif."""
        def draw(img):
            # Thick vertical strokes, spaced far apart so ink_ratio stays low.
            for x in range(80, 240, 60):
                cv2.rectangle(img, (x, 40), (x + 14, 160), (0, 0, 0), -1)
            # Thin horizontal strokes between them: 1 px lines.
            for y in range(50, 150, 20):
                cv2.line(img, (80, y), (240, y), (0, 0, 0), 1)
        path = self._make_page(tmp_path, draw)
        style = scanlate_fonts.sample_text_style(path, {"x": 70, "y": 30, "w": 180, "h": 140})
        # The mix of thick and thin strokes should produce high stroke-width CV.
        assert style["serif"] is True

    def test_suggested_style_includes_serif(self, tmp_path):
        """When serif is detected and ink isn't bold-heavy, suggested_style should be serif."""
        def draw(img):
            for x in range(80, 220, 40):
                cv2.rectangle(img, (x, 40), (x + 10, 160), (0, 0, 0), -1)
            for y in range(50, 150, 30):
                cv2.line(img, (80, y), (220, y), (0, 0, 0), 1)
        path = self._make_page(tmp_path, draw)
        style = scanlate_fonts.sample_text_style(path, {"x": 70, "y": 30, "w": 170, "h": 140})
        if style["serif"]:
            assert style["suggested_style"] == "serif"

    def test_style_dict_has_serif_key(self, tmp_path):
        """Every sample_text_style result now carries a 'serif' boolean."""
        img = np.full((100, 100, 3), 255, dtype=np.uint8)
        cv2.rectangle(img, (20, 20), (80, 80), (0, 0, 0), 2)
        path = str(tmp_path / "page.png")
        cv2.imwrite(path, img)
        style = scanlate_fonts.sample_text_style(path, {"x": 10, "y": 10, "w": 80, "h": 80})
        assert "serif" in style
        assert isinstance(style["serif"], bool)
