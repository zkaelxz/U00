"""fuse_retime: which starts move, the guards, the fallback notes, and where the pipeline runs it."""
import sys
import types

import pytest

import fuse_retime
import model_pins
import whisper_models
from services import transcribe_pipeline


class _Placed:
    def __init__(self, start, end, placed=True):
        self.start, self.end, self.placed = start, end, placed


class _Aligner:
    """Places every token 0.5 s into the window it was handed, so a line's start is window start + 0.5."""

    def __init__(self, offset=0.5, placed=True):
        self.offset, self.placed, self.windows = offset, placed, []

    def align(self, window, rate, tokens):
        self.windows.append((window.numel() / rate, list(tokens)))
        return [_Placed(self.offset, self.offset + 0.3, self.placed) for _ in tokens]


def _seg(start, end, text="你好嗎"):
    return {"start": start, "end": end, "text": text, "words": [{"word": "你", "start": start, "end": start + .2}]}


class TestGuardedStart:
    def test_takes_the_aligners_start_less_the_lead(self):
        assert fuse_retime.guarded_start(10.0, 14.0, 12.0, 9.0) == pytest.approx(11.9)

    def test_moves_earlier_too_in_all_lines_mode(self):
        assert fuse_retime.guarded_start(10.0, 14.0, 9.5, 8.0, fuse_retime.ALL_LINES) == pytest.approx(9.4)

    def test_never_starts_inside_the_line_before(self):
        assert fuse_retime.guarded_start(10.0, 14.0, 9.0, 9.95) == 9.95

    def test_keeps_todays_start_when_the_line_would_shrink_under_the_minimum(self):
        assert fuse_retime.guarded_start(10.0, 10.5, 10.4, 9.0) == 10.0

    def test_keeps_todays_start_when_the_aligner_puts_it_after_the_end(self):
        assert fuse_retime.guarded_start(10.0, 12.0, 13.0, 9.0) == 10.0

    def test_later_only_ignores_an_earlier_start_and_a_small_shift(self):
        assert fuse_retime.guarded_start(10.0, 14.0, 9.0, 8.0, fuse_retime.LATER_ONLY) == 10.0
        assert fuse_retime.guarded_start(10.0, 14.0, 10.2, 8.0, fuse_retime.LATER_ONLY) == 10.0

    def test_later_only_takes_a_start_more_than_the_threshold_later(self):
        assert fuse_retime.guarded_start(10.0, 14.0, 10.8, 8.0, fuse_retime.LATER_ONLY) == pytest.approx(10.7)

    def test_the_module_constant_picks_the_mode(self, monkeypatch):
        monkeypatch.setattr(fuse_retime, "RETIME_MODE", fuse_retime.LATER_ONLY)
        assert fuse_retime.guarded_start(10.0, 14.0, 9.0, 8.0) == 10.0


class TestRetimed:
    def test_only_start_changes_and_the_input_is_left_alone(self):
        segs = [_seg(10.0, 14.0)]
        out, moved = fuse_retime.retimed(segs, [12.0])
        assert moved == 1 and out[0]["start"] == pytest.approx(11.9) and out[0]["end"] == 14.0
        assert segs[0]["start"] == 10.0 and out[0]["words"] == segs[0]["words"]

    def test_a_line_the_aligner_did_not_place_keeps_its_start(self):
        out, moved = fuse_retime.retimed([_seg(10.0, 14.0)], [None])
        assert moved == 0 and out[0]["start"] == 10.0

    def test_the_line_before_bounds_the_next_start_by_its_end(self):
        out, _ = fuse_retime.retimed([_seg(1.0, 5.0), _seg(5.0, 9.0)], [1.0, 4.0])
        assert out[1]["start"] == 5.0


class TestAlignedStarts:
    @pytest.fixture(autouse=True)
    def _torch(self):
        pytest.importorskip("torch")

    def test_each_line_is_aligned_on_its_own_window_with_a_pad(self):
        import numpy as np
        audio = np.zeros(60 * fuse_retime.SAMPLE_RATE, dtype="float32")
        aligner = _Aligner()
        starts = fuse_retime.aligned_starts([_seg(10.0, 14.0, "你 好")], audio, aligner)
        assert starts == [pytest.approx(9.5)]
        assert aligner.windows == [(pytest.approx(6.0), ["你", "好"])]

    def test_no_text_an_overlong_span_or_nothing_placed_gives_none(self):
        import numpy as np
        audio = np.zeros(120 * fuse_retime.SAMPLE_RATE, dtype="float32")
        segs = [_seg(1.0, 3.0, "  "), _seg(10.0, 50.0), _seg(60.0, 62.0)]
        assert fuse_retime.aligned_starts(segs, audio, _Aligner(placed=False)) == [None, None, None]

    def test_progress_and_cancel_are_honoured(self):
        import numpy as np
        audio = np.zeros(30 * fuse_retime.SAMPLE_RATE, dtype="float32")
        seen = []
        fuse_retime.aligned_starts([_seg(2.0, 4.0)], audio, _Aligner(), progress_cb=seen.append)
        assert seen == [1.0]

        def stop():
            raise RuntimeError("cancelled")
        with pytest.raises(RuntimeError):
            fuse_retime.aligned_starts([_seg(2.0, 4.0)], audio, _Aligner(), cancel_check=stop)


