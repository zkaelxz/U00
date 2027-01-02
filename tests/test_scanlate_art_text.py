"""Captions drawn on the artwork (scanlate_art_text): grouping, detection,
painting out, style matching and drawing. PaddleOCR and LaMa are faked: the real
weights are never loaded here."""

import numpy as np
import pytest

pytest.importorskip("cv2")
pytest.importorskip("PIL")

import cv2
from PIL import Image

from image_ocr import ocr
from scanlate import scanlate
from scanlate import scanlate_art_text as art
from scanlate import scanlate_inpaint
from scanlate import scanlate_lama
from scanlate import scanlate_render
def _line(x, y, w, h, text):
    return {"x": x, "y": y, "w": w, "h": h, "text": text}


def _dark_page_with_white_text(w=600, h=400):
    page = np.zeros((h, w, 3), np.uint8)
    cv2.putText(page, "BOOM", (100, 200), cv2.FONT_HERSHEY_SIMPLEX, 4, (255, 255, 255), 12)
    return page


_COLOUR_PAGE = np.full((300, 400, 3), (200, 80, 40), np.uint8)


class TestGroupLines:
    def test_stacked_lines_of_one_size_join_in_reading_order(self):
        out = art.group_lines([_line(10, 60, 300, 40, "BB"), _line(12, 10, 296, 42, "AA")])
        assert len(out) == 1 and out[0]["source_text"] == "AABB"
        assert (out[0]["x"], out[0]["y"], out[0]["h"]) == (10, 10, 90)

    def test_a_much_larger_line_stays_apart(self):
        out = art.group_lines([_line(10, 10, 300, 40, "small"), _line(10, 60, 300, 120, "BIG")])
        assert len(out) == 2

    def test_vertical_columns_never_merge(self):
        out = art.group_lines([_line(10, 10, 40, 200, "魔王"), _line(10, 220, 40, 200, "来了")])
        assert len(out) == 2

    def test_far_apart_lines_stay_apart(self):
        out = art.group_lines([_line(10, 10, 300, 40, "a"), _line(10, 400, 300, 40, "b")])
        assert len(out) == 2

    def test_columns_of_one_sign_are_one_caption_read_from_the_right(self):
        out = art.group_lines([_line(10, 10, 40, 200, "CC"), _line(55, 12, 42, 200, "BB"),
                               _line(100, 10, 40, 190, "AA")])
        assert [g["source_text"] for g in out] == ["AABBCC"]
        assert (out[0]["x"], out[0]["y"], out[0]["w"], out[0]["h"]) == (10, 10, 130, 202)
        assert len(out[0]["line_boxes"]) == 3

    @pytest.mark.parametrize("other", [_line(80, 10, 40, 200, "x"), _line(55, 150, 40, 100, "x"),
                                       _line(55, 10, 80, 200, "x")])
    def test_a_column_further_off_or_of_another_size_is_a_text_of_its_own(self, other):
        assert len(art.group_lines([_line(10, 10, 40, 200, "a"), other])) == 2


