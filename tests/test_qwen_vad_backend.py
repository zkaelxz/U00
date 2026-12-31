"""The opt-in qwen3_asr_vad backend: VAD spans -> Qwen3-ASR text -> lines, with
optional forced-aligner timing. Models, audio and VAD are all faked."""
import whisper_models
import sys

import numpy as np
import pytest

import asr_backend as ab
import background_jobs
import forced_align


class FakeResult:
    def __init__(self, text):
        self.text = text


class SeqModel:
    """Returns the queued texts in call order; records each call's input size."""
    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = []

    def transcribe(self, audio, language):
        items = audio if isinstance(audio, list) else [audio]
        self.calls.append(len(items))
        return [FakeResult(self.texts.pop(0)) for _ in items]


@pytest.fixture
def fakes(monkeypatch):
    monkeypatch.setattr(ab, "load_audio_16k", lambda path: np.zeros(16000 * 60, dtype="float32"))
    monkeypatch.setattr(ab, "extract_audio_slice", lambda a, s, e, out: open(out, "wb").close())
    holder = {}

    def use(texts):
        holder["model"] = SeqModel(texts)
        monkeypatch.setattr(ab, "load_qwen3_asr",
                            lambda use_gpu=False, model_size="1.7B": holder["model"])
        return holder["model"]
    return use


def vad(spans):
    return lambda audio, sr: spans


def run(vad_fn, **kw):
    return ab.Qwen3ASRVadBackend().transcribe("/a.wav", "zh", vad_fn=vad_fn, **kw)


def test_line_bounds_are_the_vad_spans_not_whisper(fakes):
    fakes(["你好", "再见"])
    out = run(vad([(1.0, 3.0), (10.0, 12.0)]))
    assert [s["text"] for s in out] == ["你好", "再见"]
    # speech_spans pads each span by 100 ms per side
    assert out[0]["start"] == pytest.approx(0.9) and out[0]["end"] == pytest.approx(3.1)
    assert out[1]["start"] == pytest.approx(9.9)


def test_long_spans_are_capped_and_tile_the_original(fakes):
    fakes(["a", "b"])
    out = run(vad([(0.0, 10.0), (10.1, 20.0)]))
    assert len(out) == 2 and all(s["end"] - s["start"] <= 15.0 for s in out)
    assert out[0]["end"] == pytest.approx(out[1]["start"])


def test_long_text_is_split_into_ordered_lines_inside_the_span(fakes):
    # Varied sentences: a repeated one would be collapsed as a phrase loop.
    fakes(["今天天气很好，我们一起出去走走吧。公园里的花都开了，到处都是游客。"
           "我们在湖边坐了一会儿，看着小船。后来下起了小雨，大家赶快回家了。"
           "晚上妈妈做了一桌好吃的饭菜。吃完饭以后，我们一起看了电影。"])
    out = run(vad([(0.0, 14.0)]))
    assert len(out) > 1
    assert out[0]["start"] >= 0.0 and out[-1]["end"] <= 14.2
    assert all(a["end"] <= b["start"] + 1e-9 for a, b in zip(out, out[1:]))


def test_repeated_phrase_loop_collapses_to_one_line_and_empty_text_is_skipped(fakes):
    fakes(["哈哈哈哈哈", "哈哈哈哈哈", "哈哈哈哈哈", "哈哈哈哈哈", "哈哈哈哈哈", ""])
    out = run(vad([(i * 4.0, i * 4.0 + 2.0) for i in range(6)]))
    assert [s["text"] for s in out] == ["哈哈哈哈哈"]


def test_each_sentence_of_a_short_span_is_its_own_line(fakes):
    fakes(["不可能啊！你们才欺负我！我根本没有吃啊！"])
    out = run(vad([(0.0, 6.0)]))
    assert [s["text"] for s in out] == ["不可能啊！", "你们才欺负我！", "我根本没有吃啊！"]


