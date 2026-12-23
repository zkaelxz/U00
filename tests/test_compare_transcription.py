"""Compare transcription: services/compare_transcription_service.py and its
routes under /api/transcribe/dramas/{id}/compare-transcription. ffmpeg, ASR
and the translation engine are faked: no audio model, no network."""

import json
import os
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

import background_jobs
from jobs import job_runner, job_table
import audio_extract
import vad_segments
import whisper_transcribe
import whisper_models
import db
from engine_backends import engine_registry, pricing
from api.api_config import ApiSettings
from api.server import create_app
from core import Line
from services import (compare_transcription_service as svc, gpu_process_job, qwen3_requirements_service, transcribe_pipeline, transcribe_service,
                      translate_service)
from tests.gpu_inline import run_in_child_inline

_REAL_RUN_IN_CHILD = gpu_process_job.run_in_child
from lib.errors import (ConflictError, DependencyUnavailableError, InvalidInputError,
                                     NotFoundError,
                                     UnsupportedOperationError)

SECRET = "sk-ant-api03-SECRETSECRETSECRETSECRET"


class FakeEngine:
    model = "fake-model"
    last_usage = {"input_tokens": 1000, "output_tokens": 1000}

    def __init__(self):
        self.calls = []
        self.contexts = []

    def translate_batch(self, texts, ctx=None):
        self.calls.append(list(texts))
        self.contexts.append(ctx)
        return [f"EN:{t}" for t in texts]


@pytest.fixture(autouse=True)
def _env(isolated_db, monkeypatch):
    background_jobs.clear_all_jobs()
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(transcribe_service.diagnostics, "check_dependency", lambda name: True)
    engine = FakeEngine()
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: engine)
    calls = {"slices": [], "transcribe": [], "text": "新的"}

    def fake_slice(audio_path, start, end, out_path, timeout=None):
        calls["slices"].append((start, end))
        with open(out_path, "wb") as f:
            f.write(b"x")

    def fake_transcribe(path, model_size="medium", **kw):
        calls["transcribe"].append({"model_size": model_size, **kw})
        return [{"start": 0.0, "end": 1.0, "text": f"{calls['text']}{len(calls['transcribe'])}"}]

    monkeypatch.setattr(gpu_process_job, "run_in_child", run_in_child_inline)
    monkeypatch.setattr(audio_extract, "extract_audio_slice", fake_slice)
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", fake_transcribe)
    monkeypatch.setattr(whisper_models, "release_gpu_models", lambda: None)
    calls["engine"] = engine
    yield calls
    background_jobs.clear_all_jobs()


ALL = {"kind": "range", "from_number": 1, "to_number": 3}


def _drama(n=3, **kw):
    did = db.create_drama(title_en="D", audio_filename="audio.wav", whisper_size="small",
                          source_language="zh", **kw)
    with open(os.path.join(db.drama_dir(did), "audio.wav"), "wb") as f:
        f.write(b"x")
    db.save_lines(did, [Line(idx=i, start=float(i), end=i + 1.0, zh=f"原{i}",
                             en=f"en{i}" if i else "", speaker="A" if i % 2 else "B",
                             flag="check" if i == 2 else None) for i in range(n)])
    return did, [ln.id for ln in db.load_line_objects(did)]


