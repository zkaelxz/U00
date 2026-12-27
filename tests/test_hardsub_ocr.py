"""
tests/test_hardsub_ocr.py -- hardsub_ocr.py, the burned-in-caption OCR
pipeline for video (as opposed to ocr.py's still-image page OCR).

No real video or OCR engine is available to test against here (no ffmpeg
binary, no tesseract binary in this environment) -- detect_caption_band and
dedupe_into_cues are pure image/text logic and are tested directly against
synthetic frames built with OpenCV, which is what actually validates the
auto-detection heuristic rather than just exercising the code path. OCR
itself and ffmpeg's frame extraction are mocked at their boundary in the
orchestration tests, the same way the transcription tests mock
transcribe_for_timing.
"""
import os
import shutil
import subprocess
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("cv2")  # hardsub_ocr.py imports cv2 at module level;
                            # requirements-media.txt, not core -- skip
                            # cleanly without it rather than fail collection
from image_ocr import hardsub_ocr
from image_ocr import ocr as ocr_module


def _make_frame(height=300, width=500, caption_rows=None, seed=0, caption_seed=None):
    """A synthetic 'video frame': a noisy, ever-changing background (stand-in
    for real video content moving frame to frame) plus an optional fixed
    caption band -- bright bar with dark blocky 'letters' -- that's either
    identical every frame (a real static caption) or itself changes
    (caption_seed set, standing in for the caption text actually changing
    between lines, which should still register as a stable BAND even
    though its content isn't byte-identical).

    The background is Gaussian-blurred after generating it per-pixel:
    real video content has spatial coherence (edges, smooth gradients,
    coherent moving objects), not per-pixel independent noise. Skipping
    the blur makes Canny see edges on nearly every pixel, which swamps
    the real signal and isn't a fair stand-in for actual footage.
    """
    import cv2
    rng = np.random.RandomState(seed)
    frame = rng.randint(0, 256, size=(height, width), dtype=np.uint8)
    frame = cv2.GaussianBlur(frame, (15, 15), 0)
    if caption_rows is not None:
        y0, y1 = caption_rows
        frame[y0:y1, :] = 230  # bright caption background bar
        crng = np.random.RandomState(caption_seed if caption_seed is not None else 12345)
        # A handful of dark blocks standing in for glyphs. Real caption
        # text keeps a consistent vertical baseline even as the actual
        # words change (font size/line position don't jump around from
        # one line to the next) -- so only the horizontal position varies
        # with caption_seed, matching that, rather than glyphs relocating
        # to a random row every frame (which no real subtitle does).
        baseline = y0 + max(2, (y1 - y0) // 3)
        for _ in range(15):
            cx = crng.randint(10, width - 30)
            frame[baseline:baseline + 6, cx:cx + 18] = 20
    return frame


class TestDetectCaptionBand:
    def test_finds_a_static_caption_over_noisy_background(self, tmp_path):
        height, width = 300, 500
        caption_rows = (250, 280)  # bottom band, matches a common real layout
        paths = []
        for i in range(15):
            frame = _make_frame(height, width, caption_rows=caption_rows, seed=i)
            p = str(tmp_path / f"f{i:03d}.png")
            import cv2
            cv2.imwrite(p, frame)
            paths.append(p)

        band = hardsub_ocr.detect_caption_band(paths, sample_count=12, band_frac=0.12)
        assert band is not None
        y_start, y_end = band[0] * height, band[1] * height
        # The detected band should meaningfully overlap the true caption band,
        # not land somewhere in the random, ever-changing background.
        overlap = max(0, min(y_end, caption_rows[1]) - max(y_start, caption_rows[0]))
        assert overlap >= (caption_rows[1] - caption_rows[0]) * 0.5

    def test_finds_a_caption_band_even_when_its_own_text_changes(self, tmp_path):
        """The band itself (bright bar) is what should be detected as
        stable -- not the exact glyph pixels, since real captions change
        text from line to line while staying in the same screen position."""
        height, width = 300, 500
        caption_rows = (250, 280)
        paths = []
        import cv2
        for i in range(15):
            frame = _make_frame(height, width, caption_rows=caption_rows,
                                 seed=i, caption_seed=i)
            p = str(tmp_path / f"f{i:03d}.png")
            cv2.imwrite(p, frame)
            paths.append(p)

        band = hardsub_ocr.detect_caption_band(paths)
        assert band is not None
        y_start, y_end = band[0] * height, band[1] * height
        overlap = max(0, min(y_end, caption_rows[1]) - max(y_start, caption_rows[0]))
        assert overlap >= (caption_rows[1] - caption_rows[0]) * 0.5

    def test_no_caption_still_returns_a_band_without_crashing(self, tmp_path):
        import cv2
        paths = []
        for i in range(6):
            frame = _make_frame(300, 500, caption_rows=None, seed=i)
            p = str(tmp_path / f"f{i:03d}.png")
            cv2.imwrite(p, frame)
            paths.append(p)
        band = hardsub_ocr.detect_caption_band(paths)
        assert band is not None
        assert 0.0 <= band[0] < band[1] <= 1.0

    def test_returns_none_for_fewer_than_two_frames(self):
        assert hardsub_ocr.detect_caption_band([]) is None
        assert hardsub_ocr.detect_caption_band(["/only/one.png"]) is None

    def test_pad_frac_widens_the_returned_band_beyond_the_raw_scoring_window(self, tmp_path):
        """Regression coverage for a real reported failure: a two-line
        caption taller than the band_frac scoring window got its second
        line clipped out of every OCR crop, because the raw window only
        has to overlap the true caption to score highest, not span all of
        it. pad_frac expands the returned band afterward so a line just
        outside the raw window still ends up inside the crop."""
        height, width = 300, 500
        caption_rows = (250, 280)  # 30px tall, band_frac=0.12 * 300 = 36px raw window
        paths = []
        import cv2
        for i in range(15):
            frame = _make_frame(height, width, caption_rows=caption_rows, seed=i)
            p = str(tmp_path / f"f{i:03d}.png")
            cv2.imwrite(p, frame)
            paths.append(p)

        unpadded = hardsub_ocr.detect_caption_band(paths, band_frac=0.12, pad_frac=0.0)
        padded = hardsub_ocr.detect_caption_band(paths, band_frac=0.12, pad_frac=0.6)

        raw_rows = (unpadded[1] - unpadded[0]) * height
        padded_rows = (padded[1] - padded[0]) * height
        assert padded_rows > raw_rows
        assert padded[0] <= unpadded[0]
        assert padded[1] >= unpadded[1]

    def test_pad_frac_clamps_to_frame_bounds(self, tmp_path):
        height, width = 300, 500
        caption_rows = (0, 20)  # right at the top edge -- padding above would go negative
        paths = []
        import cv2
        for i in range(15):
            frame = _make_frame(height, width, caption_rows=caption_rows, seed=i)
            p = str(tmp_path / f"f{i:03d}.png")
            cv2.imwrite(p, frame)
            paths.append(p)
        band = hardsub_ocr.detect_caption_band(paths, band_frac=0.12, pad_frac=0.6)
        assert band[0] >= 0.0
        assert band[1] <= 1.0


class TestUpscaleForOcr:
    def test_a_short_crop_is_upscaled_to_the_minimum_height(self):
        crop = np.zeros((40, 200, 3), dtype=np.uint8)
        result = hardsub_ocr._upscale_for_ocr(crop, min_height=120)
        assert result.shape[0] >= 120

    def test_a_tall_crop_is_returned_unchanged(self):
        crop = np.zeros((200, 500, 3), dtype=np.uint8)
        result = hardsub_ocr._upscale_for_ocr(crop, min_height=120)
        assert result.shape == crop.shape

    def test_scale_is_capped_at_max_scale(self):
        crop = np.zeros((10, 50, 3), dtype=np.uint8)
        result = hardsub_ocr._upscale_for_ocr(crop, min_height=120, max_scale=3.0)
        assert result.shape[0] == 30  # 10 * 3.0, not 10 * 12 to reach 120

    def test_zero_height_crop_is_returned_unchanged_without_crashing(self):
        crop = np.zeros((0, 50, 3), dtype=np.uint8)
        result = hardsub_ocr._upscale_for_ocr(crop)
        assert result.shape[0] == 0


class TestOcrFrameRegionUpscales:
    """Proves _ocr_frame_region actually applies the upscale to what gets
    OCR'd, end to end through a real cropped/written PNG -- not just that
    the helper function works in isolation."""

    def test_a_short_caption_crop_is_upscaled_before_ocr(self, monkeypatch, tmp_path):
        import cv2
        frame = np.zeros((300, 500, 3), dtype=np.uint8)
        frame_path = str(tmp_path / "frame.png")
        cv2.imwrite(frame_path, frame)

        seen_shapes = []
        def fake_tesseract(image_path, lang="chi_sim", tesseract_cmd=None, on_timeout=None):
            seen_shapes.append(cv2.imread(image_path).shape)
            return "text"
        monkeypatch.setattr(ocr_module, "extract_text_tesseract", fake_tesseract)

        # region (0.9, 1.0) of a 300px-tall frame is a 30px-tall crop --
        # well under the 120px floor, so it must come out upscaled (capped
        # at the default max_scale of 3x, so 90px here, not the full 120).
        hardsub_ocr._ocr_frame_region(frame_path, (0.9, 1.0), "chi_sim", "tesseract")

        assert seen_shapes[0][0] == 90


# Different enough that none counts as a misread of another.
CAPTIONS = ["今天晚上我们去吃火锅好不好", "我昨天才刚刚把作业交出去", "你到底有没有认真听我讲话",
            "那边的天气看起来真的很糟糕", "明年夏天一起去海边玩吧"]


class TestDropHeldLines:
    PROMPT = "握紧他们的手腕然后低声说话告诉他们想做什么"

    def _frames(self, captions, prompt_reads=None):
        """One sample per half second; each caption stays up for four samples."""
        frames, t = [], 0.0
        for n, caption in enumerate(captions):
            for _ in range(4):
                prompt = (prompt_reads or [self.PROMPT])[n % len(prompt_reads or [0])]
                frames.append((t, f"{prompt}\n{caption}"))
                t += 0.5
        return frames

    def test_a_prompt_card_under_changing_captions_is_left_out(self):
        captions = CAPTIONS
        out = hardsub_ocr.drop_held_lines(self._frames(captions), 0.5)
        assert all(self.PROMPT not in text for _ts, text in out)
        assert [text for _ts, text in out[::4]] == captions

    def test_the_card_is_left_out_whichever_way_each_frame_misreads_it(self):
        reads = [self.PROMPT, "握紧他们的手脑然后低声说活告诉他们想做什么",
                 "握紧他们的手腕然后低声说话告诉他们想做什么么"]
        captions = CAPTIONS
        out = hardsub_ocr.drop_held_lines(self._frames(captions, reads), 0.5)
        assert [text for _ts, text in out[::4]] == captions

    def test_a_caption_held_for_a_long_time_stays(self):
        frames = [(n * 0.5, "这句话在屏幕上停留了很久很久\nThis line stays up for a long time") for n in range(30)]
        assert hardsub_ocr.drop_held_lines(frames, 0.5) == frames

    def test_a_held_text_with_only_two_other_texts_beside_it_stays(self):
        out = hardsub_ocr.drop_held_lines(self._frames(CAPTIONS[:2] * 2), 0.5)
        assert all(self.PROMPT in text for _ts, text in out)

    def test_text_held_for_a_short_time_stays(self):
        captions = CAPTIONS[:3]
        out = hardsub_ocr.drop_held_lines(self._frames(captions), 0.5)
        assert all(self.PROMPT in text for _ts, text in out)


class TestDedupeIntoCues:
    def test_collapses_repeated_frames_into_one_cue(self):
        timed = [(0.0, "hello"), (1.0, "hello"), (2.0, "hello"), (3.0, "world")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0)
        assert len(cues) == 2
        assert cues[0] == {"start": 0.0, "end": 2.5, "text": "hello"}
        assert cues[1] == {"start": 2.5, "end": 3.5, "text": "world"}

    def test_blank_frames_end_a_cue_without_starting_one(self):
        timed = [(0.0, "hi"), (1.0, ""), (2.0, "  "), (3.0, "bye")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0)
        assert len(cues) == 2
        assert cues[0]["text"] == "hi"
        assert cues[1]["text"] == "bye"

    def test_whitespace_only_differences_still_merge(self):
        timed = [(0.0, "hi there"), (1.0, "hi  there"), (2.0, " hithere ")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0)
        assert len(cues) == 1
        assert cues[0]["start"] == 0.0
        assert cues[0]["end"] == 2.5

    def test_empty_input_returns_empty(self):
        assert hardsub_ocr.dedupe_into_cues([], interval_sec=1.0) == []

    def test_all_blank_returns_no_cues(self):
        timed = [(0.0, ""), (1.0, "  "), (2.0, "")]
        assert hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0) == []