def test_a_short_pause_inside_a_sentence_does_not_split_it(fakes):
    model = fakes(["你好吗我很好"])
    out = run(vad([(1.0, 3.0), (3.8, 6.0)]))
    assert model.calls == [1] and len(out) == 1
    assert out[0]["start"] == pytest.approx(0.9) and out[0]["end"] == pytest.approx(6.1)


def test_a_long_pause_still_starts_a_new_line(fakes):
    model = fakes(["你好", "再见"])
    out = run(vad([(1.0, 3.0), (6.0, 8.0)]))
    assert model.calls == [1, 1] and [s["text"] for s in out] == ["你好", "再见"]


def test_model_hears_the_silence_around_a_span_but_the_line_keeps_the_span_times(
        fakes, monkeypatch):
    fakes(["你好"])
    cuts = []
    monkeypatch.setattr(ab, "extract_audio_slice",
                        lambda a, s, e, out: cuts.append((s, e)) or open(out, "wb").close())
    out = run(vad([(10.0, 12.0)]))
    assert cuts == [(pytest.approx(7.9), pytest.approx(14.1))]
    assert out[0]["start"] == pytest.approx(9.9) and out[0]["end"] == pytest.approx(12.1)


def test_context_windows_stay_inside_the_silence_between_spans():
    from vad_segments import Span, context_windows
    windows = context_windows([Span(1.0, 2.0), Span(3.0, 4.0), Span(20.0, 21.0)], 22.0, 2.0)
    # never into a neighbour's speech (a window may share silence with its neighbour),
    # never outside the file
    assert windows == [Span(0.0, 3.0), Span(2.0, 6.0), Span(18.0, 22.0)]


def test_no_speech_returns_nothing(fakes):
    assert run(vad([])) == []


def test_unsupported_language_raises_before_loading_audio(monkeypatch):
    monkeypatch.setattr(ab, "load_audio_16k", lambda p: pytest.fail("loaded"))
    with pytest.raises(ValueError, match="doesn't cover"):
        ab.Qwen3ASRVadBackend().transcribe("/a.wav", "xx")


def test_missing_vad_package_is_a_clear_error(monkeypatch):
    from vad_segments import VadNotInstalledError
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setitem(sys.modules, "faster_whisper.audio", None)
    with pytest.raises(VadNotInstalledError):
        ab.load_audio_16k("/a.wav")


def test_cancel_between_batches_stops_the_run(fakes):
    model = fakes(["a", "b", "c"])
    seen = []

    def check():
        seen.append(1)
        if len(seen) > 2:
            raise background_jobs.JobCancelled()
    with pytest.raises(background_jobs.JobCancelled):
        run(vad([(0, 2), (5, 7), (9, 11)]), cancel_check=check)
    assert model.texts  # the last span was never transcribed


def test_batch_size_follows_the_qwen_batching_rules(fakes, monkeypatch):
    model = fakes(["a", "b"])
    run(vad([(0, 2), (5, 7)]), batch_size=2)
    assert model.calls == [2]


class FakeUnit:
    def __init__(self, text, start, end):
        self.text, self.start_time, self.end_time = text, start, end


class FakeAligner:
    def __init__(self, units):
        self.units = units

    def align(self, audio, text, language):
        return [self.units]


def _aligner(monkeypatch, units):
    monkeypatch.setattr(forced_align, "load_qwen3_aligner", lambda use_gpu=False: FakeAligner(units))
    monkeypatch.setattr(forced_align, "_extract_audio_slice", lambda a, s, e, out: open(out, "wb").close())


def test_refine_timing_uses_aligner_and_flags_repaired_lines(monkeypatch):
    _aligner(monkeypatch, [FakeUnit("你", 0.5, 0.8), FakeUnit("好", 0.8, 0.8)])
    out = forced_align.refine_segment_timing(
        "/a.wav", [[{"start": 10.0, "end": 14.0, "text": "你好"}]], "zh")
    assert out[0]["start"] == pytest.approx(10.5)
    assert 10.5 < out[0]["end"] <= 14.0
    assert out[0]["flag"] == "timing_uncertain"


