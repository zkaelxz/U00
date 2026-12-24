"""Workspace logic tests moved out of tests/test_workspace_tab.py (Streamlit
retirement): the
background-thread job targets in services/workspace_*_job_service.py behind the
Workspace's Flag, Fix-flagged, Emotion, Consistency, Notes and Translate
actions, and the stage index in services/workflow_service.py. None of them
import the Streamlit tab. Transcription and caption reading run through
services/transcribe_pipeline.py; their tests are in test_transcribe_service.py."""

import os
import time
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
import background_jobs
from jobs import job_launch, job_results, job_runner, job_table
from engine_backends import local, translate_pipeline
from engine_backends import gemini as engine_gemini
from services.workspace_job_service import run_translate_job
from services.workspace_review_job_service import (run_flag_job, run_emotion_job, run_consistency_job,
                                                   run_translation_notes_job,
                                                   run_fix_flagged_lines_job)
from services.workflow_service import compute_workspace_stage_index as _compute_workspace_stage_index
import audio_extract
import whisper_transcribe
from core import Line
from tests import fake_engine
from tests.gpu_inline import run_in_child_inline
from services import fixflag_transcribe, fixflag_translate, gpu_process_job


def _clear(job_id):
    background_jobs.clear_job(job_id)


class FakeFlaggingEngine:
    supports_reference = True
    model = "fake-model"

    def __init__(self, flags_for=None):
        self.client = self
        self.messages = self
        self.flags_for = flags_for or {}

    def create(self, model, max_tokens, messages):
        import re, json
        idxs = [int(m) for m in re.findall(r"\[(\d+)\]", messages[0]["content"])]
        out = [{"line_idx": i, "reason": r, "note": n}
               for i in idxs if i in self.flags_for for r, n in [self.flags_for[i]]]
        block = type("Block", (), {"type": "text", "text": json.dumps(out)})()
        return type("Resp", (), {"content": [block]})()


class FakeFlaggingEngineWithUsage(FakeFlaggingEngine):
    """Same fake, but with a response.usage -- regression coverage for a
    real gap: none of the review-queue/emotion/consistency-check features
    ever logged token usage anywhere, so the "Estimated spend" dashboard
    number only ever reflected the main Translate job, not any of this."""
    def create(self, model, max_tokens, messages):
        resp = super().create(model, max_tokens, messages)
        resp.usage = type("Usage", (), {"input_tokens": 30, "output_tokens": 12})()
        return resp


class FakeFixEngine:
    """translate_batch-shaped fake, matching the real per-call last_usage
    reset (see engine_backends) rather than an accumulator -- this is
    what run_fix_flagged_lines_job's usage-logging reads after every call."""
    model = "fake-model"

    def __init__(self, translations=None, fail_for=None):
        self.translations = translations or {}
        self.fail_for = fail_for or set()
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}

    def translate_batch(self, lines, context):
        if self.fail_for & set(lines):
            raise RuntimeError("translation API down")
        self.last_usage = {"input_tokens": 10, "output_tokens": 4}
        return [self.translations.get(text, f"[translated] {text}") for text in lines]


class _CostedFixEngine:
    """Step 25w: unlike FakeFixEngine (model="fake-model", priced at $0 by
    estimate_cost_for_engine since it isn't in PRICING_PER_MILLION_TOKENS),
    this reports usage against a real priced model so a cost cap can
    actually be exercised -- $2/M input tokens, so 100_000 input tokens
    per line costs exactly $0.20/line."""
    model = "claude-sonnet-5"

    def __init__(self):
        self.calls = 0
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}

    def translate_batch(self, lines, context):
        self.calls += 1
        self.last_usage = {"input_tokens": 100_000 * len(lines), "output_tokens": 0}
        return [f"[translated] {zh}" for zh in lines]


class _CapPricedEngine:
    """$2.00 per batch on claude-sonnet-5 (1M input tokens each)."""
    name = "claude"
    supports_reference = True
    checks_replies = False  # echoes the source script back
    model = "claude-sonnet-5"

    def __init__(self):
        self.last_usage = {}

    def translate_batch(self, zh_lines, context):
        self.last_usage = {"input_tokens": 1_000_000, "output_tokens": 0}
        return [f"EN:{z}" for z in zh_lines]


def test_flag_job_persists_flags_to_db(isolated_db):
    job_id = "test_flag_persist"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="她昨天来了", en="She came yesterday."),
             Line(idx=1, start=1, end=2, zh="你好", en="Hello.")]
    isolated_db.save_lines(did, lines)  # the job updates existing lines by id
    engine = FakeFlaggingEngine(flags_for={0: ("ambiguous_reference", "'she' unresolved")})

    run_flag_job(job_id, did, lines, engine, "claude")

    loaded = isolated_db.load_lines(did)
    assert loaded[0]["flag"] == "ambiguous_reference"
    assert loaded[0]["flag_note"] == "'she' unresolved"
    assert loaded[1]["flag"] is None
    result = background_jobs.get_status(job_id)["result"]
    assert result == {"flagged_count": 1, "unparsable_entries": 0, "failed_batches": 0,
                      "total_batches": 1}
    _clear(job_id)


def test_flag_job_drops_a_flag_for_a_line_whose_english_was_corrected_meanwhile(
        isolated_db, monkeypatch):
    job_id = "test_flag_corrected"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                               "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="a", en="Wrong."),
             Line(idx=1, start=1, end=2, zh="b", en="B.")]
    isolated_db.save_lines(did, lines)

    def flag_both(job_lines, *a, **k):
        for ln in job_lines:
            ln.flag, ln.flag_note = "ambiguous_reference", "judged the old text"
        edited = isolated_db.load_line_objects(did)
        edited[0].en = "Right."
        isolated_db.save_lines(did, edited, fields=("en",))

    monkeypatch.setattr("engine_backends.llm_tasks.flag_uncertain_lines", flag_both)
    run_flag_job(job_id, did, lines, FakeFlaggingEngine(), "claude")
    loaded = isolated_db.load_lines(did)
    assert loaded[0]["en"] == "Right." and loaded[0]["flag"] is None
    assert loaded[1]["flag"] == "ambiguous_reference"
    _clear(job_id)


def test_flag_job_reports_unparsable_entries(isolated_db, monkeypatch):
    job_id = "test_flag_unparsable"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="a", en="A")]
    isolated_db.save_lines(did, lines)
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json",
                        lambda *a, **k: '[{"line_idx": "first"}]')
    run_flag_job(job_id, did, lines, FakeFlaggingEngine(), "claude")
    result = background_jobs.get_status(job_id)["result"]
    assert result["unparsable_entries"] == 1 and result["flagged_count"] == 0
    _clear(job_id)


def test_flag_job_progress_cb_is_wired(isolated_db):
    job_id = "test_flag_progress"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="a", en="b")]

    run_flag_job(job_id, did, lines, FakeFlaggingEngine(), "claude")

    status = background_jobs.get_status(job_id)
    assert status["progress"] == 1.0
    _clear(job_id)


def test_flag_job_with_nothing_flagged(isolated_db):
    job_id = "test_flag_nothing"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="a", en="b")]
    isolated_db.save_lines(did, lines)

    run_flag_job(job_id, did, lines, FakeFlaggingEngine(), "claude")

    result = background_jobs.get_status(job_id)["result"]
    assert result["flagged_count"] == 0 and result["unparsable_entries"] == 0
    assert isolated_db.load_lines(did)[0]["flag"] is None
    _clear(job_id)


