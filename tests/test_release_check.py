"""tools/release_check.py: manifest refusals, DER and chrF scoring, regression flags, dry run, paid-engine
gate, one failed clip not stopping the run, report holds no paths. No models, no GPU, no network."""
import json
import os

import pytest

from services import benchmark_scoring_service as scoring
from tools import release_check as rc

SRT = "1\n00:00:01,000 --> 00:00:02,000\nhello\n\n2\n00:00:03,000 --> 00:00:04,000\nworld\n"


def _write(tmp_path, clips):
    (tmp_path / "a.wav").write_bytes(b"RIFF")
    (tmp_path / "r.srt").write_text(SRT, encoding="utf-8")
    (tmp_path / "m.json").write_text(json.dumps({"clips": clips}), encoding="utf-8")
    return str(tmp_path / "m.json")


def test_manifest_needs_a_reference_and_unique_ids(tmp_path):
    with pytest.raises(rc.Refusal):
        rc.load_manifest(_write(tmp_path, [{"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh"}]))
    clip = {"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_srt": "r.srt"}
    with pytest.raises(rc.Refusal):
        rc.load_manifest(_write(tmp_path, [clip, dict(clip)]))
    loaded = rc.load_manifest(_write(tmp_path, [clip]))
    assert loaded["clips"][0]["audio"] == str(tmp_path / "a.wav")


def test_manifest_missing_file_is_refused(tmp_path):
    clip = {"id": "a", "kind": "transcription", "audio": "gone.wav", "language": "zh", "reference_text": "x"}
    with pytest.raises(rc.Refusal):
        rc.load_manifest(_write(tmp_path, [clip]))


def test_der_perfect_after_speaker_rename():
    ref = [{"start": 0, "end": 2, "speaker": "A"}, {"start": 2, "end": 4, "speaker": "B"}]
    hyp = [{"start": 0, "end": 2, "speaker": "S1"}, {"start": 2, "end": 4, "speaker": "S0"}]
    der, miss, fa, conf = rc.diarization_error_rate(ref, hyp)
    assert (der, miss, fa, conf) == (0, 0, 0, 0)


def test_der_counts_miss_false_alarm_and_confusion():
    ref = [{"start": 0, "end": 4, "speaker": "A"}, {"start": 4, "end": 8, "speaker": "B"}]
    hyp = [{"start": 0, "end": 3, "speaker": "x"},           # 1 s of A missed
           {"start": 4, "end": 6, "speaker": "x"},           # 2 s of B heard as the same speaker as A
           {"start": 6, "end": 8, "speaker": "y"},
           {"start": 8, "end": 9, "speaker": "y"}]           # 1 s false alarm
    der, miss, fa, conf = rc.diarization_error_rate(ref, hyp)
    assert miss == pytest.approx(1 / 8, abs=0.01)
    assert fa == pytest.approx(1 / 8, abs=0.01)
    assert conf == pytest.approx(2 / 8, abs=0.01)
    assert der == pytest.approx(miss + fa + conf)


def test_der_with_many_speakers_uses_greedy_without_error():
    ref = [{"start": i, "end": i + 1, "speaker": f"r{i}"} for i in range(10)]
    hyp = [{"start": i, "end": i + 1, "speaker": f"h{i}"} for i in range(10)]
    assert rc.diarization_error_rate(ref, hyp)[0] == 0


def test_parse_rttm():
    text = "SPEAKER f 1 1.50 2.00 <NA> <NA> alice <NA> <NA>\nSPEAKER f 1 4.00 1.00 <NA> <NA> bob <NA> <NA>\n"
    assert rc.parse_rttm(text) == [{"start": 1.5, "end": 3.5, "speaker": "alice"},
                                   {"start": 4.0, "end": 5.0, "speaker": "bob"}]


def test_chrf_pads_short_replies_as_missing():
    full, _ = rc.chrf_score(["hello there", "good night"], ["hello there", "good night"])
    short, _ = rc.chrf_score(["hello there", ""], ["hello there", "good night"])
    assert full > short


def test_worse_direction_depends_on_metric():
    assert rc.worse("der", 0.30, 0.20) and not rc.worse("der", 0.10, 0.20)
    assert rc.worse("cer", 0.80, 0.90) and not rc.worse("cer", 0.95, 0.90)
    assert not rc.worse("cer", 0.89, 0.90)  # inside the noise margin
    assert not rc.worse("cer", None, 0.90)


