"""tools/scanlate_bench.py: the scoring it rests on, the synthetic pages and their
bundled font, the override switch, the baseline compare, and small end-to-end runs
(OpenCV needed)."""
import dataclasses
import hashlib
import json
import shutil
import types

import numpy as np
import pytest
from PIL import Image

from scanlate import scanlate_tuning
from tools import scanlate_bench as bench


def _box(x, y, w, h):
    return {"x": x, "y": y, "w": w, "h": h}


def _balloon(x=100, y=100, w=120, h=200, text_box=(130, 140, 60, 120)):
    return bench.Balloon(x, y, w, h, "今日は", True, 24, text_box, "ellipse")


class TestScoring:
    def test_cer_ignores_punctuation_spacing_and_width(self):
        assert bench.cer("今日は、雨\n！", "今日は雨") == 0.0
        assert bench.cer("ＡＢ", "AB") == 0.0

    def test_cer_counts_edits_over_the_reference(self):
        assert bench.cer("今日", "今日は雨") == pytest.approx(0.5)
        assert bench.cer("", "今日") == 1.0
        assert bench.cer("ずっと長い読み違えの文字列", "今") == 1.0     # capped

    def test_a_box_hugging_the_lettering_counts_as_the_balloon(self):
        b = _balloon()
        assert bench.match([_box(128, 138, 64, 124)], [b]) == [(0, 0)]

    def test_a_second_box_on_one_balloon_is_left_unmatched(self):
        b = _balloon()
        preds = [_box(100, 100, 120, 200), _box(128, 138, 64, 124)]
        assert bench.match(preds, [b]) == [(0, 0)]

    def test_a_box_elsewhere_matches_nothing(self):
        assert bench.match([_box(400, 400, 100, 100)], [_balloon()]) == []

    def test_pair_order_accuracy(self):
        assert bench.pair_order_accuracy([0, 1, 2]) == 1.0
        assert bench.pair_order_accuracy([2, 1, 0]) == 0.0
        assert bench.pair_order_accuracy([1, 0, 2]) == pytest.approx(2 / 3)
        assert bench.pair_order_accuracy([5]) == 1.0


class TestOverrides:
    def test_a_value_is_converted_to_the_type_it_already_has(self, monkeypatch):
        for name in ("CV_MIN_W", "ML_MERGE_IOU", "RIGHT_TO_LEFT_LANGUAGES"):
            monkeypatch.setattr(scanlate_tuning, name, getattr(scanlate_tuning, name))
        scanlate_tuning.apply_overrides({"CV_MIN_W": "40", "ML_MERGE_IOU": "0.6",
                                         "RIGHT_TO_LEFT_LANGUAGES": "ja,zh"})
        assert scanlate_tuning.CV_MIN_W == 40
        assert scanlate_tuning.ML_MERGE_IOU == 0.6
        assert scanlate_tuning.reads_right_to_left("zh")

    @pytest.mark.parametrize("values", [{"NOT_A_VALUE": "1"}, {"apply_overrides": "1"},
                                        {"CV_MIN_W": "wide"}])
    def test_unknown_names_and_bad_values_are_refused(self, values):
        with pytest.raises(ValueError):
            scanlate_tuning.apply_overrides(values)

    def test_the_command_line_needs_name_equals_value(self):
        assert bench.parse_overrides(["A=1", "B = x"]) == {"A": "1", "B": "x"}
        with pytest.raises(bench.BenchError):
            bench.parse_overrides(["A"])


