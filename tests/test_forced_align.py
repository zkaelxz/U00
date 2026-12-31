"""
tests/test_forced_align.py -- forced_align.py's pure logic (bucketing,
chunk-to-line reconstruction, model-loading fallback/error classification),
exercised against fake qwen3_native/torch modules and a monkeypatched audio
slicer, since the real model needs a GPU/network this sandbox doesn't have.
"""
import whisper_models
import os
import sys
import types
import importlib

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import Line


class FakeUnit:
    def __init__(self, text, start_time, end_time):
        self.text = text
        self.start_time = start_time
        self.end_time = end_time


class TestLanguageSupport:
    def test_language_names_are_capitalized_full_words(self):
        # Qwen3-ForcedAligner's API takes "Chinese"/"Japanese"/"Korean",
        # not the zh/ja/ko codes used everywhere else in this project.
        import forced_align as fa
        assert fa.LANGUAGE_NAMES == {"zh": "Chinese", "ja": "Japanese", "ko": "Korean"}


class TestAlignerLanguages:
    def test_aligner_adds_english_without_widening_language_names(self):
        import forced_align as fa
        assert fa.ALIGNER_LANGUAGE_NAMES == {**fa.LANGUAGE_NAMES, "en": "English"}
        assert "en" not in fa.LANGUAGE_NAMES