class TestFindArtCaptions:
    def _fake(self, monkeypatch, lines):
        seen = {}

        def paddle_lines(path, lang, scale):
            seen["scale"] = scale
            return lines
        monkeypatch.setattr(ocr, "paddle_lines", paddle_lines)
        return seen

    def test_drops_low_confidence_tiny_and_already_covered_lines(self, monkeypatch):
        page = _COLOUR_PAGE.copy()
        self._fake(monkeypatch, [
            ("保留的字", 0.9, (10, 10, 200, 60)),
            ("unsure", 0.3, (10, 100, 200, 60)),
            ("watermark", 0.9, (10, 200, 200, 10)),
            ("in a bubble", 0.9, (250, 200, 100, 50)),
        ])
        found = art.find_art_captions("p.png", "zh", [{"x": 240, "y": 190, "w": 150, "h": 80}],
                                      image=page)
        assert [c["source_text"] for c in found] == ["保留的字"]

    def test_small_kana_against_a_column_are_its_furigana(self, monkeypatch):
        column = {"x": 200, "y": 40, "w": 40, "h": 220}
        kana = "\u307e\u3061\u304c"
        self._fake(monkeypatch, [(kana, 0.95, (241, 100, 24, 70))])
        assert art.find_art_captions("p.png", "ja", [column], image=_COLOUR_PAGE.copy()) == []
        balloon = {**column, "kind_rule": "detector"}
        assert len(art.find_art_captions("p.png", "ja", [balloon], image=_COLOUR_PAGE.copy())) == 1
        self._fake(monkeypatch, [(kana, 0.95, (300, 100, 24, 70))])
        assert len(art.find_art_captions("p.png", "ja", [column], image=_COLOUR_PAGE.copy())) == 1

    def test_rapidocr_backend_reads_the_lines_and_paddle_adds_only_site_stamps(self, monkeypatch):
        monkeypatch.setattr(ocr, "paddle_lines", lambda page, lang, scale: [
            ("Paddle's own caption", 0.9, (300, 300, 200, 60)),
            ("가장른 미리보가", 0.65, (622, 500, 154, 26))])
        monkeypatch.setattr(ocr, "rapidocr_lines", lambda page, lang, scale: [
            ("保留的字", 0.9, (10, 10, 200, 60)), ("unsure", 0.3, (10, 100, 200, 60))])
        found = art.find_art_captions("p.png", "ko", [], image=_COLOUR_PAGE.copy(),
                                      backend="rapidocr")
        assert [c["source_text"] for c in found] == ["保留的字", "가장른 미리보가"]

    def test_a_stamp_only_paddle_sees_is_not_read_twice_when_rapidocr_sees_it_too(self, monkeypatch):
        stamp = ("구글검색 뉴토끼", 0.9, (620, 520, 160, 18))
        monkeypatch.setattr(ocr, "paddle_lines", lambda page, lang, scale: [stamp])
        monkeypatch.setattr(ocr, "rapidocr_lines", lambda page, lang, scale: [stamp])
        found = art.find_art_captions("p.png", "ko", [], image=_COLOUR_PAGE.copy(), backend="rapidocr")
        assert [c["source_text"] for c in found] == ["구글검색 뉴토끼"]

    def test_the_paddle_stamp_search_can_be_left_out(self, monkeypatch):
        def never(*a, **k):
            raise AssertionError("paddle must not run")
        monkeypatch.setattr(ocr, "paddle_lines", never)
        monkeypatch.setattr(ocr, "rapidocr_lines", lambda page, lang, scale: [
            ("保留的字", 0.9, (10, 10, 200, 60))])
        found = art.find_art_captions("p.png", "zh", [], image=_COLOUR_PAGE.copy(),
                                      backend="rapidocr", find_stamps=False)
        assert [c["source_text"] for c in found] == ["保留的字"]

    def test_without_paddle_installed_the_rapidocr_lines_are_still_used(self, monkeypatch):
        def missing(*a, **k):
            raise ImportError("paddleocr")
        monkeypatch.setattr(ocr, "paddle_lines", missing)
        monkeypatch.setattr(ocr, "rapidocr_lines", lambda page, lang, scale: [
            ("保留的字", 0.9, (10, 10, 200, 60))])
        found = art.find_art_captions("p.png", "zh", [], image=_COLOUR_PAGE.copy(), backend="rapidocr")
        assert [c["source_text"] for c in found] == ["保留的字"]

    def test_specks_and_already_english_text_are_not_captions(self, monkeypatch):
        self._fake(monkeypatch, [
            ("0", 0.9, (10, 10, 40, 40)),
            ("代", 0.9, (10, 100, 45, 45)),
            ("SCHOOL", 0.9, (10, 200, 200, 40)),
            ("魔王来了", 0.9, (200, 10, 150, 60)),
        ])
        found = art.find_art_captions("p.png", "zh", [], image=_COLOUR_PAGE.copy())
        assert [c["source_text"] for c in found] == ["魔王来了"]

    def test_one_big_title_glyph_is_a_caption(self, monkeypatch):
        # A single 呪 filling a cover's corner was dropped as a speck and kept untranslated.
        self._fake(monkeypatch, [("呪", 0.9, (300, 20, 200, 200)), ("代", 0.9, (10, 100, 45, 45))])
        page = np.full((700, 800, 3), (200, 80, 40), np.uint8)
        page[60:180, 340:460] = (245, 245, 250)
        found = art.find_art_captions("p.png", "ja", [], image=page)
        assert [c["source_text"] for c in found] == ["呪"]

    def test_a_pale_shape_of_the_art_read_surely_as_one_big_glyph_is_not_a_caption(self, monkeypatch):
        # A pastel cross and bow read as 十 and 六 had their boxes erased and English set over them.
        self._fake(monkeypatch, [("十", 0.999, (300, 20, 200, 200))])
        page = np.full((700, 800, 3), 255, np.uint8)
        page[20:220, 385:415] = page[105:135, 300:500] = (215, 205, 245)
        found = art.find_art_captions("p.png", "zh", [], image=page)
        assert found == []

    def test_a_thin_big_glyph_and_one_as_light_as_its_ground_are_still_captions(self, monkeypatch):
        self._fake(monkeypatch, [("一", 0.9, (300, 20, 200, 200)), ("口", 0.9, (300, 400, 200, 200))])
        page = np.full((700, 800, 3), (120, 90, 60), np.uint8)
        page[115:125, 320:480] = 255                     # one thin white stroke, 5% of its box
        page[400:600, 300:500] = (60, 160, 60)           # red strokes on green of the same lightness
        page[420:580, 320:340] = page[420:580, 460:480] = (60, 60, 200)
        found = art.find_art_captions("p.png", "zh", [], image=page)
        assert [c["source_text"] for c in found] == ["一", "口"]

    def test_one_big_glyph_read_unsurely_is_not_a_caption(self, monkeypatch):
        # A big shape of the art misread as one simple kanji would have its box erased.
        self._fake(monkeypatch, [("口", 0.65, (300, 20, 200, 200))])
        found = art.find_art_captions("p.png", "ja", [], image=np.full((700, 800, 3), (200, 80, 40), np.uint8))
        assert found == []

    def test_a_small_site_stamp_is_found_so_it_can_be_skipped_and_painted_out(self, monkeypatch):
        self._fake(monkeypatch, [
            ("구글검색 뉴토끼", 0.9, (620, 520, 160, 18)),
            ("작은 글씨", 0.9, (10, 10, 160, 18)),
        ])
        found = art.find_art_captions("p.png", "ko", [], image=_COLOUR_PAGE.copy())
        assert [c["source_text"] for c in found] == ["구글검색 뉴토끼"]

    def test_the_reading_scale_follows_the_width_not_the_height(self, monkeypatch):
        scales = []
        monkeypatch.setattr(ocr, "paddle_lines", lambda page, lang, scale: scales.append(scale) or [])
        for height in (1500, 2560, 5000):
            art.find_art_captions("p.png", "zh", [], image=np.full((height, 1280, 3), (200, 80, 40), np.uint8))
        assert scales and set(scales) == {1.0}

    def test_a_tall_strip_is_read_in_tiles_and_a_line_cut_by_a_tile_edge_is_kept_once_whole(self, monkeypatch):
        tops = [art._line_tiles(4000, 1280)[i][0] for i in range(len(art._line_tiles(4000, 1280)))]
        calls = []

        def paddle_lines(tile, lang, scale):
            top = tops[len(calls)]
            calls.append(tile.shape[0])
            y0, y1 = max(2300, top), min(2380, top + tile.shape[0])
            return [("跨越的标题", 0.9, (10, y0 - top, 600, y1 - y0))] if y1 - y0 >= 28 else []
        monkeypatch.setattr(ocr, "paddle_lines", paddle_lines)
        found = art.find_art_captions("p.png", "zh", [], image=np.full((4000, 1280, 3), (200, 80, 40), np.uint8))
        assert len(calls) == len(tops) and max(calls) <= 1280
        assert all(b - a >= 400 for a, b in zip([t for t in tops][1:], [t + 1280 for t in tops][:-1]))
        assert [(c["y"], c["h"]) for c in found] == [(2300, 80)]

    def test_two_lines_of_one_tile_stay_two_even_when_one_lies_inside_the_other(self):
        lines = [("大标题文字", 0.9, (100, 100, 800, 200)), ("小字说明", 0.9, (150, 150, 200, 40))]
        kept = art._lines_of_page(lambda tile, lang, scale: lines, np.zeros((1000, 1280, 3), np.uint8),
                                  "zh", "rapidocr", False)
        assert [k[0] for k in kept] == ["大标题文字", "小字说明"]

    def test_the_tile_count_is_the_fewest_that_keeps_the_overlap(self):
        assert len(art._line_tiles(1409, 1280)) == 2
        assert len(art._line_tiles(4000, 1280)) == 5
        assert len(art._line_tiles(6000, 3000)) == 3

    def test_tiles_are_spread_evenly_with_room_for_a_tall_display_line(self):
        tiles = art._line_tiles(6000, 1280)
        assert tiles[0][0] == 0 and tiles[-1][1] == 6000
        assert all(b[0] - a[0] > 0 and a[1] - b[0] >= 400 for a, b in zip(tiles, tiles[1:]))

    def test_a_page_a_few_rows_over_one_tile_is_read_once(self, monkeypatch):
        calls = []
        monkeypatch.setattr(ocr, "paddle_lines", lambda tile, lang, scale: calls.append(tile.shape[0]) or [])
        art.find_art_captions("p.png", "zh", [], image=np.full((1300, 1280, 3), (200, 80, 40), np.uint8))
        assert calls == [1300]

    def test_a_non_ascii_page_path_is_decoded_once_and_the_array_is_what_paddle_reads(
            self, tmp_path, monkeypatch):
        path = tmp_path / "页面_0001.png"
        Image.new("RGB", (200, 100), (40, 80, 200)).save(path)
        got = {}

        def paddle_lines(image, lang, scale):
            got["shape"] = image.shape
            return []
        monkeypatch.setattr(ocr, "paddle_lines", paddle_lines)
        art.find_art_captions(str(path), "zh", [])
        assert got["shape"] == (100, 200, 3)


class TestPaddleLines:
    @pytest.fixture
    def fake_paddle(self, monkeypatch):
        import sys
        import types
        seen = {}

        class FakePaddle:
            result = []

            def __init__(self, **kw):
                pass

            def predict(self, source):
                seen["source"] = source
                return self.result
        mod = types.ModuleType("paddleocr")
        mod.PaddleOCR = FakePaddle
        monkeypatch.setitem(sys.modules, "paddleocr", mod)
        monkeypatch.setattr(ocr, "_paddle_line_instances", {}, raising=False)
        return FakePaddle, seen

    def test_reads_the_array_it_is_given_scaled_and_maps_boxes_back(self, fake_paddle):
        paddle, seen = fake_paddle
        paddle.result = [{"rec_texts": ["hi"], "rec_scores": [0.9],
                          "rec_polys": [[[10, 20], [60, 20], [60, 40], [10, 40]]]}]
        out = ocr.paddle_lines(np.zeros((200, 100, 3), np.uint8), "zh", 0.5)
        assert seen["source"].shape == (100, 50, 3)
        assert out == [("hi", 0.9, (20, 40, 100, 40))]

    def test_texts_are_not_paired_with_boxes_when_the_counts_differ(self, fake_paddle):
        paddle, _ = fake_paddle
        paddle.result = [{"rec_texts": ["a", "b"], "rec_scores": [0.9, 0.9],
                          "rec_polys": [[[0, 0], [5, 0], [5, 5], [0, 5]]],
                          "dt_polys": [[[0, 0], [5, 0], [5, 5], [0, 5]]] * 3}]
        assert ocr.paddle_lines(np.zeros((50, 50, 3), np.uint8)) == []


def _coloured_letters_with_dark_rim(page):
    letters = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(letters, "GO", (100, 180), cv2.FONT_HERSHEY_SIMPLEX, 3, 255, 8)
    page[cv2.dilate(letters, np.ones((9, 9), np.uint8)) > 0] = (20, 20, 20)
    page[letters > 0] = (40, 150, 220)