def _wait(out):
    for _ in range(300):
        job = background_jobs.get_status(out["job_id"])
        if job["status"] not in ("running", "queued"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def _run(did, expect="done", **kw):
    kw.setdefault("selection", {"kind": "range", "from_number": 1, "to_number": 3})
    out = svc.start_compare(did, **kw)
    assert _wait(out)["status"] == expect
    return out


def _item(p, **kw):
    return {"line_id": p["line_id"], "expected_base_zh": p["base_zh"],
            "expected_candidate_zh": p["candidate_zh"], **kw}


class TestSelection:
    def test_kinds(self):
        did, ids = _drama(4)
        pick = lambda sel: [ln.idx + 1 for ln in svc.select_lines(did, sel)]
        assert pick({"kind": "line_ids", "line_ids": [ids[3], ids[0]]}) == [1, 4]
        assert pick({"kind": "range", "from_number": 2, "to_number": 3}) == [2, 3]
        assert pick({"kind": "flagged"}) == [3]
        assert pick({"kind": "speaker", "speaker": "A"}) == [2, 4]
        assert pick({"kind": "time", "start_seconds": 1.5, "end_seconds": 2.5}) == [2, 3]

    @pytest.mark.parametrize("sel", [
        {"kind": "bogus"}, {"kind": "range", "from_number": 3, "to_number": 1},
        {"kind": "time", "start_seconds": 5, "end_seconds": 5}, {"kind": "speaker"},
        {"kind": "line_ids", "line_ids": []},
        {"kind": "range", "from_number": 50, "to_number": 60}])
    def test_bad_or_empty_selection(self, sel):
        did, _ = _drama(3)
        with pytest.raises(InvalidInputError):
            svc.select_lines(did, sel)

    def test_cap_has_a_clear_message(self, monkeypatch):
        did, _ = _drama(5)
        monkeypatch.setattr(svc, "MAX_LINES", 4)
        with pytest.raises(InvalidInputError, match="limited to 4"):
            svc.select_lines(did, {"kind": "range", "from_number": 1, "to_number": 5})
        assert len(svc.select_lines(did, {"kind": "range", "from_number": 1, "to_number": 4})) == 4


class TestLineLanguage:
    def _mixed(self):
        did, ids = _drama(3)
        lines = db.load_line_objects(did)
        lines[1].lang = "en"
        lines[2].lang = "zh"
        db.save_lines(did, lines, fields=("lang",))
        return did

    def test_whisper_hears_each_line_in_its_own_language(self, _env):
        did = self._mixed()
        _run(did)
        assert [t["language"] for t in _env["transcribe"]] == ["zh", "en", "zh"]

    def test_a_difficult_audio_title_is_heard_without_the_detector_and_never_in_fast_mode(self, _env):
        did, _ = _drama(2, difficult_audio=1, whisper_fast_mode=1)
        _run(did)
        assert all(t["fast_mode"] is False and t["difficult_audio"] is True for t in _env["transcribe"])

    def test_a_blocked_phrase_is_not_offered_as_what_the_other_engine_heard(self, _env, monkeypatch):
        did, _ = _drama(2)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda path, *a, **kw: [
            {"start": 0.0, "end": 1.0, "text": "订阅我们的频道"},
            {"start": 3.5, "end": 4.5, "text": "你好"}])
        # The detector hears speech only under 你好: the phrase is made up.
        monkeypatch.setattr(vad_segments, "speech_spans_in_file", lambda path, windows=None: [(3.5, 4.5)])
        _run(did)
        proposals = svc.get_compare_result(did)["proposals"]
        assert [p["candidate_zh"] for p in proposals] == ["你好", "你好"]

    def test_a_difficult_audio_title_keeps_a_phrase_the_detector_calls_silence(self, _env, monkeypatch):
        did, _ = _drama(2, difficult_audio=1)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda path, *a, **kw: [
            {"start": 0.0, "end": 1.0, "text": "订阅我们的频道"},
            {"start": 3.5, "end": 4.5, "text": "你好"}])
        asked = []
        monkeypatch.setattr(vad_segments, "speech_spans_in_file", lambda path, windows=None: asked.append(1) or [])
        _run(did)
        assert asked == []
        assert [p["candidate_zh"] for p in svc.get_compare_result(did)["proposals"]] == ["订阅我们的频道你好"] * 2

    def test_single_language_title_is_unchanged(self, _env):
        did, _ = _drama(3)
        _run(did)
        assert {t["language"] for t in _env["transcribe"]} == {"zh"}

    def test_qwen3_vad_detects_an_english_line(self, monkeypatch):
        did = self._mixed()
        heard = []

        class Fake:
            def transcribe(self, path, language, **kw):
                heard.append(language)
                return [{"start": 0.0, "end": 1.0, "text": "x"}]

        monkeypatch.setattr(svc, "_backend_problem", lambda c, l: None)
        monkeypatch.setattr(svc.asr_backend, "get_backend", lambda name: Fake())
        _run(did, asr_backend_choice="qwen3_asr_vad")
        assert heard == ["zh", None, "zh"]

    def test_a_vad_backend_run_names_no_whisper_size(self, monkeypatch):
        did, _ = _drama(2)
        monkeypatch.setattr(svc, "_backend_problem", lambda c, l: None)
        monkeypatch.setattr(svc.asr_backend, "get_backend", lambda name: type(
            "F", (), {"transcribe": lambda self, p, lang, **kw: [{"start": 0.0, "end": 1.0, "text": "x"}]})())
        _run(did, asr_backend_choice="qwen3_asr_vad")
        result = svc.get_compare_result(did)
        assert result["asr_backend"] == "qwen3_asr_vad" and result["whisper_size"] is None
        _run(did)
        assert svc.get_compare_result(did)["whisper_size"] == "small"

    def test_plain_qwen3_skips_an_english_line_with_a_message(self, _env, monkeypatch):
        did = self._mixed()
        monkeypatch.setattr(svc, "_backend_problem", lambda c, l: None)
        monkeypatch.setattr(svc.asr_backend, "get_backend", lambda name: type(
            "F", (), {"transcribe": lambda self, p, lang, segs, **kw: segs})())
        out = _run(did, asr_backend_choice="qwen3_asr")
        result = background_jobs.get_status(out["job_id"])["result"]
        assert [t["language"] for t in _env["transcribe"]] == ["zh", "zh"]
        assert result["candidate_count"] == 2
        assert any("line 2" in e and "skipped" in e for e in result["errors"])