class TestDedupeIntoCuesFuzzyMerge:
    def test_one_misread_character_in_a_long_caption_stays_one_cue_with_the_majority_text(self):
        timed = [(0.0, "我们明天早上八点出发"), (1.0, "我们明天早上八点出友"), (2.0, "我们明天早上八点出发"),
                 (3.0, "我们明天早上八点出发")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert cues == [{"start": 0.0, "end": 3.5, "text": "我们明天早上八点出发"}]

    def test_a_blurred_first_read_does_not_become_the_cue_text(self):
        timed = [(0.0, "Where are you going now"), (1.0, "Where are you going now"),
                 (2.0, "Where are you going now"), (3.0, "Where are you goinq now")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0)
        assert [c["text"] for c in cues] == ["Where are you going now"]
        timed = [(0.0, "Where are you goinq now"), (1.0, "Where are you going now"),
                 (2.0, "Where are you going now")]
        assert hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0)[0]["text"] == "Where are you going now"

    def test_short_captions_differing_by_one_character_stay_separate(self):
        timed = [(0.0, "第一章"), (1.0, "第一章"), (2.0, "第二章"), (3.0, "第二章")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert [c["text"] for c in cues] == ["第一章", "第二章"]

    def test_different_long_captions_do_not_merge(self):
        timed = [(0.0, "Where are you going now"), (1.0, "I will see you tomorrow ok")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0)
        assert len(cues) == 2


class TestDedupeIntoCuesStabilityFilter:
    """min_consecutive_samples: regression coverage for a real known
    limitation (see hardsub_ocr.py's module docstring) -- a single
    misread frame, or one transition/fade frame, splitting one real
    static caption into three cues instead of one."""

    def test_a_single_frame_blip_is_absorbed_not_split_out(self):
        timed = [(0.0, "hello"), (1.0, "hello"), (2.0, "hallo"), (3.0, "hello"),
                 (4.0, "hello")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert cues == [{"start": 0.0, "end": 4.5, "text": "hello"}]

    def test_a_real_change_still_registers_once_it_repeats(self):
        timed = [(0.0, "hello"), (1.0, "hello"), (2.0, "world"), (3.0, "world"),
                 (4.0, "world")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        # "world" starts half an interval before its FIRST appearance (t=2), not
        # the confirmation frame (t=3) -- the filter shouldn't add latency to a real caption.
        assert cues == [{"start": 0.0, "end": 1.5, "text": "hello"},
                        {"start": 1.5, "end": 4.5, "text": "world"}]

    def test_a_caption_sampled_only_once_is_dropped_as_indistinguishable_from_noise(self):
        timed = [(0.0, "hello"), (1.0, "hello"), (2.0, "brief"), (3.0, "hello"),
                 (4.0, "hello")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert cues == [{"start": 0.0, "end": 4.5, "text": "hello"}]

    def test_a_blank_frame_still_ends_a_cue_immediately_regardless_of_the_filter(self):
        timed = [(0.0, "hi"), (1.0, "hi"), (2.0, ""), (3.0, "bye"), (4.0, "bye")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert cues == [{"start": 0.0, "end": 1.5, "text": "hi"},
                        {"start": 2.5, "end": 4.5, "text": "bye"}]

    def test_default_min_consecutive_of_one_matches_the_old_behavior(self):
        timed = [(0.0, "hello"), (1.0, "hello"), (2.0, "world")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0)
        assert cues == [{"start": 0.0, "end": 1.5, "text": "hello"},
                        {"start": 1.5, "end": 2.5, "text": "world"}]


class TestExtractHardsubSubtitlesOrchestration:
    """ffmpeg frame extraction and the actual OCR call are mocked at their
    boundary -- neither ffmpeg nor tesseract is available in this
    environment, and this is testing the pipeline's own wiring (does it
    call things in the right order, with the right args, and shape its
    output correctly), not the frame-extraction or OCR engines themselves."""

    def test_wires_frames_through_band_detection_ocr_and_dedupe(self, monkeypatch, tmp_path):
        fake_frames = [(0.0, "f0.png"), (1.0, "f1.png"), (2.0, "f2.png")]
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                             lambda video_path, out_dir, interval_sec, job_id=None: fake_frames)
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))

        ocr_calls = []
        def fake_ocr(path, region, lang, backend, tesseract_cmd=None, on_timeout=None):
            ocr_calls.append((path, region, lang, backend))
            return {"f0.png": "hi", "f1.png": "hi", "f2.png": "bye"}[path]
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", fake_ocr)

        progress_seen = []
        result = hardsub_ocr.extract_hardsub_subtitles(
            "/fake/video.mp4", language="zh", sample_interval=1.0,
            progress_cb=progress_seen.append, tmp_dir=str(tmp_path),
            min_consecutive_samples=1)  # testing wiring/order, not the stability filter

        assert result == [
            {"start": 0.0, "end": 1.5, "text": "hi"},
            {"start": 1.5, "end": 2.5, "text": "bye"},
        ]
        assert [c[1] for c in ocr_calls] == [(0.8, 1.0)] * 3
        assert progress_seen == [pytest.approx(1 / 3), pytest.approx(2 / 3), 1.0]

    def test_counts_frames_tesseract_timed_out_on(self, monkeypatch, tmp_path):
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                             lambda video_path, out_dir, interval_sec, job_id=None:
                             [(0.0, "f0.png"), (1.0, "f1.png"), (2.0, "f2.png")])
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))

        def fake_ocr(path, region, lang, backend, tesseract_cmd=None, on_timeout=None):
            if path != "f1.png":
                on_timeout()
                return ""
            return "hi"
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", fake_ocr)
        info = {}
        hardsub_ocr.extract_hardsub_subtitles("/fake/video.mp4", tmp_dir=str(tmp_path), info=info,
                                              min_consecutive_samples=1)
        assert info["dropped_frames"] == 2

    def test_falls_back_to_bottom_quarter_when_band_undetected(self, monkeypatch, tmp_path):
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                             lambda video_path, out_dir, interval_sec, job_id=None: [(0.0, "f0.png")])
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: None)

        seen_regions = []
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region",
                             lambda path, region, lang, backend, tesseract_cmd=None, on_timeout=None:
                             seen_regions.append(region) or "x")

        hardsub_ocr.extract_hardsub_subtitles("/fake/video.mp4", tmp_dir=str(tmp_path))
        assert seen_regions == [(0.75, 1.0)]

    def test_no_frames_returns_empty_without_calling_ocr(self, monkeypatch, tmp_path):
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                             lambda video_path, out_dir, interval_sec, job_id=None: [])
        called = []
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region",
                             lambda *a, **k: called.append(1))
        result = hardsub_ocr.extract_hardsub_subtitles("/fake/video.mp4", tmp_dir=str(tmp_path))
        assert result == []
        assert called == []

    def test_defaults_to_requiring_two_consecutive_samples(self, monkeypatch, tmp_path):
        """A single-frame OCR blip on an otherwise-static caption is a real
        confirmed failure mode (see hardsub_ocr.py's module docstring) --
        the default pipeline call must actually use the stability filter,
        not just have it available as an unused option."""
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                             lambda video_path, out_dir, interval_sec, job_id=None:
                             [(0.0, "f0.png"), (1.0, "f1.png"), (2.0, "f2.png"), (3.0, "f3.png")])
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))
        texts = {"f0.png": "hello", "f1.png": "hello", "f2.png": "glitch", "f3.png": "hello"}
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region",
                             lambda path, region, lang, backend, tesseract_cmd=None, on_timeout=None: texts[path])

        result = hardsub_ocr.extract_hardsub_subtitles(
            "/fake/video.mp4", sample_interval=1.0, tmp_dir=str(tmp_path))

        assert result == [{"start": 0.0, "end": 3.5, "text": "hello"}]