class TestMaskAndStyle:
    def test_mask_covers_the_lettering_and_a_margin_only(self):
        page = _dark_page_with_white_text()
        box = {"x": 90, "y": 140, "w": 330, "h": 80}
        mask = art.caption_mask(page, box)
        assert mask[180, 130] > 0 and mask[5, 5] == 0

    def test_light_lettering_on_dark_gets_its_colour_and_a_glow(self):
        page = _dark_page_with_white_text()
        page[page.max(axis=2) < 50] = (0, 0, 40)  # faint red haze around the letters
        style = art.caption_style(page, {"x": 90, "y": 140, "w": 330, "h": 80})
        assert min(style["fill"]) > 200
        assert style["glow"] is not None
        assert style["align"] == "center" and style["line_h"] > 0

    def test_dark_lettering_on_light_has_no_glow(self):
        page = np.full((300, 600, 3), 235, np.uint8)
        cv2.putText(page, "BOOM", (100, 200), cv2.FONT_HERSHEY_SIMPLEX, 4, (20, 20, 20), 12)
        style = art.caption_style(page, {"x": 90, "y": 120, "w": 330, "h": 100})
        assert style["glow"] is None and max(style["fill"]) < 100

    def test_the_erase_takes_the_coloured_body_of_lettering_the_brightness_cut_misses(self):
        page = np.full((300, 600, 3), (235, 235, 235), np.uint8)
        _coloured_letters_with_dark_rim(page)
        box = {"x": 80, "y": 90, "w": 300, "h": 120}
        plain = art.caption_mask(page, box) > 0
        erase = art.caption_mask(page, box, for_erase=True) > 0
        body = (np.abs(page.astype(int) - (40, 150, 220)).max(axis=2) < 12)
        assert body.any() and erase[body].all()
        assert erase.sum() < 2 * plain.sum()

    def test_lettering_of_one_strong_colour_keeps_that_colour(self):
        page = np.full((300, 600, 3), (235, 235, 235), np.uint8)
        _coloured_letters_with_dark_rim(page)
        style = art.caption_style(page, {"x": 80, "y": 90, "w": 300, "h": 120})
        assert style["fill"][0] > 150 and style["fill"][2] < 80      # RGB: orange-gold, not the dark rim

    def test_caption_without_a_glow_gets_a_soft_halo_beside_its_outline(self, monkeypatch):
        def draw(flat=False):
            page = np.full((120, 300, 3), (120, 120, 120), np.uint8)
            if not flat:
                page[:, ::6] = (30, 30, 30)       # busy ground
            return np.asarray(art.draw_caption(Image.fromarray(page), {"x": 10, "y": 10, "w": 280, "h": 100},
                                                "HELLO", {"fill": (255, 255, 255), "glow": None, "line_h": 60}))
        with_halo = draw().astype(int)
        monkeypatch.setattr(art, "_CAPTION_HALO_STRENGTH", 0)
        without = draw().astype(int)
        assert (with_halo.sum(axis=2) < without.sum(axis=2) - 30).any()

    def test_a_caption_on_a_plain_ground_keeps_its_outline_look_with_no_halo(self, monkeypatch):
        def draw():
            page = np.full((120, 300, 3), (120, 120, 120), np.uint8)
            return np.asarray(art.draw_caption(Image.fromarray(page), {"x": 10, "y": 10, "w": 280, "h": 100},
                                                "HELLO", {"fill": (255, 255, 255), "glow": None, "line_h": 60}))
        plain = draw()
        monkeypatch.setattr(art, "_CAPTION_HALO_STRENGTH", 0)
        assert (plain == draw()).all()

    def test_the_erase_never_covers_less_than_the_plain_mask_on_antialiased_white_lettering(self):
        page = np.zeros((300, 600, 3), np.uint8)
        cv2.putText(page, "BOOM", (60, 200), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 8, cv2.LINE_AA)
        page = cv2.GaussianBlur(page, (0, 0), 2)
        box = {"x": 40, "y": 100, "w": 500, "h": 130}
        plain = art.caption_mask(page, box) > 0
        erase = art.caption_mask(page, box, for_erase=True) > 0
        assert not (plain & ~erase).any()

    def test_a_red_tag_overlapping_a_neutral_title_is_still_kept_by_the_erase(self):
        page = np.full((200, 600, 3), (235, 235, 235), np.uint8)
        cv2.putText(page, "TITLE", (20, 130), cv2.FONT_HERSHEY_SIMPLEX, 2.5, (20, 20, 20), 6, cv2.LINE_AA)
        page[60:140, 400:470] = (30, 30, 200)
        box = {"x": 10, "y": 40, "w": 480, "h": 120}
        erase = art.caption_mask(page, box, for_erase=True) > 0
        assert not erase[70:130, 410:460].any()

    def test_the_erase_takes_the_pale_body_of_outlined_lettering_on_a_light_ground(self):
        page = np.full((300, 600, 3), (215, 205, 250), np.uint8)       # pale pink ground
        letters = np.zeros(page.shape[:2], np.uint8)
        cv2.putText(letters, "OK", (100, 200), cv2.FONT_HERSHEY_SIMPLEX, 4, 255, 14)
        page[cv2.dilate(letters, np.ones((9, 9), np.uint8)) > 0] = (30, 20, 20)
        page[letters > 0] = (255, 255, 255)                                # white body, dark outline
        box = {"x": 80, "y": 90, "w": 400, "h": 140}
        erase = art.caption_mask(page, box, for_erase=True) > 0
        body = letters > 0
        assert erase[body].mean() > 0.95

    def test_line_layout_reads_left_alignment_and_line_height(self):
        ink = np.zeros((100, 200), bool)
        ink[10:30, 0:150] = True
        ink[50:70, 0:100] = True
        height, align = art._line_layout(ink, {"x": 0, "y": 0, "w": 200, "h": 100})
        assert (height, align) == (20, "left")

    def test_vertical_text_uses_its_column_width(self):
        ink = np.ones((300, 40), bool)
        assert art._line_layout(ink, {"x": 0, "y": 0, "w": 40, "h": 300}) == (40, "center")

    @pytest.mark.parametrize("w, h, text, size", [
        (60, 140, "\u3042\u3044\u3046\u3048", 35),                          # one column with furigana beside it
        (80, 160, "\u3042\u3044\u3046\u3048\u3042\u3044\u3046\u3048", 40),  # two columns read as one line
        (80, 160, "\u3042\u3044\u3046\u3048\n\u3042\u3044", 40),
        (30, 160, "\u3042\u3044", 30),                                      # never wider than the box
    ])
    def test_the_size_of_a_column_comes_from_its_letters(self, w, h, text, size):
        box = {"x": 0, "y": 0, "w": w, "h": h, "source_text": text}
        assert art._line_layout(np.ones((h, w), bool), box) == (size, "center")


class TestStrokeWeight:
    @staticmethod
    def _bars(width):
        ink = np.zeros((60, 200), bool)
        for x in range(10, 190, 30):
            ink[:, x:x + width] = True
        return ink

    def test_thin_strokes_are_regular_and_thick_strokes_bold(self):
        assert art._stroke_weight(self._bars(3), 60) == "regular"
        assert art._stroke_weight(self._bars(14), 60) == "bold"

    def test_caption_style_carries_the_weight_of_the_lettering(self):
        def style_of(width):
            page = np.full((300, 600, 3), 235, np.uint8)
            for x in range(100, 400, 60):
                page[120:200, x:x + width] = (20, 20, 20)
            return art.caption_style(page, {"x": 90, "y": 110, "w": 330, "h": 100})["weight"]
        assert (style_of(4), style_of(16)) == ("regular", "bold")


class TestPaintOut:
    def test_without_the_model_opencv_paints_and_reports_it(self, monkeypatch):
        monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda b: "opencv")
        page = _dark_page_with_white_text()
        done_by_model = art.paint_out_captions(page, [{"x": 90, "y": 140, "w": 330, "h": 80}])
        assert done_by_model is False
        assert page[180, 130].max() < 100        # the letters are gone

    def test_a_caption_too_large_for_the_model_falls_back_alone(self, monkeypatch):
        monkeypatch.setattr(art, "_paint_out_over_dark_art", lambda page, box: False)
        monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda b: "ml")

        def too_big(roi, mask, **kw):
            raise ValueError("too large")
        monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", too_big)
        page = _dark_page_with_white_text()
        assert art.paint_out_captions(page, [{"x": 90, "y": 140, "w": 330, "h": 80}]) is False
        assert page[180, 130].max() < 100

    def test_the_model_result_is_used_and_never_downloads(self, monkeypatch):
        monkeypatch.setattr(art, "_paint_out_over_dark_art", lambda page, box: False)
        monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda b: "ml")
        kwargs = {}

        def fake(roi, mask, **kw):
            kwargs.update(kw)
            return np.full_like(roi, 7)
        monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", fake)
        page = _dark_page_with_white_text()
        assert art.paint_out_captions(page, [{"x": 90, "y": 140, "w": 330, "h": 80}]) is True
        assert kwargs == {"allow_download": False}
        assert page[180, 130].tolist() == [7, 7, 7]