def test_flag_job_logs_usage_to_the_cost_dashboard(isolated_db):
    job_id = "test_flag_usage"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="a", en="b")]

    run_flag_job(job_id, did, lines, FakeFlaggingEngineWithUsage(), "claude")

    summary = isolated_db.get_usage_summary(did)
    assert summary["input_tokens"] == 30
    assert summary["output_tokens"] == 12
    _clear(job_id)


def test_emotion_job_persists_to_db_and_logs_usage(isolated_db):
    job_id = "test_emotion_persist"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="她昨天来了", en="She came yesterday.")]
    isolated_db.save_lines(did, lines)  # emotions attach to a saved line's id

    class FakeEmotionEngine:
        supports_reference = True
        model = "fake-model"

        def __init__(self):
            self.client = self
            self.messages = self

        def create(self, model, max_tokens, messages):
            import json as _json
            block = type("Block", (), {
                "type": "text",
                "text": _json.dumps([{"line_idx": 0, "emotion": "sad", "intensity": 0.8}]),
            })()
            usage = type("Usage", (), {"input_tokens": 50, "output_tokens": 20})()
            return type("Resp", (), {"content": [block], "usage": usage})()

    run_emotion_job(job_id, did, lines, FakeEmotionEngine(), False, "claude")

    # Survives a fresh load from the database, not just the ephemeral job
    # result -- this is the actual bug: it used to live in st.session_state
    # only, which a page refresh wipes.
    saved = isolated_db.load_emotions(did)
    assert saved[0]["emotion"] == "sad"
    assert saved[0]["intensity"] == 0.8

    summary = isolated_db.get_usage_summary(did)
    assert summary["input_tokens"] == 50
    assert summary["output_tokens"] == 20
    _clear(job_id)


def test_consistency_job_persists_and_logs_usage(isolated_db):
    """Regression coverage: consistency check used to run synchronously
    (a blocking st.spinner), which meant it couldn't run alongside any
    other check -- the whole app was stuck until it finished. Now it's a
    background job like the others."""
    job_id = "test_consistency_persist"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="沈清疑", en="Shen Qingyi"),
             Line(idx=1, start=1, end=2, zh="沈清疑", en="Shen Qing Yi")]

    class FakeConsistencyEngine:
        supports_reference = True
        model = "fake-model"

        def __init__(self):
            self.client = self
            self.messages = self

        def create(self, model, max_tokens, messages):
            import json as _json
            block = type("Block", (), {
                "type": "text",
                "text": _json.dumps([{"term": "沈清疑",
                                       "variants": ["Shen Qingyi", "Shen Qing Yi"],
                                       "note": "spacing"}]),
            })()
            usage = type("Usage", (), {"input_tokens": 15, "output_tokens": 6})()
            return type("Resp", (), {"content": [block], "usage": usage})()

    run_consistency_job(job_id, did, lines, FakeConsistencyEngine(), "claude")

    result = background_jobs.get_status(job_id)["result"]
    assert result == {"issue_count": 1, "failed_batches": 0, "total_batches": 1}
    saved = isolated_db.load_consistency_issues(did)
    assert saved[0]["term"] == "沈清疑"
    summary = isolated_db.get_usage_summary(did)
    assert summary["input_tokens"] == 15
    _clear(job_id)


def test_translation_notes_job_persists_and_logs_usage(isolated_db):
    """Same fix as the consistency job above, for Generate translation notes."""
    job_id = "test_notes_persist"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="画蛇添足", en="Gilding the lily")]
    # Step 25d item 11: db.save_translation_notes now skips a note whose
    # line can't be resolved (matching save_emotions), so this line has
    # to actually exist in the database first -- same as it always would
    # in real usage, where notes are only ever generated for a drama's
    # already-persisted lines.
    isolated_db.save_lines(did, lines)

    class FakeNotesEngine:
        supports_reference = True
        model = "fake-model"

        def __init__(self):
            self.client = self
            self.messages = self

        def create(self, model, max_tokens, messages):
            import json as _json
            block = type("Block", (), {
                "type": "text",
                "text": _json.dumps([{"line_idx": 0, "term": "画蛇添足", "note_type": "idiom",
                                       "note": "Lit. 'drawing a snake and adding feet'."}]),
            })()
            usage = type("Usage", (), {"input_tokens": 25, "output_tokens": 10})()
            return type("Resp", (), {"content": [block], "usage": usage})()

    run_translation_notes_job(job_id, did, lines, FakeNotesEngine(), "claude")

    result = background_jobs.get_status(job_id)["result"]
    assert result == {"note_count": 1}
    saved = isolated_db.list_translation_notes(did)
    assert saved[0]["term"] == "画蛇添足"
    summary = isolated_db.get_usage_summary(did)
    assert summary["input_tokens"] == 25
    _clear(job_id)


def test_fix_flagged_job_retranscribes_and_retranslates_with_audio(isolated_db, monkeypatch, tmp_path):
    job_id = "test_fixflag_audio"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0.0, end=1.0, zh="stale transcription", en="stale translation",
                   flag="ambiguous_reference", flag_note="unclear")]
    isolated_db.save_lines(did, lines)

    audio_path = str(tmp_path / "audio.wav")
    with open(audio_path, "wb") as f:
        f.write(b"x")

    monkeypatch.setattr(gpu_process_job, "run_in_child", run_in_child_inline)
    # wt.core_module was the plain `core` module; patched directly now.
    monkeypatch.setattr(audio_extract, "extract_audio_slice", lambda *a, **k: None)
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                         lambda *a, **k: [{"start": 0.0, "end": 1.0, "text": "她昨天来了"}])

    engine = FakeFixEngine(translations={"她昨天来了": "She came yesterday."})
    run_fix_flagged_lines_job(job_id, did, lines, audio_path, "medium", False, "zh",
                               engine, "claude")

    loaded = isolated_db.load_lines(did)
    assert loaded[0]["zh"] == "她昨天来了"
    assert loaded[0]["en"] == "She came yesterday."
    assert loaded[0]["flag"] is None
    assert loaded[0]["flag_note"] == ""
    result = background_jobs.get_status(job_id)["result"]
    assert result == {"fixed_count": 1, "total_flagged": 1, "errors": [], "cap_reached": None}
    summary = isolated_db.get_usage_summary(did)
    assert summary["input_tokens"] == 10
    assert summary["output_tokens"] == 4
    _clear(job_id)


def _three_flagged(isolated_db, tmp_path, job_id):
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=i, start=float(i), end=i + 1.0, zh=f"old{i}", en=f"old en{i}",
                  flag="mistranslation", flag_note="check") for i in range(3)]
    isolated_db.save_lines(did, lines)
    audio_path = str(tmp_path / "audio.wav")
    with open(audio_path, "wb") as f:
        f.write(b"x")
    return did, lines, audio_path