class TestHardsubCancel:
    def _frames(self, tmp_path, n=3):
        paths = []
        for i in range(n):
            p = tmp_path / f"f{i}.png"
            p.write_bytes(b"x")
            paths.append((float(i), str(p)))
        return paths

    def test_cancel_check_stops_the_frame_loop_and_removes_the_frame_dir(self, tmp_path, monkeypatch):
        import background_jobs
        seen = {}
        frames = self._frames(tmp_path)

        def fake_extract(video, out_dir, interval_sec=1.0, job_id=None):
            seen["dir"] = out_dir
            seen["job_id"] = job_id
            return frames
        ocr_calls = []
        monkeypatch.setattr(hardsub_ocr, "extract_frames", fake_extract)
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths: (0.8, 1.0))
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region",
                            lambda *a, **k: ocr_calls.append(a) or "t")
        monkeypatch.setattr(ocr_module, "resolve_tesseract_lang", lambda *a, **k: "chi_sim")

        def cancel():
            if ocr_calls:
                raise background_jobs.JobCancelled("j")
        with pytest.raises(background_jobs.JobCancelled):
            hardsub_ocr.extract_hardsub_subtitles("v.mp4", job_id="j", cancel_check=cancel,
                                                  tmp_dir=str(tmp_path))
        assert len(ocr_calls) == 1
        assert seen["job_id"] == "j"
        assert not os.path.exists(seen["dir"])

    def test_extract_frames_routes_ffmpeg_through_run_cancellable_with_a_timeout(self, tmp_path, monkeypatch):
        import background_jobs
        got = {}
        monkeypatch.setattr(background_jobs, "run_cancellable",
                            lambda job_id, cmd, **k: got.update(job_id=job_id, cmd=cmd, **k))
        hardsub_ocr.extract_frames("v.mp4", str(tmp_path / "o"), 1.0, job_id="j")
        assert got["job_id"] == "j" and got["cmd"][0] == "ffmpeg"
        assert got["timeout"] == hardsub_ocr.EXTRACT_FRAMES_TIMEOUT_SECONDS

    def test_extract_frames_without_a_job_still_has_a_timeout(self, tmp_path, monkeypatch):
        got = {}
        monkeypatch.setattr(hardsub_ocr.subprocess, "run",
                            lambda cmd, **k: got.update(k))
        hardsub_ocr.extract_frames("v.mp4", str(tmp_path / "o"), 1.0)
        assert got["timeout"] == hardsub_ocr.EXTRACT_FRAMES_TIMEOUT_SECONDS