class TestDrawCaption:
    def test_english_lands_inside_the_original_box_in_the_original_colour(self):
        img = Image.new("RGB", (600, 400), (0, 0, 0))
        box = {"x": 90, "y": 140, "w": 330, "h": 80}
        art.draw_caption(img, box, "The Demon King",
                         {"fill": (255, 40, 40), "glow": None, "line_h": 60, "align": "center"})
        arr = np.array(img)
        inked = np.argwhere(arr[:, :, 0] > 200)
        assert len(inked)
        assert inked[:, 1].min() >= box["x"] - 40 and inked[:, 1].max() <= box["x"] + box["w"] + 40
        assert arr[:, :, 1].max() < 100         # only the fill colour, no white

    def test_vertical_caption_reads_across_its_centre(self):
        img = Image.new("RGB", (800, 600), (0, 0, 0))
        box = {"x": 300, "y": 100, "w": 100, "h": 400}
        art.draw_caption(img, box, "Demon King", {"fill": (255, 255, 255), "glow": None,
                                                  "line_h": 100, "align": "center"})
        cols = np.argwhere(np.array(img).max(axis=2) > 200)[:, 1]
        assert cols.min() < box["x"] and cols.max() > box["x"] + box["w"]

    def test_a_translation_with_nothing_to_draw_does_not_stop_the_page(self):
        img = Image.new("RGB", (400, 300), (0, 0, 0))
        art.draw_caption(img, {"x": 170, "y": 60, "w": 60, "h": 140}, "\U0001f600",
                         {"fill": (255, 255, 255), "glow": None})
        assert img.size == (400, 300)

    def test_a_few_words_go_down_the_column_and_not_across_the_art_beside_it(self):
        img = Image.new("RGB", (400, 300), (0, 0, 0))
        art.draw_caption(img, {"x": 170, "y": 60, "w": 60, "h": 140}, "But if he",
                         {"fill": (255, 255, 255), "glow": None, "line_h": 35, "align": "center"})
        cols = np.argwhere(np.array(img).max(axis=2) > 200)[:, 1]
        assert cols.min() > 155 and cols.max() < 245


class TestDetectAndOcrWithCaptions:
    @pytest.fixture
    def page_file(self, tmp_path):
        path = tmp_path / "p.png"
        Image.new("RGB", (300, 300), (30, 30, 30)).save(path)
        return str(path)

    @pytest.fixture(autouse=True)
    def no_bubbles(self, monkeypatch):
        monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [])

    def test_off_by_default_it_never_looks_for_captions(self, page_file, monkeypatch):
        def boom(*a, **k):
            raise AssertionError("captions searched")
        monkeypatch.setattr(art, "find_art_captions", boom)
        bubbles, notes = scanlate.detect_and_ocr_page(page_file, "zh")
        assert bubbles == []

    def test_the_page_ocr_backend_picks_who_reads_the_captions(self, page_file, monkeypatch):
        seen = []
        monkeypatch.setattr(art, "find_art_captions",
                            lambda *a, **k: seen.append(k["backend"]) or [])
        scanlate.detect_and_ocr_page(page_file, "zh", ocr_backend="rapidocr", art_captions=True)
        scanlate.detect_and_ocr_page(page_file, "zh", ocr_backend="paddle", art_captions=True)
        assert seen == ["rapidocr", "paddle"]

    def test_on_it_returns_caption_regions_that_need_translating(self, page_file, monkeypatch):
        monkeypatch.setattr(art, "find_art_captions", lambda *a, **k: [
            {"x": 10, "y": 20, "w": 200, "h": 50, "source_text": "世界破裂"},
            {"x": 10, "y": 100, "w": 30, "h": 150, "source_text": "魔王"}])
        bubbles, notes = scanlate.detect_and_ocr_page(page_file, "zh", art_captions=True)
        assert [b["kind"] for b in bubbles] == ["caption", "caption"]
        assert [b["source_text"] for b in bubbles] == ["世界破裂", "魔王"]
        assert [b["orientation"] for b in bubbles] == ["horizontal", "vertical"]
        assert all(b["translated_text"] == "" and not b["skip"] for b in bubbles)

    def test_a_detector_failure_keeps_the_page_and_adds_a_note(self, page_file, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("paddle broke")
        monkeypatch.setattr(art, "find_art_captions", boom)
        bubbles, notes = scanlate.detect_and_ocr_page(page_file, "zh", art_captions=True)
        assert bubbles == [] and any("Captions on the art" in m for _, m in notes)
        assert not any("paddle broke" in m for _, m in notes)

    def test_a_missing_first_reader_hands_the_page_to_the_other_one(self, page_file, monkeypatch):
        tried = []

        def find(*a, **k):
            tried.append(k["backend"])
            if k["backend"] == "paddle":
                raise ModuleNotFoundError("paddleocr")
            return [{"x": 10, "y": 20, "w": 200, "h": 50, "source_text": "世界破裂"}]
        monkeypatch.setattr(art, "find_art_captions", find)
        # RapidOCR's models are on disk here, so it may be offered as the second reader.
        monkeypatch.setattr(scanlate, "caption_line_backend",
                            lambda lang, backend: "rapidocr" if backend == "manga_ocr" else backend)
        bubbles, notes = scanlate.detect_and_ocr_page(page_file, "zh", ocr_backend="paddle", art_captions=True)
        assert tried == ["paddle", "rapidocr"]
        assert [b["source_text"] for b in bubbles] == ["世界破裂"] and notes == []

    def test_with_no_reader_installed_the_note_says_so(self, page_file, monkeypatch):
        def missing(*a, **k):
            raise ModuleNotFoundError("paddleocr")
        monkeypatch.setattr(art, "find_art_captions", missing)
        bubbles, notes = scanlate.detect_and_ocr_page(page_file, "zh", art_captions=True)
        assert bubbles == [] and any("no reader for them is installed" in m for _, m in notes)

    def test_rapidocr_is_not_started_as_the_second_reader_without_its_models(self, page_file, monkeypatch):
        tried = []

        def find(*a, **k):
            tried.append(k["backend"])
            raise ModuleNotFoundError("paddleocr")
        monkeypatch.setattr(art, "find_art_captions", find)
        monkeypatch.setattr(scanlate, "caption_line_backend", lambda lang, backend: None if backend == "manga_ocr" else backend)
        scanlate.detect_and_ocr_page(page_file, "zh", ocr_backend="paddle", art_captions=True)
        assert tried == ["paddle"]

    def test_a_real_failure_after_a_missing_reader_is_named_not_called_a_missing_reader(self, page_file, monkeypatch):
        def find(*a, **k):
            if k["backend"] == "paddle":
                raise ModuleNotFoundError("paddleocr")
            raise RuntimeError("models broke")
        monkeypatch.setattr(art, "find_art_captions", find)
        monkeypatch.setattr(scanlate, "caption_line_backend",
                            lambda lang, backend: "rapidocr" if backend == "manga_ocr" else backend)
        _, notes = scanlate.detect_and_ocr_page(page_file, "zh", ocr_backend="paddle", art_captions=True)
        assert any("RuntimeError" in m for _, m in notes)


class TestProcessPageWithCaptions:
    def test_caption_is_painted_out_and_english_drawn(self, tmp_path, monkeypatch):
        monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda b: "opencv")
        src = tmp_path / "p.png"
        cv2.imwrite(str(src), _dark_page_with_white_text())
        box = {"x": 90, "y": 140, "w": 330, "h": 80, "kind": "caption", "skip": False,
               "translated_text": "BANG", "font_size": 18, "source_text": "砰"}
        notes = []
        out = tmp_path / "out.png"
        scanlate_render.process_page(str(src), [box], str(out), notes=notes)
        assert out.exists()
        assert any(code == "inpaint_fallback" for _, code, _ in
                   [n if len(n) == 3 else (n[0], "", n[1]) for n in notes])

    def test_a_caption_without_english_is_left_alone(self, tmp_path):
        src = tmp_path / "p.png"
        page = _dark_page_with_white_text()
        cv2.imwrite(str(src), page)
        box = {"x": 90, "y": 140, "w": 330, "h": 80, "kind": "caption", "skip": False,
               "translated_text": "", "font_size": 18, "source_text": "砰"}
        out = tmp_path / "out.png"
        scanlate_render.process_page(str(src), [box], str(out))
        assert np.array_equal(cv2.imread(str(out))[180, 130], page[180, 130])


