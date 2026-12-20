"""Auto-tune (transcribe_service) and glossary-from-novel (glossary_service)
service jobs. Fully mocked: no audio models, no LLM, no network."""
import os
from engine_backends import engine_registry

import pytest

import background_jobs
from jobs import job_launch, process_worker
import core
import line_alignment
import whisper_models
import whisper_transcribe
from translate import translation_guide as tguide
from glossary import glossary_extract
from services import glossary_service as gs
from services import autotune_service as at, settings_service, translate_service
from lib.errors import (ConflictError, DependencyUnavailableError,
                                     InvalidInputError, UnsupportedOperationError)
from tests.job_helpers import wait_for_job

SECRET = "sk-ant-api03-SECRETSECRETSECRETSECRET"


class _Queue:
    def __init__(self):
        self.items = []

    def put(self, item):
        self.items.append(item)


def _audio_drama(db, **fields):
    did = db.create_drama(title_en="D", audio_filename="audio.wav", **fields)
    ddir = db.drama_dir(did)
    os.makedirs(ddir, exist_ok=True)
    open(os.path.join(ddir, "audio.wav"), "wb").close()
    return did


def _fake_done(monkeypatch, job_id, result):
    real = background_jobs.get_status
    monkeypatch.setattr(background_jobs, "get_status", lambda jid: (
        {"status": "done", "result": result} if jid == job_id else real(jid)))


# ----- auto-tune -------------------------------------------------------------