def test_refine_timing_keeps_span_times_when_aligner_gives_nothing(monkeypatch):
    _aligner(monkeypatch, [])
    out = forced_align.refine_segment_timing(
        "/a.wav", [[{"start": 10.0, "end": 14.0, "text": "你好"}]], "zh")
    assert (out[0]["start"], out[0]["end"]) == (10.0, 14.0)
    assert out[0]["flag"] == "timing_uncertain"


def _fixed_run(fakes, monkeypatch, texts, **kw):
    """A fixed-window run over 60 s of audio; returns (spans handed to the aligner, output)."""
    fakes(texts)
    handed = {}

    def refine(audio_path, groups, language, **k):
        handed["groups"] = groups
        return [ln for g in groups for ln in g]
    monkeypatch.setattr(forced_align, "refine_segment_timing", refine)
    out = ab.Qwen3ASRVadBackend().transcribe(
        "/a.wav", "zh", vad_fn=lambda *a: pytest.fail("the speech detector ran"),
        fixed_window_s=8.0, **kw)
    return handed, out


def test_fixed_windows_hear_every_stretch_without_a_speech_detector(fakes, monkeypatch):
    # 60 s in 8 s windows is eight windows; the quiet middle one comes back empty.
    texts = ["一", "二", "", "四", "五", "六", "七", "八"]
    handed, out = _fixed_run(fakes, monkeypatch, texts)
    assert [ln["text"] for ln in out] == ["一", "二", "四", "五", "六", "七", "八"]
    assert [(g[0]["start"], g[0]["end"]) for g in handed["groups"]][:2] == [(0.0, 8.0), (8.0, 16.0)]


def test_fixed_windows_always_use_the_aligner_for_times(fakes, monkeypatch):
    handed, _ = _fixed_run(fakes, monkeypatch, ["字"] * 8, refine_timing=False)
    assert handed["groups"]


def test_fixed_windows_are_ignored_while_language_detection_needs_real_spans(fakes, monkeypatch):
    import mixed_language
    monkeypatch.setattr(mixed_language, "transcribe_spans",
                        lambda spans, language, *a, **k: [
                            {"start": s.start_s, "end": s.end_s, "text": "你好"} for s in spans])
    fakes([])
    out = ab.Qwen3ASRVadBackend().transcribe(
        "/a.wav", "zh", vad_fn=vad([(1.0, 3.0), (5.5, 8.0)]), mixed_languages=True, fixed_window_s=8.0)
    assert len(out) == 2


def test_refine_through_the_backend_is_off_unless_asked(fakes, monkeypatch):
    fakes(["你好"])
    monkeypatch.setattr(forced_align, "refine_segment_timing",
                        lambda *a, **k: pytest.fail("refined"))
    assert len(run(vad([(1.0, 3.0)]))) == 1


def test_after_a_mid_run_gpu_failure_the_aligner_is_not_sent_to_the_gpu(fakes, monkeypatch):
    class GpuModel:
        def transcribe(self, audio, language):
            raise RuntimeError("CUDA out of memory")
    cpu = SeqModel(["你好"])
    monkeypatch.setattr(ab, "load_qwen3_asr",
                        lambda use_gpu=False, model_size="1.7B", **k: GpuModel() if use_gpu else cpu)
    aligner_gpu = []

    def refine(audio_path, groups, language, use_gpu=False, **k):
        aligner_gpu.append(use_gpu)
        return [line for group in groups for line in group]
    monkeypatch.setattr(forced_align, "refine_segment_timing", refine)
    out = run(vad([(1.0, 3.0)]), use_gpu=True, refine_timing=True)
    assert [s["text"] for s in out] == ["你好"] and aligner_gpu == [False]