def test_fix_flagged_cancel_mid_hearing_keeps_the_lines_heard(isolated_db, monkeypatch, tmp_path):
    """Cancel lands while line 2 is being heard: the new source text of lines 1
    and 2 is saved, nothing is translated after the Cancel so every line stays
    flagged (the two with new source text and old English as source_changed),
    and the job ends cancelled."""
    job_id = "test_fixflag_cancel_mid"
    did, lines, audio_path = _three_flagged(isolated_db, tmp_path, job_id)
    monkeypatch.setattr(gpu_process_job, "run_in_child", run_in_child_inline)
    monkeypatch.setattr(audio_extract, "extract_audio_slice", lambda *a, **k: None)
    heard = []

    def hear(*a, **k):
        heard.append(1)
        if len(heard) == 2:
            background_jobs.request_cancel(job_id)
        return [{"start": 0.0, "end": 1.0, "text": f"new{len(heard)}"}]
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", hear)
    with pytest.raises(background_jobs.JobCancelled):
        run_fix_flagged_lines_job(job_id, did, lines, audio_path, "medium", False, "zh",
                                  FakeFixEngine(), "claude")
    loaded = isolated_db.load_lines(did)
    assert [ln["zh"] for ln in loaded] == ["new1", "new2", "old2"]
    assert [ln["flag"] for ln in loaded] == ["source_changed", "source_changed", "mistranslation"]
    assert [ln["en"] for ln in loaded] == ["old en0", "old en1", "old en2"]
    _clear(job_id)


def test_fix_flagged_timeout_mid_hearing_keeps_the_lines_heard(isolated_db, monkeypatch, tmp_path):
    job_id = "test_fixflag_timeout_mid"
    did, lines, audio_path = _three_flagged(isolated_db, tmp_path, job_id)

    def times_out_after_one(jid, body, args, *, timeout_s, on_item=None, **kw):
        on_item({"idx": 0, "text": "new0"})
        raise gpu_process_job.ChildFailed(gpu_process_job.TIMEOUT_MESSAGE)
    monkeypatch.setattr(gpu_process_job, "run_in_child", times_out_after_one)
    run_fix_flagged_lines_job(job_id, did, lines, audio_path, "medium", False, "zh",
                              FakeFixEngine(), "claude")
    loaded = isolated_db.load_lines(did)
    assert [ln["zh"] for ln in loaded] == ["new0", "old1", "old2"]
    assert [ln["flag"] for ln in loaded] == [None, "mistranslation", "mistranslation"]
    result = background_jobs.get_status(job_id)["result"]
    assert result["fixed_count"] == 1 and result["total_flagged"] == 3
    assert gpu_process_job.TIMEOUT_MESSAGE in result["errors"]
    _clear(job_id)


def test_fix_flagged_gpu_worker_crash_hears_the_rest_on_the_cpu(isolated_db, monkeypatch,
                                                                tmp_path):
    job_id = "test_fixflag_gpu_crash"
    did, lines, audio_path = _three_flagged(isolated_db, tmp_path, job_id)
    seen = []

    def crashes_on_gpu(jid, body, args, *, timeout_s, on_item=None, **kw):
        windows, settings = args[1], args[2]
        seen.append(([w[0] for w in windows], settings["use_gpu"]))
        if settings["use_gpu"]:
            on_item({"idx": 0, "text": "new0"})
            raise gpu_process_job.ChildCrashed(job_runner.WORKER_LOST_MESSAGE, 3221225477)
        for idx, _start, _end in windows:
            on_item({"idx": idx, "text": f"new{idx}"})
        return {}
    monkeypatch.setattr(gpu_process_job, "run_in_child", crashes_on_gpu)
    run_fix_flagged_lines_job(job_id, did, lines, audio_path, "medium", True, "zh",
                              FakeFixEngine(), "claude")
    assert seen == [([0, 1, 2], True), ([1, 2], False)]
    assert [ln["zh"] for ln in isolated_db.load_lines(did)] == ["new0", "new1", "new2"]
    result = background_jobs.get_status(job_id)["result"]
    assert result["fixed_count"] == 3 and not result["errors"]
    _clear(job_id)


def test_hear_flagged_worker_hides_the_ffmpeg_command_line(monkeypatch, tmp_path):
    import subprocess

    def cut_fails(*a, **k):
        raise subprocess.CalledProcessError(1, ["ffmpeg", "-i", "/secret/dir/audio.wav"])
    monkeypatch.setattr(audio_extract, "extract_audio_slice", cut_fails)
    sent = []

    class Sink:
        def put(self, item):
            sent.append(item)
    fixflag_transcribe.hear_flagged_worker("/secret/dir/audio.wav", [(0, 0.0, 1.0)], {},
                                           str(tmp_path), Sink())
    entry = next(i[1] for i in sent if i[0] == "item")
    assert "/secret" not in entry["error"] and "ffmpeg" not in entry["error"]


def test_fix_flagged_job_skips_retranscription_with_no_audio(isolated_db, monkeypatch):
    """Novel narration has no audio to re-transcribe -- only re-translation
    should run, on the line's existing zh text."""
    job_id = "test_fixflag_noaudio"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0.0, end=1.0, zh="画蛇添足", en="old translation",
                   flag="mistranslation", flag_note="check this")]
    isolated_db.save_lines(did, lines)

    engine = FakeFixEngine(translations={"画蛇添足": "Gilding the lily"})
    run_fix_flagged_lines_job(job_id, did, lines, None, "medium", False, "zh", engine, "claude")

    loaded = isolated_db.load_lines(did)
    assert loaded[0]["zh"] == "画蛇添足"  # unchanged -- nothing to re-transcribe
    assert loaded[0]["en"] == "Gilding the lily"
    assert loaded[0]["flag"] is None
    _clear(job_id)


def test_fix_flagged_job_stops_on_cancel_and_keeps_fixed_lines(isolated_db, monkeypatch):
    """Cancel lands between batches: the lines already fixed are saved, the rest stay flagged."""
    monkeypatch.setattr(fixflag_translate, "BATCH_SIZE", 1)
    job_id = "test_fixflag_cancel"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=i, start=float(i), end=i + 1.0, zh=zh, en="old", flag="mistranslation",
                  flag_note="check") for i, zh in enumerate(["一", "二", "三"])]
    isolated_db.save_lines(did, lines)

    class CancelAfterFirst(FakeFixEngine):
        def translate_batch(self, zh_lines, context):
            out = super().translate_batch(zh_lines, context)
            job_table._jobs[job_id]["cancel_requested"] = True
            return out

    engine = CancelAfterFirst(translations={"一": "one", "二": "two", "三": "three"})
    with pytest.raises(background_jobs.JobCancelled):
        run_fix_flagged_lines_job(job_id, did, lines, None, "medium", False, "zh", engine, "claude")

    loaded = isolated_db.load_lines(did)
    assert [ln["en"] for ln in loaded] == ["one", "old", "old"]
    assert [ln["flag"] for ln in loaded] == [None, "mistranslation", "mistranslation"]
    _clear(job_id)


def test_fix_flagged_job_leaves_flag_set_when_translation_fails(isolated_db):
    """A failed re-translation must not silently lose the flag -- the line
    stays flagged so it isn't mistaken for resolved."""
    job_id = "test_fixflag_fail"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0.0, end=1.0, zh="你好", en="old",
                   flag="mistranslation", flag_note="check")]
    isolated_db.save_lines(did, lines)

    engine = FakeFixEngine(fail_for={"你好"})
    run_fix_flagged_lines_job(job_id, did, lines, None, "medium", False, "zh", engine, "claude")

    loaded = isolated_db.load_lines(did)
    assert loaded[0]["flag"] == "mistranslation"
    assert loaded[0]["en"] == "old"
    result = background_jobs.get_status(job_id)["result"]
    assert result == {"fixed_count": 0, "total_flagged": 1,
                       "errors": ["line 1 translation: translation API down"],
                       "cap_reached": None}
    _clear(job_id)