class TestHardsubBackendRouting:
    """No OCR engine runs here: whether PaddleOCR is installed is faked, and
    the engines are replaced at the ocr module boundary."""

    @pytest.fixture
    def run(self, monkeypatch, tmp_path):
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None: [(0.0, "f0.png")])
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))
        calls = []

        def fake_region(path, region, lang, backend, tesseract_cmd=None, on_timeout=None):
            calls.append((lang, backend))
            return "text"
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", fake_region)

        def go(**kwargs):
            info = {}
            hardsub_ocr.extract_hardsub_subtitles(
                "/fake.mp4", tmp_dir=str(tmp_path), min_consecutive_samples=1, info=info, **kwargs)
            return calls, info
        return go

    @pytest.mark.parametrize("language,paddle_lang", [("zh", "ch"), ("ko", "korean"), ("ja", "japan")])
    def test_paddle_uses_the_language_model(self, run, language, paddle_lang):
        calls, info = run(language=language, ocr_backend="paddle")
        assert calls == [(paddle_lang, "paddle")]
        assert info == {"backend": "paddle", "note": None, "dropped_frames": 0}

    def test_traditional_chinese_stays_on_the_ch_model_for_paddle_and_chi_tra_for_tesseract(self, run):
        assert run(language="zh", ocr_backend="paddle", chinese_script="traditional")[0] == [("ch", "paddle")]
        calls, _ = run(language="zh", ocr_backend="tesseract", chinese_script="traditional")
        assert calls[-1] == ("chi_tra", "tesseract")

    @pytest.mark.parametrize("language,tesseract_lang", [("zh", "chi_sim"), ("ja", "jpn"), ("ko", "kor")])
    def test_tesseract_keeps_its_language_pack(self, run, language, tesseract_lang):
        calls, info = run(language=language, ocr_backend="tesseract")
        assert calls == [(tesseract_lang, "tesseract")]
        assert info == {"backend": "tesseract", "note": None, "dropped_frames": 0}

    @pytest.fixture
    def rapidocr_installed(self, monkeypatch):
        def set_installed(installed):
            monkeypatch.setattr(hardsub_ocr.ocr_module, "backend_problem",
                                lambda backend, *a, **k: None if installed else object())
        return set_installed

    @pytest.mark.parametrize("language", ["zh", "ko", "ja"])
    def test_auto_picks_rapidocr_when_installed(self, run, monkeypatch, rapidocr_installed, language):
        rapidocr_installed(True)
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: True)
        calls, info = run(language=language, ocr_backend="auto")
        assert calls == [(language, "rapidocr")]
        assert info == {"backend": "rapidocr", "note": None, "dropped_frames": 0}

    @pytest.mark.parametrize("language,rapid", [("zh", False), ("ko", False), ("ja", False)])
    def test_auto_picks_paddle_when_rapidocr_cannot_read_it(self, run, monkeypatch, rapidocr_installed,
                                                            language, rapid):
        rapidocr_installed(rapid)
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: True)
        calls, info = run(language=language, ocr_backend="auto")
        assert calls[0][1] == "paddle"
        assert info == {"backend": "paddle", "note": None, "dropped_frames": 0}

    def test_auto_falls_back_to_tesseract_with_a_note_when_paddle_is_missing(self, run, monkeypatch,
                                                                              rapidocr_installed):
        rapidocr_installed(False)
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: False)
        calls, info = run(language="ko", ocr_backend="auto")
        assert calls == [("kor", "tesseract")]
        assert info == {"backend": "tesseract",
                        "note": "PaddleOCR isn't installed, so Tesseract was used.",
                        "dropped_frames": 0}

    def test_auto_for_a_language_paddle_is_not_mapped_for_uses_tesseract_without_a_note(
            self, run, monkeypatch):
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: True)
        _, info = run(language="en", ocr_backend="auto")
        assert info == {"backend": "tesseract", "note": None, "dropped_frames": 0}

    def test_rapidocr_reads_the_frame_in_the_source_language(self, run):
        assert run(language="ko", ocr_backend="rapidocr")[0] == [("ko", "rapidocr")]

    def test_chinese_korean_and_japanese_default_to_auto(self):
        for language in ("zh", "ko", "ja"):
            assert hardsub_ocr.ocr_module.default_hardsub_backend(language) == "auto"
        assert hardsub_ocr.ocr_module.default_hardsub_backend("en") == "tesseract"

    def test_auto_reads_japanese_with_rapidocr_then_paddle_then_tesseract(self, monkeypatch):
        monkeypatch.setattr(hardsub_ocr.ocr_module, "backend_problem", lambda b, *a, **k: None)
        assert hardsub_ocr.resolve_backend("auto", "ja") == ("rapidocr", None)
        monkeypatch.setattr(hardsub_ocr.ocr_module, "backend_problem",
                            lambda b, *a, **k: object() if b == "rapidocr" else None)
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: True)
        assert hardsub_ocr.resolve_backend("auto", "ja") == ("paddle", None)
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: False)
        assert hardsub_ocr.resolve_backend("auto", "ja") == ("tesseract", hardsub_ocr.PADDLE_MISSING_NOTE)

    @pytest.mark.parametrize("requested", ["paddle", "rapidocr", "tesseract"])
    def test_an_explicit_choice_is_never_overridden(self, monkeypatch, requested):
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: requested != "paddle")
        assert hardsub_ocr.resolve_backend(requested, "zh") == (requested, None)

    def test_paddle_installed_needs_both_packages(self, monkeypatch):
        import importlib.util
        present = {"paddleocr"}
        monkeypatch.setattr(importlib.util, "find_spec",
                            lambda name: object() if name in present else None)
        assert hardsub_ocr.paddle_installed() is False
        present.add("paddle")
        assert hardsub_ocr.paddle_installed() is True

    def test_the_frame_region_passes_lang_to_paddle_and_leaves_tesseract_untouched(
            self, monkeypatch, tmp_path):
        import cv2
        frame_path = str(tmp_path / "frame.png")
        cv2.imwrite(frame_path, np.zeros((300, 500, 3), dtype=np.uint8))
        seen = []
        monkeypatch.setattr(ocr_module, "extract_text_paddle",
                            lambda p, lang="ch": seen.append(("paddle", lang)) or " a ")
        monkeypatch.setattr(ocr_module, "extract_text_tesseract",
                            lambda p, lang="chi_sim", tesseract_cmd=None, on_timeout=None:
                            seen.append(("tesseract", lang, tesseract_cmd)) or " b ")
        assert hardsub_ocr._ocr_frame_region(frame_path, (0.8, 1.0), "korean", "paddle") == "a"
        assert hardsub_ocr._ocr_frame_region(
            frame_path, (0.8, 1.0), "kor", "tesseract", tesseract_cmd="/t") == "b"
        assert seen == [("paddle", "korean"), ("tesseract", "kor", "/t")]

    def test_rapidocr_frames_use_the_larger_pair_only_while_its_gpu_engine_is_ready(
            self, monkeypatch, tmp_path):
        import cv2
        from image_ocr import ocr_worker
        frame_path = str(tmp_path / "frame.png")
        cv2.imwrite(frame_path, np.zeros((300, 500, 3), dtype=np.uint8))
        seen, asked, ready = [], [], [False]
        monkeypatch.setattr(ocr_module, "extract_text_rapidocr",
                            lambda p, lang="zh", medium=False: seen.append((lang, medium)) or " a ")
        monkeypatch.setattr(ocr_worker, "start_gpu_load", lambda key="medium", wait=0.0: asked.append(key) or ready[0])
        assert hardsub_ocr._ocr_frame_region(frame_path, (0.8, 1.0), "zh", "rapidocr") == "a"
        ready[0] = True
        hardsub_ocr._ocr_frame_region(frame_path, (0.8, 1.0), "ja", "rapidocr")
        hardsub_ocr._ocr_frame_region(frame_path, (0.8, 1.0), "ko", "rapidocr")
        assert seen == [("zh", False), ("ja", True), ("ko", False)]
        assert asked == ["medium", "medium"], "Korean keeps its own recognizer and never loads the medium pair"
        columns = []
        monkeypatch.setattr(ocr_module, "extract_columns_rapidocr",
                            lambda p, lang, width, medium=False: columns.append((lang, medium)) or (" l ", " r "))
        assert hardsub_ocr._ocr_frame_region(frame_path, (0.8, 1.0), "zh", "rapidocr", split=True) == ("l", "r")
        ready[0] = False
        hardsub_ocr._ocr_frame_region(frame_path, (0.8, 1.0), "zh", "rapidocr", split=True)
        assert columns == [("zh", True), ("zh", False)], "side-by-side captions follow the same reader choice"

    def test_one_paddle_instance_is_cached_per_language(self, monkeypatch):
        try:
            paddleocr = pytest.importorskip("paddleocr")
        except RuntimeError as exc:
            pytest.skip(str(exc))
        made = []

        class FakePaddleOCR:
            def __init__(self, **kwargs):
                made.append(kwargs["lang"])

            def predict(self, path):
                return [{"rec_texts": ["x"]}]
        monkeypatch.setattr(paddleocr, "PaddleOCR", FakePaddleOCR)
        ocr_module.__dict__.pop("_paddle_instances", None)
        try:
            for lang in ("korean", "japan", "korean", "japan", "ch"):
                ocr_module.extract_text_paddle("/f.png", lang=lang)
        finally:
            ocr_module.__dict__.pop("_paddle_instances", None)
        assert made == ["korean", "japan", "ch"]


def test_sampled_frames_are_scaled_down_before_they_are_written(monkeypatch, tmp_path):
    """A multi-hour video's frames are all written before OCR runs: they are
    capped at FRAME_MAX_WIDTH (never upscaled), at the same JPEG quality."""
    from image_ocr import hardsub_ocr
    ran = []
    monkeypatch.setattr(hardsub_ocr.subprocess, "run", lambda cmd, **k: ran.append(cmd))
    hardsub_ocr.extract_frames("/v.mp4", str(tmp_path), interval_sec=0.5)
    vf = ran[0][ran[0].index("-vf") + 1]
    assert vf == f"fps=1/0.5:start_time=0:round=up,scale='min({hardsub_ocr.FRAME_MAX_WIDTH},iw)':-2"
    assert ran[0][ran[0].index("-q:v") + 1] == "2"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.parametrize("interval", [1.0, 0.5])
def test_each_sampled_frame_is_the_picture_on_screen_at_its_timestamp(tmp_path, interval):
    """ffmpeg's fps filter rounds to the nearest output frame by default, which filled frame i with
    the picture from about half an interval later. Each source frame here is as bright as its frame
    number, and the video starts 0.2 s after the audio, so a sampled frame tells which source frame
    it is."""
    import cv2
    fps, delay = 25, 0.2
    video = str(tmp_path / "count.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
                    "-itsoffset", str(delay), "-f", "lavfi",
                    "-i", f"color=c=black:s=64x64:r={fps}:d=4,geq=lum='16+2*N':cb=128:cr=128",
                    "-map", "1:v", "-map", "0:a", "-t", "4.2", "-c:v", "ffv1", "-c:a", "pcm_s16le", video],
                   check=True, capture_output=True, timeout=60)
    frames = hardsub_ocr.extract_frames(video, str(tmp_path / "frames"), interval_sec=interval)
    assert [ts for ts, _ in frames][:3] == [0.0, interval, 2 * interval]
    for ts, path in frames:
        # The JPEGs are full range: limited-range luma 16 + 2N reads back as about 2N * 255 / 219.
        shown = delay + round(cv2.imread(path, cv2.IMREAD_GRAYSCALE).mean() * 219 / 255 / 2) / fps
        if ts < delay:
            # Before the video starts, the first picture stands in, not one from later on.
            assert shown == pytest.approx(delay), (ts, shown)
            continue
        # The picture on screen at ts is the last source frame at or before ts.
        assert ts - 1 / fps < shown <= ts + 1e-6, (ts, shown)