class _Ticker:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1


class TestRun:
    @pytest.fixture(autouse=True)
    def _audio(self, monkeypatch):
        np = pytest.importorskip("numpy")
        pytest.importorskip("torch")
        stub = types.ModuleType("faster_whisper")
        stub.decode_audio = lambda path, sampling_rate: np.zeros(60 * sampling_rate, dtype="float32")
        monkeypatch.setitem(sys.modules, "faster_whisper", stub)
        monkeypatch.setattr(fuse_retime, "weights_cached", lambda: True)
        monkeypatch.setattr(fuse_retime, "missing_packages", lambda: [])
        self.stages, self.progress = [], []

    def _run(self, segs, **kw):
        def stage(text):
            self.stages.append(text)
            return _Ticker()
        return fuse_retime.run(segs, "a.wav", use_gpu=False, cancel_check=None, stage=stage,
                               progress=lambda f, t: self.progress.append((f, t)), **kw)

    def test_a_successful_run_returns_retimed_segments_and_no_note(self, monkeypatch):
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: _Aligner())
        out, note, stats = self._run([_seg(10.0, 14.0)])
        assert note is None and stats["moved"] == 1 and out[0]["start"] == pytest.approx(9.4)
        assert self.stages[0] == "Loading the FuseAlign timing model"
        assert self.progress[-1][1].startswith("Re-timing line starts with FuseAlign... 100%")

    def test_the_timing_model_is_handed_back_when_the_step_ends(self, monkeypatch):
        released = []
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: _Aligner())
        self._run([_seg(10.0, 14.0)], release=lambda: released.append(1))
        assert len(released) == 2

    def test_a_first_run_says_it_is_downloading_and_how_big(self, monkeypatch):
        monkeypatch.setattr(fuse_retime, "weights_cached", lambda: False)
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: _Aligner())
        self._run([_seg(10.0, 14.0)])
        assert "1.3 GB" in self.stages[0] and "first use" in self.stages[0]

    def test_a_run_started_away_skips_a_missing_model_and_says_where_to_get_it(self, monkeypatch):
        from lib import model_offline
        monkeypatch.setattr(fuse_retime, "weights_cached", lambda: False)
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: pytest.fail("an away run may not download"))
        segs = [_seg(10.0, 14.0)]
        token = model_offline.set_offline(True)
        try:
            out, note, stats = self._run(segs)
        finally:
            model_offline.reset(token)
        assert out is segs and stats is None and self.stages == []
        assert "not downloaded" in note and "Diagnostics > Models" in note

    def test_a_run_started_away_still_uses_a_model_that_is_on_disk(self, monkeypatch):
        from lib import model_offline
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: _Aligner())
        token = model_offline.set_offline(True)
        try:
            _, note, stats = self._run([_seg(10.0, 14.0)])
        finally:
            model_offline.reset(token)
        assert note is None and stats["moved"] == 1

    def test_a_download_failure_keeps_the_lines_and_says_why(self, monkeypatch):
        def fail(*a, **k):
            raise whisper_models.ModelDownloadError("Couldn't download the FuseAlign timing model.")
        monkeypatch.setattr(fuse_retime, "load_aligner", fail)
        segs = [_seg(10.0, 14.0)]
        out, note, stats = self._run(segs)
        assert out is segs and stats is None
        assert note == "Line starts were not re-timed with FuseAlign (Couldn't download the FuseAlign timing model.)"

    def test_missing_packages_keep_the_lines_before_any_download(self, monkeypatch):
        monkeypatch.setattr(fuse_retime, "missing_packages", lambda: ["transformers", "safetensors"])
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: pytest.fail("nothing may be downloaded"))
        released = []
        segs = [_seg(10.0, 14.0)]
        out, note, stats = self._run(segs, release=lambda: released.append(1))
        assert out is segs and stats is None and self.stages == [] and released == []
        assert "needs transformers, safetensors" in note and "Transcribe speech (Whisper)" in note

    def test_any_other_error_keeps_the_lines_and_names_the_kind(self, monkeypatch):
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad tensor")))
        out, note, _ = self._run([_seg(10.0, 14.0)])
        assert "ValueError: bad tensor" in note

    def test_a_cancel_is_not_swallowed_and_hands_the_gpu_back(self, monkeypatch):
        import background_jobs
        released = []
        monkeypatch.setattr(fuse_retime, "load_aligner", lambda *a, **k: (_ for _ in ()).throw(background_jobs.JobCancelled()))
        with pytest.raises(background_jobs.JobCancelled):
            self._run([_seg(10.0, 14.0)], release=lambda: released.append(1))
        assert len(released) == 2