class TestAutotune:
    def test_score_matches_tab_rule(self):
        segs = [{"start": 0, "end": 30, "text": "长" * 5}, {"start": 30, "end": 31, "text": " "},
                {"start": 31, "end": 32, "text": "好"}]
        r = at.score_autotune_segments(800, segs)
        assert r == {"candidate_ms": 800, "total_lines": 2,
                     "long_lines": len(line_alignment.diagnose_line_coverage(
                         [core.Line(idx=0, start=0, end=30, zh="长" * 5),
                          core.Line(idx=2, start=31, end=32, zh="好")])["long_lines"])}
        assert r["long_lines"] == 1

    def test_start_passes_drama_settings_and_worker_scores(self, isolated_db, monkeypatch):
        did = _audio_drama(isolated_db, whisper_size="small", beam_size=7)
        monkeypatch.setattr(settings_service, "resolve_key",
                            lambda k, *a: SECRET if k == "hf_token" else None)
        captured = {}
        monkeypatch.setattr(job_launch, "start_process_job",
                            lambda job_id, target, args=(), **kw: captured.update(
                                job_id=job_id, target=target, args=args, kw=kw) or True)
        out = at.start_autotune_run(did, candidates=[300, 1500])
        assert captured["kw"]["kill_whole_tree"] is True
        assert captured["kw"]["start_method"] == "spawn"
        assert out == {"job_id": f"autotune_{did}", "candidates": [300, 1500]}
        assert captured["args"][1] == "small" and captured["args"][6] == 7

        calls = []

        def fake_transcribe(path, size, **kw):
            calls.append(kw["min_silence_duration_ms"])
            if kw["min_silence_duration_ms"] == 300:
                return [{"start": 0, "end": 2, "text": "a"}, {"start": 2, "end": 4, "text": "b"}]
            return [{"start": 0, "end": 40, "text": "ab"}]
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", fake_transcribe)
        q = _Queue()
        captured["target"](*captured["args"], q)
        assert calls == [300, 1500]
        final = q.items[-1]
        assert final[0] == "ok"
        assert final[1]["best_candidate_ms"] == 300
        assert [r["candidate_ms"] for r in final[1]["results"]] == [300, 1500]
        assert SECRET not in repr(final)

    def test_worker_scores_with_the_titles_repeat_guard(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing",
                            lambda *a, **kw: seen.update(kw) or [])
        at._autotune_all_worker("a", "small", "zh", False, None, "", 5, [300], 0.5, False,
                                "normal", True, _Queue())
        assert seen["repeat_guard"] is True

    def test_start_passes_the_titles_repeat_guard(self, isolated_db, monkeypatch):
        did = _audio_drama(isolated_db, whisper_repeat_guard=1)
        captured = {}
        monkeypatch.setattr(job_launch, "start_process_job",
                            lambda job_id, target, args=(), **kw: captured.update(args=args) or True)
        at.start_autotune_run(did, candidates=[300])
        assert captured["args"][-1] is True

    @pytest.mark.parametrize("use_gpu", [True, False])
    def test_a_gpu_run_gets_one_cpu_run_after_a_native_crash(self, isolated_db, monkeypatch,
                                                             use_gpu):
        import inspect
        from tests.saved_settings import patch_setting
        did = _audio_drama(isolated_db)
        patch_setting(monkeypatch, "use_gpu", use_gpu)
        captured = {}
        monkeypatch.setattr(job_launch, "start_process_job",
                            lambda job_id, target, args=(), **kw: captured.update(
                                args=args, kw=kw) or True)
        at.start_autotune_run(did, candidates=[300])
        retry = captured["kw"]["cpu_retry_args"]
        if not use_gpu:
            assert retry is None
            return
        names = list(inspect.signature(at._autotune_all_worker).parameters)
        sent, again = dict(zip(names, captured["args"])), dict(zip(names, retry))
        assert sent.pop("use_gpu") is True and again.pop("use_gpu") is False
        assert again == sent

    def test_a_cpu_rerun_after_a_gpu_crash_finishes_saying_it_ran_on_the_cpu(
            self, isolated_db, monkeypatch):
        from jobs import crash_retry
        from jobs import job_results
        did = _audio_drama(isolated_db)
        captured = {}
        monkeypatch.setattr(job_launch, "start_process_job",
                            lambda job_id, target, args=(), **kw: captured.update(kw=kw) or True)
        at.start_autotune_run(did, candidates=[300])
        crash = crash_retry.crash_reason(3221225477)
        result = captured["kw"]["on_done"]("j", {"results": [], crash_retry.REASON_KEY: crash})
        assert crash_retry.REASON_KEY not in result and result["gpu_fallback"] == crash
        notice = whisper_models.gpu_fallback_notice("Auto-tune", crash)
        assert result["device_notice"] == notice
        # The Auto-tune panel reads it from the status.
        _fake_done(monkeypatch, f"autotune_{did}", result)
        assert at.get_autotune_status(did)["result"]["device_notice"] == notice
        assert job_results.derive_outcome(
            "done", None, job_results.project_result(result))[0] == "partial"
        # A run that never crashed keeps its result as it was.
        assert captured["kw"]["on_done"]("j", {"results": []}) == {"results": []}

    def test_refused_while_lines_split_by_sentences(self, isolated_db, monkeypatch):
        # That run uses a fixed silence, so a tuned min_silence would change nothing.
        did = _audio_drama(isolated_db, split_by_sentences=1, asr_backend_choice="whisper")
        with pytest.raises(UnsupportedOperationError, match="Split lines by sentences"):
            at.start_autotune_run(did, candidates=[300])

    def test_worker_error_is_redacted(self, monkeypatch):
        def boom(*a, **kw):
            raise RuntimeError(f"bad token {SECRET}")
        monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", boom)
        q = _Queue()
        at._autotune_all_worker("a", "small", "zh", False, SECRET, "", 5, [300], 0.5, False, "normal", False, q)
        assert q.items[-1][0] == "error" and SECRET not in repr(q.items[-1])

    def test_bad_input(self, isolated_db):
        did = _audio_drama(isolated_db)
        for bad in ([], [99], [300, 300], [True], list(range(300, 1000, 100))):
            with pytest.raises(InvalidInputError):
                at.start_autotune_run(did, candidates=bad)
        nod = isolated_db.create_drama(title_en="none")
        with pytest.raises(UnsupportedOperationError):
            at.start_autotune_run(nod)

    def test_conflict(self, isolated_db, monkeypatch):
        did = _audio_drama(isolated_db)
        monkeypatch.setattr(job_launch, "start_process_job", lambda *a, **k: False)
        with pytest.raises(ConflictError):
            at.start_autotune_run(did)

    def test_apply_is_field_scoped_and_per_drama(self, isolated_db, monkeypatch):
        did = _audio_drama(isolated_db, beam_size=8, vad_threshold=0.6)
        other = _audio_drama(isolated_db)
        isolated_db.update_drama(other, min_silence_ms=500)
        with pytest.raises(UnsupportedOperationError):
            at.apply_autotune_candidate(did, 800)
        _fake_done(monkeypatch, f"autotune_{did}", {"results": [
            {"candidate_ms": 300, "long_lines": 2, "total_lines": 9},
            {"candidate_ms": 800, "long_lines": 0, "total_lines": 12}]})
        with pytest.raises(InvalidInputError):
            at.apply_autotune_candidate(did, 1500)
        before = isolated_db.get_drama(did)
        cfg = at.apply_autotune_candidate(did, 800)
        after = isolated_db.get_drama(did)
        assert cfg["min_silence_ms"] == 800
        assert {k for k in after if after[k] != before[k]} <= {"min_silence_ms", "updated_at"}
        assert isolated_db.get_drama(other)["min_silence_ms"] == 500
        with pytest.raises(UnsupportedOperationError):  # other drama has no results
            at.apply_autotune_candidate(other, 800)

    def test_no_paid_engine(self):
        assert at.PAID_ENGINE_FUNCTIONS == ()