class TestCueSpan:
    def test_each_end_sits_half_an_interval_out_from_its_sample(self):
        assert hardsub_ocr.cue_span(3.0, 5.0, 1.0) == (2.5, 5.5)
        assert hardsub_ocr.cue_span(3.0, 3.0, 0.5) == (2.75, 3.25)

    def test_a_caption_on_the_first_sample_starts_at_zero(self):
        assert hardsub_ocr.cue_span(0.0, 2.0, 1.0) == (0.0, 2.5)


class TestHardsubScript:
    def _run(self, monkeypatch, tmp_path, language, script):
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None:
                            [(0.0, "f0.png"), (1.0, "f1.png")])
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region",
                            lambda *a, **k: "這是我的自白書")
        return hardsub_ocr.extract_hardsub_subtitles(
            "/fake/video.mp4", language=language, chinese_script=script,
            tmp_dir=str(tmp_path))

    def test_traditional_reading_is_converted_for_a_simplified_title(self, monkeypatch, tmp_path):
        class FakeT2S:
            def convert(self, text):
                return text.replace("這", "这").replace("書", "书")
        monkeypatch.setattr(hardsub_ocr.segment, "opencc_t2s", lambda: FakeT2S())
        result = self._run(monkeypatch, tmp_path, "zh", "simplified")
        assert [c["text"] for c in result] == ["这是我的自白书"]

    def test_without_opencc_the_reading_is_left_as_read(self, monkeypatch, tmp_path):
        def missing():
            raise ImportError("opencc")
        monkeypatch.setattr(hardsub_ocr.segment, "opencc_t2s", missing)
        result = self._run(monkeypatch, tmp_path, "zh", "simplified")
        assert [c["text"] for c in result] == ["這是我的自白書"]

    def test_a_traditional_title_keeps_the_reading(self, monkeypatch, tmp_path):
        result = self._run(monkeypatch, tmp_path, "zh", "traditional")
        assert [c["text"] for c in result] == ["這是我的自白書"]

    def test_other_languages_are_not_converted(self, monkeypatch, tmp_path):
        result = self._run(monkeypatch, tmp_path, "ja", "simplified")
        assert [c["text"] for c in result] == ["這是我的自白書"]


class TestQwen3VlHardsub:
    """The vision backend is explicit-only; a failure hands the rest of the run to RapidOCR."""

    @pytest.fixture
    def frames(self, monkeypatch):
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None:
                            [(0.0, "f0.png"), (1.0, "f1.png"), (2.0, "f2.png")])
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))

    def _run(self, tmp_path, backend="qwen3_vl_4b"):
        info = {}
        hardsub_ocr.extract_hardsub_subtitles(
            "/fake.mp4", language="zh", ocr_backend=backend, tmp_dir=str(tmp_path),
            min_consecutive_samples=1, info=info)
        return info

    def test_auto_never_picks_the_vision_model(self, monkeypatch):
        monkeypatch.setattr(hardsub_ocr, "paddle_installed", lambda: True)
        assert hardsub_ocr.resolve_backend("auto", "zh")[0] != "qwen3_vl_4b"
        assert hardsub_ocr.resolve_backend("qwen3_vl_8b", "zh") == ("qwen3_vl_8b", None)

    def test_reads_every_frame_with_the_chosen_size(self, frames, monkeypatch, tmp_path):
        calls = []
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region",
                            lambda path, region, lang, backend, **k: calls.append((lang, backend)) or "x")
        info = self._run(tmp_path, "qwen3_vl_8b")
        assert calls == [("zh", "qwen3_vl_8b")] * 3
        assert info["backend"] == "qwen3_vl_8b" and info["note"] is None

    def test_a_failure_switches_the_rest_of_the_run_to_rapidocr_with_a_note(self, frames, monkeypatch, tmp_path):
        calls = []

        def region(path, region, lang, backend, **k):
            calls.append(backend)
            if backend == "qwen3_vl_4b":
                raise RuntimeError("Not enough free GPU memory")
            return "x"
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", region)
        info = self._run(tmp_path)
        assert calls == ["qwen3_vl_4b", "rapidocr", "rapidocr", "rapidocr"]
        assert info["backend"] == "rapidocr"
        assert "Not enough free GPU memory" in info["note"] and "RapidOCR was used" in info["note"]

    def test_other_backends_still_raise(self, frames, monkeypatch, tmp_path):
        def region(*a, **k):
            raise RuntimeError("boom")
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", region)
        with pytest.raises(RuntimeError):
            self._run(tmp_path, "rapidocr")

    def test_cancel_stops_a_slow_vision_frame_and_the_job_ends_cancelled_not_on_rapidocr(self, frames, monkeypatch, tmp_path):
        import background_jobs
        cancelled = {"on": False}
        calls = []

        def region(path, region, lang, backend, should_stop=None, **k):
            calls.append(backend)
            cancelled["on"] = True          # Cancel arrives while the model is generating
            assert should_stop() is True    # generate() would see this and stop early
            return "partial"

        def cancel():
            if cancelled["on"]:
                raise background_jobs.JobCancelled("j")
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", region)
        with pytest.raises(background_jobs.JobCancelled):
            hardsub_ocr.extract_hardsub_subtitles(
                "/fake.mp4", language="zh", ocr_backend="qwen3_vl_4b", tmp_dir=str(tmp_path),
                cancel_check=cancel, job_id="j")
        assert calls == ["qwen3_vl_4b"]     # no RapidOCR retry of the cancelled frame

    def test_without_a_cancel_check_there_is_no_stop_probe(self):
        assert hardsub_ocr._cancel_probe(None) is None


class TestUnchangedBandIsNotReread:
    """A frame whose caption strip is the same picture as the last one read reuses that
    text, but a one-glyph change or a slow fade must still be read."""

    @staticmethod
    def _run(monkeypatch, tmp_path, bands, texts_by_name, on_timeout_names=()):
        import cv2
        frames = []
        for i, band in enumerate(bands):
            frame = np.full((100, 200, 3), 30, dtype=np.uint8)
            frame[80:, :] = band
            path = str(tmp_path / f"f{i}.png")
            cv2.imwrite(path, frame)
            frames.append((float(i), path))
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None: frames)
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))
        reads = []

        def fake_ocr(path, region, lang, backend, tesseract_cmd=None, on_timeout=None):
            name = os.path.basename(path)
            reads.append(name)
            if name in on_timeout_names:
                on_timeout()
                return ""
            return texts_by_name[name]
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", fake_ocr)
        cues = hardsub_ocr.extract_hardsub_subtitles("v.mp4", sample_interval=1.0, tmp_dir=str(tmp_path))
        return cues, reads

    @staticmethod
    def _band(glyph_value=200):
        band = np.full((20, 200, 3), 230, dtype=np.uint8)
        band[5:15, 20:40] = glyph_value
        return band

    def test_static_caption_is_read_once_and_cues_match_a_full_read(self, monkeypatch, tmp_path):
        same = self._band()
        texts = {f"f{i}.png": "hello" for i in range(6)}
        cues, reads = self._run(monkeypatch, tmp_path, [same] * 6, texts)
        assert reads == ["f0.png"]
        assert cues == [{"start": 0.0, "end": 5.5, "text": "hello"}]

    def test_one_glyph_change_is_read(self, monkeypatch, tmp_path):
        a, b = self._band(), self._band()
        b[5:15, 60:70] = 0  # one more dark stroke on a bright strip
        texts = {"f0.png": "hello", "f1.png": "hello", "f2.png": "hellp", "f3.png": "hellp"}
        cues, reads = self._run(monkeypatch, tmp_path, [a, a, b, b], texts)
        assert reads == ["f0.png", "f2.png"]
        assert [c["text"] for c in cues] == ["hello", "hellp"]

    def test_slow_fade_cannot_drift_past_the_last_frame_read(self, monkeypatch, tmp_path):
        # each step is under the threshold from its neighbour but not from the frame read
        bands = [self._band(200 - 8 * i) for i in range(5)]
        texts = {f"f{i}.png": "x" for i in range(5)}
        _, reads = self._run(monkeypatch, tmp_path, bands, texts)
        assert len(reads) > 1

    def test_frame_tesseract_timed_out_on_is_read_again(self, monkeypatch, tmp_path):
        same = self._band()
        texts = {f"f{i}.png": "hi" for i in range(3)}
        _, reads = self._run(monkeypatch, tmp_path, [same] * 3, texts, on_timeout_names=("f0.png",))
        assert reads == ["f0.png", "f1.png"]


CAPTION_ZH = (0.25, 0.80, 0.75, 0.88)
CAPTION_EN = (0.25, 0.88, 0.75, 0.96)


def _caption(f, row=CAPTION_ZH):
    """The caption's box as frame f's own text makes it: the line is a different length each time."""
    return (row[0] - 0.03 * (f % 5), row[1], row[2] + 0.04 * (f % 4), row[3])