def test_after_a_gpu_load_fell_back_the_aligner_is_not_sent_to_the_gpu(fakes, monkeypatch):
    def load(use_gpu=False, model_size="1.7B", on_gpu_fallback=None, **k):
        # As the real loader does: a GPU load that fell back is cached as the CPU model.
        model = SeqModel(["你好"])
        monkeypatch.setitem(ab._asr_model_cache, f"{model_size}_cpu", model)
        if use_gpu and on_gpu_fallback:
            on_gpu_fallback(RuntimeError("CUDA out of memory"))
        return model
    monkeypatch.setattr(ab, "load_qwen3_asr", load)
    aligner_gpu, fallbacks = [], []

    def refine(audio_path, groups, language, use_gpu=False, **k):
        aligner_gpu.append(use_gpu)
        return [line for group in groups for line in group]
    monkeypatch.setattr(forced_align, "refine_segment_timing", refine)
    out = run(vad([(1.0, 3.0)]), use_gpu=True, refine_timing=True,
              on_gpu_fallback=lambda task, exc: fallbacks.append(task))
    assert [s["text"] for s in out] == ["你好"] and aligner_gpu == [False]
    assert fallbacks == ["Qwen3-ASR"]


@pytest.mark.parametrize("failure", [
    RuntimeError("CUDA out of memory. Tried to allocate 2 GiB at C:\\models"),
    ValueError("an oversized line"),
])
def test_an_aligner_failure_keeps_the_transcription(fakes, monkeypatch, failure):
    fakes(["你好", "再见"])
    released, notices = [], []
    monkeypatch.setattr(whisper_models, "release_gpu_models", lambda: released.append(1))

    def refine(*a, **k):
        assert released, "Qwen3-ASR must be released before the aligner loads"
        raise failure
    monkeypatch.setattr(forced_align, "refine_segment_timing", refine)
    out = run(vad([(1.0, 3.0), (10.0, 12.0)]), refine_timing=True, on_notice=notices.append)
    assert [s["text"] for s in out] == ["你好", "再见"]
    # The span times stay, marked as estimates like any unrefined run.
    assert out[0]["start"] == pytest.approx(0.9)
    if isinstance(failure, ValueError):
        assert notices == ["Line timing was not refined (an oversized line)"]
    else:
        assert notices == ["Line timing was not refined (RuntimeError while aligning)"]


def test_a_missing_transformers_names_what_to_install(fakes, monkeypatch):
    import qwen3_native
    fakes(["你好"])
    sentence = "Qwen3 forced alignment needs transformers 5.15 or newer."

    def refine(*a, **k):
        raise qwen3_native.TransformersUnavailableError(sentence)
    monkeypatch.setattr(forced_align, "refine_segment_timing", refine)
    notices = []
    out = run(vad([(1.0, 3.0)]), refine_timing=True, on_notice=notices.append)
    assert [s["text"] for s in out] == ["你好"]
    assert notices == [f"Line timing was not refined ({sentence})"]


def test_a_cancel_during_alignment_still_cancels(fakes, monkeypatch):
    fakes(["你好"])

    def refine(*a, **k):
        raise background_jobs.JobCancelled("j")
    monkeypatch.setattr(forced_align, "refine_segment_timing", refine)
    with pytest.raises(background_jobs.JobCancelled):
        run(vad([(1.0, 3.0)]), refine_timing=True)


def test_backend_is_registered():
    assert isinstance(ab.get_backend("qwen3_asr_vad"), ab.Qwen3ASRVadBackend)


def test_refine_option_defaults_off_and_saves(isolated_db):
    from services import asr_options_service
    from lib.errors import InvalidInputError
    assert asr_options_service.get_asr_options()["qwen_vad_refine_timing"] is False
    assert asr_options_service.set_asr_options(qwen_vad_refine_timing=True)[
        "qwen_vad_refine_timing"] is True
    with pytest.raises(InvalidInputError):
        asr_options_service.set_asr_options(qwen_vad_refine_timing="yes")