# ----- glossary from novel ---------------------------------------------------

class _Engine:
    supports_reference = True
    model = "fake-model"


def _novel_drama(db, orig="原文", novel="English", engine="claude"):
    sid = db.get_or_create_series("S")
    did = db.create_drama(title_en="N", series_id=sid, translation_engine=engine,
                          novel_reference_filename="novel.txt" if novel else None)
    ddir = db.drama_dir(did)
    os.makedirs(ddir, exist_ok=True)
    if orig:
        with open(os.path.join(ddir, "raw_novel_context.txt"), "w", encoding="utf-8") as f:
            f.write(orig)
    if novel:
        with open(os.path.join(ddir, "novel.txt"), "w", encoding="utf-8") as f:
            f.write(novel)
    return did, sid


@pytest.fixture
def fake_engine(monkeypatch):
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, *a: SECRET)
    built = {}
    monkeypatch.setattr(engine_registry, "get_engine",
                        lambda name, key, **kw: built.update(name=name, key=key) or _Engine())
    return built


class TestNovelGlossary:
    def test_paid_exposure(self, isolated_db):
        assert gs.PAID_ENGINE_FUNCTIONS == ("start_novel_glossary_run", "start_lines_glossary_run",
                                             "start_chapters_glossary_run", "draft_project_instructions")
        did, _ = _novel_drama(isolated_db, engine="deepseek")
        assert gs.novel_glossary_engine(did) == "deepseek"

    def test_run_pairs_sources_and_hides_key(self, isolated_db, monkeypatch, fake_engine):
        did, sid = _novel_drama(isolated_db)
        isolated_db.upsert_glossary_term(sid, "师尊", "Master")
        seen = {}

        def fake_extract(src, engine, **kw):
            seen.update(src=src, en=kw["english_translation"],
                        known=[t["term_original"] for t in kw["known_terms"]])
            kw["usage_cb"](10, 5)
            # reordered, duplicated, malformed, and a term already present
            return [{"term": "青云宗", "suggested_translation": "Qingyun Sect",
                     "category": "sect", "policy": "hybrid", "reason": "sect"},
                    {"term": 5}, "junk", {"suggested_translation": "no term"},
                    {"term": "师尊", "suggested_translation": "Teacher", "category": "title",
                     "policy": "translate", "reason": ""},
                    {"term": "沈清", "suggested_translation": "Shen Qing", "category": "bogus",
                     "policy": "bogus", "reason": ""}]
        monkeypatch.setattr(glossary_extract, "extract_glossary_from_novel", fake_extract)
        out = gs.start_novel_glossary_run(did)
        assert out == {"job_id": f"novel_glossary_{did}", "engine": "claude", "paired": True}
        assert fake_engine["key"] == SECRET and SECRET not in repr(out)
        st = wait_for_job(out["job_id"], timeout=4.0)
        assert st["status"] == "done", st.get("error")
        assert seen == {"src": "原文", "en": "English", "known": ["师尊"]}
        props = {p["term"]: p for p in st["result"]["proposals"]}
        assert set(props) == {"青云宗", "师尊", "沈清"}
        assert props["师尊"]["already_in_glossary"] and not props["青云宗"]["already_in_glossary"]
        assert props["沈清"]["category"] is None and props["沈清"]["policy"] is None
        assert SECRET not in repr(st)

    def test_style_draft_is_returned_and_not_saved(self, isolated_db, monkeypatch, fake_engine):
        did, _ = _novel_drama(isolated_db)
        seen = {}

        def fake_draft(src, engine, source_language, usage_cb=None):
            seen.update(src=src, lang=source_language)
            usage_cb(10, 5)
            return "Close third person, past tense."
        monkeypatch.setattr(tguide, "draft_novel_style_instructions", fake_draft)
        out = gs.draft_project_instructions(did)
        assert out == {"instructions": "Close third person, past tense.", "engine": "claude"}
        assert seen["src"] == "原文"
        assert not isolated_db.get_drama(did).get("project_instructions")

    def test_style_draft_needs_a_novel_and_hides_the_key(self, isolated_db, monkeypatch, fake_engine):
        nos = isolated_db.create_drama(title_en="x")
        with pytest.raises(UnsupportedOperationError, match="novel"):
            gs.draft_project_instructions(nos)
        did, _ = _novel_drama(isolated_db)

        def boom(*a, **kw):
            raise RuntimeError(f"401 for key {SECRET}")
        monkeypatch.setattr(tguide, "draft_novel_style_instructions", boom)
        with pytest.raises(RuntimeError) as err:
            gs.draft_project_instructions(did)
        assert SECRET not in str(err.value)

    def test_style_draft_prompt_asks_for_the_wishes_and_parses_json(self):
        prompts = []

        class Eng:
            supports_reference = True

        def fake_llm(engine, prompt, **kw):
            prompts.append(prompt)
            return '{"instructions": " Keep slang. "}'
        orig = tguide.call_llm_json
        tguide.call_llm_json = fake_llm
        try:
            assert tguide.draft_novel_style_instructions("她笑了。" * 50, Eng()) == "Keep slang."
        finally:
            tguide.call_llm_json = orig
        assert "no detail lost" in prompts[0] and "她笑了" in prompts[0]

    def test_style_draft_never_keeps_source_script(self):
        prompts = []

        class Eng:
            supports_reference = True

        def fake_llm(engine, prompt, **kw):
            prompts.append(prompt)
            return '{"instructions": "Keep slang. Keep 凹 literal. Use past tense."}'
        orig = tguide.call_llm_json
        tguide.call_llm_json = fake_llm
        try:
            out = tguide.draft_novel_style_instructions("她笑了。" * 50, Eng())
        finally:
            tguide.call_llm_json = orig
        assert out == "Keep slang. Use past tense."
        assert "every word of the translation is English" in prompts[0]
        assert "leave untranslated" not in prompts[0]

    def test_novel_only_is_source(self, isolated_db, monkeypatch, fake_engine):
        did, _ = _novel_drama(isolated_db, orig=None)
        seen = {}
        monkeypatch.setattr(glossary_extract, "extract_glossary_from_novel",
                            lambda src, e, **kw: seen.update(src=src, en=kw["english_translation"]) or [])
        out = gs.start_novel_glossary_run(did)
        assert out["paired"] is False
        wait_for_job(out["job_id"], timeout=4.0)
        assert seen == {"src": "English", "en": ""}

    def test_engine_error_redacted(self, isolated_db, monkeypatch, fake_engine):
        did, _ = _novel_drama(isolated_db)

        def boom(*a, **kw):
            raise RuntimeError(f"401 for key {SECRET}")
        monkeypatch.setattr(glossary_extract, "extract_glossary_from_novel", boom)
        st = wait_for_job(gs.start_novel_glossary_run(did)["job_id"], timeout=4.0)
        assert st["status"] == "error" and SECRET not in repr(st)

    def test_start_refusals(self, isolated_db, monkeypatch):
        nos = isolated_db.create_drama(title_en="x")
        # Refused for having no novel text, not for having no series.
        with pytest.raises(UnsupportedOperationError, match="novel"):
            gs.start_novel_glossary_run(nos)
        assert not isolated_db.get_drama(nos)["series_id"]   # a run only reads the glossary; applying proposals makes the series
        did, _ = _novel_drama(isolated_db, orig=None, novel=None)
        with pytest.raises(UnsupportedOperationError):
            gs.start_novel_glossary_run(did)
        did, _ = _novel_drama(isolated_db)
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda *a: None)
        with pytest.raises(DependencyUnavailableError):
            gs.start_novel_glossary_run(did)
        did2, _ = _novel_drama(isolated_db, engine="fake_mt")
        with pytest.raises(UnsupportedOperationError):
            gs.start_novel_glossary_run(did2)

    def test_apply_by_term_preserves_user_edits(self, isolated_db, monkeypatch):
        did, sid = _novel_drama(isolated_db)
        isolated_db.upsert_glossary_term(sid, "师尊", "Shizun (user)", notes="mine",
                                         enforce_exact=True)
        _fake_done(monkeypatch, f"novel_glossary_{did}", {"proposals": [
            {"term": "师尊", "suggested_translation": "Teacher", "category": "title",
             "policy": "translate", "reason": "r1", "already_in_glossary": True},
            {"term": "青云宗", "suggested_translation": "Qingyun Sect", "category": "sect",
             "policy": "hybrid", "reason": "r2", "already_in_glossary": False},
            {"term": "空", "suggested_translation": "", "category": None, "policy": None,
             "reason": "", "already_in_glossary": False}]})
        # caller's order differs from the proposal order; includes unknowns
        rep = gs.apply_novel_glossary(did, ["青云宗", "不存在", "师尊", "空", "青云宗"])
        assert rep == {"added": ["青云宗"], "overwritten": [],
                       "skipped_existing": ["师尊"], "unknown": ["不存在", "空"]}
        terms = {t["term_original"]: t for t in isolated_db.list_glossary_terms(sid)}
        assert terms["师尊"]["term_translation"] == "Shizun (user)"
        assert terms["青云宗"]["term_translation"] == "Qingyun Sect"
        assert terms["青云宗"]["notes"] == "r2"

        rep = gs.apply_novel_glossary(did, ["师尊"], overwrite_existing=True)
        assert rep["overwritten"] == ["师尊"]
        t = {t["term_original"]: t for t in isolated_db.list_glossary_terms(sid)}["师尊"]
        assert t["term_translation"] == "Teacher" and t["enforce_exact"]

    def test_overwrite_keeps_a_users_pronoun_note_when_the_scan_found_no_evidence(
            self, isolated_db, monkeypatch):
        did, sid = _novel_drama(isolated_db)
        isolated_db.upsert_glossary_term(sid, "师尊", "Shizun", notes="she/her, my teacher")
        isolated_db.upsert_glossary_term(sid, "青云宗", "Sect", notes="a sect")
        _fake_done(monkeypatch, f"novel_glossary_{did}", {"proposals": [
            {"term": "师尊", "suggested_translation": "Teacher", "category": "title",
             "policy": "translate", "reason": "unclear", "already_in_glossary": True},
            {"term": "青云宗", "suggested_translation": "Qingyun Sect", "category": "sect",
             "policy": "hybrid", "reason": "unclear, a sect", "already_in_glossary": True}]})
        gs.apply_novel_glossary(did, ["师尊", "青云宗"], overwrite_existing=True)
        notes = {t["term_original"]: t["notes"] for t in isolated_db.list_glossary_terms(sid)}
        assert notes["师尊"] == "she/her, my teacher"
        assert notes["青云宗"] == "unclear, a sect"

    def test_run_id_names_each_run_and_a_stale_apply_writes_nothing(
            self, isolated_db, monkeypatch, fake_engine):
        """Another tab re-ran the extraction: an apply of the run the user
        reviewed is refused (ConflictError) and nothing is written."""
        did, sid = _novel_drama(isolated_db)
        answers = iter([
            [{"term": "青云宗", "suggested_translation": "Qingyun Sect", "category": "sect",
              "policy": "hybrid", "reason": "first"}],
            [{"term": "青云宗", "suggested_translation": "Blue Cloud Sect", "category": "place",
              "policy": "translate", "reason": "second"}]])
        monkeypatch.setattr(glossary_extract, "extract_glossary_from_novel", lambda *a, **kw: next(answers))
        wait_for_job(gs.start_novel_glossary_run(did)["job_id"], timeout=4.0)
        first = gs.get_novel_glossary_status(did)["run_id"]
        assert first and isinstance(first, str)
        wait_for_job(gs.start_novel_glossary_run(did)["job_id"], timeout=4.0)
        second = gs.get_novel_glossary_status(did)["run_id"]
        assert second and second != first
        with pytest.raises(ConflictError, match="review again"):
            gs.apply_novel_glossary(did, ["青云宗"], run_id=first,
                                    overrides={"青云宗": {"translation": "Qingyun Sect"}})
        assert isolated_db.list_glossary_terms(sid) == []
        rep = gs.apply_novel_glossary(did, ["青云宗"], run_id=second)
        assert rep["added"] == ["青云宗"]
        t = isolated_db.list_glossary_terms(sid)[0]
        assert (t["term_translation"], t["category"]) == ("Blue Cloud Sect", "place")

    def test_apply_refusals(self, isolated_db):
        did, _ = _novel_drama(isolated_db)
        with pytest.raises(UnsupportedOperationError):
            gs.apply_novel_glossary(did, ["x"])
        # a token for a run no longer held (app restarted) is a changed run
        with pytest.raises(ConflictError):
            gs.apply_novel_glossary(did, ["x"], run_id="gone")
        for bad in ("", 5, "x" * 65):
            with pytest.raises(InvalidInputError):
                gs.apply_novel_glossary(did, ["x"], run_id=bad)
        for bad in ([], "x", [1]):
            with pytest.raises(InvalidInputError):
                gs.apply_novel_glossary(did, bad)
        with pytest.raises(InvalidInputError):
            gs.apply_novel_glossary(did, ["x"], overwrite_existing="yes")


def test_novel_glossary_job_blocks_drama_delete():
    """A running paid glossary extraction must make a drama delete refuse."""
    import background_jobs
    from jobs import job_table
    from services import glossary_service

    assert "novel_glossary_" in background_jobs.DRAMA_JOB_PREFIXES
    job_id = glossary_service.novel_glossary_job_id(987654)
    with job_table._lock:
        job_table._jobs[job_id] = {"status": "running"}
    try:
        assert background_jobs.any_job_running_for_drama(987654)
    finally:
        with job_table._lock:
            job_table._jobs.pop(job_id, None)


def test_autotune_worker_leaves_the_parents_process_group(monkeypatch):
    left = []
    monkeypatch.setattr(process_worker, "start_own_process_group", lambda: left.append(True))
    monkeypatch.setattr(whisper_transcribe, "transcribe_for_timing", lambda *a, **kw: [])
    at._autotune_all_worker("a", "small", "zh", False, None, "", 5, [300], 0.5, False,
                            "normal", False, _Queue())
    assert left == [True]