def _chat_frames(n=10, with_captions=True):
    """A goals box at the top left, a chat list at the bottom left (different text each frame), a clock."""
    frames = []
    for f in range(n):
        goals = [(0.005, 0.10 + 0.03 * i, 0.12, 0.125 + 0.03 * i) for i in range(4)]
        chat = [(0.015, 0.60 + 0.04 * i, 0.06 + 0.012 * ((f * 3 + i) % 7), 0.625 + 0.04 * i) for i in range(5)]
        frames.append(goals + chat + [(0.90, 0.04, 0.97, 0.09)])
        if with_captions and f % 2:
            frames[-1] += [_caption(f), _caption(f, CAPTION_EN)]
    return frames


def _covered(zones, box):
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return any(z[0] <= cx <= z[2] and z[1] <= cy <= z[3] for z in zones)


class TestNoTouchZones:
    def test_chat_goals_and_clock_are_zoned_and_the_captions_are_not(self):
        frames = _chat_frames()
        zones = hardsub_ocr.find_no_touch_zones(frames)
        assert _covered(zones, frames[0][4])       # a chat line
        assert _covered(zones, frames[0][0])       # the goals box
        assert _covered(zones, (0.90, 0.04, 0.97, 0.09))  # the clock
        assert not _covered(zones, CAPTION_ZH) and not _covered(zones, CAPTION_EN)

    def test_two_panels_in_one_column_stay_two_zones_so_the_gap_between_is_free(self):
        zones = hardsub_ocr.find_no_touch_zones(_chat_frames())
        assert not _covered(zones, (0.05, 0.45, 0.1, 0.5))

    def test_no_side_text_means_no_zones(self):
        frames = [[_caption(f), _caption(f, CAPTION_EN)] for f in range(8)]
        assert hardsub_ocr.find_no_touch_zones(frames) == []

    def test_a_label_seen_in_a_single_frame_is_not_a_zone(self):
        frames = [[_caption(f)] for f in range(8)]
        frames[3] = frames[3] + [(0.02, 0.1, 0.12, 0.14), (0.02, 0.2, 0.12, 0.24)]
        assert hardsub_ocr.find_no_touch_zones(frames) == []

    def test_a_short_caption_set_to_one_side_is_never_taken_for_chat(self):
        frames = [[(0.13, 0.55, 0.4 + 0.04 * f, 0.69), (0.15, 0.68, 0.36 + 0.04 * f, 0.77)] for f in range(8)]
        assert hardsub_ocr.find_no_touch_zones(frames) == []

    def test_a_card_that_stays_put_is_zoned_even_in_the_middle(self):
        card = (0.3, 0.45, 0.7, 0.6)
        frames = [[card] + ([_caption(f, CAPTION_EN)] if f % 3 == 0 else []) for f in range(9)]
        zones = hardsub_ocr.find_no_touch_zones(frames)
        assert _covered(zones, card) and not _covered(zones, _caption(0, CAPTION_EN))

    def test_a_caption_reaching_into_the_chat_columns_limits_the_zone_to_the_columns_before_it(self):
        frames = _chat_frames()
        frames[1] = frames[1] + [(0.10, 0.62, 0.8, 0.70)]
        zones = hardsub_ocr.find_no_touch_zones(frames)
        assert not _covered(zones, (0.4, 0.62, 0.8, 0.70))

    def test_blanking_removes_the_text_inside_the_zone_only(self):
        img = np.zeros((100, 100), dtype=np.uint8)
        img[10:20, 10:30] = 255
        img[80:90, 40:60] = 255
        out = hardsub_ocr._blank_zones(img, [(0.0, 0.0, 0.5, 0.5)])
        assert out[10:20, 10:30].max() == 0
        assert out[80:90, 40:60].min() == 255
        assert img[10:20, 10:30].min() == 255  # the original is left alone


class TestStaticLayerBlanking:
    def _zones(self, pixel):
        zones = hardsub_ocr._ZoneSet([(0.0, 0.0, 0.5, 0.5)])
        median = np.full((100, 100, 3), 60, dtype=np.uint8)
        median[10:20, 10:30] = 255
        zones.layer = (median, np.ones((100, 100), dtype=bool))
        zones.pixel_zones = [(0.0, 0.0, 0.5, 0.5)] if pixel else []
        return zones

    def _frame(self):
        img = np.full((100, 100, 3), 60, dtype=np.uint8)
        img[10:20, 10:30] = 255      # the fixed label
        img[30:34, 5:45] = 0         # a caption stroke drawn across the zone
        return img

    def test_a_fixed_label_is_blanked_but_a_caption_stroke_over_it_survives(self):
        out = hardsub_ocr._blank_zones(self._frame(), self._zones(pixel=True))
        assert out[12:18, 12:28].max() == np.median(self._frame())
        assert out[31:33, 10:40].max() == 0

    def test_a_zone_not_flagged_is_filled_whole(self):
        out = hardsub_ocr._blank_zones(self._frame(), self._zones(pixel=False))
        assert out[31:33, 10:40].min() == np.median(self._frame())

    def test_the_static_layer_needs_several_frames_of_one_size(self):
        frame = np.zeros((10, 10, 3), dtype=np.uint8)
        assert hardsub_ocr._static_layer([frame, frame]) is None
        median, still = hardsub_ocr._static_layer([frame, frame, frame])
        assert still.all() and median.max() == 0


class TestCaptionBandFromBoxes:
    def test_covers_the_rows_the_captions_use_and_ignores_zoned_text(self):
        frames = _chat_frames()
        zones = hardsub_ocr.find_no_touch_zones(frames)
        top, bottom = hardsub_ocr.caption_band_from_boxes(frames, zones)
        assert top <= CAPTION_ZH[1] and bottom >= CAPTION_EN[3]
        assert top > 0.7  # the chat rows above the captions are not in the band

    def test_too_little_text_gives_no_band(self):
        assert hardsub_ocr.caption_band_from_boxes([[_caption(0)]], []) is None


class TestZonesReachTheRead:
    def test_rapidocr_reads_get_the_zones_and_the_band_is_found_with_them(self, monkeypatch, tmp_path):
        fake_frames = [(0.0, "f0.png"), (1.0, "f1.png")]
        zone = (0.0, 0.4, 0.3, 0.8)
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None: fake_frames)
        monkeypatch.setattr(hardsub_ocr, "_detect_zones", lambda frames, language="zh": ([zone], [hardsub_ocr.Area(0.7, 1.0)], []))
        band_zones = []
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band",
                            lambda paths, zones=(): band_zones.append(zones) or (0.8, 1.0))
        seen = []
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region",
                            lambda path, region, lang, backend, tesseract_cmd=None, on_timeout=None, zones=():
                            seen.append(zones) or "hi")
        info = {}
        hardsub_ocr.extract_hardsub_subtitles("/v.mp4", ocr_backend="rapidocr", tmp_dir=str(tmp_path), info=info)
        assert band_zones == []  # the band came from the boxes, not from edge density
        assert seen and all(z == [zone] for z in seen)
        assert info["no_touch_zones"] == 1

    def test_other_backends_do_not_look_for_zones(self, monkeypatch, tmp_path):
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None: [(0.0, "f0.png"), (1.0, "f1.png")])
        monkeypatch.setattr(hardsub_ocr, "_detect_zones",
                            lambda frames, language="zh": pytest.fail("zones searched for a non-RapidOCR backend"))
        monkeypatch.setattr(hardsub_ocr, "detect_caption_band", lambda paths, **k: (0.8, 1.0))
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", lambda *a, **k: "hi")
        hardsub_ocr.extract_hardsub_subtitles("/v.mp4", ocr_backend="tesseract", tmp_dir=str(tmp_path))

    def test_a_failing_reader_means_no_zones_not_a_failed_run(self, monkeypatch, tmp_path):
        import cv2
        path = str(tmp_path / "f.png")
        cv2.imwrite(path, np.zeros((20, 20, 3), dtype=np.uint8))
        def boom(*a, **k):
            raise RuntimeError("reader gone")
        monkeypatch.setattr(ocr_module, "rapidocr_lines", boom)
        assert hardsub_ocr._detect_zones([(0.0, path), (1.0, path)]) == ([], None, [])