def test_fix_flagged_job_ignores_unflagged_lines(isolated_db):
    job_id = "test_fixflag_unflagged"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0.0, end=1.0, zh="没有问题", en="No problem.", flag=None)]
    isolated_db.save_lines(did, lines)

    engine = FakeFixEngine()
    run_fix_flagged_lines_job(job_id, did, lines, None, "medium", False, "zh", engine, "claude")

    loaded = isolated_db.load_lines(did)
    assert loaded[0]["en"] == "No problem."  # untouched
    result = background_jobs.get_status(job_id)["result"]
    assert result == {"fixed_count": 0, "total_flagged": 0, "errors": [], "cap_reached": None}
    _clear(job_id)


def test_fix_flagged_job_stops_at_the_cost_cap_and_keeps_finished_lines(isolated_db, monkeypatch):
    """Step 25w Bug 3: "Fix flagged lines in bulk" called engine.translate_batch
    directly with no cost_cap_usd parameter, no resolve_cost_cap call, and no
    spend accumulation checked against any cap anywhere -- confirmed real: a
    drama with many flagged lines, fixed repeatedly, had completely unbounded
    spend regardless of the configured monthly cap. cost_cap_usd now stops the
    loop cleanly, the same "every finished line kept" contract
    translate_lines_with_engine already has."""
    monkeypatch.setattr(fixflag_translate, "BATCH_SIZE", 1)
    job_id = "test_fixflag_cap"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=i, start=float(i), end=i + 1.0, zh=f"句{i}", en="old",
                   flag="mistranslation", flag_note="check")
             for i in range(5)]
    isolated_db.save_lines(did, lines)

    engine = _CostedFixEngine()
    # $0.20/line -- stops partway through 5 lines, not all-or-nothing.
    run_fix_flagged_lines_job(job_id, did, lines, None, "medium", False, "zh", engine, "claude",
                              cost_cap_usd=0.5)

    assert engine.calls == 3  # 0.2, 0.4 (continues), 0.6 (crosses the cap, stops)
    loaded = isolated_db.load_lines(did)
    assert sum(1 for r in loaded if r["flag"] is None) == 3  # fixed lines cleared
    assert sum(1 for r in loaded if r["flag"] == "mistranslation") == 2  # left for next time
    result = background_jobs.get_status(job_id)["result"]
    assert result["fixed_count"] == 3
    assert result["total_flagged"] == 5
    assert result["cap_reached"] == pytest.approx(0.6)
    _clear(job_id)


def test_fix_flagged_job_with_no_cap_processes_every_flagged_line(isolated_db, monkeypatch):
    monkeypatch.setattr(fixflag_translate, "BATCH_SIZE", 1)
    """No cost_cap_usd (the default) must behave exactly as before this
    step -- no cap, no stopping partway through."""
    job_id = "test_fixflag_nocap"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=i, start=float(i), end=i + 1.0, zh=f"句{i}", en="old",
                   flag="mistranslation", flag_note="check")
             for i in range(5)]
    isolated_db.save_lines(did, lines)

    engine = _CostedFixEngine()
    run_fix_flagged_lines_job(job_id, did, lines, None, "medium", False, "zh", engine, "claude")

    assert engine.calls == 5
    result = background_jobs.get_status(job_id)["result"]
    assert result["fixed_count"] == 5
    assert result["cap_reached"] is None
    _clear(job_id)


def test_fix_flagged_job_keeps_earlier_fixes_when_a_later_line_crashes(isolated_db, monkeypatch, tmp_path):
    """Step 25d item 3: the re-transcription call used to sit in a bare
    try/finally with no `except` -- a real exception there (e.g. a
    model-download failure partway through) escaped the whole loop, and
    since db.save_lines only ran once at the very end, that lost every
    line already fixed before the crash, not just the one that failed."""
    monkeypatch.setattr(fixflag_translate, "BATCH_SIZE", 1)
    job_id = "test_fixflag_partial_crash"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [
        Line(idx=0, start=0.0, end=1.0, zh="stale zero", en="old zero",
             flag="ambiguous_reference", flag_note="check"),
        Line(idx=1, start=1.0, end=2.0, zh="stale one", en="old one",
             flag="ambiguous_reference", flag_note="check"),
    ]
    isolated_db.save_lines(did, lines)

    audio_path = str(tmp_path / "audio.wav")
    with open(audio_path, "wb") as f:
        f.write(b"x")

    monkeypatch.setattr(gpu_process_job, "run_in_child", run_in_child_inline)
    # wt.core_module was the plain `core` module; patched directly now.
    monkeypatch.setattr(audio_extract, "extract_audio_slice", lambda *a, **k: None)

    heard = []

    def _fake_transcribe(slice_path, **kwargs):
        heard.append(slice_path)
        if len(heard) == 2:
            raise RuntimeError("model download failed partway through")
        return [{"start": 0.0, "end": 1.0, "text": "重新转录"}]

    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", _fake_transcribe)

    # Line 1's own translation would otherwise still succeed against its
    # stale (un-re-transcribed) text and clear its flag -- failing that
    # too keeps this test focused on line 0's fix surviving line 1's crash.
    engine = FakeFixEngine(translations={"重新转录": "Re-transcribed."}, fail_for={"stale one"})
    run_fix_flagged_lines_job(job_id, did, lines, audio_path, "medium", False, "zh",
                               engine, "claude")

    loaded = isolated_db.load_lines(did)
    assert loaded[0]["zh"] == "重新转录"
    assert loaded[0]["en"] == "Re-transcribed."
    assert loaded[0]["flag"] is None
    # Line 1's own fix failed, but it must not have taken line 0's fix
    # down with it.
    assert loaded[1]["zh"] == "stale one"
    assert loaded[1]["flag"] == "ambiguous_reference"
    result = background_jobs.get_status(job_id)["result"]
    assert result["fixed_count"] == 1
    assert result["total_flagged"] == 2
    assert any("model download failed" in e for e in result["errors"])
    assert any("translation API down" in e for e in result["errors"])
    _clear(job_id)


def test_translate_job_resolves_named_characters_for_the_engine(isolated_db, monkeypatch):
    """Regression coverage for a real audit finding: the translator never
    got told who was speaking a line at all, which drives correct
    pronouns/honorifics/register -- run_translate_job now resolves each
    speaker's name from the characters table and threads it through."""
    job_id = "test_translate_speakers"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    isolated_db.upsert_character(did, "SPEAKER_00", character_name="Xiaoling")
    lines = [Line(idx=0, start=0, end=1, zh="你好", speaker="SPEAKER_00")]

    seen = {}
    def fake_translate(lines, engine, **kwargs):
        seen["character_names"] = kwargs.get("character_names")
        return lines, []
    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", fake_translate)

    run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, False, "en-US",
                       None, "", "claude", "audio_drama")

    assert seen["character_names"] == {"SPEAKER_00": "Xiaoling"}
    _clear(job_id)


def test_a_cancelled_translate_run_ends_cancelled_with_its_real_progress(isolated_db, monkeypatch):
    """Cancel stops the run between batches; the job must not then read as
    done at 100% with "Finished." (the bell and Jobs said Done)."""
    from jobs import job_results
    job_id = "test_translate_cancelled"
    _clear(job_id)
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="你好"), Line(idx=1, start=1, end=2, zh="再见")]

    def fake_translate(lines, engine, **kwargs):
        kwargs["detail_cb"](0.5, "Batch 1 of 2")
        background_jobs.request_cancel(job_id)
        assert kwargs["cancel_check_cb"]()
        return lines, []
    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", fake_translate)

    assert job_launch.start_job(
        job_id, run_translate_job, job_id, did, lines, object(), {"id": did}, "", None, False,
        "en-US", None, "", "claude", "audio_drama")
    assert job_runner.wait_for_job_threads(10)
    job = background_jobs.get_status(job_id)
    assert job["status"] == "cancelled"
    assert job["progress"] == 0.5
    assert job["message"] == job_runner.CANCELLED_MESSAGE
    assert job["result"]["errors"] == []
    outcome, _message = job_results.derive_outcome(
        job["status"], job.get("error"), job_results.project_result(job["result"]))
    assert outcome == "cancelled"
    _clear(job_id)