class TestPages:
    @pytest.fixture
    def fonts(self):
        return {lang: bench.find_font(lang) for lang in bench.LANGS}

    def test_the_same_seed_draws_the_same_page(self, fonts):
        a, b = bench.make_page(1, "ja", fonts), bench.make_page(1, "ja", fonts)
        assert a.image.tobytes() == b.image.tobytes()
        assert [(x.x, x.y, x.text) for x in a.balloons] == [(x.x, x.y, x.text) for x in b.balloons]

    def test_ruby_leaves_the_layout_alone_and_is_never_in_the_answer(self, fonts):
        plain, withruby = bench.make_page(1, "ja", fonts), bench.make_page(1, "ja", fonts, ruby=True)
        assert [(b.x, b.y, b.text) for b in plain.balloons] == [(b.x, b.y, b.text) for b in withruby.balloons]
        drawn = [b for b in withruby.balloons if b.vertical]
        assert drawn and all(b.ruby and not set(b.ruby) & set(b.text) for b in drawn)
        assert plain.image.tobytes() != withruby.image.tobytes()

    def test_balloons_sit_on_the_page_in_reading_order(self, fonts):
        for lang in bench.LANGS:
            page = bench.make_page(0, lang, fonts)
            assert page.balloons
            for i, b in enumerate(page.balloons):
                assert b.order == i
                assert 0 < b.x and b.x + b.w < bench.PAGE_W and 0 < b.y and b.y + b.h < bench.PAGE_H

    def test_a_small_run_writes_the_report(self, fonts, tmp_path):
        pytest.importorskip("cv2")
        code = bench.main(["--pages", "1", "--langs", "ko", "--kinds", "none", "--skip-ocr", "--out", str(tmp_path),
                           "--set", "CV_MIN_W=25"])
        assert code == 0
        report = (tmp_path / bench.REPORT_NAME).read_text(encoding="utf-8")
        assert "Bubble recall" in report and "CV_MIN_W=25" in report
        summary = json.loads((tmp_path / bench.JSON_NAME).read_text(encoding="utf-8"))["summary"]
        assert summary["ko"]["pages"] == 1 and summary["ko"]["recall"] is not None
        assert summary["ko"]["cer_oracle"] is None          # OCR was skipped
        assert summary["ko"]["ocr_regions"] >= 1            # and what it would have read still counted
        assert summary["ko"]["censor_kept"] is None         # nothing on the page is censored

    def test_a_run_leaves_the_app_as_it_found_it(self, fonts, tmp_path):
        pytest.importorskip("cv2")
        from scanlate import scanlate
        ocr, min_w = scanlate.ocr_box_region, scanlate_tuning.CV_MIN_W
        assert bench.main(["--pages", "1", "--langs", "ko", "--kinds", "none", "--skip-ocr", "--out", str(tmp_path),
                           "--set", f"CV_MIN_W={min_w + 5}"]) == 0
        assert scanlate.ocr_box_region is ocr
        assert scanlate_tuning.CV_MIN_W == min_w

    def test_an_unknown_override_stops_before_any_page(self, tmp_path, capsys):
        assert bench.main(["--set", "NOPE=1", "--out", str(tmp_path)]) == 2
        assert "Unknown scanlate_tuning value" in capsys.readouterr().err
        assert not (tmp_path / bench.REPORT_NAME).exists()


def _layout(page):
    return [(page.name, b.x, b.y, b.w, b.h, b.text, b.vertical, b.glyph, b.shape, b.fill, list(b.ink), b.halo,
             b.angle, b.spikes) for b in page.balloons]


def _kind_pages(fonts, kind):
    return [bench.make_page(i, lang, fonts, kind=kind) for lang in bench.KINDS[kind] for i in range(2)]


def _digest(rows):
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


# Every page's balloons, from the plain pages and from the first two pages of each of the first six kinds.
# A change here moves pages a saved baseline already scores: add a new kind instead.
LAYOUT_DIGEST = "f6b9dd5285dee8b1ff8a1e44a5ca822fd39bc375c065a131a61fc3f11811b3f5"
# The same for each kind added since, with the guesses its pages hand to the app.
ADDED_KIND_DIGESTS = {
    "thought": "eccf98c89c52cef6de3dab0f05732f40d5e4afc24ef25d743812b36d0ac02c40",
    "decoy": "584e850d02fb0e6afb1ad17579eee078312038fb03660f737badf347607cbccd",
    "censor": "ed2ae7b7550c13b9475e6cd554fcbce3a53c93d0f9e7bfe596028d29cc1b560e",
}