class TestAlignChunkEnglish:
    def _stub(self, monkeypatch, fa):
        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close(),
        )

    def test_word_boundaries_kept_and_units_map_to_lines(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub(monkeypatch, fa)
        lines = [Line(idx=0, start=10.0, end=12.0, zh="Hello  world"),
                 Line(idx=1, start=12.0, end=14.0, zh="good bye")]
        seen = {}

        class FakeModel:
            def align(self, audio, text, language):
                seen.update(text=text, language=language)
                return [[FakeUnit(w, i * 0.5, i * 0.5 + 0.5)
                         for i, w in enumerate(text.split())]]

        result = fa._align_chunk(FakeModel(), "/a.wav", lines, "English", str(tmp_path))
        assert seen == {"text": "Hello world good bye", "language": "English"}
        assert (min(result[0]), max(result[0])) == (10.0, 11.0)
        assert (min(result[1]), max(result[1])) == (11.0, 12.0)

    def test_punctuation_the_aligner_drops_does_not_shift_later_words(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub(monkeypatch, fa)
        lines = [Line(idx=0, start=0.0, end=2.0, zh="Well, hello!"),
                 Line(idx=1, start=2.0, end=4.0, zh="It's me.")]

        class FakeModel:
            def align(self, audio, text, language):
                words = ["Well", "hello", "It's", "me"]
                return [[FakeUnit(w, i, i + 1.0) for i, w in enumerate(words)]]

        result = fa._align_chunk(FakeModel(), "/a.wav", lines, "English", str(tmp_path))
        assert (min(result[0]), max(result[0])) == (0.0, 2.0)
        assert (min(result[1]), max(result[1])) == (2.0, 4.0)

    def test_blank_lines_are_not_joined_with_extra_spaces(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub(monkeypatch, fa)
        lines = [Line(idx=0, start=0.0, end=1.0, zh="one"),
                 Line(idx=1, start=1.0, end=2.0, zh="  "),
                 Line(idx=2, start=2.0, end=3.0, zh="two")]

        class FakeModel:
            def align(self, audio, text, language):
                assert text == "one two"
                return [[FakeUnit("one", 0, 1), FakeUnit("two", 2, 3)]]

        result = fa._align_chunk(FakeModel(), "/a.wav", lines, "English", str(tmp_path))
        assert set(result) == {0, 2}

    def test_cjk_text_is_still_sent_without_spaces(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub(monkeypatch, fa)
        lines = [Line(idx=0, start=0.0, end=1.0, zh="你 好"), Line(idx=1, start=1.0, end=2.0, zh="再见")]

        class FakeModel:
            def align(self, audio, text, language):
                assert text == "你好再见"
                return [[FakeUnit(c, i, i + 1.0) for i, c in enumerate(text)]]

        assert set(fa._align_chunk(FakeModel(), "/a.wav", lines, "Japanese", str(tmp_path))) == {0, 1}


class TestAlignWithQwen3English:
    def test_english_and_chinese_lines_each_align_in_their_own_language(self, monkeypatch):
        import forced_align as fa
        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close(),
        )
        calls = []

        class FakeModel:
            def align(self, audio, text, language):
                calls.append((text, language))
                units = text.split() if language == "English" else list(text)
                return [[FakeUnit(u, i, i + 1.0) for i, u in enumerate(units)]]

        monkeypatch.setattr(fa, "load_qwen3_aligner", lambda use_gpu=False: FakeModel())
        en = fa.align_with_qwen3("/a.wav", ["good morning"],
                                 [{"start": 0.0, "end": 2.0, "text": "good morning"}], "en")
        zh = fa.align_with_qwen3("/a.wav", ["你好"],
                                 [{"start": 0.0, "end": 2.0, "text": "你好"}], "zh")
        assert calls == [("good morning", "English"), ("你好", "Chinese")]
        assert (en[0].start, en[0].end) == (0.0, 2.0)
        assert (zh[0].start, zh[0].end) == (0.0, 2.0)


class TestBucketIntoChunks:
    def test_short_lines_form_a_single_chunk(self):
        import forced_align as fa
        lines = [Line(idx=i, start=i * 2.0, end=i * 2.0 + 1.5, zh="x") for i in range(5)]
        chunks = fa._bucket_into_chunks(lines, max_chunk_seconds=280.0)
        assert len(chunks) == 1
        assert chunks[0] == lines

    def test_splits_when_span_exceeds_max_chunk_seconds(self):
        import forced_align as fa
        # Three lines, 200s apart each -- first pair already exceeds a
        # 280s cap once the third is considered.
        lines = [
            Line(idx=0, start=0.0, end=10.0, zh="a"),
            Line(idx=1, start=200.0, end=210.0, zh="b"),
            Line(idx=2, start=400.0, end=410.0, zh="c"),
        ]
        chunks = fa._bucket_into_chunks(lines, max_chunk_seconds=280.0)
        assert len(chunks) == 2
        assert [ln.idx for ln in chunks[0]] == [0, 1]
        assert [ln.idx for ln in chunks[1]] == [2]

    def test_every_line_ends_up_in_exactly_one_chunk(self):
        import forced_align as fa
        lines = [Line(idx=i, start=i * 50.0, end=i * 50.0 + 5.0, zh="x") for i in range(10)]
        chunks = fa._bucket_into_chunks(lines, max_chunk_seconds=280.0)
        seen = [ln.idx for chunk in chunks for ln in chunk]
        assert seen == list(range(10))

    def test_single_oversized_line_raises_with_its_index(self):
        import forced_align as fa
        lines = [Line(idx=0, start=0.0, end=10.0, zh="a"),
                 Line(idx=1, start=20.0, end=350.0, zh="b")]
        with pytest.raises(ValueError, match=r"Line 1 spans.*line_alignment\.diagnose_line_coverage\(\)"):
            fa._bucket_into_chunks(lines)

    def test_empty_input(self):
        import forced_align as fa
        assert fa._bucket_into_chunks([]) == []


class TestAlignChunk:
    def _stub_audio_slicing(self, monkeypatch, fa):
        # _align_chunk calls _extract_audio_slice (real ffmpeg) whenever
        # there's non-empty text to align -- these tests care about the
        # unit-to-line reconstruction logic, not real ffmpeg, so this just
        # needs to not touch a real audio file.
        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close(),
        )

    def test_char_level_units_map_one_to_one(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub_audio_slicing(monkeypatch, fa)
        lines = [Line(idx=0, start=10.0, end=12.0, zh="AB"),
                 Line(idx=1, start=12.0, end=14.0, zh="CD")]

        class FakeModel:
            def align(self, audio, text, language):
                assert text == "ABCD"
                return [[FakeUnit(c, i * 0.5, i * 0.5 + 0.5) for i, c in enumerate(text)]]

        result = fa._align_chunk(FakeModel(), "/fake/audio.wav", lines, "Chinese", str(tmp_path))
        # Line 0 = chars A,B -> units at [0,0.5) and [0.5,1.0), offset by chunk_start=10.0
        assert result[0] == [10.0, 10.5, 10.5, 11.0]
        # Line 1 = chars C,D -> units at [1.0,1.5) and [1.5,2.0)
        assert result[1] == [11.0, 11.5, 11.5, 12.0]

    def test_word_level_units_spanning_multiple_chars(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub_audio_slicing(monkeypatch, fa)
        lines = [Line(idx=0, start=0.0, end=5.0, zh="hello")]

        class FakeModel:
            def align(self, audio, text, language):
                return [[FakeUnit("hello", 1.0, 2.0)]]

        result = fa._align_chunk(FakeModel(), "/fake/audio.wav", lines, "English", str(tmp_path))
        # A multi-char unit contributes its [start,end] once per character
        # position it spans (harmless duplication -- only min/max ever get
        # used downstream), so check the resulting bounds, not exact list contents.
        assert min(result[0]) == 1.0
        assert max(result[0]) == 2.0

    def test_empty_line_text_skips_the_model_call(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub_audio_slicing(monkeypatch, fa)
        lines = [Line(idx=0, start=0.0, end=1.0, zh="   ")]

        class ExplodingModel:
            def align(self, *a, **k):
                raise AssertionError("should not be called for empty text")

        result = fa._align_chunk(ExplodingModel(), "/fake/audio.wav", lines, "Chinese", str(tmp_path))
        assert result == {}

    def test_extra_or_missing_units_do_not_crash(self, monkeypatch, tmp_path):
        import forced_align as fa
        self._stub_audio_slicing(monkeypatch, fa)
        lines = [Line(idx=0, start=0.0, end=1.0, zh="AB")]

        class ShortModel:
            def align(self, audio, text, language):
                return [[FakeUnit("ABCDEF", 0.0, 1.0)]]  # longer than input text

        result = fa._align_chunk(ShortModel(), "/fake/audio.wav", lines, "Chinese", str(tmp_path))
        assert min(result[0]) == 0.0
        assert max(result[0]) == 1.0


class TestRepairZeroDurationSpans:
    def _chunk(self, monkeypatch, tmp_path, units, text):
        import forced_align as fa
        monkeypatch.setattr(fa, "_extract_audio_slice",
                            lambda a, s, e, out: open(out, "wb").close())

        class Model:
            def align(self, audio, text, language):
                return [[FakeUnit(c, s, e) for c, (s, e) in zip(text, units)]]
        lines = [Line(idx=0, start=10.0, end=14.0, zh=text)]
        return fa._align_chunk(Model(), "/a.wav", lines, "Chinese", str(tmp_path))[0]

    def _spans(self, times):
        return list(zip(times[0::2], times[1::2]))

    def _assert_good(self, spans):
        assert all(e > s for s, e in spans)
        assert all(b[0] >= a[1] - 1e-9 for a, b in zip(spans, spans[1:]))
        assert spans[0][0] >= 10.0 and spans[-1][1] <= 14.0

    def test_zero_span_at_start(self, monkeypatch, tmp_path):
        spans = self._spans(self._chunk(monkeypatch, tmp_path, [(0, 0), (1, 2), (2, 4)], "ABC"))
        self._assert_good(spans)
        assert spans[0] == (10.0, 11.0)

    def test_zero_span_in_middle(self, monkeypatch, tmp_path):
        spans = self._spans(self._chunk(monkeypatch, tmp_path, [(0, 1), (2, 2), (3, 4)], "ABC"))
        self._assert_good(spans)
        assert spans[1] == (11.0, 13.0)

    def test_zero_span_at_end(self, monkeypatch, tmp_path):
        spans = self._spans(self._chunk(monkeypatch, tmp_path, [(0, 1), (1, 3), (4, 4)], "ABC"))
        self._assert_good(spans)
        assert spans[2] == (13.0, 14.0)

    def test_all_zero_run_is_spread_over_the_chunk(self, monkeypatch, tmp_path):
        spans = self._spans(self._chunk(monkeypatch, tmp_path, [(0, 0)] * 4, "ABCD"))
        self._assert_good(spans)
        assert spans == [(10.0, 11.0), (11.0, 12.0), (12.0, 13.0), (13.0, 14.0)]

    def test_out_of_order_and_out_of_bounds_are_made_monotonic(self):
        import forced_align as fa
        out = fa._repair_unit_spans([(0, 2), (1, 1.5), (3, 9)], 0.0, 4.0)
        assert out[0] == (0, 2)
        assert all(b[0] >= a[1] for a, b in zip(out, out[1:]))
        assert all(0.0 <= s <= e <= 4.0 for s, e in out)

    def test_no_room_leaves_zero_so_fallback_still_triggers(self):
        import forced_align as fa
        assert fa._repair_unit_spans([(0, 0)], 0.0, 0.0) == [(0, 0)]


class TestRepairFlagsLines:
    def test_repaired_lines_are_flagged_timing_uncertain_and_keep_repaired_times(
            self, monkeypatch):
        import forced_align as fa
        user_lines = ["你好", "再见", "好的"]
        segs = [{"start": 0.0, "end": 6.0, "text": "你好再见好的"}]
        monkeypatch.setattr(fa, "_extract_audio_slice",
                            lambda a, s, e, out: open(out, "wb").close())

        class Model:
            def align(self, audio, text, language):
                # 再 comes back zero-length between real neighbours
                spans = [(0, 1), (1, 2), (3, 3), (3, 4), (4, 5), (5, 6)]
                return [[FakeUnit(c, s, e) for c, (s, e) in zip(text, spans)]]
        monkeypatch.setattr(fa, "load_qwen3_aligner", lambda use_gpu=False: Model())

        result = fa.align_with_qwen3("/f.wav", user_lines, segs, language="zh")
        assert [ln.flag for ln in result] == [None, "timing_uncertain", None]
        assert result[1].flag_note == fa.TIMING_REPAIRED_NOTE
        # 再 is spread over the 2..3 gap before 见 (3..4); nothing falls back to coarse timing
        assert (result[1].start, result[1].end) == (2.0, 4.0)
        assert (result[0].start, result[0].end) == (0.0, 2.0)
        assert (result[2].start, result[2].end) == (4.0, 6.0)


class TestAllZeroAlignerResult:
    def test_a_line_the_aligner_gave_only_zero_length_units_falls_back_to_coarse_timing(
            self, monkeypatch):
        import forced_align as fa
        segs = [{"start": 0.0, "end": 6.0, "text": "你好再见"}]
        monkeypatch.setattr(fa, "_extract_audio_slice",
                            lambda a, s, e, out: open(out, "wb").close())

        class Model:
            def align(self, audio, text, language):
                return [[FakeUnit(c, 1.0, 1.0) for c in text]]
        monkeypatch.setattr(fa, "load_qwen3_aligner", lambda use_gpu=False: Model())

        result = fa.align_with_qwen3("/f.wav", ["你好", "再见"], segs, language="zh")
        assert [ln.flag_note for ln in result] == [fa.TIMING_FALLBACK_NOTE] * 2

    def test_refine_segment_timing_labels_it_a_fallback_too(self, monkeypatch):
        import forced_align as fa
        monkeypatch.setattr(fa, "_extract_audio_slice",
                            lambda a, s, e, out: open(out, "wb").close())

        class Model:
            def align(self, audio, text, language):
                return [[FakeUnit(c, 0.0, 0.0) for c in text]]
        monkeypatch.setattr(fa, "load_qwen3_aligner", lambda use_gpu=False: Model())

        out = fa.refine_segment_timing(
            "/f.wav", [[{"start": 0.0, "end": 3.0, "text": "你好"}]], "zh")
        assert out[0]["flag_note"] == fa.TIMING_FALLBACK_NOTE
        assert (out[0]["start"], out[0]["end"]) == (0.0, 3.0)


class TestZeroUnitBetweenTouchingNeighbours:
    def _run(self, monkeypatch, fn):
        import forced_align as fa
        monkeypatch.setattr(fa, "_extract_audio_slice",
                            lambda a, s, e, out: open(out, "wb").close())

        class Model:
            def align(self, audio, text, language):
                # 再 is zero-length and both neighbours touch it: no gap to spread it over
                spans = [(0, 2), (2, 2), (2, 4)]
                return [[FakeUnit(c, s, e) for c, (s, e) in zip(text, spans)]]
        monkeypatch.setattr(fa, "load_qwen3_aligner", lambda use_gpu=False: Model())
        return fn(fa)

    def test_line_keeps_aligner_times_instead_of_falling_back(self, monkeypatch):
        segs = [{"start": 0.0, "end": 8.0, "text": "你再好"}]
        result = self._run(monkeypatch, lambda fa: fa.align_with_qwen3(
            "/f.wav", ["你再", "好"], segs, language="zh"))
        assert (result[0].start, result[0].end) == (0.0, 2.0)
        assert (result[1].start, result[1].end) == (2.0, 4.0)
        import forced_align as fa
        assert [ln.flag_note for ln in result] != [fa.TIMING_FALLBACK_NOTE] * 2
        assert result[0].flag_note != fa.TIMING_FALLBACK_NOTE

    def test_refine_segment_timing_keeps_aligner_times(self, monkeypatch):
        import forced_align as fa
        out = self._run(monkeypatch, lambda fa: fa.refine_segment_timing(
            "/f.wav", [[{"start": 0.0, "end": 8.0, "text": "你再"},
                        {"start": 4.0, "end": 8.0, "text": "好"}]], "zh"))
        assert (out[0]["start"], out[0]["end"]) == (0.0, 2.0)
        assert out[0].get("flag_note") != fa.TIMING_FALLBACK_NOTE


class TestAlignWithQwen3:
    def _fake_model_returning(self, per_chunk_text_to_units):
        class FakeModel:
            def align(self, audio, text, language):
                return [per_chunk_text_to_units[text]]
        return FakeModel()

    def test_the_functions_the_errors_name_exist(self):
        import line_alignment
        import whisper_transcribe
        assert hasattr(line_alignment, "diagnose_line_coverage")
        assert hasattr(line_alignment, "align_transcript_to_timing")
        assert hasattr(whisper_transcribe, "transcribe_for_timing")

    def test_rejects_unsupported_language(self):
        import forced_align as fa
        with pytest.raises(ValueError, match=r"doesn't cover language.*line_alignment\.align_transcript_to_timing\(\)"):
            fa.align_with_qwen3("/fake.wav", ["hi"], [{"start": 0, "end": 1, "text": "hi"}],
                                 language="fr")
        with pytest.raises(ValueError, match="doesn't cover language"):
            fa.refine_segment_timing("/fake.wav", [[{"start": 0, "end": 1, "text": "hi"}]], "fr")

    def test_rejects_missing_whisper_segments(self):
        import forced_align as fa
        with pytest.raises(ValueError, match=r"needs whisper_segments.*whisper_transcribe\.transcribe_for_timing\(\)"):
            fa.align_with_qwen3("/fake.wav", ["你好"], [], language="zh")

    def test_end_to_end_with_fake_model(self, monkeypatch, tmp_path):
        import forced_align as fa

        user_lines = ["你好", "再见"]
        whisper_segments = [{"start": 0.0, "end": 4.0, "text": "你好再见"}]

        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close(),
        )
        monkeypatch.setattr(
            fa, "load_qwen3_aligner",
            lambda use_gpu=False: self._fake_model_returning({
                "你好再见": [FakeUnit(c, i * 1.0, i * 1.0 + 1.0)
                             for i, c in enumerate("你好再见")],
            }),
        )

        result = fa.align_with_qwen3("/fake.wav", user_lines, whisper_segments, language="zh")

        assert [ln.zh for ln in result] == user_lines
        assert result[0].start == 0.0
        assert result[0].end == 2.0
        assert result[1].start == 2.0
        assert result[1].end == 4.0

    def _three_chunk_run(self, monkeypatch, **kw):
        import forced_align as fa
        segs = [{"start": 50.0 * i, "end": 50.0 * i + 50.0, "text": t}
                for i, t in enumerate(["一", "二", "三"])]
        monkeypatch.setattr(fa, "_extract_audio_slice",
                            lambda audio_path, start, end, out_path: open(out_path, "wb").close())
        calls = {"load": 0, "align": 0}

        class FakeModel:
            def align(self, audio, text, language):
                calls["align"] += 1
                return [[FakeUnit(text, 0.0, 1.0)]]

        def load(use_gpu=False, **_):
            calls["load"] += 1
            return FakeModel()
        monkeypatch.setattr(fa, "load_qwen3_aligner", load)
        return calls, lambda: fa.align_with_qwen3("/fake.wav", ["一", "二", "三"], segs,
                                                   language="zh", **kw)

    def test_cancel_before_model_load_never_loads_it(self, monkeypatch):
        def stop():
            raise RuntimeError("cancelled")
        calls, run = self._three_chunk_run(monkeypatch, cancel_check=stop)
        with pytest.raises(RuntimeError, match="cancelled"):
            run()
        assert calls == {"load": 0, "align": 0}

    def test_cancel_mid_run_stops_before_the_next_chunk(self, monkeypatch):
        state = {}

        def stop_after_first_chunk():
            if state["calls"]["align"] >= 1:
                raise RuntimeError("cancelled")
        state["calls"], run = self._three_chunk_run(
            monkeypatch, cancel_check=stop_after_first_chunk)
        with pytest.raises(RuntimeError, match="cancelled"):
            run()
        assert state["calls"] == {"load": 1, "align": 1}


class TestLoadQwen3Aligner:
    def _install_fake_qwen_asr(self, from_pretrained):
        """from_pretrained keeps the (model_id, dtype, device_map) shape the
        tests below were written with; the native loader is called with
        (model_id, device, dtype)."""
        fake_torch = types.ModuleType("torch")
        fake_torch.bfloat16 = "bfloat16"
        fake_torch.float16 = "float16"
        fake_torch.cuda = types.SimpleNamespace(is_bf16_supported=lambda including_emulation=True: True)
        sys.modules["torch"] = fake_torch

        import qwen3_native
        # A test that installs twice must still restore the real loader, not the first fake.
        if not hasattr(self, "_native_saved"):
            self._native_saved = (qwen3_native.NativeQwen3Aligner.__dict__["from_pretrained"],
                                  qwen3_native.installed_transformers_version)
        qwen3_native.NativeQwen3Aligner.from_pretrained = staticmethod(
            lambda model_id, device, dtype: from_pretrained(model_id, dtype, device))
        qwen3_native.installed_transformers_version = lambda: "5.19.0"

    def teardown_method(self):
        sys.modules.pop("torch", None)
        saved = getattr(self, "_native_saved", None)
        if saved:
            import qwen3_native
            qwen3_native.NativeQwen3Aligner.from_pretrained = saved[0]
            qwen3_native.installed_transformers_version = saved[1]
        import forced_align
        forced_align._aligner_model_cache.clear()
        # Each reload builds a new LANGUAGE_NAMES dict, but asr_backend keeps the one it imported
        # and a later test asserts the two are the same object.
        backend = sys.modules.get("asr_backend")
        if backend is not None:
            forced_align.LANGUAGE_NAMES = backend.LANGUAGE_NAMES

    def test_loads_and_caches_on_cpu(self):
        calls = []

        def from_pretrained(model_id, dtype, device_map):
            calls.append(device_map)
            return object()

        self._install_fake_qwen_asr(from_pretrained)
        import forced_align
        importlib.reload(forced_align)
        forced_align._aligner_model_cache.clear()

        m1 = forced_align.load_qwen3_aligner(use_gpu=False)
        m2 = forced_align.load_qwen3_aligner(use_gpu=False)
        assert m1 is m2
        assert calls == ["cpu"]  # second call served from cache, no reload

    def test_gpu_error_falls_back_to_cpu(self):
        calls = []

        def from_pretrained(model_id, dtype, device_map):
            calls.append(device_map)
            if device_map == "cuda:0":
                raise RuntimeError("CUDA out of memory")
            return object()

        self._install_fake_qwen_asr(from_pretrained)
        import forced_align
        importlib.reload(forced_align)
        forced_align._aligner_model_cache.clear()

        model = forced_align.load_qwen3_aligner(use_gpu=True)
        assert model is not None
        assert calls == ["cuda:0", "cpu"]

    def _load(self, from_pretrained, use_gpu):
        self._install_fake_qwen_asr(from_pretrained)
        import forced_align
        importlib.reload(forced_align)
        forced_align._aligner_model_cache.clear()
        seen = {"device": [], "fallback": []}
        forced_align.load_qwen3_aligner(use_gpu=use_gpu, on_device=seen["device"].append,
                                        on_gpu_fallback=seen["fallback"].append)
        return seen

    def test_gpu_error_reports_cpu_and_the_reason(self):
        def from_pretrained(model_id, dtype, device_map):
            if device_map == "cuda:0":
                raise RuntimeError("CUDA error: no kernel image is available")
            return object()
        seen = self._load(from_pretrained, use_gpu=True)
        assert seen["device"] == ["CPU"]
        assert "no kernel image" in whisper_models.short_reason(seen["fallback"][0])

    def test_device_is_reported_without_a_fallback_otherwise(self):
        ok = lambda model_id, dtype, device_map: object()
        assert self._load(ok, use_gpu=True) == {"device": ["GPU"], "fallback": []}
        assert self._load(ok, use_gpu=False) == {"device": ["CPU"], "fallback": []}

    def test_network_error_raises_model_download_error(self):
        def from_pretrained(model_id, dtype, device_map):
            raise OSError("Connection timed out while downloading from huggingface.co")

        self._install_fake_qwen_asr(from_pretrained)
        import forced_align
        importlib.reload(forced_align)
        forced_align._aligner_model_cache.clear()

        from whisper_models import ModelDownloadError
        with pytest.raises(ModelDownloadError):
            forced_align.load_qwen3_aligner(use_gpu=False)

    def test_unrelated_error_propagates(self):
        def from_pretrained(model_id, dtype, device_map):
            raise ValueError("some genuinely unrelated bug")

        self._install_fake_qwen_asr(from_pretrained)
        import forced_align
        importlib.reload(forced_align)
        forced_align._aligner_model_cache.clear()

        with pytest.raises(ValueError, match="genuinely unrelated"):
            forced_align.load_qwen3_aligner(use_gpu=False)



class TestAlignChunkKorean:
    """Korean words keep their spaces: the aligner's own tokeniser splits on them."""

    def _run(self, monkeypatch, tmp_path, split):
        import forced_align as fa
        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close())
        lines = [Line(idx=0, start=0.0, end=2.0, zh="한 1년 반?"),
                 Line(idx=1, start=2.0, end=4.0, zh="아니다 아니다!")]
        seen = {}

        class FakeModel:
            def align(self, audio, text, language):
                seen["text"] = text
                return [[FakeUnit(w, i * 0.5, i * 0.5 + 0.5)
                         for i, w in enumerate(split(text))]]

        return fa._align_chunk(FakeModel(), "/a.wav", lines, "Korean", str(tmp_path)), seen

    def test_spaces_are_sent_and_words_map_to_their_lines(self, monkeypatch, tmp_path):
        # Punctuation is dropped from the units, as the real tokeniser does.
        result, seen = self._run(monkeypatch, tmp_path,
                                 lambda t: [w.strip("?!") for w in t.split()])
        assert seen["text"] == "한 1년 반? 아니다 아니다!"
        assert (min(result[0]), max(result[0])) == (0.0, 1.5)
        assert (min(result[1]), max(result[1])) == (1.5, 2.5)

    def test_the_real_tokeniser_gives_one_word_per_space_run(self, monkeypatch, tmp_path):
        pytest.importorskip("soynlp")
        from soynlp.tokenizer import LTokenizer
        tokenizer = LTokenizer()
        # Why the spaces matter: without them the tokeniser returns one token for everything.
        assert len(tokenizer.tokenize("한1년반아니다아니다")) == 1
        result, seen = self._run(monkeypatch, tmp_path, tokenizer.tokenize)
        assert len(tokenizer.tokenize(seen["text"])) == 5
        assert (min(result[0]), max(result[0])) == (0.0, 1.5)
        assert (min(result[1]), max(result[1])) == (1.5, 2.5)


class TestAlignChunkPunctuation:
    """The aligner returns no units for punctuation; units must still land on
    the line that holds their character."""

    def _run(self, monkeypatch, tmp_path, texts):
        import forced_align as fa
        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close())
        lines = [Line(idx=i, start=i * 2.0, end=i * 2.0 + 2.0, zh=t) for i, t in enumerate(texts)]

        class PunctuationDroppingModel:
            def align(self, audio, text, language):
                kept = [c for c in text if c.isalnum()]
                return [[FakeUnit(c, i * 0.5, i * 0.5 + 0.5) for i, c in enumerate(kept)]]

        return fa._align_chunk(PunctuationDroppingModel(), "/fake/audio.wav", lines,
                               "Chinese", str(tmp_path))

    def test_chinese_punctuation_does_not_shift_later_lines(self, monkeypatch, tmp_path):
        result = self._run(monkeypatch, tmp_path, ["你好，世界。", "再见！", "好的，谢谢你。"])
        # Characters 0-3 are line 0, 4-5 line 1, 6-10 line 2; one unit is 0.5 s.
        assert (min(result[0]), max(result[0])) == (0.0, 2.0)
        assert (min(result[1]), max(result[1])) == (2.0, 3.0)
        assert (min(result[2]), max(result[2])) == (3.0, 5.5)

    def test_every_line_gets_timing_when_the_text_is_mostly_punctuated(self, monkeypatch, tmp_path):
        texts = ["啊，啊，啊。"] * 10
        result = self._run(monkeypatch, tmp_path, texts)
        assert sorted(result) == list(range(10))
        assert min(result[9]) == 13.5

    def test_a_unit_the_aligner_changed_does_not_jump_over_text(self, monkeypatch, tmp_path):
        import forced_align as fa
        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close())
        lines = [Line(idx=0, start=0.0, end=2.0, zh="AB"), Line(idx=1, start=2.0, end=4.0, zh="CD")]

        class NormalisingModel:
            def align(self, audio, text, language):
                # "A" comes back as "a"; it must not make "C" the next match.
                return [[FakeUnit(c, i * 0.5, i * 0.5 + 0.5) for i, c in enumerate("abCD")]]

        result = fa._align_chunk(NormalisingModel(), "/fake/audio.wav", lines, "Chinese",
                                 str(tmp_path))
        assert (min(result[0]), max(result[0])) == (0.0, 1.0)
        assert (min(result[1]), max(result[1])) == (1.0, 2.0)


class TestQuietLinesStayWhereTheAlignerPutThem:
    """A speech detector misses short quiet lines, so silence under a unit is not proof that
    the aligner put it in noise. On a real 40 s clip a rule that moved units to the next
    detected speech pushed four correctly timed quiet lines 2 to 3 s late."""

    # The detector found speech only at 14.3-15.8, 20.4-20.7, 21.8-22.6, 24.1-24.6, 27.8-30.6 and 35.9-36.4 s.
    # Aligner start of each line before any repair: line 0 is the early one.
    STARTS = [9.2, 17.68, 19.28, 26.24, 27.6]

    def _run(self, monkeypatch, tmp_path, starts):
        import forced_align as fa
        monkeypatch.setattr(
            fa, "_extract_audio_slice",
            lambda audio_path, start, end, out_path: open(out_path, "wb").close())
        lines = [Line(idx=i, start=0.0, end=40.0, zh=chr(0x4e00 + i)) for i in range(len(starts))]

        class FakeModel:
            def align(self, audio, text, language):
                return [[FakeUnit(c, s, s + 0.2) for c, s in zip(text, starts)]]

        return fa._align_chunk(FakeModel(), "/a.wav", lines, "Chinese", str(tmp_path))

    def test_quiet_lines_the_detector_misses_keep_their_times(self, monkeypatch, tmp_path):
        times = self._run(monkeypatch, tmp_path, self.STARTS)
        assert [times[i][0] for i in (1, 2, 3, 4)] == self.STARTS[1:]

    @pytest.mark.xfail(strict=True, reason="a rule for the early first line that quiet lines survive "
                                           "is not found yet; this pins the target (speech from 14.3 s)")
    def test_a_line_started_in_noise_before_the_first_speech_starts_with_it(self, monkeypatch, tmp_path):
        times = self._run(monkeypatch, tmp_path, self.STARTS)
        assert times[0][0] >= 14.0