def test_run_start_and_validate_refuse_vad_backend_without_faster_whisper(isolated_db, monkeypatch):
    import importlib.util
    import os
    from services import transcribe_service, transcribe_options_service
    from lib.errors import DependencyUnavailableError
    did = isolated_db.create_drama(title_en="D", audio_filename="audio.wav",
                                   transcript_mode="whisper", asr_backend_choice="qwen3_asr_vad")
    ddir = isolated_db.drama_dir(did)
    os.makedirs(ddir, exist_ok=True)
    open(os.path.join(ddir, "audio.wav"), "wb").close()
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(transcribe_options_service, "require_qwen3_packages", lambda feature, language=None: None)
    monkeypatch.setattr(transcribe_options_service.importlib.util, "find_spec",
                        lambda name, *a: None if name == "faster_whisper" else real_find_spec(name, *a))
    with pytest.raises(DependencyUnavailableError, match="Open Diagnostics"):
        transcribe_service.start_transcribe_run(did)
    with pytest.raises(DependencyUnavailableError, match="Open Diagnostics"):
        transcribe_options_service.validate_transcribe_options(did)


def test_refine_trims_the_previous_line_when_a_fallback_line_would_overlap_it(monkeypatch):
    # Line 1 is aligned all the way to the span end; line 2 gets no units.
    _aligner(monkeypatch, [FakeUnit("你", 0.0, 2.0), FakeUnit("好", 2.0, 4.0)])
    out = forced_align.refine_segment_timing(
        "/a.wav", [[{"start": 10.0, "end": 12.0, "text": "你好"},
                    {"start": 12.0, "end": 14.0, "text": "再见"}]], "zh")
    assert out[0]["end"] <= out[1]["start"]
    assert out[1]["end"] == 14.0
    assert out[0]["flag"] == out[1]["flag"] == "timing_uncertain"


class _Rep:
    job_id = None

    def __init__(self, cancelled=False):
        self._cancelled = cancelled

    def progress(self, frac, message=""):
        pass

    def stage(self, message, frac=0.0):
        class T:
            def start(self):
                return self

            def stop(self):
                pass
        return T()

    def cancelled(self):
        return self._cancelled

    def raise_if_cancelled(self):
        if self._cancelled:
            raise background_jobs.JobCancelled()


def _pipeline(rep, tmp_path, monkeypatch, fake_transcribe, backend="qwen3_asr_vad",
              language="zh", **extra):
    from services import transcribe_pipeline
    import anime_whisper
    monkeypatch.setattr(ab.Qwen3ASRVadBackend, "transcribe", fake_transcribe)
    monkeypatch.setattr(anime_whisper.AnimeWhisperBackend, "transcribe", fake_transcribe)
    monkeypatch.setattr(whisper_models, "release_gpu_models", lambda: None)
    monkeypatch.setattr(transcribe_pipeline, "_audio_duration_seconds", lambda p: 10.0)
    return transcribe_pipeline._transcribe_pipeline(
        rep, str(tmp_path / "a.wav"), "whisper", None, language, "simplified", "medium", 5, 300, 0.5,
        False, "auto", False, False, False, None, "", False, backend, "whisper_diff",
        vad_refine_timing=True, **extra)


def test_pipeline_reports_backend_and_keeps_span_times_and_flags(tmp_path, monkeypatch):
    seen = {}

    def fake(self, audio_path, language, **kw):
        seen.update(kw)
        return [{"start": 1.0, "end": 2.0, "text": "你好"},
                {"start": 3.0, "end": 4.0, "text": "再见", "flag": "timing_uncertain",
                 "flag_note": "n"}]
    out = _pipeline(_Rep(), tmp_path, monkeypatch, fake)
    assert out["raw_backend"] == "qwen3_asr_vad"
    assert [(ln.start, ln.end, ln.zh, ln.flag) for ln in out["lines"]] == [
        (1.0, 2.0, "你好", None), (3.0, 4.0, "再见", "timing_uncertain")]
    assert seen["refine_timing"] is True