class TestKinds:
    @pytest.fixture
    def fonts(self):
        return {lang: bench.find_font(lang) for lang in bench.LANGS}

    def test_existing_pages_keep_their_layout(self, fonts):
        pages = [bench.make_page(i, lang, fonts) for lang in bench.LANGS for i in range(8)]
        for kind in bench.KINDS:
            if kind not in ADDED_KIND_DIGESTS:
                pages += _kind_pages(fonts, kind)
        assert _digest([row for page in pages for row in _layout(page)]) == LAYOUT_DIGEST

    @pytest.mark.parametrize("kind", list(ADDED_KIND_DIGESTS))
    def test_an_added_kind_keeps_its_layout(self, fonts, kind):
        assert _digest([[_layout(page), page.guesses] for page in _kind_pages(fonts, kind)]) == ADDED_KIND_DIGESTS[kind]

    def test_the_bundled_font_has_every_character_the_bench_draws(self):
        from PIL import Image, ImageDraw, ImageFont
        font = ImageFont.truetype(str(bench.BUNDLED_FONT), 24)

        def drawn(ch):
            img = Image.new("L", (40, 40), 0)
            ImageDraw.Draw(img).text((4, 4), ch, font=font, fill=255)
            return img.tobytes()
        missing_glyph = drawn("\ue000")         # private use: never in the subset
        missing = [ch for ch in bench.drawn_characters() if not ch.isspace() and drawn(ch) == missing_glyph]
        assert not missing, f"cut the font again (see BUNDLED_FONT): {''.join(missing)}"

    @pytest.mark.parametrize("kind", list(bench.KINDS))
    def test_each_kind_draws_its_balloons_the_same_way_every_time(self, fonts, kind):
        for lang in bench.KINDS[kind]:
            page = bench.make_page(0, lang, fonts, kind=kind)
            again = bench.make_page(0, lang, fonts, kind=kind)
            assert page.name == f"{lang}-{kind}-00" and page.kind == kind
            assert page.image.tobytes() == again.image.tobytes() and page.balloons
            for b in page.balloons:
                assert not b.dark_on_white or kind in ("tilt", "burst", "narration", "thought", "decoy", "censor")
                tx, ty, tw, th = b.text_box
                assert b.x <= tx and tx + tw <= b.x + b.w and b.y <= ty and ty + th <= b.y + b.h
            assert {"dark": lambda b: b.fill != 255, "halo": lambda b: b.halo and b.shape == "free",
                    "colour": lambda b: b.ink in bench.FAINT_INKS, "tilt": lambda b: b.angle and not b.vertical,
                    "burst": lambda b: b.shape == "burst", "narration": lambda b: b.shape == "rect",
                    "thought": lambda b: b.shape == "cloud", "decoy": lambda b: page.guesses,
                    "censor": lambda b: page.censored.any()}[kind](page.balloons[0])

    def test_unknown_kinds_are_refused(self, fonts):
        assert bench.parse_kinds("all") == list(bench.KINDS)
        assert bench.parse_kinds("none") == [] and bench.parse_kinds("dark,tilt") == ["dark", "tilt"]
        with pytest.raises(bench.BenchError):
            bench.parse_kinds("dark,glitter")
        with pytest.raises(ValueError):
            bench.make_page(0, "ja", fonts, kind="glitter")


def _drawn(tmp_path, lang, kind):
    """A page of `kind`, the path of its picture, and no detected region for any of its balloons."""
    page = bench.make_page(0, lang, {lang: bench.find_font(lang)}, kind=kind)
    path = str(tmp_path / f"{page.name}.png")
    page.image.save(path)
    return page, path, [None] * len(page.balloons)


ARGS = types.SimpleNamespace(detect="cv", ocr=None, tesseract_cmd=None)