def test_translate_job_omits_speakers_with_no_name_set(isolated_db, monkeypatch):
    job_id = "test_translate_no_speakers"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    isolated_db.upsert_character(did, "SPEAKER_00")  # no character_name set
    lines = [Line(idx=0, start=0, end=1, zh="你好", speaker="SPEAKER_00")]

    seen = {}
    def fake_translate(lines, engine, **kwargs):
        seen["character_names"] = kwargs.get("character_names")
        return lines, []
    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", fake_translate)

    run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, False, "en-US",
                       None, "", "claude", "audio_drama")

    assert seen["character_names"] == {}
    _clear(job_id)


def test_translate_job_sends_a_standalone_dramas_per_drama_pronouns(isolated_db, monkeypatch):
    """Step 1e: a drama with no series had no way to set pronouns at all;
    they now live on the per-drama characters row and reach the prompt."""
    job_id = "test_translate_standalone_pronouns"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Standalone")
    isolated_db.upsert_character(did, "SPEAKER_00", character_name="Xiaoling", pronouns="they/them")
    lines = [Line(idx=0, start=0, end=1, zh="你好", speaker="SPEAKER_00")]

    seen = {}
    def fake_translate(lines, engine, **kwargs):
        seen["character_names"] = kwargs.get("character_names")
        return lines, []
    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", fake_translate)

    run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, False, "en-US",
                       None, "", "claude", "audio_drama")

    assert seen["character_names"] == {"SPEAKER_00": "Xiaoling (they/them)"}
    _clear(job_id)


def test_a_force_retranslate_counts_lines_whose_english_came_out_the_same(isolated_db, monkeypatch):
    job_id = "test_translate_counts_retranslated"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                               "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="你好", en="Hello"),
             Line(idx=1, start=1, end=2, zh="再见", en="Bye")]
    isolated_db.save_lines(did, lines)
    lines = isolated_db.load_line_objects(did)
    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine",
                        lambda lines, engine, **kw: (lines, []))

    run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, True, "en-US",
                      None, "", "claude", "audio_drama")

    assert job_table._jobs[job_id]["result"]["translated_count"] == 2
    _clear(job_id)


def test_translate_job_result_counts_the_lines_it_wrote_so_a_dead_run_reads_failed(isolated_db, monkeypatch):
    from jobs import job_results
    job_id = "test_translate_counts_written"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                               "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0, end=1, zh="你好"), Line(idx=1, start=1, end=2, zh="再见")]
    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine",
                        lambda lines, engine, **kw: (lines, ["batch 1: provider down"]))

    run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, False, "en-US",
                      None, "", "claude", "audio_drama")

    result = job_table._jobs[job_id]["result"]
    assert result["translated_count"] == 0
    outcome, _msg = job_results.derive_outcome("done", None, job_results.project_result(result))
    assert outcome == "failed"
    _clear(job_id)


def test_a_cancel_during_the_source_match_check_ends_cancelled_with_the_translation_saved(isolated_db, monkeypatch):
    from services import settings_service, workspace_job_service
    job_id = "test_translate_cancel_in_check"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                               "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    isolated_db.save_lines(did, [Line(idx=0, start=0, end=1, zh="你好世界"), Line(idx=1, start=1, end=2, zh="再见了朋友")])
    lines = isolated_db.load_line_objects(did)

    def translate(lines, engine, save_cb=None, **kw):
        for ln in lines:
            ln.en = "Hello"
        save_cb(lines)
        return lines, []

    def embedder(should_stop=None, on_progress=None):
        def embed(texts):
            on_progress(0, len(texts))
            job_table._jobs[job_id]["cancel_requested"] = True  # pressed while the check runs
            assert should_stop()
            return None
        return embed

    monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", translate)
    monkeypatch.setattr(settings_service, "alignment_embedder", embedder)
    with pytest.raises(background_jobs.JobCancelled):
        run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, False, "en-US",
                          None, "", "claude", "audio_drama")
    assert job_table._jobs[job_id]["stop_message"] == workspace_job_service.CHECK_STOPPED_MESSAGE
    assert [ln.en for ln in isolated_db.load_line_objects(did)] == ["Hello", "Hello"]
    assert isolated_db.list_translation_versions(did)  # the finished translation keeps its version
    _clear(job_id)


class TestFreeEngineVersionLabelling:
    """Step 1d item 5: a translation version made with a free engine (or
    a free-tier Gemini key) is marked [testing: <engine>] in its label,
    so switching between versions later shows which ones aren't real
    translations at a glance."""

    def _run(self, isolated_db, monkeypatch, job_id, engine, engine_choice):
        _clear(job_id)
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                          "error": None, "cancel_requested": False, "result": None}
        did = isolated_db.create_drama(title_en="Test")
        lines = [Line(idx=0, start=0, end=1, zh="你好")]
        monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine",
                             lambda lines, engine, **kwargs: (lines, []))
        run_translate_job(job_id, did, lines, engine, {"id": did}, "", None, False, "en-US",
                           None, "", engine_choice, "audio_drama")
        return isolated_db.list_translation_versions(did)[0]

    def test_test_offline_version_is_labelled(self, isolated_db, monkeypatch):
        version = self._run(isolated_db, monkeypatch, "test_free_label_offline",
                             fake_engine.FakeEngine(), "fake")
        assert version["label"].startswith("[testing: fake]")
        _clear("test_free_label_offline")

    def test_free_engine_version_is_labelled(self, isolated_db, monkeypatch, free_engine):
        version = self._run(isolated_db, monkeypatch, "test_free_label_echo", object(), free_engine)
        assert version["label"].startswith(f"[testing: {free_engine}]")
        _clear("test_free_label_echo")

    def test_ollama_version_is_not_labelled_because_it_is_billed(self, isolated_db, monkeypatch):
        version = self._run(isolated_db, monkeypatch, "test_free_label_ollama",
                             local.OllamaEngine(), "ollama")
        assert not version["label"].startswith("[testing:")
        _clear("test_free_label_ollama")

    def test_claude_version_is_not_labelled(self, isolated_db, monkeypatch):
        version = self._run(isolated_db, monkeypatch, "test_free_label_claude",
                             object(), "claude")
        assert not version["label"].startswith("[testing:")
        _clear("test_free_label_claude")

    def test_paid_gemini_version_is_not_labelled(self, isolated_db, monkeypatch):
        engine = engine_gemini.GeminiEngine("fake-key", free_tier=False)
        version = self._run(isolated_db, monkeypatch, "test_free_label_gemini_paid",
                             engine, "gemini")
        assert not version["label"].startswith("[testing:")
        _clear("test_free_label_gemini_paid")

    def test_free_tier_gemini_version_is_labelled(self, isolated_db, monkeypatch):
        # gemini itself isn't in FREE_ENGINES -- this only labels because
        # the engine instance was constructed with free_tier=True.
        engine = engine_gemini.GeminiEngine("fake-key", free_tier=True)
        version = self._run(isolated_db, monkeypatch, "test_free_label_gemini_free",
                             engine, "gemini")
        assert version["label"].startswith("[testing: gemini]")
        _clear("test_free_label_gemini_free")