class TestOverlayTexts:
    def _frames(self):
        title = (0.1, 0.05, 0.4, 0.1, "Stream Title")
        return [[title, (0.2, 0.85, 0.8, 0.92, w)] for w in ("alpha sentence", "bravo remark", "charlie words", "delta phrase", "echo talking", "foxtrot lines", "golf speech", "hotel chatter", "india report", "juliet reply")]

    def test_text_in_many_frames_is_an_overlay_but_changing_captions_are_not(self):
        assert hardsub_ocr.find_overlay_texts(self._frames()) == ["StreamTitle"]

    def test_overlay_lines_are_dropped_from_a_read(self):
        assert hardsub_ocr._drop_overlay_lines("Stream Title\nhello there", ["StreamTitle"]) == "hello there"

    def test_a_misread_of_an_overlay_is_dropped_but_a_short_caption_that_shares_its_words_is_kept(self):
        overlays = ["抓住他们的头发在他们耳边低声说"]
        assert hardsub_ocr._drop_overlay_lines("抓住他们的头发在他们耳边低声", overlays) == ""
        caption = "抓住头发低声说\nGrab her hair"
        assert hardsub_ocr._drop_overlay_lines(caption, overlays) == caption

    def test_a_one_character_line_is_dropped(self):
        assert hardsub_ocr._drop_overlay_lines("9\nhello there", ["StreamTitle"]) == "hello there"

    def test_a_lone_one_character_caption_is_kept(self):
        assert hardsub_ocr._drop_overlay_lines("好", ["StreamTitle"]) == "好"

    def test_band_ignores_overlays_and_stays_narrow(self):
        frames = self._frames()
        band = hardsub_ocr.caption_band_from_boxes(frames, [], overlays=["StreamTitle"])
        assert band[0] > 0.8