class TestGuesses:
    @pytest.mark.parametrize("lang", bench.LANGS)
    def test_signs_and_drawings_are_both_only_guessed_at(self, tmp_path, lang):
        """Once the classifier is sure of either, the page no longer shows what is done with a guess."""
        pytest.importorskip("cv2")
        from scanlate.scanlate_regions import analyze_page_regions
        page, path, _none = _drawn(tmp_path, lang, "decoy")
        guessed = {"sign": 0, "drawing": 0}
        for region in analyze_page_regions(path, page.guesses, lang):
            if (region.kind_rule in ("fallback", "blends", "unsure_no_balloon")
                    and region.kind_confidence <= scanlate_tuning.GUESS_MAX_CONFIDENCE):
                sign = bench.match([_box(*region.bbox)], [b for b in page.balloons if not b.ordered])
                guessed["sign" if sign else "drawing"] += 1
        assert min(guessed.values()) >= 2, guessed

    def test_the_app_gets_the_guesses_and_what_goes_to_the_reader_is_counted(self, tmp_path, monkeypatch):
        pytest.importorskip("cv2")
        from scanlate import scanlate
        read = []
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda _path, box, *a, **k: read.append(box) or "")
        before = scanlate.ocr_box_region, scanlate.detect_bubbles
        page, path, _none = _drawn(tmp_path, "zh", "decoy")
        found = bench.run_detect_ocr(page, path, ARGS)
        assert found["sent"] == len(read) >= found["predicted"]
        assert (scanlate.ocr_box_region, scanlate.detect_bubbles) == before
        alone = bench.run_detect_ocr(dataclasses.replace(page, guesses=[]), path, ARGS)
        signs = sum(not b.ordered for b in page.balloons)
        assert alone["sent"] < found["sent"] and alone["matched"] <= found["matched"] - signs + 1

    def test_a_second_look_at_one_box_is_not_another_region(self, monkeypatch):
        from scanlate import scanlate

        def twice(path, lang, **_k):
            scanlate.ocr_box_region(path, _box(0, 0, 9, 9), lang)
            scanlate.ocr_box_region(path, _box(0, 0, 9, 9), lang, inset=True)
            return [], []
        monkeypatch.setattr(scanlate, "ocr_box_region", lambda *a, **k: "")
        monkeypatch.setattr(scanlate, "detect_and_ocr_page", twice)
        page = bench.Page("ko-00", "ko", None, [], None, False)
        assert bench.run_detect_ocr(page, "page.png", ARGS)["sent"] == 1


class TestCensor:
    @pytest.mark.parametrize("lang", bench.LANGS)
    def test_a_page_has_bars_mosaic_and_a_black_box_that_is_neither(self, tmp_path, lang):
        page, _path, _none = _drawn(tmp_path, lang, "censor")
        tones = np.asarray(page.image.convert("L"))[page.censored]
        assert (tones < 20).any() and (tones > 60).any()
        assert sum(g["label"] == "text_free" for g in page.guesses) >= 3
        assert any(b.shape == "flat" and b.fill < 40 for b in page.balloons)
        for b in page.balloons:
            x, y, w, h = b.text_box
            assert not page.censored[y:y + h, x:x + w].any()

    def test_every_patch_is_lettered_over_and_one_changed_pixel_is_not_all_kept(self, tmp_path, monkeypatch):
        pytest.importorskip("cv2")
        from scanlate import scanlate_render
        page, path, detected = _drawn(tmp_path, "ko", "censor")
        lettered = []

        def untouched(source, regions, out):
            lettered.extend(regions)
            shutil.copy(source, out)

        def one_pixel(source, _regions, out):
            pixels = np.asarray(Image.open(source)).copy()
            y, x = np.argwhere(page.censored)[0]
            pixels[y, x] ^= 1
            Image.fromarray(pixels).save(out)

        monkeypatch.setattr(scanlate_render, "process_page", untouched)
        assert bench.run_censor(page, path, detected) == {"kept": 1.0, "false_alarms": 0}
        patches = [g for g in page.guesses if g["label"] == "text_free"]
        assert len(lettered) == len(page.balloons) + len(patches) and all(r["translated_text"] for r in lettered)
        monkeypatch.setattr(scanlate_render, "process_page", one_pixel)
        assert bench.run_censor(page, path, detected)["kept"] < 1.0

    def test_an_area_protected_by_mistake_is_a_false_alarm(self, tmp_path, monkeypatch):
        page, path, detected = _drawn(tmp_path, "zh", "censor")
        patches = [g for g in page.guesses if g["label"] == "text_free"]
        b = page.balloons[0]
        mask = page.censored.copy()
        mask[b.y:b.y + b.h, b.x:b.x + b.w] = True
        monkeypatch.setattr(bench, "_rendered", lambda *a: np.asarray(page.image))
        monkeypatch.setattr(bench, "_protected_areas", lambda _path: (mask, patches))
        assert bench.run_censor(page, path, detected)["false_alarms"] == 0
        monkeypatch.setattr(bench, "_protected_areas", lambda _path: (mask, patches + [_box(b.x, b.y, b.w, b.h)]))
        assert bench.run_censor(page, path, detected)["false_alarms"] == 1
        # On a page with nothing censored, everything protected is a false alarm.
        plain = dataclasses.replace(page, censored=None)
        assert bench.run_censor(plain, path, detected) == {"kept": None, "false_alarms": len(patches) + 1}