class TestCaptionAcrossPages:
    UPPER = {"x": 100, "y": 940, "w": 400, "h": 60}
    LOWER = {"x": 120, "y": 0, "w": 380, "h": 40}

    def test_a_caption_cut_by_the_page_break_continues_on_the_next_page(self):
        assert art.continues_across_pages(self.UPPER, self.LOWER, 1000)

    def test_captions_away_from_the_edges_or_apart_sideways_do_not_join(self):
        assert not art.continues_across_pages({**self.UPPER, "y": 500}, self.LOWER, 1000)
        assert not art.continues_across_pages(self.UPPER, {**self.LOWER, "y": 200}, 1000)
        assert not art.continues_across_pages(self.UPPER, {**self.LOWER, "x": 700}, 1000)

    def test_vertical_columns_do_not_join(self):
        column = {"x": 100, "y": 700, "w": 40, "h": 300}
        assert not art.continues_across_pages(column, self.LOWER, 1000)

    def test_the_english_is_cut_at_a_word_by_the_share_of_source(self):
        assert art.split_by_source_share("one two three four", "abc", "abc") == ("one two", "three four")
        assert art.split_by_source_share("one two three four", "abcdef", "ab") == ("one two three", "four")

    def test_a_single_word_cannot_be_split(self):
        assert art.split_by_source_share("Hello", "ab", "ab") is None


def _outlined_red_lettering_on_dark_art():
    page = np.full((400, 600, 3), (15, 20, 45), np.uint8)
    fill = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(fill, "FIRE", (90, 230), cv2.FONT_HERSHEY_SIMPLEX, 3, 255, 8)
    outline = cv2.dilate(fill, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13)))
    page[outline > 0] = (255, 255, 255)
    page[fill > 0] = (40, 20, 150)
    return page


def test_outlined_lettering_on_dark_art_is_erased_to_the_art_tone():
    # The brightness cut-off only finds the white outline, so the red fill and the
    # glow used to survive as ghost letters under the English.
    page = _outlined_red_lettering_on_dark_art()
    box = {"x": 70, "y": 120, "w": 460, "h": 140}
    scanlate_inpaint.inpaint_region(None, box, image=page, spare_art=True, backend="cv")
    erased = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    assert int(erased.max()) < 90
    assert abs(float(erased.mean()) - 30) < 15


def test_a_sign_region_on_dark_art_is_painted_out_without_spare_art():
    page = _outlined_red_lettering_on_dark_art()
    box = {"x": 70, "y": 120, "w": 460, "h": 140}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend="cv", on_art=True)
    erased = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    assert int(erased.max()) < 90


def test_a_sign_with_pale_lettering_on_coloured_art_is_erased_without_blanking_the_art():
    page = np.full((300, 400, 3), (30, 110, 230), np.uint8)
    cv2.putText(page, "HELLO", (60, 160), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 8)
    box = {"x": 40, "y": 90, "w": 320, "h": 100}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend="cv", on_art=True)
    assert int(page[90:190, 40:360].min(axis=2).max()) < 150
    assert abs(int(page[250, 20, 0]) - 30) < 5


def test_a_box_full_of_coloured_bright_art_is_not_painted_out_as_lettering():
    page = np.full((300, 400, 3), (15, 20, 45), np.uint8)
    page[40:260, 60:340] = (0, 140, 255)
    assert scanlate_inpaint._dark_art_fill(page, 50, 30, 300, 240) is None


def test_a_balloon_with_an_outline_does_not_use_the_art_fill(monkeypatch):
    page = _outlined_red_lettering_on_dark_art()
    called = []
    monkeypatch.setattr(scanlate_inpaint, "_dark_art_fill",
                        lambda *a, **k: called.append(1))
    inside = np.ones((140, 460), bool)
    scanlate_inpaint.inpaint_region(None, {"x": 70, "y": 120, "w": 460, "h": 140}, image=page,
                                    inside=inside, spare_art=True, backend="cv")
    assert not called


def test_outlined_caption_on_dark_art_is_painted_out_with_the_art_tone_without_the_model(monkeypatch):
    # Captions never pass through inpaint_region, so they need the same art fill
    # or the model smears a grey patch over the art.
    def no_model(*a, **k):
        raise AssertionError("the art fill should have handled this caption")
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", no_model)
    page = _outlined_red_lettering_on_dark_art()
    box = {"x": 70, "y": 120, "w": 460, "h": 140}
    art.paint_out_captions(page, [box])
    erased = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    assert int(erased.max()) < 90
    assert abs(float(erased.mean()) - 30) < 15


def test_a_large_sign_on_mid_tone_art_is_not_filled_with_black():
    # The lettered block is wider than the fill's blur reaches, which used to fade
    # the fill to black in its middle.
    page = np.full((420, 700, 3), (70, 80, 90), np.uint8)
    for row, y in enumerate((130, 210, 290)):
        cv2.putText(page, "WWWWWWWWWWWW", (60, y), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (255, 255, 255), 14)
    box = {"x": 40, "y": 60, "w": 620, "h": 270}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend="cv", on_art=True)
    erased = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    assert float(erased.mean()) > 60
    assert int(erased.min()) > 45


def test_the_art_fill_fades_in_from_the_box_edge_instead_of_leaving_a_seam():
    page = np.full((420, 700, 3), (70, 80, 90), np.uint8)
    page[:, :350] = (40, 70, 60)
    before = page.copy()
    for y in (130, 210, 290):
        cv2.putText(page, "WWWWWWWWWWWW", (60, y), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (255, 255, 255), 14)
    box = {"x": 40, "y": 60, "w": 620, "h": 270}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend="cv", on_art=True)
    edge = page[box["y"] - 4, 100:600].astype(int)
    assert np.abs(edge - before[box["y"] - 4, 100:600]).max() == 0


def test_a_dark_art_sign_goes_through_lama_when_the_model_is_usable(monkeypatch):
    page = _outlined_red_lettering_on_dark_art()
    seen = {}

    def fake_lama(roi, mask, hf_token=None, allow_download=True):
        seen["mask_area"] = int((mask > 0).sum())
        return np.full_like(roi, 25)

    monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint", fake_lama)
    box = {"x": 70, "y": 120, "w": 460, "h": 140}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend="ml", on_art=True)
    assert seen["mask_area"] > 0
    erased = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    assert int(erased.max()) < 90


@pytest.mark.parametrize("backend", ["cv", "ml"])
def test_coloured_lettering_on_a_plain_black_notice_is_erased_to_black(monkeypatch, backend):
    # A yellow headline over white lines on a black disclaimer page: the yellow is too
    # saturated to pass as pale lettering, so it stayed under the English, and LaMa left
    # grey blocks where the white lines were.
    monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint",
                        lambda roi, mask, hf_token=None, allow_download=True: np.full_like(roi, 60))
    page = np.zeros((500, 600, 3), np.uint8)
    cv2.putText(page, "NOTICE", (120, 150), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (40, 220, 250), 10)
    for y in (240, 300, 360):
        cv2.putText(page, "lorem ipsum", (130, y), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
    box = {"x": 80, "y": 60, "w": 440, "h": 340}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend=backend, on_art=True)
    assert int(page.max()) < 25


def test_a_dark_art_sign_falls_back_to_the_tone_fill_when_lama_fails(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no weights")
    monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint", broken)
    page = _outlined_red_lettering_on_dark_art()
    box = {"x": 70, "y": 120, "w": 460, "h": 140}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend="ml", spare_art=True)
    erased = page[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]]
    assert int(erased.max()) < 90


def test_dark_art_lama_mask_covers_the_letters_but_not_pale_art_beside_them():
    page = np.full((300, 500, 3), (45, 30, 20), np.uint8)
    page[:, 200:300] = (120, 160, 190)
    cv2.putText(page, "HELLO", (20, 160), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 6)
    mask = scanlate_inpaint._dark_art_stroke_mask(page)
    assert mask[:, 230:270].max() == 0 or mask[:, 230:270].mean() < 5
    assert mask[120:170, 20:190].mean() > 40