class TestContextAheadAndBatchSizeSliders:
    """Step 32: look-ahead context and batch size, previously hardcoded
    (translate_lines_with_engine's own defaults, context_window_ahead=3,
    batch_size=20), are now adjustable sliders next to the existing
    look-back one -- and a novel-narration drama pre-selects higher
    starting values than an audio drama, though the user can still move
    any of them."""

    def test_run_translate_job_forwards_both_to_translate_lines_with_engine(
            self, isolated_db, monkeypatch):
        """Unit-level check of the wiring inside run_translate_job itself,
        independent of the UI -- the same shape as the existing
        character_names tests just above."""
        job_id = "test_translate_context_ahead_batch_size"
        _clear(job_id)
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                          "error": None, "cancel_requested": False, "result": None}
        did = isolated_db.create_drama(title_en="Test")
        lines = [Line(idx=0, start=0, end=1, zh="你好")]

        seen = {}
        def fake_translate(lines, engine, **kwargs):
            seen["context_window_ahead"] = kwargs.get("context_window_ahead")
            seen["batch_size"] = kwargs.get("batch_size")
            return lines, []
        monkeypatch.setattr(translate_pipeline, "translate_lines_with_engine", fake_translate)

        run_translate_job(job_id, did, lines, object(), {"id": did}, "", None, False, "en-US",
                          None, "", "claude", "audio_drama", context_window_ahead=8, batch_size=25)

        assert seen == {"context_window_ahead": 8, "batch_size": 25}
        _clear(job_id)


class TestSpendingCapJob:
    """Step 9 exit condition: a job stops at the cap and keeps its
    finished lines."""

    def test_job_stops_at_the_cap_and_keeps_its_finished_lines(self, isolated_db):
        job_id = "test_translate_cap"
        _clear(job_id)
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                          "error": None, "cancel_requested": False, "result": None}
        did = isolated_db.create_drama(title_en="Test")
        # 45 lines -> batches of 20, 20, 5 at $2.00 each; a $3 cap stops after
        # the first batch, because the second would be priced past the cap.
        isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=f"句{i}") for i in range(45)])
        lines = isolated_db.load_line_objects(did)

        run_translate_job(job_id, did, lines, _CapPricedEngine(), {"id": did}, "", None, False,
                          "en-US", None, "", "claude", "audio_drama", cost_cap_usd=3.0)

        result = background_jobs.get_status(job_id)["result"]
        assert result["cap_reached"] == pytest.approx(2.0)
        saved = isolated_db.load_lines(did)
        assert all(r["en"] == f"EN:句{i}" for i, r in enumerate(saved[:20]))
        assert all(not r["en"] for r in saved[20:])
        assert isolated_db.get_usage_summary(did)["estimated_cost_usd"] == pytest.approx(2.0)
        _clear(job_id)

    def test_a_cap_too_small_for_the_first_batch_stops_at_the_cap_not_failed(self, isolated_db):
        from jobs import job_results
        job_id = "test_translate_cap_first_batch"
        _clear(job_id)
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                   "error": None, "cancel_requested": False, "result": None}
        did = isolated_db.create_drama(title_en="Test")
        isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=f"句{i}") for i in range(45)])

        run_translate_job(job_id, did, isolated_db.load_line_objects(did), _CapPricedEngine(),
                          {"id": did}, "", None, False, "en-US", None, "", "claude", "audio_drama",
                          cost_cap_usd=0.0000001)

        result = background_jobs.get_status(job_id)["result"]
        assert result["cap_reached"] == 0.0 and result["errors"] == []
        assert all(not r["en"] for r in isolated_db.load_lines(did))
        outcome, message = job_results.derive_outcome("done", None, result)
        assert outcome == "partial" and message.startswith("Stopped at the spending cap")
        _clear(job_id)

    def test_job_stops_when_the_logged_month_spend_crosses_the_monthly_cap(
            self, isolated_db, monkeypatch):
        """No cap at launch (cost_cap_usd None): the cap is set, and the month's
        spend reaches it, while the run is going."""
        from services import settings_service
        job_id = "test_translate_month_cap"
        _clear(job_id)
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                   "error": None, "cancel_requested": False, "result": None}
        did = isolated_db.create_drama(title_en="Test")
        isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=f"句{i}") for i in range(45)])
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda *a, **k: 3.0)

        run_translate_job(job_id, did, isolated_db.load_line_objects(did), _CapPricedEngine(),
                          {"id": did}, "", None, False, "en-US", None, "", "claude", "audio_drama")

        saved = isolated_db.load_lines(did)
        assert all(r["en"] for r in saved[:20]) and all(not r["en"] for r in saved[20:])
        _clear(job_id)

    def test_a_free_engine_ignores_the_monthly_cap(self, isolated_db, monkeypatch, free_engine):
        from services import settings_service
        job_id = "test_translate_free_month_cap"
        _clear(job_id)
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                   "error": None, "cancel_requested": False, "result": None}
        did = isolated_db.create_drama(title_en="Test")
        isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=f"句{i}") for i in range(45)])
        isolated_db.log_usage(None, "claude", "claude-sonnet-5", "seed", 0, 0, 9.0)
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda *a, **k: 1.0)

        run_translate_job(job_id, did, isolated_db.load_line_objects(did), _CapPricedEngine(),
                          {"id": did}, "", None, False, "en-US", None, "", free_engine, "audio_drama")

        assert all(r["en"] for r in isolated_db.load_lines(did))
        _clear(job_id)

    def test_no_cap_reports_no_stop(self, isolated_db):
        job_id = "test_translate_nocap"
        _clear(job_id)
        job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                          "error": None, "cancel_requested": False, "result": None}
        did = isolated_db.create_drama(title_en="Test")
        isolated_db.save_lines(did, [Line(idx=0, start=0, end=1, zh="你好")])
        run_translate_job(job_id, did, isolated_db.load_line_objects(did), _CapPricedEngine(),
                          {"id": did}, "", None, False, "en-US", None, "", "claude", "audio_drama")
        assert background_jobs.get_status(job_id)["result"]["cap_reached"] is None
        _clear(job_id)


class TestMusicMediaType:
    """Step 89: add music alongside the existing anime/asmr entries."""

    def test_music_is_a_media_type_option(self):
        # Repointed to the service copy of the list (Streamlit retirement).
        from services import drama_service
        assert "music" in drama_service.MEDIA_TYPE_OPTIONS