def _run(results):
    return {"when": "2026-11-09 10:00", "machine": "PC", "gpu": "3080 Ti", "whisper_model": "large-v3",
            "results": results}


def test_report_flags_regression_and_failure_without_paths():
    prev = _run([{"id": "t1", "kind": "transcription", "metric": "cer", "score": 0.9}])
    now = _run([{"id": "t1", "kind": "transcription", "metric": "cer", "score": 0.8, "speed_x": 12.0,
                 "vram_mb": 4000, "detail": "ok"},
                {"id": "d1", "kind": "diarization", "score": None, "metric": None,
                 "error": "RuntimeError: failed to open C:\\Users\\Example\\secret.wav"}])
    report = rc.format_report(now, prev)
    assert "WORSE" in report and "FAILED" in report and "1 failed, 1 worse" in report
    assert report.startswith(rc.REPORT_TITLE)
    assert "Example" not in report


def test_dry_run_loads_and_writes_nothing(tmp_path, monkeypatch, capsys):
    clip = {"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_text": "x"}
    monkeypatch.setattr(rc, "run_all", lambda *a: pytest.fail("a dry run must not run clips"))
    out = tmp_path / "out"
    assert rc.main([_write(tmp_path, [clip]), "--out", str(out)]) == 0
    assert not out.exists()