def _region(kind, text, x=0, y=0, w=100, h=100):
    return {"kind": kind, "source_text": text, "x": x, "y": y, "w": w, "h": h}


def test_a_balloon_box_on_the_titles_own_glyph_is_dropped_when_the_caption_covers_it():
    # The detector boxed one glyph of a logo title as a balloon; the caption holds the whole title.
    glyph = _region("bubble", "的", 10, 10, 30, 30)
    caption = _region("caption", "重生佣兵王的复仇", 0, 0, 200, 200)
    assert scanlate.drop_parts_of_captions([glyph], [caption]) == []


def test_a_real_balloon_inside_a_caption_keeps_its_own_lettering():
    balloon = _region("bubble", "快跑！", 10, 10, 30, 30)
    caption = _region("caption", "重生佣兵王的复仇", 0, 0, 200, 200)
    assert scanlate.drop_parts_of_captions([balloon], [caption]) == [balloon]


def test_a_blank_balloon_inside_a_caption_is_kept():
    blank = _region("bubble", "", 10, 10, 30, 30)
    caption = _region("caption", "重生佣兵王的复仇", 0, 0, 200, 200)
    assert scanlate.drop_parts_of_captions([blank], [caption]) == [blank]


def _page_with_black_title_and_red_tag():
    page = np.full((300, 600, 3), (240, 200, 180), np.uint8)             # pale blue sky (BGR)
    cv2.putText(page, "TITLE", (20, 150), cv2.FONT_HERSHEY_SIMPLEX, 3, (10, 10, 10), 14)
    cv2.rectangle(page, (500, 40), (560, 160), (40, 40, 200), -1)         # solid red tag
    return page


def test_a_solid_coloured_tag_in_the_title_box_is_found_and_the_english_stays_clear_of_it():
    page = _page_with_black_title_and_red_tag()
    box = {"x": 10, "y": 30, "w": 570, "h": 200}
    assert art.decoration_blocks(page, box) == [(500, 40, 561, 161)]
    room = art.clear_of_decoration(page, box)
    assert room["x"] == 10 and room["x"] + room["w"] <= 500 - 8


def test_boxes_cut_round_decoration_and_rules_hold_plain_ints():
    """Pillow 13.1 refuses numpy integers in a crop box, and these edges come from OpenCV's
    numpy stats: every caption and sign on such a page failed to letter."""
    box = {"x": 10, "y": 30, "w": 570, "h": 200}
    clear = art.clear_of_decoration(_page_with_black_title_and_red_tag(), box)
    assert clear != box
    ruled = np.full((300, 300, 3), 20, np.uint8)
    cv2.line(ruled, (20, 40), (280, 40), (30, 30, 220), 3)
    cv2.line(ruled, (20, 220), (280, 220), (30, 30, 220), 3)
    cut = art.between_rules(ruled, {"x": 0, "y": 0, "w": 300, "h": 300})
    assert cut["y"] > 0
    assert all(type(v) is int for v in (clear["x"], clear["w"], cut["y"], cut["h"]))


def test_the_tag_is_not_painted_out_with_the_title():
    page = _page_with_black_title_and_red_tag()
    mask = art.caption_mask(page, {"x": 10, "y": 30, "w": 570, "h": 200})
    assert not mask[40:160, 500:560].any()
    assert mask[110:150, 40:120].any()                                    # the title still is


def test_a_balloon_box_on_a_glyph_with_a_stray_ocr_digit_is_dropped():
    glyph = {"kind": "bubble", "source_text": "的\n7", "x": 10, "y": 10, "w": 30, "h": 30}
    caption = {"kind": "caption", "source_text": "重生佣兵王的复仇", "x": 0, "y": 0, "w": 200, "h": 200}
    assert scanlate.drop_parts_of_captions([glyph], [caption]) == []


def test_dark_caption_lettering_gets_a_light_thin_outline_not_a_fat_dark_one():
    base = Image.new("RGB", (300, 120), (200, 200, 200))
    dark, light = base.copy(), base.copy()
    box = {"x": 10, "y": 10, "w": 280, "h": 100}
    art.draw_caption(dark, box, "TITLE", {"fill": (20, 20, 20), "glow": None})
    art.draw_caption(light, box, "TITLE", {"fill": (240, 240, 240), "glow": None})
    inked = lambda im: int((np.asarray(im.convert("L")) < 100).sum())
    assert inked(dark) < inked(light)                                       # no dark outline fattening the dark fill


def _title_caption():
    caption = _region("caption", "超視覚警察", 0, 0, 400, 200)
    caption["line_boxes"] = [{"x": 0, "y": 0, "w": 400, "h": 90}]
    return caption


def test_a_misread_glyph_on_the_titles_own_line_is_dropped():
    # 察 of the title read as 祭, or manga-ocr's "そんな": not in the caption's text, yet only a
    # piece of the title, and its English was set over the title's.
    for text in ("祭", "そんな", "超視\nちょう\nてい", "．．．"):
        glyph = _region("bubble", text, 10, 10, 60, 70)
        assert scanlate.drop_parts_of_captions([glyph], [_title_caption()]) == [], text


def test_a_balloon_inside_the_caption_box_but_off_its_lines_is_kept():
    balloon = _region("bubble", "快跑！", 300, 120, 60, 60)
    assert scanlate.drop_parts_of_captions([balloon], [_title_caption()]) == [balloon]


def test_the_caption_lines_are_not_kept_on_the_saved_region():
    caption = _title_caption()
    assert "line_boxes" not in scanlate.with_captions([], [caption])[0]


def test_title_glyphs_boxed_as_balloons_do_not_count_toward_the_caption_limit():
    regions = [_region("bubble", t) for t in ("祭", "三", "覚", "え", "")] + [_region("sign", "新連載")]
    assert scanlate._balloons_with_lines(regions) == 0
    assert scanlate._balloons_with_lines([_region("bubble", "あれ？"), _region("thought", "糸が")]) == 2


def _mid_grey_wall_with_dark_and_white_title():
    page = np.full((400, 700, 3), 165, np.uint8)
    cv2.line(page, (0, 120), (699, 120), (60, 60, 60), 6)                     # a rail across the wall
    cv2.putText(page, "DARK", (80, 140), cv2.FONT_HERSHEY_SIMPLEX, 3, (10, 10, 10), 14)
    cv2.putText(page, "WHITE", (80, 280), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 14)
    cv2.line(page, (0, 330), (699, 230), (250, 250, 250), 1)                  # a light ray across it
    return page


def test_white_and_dark_title_words_on_a_mid_grey_wall_are_both_painted_out():
    page = _mid_grey_wall_with_dark_and_white_title()
    mask = art.caption_mask(page, {"x": 60, "y": 50, "w": 520, "h": 260})
    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    assert mask[gray < 30].mean() > 0.9 * 255                                 # the dark word
    assert mask[gray > 240][:2000].mean() > 0.6 * 255                         # the white word
    assert not mask[120, 650]                                                 # the rail past the title


def test_the_paper_of_a_box_beside_a_title_on_a_mid_grey_wall_is_kept():
    page = _mid_grey_wall_with_dark_and_white_title()
    page[0:400, 600:700] = 255                                                # a narration box's paper
    mask = art.caption_mask(page, {"x": 60, "y": 50, "w": 560, "h": 260})
    assert not mask[100:300, 640:700].any()


def test_heavy_black_lettering_that_fills_its_box_on_pale_art_is_erased(monkeypatch):
    # The black strokes are most of the box, so the box read as a dark ground: the pale art
    # between the letters was painted out instead, and the letters stayed as black blocks.
    monkeypatch.setattr(scanlate_inpaint, "_run_ml_inpaint",
                        lambda roi, mask, hf_token=None, allow_download=True: np.full_like(roi, 170))
    page = np.full((300, 700, 3), 170, np.uint8)
    for x in range(0, 700, 37):
        cv2.line(page, (x, 0), (x + 60, 299), (90, 90, 90), 1)                 # the art's own lines
    cv2.putText(page, "NEW", (60, 220), cv2.FONT_HERSHEY_SIMPLEX, 5.5, (25, 25, 25), 45)
    box = {"x": 60, "y": 70, "w": 500, "h": 170}
    scanlate_inpaint.inpaint_region(None, box, image=page, backend="ml", on_art=True)
    erased = cv2.cvtColor(page[70:240, 60:560], cv2.COLOR_BGR2GRAY)
    assert (erased < 50).mean() < 0.02