def test_missing_packages_names_each_module_the_pc_lacks(monkeypatch):
    import importlib.util
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name != "torch" else object())
    assert fuse_retime.missing_packages() == ["transformers", "safetensors"]


def test_the_whisper_task_installs_what_fuse_align_needs():
    import diagnostics
    task = next(t for t in diagnostics.INSTALL_TASKS if t["id"] == "transcribe")
    assert {"torch", "transformers", "safetensors"} <= set(task["packages"]) & set(task["recommended"])


def test_the_weights_are_pinned_and_the_size_is_stated():
    assert model_pins.revision(fuse_retime.REPO)
    assert fuse_retime.WEIGHTS_SIZE == "1.3 GB"


def test_releasing_gpu_models_drops_the_cached_aligner(monkeypatch):
    monkeypatch.setitem(fuse_retime._model_cache, "gpu", object())
    whisper_models.release_gpu_models(ctranslate2=False)
    assert fuse_retime._model_cache == {}


class _Rep:
    def cancelled(self):
        return False

    def raise_if_cancelled(self):
        pass

    def progress(self, frac, text):
        pass

    def stage(self, text, frac=0.0):
        return types.SimpleNamespace(start=lambda: _Ticker())


def _pipeline(monkeypatch, **over):
    o = types.SimpleNamespace(timing={"fuse_retime": True}, source_language="zh", transcript_mode="whisper", use_gpu=False)
    for k, v in over.items():
        setattr(o, k, v)
    me = types.SimpleNamespace(o=o, rep=_Rep(), vad_run=False, mixed_whisper_run=False, segments=[_seg(10.0, 14.0)],
                               stage_max=0.99, qwen_device={}, detector_notices=[], stage_counts={}, stage_seconds={},
                               _qwen_on_fallback=lambda *a: None)
    calls = []
    monkeypatch.setattr(fuse_retime, "run", lambda segs, path, **k: (calls.append(path) or
                                                                       ([{**segs[0], "start": 11.0}], None, {"moved": 1})))
    return me, calls


class TestPipelineStep:
    def test_a_chinese_whisper_run_is_retimed(self, monkeypatch):
        me, calls = _pipeline(monkeypatch)
        me.audio_path = "a.wav"
        transcribe_pipeline._PipelineRun._retime_starts(me)
        assert calls == ["a.wav"] and me.segments[0]["start"] == 11.0
        assert me.stage_counts["line starts moved by FuseAlign"] == 1 and "retime" in me.stage_seconds

    def test_a_japanese_whisper_run_is_retimed_too(self, monkeypatch):
        me, calls = _pipeline(monkeypatch, source_language="ja")
        me.audio_path = "a.wav"
        transcribe_pipeline._PipelineRun._retime_starts(me)
        assert calls == ["a.wav"] and me.segments[0]["start"] == 11.0

    @pytest.mark.parametrize("over,attr", [({"timing": {"fuse_retime": False}}, None), ({"timing": None}, None),
                                           ({"source_language": "ko"}, None), ({"transcript_mode": "have_transcript"}, None),
                                           ({}, "vad_run"), ({}, "mixed_whisper_run")])
    def test_the_switch_the_language_and_the_other_engines_keep_whisper_starts(self, monkeypatch, over, attr):
        me, calls = _pipeline(monkeypatch, **over)
        me.audio_path = "a.wav"
        if attr:
            setattr(me, attr, True)
        transcribe_pipeline._PipelineRun._retime_starts(me)
        assert calls == [] and me.segments[0]["start"] == 10.0

    def test_after_qwen3_asr_the_bar_does_not_fall_back_into_step_one(self, monkeypatch):
        me, _ = _pipeline(monkeypatch)
        me.audio_path, me.stage_max = "a.wav", transcribe_pipeline.QWEN_SPLIT
        seen = []
        me.rep.progress = lambda frac, text: seen.append(frac)
        monkeypatch.setattr(fuse_retime, "run", lambda segs, path, progress, **k: (progress(0.0, "x"), progress(1.0, "x"),
                                                                                   (segs, None, {"moved": 0}))[-1])
        transcribe_pipeline._PipelineRun._retime_starts(me)
        assert seen[0] > transcribe_pipeline.QWEN_SPLIT and seen[-1] == pytest.approx(transcribe_pipeline.RUNNING_MAX)

    def test_a_failure_note_reaches_the_job_notes_and_the_lines_stay(self, monkeypatch):
        me, _ = _pipeline(monkeypatch)
        me.audio_path = "a.wav"
        monkeypatch.setattr(fuse_retime, "run", lambda segs, path, **k: (segs, "Line starts were not re-timed with FuseAlign (x)", None))
        transcribe_pipeline._PipelineRun._retime_starts(me)
        assert me.detector_notices == ["Line starts were not re-timed with FuseAlign (x)"] and me.segments[0]["start"] == 10.0