def _record(pages, **settings):
    base = {"seed": 0, "detect": "cv", "ocr": None, "skip_ocr": True, "ruby": False,
            "fonts": {"ja": "NotoSansCJKjp-bench.otf"}}
    return {"format": bench.BASELINE_FORMAT, "settings": {**base, **settings}, "pages": pages}


def _page(balloons, drawn=None, **page):
    return {"balloons_drawn": len(balloons) if drawn is None else drawn,
            "page": {"recall": 1.0, "precision": 1.0, "order_pairs": 1.0, **page}, "balloons": balloons}


BALLOON = {"residue": 0.0, "art_lost": 0.0, "overflow_px": 0, "letter_px": 14, "fill": 0.4, "orientation_right": 1.0}


class TestCompare:
    def test_the_same_numbers_compare_clean(self):
        rec = _record({"ja-00": _page([BALLOON, BALLOON])})
        result = bench.compare(rec, rec)
        assert result["compared"] == ["ja-00"] and result["worse"] == [] and result["better"] == []

    def test_a_balloon_worse_than_its_margin_is_named_with_page_and_measure(self):
        old = _record({"ja-dark-00": _page([BALLOON, BALLOON])})
        new = _record({"ja-dark-00": _page([BALLOON, dict(BALLOON, residue=0.25)])})
        assert bench.compare(old, new)["worse"] == ["ja-dark-00 balloon 2: residue 0.0% -> 25.0%"]

    def test_a_balloon_whose_ground_changes_tone_is_named_with_page_and_measure(self):
        old = _record({"zh-dark-00": _page([BALLOON, dict(BALLOON, ground_shift=0.0)])})
        new = _record({"zh-dark-00": _page([BALLOON, dict(BALLOON, ground_shift=0.7)])})
        assert bench.compare(old, new)["worse"] == ["zh-dark-00 balloon 2: ground_shift 0.0% -> 70.0%"]

    def test_moves_within_the_margin_are_not_regressions(self):
        old = _record({"ja-00": _page([BALLOON])})
        new = _record({"ja-00": _page([dict(BALLOON, residue=0.005, letter_px=13, fill=0.38, overflow_px=9)])})
        assert bench.compare(old, new) == {"compared": ["ja-00"], "worse": [], "better": [],
                                           "not_run": [], "not_in_baseline": []}

    def test_a_page_measure_and_a_lost_value_are_regressions(self):
        old = _record({"ja-00": _page([BALLOON])})
        new = _record({"ja-00": _page([dict(BALLOON, letter_px=None)], recall=0.5)})
        assert bench.compare(old, new)["worse"] == ["ja-00: recall 100.0% -> 50.0%",
                                                    "ja-00 balloon 1: letter_px 14 px -> n/a"]

    def test_a_count_is_shown_as_a_number_and_any_rise_in_it_is_worse(self):
        old = _record({"ja-decoy-00": _page([BALLOON], ocr_wasted=5, censor_false_alarms=0)})
        new = _record({"ja-decoy-00": _page([BALLOON], ocr_wasted=6, censor_false_alarms=1)})
        assert bench.compare(old, new)["worse"] == ["ja-decoy-00: ocr_wasted 5 -> 6",
                                                    "ja-decoy-00: censor_false_alarms 0 -> 1"]

    def test_improvements_are_listed_apart(self):
        old = _record({"ja-00": _page([dict(BALLOON, residue=0.4)])})
        new = _record({"ja-00": _page([BALLOON])})
        result = bench.compare(old, new)
        assert result["worse"] == [] and result["better"] == ["ja-00 balloon 1: residue 40.0% -> 0.0%"]

    def test_a_page_drawn_differently_is_a_regression_and_missing_pages_are_noted(self):
        old = _record({"ja-00": _page([BALLOON]), "ja-01": _page([BALLOON])})
        new = _record({"ja-00": _page([BALLOON, BALLOON]), "ko-00": _page([BALLOON])})
        result = bench.compare(old, new)
        assert len(result["worse"]) == 1 and "page itself changed" in result["worse"][0]
        assert result["not_run"] == ["ja-01"] and result["not_in_baseline"] == ["ko-00"]

    def test_settings_that_change_the_scores_must_match(self):
        old = _record({})["settings"]
        assert bench.settings_mismatch(old, dict(old, fonts={"ja": "NotoSansCJKjp-bench.otf", "ko": "x.ttf"})) == []
        assert bench.settings_mismatch(old, dict(old, fonts={"ja": "msgothic.ttc"})) == [
            "fonts: {'ja': 'NotoSansCJKjp-bench.otf'} -> {'ja': 'msgothic.ttc'}"]
        assert bench.settings_mismatch(old, dict(old, skip_ocr=False, seed=3)) == [
            "seed: 0 -> 3", "skip_ocr: True -> False"]

    def test_a_baseline_round_trips_one_balloon_per_line(self, tmp_path):
        rec = _record({"ja-00": _page([BALLOON, dict(BALLOON, residue=0.1234)])})
        path = tmp_path / "base.json"
        bench.write_baseline(path, rec)
        assert bench.read_baseline(path) == rec
        assert sum('"residue"' in line for line in path.read_text(encoding="utf-8").splitlines()) == 2
        path.write_text('{"format": 99}', encoding="utf-8")
        with pytest.raises(bench.BenchError):
            bench.read_baseline(path)

    def test_the_committed_baseline_holds_numbers_and_font_names_only(self):
        rec = bench.read_baseline(bench.CI_BASELINE)
        assert set(rec["settings"]["fonts"].values()) == {bench.BUNDLED_FONT.name}
        assert rec["settings"]["skip_ocr"] and rec["settings"]["detect"] == "cv"
        values = [v for p in rec["pages"].values() for b in p["balloons"] for v in b.values()]
        assert values and all(isinstance(v, (int, float)) for v in values)