def test_a_black_strip_with_white_lettering_is_not_taken_for_heavy_black_lettering():
    page = np.full((300, 200, 3), 170, np.uint8)
    page[20:280, 80:120] = 0
    assert scanlate_inpaint._heavy_dark_lettering(page, 80, 20, 40, 260) is None


def test_a_caption_is_repainted_with_art_round_it_and_only_its_lettering_changes(monkeypatch):
    seen = {}

    def model(roi, mask, **kwargs):
        seen["shape"], seen["masked"] = roi.shape[:2], int((mask > 0).sum())
        return np.full_like(roi, 255)

    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", model)
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "ml")
    page = np.full((400, 600, 3), (200, 150, 120), np.uint8)
    page[:, :, 1] = np.linspace(110, 170, 600)      # flat ground is filled without the model
    cv2.putText(page, "TITLE", (120, 220), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 10)
    before = page.copy()
    art.paint_out_captions(page, [{"x": 100, "y": 130, "w": 400, "h": 140}])
    changed = (page != before).any(axis=2)
    ys, xs = np.nonzero(changed)
    assert seen["masked"] and seen["shape"][0] > ys.max() - ys.min() + 1
    assert seen["shape"][1] > xs.max() - xs.min() + 1
    assert changed.sum() <= seen["masked"]


def test_a_caption_at_the_page_edge_is_kept_inside_the_page():
    from PIL import Image
    style = {"fill": (255, 255, 255), "glow": None}

    def lit(width, box):
        img = Image.new("RGB", (width, 100), (0, 0, 0))
        art.draw_caption(img, box, "Placeholder", style)
        return int((np.asarray(img.convert("L")) > 200).sum())

    whole = lit(300, {"x": 144, "y": 20, "w": 12, "h": 40})
    assert whole > 0
    assert lit(300, {"x": 0, "y": 20, "w": 12, "h": 40}) == whole
    assert lit(300, {"x": 288, "y": 20, "w": 12, "h": 40}) == whole


def _curtain(h=400, w=600):
    """Dark red art with folds and grain, the texture a box-wide tone fill blurs away."""
    rng = np.random.default_rng(7)
    fold = np.sin(np.arange(w) / 9.0)[None, :].repeat(h, 0) * 35
    page = np.zeros((h, w, 3), np.float32)
    page[..., 2] = 120 + fold + rng.normal(0, 14, (h, w))
    page[..., 1] = 18 + fold * 0.2 + rng.normal(0, 6, (h, w))
    page[..., 0] = 22 + fold * 0.2 + rng.normal(0, 6, (h, w))
    return page.clip(0, 255).astype(np.uint8)


def _white_title_on_curtain():
    art_only = _curtain()
    page = art_only.copy()
    cv2.putText(page, "ABC", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 3.2, (255, 255, 255), 9)
    lettering = (np.abs(page.astype(int) - art_only).sum(axis=2) > 30)
    return page, art_only, lettering


def _model_returning(art_only, seen):
    def model(roi, mask, **kwargs):
        seen.append(int((mask > 0).sum()))
        return np.full_like(roi, 40)
    return model


def test_a_caption_on_textured_dark_art_is_repainted_by_the_model_letter_by_letter(monkeypatch):
    # The tone fill blurred the whole box into a flat patch (texture 19.6 -> 4.5 on a curtain).
    page, art_only, lettering = _white_title_on_curtain()
    seen = []
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", _model_returning(art_only, seen))
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "ml")
    box = {"x": 140, "y": 120, "w": 230, "h": 100}
    assert art.paint_out_captions(page, [box]) is True
    assert seen and seen[0] < 0.6 * box["w"] * box["h"]
    inside = np.zeros(lettering.shape, bool)
    inside[box["y"]:box["y"] + box["h"], box["x"]:box["x"] + box["w"]] = True
    clear_of_letters = inside & ~cv2.dilate(lettering.astype(np.uint8), np.ones((25, 25), np.uint8)).astype(bool)
    assert np.array_equal(page[clear_of_letters], art_only[clear_of_letters])
    assert int(page[lettering].min(axis=1).max()) < 120


def test_strokes_crossing_the_caption_box_edge_are_repainted_too(monkeypatch):
    # The tone fill faded out at the box edge, and the letters' edges showed there as ghosts.
    page, art_only, lettering = _white_title_on_curtain()
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", _model_returning(art_only, []))
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "ml")
    ys, xs = np.nonzero(lettering)
    tight = {"x": int(xs.min()) + 6, "y": int(ys.min()) + 6,
             "w": int(xs.max() - xs.min()) - 12, "h": int(ys.max() - ys.min()) - 12}
    art.paint_out_captions(page, [tight])
    assert int(page[lettering].min(axis=1).max()) < 120


def test_without_the_model_textured_dark_art_still_gets_the_tone_fill(monkeypatch):
    page, art_only, lettering = _white_title_on_curtain()
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "cv")
    art.paint_out_captions(page, [{"x": 140, "y": 120, "w": 230, "h": 100}])
    assert int(page[lettering].min(axis=1).max()) < 160


def test_a_model_failure_on_dark_art_falls_back_to_the_tone_fill_and_says_so(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("no weights")
    page, art_only, lettering = _white_title_on_curtain()
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", broken)
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "ml")
    assert art.paint_out_captions(page, [{"x": 140, "y": 120, "w": 230, "h": 100}]) is False
    assert int(page[lettering].min(axis=1).max()) < 160


def test_big_outlined_lettering_filling_its_box_is_judged_by_the_art_round_it():
    # White outlines and pink bodies filled the box, its median read as a light ground, and
    # the dark curtain round the letters was erased as ink while the letters stayed.
    page = _curtain()
    core = np.zeros(page.shape[:2], np.uint8)
    cv2.putText(core, "ABC", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 3.2, 255, 9)
    page[cv2.dilate(core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))) > 0] = (255, 255, 255)
    page[core > 0] = (150, 90, 235)
    box = {"x": 145, "y": 105, "w": 200, "h": 105}
    gray = cv2.cvtColor(page[105:210, 145:345], cv2.COLOR_BGR2GRAY)
    assert not scanlate_inpaint.background_is_dark(gray)
    assert art._ground_is_dark(page, box)
    mask = art._dark_art_letter_mask(page, box)
    assert mask[core > 0].min() == 255


def test_caption_english_over_art_is_plain_white_or_black_not_the_sampled_colour(tmp_path, monkeypatch):
    # Pink title lettering on a red curtain gave pink English that read as a faint ghost.
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda b: "cv")
    page = _curtain()
    cv2.putText(page, "ABC", (150, 200), cv2.FONT_HERSHEY_SIMPLEX, 3.2, (40, 30, 230), 12)
    src, out = tmp_path / "p.png", tmp_path / "out.png"
    cv2.imwrite(str(src), page)
    box = {"x": 140, "y": 110, "w": 240, "h": 110, "kind": "caption", "skip": False,
           "translated_text": "WOW", "font_size": 18, "source_text": "x"}
    monkeypatch.setattr(art, "caption_style", lambda p, b: {"fill": (255, 120, 220), "glow": (255, 200, 240),
                                                            "line_h": 60, "align": "center"})
    scanlate_render.process_page(str(src), [box], str(out))
    drawn = cv2.imread(str(out))[110:220, 140:380].reshape(-1, 3).astype(int)
    assert ((drawn.min(axis=1) > 220)).sum() > 300          # white English
    assert ((np.abs(drawn - (220, 120, 255)) < 30).all(axis=1)).sum() < 50   # not the sampled pink


def test_neon_lettering_is_masked_and_a_face_beside_it_is_kept():
    # Saturated pink lettering on a red cover stayed as ghosts, and the pale-stroke mask took
    # the skin of a face the caption's box cut through.
    page = _curtain()
    cv2.putText(page, "NEON", (120, 200), cv2.FONT_HERSHEY_SIMPLEX, 2.6, (230, 80, 255), 5)
    letters = (page[..., 1] == 80) & (page[..., 0] == 230)
    cv2.circle(page, (520, 180), 45, (215, 225, 250), -1)
    face = np.zeros(letters.shape, np.uint8)
    cv2.circle(face, (520, 180), 38, 1, -1)
    mask = art._dark_art_letter_mask(page, {"x": 100, "y": 120, "w": 430, "h": 110})
    assert (mask[letters] > 0).mean() > 0.95
    assert not (mask[face > 0] > 0).any()