class TestRun:
    def test_candidate_settings_forwarded_and_saved_ones_are_defaults(self, _env):
        did, _ = _drama(2)
        _run(did)
        assert _env["transcribe"][0]["model_size"] == "small"
        _run(did, whisper_size="tiny")
        assert _env["transcribe"][-1]["model_size"] == "tiny"
        with pytest.raises(InvalidInputError):
            svc.start_compare(did, {"kind": "flagged"}, whisper_size="someone/evil-repo")

    def test_backend_unavailable_is_refused_with_reason(self, monkeypatch):
        did, _ = _drama(2)
        monkeypatch.setattr(svc, "_backend_problem", lambda c, l: "not installed" if c != "whisper" else None)
        opts = svc.get_options(did)
        assert {b["id"]: b["available"] for b in opts["backends"]}["qwen3_asr"] is False
        assert [b["reason"] for b in opts["backends"] if b["id"] == "qwen3_asr_vad"] == ["not installed"]
        with pytest.raises(DependencyUnavailableError, match="not installed"):
            svc.start_compare(did, ALL, asr_backend_choice="qwen3_asr")

    def test_proposals_are_not_written(self):
        did, _ = _drama(3)
        before = [(l.zh, l.en) for l in db.load_line_objects(did)]
        out = _run(did)
        assert [(l.zh, l.en) for l in db.load_line_objects(did)] == before
        assert db.list_line_history(did) == []
        res = svc.get_compare_result(did)
        assert [p["candidate_zh"] for p in res["proposals"]] == ["新的1", "新的2", "新的3"]
        assert res["proposals"][0]["translated"] is False
        # GET /api/jobs shows counts only, never text.
        from services import jobs_service
        rec = jobs_service.get_job(out["job_id"])
        assert "新的" not in str(rec) and "原0" not in str(rec)

    def test_no_audio_is_refused(self):
        did = db.create_drama(title_en="D")
        db.save_lines(did, [Line(idx=0, start=0, end=1, zh="x")])
        with pytest.raises(UnsupportedOperationError, match="no stored audio"):
            svc.start_compare(did, ALL)
        assert svc.get_options(did)["has_audio"] is False

    def test_cancel_after_hearing_keeps_earlier_proposals(self, monkeypatch):
        """Hearing is one killable child; a cancel seen while the lines are
        then worked through (translation needs this process) keeps the
        proposals made so far."""
        did, _ = _drama(3)
        job_id = svc.compare_job_id(did)
        real_progress = background_jobs.update_progress

        def cancel_after_first_line(jid, frac, message=""):
            if message == "Line 1 of 3":
                background_jobs.request_cancel(job_id)
            return real_progress(jid, frac, message)
        for module in (background_jobs, job_runner):
            monkeypatch.setattr(module, "update_progress", cancel_after_first_line)
        _run(did)
        res = svc.get_compare_result(did)
        assert len(res["proposals"]) == 1 and res["partial"] is True

    def test_cancel_mid_hearing_keeps_the_lines_heard(self, monkeypatch):
        """Cancel lands while the child is hearing line 2: lines 1 and 2 were
        already heard, so they become proposals; line 3 is never heard."""
        did, _ = _drama(3)
        job_id = svc.compare_job_id(did)
        real, heard_count = whisper_transcribe.transcribe_for_timing, []

        def cancel_while_hearing_second(path, *a, **kw):
            heard = real(path, *a, **kw)
            heard_count.append(1)
            if len(heard_count) == 2:
                background_jobs.request_cancel(job_id)
            return heard
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", cancel_while_hearing_second)
        _run(did)
        res = svc.get_compare_result(did)
        assert [p["number"] for p in res["proposals"]] == [1, 2]
        assert res["partial"] is True

    def test_timeout_mid_hearing_keeps_the_lines_heard(self, monkeypatch):
        did, ids = _drama(3)

        def times_out_after_one(job_id, body, args, *, timeout_s, on_item=None, **kw):
            on_item({"line_id": ids[0], "text": "新的"})
            raise gpu_process_job.ChildFailed(gpu_process_job.TIMEOUT_MESSAGE)
        monkeypatch.setattr(gpu_process_job, "run_in_child", times_out_after_one)
        _run(did)
        res = svc.get_compare_result(did)
        assert [p["number"] for p in res["proposals"]] == [1]
        assert res["partial"] is True
        assert gpu_process_job.TIMEOUT_MESSAGE in res["errors"]

    def test_a_gpu_worker_crash_hears_the_rest_on_the_cpu_and_says_so(self, monkeypatch):
        did, ids = _drama(3)
        real_get = svc.settings_service.get
        monkeypatch.setattr(svc.settings_service, "get",
                            lambda key, *a, **k: True if key == "use_gpu" else real_get(key, *a, **k))
        seen = []

        def crashes_on_gpu(job_id, body, args, *, timeout_s, on_item=None, **kw):
            windows, cfg = args[1], args[2]
            seen.append(([w[0] for w in windows], cfg["use_gpu"]))
            if cfg["use_gpu"]:
                on_item({"line_id": ids[0], "text": "新的"})
                raise gpu_process_job.ChildCrashed("lost", 3221225477)
            for w in windows:
                on_item({"line_id": w[0], "text": "新的"})
            return {}
        monkeypatch.setattr(gpu_process_job, "run_in_child", crashes_on_gpu)
        out = _run(did)
        res = svc.get_compare_result(did)
        assert seen == [(ids, True), (ids[1:], False)]
        assert [p["number"] for p in res["proposals"]] == [1, 2, 3]
        assert res["partial"] is False
        notice = background_jobs.get_status(out["job_id"])["result"]["device_notice"]
        assert "exit code 3221225477" in notice

    def test_timeout_before_any_line_is_heard_errors_the_job(self, monkeypatch):
        did, _ = _drama(2)

        def times_out(job_id, body, args, *, timeout_s, on_item=None, **kw):
            raise gpu_process_job.ChildFailed(gpu_process_job.TIMEOUT_MESSAGE)
        monkeypatch.setattr(gpu_process_job, "run_in_child", times_out)
        out = svc.start_compare(did, {"kind": "range", "from_number": 1, "to_number": 2})
        job = _wait(out)
        assert job["status"] == "error" and gpu_process_job.TIMEOUT_MESSAGE in job["error"]

    def test_cancel_before_first_line_has_no_result(self, monkeypatch):
        did, _ = _drama(2)
        monkeypatch.setattr(background_jobs, "is_cancel_requested", lambda j: True)
        out = _run(did)
        assert background_jobs.get_status(out["job_id"])["result"] == {"failed_reason": "cancelled"}
        with pytest.raises(NotFoundError):
            svc.get_compare_result(did)

    def test_model_download_failure_is_redacted(self, monkeypatch):
        def boom(*a, **k):
            raise whisper_models.ModelDownloadError(f"failed token={SECRET}")
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", boom)
        did, _ = _drama(2)
        out = _run(did, expect="error")
        job = background_jobs.get_status(out["job_id"])
        assert job["result"]["failed_reason"] == "model_download"
        assert SECRET not in str(job["result"]) and SECRET not in job["error"]

    def test_one_job_per_title(self):
        did, _ = _drama(2)
        with job_table._lock:
            job_table._jobs[svc.compare_job_id(did)] = {
                "status": "running", "progress": 0.0, "message": "", "result": None,
                "error": None, "started_at": time.time(), "finished_at": None,
                "cancel_requested": False}
        with pytest.raises(ConflictError):
            svc.start_compare(did, ALL)

    def test_refused_while_another_job_changes_lines(self):
        did, _ = _drama(2)
        with job_table._lock:
            job_table._jobs[f"resegment_{did}"] = {
                "status": "queued", "progress": 0.0, "message": "", "result": None,
                "error": None, "started_at": time.time(), "finished_at": None,
                "cancel_requested": False}
        with pytest.raises(ConflictError, match="Another job is changing"):
            svc.start_compare(did, ALL)
        assert background_jobs.get_status(svc.compare_job_id(did)) is None

    def test_slice_and_hearing_errors_never_show_paths(self, _env, monkeypatch):
        secret_dir = "/home/someone/private/library/drama_42"
        real_slice = audio_extract.extract_audio_slice

        def failing_slice(audio_path, start, end, out_path, timeout=None):
            if start == 0.0:
                raise subprocess.CalledProcessError(
                    1, ["ffmpeg", "-i", f"{secret_dir}/audio.wav", f"{secret_dir}/out.wav"])
            return real_slice(audio_path, start, end, out_path, timeout=timeout)
        real_hear = whisper_transcribe.transcribe_for_timing

        def failing_hear(path, *a, **k):
            if len(_env["transcribe"]) == 0:
                _env["transcribe"].append({})
                raise RuntimeError(f"Invalid data found when processing input: '{secret_dir}/x.wav'")
            return real_hear(path, *a, **k)
        monkeypatch.setattr(audio_extract, "extract_audio_slice", failing_slice)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", failing_hear)
        did, _ = _drama(3)
        client = TestClient(create_app(ApiSettings()))
        started = client.post(f"/api/transcribe/dramas/{did}/compare-transcription/run",
                              json={"selection": ALL})
        assert started.status_code == 200, started.text
        _wait(started.json())
        res = client.get(f"/api/transcribe/dramas/{did}/compare-transcription/result")
        assert res.status_code == 200, res.text
        errors = res.json()["errors"]
        assert len(errors) == 2 and "couldn't cut this line's audio" in errors[0]
        assert "private" not in res.text and "/home/" not in res.text
        jobs = client.get("/api/jobs")
        assert jobs.status_code == 200
        assert "private" not in jobs.text and "/home/" not in jobs.text