def test_pipeline_missing_vad_is_a_dependency_error(tmp_path, monkeypatch):
    from services import transcribe_pipeline
    from vad_segments import VadNotInstalledError

    def fake(self, *a, **k):
        raise VadNotInstalledError("No module named 'faster_whisper'")
    out = _pipeline(_Rep(), tmp_path, monkeypatch, fake)
    assert out["failed_reason"] == "dependency_missing"
    assert out["detail"] == transcribe_pipeline._MISSING_VAD_MESSAGE
    assert "faster_whisper" not in out["detail"]


def test_pipeline_missing_vad_message_names_no_engine(tmp_path, monkeypatch):
    from vad_segments import VadNotInstalledError

    def fake(self, *a, **k):
        raise VadNotInstalledError("No module named 'faster_whisper'")
    out = _pipeline(_Rep(), tmp_path, monkeypatch, fake, backend="anime_whisper", language="ja")
    assert out["failed_reason"] == "dependency_missing"
    assert "Qwen" not in out["detail"]


@pytest.mark.parametrize("backend,language,reason", [("qwen3_asr_vad", "zh", "qwen3_asr"),
                                                     ("anime_whisper", "ja", "anime_whisper")])
def test_pipeline_value_error_is_reported_under_the_backend_that_raised_it(
        tmp_path, monkeypatch, backend, language, reason):
    from jobs import job_results

    def fake(self, *a, **k):
        raise ValueError("bad audio")
    out = _pipeline(_Rep(), tmp_path, monkeypatch, fake, backend=backend, language=language)
    assert out["failed_reason"] == reason
    assert reason in job_results.FAILED_REASON_MESSAGES


def test_pipeline_cancel_before_start_returns_cancelled(tmp_path, monkeypatch):
    out = _pipeline(_Rep(cancelled=True), tmp_path, monkeypatch,
                    lambda self, *a, **k: pytest.fail("ran"))
    assert out == {"failed_reason": "cancelled"}


class _RecordingRep(_Rep):
    def __init__(self):
        super().__init__()
        self.messages = []

    def progress(self, frac, message=""):
        self.messages.append(message)

    def stage(self, message, frac=0.0):
        self.messages.append(message)
        return super().stage(message, frac)


def test_pipeline_stage_texts_name_the_cpu_stages_and_the_device(tmp_path, monkeypatch):
    def fake(self, audio_path, language, stage_cb=None, on_device=None, progress_cb=None, **kw):
        stage_cb("Loading audio (CPU)")
        stage_cb("Finding speech (CPU)")
        stage_cb("Loading the Qwen3-ASR model")
        on_device("Qwen3-ASR", "GPU")
        progress_cb(0.42)
        return [{"start": 1.0, "end": 2.0, "text": "你好"}]
    rep = _RecordingRep()
    out = _pipeline(rep, tmp_path, monkeypatch, fake)
    assert "Loading audio (CPU)" in rep.messages
    assert "Finding speech (CPU)" in rep.messages
    assert any(m.startswith("Transcribing with Qwen3-ASR on GPU (no percent") for m in rep.messages)
    assert "Transcribing with Qwen3-ASR on GPU... 42%" in rep.messages
    assert out["device_msg"] == "Qwen3-ASR on GPU"
    assert out["gpu_fallback_msgs"] == []


def test_pipeline_reports_a_gpu_fallback_in_the_outcome_and_job_result(tmp_path, monkeypatch):
    def fake(self, audio_path, language, on_device=None, on_gpu_fallback=None, **kw):
        on_gpu_fallback("Qwen3-ASR", RuntimeError("CUDA error: no kernel image is available"))
        on_device("Qwen3-ASR", "CPU")
        return [{"start": 1.0, "end": 2.0, "text": "你好"}]
    out = _pipeline(_RecordingRep(), tmp_path, monkeypatch, fake)
    assert out["gpu_fallback_task"] == "Qwen3-ASR"
    assert out["device_msg"] == "Qwen3-ASR on CPU"
    from jobs import job_results
    notice = whisper_models.gpu_fallback_notice(
        out["gpu_fallback_task"], out["gpu_fallback_msgs"][0])
    assert notice.startswith("Qwen3-ASR ran on the CPU because the GPU couldn't be used (")
    shown = job_results.project_result({
        "gpu_fallback": out["gpu_fallback_msgs"][0], "device_notice": notice,
        "device": "GPU unavailable; using CPU"})
    assert shown["device_notice"] == notice and "no kernel image" in shown["gpu_fallback"]