def test_pale_art_just_outside_the_caption_box_is_not_masked():
    page, _, _ = _white_title_on_curtain()
    cv2.circle(page, (412, 160), 22, (235, 240, 245), -1)
    disc = np.zeros(page.shape[:2], np.uint8)
    cv2.circle(disc, (412, 160), 20, 1, -1)
    mask = art._dark_art_letter_mask(page, {"x": 140, "y": 120, "w": 230, "h": 100})
    assert not (mask[disc > 0] > 0).any()


def test_a_big_thick_red_title_glyph_on_dark_art_is_masked():
    # Strokes wider than body lettering passed the thin-stroke search, and 戦 stayed on the cover.
    page = _curtain()
    cv2.putText(page, "H", (180, 330), cv2.FONT_HERSHEY_SIMPLEX, 9, (30, 20, 245), 34)
    glyph = (page[..., 2] == 245) & (page[..., 1] == 20)
    mask = art._dark_art_letter_mask(page, {"x": 170, "y": 60, "w": 240, "h": 280})
    assert (mask[glyph] > 0).mean() > 0.9


def test_pale_lettering_running_to_the_page_edge_is_still_masked():
    # A title logo at the foot of a cover touches the page's edge; that is not art running on.
    page = _curtain()
    cv2.rectangle(page, (150, 300), (190, 399), (250, 250, 250), -1)
    bar = np.zeros(page.shape[:2], bool)
    bar[310:400, 155:186] = True
    mask = art._dark_art_letter_mask(page, {"x": 100, "y": 290, "w": 200, "h": 110})
    assert (mask[bar] > 0).mean() > 0.9


def test_a_box_half_over_a_dark_coat_is_not_a_plain_dark_ground():
    # A logo box whose lower half was a black coat read as a plain ground from its own median,
    # and the whole logo got the tone fill's blur.
    page = _curtain()
    page[200:, :] = (12, 10, 14)
    box = {"x": 100, "y": 120, "w": 400, "h": 200}
    assert not art._plain_dark_surround(page, box)
    assert art._plain_dark_surround(np.full((400, 600, 3), 12, np.uint8), box)


def test_a_black_notice_with_lines_of_lettering_is_still_a_plain_ground():
    page = np.zeros((400, 600, 3), np.uint8)
    for row in range(5):
        cv2.putText(page, "NOTICE TEXT", (60, 70 + row * 70), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (255, 255, 255), 4)
    assert art._plain_dark_surround(page, {"x": 0, "y": 0, "w": 600, "h": 400})
    assert art._plain_dark_surround(page, {"x": 50, "y": 110, "w": 400, "h": 40})


def test_a_wide_bright_sash_running_out_of_the_box_is_not_masked_as_a_big_glyph():
    page = _curtain()
    cv2.putText(page, "HI", (170, 220), cv2.FONT_HERSHEY_SIMPLEX, 3, (255, 255, 255), 6)
    page[240:280, 300:600] = (40, 40, 250)
    sash = np.zeros(page.shape[:2], bool)
    sash[244:276, 300:390] = True
    mask = art._dark_art_letter_mask(page, {"x": 150, "y": 100, "w": 240, "h": 200})
    assert not (mask[sash] > 0).any()


def _print_behind_a_framed_box():
    """Pale-blue paper with grey print, and a see-through white box drawn over it, lettered."""
    rng = np.random.default_rng(3)
    page = np.full((400, 600, 3), (210, 200, 170), np.uint8)
    for y in range(10, 400, 18):
        for x in range(0, 600, 9):
            if rng.random() < 0.6:
                cv2.rectangle(page, (x, y), (x + 5, y + 8), (150, 140, 120), -1)
    inside = page[130:290, 60:540].astype(np.float32)
    page[130:290, 60:540] = (inside * 0.35 + 255 * 0.65).astype(np.uint8)
    cv2.rectangle(page, (58, 128), (541, 291), (40, 40, 40), 2)
    cv2.putText(page, "ABCDEFG", (110, 230), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (20, 20, 20), 7)
    return page


def test_a_see_through_box_over_print_is_made_even_not_left_in_patches(monkeypatch):
    # The model could not repaint the print under a box of lettering and left flat grey
    # patches; the box's paper is now taken toward its own tint inside the frame.
    page = _print_behind_a_framed_box()
    monkeypatch.setattr(scanlate_lama, "_run_ml_inpaint", lambda roi, mask, **k: np.full_like(roi, 160))
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "ml")
    box = {"x": 100, "y": 150, "w": 400, "h": 110}
    assert art._light_frame_round(page, box) is not None
    art.paint_out_captions(page, [box])
    inner = cv2.cvtColor(page[140:280, 70:530], cv2.COLOR_BGR2GRAY)
    assert float(inner.std()) < 12 and float(inner.min()) > 200
    assert np.array_equal(page[:100], _print_behind_a_framed_box()[:100])


def test_a_caption_without_a_frame_round_it_gets_no_panel():
    page = _print_behind_a_framed_box()
    page[120:300, 50:550] = (250, 250, 250)
    cv2.putText(page, "ABCDEFG", (110, 230), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (20, 20, 20), 7)
    assert art._light_frame_round(page, {"x": 100, "y": 150, "w": 400, "h": 110}) is None


def test_a_panel_border_round_a_caption_on_line_art_is_not_a_see_through_box():
    page = np.full((600, 600, 3), 255, np.uint8)
    cv2.rectangle(page, (50, 50), (350, 300), (0, 0, 0), 3)
    cv2.circle(page, (300, 260), 25, (0, 0, 0), 2)
    cv2.line(page, (60, 280), (200, 270), (0, 0, 0), 2)
    cv2.putText(page, "TEXT HERE", (80, 170), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 3)
    assert art._light_frame_round(page, {"x": 70, "y": 90, "w": 250, "h": 150}) is None


def test_light_lettering_with_a_dark_glow_stays_readable_on_pale_art():
    from PIL import Image
    page = np.full((120, 300, 3), 245, np.uint8)
    out = np.asarray(art.draw_caption(Image.fromarray(page), {"x": 10, "y": 10, "w": 280, "h": 100}, "WRECK THE HOUSE",
                                      {"fill": (255, 255, 255), "glow": (30, 40, 90)}))
    # Over pale ground only the glow's edge colour can show the letters.
    assert (out.sum(axis=2) < 3 * 60).sum() > 1500


def test_mid_tone_caption_on_plain_paper_gets_no_outline():
    """Purple lettering in a balloon's own paper was plain in the original; the dark outline made it look like a sound effect."""
    from PIL import Image
    box = {"x": 10, "y": 10, "w": 200, "h": 60}
    plain = np.asarray(art.draw_caption(Image.new("RGB", (220, 80), (252, 252, 254)), box, "COCO...",
                                        {"fill": (112, 105, 146), "glow": None}))
    assert not (plain.sum(axis=2) < 150).any()  # nothing near black: no outline
    busy = np.random.default_rng(1).integers(120, 255, (80, 220, 3), dtype=np.uint8)
    drawn = np.asarray(art.draw_caption(Image.fromarray(busy), box, "COCO...", {"fill": (112, 105, 146), "glow": None}))
    assert (drawn.sum(axis=2) < 150).any()  # over art the outline stays


def test_plain_lettering_on_a_flat_dark_balloon_is_not_outlined_for_a_rim():
    from PIL import Image
    from scanlate import scanlate_render as R
    page = Image.new("RGB", (200, 100), (95, 85, 70))
    box = {"x": 20, "y": 20, "w": 150, "h": 50, "own_rim": True}
    assert not R._keeps_its_edge(box, (255, 255, 255), page)
    assert R._keeps_its_edge(box, (255, 255, 255))  # no page to judge: unchanged
    busy = Image.fromarray(np.random.default_rng(2).integers(0, 255, (100, 200, 3), dtype=np.uint8))
    assert R._keeps_its_edge(box, (255, 255, 255), busy)