class TestTranslation:
    def test_translates_candidate_and_missing_current_only(self, _env, monkeypatch):
        did, _ = _drama(2)
        monkeypatch.setattr(pricing, "estimate_cost_for_engine", lambda *a, **k: 0.01)
        _run(did, translate=True, engine_name="claude",
             selection={"kind": "range", "from_number": 1, "to_number": 2})
        p0, p1 = svc.get_compare_result(did)["proposals"]
        # line 1 has no English: current + candidate in one call; line 2 keeps its English.
        assert _env["engine"].calls == [["原0", "新的1"], ["新的2"]]
        assert (p0["current_en"], p0["candidate_en"]) == ("EN:原0", "EN:新的1")
        assert (p1["current_en"], p1["candidate_en"]) == ("en1", "EN:新的2")
        assert db.get_month_spend() > 0

    def test_a_failed_translation_that_was_billed_is_logged_with_its_cache_tokens(self, _env, monkeypatch):
        did, _ = _drama(1)
        engine = _env["engine"]

        def fail(_texts, _context):
            engine.last_usage = {"input_tokens": 1000, "output_tokens": 50, "cache_read_tokens": 900}
            raise RuntimeError("the reply could not be read")
        monkeypatch.setattr(engine, "translate_batch", fail)
        _run(did, translate=True, engine_name="claude", selection=ALL)
        usage = db.get_usage_summary(did)
        assert (usage["call_count"], usage["input_tokens"], usage["cache_read_tokens"]) == (1, 1000, 900)

    def test_uses_the_titles_last_run_locale_and_style_note(self, _env):
        svc.settings_service.set_settings({"default_locale": "en-GB"})
        did, _ = _drama(2, translate_start_json=json.dumps({"locale": "en-AU", "style_note": "Plain and short."}))
        _run(did, translate=True, engine_name="claude",
             selection={"kind": "range", "from_number": 1, "to_number": 2})
        ctx = _env["engine"].contexts[0]
        assert ctx["locale"] == "en-AU" and ctx["style_note"] == "Plain and short."

    def test_uses_the_titles_last_run_style_preset(self, _env, monkeypatch):
        presets, real = [], svc.workspace_job_service.build_run_style_context
        monkeypatch.setattr(svc.workspace_job_service, "build_run_style_context",
                            lambda d, dr, ln, preset, **k: presets.append(preset) or real(d, dr, ln, preset, **k))
        did, _ = _drama(2, translate_start_json=json.dumps({"style_preset": "novel"}))
        _run(did, translate=True, engine_name="claude",
             selection={"kind": "range", "from_number": 1, "to_number": 2})
        assert presets == ["novel"]

    def test_retranslate_current(self, _env):
        did, _ = _drama(2)
        _run(did, translate=True, retranslate_current=True, engine_name="claude",
             selection={"kind": "line_ids", "line_ids": [db.load_line_objects(did)[1].id]})
        assert _env["engine"].calls == [["原1", "新的1"]]
        assert svc.get_compare_result(did)["proposals"][0]["current_en"] == "EN:原1"

    def test_monthly_cap_spent_refuses_before_starting(self, monkeypatch, _env):
        did, _ = _drama(2)
        monkeypatch.setattr(svc.translate_run_service, "month_cap_usd", lambda: 1.0)
        monkeypatch.setattr(db, "get_month_spend", lambda *a: 1.0)
        with pytest.raises(UnsupportedOperationError):
            svc.start_compare(did, ALL, translate=True, engine_name="claude")
        assert _env["transcribe"] == [] and background_jobs.get_status(svc.compare_job_id(did)) is None

    def test_job_cost_cap_stops_translation_but_keeps_candidates(self, monkeypatch, _env):
        did, _ = _drama(3)
        monkeypatch.setattr(pricing, "estimate_cost_for_engine", lambda *a, **k: 0.5)
        _run(did, translate=True, engine_name="claude", job_cost_cap_usd=0.5)
        res = svc.get_compare_result(did)
        assert [p["translated"] for p in res["proposals"]] == [True, False, False]
        assert res["cap_reached"] is True and res["partial"] is True
        assert len(res["proposals"]) == 3

    def test_translation_error_is_redacted(self, monkeypatch, _env):
        def boom(texts, ctx=None):
            raise RuntimeError(f"401 key={SECRET}")
        _env["engine"].translate_batch = boom
        did, _ = _drama(2)
        _run(did, translate=True, engine_name="claude")
        res = svc.get_compare_result(did)
        assert res["errors"] and SECRET not in str(res)
        assert all(p["candidate_en"] == "" for p in res["proposals"])

    def test_translation_error_urls_are_scrubbed(self, monkeypatch, _env):
        def boom(texts, ctx=None):
            raise RuntimeError("failed calling https://internal.example/v1?x=1")
        _env["engine"].translate_batch = boom
        did, _ = _drama(2)
        _run(did, translate=True, engine_name="claude")
        res = svc.get_compare_result(did)
        assert res["errors"] and "internal.example" not in str(res)
        assert any("[URL]" in e for e in res["errors"])

    def test_estimate(self, monkeypatch):
        did, _ = _drama(3)
        monkeypatch.setattr(pricing, "estimate_translation_cost", lambda e, t: 0.1)
        assert svc.estimate_compare(did, {"kind": "flagged"})["estimated_usd"] is None
        est = svc.estimate_compare(did, {"kind": "range", "from_number": 1, "to_number": 3},
                                   translate=True, engine="claude")
        assert est["line_count"] == 3 and est["estimated_usd"] > 0 and est["cap_applies"]