class TestDedupeMissingLinesAndShortCaptions:
    def test_a_read_missing_one_line_of_the_same_caption_is_the_same_caption(self):
        both = "那我们下次直播应该还是会看到吧\nBut guess we'll see these"
        timed = [(0.0, "那我们下次直播应该还是会看到吧"), (1.0, both), (2.0, both)]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert cues == [{"start": 0.0, "end": 2.5, "text": both}]

    def test_different_captions_that_share_words_do_not_merge_as_a_subset(self):
        timed = [(0.0, "I don't know"), (1.0, "I don't know what to do"), (2.0, "I don't know what to do")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert [c["text"] for c in cues] == ["I don't know", "I don't know what to do"]

    def test_a_long_caption_read_once_is_kept_not_dropped_as_a_blip(self):
        timed = [(0.0, ""), (1.0, "不知道欸\nI don't know"), (2.0, ""), (3.0, "")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert cues == [{"start": 0.5, "end": 1.5, "text": "不知道欸\nI don't know"}]

    def test_a_long_one_off_between_two_captions_is_its_own_cue(self):
        timed = [(0.0, "first caption here"), (1.0, "first caption here"), (2.0, "something else entirely"),
                 (3.0, "last caption words"), (4.0, "last caption words")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert [c["text"] for c in cues] == ["first caption here", "something else entirely", "last caption words"]
        assert cues[1]["start"] == 1.5 and cues[1]["end"] == 2.5


class TestZonesStayOffCaptionText:
    def test_a_ticker_zone_is_trimmed_where_a_caption_line_sits_next_to_it(self):
        ticker = (0.12, 0.943, 0.88, 0.993)
        frames = []
        for f in range(10):
            boxes = [ticker, (0.01, 0.948, 0.11, 0.987)]
            if f % 2:
                boxes += [(0.3 - 0.02 * (f % 5), 0.90, 0.7 + 0.03 * (f % 4), 0.939)]
            frames.append(boxes)
        zones = hardsub_ocr.find_no_touch_zones(frames)
        assert _covered(zones, (0.2, 0.95, 0.8, 0.99))
        assert not _covered(zones, (0.3, 0.90, 0.7, 0.939))
        assert all(z[1] >= 0.939 for z in zones if z[0] <= 0.5 <= z[2])


class TestCuesDoNotHoldAcrossAGap:
    def test_a_caption_gone_for_several_samples_and_back_is_two_cues(self):
        cap = "宝贝\nBaby, it is you"
        timed = [(0.0, cap), (1.0, cap), (2.0, "abc"), (3.0, "xyz"), (4.0, "qrs"), (5.0, cap), (6.0, cap)]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert [(c["start"], c["end"]) for c in cues] == [(0.0, 1.5), (4.5, 6.5)]

    def test_one_flicker_sample_still_does_not_split_a_caption(self):
        timed = [(0.0, "hello there"), (1.0, "hello there"), (2.0, "zzz"), (3.0, "hello there")]
        cues = hardsub_ocr.dedupe_into_cues(timed, interval_sec=1.0, min_consecutive=2)
        assert len(cues) == 1 and cues[0]["end"] == 3.5


class TestBigPanelsAreNotTrimmedByCaptionsCrossingThem:
    def test_a_caption_crossing_a_large_zone_leaves_it_whole(self):
        panel = [(0.01, 0.10 + 0.03 * i, 0.12, 0.125 + 0.03 * i) for i in range(20)]
        frames = []
        for f in range(10):
            boxes = list(panel)
            if f % 2:
                boxes.append((0.05 + 0.02 * (f % 4), 0.3 + 0.1 * (f % 3), 0.9, 0.38 + 0.1 * (f % 3)))
            frames.append(boxes)
        zones = hardsub_ocr.find_no_touch_zones(frames)
        assert _covered(zones, panel[0]) and _covered(zones, panel[-1])


class TestWideCaptionOverASmallLabel:
    def test_a_wide_line_crossing_a_small_zone_is_not_inside_it(self):
        label_zone = (0.47, 0.56, 0.56, 0.63)
        wide_line = (0.28, 0.563, 0.72, 0.685)
        assert not hardsub_ocr._in_zone(wide_line, [label_zone])
        assert hardsub_ocr._in_zone((0.48, 0.57, 0.55, 0.62), [label_zone])

    def test_the_band_reaches_up_to_a_wide_line_that_crosses_a_label(self):
        label_zone = (0.47, 0.56, 0.56, 0.63)
        frames = [[(0.28, 0.563, 0.72, 0.685 + 0.01 * f), (0.3, 0.8, 0.7, 0.9)] for f in range(5)]
        top, _bottom = hardsub_ocr.caption_band_from_boxes(frames, [label_zone])
        assert top < 0.563


class TestTallBandReadsItsBottomStripToo:
    def test_a_line_only_the_strip_read_finds_is_added(self):
        calls = []
        def read(path, region):
            calls.append(region)
            return "像什麼樣的" if region == (0.1, 1.0) else "像什麼樣的\nLike what kind of things"
        text = hardsub_ocr._read_band(read, "f.png", (0.1, 1.0))
        assert text == "像什麼樣的\nLike what kind of things"
        assert calls == [(0.1, 1.0), (0.75, 1.0)]

    def test_a_narrow_band_is_read_once(self):
        calls = []
        def read(path, region):
            calls.append(region)
            return "hi"
        assert hardsub_ocr._read_band(read, "f.png", (0.7, 1.0)) == "hi"
        assert calls == [(0.7, 1.0)]


class TestStripReadDoesNotDuplicateMisreads:
    def test_a_slightly_different_read_of_a_known_line_is_not_added(self):
        def read(path, region):
            return ("没什么好抱怨的\nWhat is there to complain about" if region == (0.1, 1.0)
                    else "没什么好抱恋的\nWhat is there to complain about?")
        assert hardsub_ocr._read_band(read, "f.png", (0.1, 1.0)) == "没什么好抱怨的\nWhat is there to complain about"


class TestEmptyBandReadSkipsTheStrip:
    def test_a_frame_with_no_text_is_read_once_even_when_the_band_is_tall(self):
        calls = []
        def read(path, region):
            calls.append(region)
            return ""
        assert hardsub_ocr._read_band(read, "f.png", (0.1, 1.0)) == ""
        assert calls == [(0.1, 1.0)]


class TestBilingualReadSkipsTheStrip:
    def test_a_read_with_both_a_zh_and_an_english_line_is_not_read_again(self):
        calls = []
        def read(path, region):
            calls.append(region)
            return "妳怎么了\nWhat's wrong"
        assert hardsub_ocr._read_band(read, "f.png", (0.1, 1.0)) == "妳怎么了\nWhat's wrong"
        assert calls == [(0.1, 1.0)]

    def test_a_zh_only_read_is_still_read_again(self):
        calls = []
        def read(path, region):
            calls.append(region)
            return "妳怎么了"
        hardsub_ocr._read_band(read, "f.png", (0.1, 1.0))
        assert len(calls) == 2


def _said(box, text):
    return (*box, text)


_LINES = ("alpha sentence", "bravo remark", "charlie words", "delta phrase", "echo talking",
          "foxtrot lines", "golf speech", "hotel chatter", "india report", "juliet reply")
_TOP = (0.1, 0.05, 0.6, 0.12)
_BOTTOM = (0.2, 0.85, 0.7, 0.93)


def _areas(frames):
    band = hardsub_ocr.caption_band_from_boxes(frames, [])
    return hardsub_ocr.caption_areas(frames, [], band)


class TestCaptionAreas:
    def test_captions_at_the_top_and_the_bottom_are_two_areas(self):
        frames = [[_said(_TOP, a), _said(_BOTTOM, a[::-1])] for a in _LINES]
        top, bottom = sorted(_areas(frames))
        assert top.top < 0.05 and top.bottom < 0.3 and bottom.top > 0.7 and bottom.bottom > 0.93
        assert not top.split and not bottom.split

    def test_one_caption_area_is_the_band_it_always_was(self):
        frames = [[_said(_BOTTOM, a)] for a in _LINES]
        band = hardsub_ocr.caption_band_from_boxes(frames, [])
        assert _areas(frames) == [hardsub_ocr.Area(*band)]

    def test_text_that_never_changes_or_is_seen_once_adds_no_area(self):
        frames = [[_said(_BOTTOM, a)] + ([_said(_TOP, "Stream Title")] if i < 3 else [])
                  for i, a in enumerate(_LINES)]
        frames[5].append(_said((0.3, 0.4, 0.6, 0.45), "shop sign"))
        assert len(_areas(frames)) == 1

    def test_two_speakers_side_by_side_split_the_area(self):
        left, right = (0.02, 0.5, 0.45, 0.6), (0.55, 0.5, 0.98, 0.6)
        frames = [[_said(left, a), _said(right, a[::-1])] for a in _LINES]
        assert [a.split for a in _areas(frames)] == [True]

    def test_centred_captions_of_changing_length_do_not_split(self):
        frames = [[_said((0.3 - 0.02 * i, 0.8, 0.7 + 0.02 * i, 0.9), a)] for i, a in enumerate(_LINES)]
        assert [a.split for a in _areas(frames)] == [False]


class TestSeveralAreasAreReadAndMerged:
    TOP, BOTTOM = hardsub_ocr.Area(0.0, 0.2), hardsub_ocr.Area(0.8, 1.0)

    def _run(self, monkeypatch, tmp_path, areas, shades, texts):
        """shades: per frame, the grey of the top and bottom rows; texts: (frame, rows top) to read."""
        import cv2
        frames = []
        for i, (top, bottom) in enumerate(shades):
            img = np.full((100, 200, 3), 30, dtype=np.uint8)
            img[:20], img[80:] = top, bottom
            path = str(tmp_path / f"f{i}.png")
            cv2.imwrite(path, img)
            frames.append((float(i), path))
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None: frames)
        monkeypatch.setattr(hardsub_ocr, "_detect_zones", lambda frames, language="zh": ([], areas, []))
        reads = []

        def fake_ocr(path, region, lang, backend, tesseract_cmd=None, on_timeout=None, split=False):
            key = (os.path.basename(path), region[0])
            reads.append(key)
            return texts[key]
        monkeypatch.setattr(hardsub_ocr, "_ocr_frame_region", fake_ocr)
        cues = hardsub_ocr.extract_hardsub_subtitles("v.mp4", ocr_backend="rapidocr", sample_interval=1.0,
                                                      tmp_dir=str(tmp_path))
        return cues, reads

    def test_each_area_keeps_its_own_timing_and_only_a_changed_one_is_read(self, monkeypatch, tmp_path):
        shades = [(100, 150), (100, 150), (100, 200), (100, 200)]
        texts = {("f0.png", 0.0): "upper words", ("f0.png", 0.8): "first lower",
                 ("f2.png", 0.8): "second lower"}
        cues, reads = self._run(monkeypatch, tmp_path, [self.BOTTOM, self.TOP], shades, texts)
        assert sorted(reads) == sorted(texts)
        assert cues == [{"start": 0.0, "end": 1.5, "text": "first lower"},
                        {"start": 0.0, "end": 3.5, "text": "upper words"},
                        {"start": 1.5, "end": 3.5, "text": "second lower"}]

    def test_a_split_area_is_read_once_and_gives_each_side_its_own_cues(self, monkeypatch, tmp_path):
        area = hardsub_ocr.Area(0.0, 0.2, split=True)
        texts = {("f0.png", 0.0): ("left words", "right words"), ("f2.png", 0.0): ("left words", "")}
        cues, reads = self._run(monkeypatch, tmp_path, [area], [(100, 0), (100, 0), (200, 0), (200, 0)], texts)
        assert reads == [("f0.png", 0.0), ("f2.png", 0.0)]
        assert cues == [{"start": 0.0, "end": 3.5, "text": "left words"},
                        {"start": 0.0, "end": 1.5, "text": "right words"}]

    def test_the_columns_read_places_each_line_by_its_centre(self, monkeypatch):
        def quad(x0, x1):
            return [(x0, 0), (x1, 0), (x1, 10), (x0, 10)]

        class Result:
            txts = ("right", "left, reaching past the middle")
            boxes = [quad(90, 190), quad(0, 108)]
        monkeypatch.setattr(ocr_module, "_run_rapidocr", lambda *a, **k: Result())
        assert ocr_module.extract_columns_rapidocr("f.png", "zh", 200) == (
            "left, reaching past the middle", "right")


class TestHardsubReadAhead:
    """Caption crops batched to the GPU reader: the same cues as reading frame by frame."""

    # Each frame's picture stands for its caption; equal neighbours are one unchanged band.
    CAPTIONS = [1, 1, 2, 2, 2, 3, 0, 4, 4, 5, 5, 5]

    def _run(self, monkeypatch, tmp_path, batch, unread=None, cancel_check=None):
        import types

        import cv2
        import numpy as np
        from image_ocr import ocr_worker
        frames = []
        for i, caption in enumerate(self.CAPTIONS):
            path = str(tmp_path / f"f{i}.png")
            cv2.imwrite(path, np.full((200, 100, 3), caption * 40, dtype=np.uint8))
            frames.append((float(i), path))
        unread = unread or {}
        seen = {"batches": [], "single": []}

        def text_of(crop):
            value = int(crop[0, 0, 0]) // 40
            return types.SimpleNamespace(txts=(chr(ord("甲") + value) * 8,) if value else (), scores=None, boxes=None)

        def read_many(key, crops):
            seen["batches"].append([text_of(c).txts for c in crops])
            return [unread.get(n, text_of(c)) for n, c in enumerate(crops)]

        def read(key, source, allow_download=True):
            seen["single"].append(key)
            return text_of(cv2.imread(source) if isinstance(source, str) else source)
        monkeypatch.setattr(hardsub_ocr, "extract_frames",
                            lambda video_path, out_dir, interval_sec, job_id=None: frames)
        monkeypatch.setattr(hardsub_ocr, "_detect_zones",
                            lambda frames, language="zh": ([], [hardsub_ocr.Area(0.75, 1.0)], []))
        monkeypatch.setattr(ocr_worker, "read_ahead_size", lambda: batch)
        monkeypatch.setattr(ocr_worker, "read_many", read_many)
        monkeypatch.setattr(ocr_worker, "read", read)
        monkeypatch.setattr(ocr_worker, "start_gpu_load", lambda key="medium", wait=0.0: True)
        cues = hardsub_ocr.extract_hardsub_subtitles(
            "v.mp4", ocr_backend="rapidocr", tmp_dir=str(tmp_path), min_consecutive_samples=1,
            cancel_check=cancel_check)
        return cues, seen

    def test_reads_each_changed_band_once_in_batches_with_the_same_cues(self, monkeypatch, tmp_path):
        serial, one = self._run(monkeypatch, tmp_path, batch=0)
        assert not one["batches"] and len(one["single"]) == 6
        cues, seen = self._run(monkeypatch, tmp_path, batch=4)
        assert cues == serial and len(cues) == 5
        assert [len(b) for b in seen["batches"]] == [4, 2] and not seen["single"]

    def test_a_crop_the_gpu_did_not_read_goes_the_frame_by_frame_way(self, monkeypatch, tmp_path):
        from image_ocr import ocr_worker
        serial, _ = self._run(monkeypatch, tmp_path, batch=0)
        asked = []
        monkeypatch.setattr(hardsub_ocr, "_medium_reader_ready", lambda lang: asked.append(1) or len(asked) != 2)
        cues, seen = self._run(monkeypatch, tmp_path, batch=4, unread={0: None})
        assert cues == serial and seen["single"] == ["small", "medium"], "readiness is asked again for each"
        monkeypatch.setattr(hardsub_ocr, "_medium_reader_ready", lambda lang: True)
        cues, seen = self._run(monkeypatch, tmp_path, batch=4, unread={0: ocr_worker.FAULTED})
        assert cues == serial and seen["single"] == ["medium"] * 2, "a failed read keeps the larger pair"

    def test_cancel_stops_the_look_ahead_before_it_reads(self, monkeypatch, tmp_path):
        import background_jobs
        calls = []

        def cancel():
            calls.append(1)
            if len(calls) > 3:
                raise background_jobs.JobCancelled("j")
        with pytest.raises(background_jobs.JobCancelled):
            self._run(monkeypatch, tmp_path, batch=4, cancel_check=cancel)
        assert len(calls) == 4