class TestGroundShift:
    def _shifts(self, tmp_path):
        fonts = {lang: bench.find_font(lang) for lang in bench.LANGS}
        page = bench.make_page(0, "zh", fonts, kind="dark")
        path = str(tmp_path / "page.png")
        page.image.save(path)
        detected = [None] * len(page.balloons)
        return page, path, detected

    def test_a_dark_balloon_erased_white_shows_as_a_ground_shift(self, tmp_path, monkeypatch):
        pytest.importorskip("cv2")
        from scanlate import scanlate_render
        page, path, detected = self._shifts(tmp_path)

        def white(_path, b, image, gray, grow=1.0, text_mask=None):
            image[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]] = 255

        monkeypatch.setattr(scanlate_render, "erase_lettering", white)
        ruined = bench.run_typeset(page, path, detected)["ground_shift"]
        near_black = [k for k, v in enumerate(ruined) if v is not None and v > 0.5]
        assert near_black
        monkeypatch.undo()
        honest = bench.run_typeset(page, path, detected)["ground_shift"]
        assert all(honest[k] < 0.1 for k in near_black)


class TestBaselineRuns:
    ARGS = ["--pages", "0", "--langs", "ja", "--kinds", "dark", "--kind-pages", "1", "--skip-ocr"]

    def test_the_same_run_compares_clean_and_a_worse_erase_fails_naming_the_balloon(self, tmp_path, capsys):
        pytest.importorskip("cv2")
        base = tmp_path / "base.json"
        assert bench.main(self.ARGS + ["--out", str(tmp_path / "a"), "--save-baseline", str(base)]) == 0
        assert bench.main(self.ARGS + ["--out", str(tmp_path / "b"), "--baseline", str(base)]) == 0
        capsys.readouterr()
        # Insetting the dark-balloon erase leaves the lettering near the balloon's edge.
        assert bench.main(self.ARGS + ["--out", str(tmp_path / "c"), "--baseline", str(base),
                                       "--set", "DARK_BALLOON_ERASE_INSET=0.3"]) == 1
        report = (tmp_path / "c" / bench.REPORT_NAME).read_text(encoding="utf-8")
        assert "worse than the baseline" in report and "ja-dark-00 balloon" in report and ": residue" in report

    def test_a_run_with_other_settings_stops_before_any_page(self, tmp_path, capsys):
        base = tmp_path / "base.json"
        bench.write_baseline(base, _record({}))
        assert bench.main(["--seed", "1", "--out", str(tmp_path), "--baseline", str(base)]) == 2
        assert "seed: 0 -> 1" in capsys.readouterr().err
        assert not (tmp_path / bench.REPORT_NAME).exists()