class TestMissingPackage:
    def test_whisper_backend_is_unavailable_with_a_plain_reason(self, monkeypatch):
        monkeypatch.setattr(transcribe_service.diagnostics, "check_dependency", lambda name: False)
        did, _ = _drama()
        by_id = {b["id"]: b for b in svc.get_options(did)["backends"]}
        assert by_id["whisper"]["available"] is False
        assert by_id["whisper"]["reason"] == transcribe_pipeline.MISSING_TRANSCRIPTION_MESSAGE
        with pytest.raises(DependencyUnavailableError, match="Open Diagnostics"):
            svc.start_compare(did, selection=ALL)

    def test_import_error_mid_run_fails_the_job_without_the_module_text(self, monkeypatch):
        did, _ = _drama()

        def boom(*a, **k):
            raise ModuleNotFoundError("No module named 'faster_whisper'")
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", boom)
        out = svc.start_compare(did, selection=ALL)
        job = _wait(out)
        assert job["status"] == "error"
        assert job["result"]["failed_reason"] == "dependency_missing"
        assert "faster_whisper" not in job["error"] and "No module" not in job["error"]
        assert "Diagnostics" in job["error"]


class TestApply:
    def test_writes_only_zh_and_en_when_chosen_after_snapshot(self, _env):
        did, ids = _drama(3)
        db.save_lines(did, [ln for ln in db.load_line_objects(did)], fields=("flag",))
        out = _run(did, translate=True, engine_name="claude")
        proposals = svc.get_compare_result(did)["proposals"]
        before = {l.id: l for l in db.load_line_objects(did)}
        res = svc.apply_compare(did, out["job_id"], [
            _item(proposals[0]),
            _item(proposals[1], use_english=True,
                  expected_candidate_en=proposals[1]["candidate_en"])])
        assert res == {"applied": [ids[0], ids[1]], "skipped": []}
        now = {l.id: l for l in db.load_line_objects(did)}
        assert now[ids[0]].zh == "新的1" and now[ids[0]].en == before[ids[0]].en
        assert now[ids[1]].zh == "新的2" and now[ids[1]].en == "EN:新的2"
        assert now[ids[2]].zh == before[ids[2]].zh
        assert now[ids[2]].flag == before[ids[2]].flag
        assert now[ids[1]].speaker == before[ids[1]].speaker
        history = db.list_line_history(did)
        assert [h["label"] for h in history] == ["before compare-transcription apply"]
        # Logged as the comparison's change, so it isn't counted as a person's correction.
        assert sorted((r["line_id"], r["path"], r["before_zh"], r["after_zh"])
                      for r in db.list_source_edits(did)) == [
            (ids[0], "compare", before[ids[0]].zh, "新的1"),
            (ids[1], "compare", before[ids[1]].zh, "新的2")]

    def test_edited_line_is_skipped_not_overwritten(self):
        did, ids = _drama(3)
        out = _run(did)
        proposals = svc.get_compare_result(did)["proposals"]
        db.update_line_fields_if(did, ids[0], {"zh": "我改的"}, {})
        res = svc.apply_compare(did, out["job_id"], [_item(p) for p in proposals])
        assert res["skipped"] == [ids[0]] and res["applied"] == [ids[1], ids[2]]
        assert db.load_line_objects(did)[0].zh == "我改的"

    def test_retimed_line_is_skipped(self):
        did, ids = _drama(2)
        out = _run(did)
        p = svc.get_compare_result(did)["proposals"]
        db.update_line_fields_if(did, ids[1], {"end": 9.0}, {})
        res = svc.apply_compare(did, out["job_id"], [_item(x) for x in p])
        assert res["skipped"] == [ids[1]]

    def test_unknown_or_mismatched_proposal_writes_nothing(self):
        did, ids = _drama(2)
        out = _run(did)
        p = svc.get_compare_result(did)["proposals"]
        with pytest.raises(ConflictError):
            svc.apply_compare(did, out["job_id"], [_item(p[0]), {**_item(p[1]), "expected_candidate_zh": "别的"}])
        with pytest.raises(ConflictError):
            svc.apply_compare(did, out["job_id"], [_item(p[0], use_english=True)])
        assert [l.zh for l in db.load_line_objects(did)] == ["原0", "原1"]
        assert db.list_line_history(did) == []

    def test_job_id_and_duplicates_are_validated(self):
        did, _ = _drama(2)
        out = _run(did)
        p = svc.get_compare_result(did)["proposals"][0]
        with pytest.raises(InvalidInputError):
            svc.apply_compare(did, "comparetx_999999", [_item(p)])
        with pytest.raises(InvalidInputError):
            svc.apply_compare(did, out["job_id"], [_item(p), _item(p)])
        other, _ = _drama(1)
        with pytest.raises(NotFoundError):
            svc.get_compare_result(other)

    def test_applied_proposals_are_not_offered_again(self):
        did, ids = _drama(3)
        out = _run(did)
        proposals = svc.get_compare_result(did)["proposals"]
        svc.apply_compare(did, out["job_id"], [_item(proposals[0])])
        again = svc.get_compare_result(did)["proposals"]
        assert [p["line_id"] for p in again] == [ids[1], ids[2]]
        # A new run of the same title offers every line again.
        out = _run(did)
        assert [p["line_id"] for p in svc.get_compare_result(did)["proposals"]] == ids

    def test_all_skipped_apply_takes_no_snapshot(self):
        did, ids = _drama(2)
        out = _run(did)
        p = svc.get_compare_result(did)["proposals"]
        db.update_line_fields_if(did, ids[0], {"zh": "我改的"}, {})
        db.update_line_fields_if(did, ids[1], {"zh": "也改了"}, {})
        res = svc.apply_compare(did, out["job_id"], [_item(x) for x in p])
        assert res == {"applied": [], "skipped": [ids[0], ids[1]]}
        assert db.list_line_history(did) == []

    def test_one_click_per_row_keeps_older_undo_points(self):
        did, ids = _drama(10)
        for n in range(3):
            db.save_line_history_snapshot(did, db.load_line_objects(did), f"older {n}")
        out = _run(did, selection={"kind": "range", "from_number": 1, "to_number": 10})
        proposals = svc.get_compare_result(did)["proposals"]
        for p in proposals:
            assert svc.apply_compare(did, out["job_id"], [_item(p)])["applied"] == [p["line_id"]]
        labels = [h["label"] for h in db.list_line_history(did)]
        assert labels == ["before compare-transcription apply", "older 2", "older 1", "older 0"]
        # Another snapshot in between means the next apply takes its own.
        db.save_line_history_snapshot(did, db.load_line_objects(did), "someone else")
        db.update_line_fields_if(did, ids[0], {"zh": proposals[0]["base_zh"]}, {})
        svc.apply_compare(did, out["job_id"], [_item(proposals[0])])
        assert [h["label"] for h in db.list_line_history(did)][:2] == [
            "before compare-transcription apply", "someone else"]