def test_cpu_run_reports_cpu_and_no_warning(tmp_path, monkeypatch):
    def fake(self, audio_path, language, on_device=None, **kw):
        on_device("Qwen3-ASR", "CPU")
        return [{"start": 1.0, "end": 2.0, "text": "你好"}]
    out = _pipeline(_RecordingRep(), tmp_path, monkeypatch, fake)
    assert out["device_msg"] == "Qwen3-ASR on CPU" and out["gpu_fallback_msgs"] == []


def test_backend_names_the_cpu_stages_and_passes_device_callbacks_to_the_loaders(
        fakes, monkeypatch):
    fakes(["你好"])
    stages, loads = [], []
    monkeypatch.setattr(ab, "load_qwen3_asr",
                        lambda use_gpu=False, model_size="1.7B", **kw: (loads.append(sorted(kw)),
                                                                        SeqModel(["你好"]))[1])
    ab.Qwen3ASRVadBackend().transcribe(
        "/a.wav", "zh", vad_fn=vad([(1.0, 3.0)]), stage_cb=stages.append,
        on_device=lambda task, label: None, on_gpu_fallback=lambda task, exc: None)
    assert stages[:3] == ["Loading audio (CPU)", "Finding speech (CPU)",
                          "Loading the Qwen3-ASR model"]
    assert loads == [["on_device", "on_gpu_fallback"]]


def run_long(vad_fn, **kw):
    return ab.Qwen3ASRLongBackend().transcribe("/a.wav", "zh", vad_fn=vad_fn, **kw)


@pytest.fixture
def aligned(monkeypatch):
    """Records the groups sent to the aligner and returns them unchanged."""
    seen = []

    def fake(audio_path, groups, language, **kw):
        seen.append(groups)
        return [seg for group in groups for seg in group]
    monkeypatch.setattr(forced_align, "refine_segment_timing", fake)
    return seen


def test_long_backend_keeps_a_short_interjection_and_pads_it_wider(fakes, aligned):
    fakes(["嗯"])
    out = run_long(vad([(5.0, 5.1)]))
    assert [s["text"] for s in out] == ["嗯"]
    assert out[0]["start"] == pytest.approx(4.7) and out[0]["end"] == pytest.approx(5.4)
    # the old backend drops speech under 250 ms
    fakes(["嗯"])
    assert run(vad([(5.0, 5.1)])) == []


def test_long_backend_packs_spans_with_pauses_into_one_window(fakes, aligned):
    model = fakes(["今天天气很好。我们出去走走吧。"])
    out = run_long(vad([(1.0, 3.0), (5.5, 8.0), (10.5, 13.0)]))
    assert model.calls == [1]
    assert [len(groups) for groups in aligned] == [1]
    assert "".join(s["text"] for s in out) == "今天天气很好。我们出去走走吧。"
    assert out[0]["start"] == pytest.approx(0.7) and out[-1]["end"] == pytest.approx(13.3)


def test_long_backend_cuts_every_sentence_and_always_aligns(fakes, aligned):
    fakes(["今天天气很好。我们出去走走吧。好啊好啊。"])
    out = run_long(vad([(1.0, 9.0)]))
    assert [s["text"] for s in out] == ["今天天气很好。", "我们出去走走吧。", "好啊好啊。"]
    assert len(aligned) == 1
    assert all(a["end"] <= b["start"] + 1e-9 for a, b in zip(out, out[1:]))