def test_failed_clip_does_not_stop_the_rest(tmp_path, monkeypatch):
    clips = [{"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_text": "x"},
             {"id": "b", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_text": "x"}]
    manifest = rc.load_manifest(_write(tmp_path, clips))
    calls = []

    def fake(clip, opts):
        calls.append(clip["id"])
        if clip["id"] == "a":
            raise RuntimeError("model missing")
        return {"score": 0.9, "metric": "cer"}

    monkeypatch.setattr(rc, "run_transcription", fake)
    monkeypatch.setattr(rc, "gpu_name", lambda: None)
    opts = rc.argparse.Namespace(use_gpu=False, max_usd=1.0, whisper_model="large-v3", repeats=1)
    result = rc.run_all(manifest, opts)
    assert calls == ["a", "b"]
    assert result["results"][0]["error"].startswith("RuntimeError") and result["results"][1]["score"] == 0.9


def test_paid_engine_needs_allow_paid(tmp_path):
    clip = {"id": "t", "kind": "translation", "source_srt": "r.srt", "reference_srt": "r.srt", "language": "zh",
            "engine": "claude"}
    manifest = rc.load_manifest(_write(tmp_path, [clip]))
    opts = rc.argparse.Namespace(engine="ollama", allow_paid=False, max_usd=1.0)
    with pytest.raises(RuntimeError, match="allow-paid"):
        rc.run_translation(manifest["clips"][0], opts, rc.Spend(1.0))


def test_translation_scores_with_a_fake_engine(tmp_path, monkeypatch, free_engine):
    clip = {"id": "t", "kind": "translation", "source_srt": "r.srt", "reference_srt": "r.srt", "language": "zh"}
    manifest = rc.load_manifest(_write(tmp_path, [clip]))

    class Engine:
        model = "fake"

        def translate_batch(self, lines, context):
            return list(lines)

    monkeypatch.setattr(rc.translate_service, "resolve_api_key", lambda name: "local")
    monkeypatch.setattr(rc.engine_registry, "get_engine", lambda *a, **k: Engine())
    opts = rc.argparse.Namespace(engine=free_engine, allow_paid=False, max_usd=1.0)
    row = rc.run_translation(manifest["clips"][0], opts, rc.Spend(1.0))
    assert row["score"] == pytest.approx(1.0)


def test_manifest_refuses_an_unknown_title_setting_or_backend(tmp_path):
    clip = {"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_srt": "r.srt",
            "title_settings": {"min_silence_ms": 300, "min_silense_ms": 300}}
    with pytest.raises(rc.Refusal, match="title_settings"):
        rc.load_manifest(_write(tmp_path, [clip]))
    (tmp_path / "r.rttm").write_text("", encoding="utf-8")
    speakers = {"id": "d", "kind": "diarization", "audio": "a.wav", "reference_rttm": "r.rttm", "backend": "other"}
    with pytest.raises(rc.Refusal, match="backend"):
        rc.load_manifest(_write(tmp_path, [speakers]))


def _app_clip(tmp_path):
    clip = {"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_srt": "r.srt",
            "title_settings": {"transcript_mode": "whisper", "min_silence_ms": 300}, "initial_prompt": "名字。"}
    return rc.load_manifest(_write(tmp_path, [clip]))["clips"][0]


def test_title_settings_run_the_app_pipeline_and_score_its_lines(tmp_path, monkeypatch):
    import core
    clip = _app_clip(tmp_path)
    built = {}

    def fake_args(settings, audio, scratch, use_gpu, prompt):
        built.update(settings=settings, audio=audio, use_gpu=use_gpu, prompt=prompt, scratch=scratch)
        return ("args",)

    monkeypatch.setattr(rc.transcribe_service, "worker_args_for_settings", fake_args)
    monkeypatch.setattr(rc, "_transcribe_in_child", lambda args, fixed=False: {
        "lines": [core.Line(idx=0, start=1, end=2, zh="hello"), core.Line(idx=1, start=3, end=4, zh="world")],
        "raw_backend": "whisper", "raw_model": "large-v3"})
    row = rc.run_transcription(clip, rc.argparse.Namespace(use_gpu=False, whisper_model="large-v3"))
    assert row["score"] == pytest.approx(1.0)
    assert built["settings"] == {"transcript_mode": "whisper", "min_silence_ms": 300, "source_language": "zh"}
    assert built["prompt"] == "名字。" and built["audio"] == clip["audio"] and built["use_gpu"] is False
    assert not os.path.exists(built["scratch"])
    assert "2 lines, app pipeline" in row["detail"]


def test_fixed_decoding_is_checked_and_reaches_the_child(tmp_path, monkeypatch):
    base = {"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_srt": "r.srt"}
    for bad in ({**base, "fixed_decoding": True},
                {**base, "title_settings": {"min_silence_ms": 300}, "fixed_decoding": "yes"}):
        with pytest.raises(rc.Refusal, match="fixed_decoding"):
            rc.load_manifest(_write(tmp_path, [bad]))
    clip = rc.load_manifest(_write(tmp_path, [{**base, "title_settings": {"min_silence_ms": 300},
                                               "fixed_decoding": True}]))["clips"][0]
    seen = []
    monkeypatch.setattr(rc.transcribe_service, "worker_args_for_settings", lambda *a: ())
    monkeypatch.setattr(rc, "_transcribe_in_child", lambda args, fixed=False: seen.append(fixed) or {
        "lines": [], "raw_backend": "whisper", "raw_model": "large-v3"})
    rc.run_transcription(clip, rc.argparse.Namespace(use_gpu=False, whisper_model="large-v3"))
    assert seen == [True]


def test_pin_temperature_overrides_what_the_caller_passes():
    from tools import release_check_worker

    class Model:
        def transcribe(self, audio, **kwargs):
            return kwargs

    release_check_worker.pin_temperature(Model)
    assert Model().transcribe("a.wav", beam_size=5, temperature=[0.0, 0.2, 0.4]) == {
        "beam_size": 5, "temperature": 0.0}
    assert Model().transcribe("a.wav") == {"temperature": 0.0}


def test_a_stopped_app_run_is_a_failure_not_a_zero(tmp_path, monkeypatch):
    clip = _app_clip(tmp_path)
    monkeypatch.setattr(rc.transcribe_service, "worker_args_for_settings", lambda *a: ())
    monkeypatch.setattr(rc, "_transcribe_in_child", lambda args, fixed=False: {"failed_reason": "no_lines"})
    with pytest.raises(RuntimeError, match="no_lines"):
        rc.run_transcription(clip, rc.argparse.Namespace(use_gpu=False, whisper_model="large-v3"))


def test_repeats_score_the_median_and_keep_every_run():
    scores = iter([0.5, 0.9, 0.7])
    row = rc.run_repeated(lambda clip, opts: {"score": next(scores), "metric": "cer", "speed_x": 2.0,
                                              "vram_mb": None, "detail": "x"}, {}, None, 3)
    assert row["score"] == 0.7 and row["scores"] == [0.5, 0.9, 0.7]
    assert "3 runs, scores 0.500 to 0.900" in row["detail"]


def test_a_repeated_previous_run_is_compared_by_its_worst_score():
    prev = _run([{"id": "t1", "kind": "transcription", "metric": "cer", "score": 0.7, "scores": [0.6, 0.7, 0.8]},
                 {"id": "d1", "kind": "diarization", "metric": "der", "score": 0.2, "scores": [0.1, 0.2, 0.3]}])

    def report(cer, der):
        return rc.format_report(_run([{"id": "t1", "kind": "transcription", "metric": "cer", "score": cer},
                                      {"id": "d1", "kind": "diarization", "metric": "der", "score": der}]), prev)

    assert "0 worse" in report(0.59, 0.31)
    assert "2 worse" in report(0.57, 0.33)
    assert "| 0.600 |" in report(0.59, 0.31)  # Previous shows the value the flag compared with


def test_nemotron_speakers_need_no_hugging_face_token(tmp_path, monkeypatch):
    from diarization import diarize_nemotron
    (tmp_path / "r.rttm").write_text("SPEAKER f 1 0.00 2.00 <NA> <NA> A <NA> <NA>\n", encoding="utf-8")
    clip = rc.load_manifest(_write(tmp_path, [{"id": "d", "kind": "diarization", "audio": "a.wav",
                                               "reference_rttm": "r.rttm", "backend": "nemotron"}]))["clips"][0]
    monkeypatch.setattr(rc.settings_service, "resolve_key", lambda name: pytest.fail("no key is needed"))
    monkeypatch.setattr(diarize_nemotron, "diarize",
                        lambda audio, use_gpu=False: ([{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"}], {}))
    row = rc.run_diarization(clip, rc.argparse.Namespace(use_gpu=False))
    assert row["score"] == 0 and "nemotron" in row["detail"]


def test_a_speaker_count_still_runs_nemotron_as_the_app_does(tmp_path, monkeypatch):
    from diarization import diarize_nemotron
    (tmp_path / "r.rttm").write_text("SPEAKER f 1 0.00 2.00 <NA> <NA> A <NA> <NA>\n", encoding="utf-8")
    clip = rc.load_manifest(_write(tmp_path, [{"id": "d", "kind": "diarization", "audio": "a.wav", "num_speakers": 3,
                                               "reference_rttm": "r.rttm", "backend": "nemotron"}]))["clips"][0]
    monkeypatch.setattr(rc.settings_service, "resolve_key", lambda name: pytest.fail("Nemotron needs no token"))
    monkeypatch.setattr(diarize_nemotron, "diarize",
                        lambda *a, **k: ([{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"}], {}))
    monkeypatch.setattr(rc.diarize, "diarize", lambda *a, **k: pytest.fail("pyannote was used"))
    row = rc.run_diarization(clip, rc.argparse.Namespace(use_gpu=False))
    assert "nemotron" in row["detail"].lower()


def test_repeats_default_to_five(tmp_path, monkeypatch):
    clip = {"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_text": "x"}
    seen = []

    def fake_run_all(manifest, opts):
        seen.append(opts.repeats)
        return _run([{"id": "a", "kind": "transcription", "metric": "cer", "score": 0.9}])

    monkeypatch.setattr(rc, "run_all", fake_run_all)
    assert rc.main([_write(tmp_path, [clip]), "--yes", "--out", str(tmp_path / "out")]) == 0
    assert seen == [5]


def test_manifest_refuses_a_baseline_that_is_not_a_score(tmp_path):
    clip = {"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_text": "x"}
    for bad in ("0.6", True, -0.1, float("nan"), float("inf")):
        with pytest.raises(rc.Refusal):
            rc.load_manifest(_write(tmp_path, [{**clip, "baseline": bad}]))
    assert rc.load_manifest(_write(tmp_path, [{**clip, "baseline": 0.642}]))["clips"][0]["baseline"] == 0.642


def test_baseline_status_uses_the_margin_and_the_metric_direction():
    t = {"kind": "transcription", "metric": "cer", "baseline": 0.642}
    assert rc.baseline_status({**t, "score": 0.623}) == "pass"
    assert rc.baseline_status({**t, "score": 0.62}) == "fail"
    d = {"kind": "diarization", "metric": "der", "baseline": 0.421}
    assert rc.baseline_status({**d, "score": 0.44}) == "pass"
    assert rc.baseline_status({**d, "score": 0.45}) == "fail"
    assert rc.baseline_status({**t, "score": None, "error": "x"}) == "fail"
    assert rc.baseline_status({"kind": "translation", "metric": "chrf", "score": 0.5}) == "none"
    # Without sacrebleu translation scores a difflib ratio, which a chrF baseline can't judge.
    assert rc.baseline_status({"kind": "translation", "metric": "similarity", "score": 0.9, "baseline": 0.5}) == "fail"


def test_gate_needs_a_baseline_nothing_red_and_five_default_runs():
    fixed = {"id": "t1", "kind": "transcription", "metric": "cer", "score": 0.64, "baseline": 0.642,
             "fixed_decoding": True}
    assert rc.gate_passed(_run([fixed]))
    assert not rc.gate_passed(_run([{**fixed, "baseline": None}]))
    assert not rc.gate_passed(_run([{**fixed, "score": 0.5}]))
    assert not rc.gate_passed(_run([fixed, {"id": "d1", "kind": "diarization", "score": None, "error": "x"}]))
    default = {**fixed, "fixed_decoding": False}
    assert not rc.gate_passed(_run([default]))
    assert not rc.gate_passed(_run([{**default, "scores": [0.6, 0.64, 0.7]}]))
    assert rc.gate_passed(_run([{**default, "scores": [0.6, 0.62, 0.64, 0.66, 0.7]}]))


def test_report_shows_the_baseline_and_the_gate():
    passing = {**_run([{"id": "t1", "kind": "transcription", "metric": "cer", "score": 0.64, "baseline": 0.642,
                        "fixed_decoding": True}]), "stamp": "20261124-101500"}
    report = rc.format_report(passing, None)
    assert "| 0.640 | 0.642 |" in report and "Release gate: passed" in report and "`20261124-101500`" in report
    failing = _run([{"id": "t1", "kind": "transcription", "metric": "cer", "score": 0.5, "baseline": 0.642,
                     "fixed_decoding": True}])
    report = rc.format_report(failing, None)
    assert "BELOW BASELINE" in report and "1 below baseline" in report and "Release gate: not passed" in report


def test_a_run_records_baselines_status_and_the_gate(tmp_path, monkeypatch):
    clips = [{"id": "a", "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_text": "x",
              "baseline": 0.8}]
    manifest = rc.load_manifest(_write(tmp_path, clips))
    monkeypatch.setattr(rc, "run_transcription", lambda clip, opts: {"score": 0.9, "metric": "cer"})
    monkeypatch.setattr(rc, "gpu_name", lambda: None)
    opts = rc.argparse.Namespace(use_gpu=False, max_usd=1.0, whisper_model="large-v3", repeats=5)
    result = rc.run_all(manifest, opts)
    row = result["results"][0]
    assert row["baseline"] == 0.8 and row["status"] == "pass" and row["scores"] == [0.9] * 5
    assert result["passed"] is True


def test_a_translation_clip_with_title_settings_runs_the_app_path_and_counts_blanks(tmp_path, monkeypatch, free_engine):
    clip = {"id": "t", "kind": "translation", "source_srt": "r.srt", "reference_srt": "r.srt", "language": "zh",
            "title_settings": {"content_mode": "novel", "batch_size": 90, "style_note": "Keep it plain.",
                               "episode_brief": "They meet again."},
            "glossary": [{"original": "world", "translation": "World"}]}
    manifest = rc.load_manifest(_write(tmp_path, [clip]))
    seen = {}

    def fake_pipeline(lines, engine, **kw):
        seen.update(kw, ids=[ln.id for ln in lines])
        # The reply left the first line out: matched by id it is blank, the second still scores.
        lines[1].en = "world"
        return lines, []

    from engine_backends import translate_pipeline
    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", fake_pipeline)
    monkeypatch.setattr(rc.translate_service, "resolve_api_key", lambda name: "local")
    monkeypatch.setattr(rc.engine_registry, "get_engine", lambda *a, **k: object())
    opts = rc.argparse.Namespace(engine=free_engine, allow_paid=False, max_usd=1.0)
    row = rc.run_translation(manifest["clips"][0], opts, rc.Spend(1.0))
    assert seen["ids"] == [1, 2] and seen["batch_size"] == 90
    assert seen["drama_meta"] == {"source_language": "zh", "content_mode": "novel", "episode_brief": "They meet again."}
    assert seen["style_note"] == "Keep it plain." and "check_replies" in seen and "reasoning" in seen
    assert seen["glossary_terms"] == [{"term_original": "world", "term_translation": "World"}]
    assert "World" in seen["style_guidelines"]
    assert row["blank_lines"] == 1 and "1 of 2 lines blank" in row["detail"] and "app path" in row["detail"]
    assert 0 < row["score"] < 1


def test_a_translation_title_setting_must_be_one_the_prompt_reads(tmp_path):
    clip = {"id": "t", "kind": "translation", "source_srt": "r.srt", "reference_srt": "r.srt", "language": "zh",
            "title_settings": {"whisper_size": "large"}}
    with pytest.raises(rc.Refusal, match="title_settings"):
        rc.load_manifest(_write(tmp_path, [clip]))
    clip = {**clip, "title_settings": {}, "glossary": [{"original": "x"}]}
    with pytest.raises(rc.Refusal, match="glossary"):
        rc.load_manifest(_write(tmp_path, [clip]))


def test_translation_runs_three_times_and_the_gate_needs_three(tmp_path, monkeypatch):
    clip = {"id": "t", "kind": "translation", "source_srt": "r.srt", "reference_srt": "r.srt", "language": "zh",
            "baseline": 0.5}
    manifest = rc.load_manifest(_write(tmp_path, [clip]))
    scores = iter([0.6, 0.4, 0.7])
    monkeypatch.setattr(rc, "run_translation", lambda c, o, s: {"score": next(scores), "metric": "chrf",
                                                                "blank_lines": 2})
    monkeypatch.setattr(rc, "gpu_name", lambda: None)
    opts = rc.argparse.Namespace(use_gpu=False, max_usd=1.0, whisper_model="large-v3", repeats=1)
    row = rc.run_all(manifest, opts)["results"][0]
    assert row["scores"] == [0.6, 0.4, 0.7] and row["score"] == 0.6 and row["blank_lines"] == 2
    one = {"id": "t", "kind": "translation", "metric": "chrf", "score": 0.6, "baseline": 0.6}
    assert not rc.gate_passed(_run([one]))
    assert rc.gate_passed(_run([{**one, "scores": [0.59, 0.6, 0.61]}]))


def test_low_ram_stops_the_run_and_still_reports_every_clip(tmp_path, monkeypatch):
    clips = [{"id": i, "kind": "transcription", "audio": "a.wav", "language": "zh", "reference_text": "x",
              "baseline": 0.5} for i in ("a", "b", "c")]
    manifest = rc.load_manifest(_write(tmp_path, clips))
    ran, waits = [], []

    def wait(step, **kwargs):
        waits.append(step)
        if len(waits) == 2:
            raise rc.memory_headroom.LowRamError("RAM floor: stopping")

    monkeypatch.setattr(rc.memory_headroom, "wait_for_free_ram", wait)
    monkeypatch.setattr(rc, "run_transcription", lambda c, o: ran.append(c["id"]) or {"score": 0.9, "metric": "cer"})
    monkeypatch.setattr(rc, "gpu_name", lambda: None)
    opts = rc.argparse.Namespace(use_gpu=False, max_usd=1.0, whisper_model="large-v3", repeats=1)
    result = rc.run_all(manifest, opts)
    assert ran == ["a"] and len(waits) == 2
    assert [r.get("error", "").endswith("RAM floor: stopping") for r in result["results"]] == [False, True, True]
    assert not result["passed"]


@pytest.mark.parametrize("model,waits", [(None, 0), ("qwen3:8b", 1)])
def test_only_a_local_translation_clip_waits_and_only_once(tmp_path, monkeypatch, model, waits):
    calls = []
    monkeypatch.setattr(rc.benchmark_lab_service.settings_service, "ollama_endpoint_is_loopback", lambda: True)
    monkeypatch.setattr(rc.memory_headroom, "wait_for_free_ram", lambda step, **kw: calls.append(step))
    monkeypatch.setattr(rc, "run_translation", lambda c, o, spend: {"score": 0.5, "metric": "chrf"})
    monkeypatch.setattr(rc, "gpu_name", lambda: None)
    manifest = {"clips": [{"id": "t", "kind": "translation", "engine": "ollama", "model": model}]}
    opts = rc.argparse.Namespace(use_gpu=False, max_usd=1.0, whisper_model="large-v3", repeats=1,
                                 translation_repeats=3, engine=None)
    rc.run_all(manifest, opts)
    assert len(calls) == waits


def test_golden_lines_ignore_extra_speech_and_punctuation():
    got = scoring.golden_line_score(
        [(0.0, 4.0, "um so Hello, WORLD! and more talk"), (60.0, 61.0, "unsubtitled speech")],
        [(1.0, 2.0, "hello world")], "en")
    assert got == {"matched": 1.0, "lines": 1, "exact": 1, "missed": 0}


def test_golden_lines_count_wrong_missing_and_out_of_window_characters():
    got = scoring.golden_line_score(
        [(0.0, 1.0, "abcdx"), (20.0, 21.0, "fghij")],
        [(0.0, 1.0, "abcde"), (10.0, 11.0, "fghij"), (30.0, 31.0, "♪")], "en")
    # One wrong character in the first line; the second was heard 9 s late, so all 5 are missing.
    assert got["matched"] == pytest.approx(1 - 6 / 10)
    assert (got["lines"], got["exact"], got["missed"]) == (2, 0, 1)


def test_a_golden_line_exactly_a_fifth_matched_is_not_missed():
    assert scoring.golden_line_score([(0.0, 1.0, "a")], [(0.0, 1.0, "abcde")], "en")["missed"] == 0
    assert scoring.golden_line_score([(0.0, 1.0, "a")], [(0.0, 1.0, "abcdef")], "en")["missed"] == 1


def test_golden_lines_reach_one_and_a_half_seconds_and_compare_chinese_as_simplified():
    reference = [(10.0, 11.0, "這個")]
    assert scoring.golden_line_score([(12.4, 13.0, "这个")], reference)["matched"] == 1.0
    assert scoring.golden_line_score([(12.5, 13.0, "这个")], reference)["matched"] == 0.0


def test_golden_lines_merge_only_close_identical_subtitles():
    heard = [(0.0, 2.0, "abc")]
    close = [(0.0, 1.0, "abc"), (1.2, 2.0, "ABC.")]
    assert scoring.golden_line_score(heard, close, "en")["lines"] == 1
    apart = [(0.0, 1.0, "abc"), (2.5, 3.0, "abc")]
    assert scoring.golden_line_score(heard, apart, "en")["lines"] == 2


def test_transcripts_are_saved_per_run_and_kept_out_of_the_results(tmp_path, monkeypatch):
    clip = {"id": "a/1", "kind": "transcription", "audio": "a.wav", "language": "en", "reference_srt": "r.srt"}
    path = _write(tmp_path, [clip])
    import whisper_transcribe
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda *a, **k: [
        {"start": 0.5, "end": 1.4, "text": "hello"}, {"start": 60.0, "end": 61.0, "text": "extra"}])
    monkeypatch.setattr(rc.media_inspect, "duration_seconds", lambda p: 4.0)
    monkeypatch.setattr(rc.whisper_models, "release_gpu_models", lambda: None)
    monkeypatch.setattr(rc, "gpu_name", lambda: None)
    kept, out = tmp_path / "kept", tmp_path / "out"
    assert rc.main([path, "--yes", "--cpu", "--repeats", "2", "--out", str(out),
                    "--save-transcripts", str(kept)]) == 0
    (saved,) = kept.iterdir()
    assert saved.name.startswith("transcript-") and saved.name.endswith("-1-a_1.json")
    data = json.loads(saved.read_text(encoding="utf-8"))
    assert data["id"] == "a/1" and len(data["runs"]) == 2
    assert data["runs"][0][0] == {"start": 0.5, "end": 1.4, "text": "hello"}
    (result,) = out.glob("*.json")
    row = json.loads(result.read_text(encoding="utf-8"))["results"][0]
    assert "transcript" not in row and "transcripts" not in row
    assert row["golden"] == {"matched": 0.5, "lines": 2, "exact": 1, "missed": 1}
    (report,) = out.glob("*.md")
    assert "| 0.500 | 2 | 1 | 1 |" in report.read_text(encoding="utf-8")


def test_the_golden_score_shown_is_the_median_runs():
    runs = iter([0.9, 0.2, 0.5])

    def one(clip, opts):
        matched = next(runs)
        return {"score": matched, "metric": "cer", "golden": {"matched": matched}}

    assert rc.run_repeated(one, {}, None, 3)["golden"] == {"matched": 0.5}