class TestApi:
    def test_round_trip_and_registries(self):
        did, ids = _drama(2)
        client = TestClient(create_app(ApiSettings()))
        base = f"/api/transcribe/dramas/{did}/compare-transcription"
        assert client.get(f"{base}/options").json()["max_lines"] == svc.MAX_LINES
        sel = {"kind": "range", "from_number": 1, "to_number": 2}
        assert client.post(f"{base}/estimate", json={"selection": sel}).json()["line_count"] == 2
        bad = client.post(f"{base}/run", json={"selection": {"kind": "range", "from_number": 9, "to_number": 10}})
        assert bad.status_code == 422 or bad.status_code == 400
        started = client.post(f"{base}/run", json={"selection": sel})
        assert started.status_code == 200, started.text
        _wait(started.json())
        res = client.get(f"{base}/result").json()
        p = res["proposals"][0]
        applied = client.post(f"{base}/apply", json={"job_id": res["job_id"], "items": [
            {"line_id": p["line_id"], "expected_base_zh": p["base_zh"],
             "expected_candidate_zh": p["candidate_zh"]}]})
        assert applied.json() == {"applied": [p["line_id"]], "skipped": []}
        from services import jobs_service
        from jobs import job_results
        assert job_results.job_kind(res["job_id"]) == "transcribe"
        assert jobs_service.job_page(res["job_id"]) == "title"
        assert client.get("/api/transcribe/dramas/999999/compare-transcription/result").status_code == 404


    def test_a_remote_caller_hears_a_made_up_size_is_unknown_not_missing(self):
        from services import auth_service
        from tests.test_api_household_listener import _admin_session, _h, _household_client
        session = _admin_session()
        owner = auth_service.find_user_by_email("owner@example.com")["id"]
        did = db.create_drama(title_en="T", owner_user_id=owner, source_language="zh",
                              audio_filename="a.wav")
        r = _household_client().post(
            f"/api/transcribe/dramas/{did}/compare-transcription/run",
            json={"selection": {"kind": "line_ids", "line_ids": [1]}, "whisper_size": "bogus"},
            headers=_h(session))
        assert r.status_code == 422, r.text
        assert "Unknown Whisper model size" in r.json()["error"]["message"]

    def test_apply_accepts_as_many_items_as_one_run_proposes(self):
        from api.schemas import CompareApplyRequest
        assert CompareApplyRequest.model_fields["items"].metadata[-1].max_length == svc.MAX_LINES