class TestWorkspaceStageIndex:
    """Regression coverage for Step 14 (Workspace shell rebuild): the
    project header's pipeline-progress stepper needs a real stage index
    computed from the drama's actual state, not a guess -- this is the
    function that computes it."""

    STAGES = ["Source", "Transcript", "Diarize", "Translate", "Review", "Dub", "Export"]

    def test_brand_new_drama_with_no_source_content_is_still_on_source(self, tmp_path):
        # A drama that's just been created (content_mode picked, nothing
        # uploaded yet) hasn't finished Source -- it shouldn't jump straight
        # to Transcript just because it also has no lines yet.
        idx = _compute_workspace_stage_index({"content_mode": "audio_drama"}, None, str(tmp_path))
        assert idx == 0

    def test_source_uploaded_but_not_yet_transcribed_is_on_transcript(self, tmp_path):
        idx = _compute_workspace_stage_index(
            {"content_mode": "audio_drama", "audio_filename": "audio.mp3"}, None, str(tmp_path))
        assert idx == 1

    def test_novel_narration_with_no_saved_novel_text_is_still_on_source(self, tmp_path):
        idx = _compute_workspace_stage_index(
            {"content_mode": "novel_narration"}, None, str(tmp_path))
        assert idx == 0

    def test_novel_narration_with_saved_novel_text_is_on_transcript(self, tmp_path):
        (tmp_path / "novel_narration_source.txt").write_text("some text")
        idx = _compute_workspace_stage_index(
            {"content_mode": "novel_narration"}, None, str(tmp_path))
        assert idx == 1

    def test_lines_with_no_speaker_yet_is_on_diarize(self, tmp_path):
        lines = [Line(idx=0, start=0, end=1, zh="你好", en="", speaker=None)]
        idx = _compute_workspace_stage_index({"content_mode": "audio_drama"}, lines, str(tmp_path))
        assert idx == 2

    def test_novel_narration_has_no_diarize_stage(self, tmp_path):
        # No audio to diarize -- speaker attribution is the translation
        # LLM's job, not a separate stage, so an unset speaker shouldn't
        # hold the stepper at Diarize the way it does for audio content.
        lines = [Line(idx=0, start=0, end=1, zh="你好", en="", speaker=None)]
        idx = _compute_workspace_stage_index({"content_mode": "novel_narration"}, lines, str(tmp_path))
        assert idx == 3

    def test_fully_translated_not_yet_dubbed_or_exported_is_on_review(self, tmp_path):
        lines = [Line(idx=0, start=0, end=1, zh="你好", en="Hello", speaker="A")]
        idx = _compute_workspace_stage_index({"content_mode": "audio_drama"}, lines, str(tmp_path))
        assert idx == 4

    def test_dub_track_on_disk_moves_to_export(self, tmp_path):
        (tmp_path / "dub_track.wav").write_bytes(b"")
        lines = [Line(idx=0, start=0, end=1, zh="你好", en="Hello", speaker="A")]
        idx = _compute_workspace_stage_index({"content_mode": "audio_drama"}, lines, str(tmp_path))
        assert idx == 6

    def test_exported_with_no_persisted_speaker_still_shows_export_not_diarize(self, tmp_path):
        # Step 45: a real reported drama had fully translated lines and was
        # marked exported, but no line ever had a `speaker` value persisted
        # (diarization was skipped, or its result never saved) -- the old
        # check order treated "no speaker on any line" as unconditionally
        # meaning Diarize is current, even though translation/export had
        # clearly moved well past that. Export/dub now outrank Diarize.
        lines = [Line(idx=0, start=0, end=1, zh="你好", en="Hello", speaker=None),
                 Line(idx=1, start=1, end=2, zh="再见", en="Goodbye", speaker=None)]
        idx = _compute_workspace_stage_index(
            {"content_mode": "audio_drama", "status": "exported"}, lines, str(tmp_path))
        assert idx == 6

    def test_fully_translated_with_no_persisted_speaker_shows_review_not_diarize(self, tmp_path):
        # Same missing-speaker shape as above, but not yet exported/dubbed --
        # translation being fully done should still take the stepper past
        # Diarize to Review, not leave it stuck reporting Diarize forever.
        lines = [Line(idx=0, start=0, end=1, zh="你好", en="Hello", speaker=None)]
        idx = _compute_workspace_stage_index({"content_mode": "audio_drama"}, lines, str(tmp_path))
        assert idx == 4


def test_fix_flagged_hears_each_line_with_the_titles_saved_decoding(isolated_db, tmp_path, monkeypatch):
    did = isolated_db.create_drama(title_en="D", source_language="zh", beam_size=9,
                                   min_silence_ms=700, whisper_repeat_guard=1,
                                   sensitivity_preset="sensitive", whisper_fast_mode=1)
    lines = [Line(idx=0, start=0.0, end=1.0, zh="old", en="old", flag="ambiguous_reference",
                  flag_note="unclear")]
    isolated_db.save_lines(did, lines)
    audio_path = str(tmp_path / "audio.wav")
    with open(audio_path, "wb") as f:
        f.write(b"x")
    seen = {}
    monkeypatch.setattr(gpu_process_job, "run_in_child", run_in_child_inline)
    monkeypatch.setattr(audio_extract, "extract_audio_slice", lambda *a, **k: None)
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                        lambda *a, **k: seen.update(k) or [{"start": 0.0, "end": 1.0, "text": "新"}])
    job_id = f"fix_decode_{did}"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                                      "error": None, "cancel_requested": False, "result": None}
    run_fix_flagged_lines_job(job_id, did, lines, audio_path, "medium", False, "zh",
                              FakeFixEngine(translations={"新": "New"}), "claude")
    assert seen["beam_size"] == 9 and seen["min_silence_duration_ms"] == 700
    assert seen["repeat_guard"] is True and seen["sensitivity_preset"] == "sensitive"
    assert seen["fast_mode"] is True
    _clear(job_id)


def hung_fixflag_hear(audio_path, windows, settings, scratch_dir, result_queue):
    """gpu_process_job body for the real-process test: a Whisper call that never returns."""
    # Written aside and renamed in: the test polls for the marker and reads it
    # at once, so it must never see the file before the pid is in it.
    marker = os.environ["FIXFLAG_TEST_MARKER"]
    with open(marker + ".tmp", "w") as f:
        f.write(str(os.getpid()))
    os.replace(marker + ".tmp", marker)
    time.sleep(600)


def test_fix_flagged_cancel_kills_the_whisper_process_within_bounded_time(
        isolated_db, monkeypatch, tmp_path):
    marker = str(tmp_path / "started")
    monkeypatch.setenv("FIXFLAG_TEST_MARKER", marker)
    monkeypatch.setattr(fixflag_transcribe, "hear_flagged_worker", hung_fixflag_hear)
    audio_path = str(tmp_path / "audio.wav")
    with open(audio_path, "wb") as f:
        f.write(b"x")
    did = isolated_db.create_drama(title_en="Test")
    lines = [Line(idx=0, start=0.0, end=1.0, zh="旧", en="old", flag="mistranslation",
                  flag_note="check")]
    isolated_db.save_lines(did, lines)
    job_id = "fixflag_real_process"
    _clear(job_id)
    assert job_launch.start_job(
        job_id, run_fix_flagged_lines_job, job_id, did, lines, audio_path, "medium", False, "zh",
        FakeFixEngine(), "claude", gpu_touching=True)
    deadline = time.time() + 60
    while not os.path.exists(marker):
        assert time.time() < deadline, "the Whisper process never started"
        time.sleep(0.05)
    pid = int(open(marker).read())
    background_jobs.request_cancel(job_id)
    deadline = time.time() + 15
    while background_jobs.get_status(job_id)["status"] in ("running", "queued"):
        assert time.time() < deadline, "Cancel did not end the job"
        time.sleep(0.05)
    assert background_jobs.get_status(job_id)["status"] == "cancelled"
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    job_runner.wait_for_job_threads(10)
    assert isolated_db.load_lines(did)[0]["flag"] == "mistranslation"
    _clear(job_id)