def test_long_backend_windows_stay_within_the_aligner_limit(fakes, aligned):
    model = fakes(["一", "二", "三"])
    run_long(vad([(t, t + 2.0) for t in np.arange(0.0, 58.0, 2.5)]))
    assert len(model.calls) >= 2
    for group in aligned[0]:
        assert group[-1]["end"] - group[0]["start"] <= ab.LONG_WINDOW_S + 1e-6


def test_long_backend_with_language_detection_runs_as_the_short_span_backend(
        fakes, aligned, monkeypatch):
    import mixed_language
    monkeypatch.setattr(mixed_language, "transcribe_spans",
                        lambda spans, language, *a, **k: [
                            {"start": s.start_s, "end": s.end_s, "text": "你好"} for s in spans])
    fakes([])
    out = run_long(vad([(1.0, 3.0), (5.5, 8.0)]), mixed_languages=True)
    assert len(out) == 2 and aligned == []


def test_long_backend_is_registered():
    assert isinstance(ab.get_backend("qwen3_asr_long"), ab.Qwen3ASRLongBackend)


def test_pipeline_runs_the_long_backend_and_reports_it(tmp_path, monkeypatch):
    from services import transcribe_pipeline
    seen = {}

    def fake(self, audio_path, language, **kw):
        seen["backend"] = self.name
        return [{"start": 1.0, "end": 2.0, "text": "你好"}]
    monkeypatch.setattr(ab.Qwen3ASRVadBackend, "transcribe", fake)
    monkeypatch.setattr(whisper_models, "release_gpu_models", lambda: None)
    monkeypatch.setattr(transcribe_pipeline, "_audio_duration_seconds", lambda p: 10.0)
    out = transcribe_pipeline._transcribe_pipeline(
        _Rep(), str(tmp_path / "a.wav"), "whisper", None, "zh", "simplified", "medium", 5, 300,
        0.5, False, "auto", False, False, False, None, "", False, "qwen3_asr_long",
        "whisper_diff", split_by_sentences=True)
    assert seen["backend"] == "qwen3_asr_long" and out["raw_backend"] == "qwen3_asr_long"
    assert [ln.zh for ln in out["lines"]] == ["你好"]


def test_pipeline_passes_the_detector_and_surfaces_its_fallback_notice(tmp_path, monkeypatch):
    from services import transcribe_pipeline
    seen = {}

    def fake(self, audio_path, language, **kw):
        seen.update(kw)
        kw["on_notice"]("The ASMR voice detector model is not downloaded. Used the Standard detector instead.")
        return [{"start": 1.0, "end": 2.0, "text": "你好"}]
    monkeypatch.setattr(ab.Qwen3ASRVadBackend, "transcribe", fake)
    monkeypatch.setattr(whisper_models, "release_gpu_models", lambda: None)
    monkeypatch.setattr(transcribe_pipeline, "_audio_duration_seconds", lambda p: 10.0)
    out = transcribe_pipeline._transcribe_pipeline(
        _Rep(), str(tmp_path / "a.wav"), "whisper", None, "ja", "simplified", "medium", 5, 300, 0.5,
        False, "auto", False, False, False, None, "", False, "qwen3_asr_vad", "whisper_diff",
        voice_detector="asmr")
    assert seen["detector"] == "asmr"
    assert "not downloaded" in out["coverage_warning"]


def test_pipeline_asks_for_fixed_windows_only_when_the_run_says_so(tmp_path, monkeypatch):
    from services import difficult_audio_service as difficult, timing_settings_service
    seen = {}

    def fake(self, audio_path, language, **kw):
        seen.clear()
        seen.update(kw)
        return [{"start": 1.0, "end": 2.0, "text": "你好"}]
    _pipeline(_Rep(), tmp_path, monkeypatch, fake)
    assert "fixed_window_s" not in seen
    _pipeline(_Rep(), tmp_path, monkeypatch, fake, timing={**timing_settings_service.defaults(), difficult.FIXED_WINDOWS: True})
    assert seen["fixed_window_s"] == difficult.FIXED_WINDOW_S