@pytest.mark.parametrize("language", ["ja", "ko"])
def test_aligner_backends_are_refused_without_the_language_tokeniser(monkeypatch, language):
    seen = []

    def fake_require(feature, aligner_language=None):
        seen.append(aligner_language)
        raise DependencyUnavailableError("needs the tokeniser")

    monkeypatch.setattr(qwen3_requirements_service, "require_qwen3_packages", fake_require)
    monkeypatch.setattr(qwen3_requirements_service, "require_vad_backend_packages",
                        lambda choice, lang: fake_require("Qwen3-ASR", lang))
    assert "tokeniser" in svc._backend_problem("qwen3_asr_long", language)
    assert seen == [language]


# ----- real process ---------------------------------------------------------

def hung_hear(audio_path, windows, cfg, scratch_dir, result_queue):
    """gpu_process_job body for the real-process test: a Whisper call that never returns."""
    # Written beside and renamed into place: the test polls for the marker and
    # would otherwise read it between create and write, as an empty pid.
    marker = os.environ["COMPARE_TEST_MARKER"]
    with open(marker + ".tmp", "w") as f:
        f.write(str(os.getpid()))
    os.replace(marker + ".tmp", marker)
    time.sleep(600)


def test_cancel_kills_the_hearing_process_within_bounded_time(monkeypatch, tmp_path):
    from services import compare_hear_worker
    marker = str(tmp_path / "started")
    monkeypatch.setenv("COMPARE_TEST_MARKER", marker)
    monkeypatch.setattr(gpu_process_job, "run_in_child", _REAL_RUN_IN_CHILD)
    monkeypatch.setattr(compare_hear_worker, "hear_lines_worker", hung_hear)
    did, _ = _drama(2)
    out = svc.start_compare(did, ALL)
    deadline = time.time() + 60
    while not os.path.exists(marker):
        assert time.time() < deadline, "the hearing process never started"
        time.sleep(0.05)
    pid = int(open(marker).read())
    background_jobs.request_cancel(out["job_id"])
    job = _wait(out)
    assert job["result"] == {"failed_reason": "cancelled"}
    deadline = time.time() + 10
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        assert time.time() < deadline, "the hearing process outlived Cancel"
        time.sleep(0.05)


def test_translation_leaves_out_a_style_profile_the_starter_may_not_see(monkeypatch, _env):
    # The job thread has no request, so the start hands it the starter's view.
    from lib import acting
    from services.auth_service import PERMISSIONS
    sid = db.get_or_create_series("Shared")
    did, _ = _drama(2, series_id=sid)
    db.save_style_profile(f"series:{sid}", {"preferences": ["Someone else's rule"]}, 8)
    member = {"user_id": db.auth_create_user("m@example.com"), "is_admin": False,
              "is_local_owner": False, "admin_override": False, "permissions": list(PERMISSIONS)}
    seen = []
    real = svc.workspace_job_service.build_run_style_context

    def spy(*a, **k):
        out = real(*a, **k)
        seen.append(out[1])
        return out
    monkeypatch.setattr(svc.workspace_job_service, "build_run_style_context", spy)
    token = acting.bind_request()
    try:
        acting.note_acting_principal(member)
        _run(did, translate=True, engine_name="claude")
    finally:
        acting.unbind_request(token)
    _run(did, translate=True, engine_name="claude")
    assert "Someone else's rule" not in seen[0] and "Someone else's rule" in seen[1]


class TestFlagDisagreements:
    SAME = "今天我们一起去公园玩吧"

    def _heard(self, monkeypatch, texts):
        queue = iter(texts)
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda path, model_size="medium", **kw:
                            [{"start": 0.0, "end": 1.0, "text": next(queue)}])

    def _setup(self, monkeypatch, heard):
        did, ids = _drama(3)
        lines = db.load_line_objects(did)
        for ln in lines:
            ln.zh = self.SAME
            ln.flag = None
        lines[2].flag = "check"
        db.save_lines(did, lines, fields=("zh", "flag", "flag_note"))
        self._heard(monkeypatch, heard)
        out = _run(did)
        return did, ids, out["job_id"]

    def test_agreement_ignores_punctuation_and_short_text(self):
        assert svc.agreement("你好，世界！", "你好 世界") == 1.0
        assert svc.agreement("好", "好吗") is None
        assert svc.agreement(self.SAME, "完全不同的另一句话呢") < svc.DISAGREE_BELOW

    def test_flags_only_lines_heard_differently(self, monkeypatch):
        did, ids, job_id = self._setup(
            monkeypatch, [self.SAME, "完全不同的另一句话呢", "完全不同的另一句话呢"])
        out = svc.flag_disagreements(did, job_id)
        assert out == {"compared_count": 3, "flagged_count": 1, "cleared_count": 0}
        lines = {ln.id: ln for ln in db.load_line_objects(did)}
        assert lines[ids[0]].flag is None
        assert lines[ids[1]].flag == svc.DISAGREE_FLAG
        assert "完全不同" in lines[ids[1]].flag_note
        # An existing flag is not replaced.
        assert lines[ids[2]].flag == "check"

    def test_line_edited_since_the_run_is_left_alone(self, monkeypatch):
        did, ids, job_id = self._setup(
            monkeypatch, [self.SAME, "完全不同的另一句话呢", self.SAME])
        db.update_line_fields_if(did, ids[1], {"zh": "我改过了这一句"}, {"zh": self.SAME})
        out = svc.flag_disagreements(did, job_id)
        assert out["flagged_count"] == 0
        assert db.load_line_objects(did)[1].flag is None

    def test_rerun_clears_its_own_flag_once_the_lines_agree(self, monkeypatch):
        did, ids, job_id = self._setup(
            monkeypatch, [self.SAME, "完全不同的另一句话呢", self.SAME])
        svc.flag_disagreements(did, job_id)
        self._heard(monkeypatch, [self.SAME] * 3)
        _run(did)
        out = svc.flag_disagreements(did, job_id)
        assert out["cleared_count"] == 1
        assert db.load_line_objects(did)[1].flag is None

    def test_other_dramas_job_and_missing_run_are_refused(self, monkeypatch):
        did, _ids, job_id = self._setup(monkeypatch, [self.SAME] * 3)
        with pytest.raises(InvalidInputError):
            svc.flag_disagreements(did, "comparetx_999")
        other, _ = _drama(1)
        with pytest.raises(NotFoundError):
            svc.flag_disagreements(other, svc.compare_job_id(other))