def test_fix_flagged_save_keeps_a_source_edited_meanwhile(isolated_db):
    did = isolated_db.create_drama(title_en="FixSrc")
    isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=f"原{i}", en=f"old{i}",
                                      flag="mistranslation") for i in range(2)])
    lines = isolated_db.load_line_objects(did)
    lines[0].en, lines[0].flag = "new0", None
    lines[1].zh, lines[1].en, lines[1].flag = "听到的", "heard1", None
    edited = isolated_db.load_line_objects(did)
    edited[0].zh = "改过的原文"
    isolated_db.save_lines(did, edited, fields=("zh",))
    assert fixflag_transcribe.save_fixed(did, lines) == {"kept_your_edit": [lines[0].id]}
    saved = isolated_db.load_line_objects(did)
    assert (saved[0].zh, saved[0].en) == ("改过的原文", "old0")
    assert (saved[1].zh, saved[1].en) == ("听到的", "heard1")


class _FailingEngine:
    """Raises for every batch, or (first_only) for the first batch's prompt however often it is
    retried, and answers the others with an empty list."""
    supports_reference = True
    model = "fake-model"

    def __init__(self, first_only=False):
        self.client = self
        self.messages = self
        self.first_only = first_only
        self.first_prompt = None

    def create(self, model, max_tokens, messages):
        prompt = messages[0]["content"]
        self.first_prompt = self.first_prompt or prompt
        if not self.first_only or prompt == self.first_prompt:
            raise RuntimeError("engine down")
        block = type("Block", (), {"type": "text", "text": "[]"})()
        return type("Resp", (), {"content": [block]})()


def _review_result(isolated_db, job_id, run, engine, count):
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                               "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh="a", en="A") for i in range(count)])
    isolated_db.save_consistency_issues(did, [{"term": "earlier", "variants": [], "note": ""}])
    run(job_id, did, isolated_db.load_line_objects(did), engine, "claude")
    result = job_results.project_result(background_jobs.get_status(job_id)["result"])
    _clear(job_id)
    return did, job_results.derive_outcome("done", None, result)


@pytest.mark.parametrize("first_only,count,outcome", [
    (False, 2, "failed"),    # every batch
    (True, 61, "partial"),   # one of two, and the other found nothing
])
def test_consistency_engine_errors_keep_the_saved_issues(isolated_db, first_only, count, outcome):
    did, got = _review_result(isolated_db, "test_consistency_down", run_consistency_job,
                              _FailingEngine(first_only), count)
    assert [i["term"] for i in isolated_db.load_consistency_issues(did)] == ["earlier"]
    assert got[0] == outcome


@pytest.mark.parametrize("first_only,count,outcome", [(False, 2, "failed"), (True, 31, "partial")])
def test_flag_engine_errors_are_not_reported_as_finished(isolated_db, first_only, count, outcome):
    _, got = _review_result(isolated_db, "test_flag_down", run_flag_job, _FailingEngine(first_only), count)
    assert got[0] == outcome



@pytest.mark.parametrize("kept_flag", ["source_changed", "bulk_source_changed"])
def test_fix_flagged_keeps_a_hand_corrected_source_and_redoes_only_its_english(
        isolated_db, monkeypatch, tmp_path, kept_flag):
    job_id = "test_fixflag_source_changed"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                               "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    isolated_db.save_lines(did, [
        Line(idx=0, start=0.0, end=1.0, zh="手改原文", en="old en0", flag=kept_flag),
        Line(idx=1, start=1.0, end=2.0, zh="old1", en="old en1", flag="mistranslation")])
    audio_path = str(tmp_path / "audio.wav")
    with open(audio_path, "wb") as f:
        f.write(b"x")
    monkeypatch.setattr(gpu_process_job, "run_in_child", run_in_child_inline)
    monkeypatch.setattr(audio_extract, "extract_audio_slice", lambda *a, **k: None)
    heard = []
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                        lambda *a, **k: heard.append(1) or [{"start": 0.0, "end": 1.0, "text": "听到的"}])

    run_fix_flagged_lines_job(
        job_id, did, isolated_db.load_line_objects(did), audio_path, "medium", False, "zh",
        FakeFixEngine(translations={"手改原文": "Corrected.", "听到的": "Heard."}), "claude")

    saved = isolated_db.load_line_objects(did)
    assert [(ln.zh, ln.en, ln.flag) for ln in saved] == [
        ("手改原文", "Corrected.", None), ("听到的", "Heard.", None)]
    assert len(heard) == 1
    history = isolated_db.list_line_history(did)
    assert [h["label"] for h in history] == ["before Fix flagged"]
    before = isolated_db.get_line_history_snapshot(history[0]["id"])
    assert [(row["zh"], row["en"]) for row in before] == [
        ("手改原文", "old en0"), ("old1", "old en1")]
    _clear(job_id)


def test_fix_flagged_timeout_still_retranslates_source_changed_lines(
        isolated_db, monkeypatch, tmp_path):
    job_id = "test_fixflag_timeout_source_changed"
    _clear(job_id)
    job_table._jobs[job_id] = {"status": "running", "progress": 0.0, "message": "",
                               "error": None, "cancel_requested": False, "result": None}
    did = isolated_db.create_drama(title_en="Test")
    isolated_db.save_lines(did, [
        Line(idx=0, start=0.0, end=1.0, zh="手改原文", en="old en0", flag="source_changed"),
        Line(idx=1, start=1.0, end=2.0, zh="old1", en="old en1", flag="mistranslation"),
        Line(idx=2, start=2.0, end=3.0, zh="old2", en="old en2", flag="mistranslation")])
    audio_path = str(tmp_path / "audio.wav")
    with open(audio_path, "wb") as f:
        f.write(b"x")

    def times_out_after_one(jid, body, args, *, timeout_s, on_item=None, **kw):
        on_item({"idx": 1, "text": "new1"})
        raise gpu_process_job.ChildFailed(gpu_process_job.TIMEOUT_MESSAGE)
    monkeypatch.setattr(gpu_process_job, "run_in_child", times_out_after_one)

    run_fix_flagged_lines_job(
        job_id, did, isolated_db.load_line_objects(did), audio_path, "medium", False, "zh",
        FakeFixEngine(translations={"手改原文": "Corrected.", "new1": "New one."}), "claude")

    saved = isolated_db.load_line_objects(did)
    assert [ln.en for ln in saved] == ["Corrected.", "New one.", "old en2"]
    _clear(job_id)


@pytest.mark.parametrize("edit", [{"en": "My own words."}, {"flag": None}, {"reviewed": True}])
def test_fix_flagged_save_keeps_a_line_edited_unflagged_or_checked_meanwhile(isolated_db, edit):
    """A new source must not land under English, a dismissed flag or a Checked mark the run never saw."""
    did = isolated_db.create_drama(title_en="FixEn")
    isolated_db.save_lines(did, [Line(idx=0, start=0, end=1, zh="原", en="old",
                                      flag="source_changed")])
    lines = isolated_db.load_line_objects(did)
    fixflag_transcribe.use_heard_text(lines[0], "听到的")
    edited = isolated_db.load_line_objects(did)
    for name, value in edit.items():
        setattr(edited[0], name, value)
    isolated_db.save_lines(did, edited, fields=tuple(edit))

    assert fixflag_transcribe.save_fixed(did, lines) == {"kept_your_edit": [lines[0].id]}
    assert isolated_db.load_line_objects(did)[0].zh == "原"


def test_fix_flagged_takes_no_snapshot_when_it_writes_nothing(isolated_db):
    did = isolated_db.create_drama(title_en="FixNoop")
    isolated_db.save_lines(did, [Line(idx=0, start=0, end=1, zh="原", en="old",
                                      flag="source_changed")])
    assert fixflag_transcribe.save_fixed(did, isolated_db.load_line_objects(did)) == {}
    assert isolated_db.list_line_history(did) == []