class TestSecondHearing:
    SAME = "今天我们一起去公园玩吧"
    OTHER = "完全不同的另一句话呢"

    @pytest.fixture
    def hearing(self):
        from services import second_hearing_service
        return second_hearing_service

    def _title(self, confidences, backend="qwen3_asr"):
        did = db.create_drama(title_en="D", audio_filename="audio.wav", whisper_size="small",
                              source_language="zh", asr_backend_choice=backend)
        with open(os.path.join(db.drama_dir(did), "audio.wav"), "wb") as f:
            f.write(b"x")
        db.save_lines(did, [Line(idx=i, start=float(i), end=i + 1.0, zh=self.SAME, confidence=c)
                            for i, c in enumerate(confidences)])
        return did

    def _wait_compare(self, did):
        for _ in range(300):
            job = background_jobs.get_status(svc.compare_job_id(did))
            if job and job["status"] not in ("running", "queued"):
                return job
            time.sleep(0.02)
        raise AssertionError("job did not finish")

    def test_only_the_least_sure_unflagged_lines_are_picked_worst_first_and_capped(self, hearing):
        lines = [Line(idx=0, start=0, end=1, zh="甲", confidence=0.5),
                 Line(idx=1, start=1, end=2, zh="乙", confidence=0.2),
                 Line(idx=2, start=2, end=3, zh="丙", confidence=0.9),
                 Line(idx=3, start=3, end=4, zh="丁", confidence=None),
                 Line(idx=4, start=4, end=5, zh="戊", confidence=0.1, flag="check"),
                 Line(idx=5, start=5, end=6, zh="己", confidence=0.1, reviewed=True)]
        for i, ln in enumerate(lines):
            ln.id = 100 + i
        assert hearing.doubtful_line_ids(lines) == [101, 100]
        many = [Line(idx=i, start=i, end=i + 1, zh="字", confidence=0.3) for i in range(50)]
        for i, ln in enumerate(many):
            ln.id = i
        assert len(hearing.doubtful_line_ids(many)) == hearing.MAX_LINES

    def test_off_by_default_starts_nothing(self, hearing):
        did = self._title([0.2, 0.9, 0.3])
        assert hearing.after_run(did) is False
        assert background_jobs.get_status(svc.compare_job_id(did)) is None

    def test_on_hears_doubtful_lines_while_the_transcription_job_ends_and_flags_the_differing(
            self, hearing, monkeypatch, _env):
        from services import settings_service
        settings_service.set_settings({"second_hearing": True})
        did = self._title([0.2, 0.9, 0.3])
        texts = iter([self.OTHER, self.SAME])
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda path, model_size="medium", **kw:
                            [{"start": 0.0, "end": 1.0, "text": next(texts)}])
        with job_table._lock:
            job_table._jobs[f"transcribe_{did}"] = {"status": "running", "progress": 0.9,
                                                    "message": "", "started_at": time.time()}
        try:
            assert hearing.after_run(did) is True
            job = self._wait_compare(did)
        finally:
            with job_table._lock:
                job_table._jobs.pop(f"transcribe_{did}", None)
        assert job["status"] == "done"
        assert job["result"]["candidate_count"] == 2
        lines = db.load_line_objects(did)
        # Worst line first: heard differently, so flagged; the other agreed; text untouched.
        assert [ln.flag for ln in lines] == [svc.DISAGREE_FLAG, None, None]
        assert all(ln.zh == self.SAME for ln in lines)

    def test_an_unavailable_second_engine_is_skipped_without_error(self, hearing, monkeypatch):
        from services import settings_service
        settings_service.set_settings({"second_hearing": True})
        did = self._title([0.2])
        monkeypatch.setattr(svc, "_backend_problem", lambda backend, language: "not installed")
        assert hearing.after_run(did) is False
        assert background_jobs.get_status(svc.compare_job_id(did)) is None

    def test_a_person_started_compare_still_waits_for_a_running_transcription(self):
        did = self._title([0.2], backend="whisper")
        with job_table._lock:
            job_table._jobs[f"transcribe_{did}"] = {"status": "running", "progress": 0.9,
                                                    "message": "", "started_at": time.time()}
        try:
            with pytest.raises(ConflictError):
                svc.start_compare(did, {"kind": "range", "from_number": 1, "to_number": 1})
        finally:
            with job_table._lock:
                job_table._jobs.pop(f"transcribe_{did}", None)


def test_the_result_route_says_null_when_nothing_finished_and_still_404s_an_unknown_title():
    did, _ = _drama(2)
    client = TestClient(create_app(ApiSettings()))
    res = client.get(f"/api/transcribe/dramas/{did}/compare-transcription/result")
    assert res.status_code == 200 and res.json() is None
    assert client.get("/api/transcribe/dramas/99999/compare-transcription/result").status_code == 404
