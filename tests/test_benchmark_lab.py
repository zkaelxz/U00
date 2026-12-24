"""
Step 38: Benchmark Lab service (services/benchmark_lab_service.py).

Exit conditions covered here: a run persists a real row with engine/model/
prompt version/scores; "add as regression test", once accepted, is in the
next run; plus golden-set import, CER/WER scoring, the Model Arena view and
the spending-cap refusals. Mocked engines only (fake, or a fake
engine class patched into engine_registry.ENGINES).
"""
import builtins
import time

import pytest

import benchmark
import background_jobs
from jobs import job_launch, job_table
import db
from engine_backends import engine_registry, pricing
from services import benchmark_lab_service as svc
from services import benchmark_scoring_service as scoring
from services import settings_service, translate_service
from lib.errors import (ConflictError, InvalidInputError, NotFoundError,
                                     UnsupportedOperationError)
from tests.saved_settings import patch_setting
from tests.job_helpers import wait_for_job

pytestmark = pytest.mark.usefixtures("whisper_present")


class EchoEngine:
    """Paid-looking engine: returns the reference-ish text from a table."""
    name = "claude"
    supports_reference = True
    answers = {}

    def __init__(self, api_key=None, model="claude-sonnet-5", **kw):
        self.model = model
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}

    def translate_batch(self, zh_lines, context):
        self.last_usage = {"input_tokens": 1000, "output_tokens": 1000}
        return [self.answers.get(z, "") for z in zh_lines]


@pytest.fixture
def paid_engine(monkeypatch):
    monkeypatch.setitem(engine_registry.ENGINES, "claude", EchoEngine)
    monkeypatch.setattr(translate_service, "resolve_api_key",
                        lambda name, env_path=None: "sk-test" if name == "claude" else "offline")
    EchoEngine.answers = {}
    return EchoEngine


def _run(stage="translation", configs=None, **kw):
    started = svc.start_run(stage, configs or [{"engine": "fake"}], **kw)
    st = wait_for_job(svc.JOB_ID, timeout=15)
    assert st["status"] == "done", st
    return started


class TestScoring:
    def test_cer_ignores_whitespace_and_counts_edits(self):
        assert scoring.error_rate("你好 世界", "你好世界") == 0.0
        assert scoring.error_rate("你好世", "你好世界") == pytest.approx(0.25)

    def test_wer_counts_words(self):
        assert scoring.error_rate("the cat sat", "the cat sat down", unit="word") == pytest.approx(0.25)

    def test_metric_per_stage(self, monkeypatch):
        _hide_sacrebleu(monkeypatch)
        assert scoring.score_output("translation", "a", "a") == (1.0, "similarity", "builtin")
        assert scoring.score_output("ocr", "你好", "你好")[:2] == (1.0, "cer")
        assert scoring.score_output("transcription", "hi", "hi", "zh")[1] == "cer"
        assert scoring.score_output("transcription", "hi there", "hi there", "en")[1] == "wer"
        assert scoring.score_output("ocr", "x", None) == (None, "cer", None)

    def test_score_is_never_negative(self):
        score = scoring.score_output("ocr", "完全不同的很长很长的文字", "对")[0]
        assert score == 0.0


def _hide_jiwer(monkeypatch):
    """Make `import jiwer` fail, whether or not it is installed."""
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "jiwer" or name.startswith("jiwer."):
            raise ImportError("no jiwer")
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", fake_import)


def _hide_sacrebleu(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sacrebleu" or name.startswith("sacrebleu."):
            raise ImportError("no sacrebleu")
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", fake_import)


# (stage, output, reference, source language, built-in score before jiwer)
_FALLBACK_CASES = [
    ("ocr", "你好世", "你好世界", "zh", 0.75),
    ("ocr", "你好 世界", "你好世界", "zh", 1.0),
    ("transcription", "the cat sat", "the cat sat down", "en", 0.75),
    # Transcripts are normalised for both scorers: case and punctuation no longer count.
    ("transcription", "The cat, sat.", "the cat sat", "en", 1.0),
    ("ocr", "完全不同的很长很长的文字", "对", "zh", 0.0),
]


class TestScorerChoice:
    @pytest.mark.parametrize("stage,output,ref,lang,expected", _FALLBACK_CASES)
    def test_fallback_matches_old_numbers_without_jiwer(self, monkeypatch, stage, output, ref,
                                                        lang, expected):
        _hide_jiwer(monkeypatch)
        score, _metric, scorer = scoring.score_output(stage, output, ref, lang)
        assert scorer == "builtin"
        assert score == pytest.approx(expected)
        unit = "char" if stage == "ocr" or lang == "zh" else "word"
        if stage == "transcription":
            output, ref = scoring.normalise_text(output, unit), scoring.normalise_text(ref, unit)
        assert score == pytest.approx(max(0.0, 1.0 - scoring.error_rate(output, ref, unit)))

    def test_fallback_keeps_the_length_bound(self, monkeypatch):
        _hide_jiwer(monkeypatch)
        started = time.monotonic()
        assert scoring.score_output("ocr", "x" * 200000, "你好")[::2] == (0.0, "builtin")
        assert time.monotonic() - started < 2

    def test_run_records_builtin_scorer_without_jiwer(self, isolated_db, monkeypatch):
        _hide_jiwer(monkeypatch)
        monkeypatch.setattr(svc, "_run_file_case", lambda *args: {
            "output_text": "你好世", "duration_seconds": 0.1})
        case = db.create_benchmark_case("c", "ocr", "image", "zh", input_filename="img.png",
                                        reference_text="你好世界")
        (sid,) = svc.start_run("ocr", [{"engine": "tesseract"}], case_ids=[case])["session_ids"]
        assert wait_for_job(svc.JOB_ID, timeout=15)["status"] == "done"
        (res,) = svc.get_run(sid)["results"]
        assert (res["metric"], res["scorer"], res["score"]) == ("cer", "builtin", pytest.approx(0.75))


class TestJiwerScorer:
    @pytest.fixture(autouse=True)
    def _need_jiwer(self):
        pytest.importorskip("jiwer")

    def test_standard_cer_and_wer(self):
        assert scoring.score_output("ocr", "你好世", "你好世界") == (pytest.approx(0.75), "cer", "jiwer")
        score, metric, scorer = scoring.score_output("transcription", "the cat sat", "the cat sat down", "en")
        assert (metric, scorer) == ("wer", "jiwer") and score == pytest.approx(0.75)

    def test_same_normalisation_on_both_sides(self):
        # Case, punctuation and extra whitespace are removed from reference
        # and output alike, so only real word/character errors count.
        assert scoring.score_output("transcription", "The  cat, sat.", "the cat sat", "en")[0] == 1.0
        assert scoring.score_output("transcription", "the cat sat", "The cat, sat!", "en")[0] == 1.0
        assert scoring.score_output("transcription", "你好，世界", "你好 世界。", "zh")[0] == 1.0

    def test_ocr_keeps_punctuation(self):
        # User decision: punctuation is part of what OCR read, so it counts.
        assert scoring.score_output("ocr", "你好，世界", "你好，世界。") == (pytest.approx(5 / 6), "cer", "jiwer")
        assert scoring.score_output("ocr", "Hello, World", "hello, world")[0] == 1.0  # case still ignored
        assert scoring.score_output("ocr", "……", "……")[::2] == (1.0, "jiwer")
        # Non-ASCII spaces are dropped too, from both sides.
        assert scoring.score_output("ocr", "你好世", "你好\u3000世界")[0] == pytest.approx(0.75)
        assert scoring.score_output("ocr", "你好\u00a0世界", "你好世界")[0] == 1.0

    def test_transform_is_built_once(self):
        import jiwer
        assert scoring._jiwer_transform(jiwer, "char", True) is scoring._jiwer_transform(jiwer, "char", True)
        assert scoring._jiwer_transform(jiwer, "word") is not scoring._jiwer_transform(jiwer, "char")

    def test_empty_output_is_all_deletions(self):
        assert scoring.score_output("ocr", "", "你好世界")[::2] == (0.0, "jiwer")
        assert scoring.score_output("transcription", "", "the cat", "en")[::2] == (0.0, "jiwer")

    def test_empty_after_normalisation_falls_back(self):
        # A punctuation-only reference has nothing left for jiwer to score.
        assert scoring.score_output("transcription", "……", "……", "zh")[::2] == (1.0, "builtin")

    def test_length_bound_kept(self):
        started = time.monotonic()
        score, _metric, scorer = scoring.score_output("ocr", "x" * 200000, "你好")
        assert (score, scorer) == (0.0, "jiwer") and time.monotonic() - started < 2
        # Same numbers as the built-in scorer on a plain (unnormalised) case.
        assert scoring._jiwer_error_rate("x" * 200000, "你好", "char") == scoring.error_rate("x" * 200000, "你好")


class TestCasesAndImport:
    def test_import_jsonl_and_skip_duplicates(self, isolated_db):
        text = ('{"source": "你好", "reference": "Hello"}\n'
                '# comment\n\n'
                '{"source": "谢谢", "reference": "Thanks", "id": "flores-2"}\n')
        out = svc.import_golden_set("flores-zho", text, "jsonl", "public", "zh")
        assert (out["added"], out["skipped"]) == (2, 0)
        again = svc.import_golden_set("flores-zho", text, "jsonl", "public", "zh")
        assert (again["added"], again["skipped"]) == (0, 2)
        cases = svc.list_cases(tier="public")["cases"]
        assert {c["label"] for c in cases} == {"flores-zho #1", "flores-2"}
        assert all(c["tier"] == "public" and c["set_name"] == "flores-zho" for c in cases)

    def test_import_tsv(self, isolated_db):
        out = svc.import_golden_set("mine", "你好\tHello\n再见\n", "tsv", "application", "zh")
        assert out["added"] == 2
        refs = {c["source_text"]: c["reference_text"] for c in svc.list_cases()["cases"]}
        assert refs == {"你好": "Hello", "再见": None}

    @pytest.mark.parametrize("text", ["", "not json\n", "[1]\n", '{"reference": "x"}\n'])
    def test_bad_import_rejected(self, isolated_db, text):
        with pytest.raises(InvalidInputError):
            svc.import_golden_set("s", text, "jsonl")

    def test_sets_summary(self, isolated_db):
        svc.import_golden_set("a", "你好\tHello\n再见\n", "tsv", "public")
        sets = svc.list_sets()["sets"]
        assert sets == [{"stage": "translation", "tier": "public", "set_name": "a",
                         "case_count": 2, "with_reference": 1, "excluded": 0}]

    def test_create_and_delete_case(self, isolated_db):
        c = svc.create_case("one", "你好", "Hello", set_name="s")
        with pytest.raises(ConflictError):
            svc.create_case("two", "你好", "Hi", set_name="s")
        assert svc.delete_case(c["id"]) == {"deleted": True, "id": c["id"]}
        with pytest.raises(NotFoundError):
            svc.delete_case(c["id"])

    def test_case_output_has_no_file_name(self, isolated_db):
        db.create_benchmark_case("clip", "transcription", "audio_drama", input_filename="case_1.wav")
        case = svc.list_cases()["cases"][0]
        assert case["has_input_file"] is True
        assert "case_1.wav" not in str(case)


class TestRunPersistence:
    def test_run_persists_row_with_model_prompt_and_scores(self, isolated_db, paid_engine):
        paid_engine.answers = {"你好": "Hello", "谢谢": "Nope"}
        svc.import_golden_set("g", "你好\tHello\n谢谢\tThanks\n", "tsv", "public")
        started = _run(configs=[{"engine": "claude", "model": "claude-sonnet-5"}],
                       label="baseline", prompt_version="v2")
        (sid,) = started["session_ids"]
        detail = svc.get_run(sid)
        run = detail["run"]
        assert (run["engine"], run["model"], run["prompt_version"], run["label"]) == \
            ("claude", "claude-sonnet-5", "v2", "baseline")
        assert run["status"] == "done"
        assert run["case_count"] == 2 and run["scored_count"] == 2
        assert run["passed_count"] == 1
        assert 0 < run["aggregate_score"] < 1
        assert run["total_cost_usd"] > 0
        assert run["avg_latency_seconds"] is not None
        by_label = {r["case_label"]: r for r in detail["results"]}
        assert by_label["g #1"]["score"] == 1.0 and by_label["g #1"]["passed"] is True
        assert by_label["g #1"]["metric"] in ("chrf", "similarity")

    def test_paid_run_spend_counts_toward_monthly_cap(self, isolated_db, paid_engine):
        paid_engine.answers = {"你好": "Hello"}
        svc.create_case("c", "你好", "Hello")
        before = db.get_month_spend()
        _run(configs=[{"engine": "claude"}])
        assert db.get_month_spend() > before

    def test_engine_error_is_recorded_redacted(self, isolated_db, monkeypatch):
        class Boom(EchoEngine):
            def translate_batch(self, zh_lines, context):
                raise RuntimeError("bad key sk-ant-abcdefghijklmnopqrstuvwxyz123456")
        monkeypatch.setitem(engine_registry.ENGINES, "claude", Boom)
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda n, env_path=None: "k")
        svc.create_case("c", "你好", "Hello")
        (sid,) = _run(configs=[{"engine": "claude"}])["session_ids"]
        detail = svc.get_run(sid)
        assert detail["run"]["error_count"] == 1
        assert "abcdefghijklmnop" not in detail["results"][0]["error"]


class TestRegression:
    def _drama_with_line(self):
        did = db.create_drama(title_en="D", source_language="zh")
        db.save_lines(did, [__import__("core").Line(0, 0.0, 1.0, "你好", "Hi there")])
        line_id = db.load_lines(did)[0]["id"]
        return did, line_id

    def test_added_regression_is_in_next_run(self, isolated_db):
        did, line_id = self._drama_with_line()
        out = svc.add_regression_case(did, line_id)
        case = out["case"]
        assert (case["tier"], case["set_name"], case["reference_text"]) == \
            ("regression", "regressions", "Hi there")
        assert (case["origin_drama_id"], case["origin_line_id"]) == (did, line_id)
        (sid,) = _run(tier="regression")["session_ids"]
        assert [r["case_id"] for r in svc.get_run(sid)["results"]] == [case["id"]]

    def test_nothing_is_added_without_the_explicit_call(self, isolated_db):
        self._drama_with_line()
        assert svc.list_cases(tier="regression")["cases"] == []

    def test_adding_again_replaces_not_duplicates(self, isolated_db):
        did, line_id = self._drama_with_line()
        svc.add_regression_case(did, line_id)
        again = svc.add_regression_case(did, line_id)
        assert again["replaced"] is True
        assert len(svc.list_cases(tier="regression")["cases"]) == 1

    def test_unknown_line(self, isolated_db):
        did, _ = self._drama_with_line()
        with pytest.raises(NotFoundError):
            svc.add_regression_case(did, 999999)


class TestArena:
    def test_two_engines_side_by_side(self, isolated_db, paid_engine):
        paid_engine.answers = {"你好": "Hello"}
        svc.create_case("c", "你好", "Hello")
        started = _run(configs=[{"engine": "claude"}, {"engine": "fake"}])
        assert started["arena_group"]
        a, b = started["session_ids"]
        view = svc.arena([a, b])
        assert [r["engine"] for r in view["runs"]] == ["claude", "fake"]
        (row,) = view["rows"]
        assert row["results"][0]["output_text"] == "Hello"
        assert row["results"][1]["output_text"].startswith("[TEST]")
        assert view["runs"][0]["delta_vs_first"] == 0
        assert view["runs"][1]["delta_vs_first"] < 0

    def test_arena_needs_two_runs(self, isolated_db):
        with pytest.raises(InvalidInputError):
            svc.arena([1])

    def test_same_config_twice_rejected(self, isolated_db):
        svc.create_case("c", "你好", "Hello")
        with pytest.raises(InvalidInputError):
            svc.estimate("translation", [{"engine": "fake"}, {"engine": "fake"}])


class TestEstimateAndCap:
    def test_estimate_before_run(self, isolated_db, paid_engine):
        svc.create_case("c", "你好" * 50, "Hello")
        est = svc.estimate("translation", [{"engine": "claude"}, {"engine": "fake"}])
        assert est["case_count"] == 1
        claude, offline = est["configs"]
        assert claude["cap_applies"] and claude["estimated_cost_usd"] > 0
        assert not offline["cap_applies"] and offline["estimated_cost_usd"] == 0

    @pytest.fixture
    def paid_openai(self, monkeypatch):
        monkeypatch.setitem(engine_registry.ENGINES, "openai", EchoEngine)
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "sk-test")

    def test_reasoning_model_estimate_is_larger_and_flagged(self, isolated_db, paid_engine, paid_openai):
        svc.create_case("c", "你好" * 50, "Hello")
        plain = svc.estimate("translation", [{"engine": "claude"}])
        reasoning = svc.estimate("translation", [{"engine": "openai", "model": "gpt-6-luna"}])
        assert reasoning["configs"][0]["estimate_uncertain"] and reasoning["estimate_uncertain"]
        assert not plain["estimate_uncertain"] and not plain["configs"][0]["estimate_uncertain"]
        probe = type("P", (), {"model": "gpt-6-luna", "free_tier": False})()
        tokens_in, tokens_out = pricing.estimate_translation_tokens(["你好" * 50])
        assert reasoning["estimated_cost_usd"] == pytest.approx(
            pricing.estimate_cost_for_engine(
                probe, tokens_in, tokens_out * pricing.REASONING_OUTPUT_MULTIPLIER), rel=0.01)

    def test_cap_refusal_uses_the_larger_reasoning_estimate(self, isolated_db, paid_openai, monkeypatch):
        svc.create_case("c", "你好" * 100, "Hello")
        cfg = {"engine": "openai", "model": "gpt-6-luna"}
        one_x = pricing.estimate_cost_for_engine(
            type("P", (), {"model": "gpt-6-luna", "free_tier": False})(),
            *pricing.estimate_translation_tokens(["你好" * 100]))
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda env_path=None: one_x * 1.5)
        assert svc.estimate("translation", [cfg])["estimate_above_cap"]
        with pytest.raises(UnsupportedOperationError):
            svc.start_run("translation", [cfg])

    def test_refused_when_monthly_cap_used_up(self, isolated_db, paid_engine, monkeypatch):
        svc.create_case("c", "你好", "Hello")
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda env_path=None: 1.0)
        db.log_usage(None, "claude", "claude-sonnet-5", "translate", estimated_cost_usd=2.0)
        with pytest.raises(UnsupportedOperationError):
            svc.start_run("translation", [{"engine": "claude"}])
        assert db.list_benchmark_sessions() == []

    def test_refused_when_estimate_above_remaining(self, isolated_db, paid_engine, monkeypatch):
        svc.create_case("c", "你好" * 1000, "Hello")
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda env_path=None: 0.0001)
        with pytest.raises(UnsupportedOperationError):
            svc.start_run("translation", [{"engine": "claude"}])

    def test_free_engine_runs_with_cap_used_up(self, isolated_db, monkeypatch):
        svc.create_case("c", "你好", "Hello")
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda env_path=None: 1.0)
        db.log_usage(None, "claude", "claude-sonnet-5", "translate", estimated_cost_usd=2.0)
        _run()

    def test_unknown_model_rejected(self, isolated_db):
        svc.create_case("c", "你好", "Hello")
        with pytest.raises(InvalidInputError):
            svc.estimate("translation", [{"engine": "claude", "model": "not-a-model"}])

    def test_no_cases(self, isolated_db):
        with pytest.raises(UnsupportedOperationError):
            svc.estimate("translation", [{"engine": "fake"}])


class TestFileStages:
    def test_ocr_case_scored_by_cer(self, isolated_db, monkeypatch):
        import benchmark
        db.create_benchmark_case("page", "ocr", "manhua", input_filename="p.png",
                                 reference_text="你好世界")
        monkeypatch.setattr(benchmark, "run_ocr_case", lambda case, backend="tesseract": {
            "output_text": "你好世", "duration_seconds": 0.1, "error": None, "score": None})
        (sid,) = _run(stage="ocr", configs=[{"engine": "tesseract"}])["session_ids"]
        (res,) = svc.get_run(sid)["results"]
        assert res["metric"] == "cer"
        assert res["score"] == pytest.approx(0.75)

    def test_transcription_case_scored_by_cer(self, isolated_db, monkeypatch):
        import benchmark
        db.create_benchmark_case("clip", "transcription", "audio_drama", input_filename="c.wav",
                                 reference_text="你好")
        seen = {}

        def fake(case, whisper_size="medium", use_gpu=False, **kw):
            seen["size"] = whisper_size
            return {"output_text": "你好", "duration_seconds": 0.1, "error": None, "score": None}
        monkeypatch.setattr(benchmark, "run_transcription_case", fake)
        (sid,) = _run(stage="transcription", configs=[{"engine": "whisper", "model": "small"}])["session_ids"]
        assert seen["size"] == "small"
        (res,) = svc.get_run(sid)["results"]
        assert (res["metric"], res["score"]) == ("cer", 1.0)


class TestOfflineModelFolderArm:
    @pytest.fixture
    def folder(self, tmp_path, monkeypatch):
        d = tmp_path / "secret-ja-finetune"
        d.mkdir()
        patch_setting(monkeypatch, "whisper_model_path", str(d))
        return d

    def _case(self):
        db.create_benchmark_case("clip", "transcription", "audio_drama", input_filename="c.wav",
                                 reference_text="こんにちは")

    def test_reserved_name_passes_the_saved_folder_through(self, isolated_db, monkeypatch, folder):
        self._case()
        seen = {}

        def fake(case, whisper_size="medium", use_gpu=False, local_model_path=None, **kw):
            seen["path"] = local_model_path
            return {"output_text": "こんにちは", "duration_seconds": 0.1, "error": None, "score": None}
        monkeypatch.setattr(benchmark, "run_transcription_case", fake)
        (sid,) = _run(stage="transcription",
                      configs=[{"engine": "whisper", "model": benchmark.LOCAL_FOLDER_MODEL}])["session_ids"]
        assert seen["path"] == str(folder)
        detail = svc.get_run(sid)
        assert detail["run"]["model"] == "offline model folder"
        assert "secret-ja-finetune" not in repr(detail)

    def test_the_folder_is_resolved_once_per_run(self, isolated_db, monkeypatch, folder, tmp_path):
        for name in ("a", "b"):
            db.create_benchmark_case(name, "transcription", "audio_drama", input_filename=f"{name}.wav",
                                     reference_text="こんにちは")
        other = tmp_path / "other-model"
        other.mkdir()
        used = []

        def fake(case, whisper_size="medium", use_gpu=False, local_model_path=None, **kw):
            used.append(local_model_path)
            # Settings are edited while the run is going.
            patch_setting(monkeypatch, "whisper_model_path", str(other))
            return {"output_text": "こんにちは", "duration_seconds": 0.1, "error": None, "score": None}
        monkeypatch.setattr(benchmark, "run_transcription_case", fake)
        _run(stage="transcription", configs=[{"engine": "whisper", "model": benchmark.LOCAL_FOLDER_MODEL}])
        assert used == [str(folder), str(folder)]

    def test_a_failed_model_load_does_not_leak_the_folder_path(self, isolated_db, monkeypatch, folder):
        self._case()
        monkeypatch.setattr(benchmark, "run_transcription_case", lambda *a, **k: {
            "output_text": "", "duration_seconds": 0.0, "score": None,
            "error": f"Unable to load model from {folder}: missing model.bin"})
        (sid,) = _run(stage="transcription",
                      configs=[{"engine": "whisper", "model": benchmark.LOCAL_FOLDER_MODEL}])["session_ids"]
        (res,) = svc.get_run(sid)["results"]
        assert "missing model.bin" in res["error"]
        # Only the last segment survives redaction.
        assert str(folder) not in repr(svc.get_run(sid))
        assert str(folder.parent) not in repr(svc.get_run(sid))

    @pytest.mark.parametrize("setting", ["", "/no/such/folder"])
    def test_unset_or_missing_folder_is_a_plain_error(self, isolated_db, monkeypatch, setting):
        patch_setting(monkeypatch, "whisper_model_path", setting)
        with pytest.raises(InvalidInputError, match="Offline Whisper model folder"):
            svc.check_config("transcription", {"engine": "whisper", "model": benchmark.LOCAL_FOLDER_MODEL})

    def test_folder_removed_after_start_fails_the_case_not_the_run(self, monkeypatch):
        patch_setting(monkeypatch, "whisper_model_path", "/gone")
        monkeypatch.setattr(benchmark, "run_transcription_case",
                            lambda *a, **k: pytest.fail("must not load a model"))
        r = svc._run_file_case("transcription", {"model": benchmark.LOCAL_FOLDER_MODEL},
                               {"input_filename": "c.wav"}, False)
        assert "Offline Whisper model folder" in r["error"]
        assert "/gone" not in r["error"]

    @pytest.mark.parametrize("model", ["/models/ja", "C:\\models\\ja", "../ja", "kotoba-tech/kotoba-whisper-v2.0"])
    def test_path_or_repo_id_is_still_rejected(self, isolated_db, folder, model):
        with pytest.raises(InvalidInputError, match="Unknown Whisper size"):
            svc.check_config("transcription", {"engine": "whisper", "model": model})


class TestReviewFixes:
    def test_source_language_reaches_engine(self, isolated_db, paid_engine, monkeypatch):
        seen = []

        def spy(self, zh_lines, context):
            seen.append(context)
            return ["x"]
        monkeypatch.setattr(paid_engine, "translate_batch", spy)
        svc.import_golden_set("ja", "こんにちは\tHello\n", "tsv", "public", "ja")
        _run(configs=[{"engine": "claude"}])
        assert seen[0]["source_language"] == "ja"
        assert seen[0]["drama_meta"]["source_language"] == "ja"

    def test_errored_referenced_case_counts_as_fail(self, isolated_db, monkeypatch):
        class Flaky(EchoEngine):
            def translate_batch(self, zh_lines, context):
                if zh_lines[0] == "谢谢":
                    raise RuntimeError("blocked")
                return ["Hello"]
        monkeypatch.setitem(engine_registry.ENGINES, "claude", Flaky)
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda n, env_path=None: "k")
        svc.import_golden_set("g", "你好\tHello\n谢谢\tThanks\n", "tsv")
        (sid,) = _run(configs=[{"engine": "claude"}])["session_ids"]
        run = svc.get_run(sid)["run"]
        assert run["aggregate_score"] == pytest.approx(0.5)
        assert (run["passed_count"], run["scored_count"], run["error_count"]) == (1, 2, 1)

    def test_estimate_counts_instructions_per_case(self, isolated_db, paid_engine):
        svc.import_golden_set("g", "".join(f"句子{i}\tS{i}\n" for i in range(10)), "tsv")
        ten = svc.estimate("translation", [{"engine": "claude"}])["estimated_cost_usd"]
        one = svc.estimate("translation", [{"engine": "claude"}],
                           case_ids=[svc.list_cases()["cases"][0]["id"]])["estimated_cost_usd"]
        assert ten == pytest.approx(one * 10, rel=0.05)

    def test_stops_at_cap_mid_run(self, isolated_db, paid_engine, monkeypatch):
        paid_engine.answers = {}
        svc.import_golden_set("g", "".join(f"句{i}\tS{i}\n" for i in range(5)), "tsv")
        # Estimate passes (tiny), but each real call costs far more.
        monkeypatch.setattr(svc, "_estimate_config", lambda cfg, cases: 0.0)
        monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda env_path=None: 0.015)
        (sid,) = _run(configs=[{"engine": "claude"}])["session_ids"]
        detail = svc.get_run(sid)
        assert detail["run"]["status"] == "stopped_cap"
        assert "spending cap" in detail["run"]["note"]
        assert 0 < len(detail["results"]) < 5

    def test_gemini_free_tier_not_capped(self, isolated_db, monkeypatch):
        patch_setting(monkeypatch, "gemini_free_tier", True)
        assert svc._cap_applies("gemini", None) is False
        assert svc._cap_applies("claude", None) is True

    def test_cancel_marks_current_and_later_runs(self, isolated_db, monkeypatch):
        svc.import_golden_set("g", "你好\tHello\n谢谢\tThanks\n", "tsv")
        monkeypatch.setattr(background_jobs, "is_cancel_requested", lambda job_id: True)
        started = _run(configs=[{"engine": "fake"}, {"engine": "fake_mt"}])
        statuses = [svc.get_run(s)["run"]["status"] for s in started["session_ids"]]
        assert statuses == ["cancelled", "cancelled"]

    def test_arena_leaves_out_results_of_deleted_cases(self, isolated_db):
        svc.import_golden_set("g", "你好\tHello\n谢谢\tThanks\n", "tsv")
        a = _run()["session_ids"][0]
        b = _run()["session_ids"][0]
        for c in svc.list_cases()["cases"]:
            svc.delete_case(c["id"])
        view = svc.arena([a, b])
        # A deleted case can't be compared on the same reference; each of the
        # four orphaned results counts once, never merged under one key.
        assert view["rows"] == []
        assert view["left_out"]["removed"] == 4 and view["left_out"]["total"] == 4

    def test_error_paths_are_hidden(self, isolated_db, monkeypatch):
        import benchmark
        db.create_benchmark_case("page", "ocr", "manhua", input_filename="p.png", reference_text="x")
        monkeypatch.setattr(benchmark, "run_ocr_case", lambda case, backend="tesseract": {
            "output_text": "", "duration_seconds": 0.0, "score": None,
            "error": "[Errno 2] No such file: '/home/someone/library/benchmark_cases/p.png'"})
        (sid,) = _run(stage="ocr", configs=[{"engine": "tesseract"}])["session_ids"]
        err = svc.get_run(sid)["results"][0]["error"]
        assert "/home/someone" not in err and "p.png" in err

    def test_empty_case_ids_rejected(self, isolated_db):
        svc.create_case("c", "你好", "Hello")
        with pytest.raises(InvalidInputError):
            svc.estimate("translation", [{"engine": "fake"}], case_ids=[])

    def test_stale_running_run_closed(self, isolated_db):
        sid = db.create_benchmark_session({"stage": "translation", "engine": "claude",
                                           "status": "running", "case_count": 1})
        (run,) = svc.list_runs()["runs"]
        assert run["id"] == sid and run["status"] == "failed"
        assert "Interrupted" in run["note"]

    def test_delete_refused_during_run(self, isolated_db):
        c = svc.create_case("c", "你好", "Hello")
        with job_table._lock:
            job_table._jobs[svc.JOB_ID] = {"status": "running"}
        try:
            with pytest.raises(ConflictError):
                svc.delete_case(c["id"])
        finally:
            with job_table._lock:
                job_table._jobs.pop(svc.JOB_ID, None)

    def test_regression_readd_keeps_earlier_results(self, isolated_db):
        import core
        did = db.create_drama(title_en="D", source_language="zh")
        db.save_lines(did, [core.Line(0, 0.0, 1.0, "你好", "Hi")])
        line_id = db.load_lines(did)[0]["id"]
        case_id = svc.add_regression_case(did, line_id)["case"]["id"]
        (sid,) = _run(tier="regression")["session_ids"]
        again = svc.add_regression_case(did, line_id)
        assert again["case"]["id"] == case_id
        assert svc.get_run(sid)["results"][0]["case_id"] == case_id


class TestLeadReviewFixes:
    def test_exclusive_operation_is_named_and_leaves_no_rows(self, isolated_db, monkeypatch):
        svc.create_case("c", "你好", "Hello")
        monkeypatch.setattr(job_launch, "exclusive_active", lambda: True)
        with pytest.raises(ConflictError, match="restore or cleanup"):
            svc.start_run("translation", [{"engine": "fake"}])
        assert db.list_benchmark_sessions() == []

    def test_start_job_refusal_leaves_no_rows(self, isolated_db, monkeypatch):
        svc.create_case("c", "你好", "Hello")
        monkeypatch.setattr(job_launch, "start_job", lambda *a, **k: False)
        with pytest.raises(ConflictError):
            svc.start_run("translation", [{"engine": "fake"}])
        assert db.list_benchmark_sessions() == []

    def test_transient_error_is_retried(self, isolated_db, monkeypatch):
        calls = []

        class Flaky(EchoEngine):
            def translate_batch(self, zh_lines, context):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("503 overloaded")
                return ["Hello"]
        monkeypatch.setitem(engine_registry.ENGINES, "claude", Flaky)
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda n, env_path=None: "k")
        monkeypatch.setattr(time, "sleep", lambda s: None)
        svc.create_case("c", "你好", "Hello")
        (sid,) = _run(configs=[{"engine": "claude"}])["session_ids"]
        assert svc.get_run(sid)["results"][0]["score"] == 1.0

    def test_long_output_scoring_is_bounded(self):
        started = time.monotonic()
        rate = scoring.error_rate("x" * 200000, "你好")
        assert rate > 1 and time.monotonic() - started < 2


class TestJobCostCap:
    """max_cost_usd: a per-run cap enforced on real spend, not the estimate."""

    def _setup(self, monkeypatch, n=5):
        svc.import_golden_set("g", "".join(f"句{i}\tS{i}\n" for i in range(n)), "tsv")
        monkeypatch.setattr(svc, "_estimate_config", lambda cfg, cases: 0.0)

    def test_real_cost_above_estimate_stops_run(self, isolated_db, paid_engine, monkeypatch):
        self._setup(monkeypatch)
        (sid,) = _run(configs=[{"engine": "claude"}], max_cost_usd=0.015)["session_ids"]
        run = svc.get_run(sid)["run"]
        assert run["status"] == "stopped_cap"
        assert run["total_cost_usd"] < 5 * 0.018 and run["total_cost_usd"] > 0

    def test_zero_cap_means_free_engines_only(self, isolated_db, paid_engine, monkeypatch):
        self._setup(monkeypatch)
        (sid,) = _run(configs=[{"engine": "claude"}], max_cost_usd=0)["session_ids"]
        run = svc.get_run(sid)["run"]
        assert run["status"] == "stopped_cap" and not run["total_cost_usd"]
        # A free engine still runs under a cap of 0.
        (free,) = _run(configs=[{"engine": "fake"}], max_cost_usd=0)["session_ids"]
        assert svc.get_run(free)["run"]["status"] == "done"

    def test_spend_is_cumulative_across_configs(self, isolated_db, paid_engine, monkeypatch):
        self._setup(monkeypatch, n=2)
        one = _run(configs=[{"engine": "claude"}], max_cost_usd=100)["session_ids"][0]
        per_config = svc.get_run(one)["run"]["total_cost_usd"]
        assert per_config > 0
        # Room for the first config in full but not for the second.
        a, b = _run(configs=[{"engine": "claude"}, {"engine": "claude", "model": "claude-sonnet-4-6"}],
                    max_cost_usd=per_config * 1.2)["session_ids"]
        assert svc.get_run(a)["run"]["status"] == "done"
        assert svc.get_run(b)["run"]["status"] == "stopped_cap"

    def test_no_job_cap_is_unchanged(self, isolated_db, paid_engine, monkeypatch):
        self._setup(monkeypatch, n=2)
        (sid,) = _run(configs=[{"engine": "claude"}])["session_ids"]
        assert svc.get_run(sid)["run"]["status"] == "done"


class TestTranslationMetric:
    def test_without_sacrebleu_uses_difflib_and_old_threshold(self, monkeypatch):
        _hide_sacrebleu(monkeypatch)
        assert scoring.score_output("translation", "abcd", "abce")[1:] == ("similarity", "builtin")
        assert svc.pass_threshold("similarity") == svc.PASS_THRESHOLD

    def test_chrf_pairs(self):
        pytest.importorskip("sacrebleu")
        score = lambda a, b: scoring.score_output("translation", a, b)
        assert score("I love you so much", "I love you so much") == (1.0, "chrf", "sacrebleu")
        assert score("", "你好")[0] == 0.0
        assert benchmark.translation_similarity("", "") == (1.0, "chrf")
        assert score("I love you so much", "I love you very much")[0] > svc.CHRF_PASS_THRESHOLD
        assert score("今天天气很好", "今天天气不错")[0] < svc.CHRF_PASS_THRESHOLD
        assert score("今天天气很好", "明天去商店")[0] < 0.1
        assert score("I love you", "xyz qrs")[0] < 0.1
        assert score("a  b", "ab")[0] == 1.0  # whitespace is not scored
        assert score("x", None)[0] is None

    def test_threshold_follows_metric(self):
        assert svc.pass_threshold("chrf") == svc.CHRF_PASS_THRESHOLD < svc.PASS_THRESHOLD
        assert svc.pass_threshold("similarity") == svc.PASS_THRESHOLD

    def test_run_passes_by_the_metric_used(self, isolated_db, paid_engine):
        pytest.importorskip("sacrebleu")
        paid_engine.answers = {"你好": "I love you so much"}
        svc.create_case("c", "你好", "I love you very much")
        (sid,) = _run(configs=[{"engine": "claude"}])["session_ids"]
        (res,) = svc.get_run(sid)["results"]
        assert (res["metric"], res["scorer"], res["passed"]) == ("chrf", "sacrebleu", True)
        assert 0.5 < res["score"] < 0.8


def _hide_opencc(monkeypatch):
    import segment
    monkeypatch.setattr(segment, "_opencc_t2s", None)
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "opencc" or name.startswith("opencc."):
            raise ImportError("no opencc")
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", fake_import)


class TestChineseScriptNormalisation:
    SIMPLIFIED, TRADITIONAL = "我们都说这个电话", "我們都說這個電話"

    @pytest.fixture(params=["opencc", "pairs"])
    def normaliser(self, request, monkeypatch):
        if request.param == "opencc":
            pytest.importorskip("opencc")
        else:
            _hide_opencc(monkeypatch)
        assert scoring.script_normaliser("transcription", "zh") == request.param
        return request.param

    @pytest.mark.parametrize("stage", ["transcription", "ocr"])
    def test_same_words_in_either_script_score_zero_cer(self, normaliser, stage):
        for out, ref in ((self.TRADITIONAL, self.SIMPLIFIED), (self.SIMPLIFIED, self.TRADITIONAL)):
            assert scoring.score_output(stage, out, ref, "zh")[0] == 1.0

    def test_a_real_recognition_error_still_counts(self, normaliser):
        score = scoring.score_output("transcription", "我們都說這個電視", self.SIMPLIFIED, "zh")[0]
        assert score == pytest.approx(1 - 1 / 8)

    def test_script_counts_still_see_a_traditional_hypothesis(self, normaliser):
        from services.benchmark_script_service import count_scripts
        assert scoring.score_output("transcription", self.TRADITIONAL, self.SIMPLIFIED, "zh")[0] == 1.0
        assert count_scripts(self.TRADITIONAL)["traditional_lines"] == 1

    def test_pure_python_path_agrees_with_jiwer(self, normaliser, monkeypatch):
        pytest.importorskip("jiwer")
        with_jiwer = scoring.score_output("transcription", "我們都說這個電視", self.SIMPLIFIED, "zh")
        _hide_jiwer(monkeypatch)
        builtin = scoring.score_output("transcription", "我們都說這個電視", self.SIMPLIFIED, "zh")
        assert (with_jiwer[0], with_jiwer[2]) == (pytest.approx(builtin[0]), "jiwer")
        assert builtin[2] == "builtin"

    def test_other_languages_and_stages_are_not_converted(self):
        assert scoring.script_normaliser("transcription", "ja") == "none"
        assert scoring.script_normaliser("transcription", "ko") == "none"
        assert scoring.script_normaliser("translation", "zh") == "none"
        assert scoring.score_output("transcription", self.TRADITIONAL, self.SIMPLIFIED, "ja")[0] < 1.0

    def test_run_records_the_normaliser(self, isolated_db, monkeypatch):
        _hide_opencc(monkeypatch)
        monkeypatch.setattr(svc, "_run_file_case", lambda *args: {
            "output_text": self.TRADITIONAL, "duration_seconds": 0.1})
        case = db.create_benchmark_case("c", "ocr", "image", "zh", input_filename="img.png",
                                        reference_text=self.SIMPLIFIED)
        (sid,) = svc.start_run("ocr", [{"engine": "tesseract"}], case_ids=[case])["session_ids"]
        assert wait_for_job(svc.JOB_ID, timeout=15)["status"] == "done"
        got = svc.get_run(sid)
        assert got["run"]["context_settings"]["script_normaliser"] == "pairs"
        assert got["results"][0]["score"] == 1.0


class TestLabBugHunt:
    def test_a_run_that_crashes_keeps_the_reason_on_the_run(self, isolated_db, monkeypatch):
        import sqlite3
        svc.create_case("c", "你好", "Hello")

        def locked(*a, **kw):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(db, "save_benchmark_result", locked)
        (sid,) = svc.start_run("translation", [{"engine": "fake"}])["session_ids"]
        assert wait_for_job(svc.JOB_ID, timeout=15)["status"] == "error"
        run = svc.get_run(sid)["run"]
        assert run["status"] == "failed" and "database is locked" in run["note"]

    def test_listing_runs_while_a_run_starts_does_not_mark_it_interrupted(self, isolated_db, monkeypatch):
        svc.create_case("c", "你好", "Hello")
        real = job_launch.start_job

        def list_first(*a, **kw):
            svc.list_runs()
            return real(*a, **kw)

        monkeypatch.setattr(job_launch, "start_job", list_first)
        monkeypatch.setattr(background_jobs, "is_cancel_requested", lambda job_id: True)
        # Cancelled before the second arm starts, so nothing later rewrites its note.
        started = _run(configs=[{"engine": "fake"}, {"engine": "fake_mt"}])
        notes = [svc.get_run(s)["run"]["note"] or "" for s in started["session_ids"]]
        assert not any(n.startswith("Interrupted") for n in notes)

    def test_every_paid_engine_counts_toward_the_cap(self, isolated_db, monkeypatch):
        patch_setting(monkeypatch, "gemini_free_tier", False)
        paid = [n for n in engine_registry.ENGINES if n not in engine_registry.FREE_ENGINES]
        assert paid and all(svc._cap_applies(n, None) for n in paid)
        assert not any(svc._cap_applies(n, None) for n in engine_registry.FREE_ENGINES)

    def test_ocr_choices_are_the_apps_ocr_backends(self):
        from image_ocr import ocr
        assert set(svc.OCR_BACKENDS) == set(ocr.OCR_BACKEND_OPTIONS) - {"auto"}

    def test_an_ocr_error_without_a_message_still_names_what_failed(self, monkeypatch):
        from image_ocr import ocr

        def fail(*a, **kw):
            raise MemoryError()

        monkeypatch.setattr(ocr, "extract_text_from_images", fail)
        out = benchmark.run_ocr_case({"input_path": "p.png", "reference_text": "x"})
        assert out["error"] == "MemoryError"

    def test_the_built_in_ocr_scorer_ignores_case_like_jiwer(self, monkeypatch):
        _hide_jiwer(monkeypatch)
        assert scoring.score_output("ocr", "ABC", "abc")[:2] == (1.0, "cer")

    def test_the_arena_refuses_runs_scored_by_different_metrics(self, isolated_db, monkeypatch):
        from services import benchmark_vision_service as vision
        svc.create_case("c", "你好", "Hello")
        a = _run()["session_ids"][0]
        monkeypatch.setattr(vision, "score", lambda stage, cfg, r, case: (0.5, "chrf", "sacrebleu"))
        b = _run()["session_ids"][0]
        with pytest.raises(InvalidInputError, match="different text rules"):
            svc.arena([a, b])

    def test_the_request_and_arena_limits_are_the_services_own(self):
        from api.schemas import BenchmarkRunRequest
        limits = [m.max_length for m in BenchmarkRunRequest.model_fields["configs"].metadata
                  if hasattr(m, "max_length")]
        assert limits == [svc.MAX_CONFIGS]

    def test_a_read_arm_and_a_read_then_translate_arm_still_compare(self, isolated_db, monkeypatch):
        from services import benchmark_runs_service as runs
        runs._check_same_metric([{"score": 1.0, "metric": "cer"}, {"score": 0.4, "metric": "chrf"}])
        with pytest.raises(InvalidInputError):
            runs._check_same_metric([{"score": 1.0, "metric": "similarity"}, {"score": 0.4, "metric": "chrf"}])


def test_a_whisper_arm_is_refused_when_faster_whisper_is_not_installed(isolated_db, monkeypatch):
    import diagnostics
    from lib.errors import DependencyUnavailableError
    monkeypatch.setattr(diagnostics, "check_dependency", lambda name, *a, **k: False)
    with pytest.raises(DependencyUnavailableError, match="Diagnostics"):
        svc.check_config("transcription", {"engine": "whisper", "model": "large-v3"})


class TestRamFloor:
    def _low(self, monkeypatch):
        def stop(step, **kwargs):
            raise svc.memory_headroom.LowRamError("RAM floor: stopping")
        monkeypatch.setattr(svc.memory_headroom, "wait_for_free_ram", stop)

    def test_a_cloud_arm_does_not_wait(self, isolated_db, monkeypatch, paid_engine):
        self._low(monkeypatch)
        svc.create_case("one", "你好", "hello")
        _run()
        assert svc.list_runs()["runs"][0]["status"] == "done"

    def test_a_local_model_run_stops_with_every_later_config(self, isolated_db, monkeypatch, paid_engine):
        self._low(monkeypatch)
        monkeypatch.setattr(svc, "_loads_here", lambda stage, cfg: True)
        svc.create_case("one", "你好", "hello")
        _run(configs=[{"engine": "claude"}, {"engine": "gemini"}])
        runs = svc.list_runs()["runs"]
        assert [(r["status"], r["note"]) for r in runs] == [("failed", "RAM floor: stopping")] * 2


@pytest.mark.parametrize("cfg,loopback,local", [
    ({"engine": "ollama", "model": "qwen3:8b"}, True, True),
    ({"engine": "ollama", "model": "gemma4:31b-cloud"}, True, False),
    ({"engine": "ollama", "model": "qwen3:8b"}, False, False),
    ({"engine": "claude", "model": None}, True, False),
    # No model named: the built-in default, which is hosted.
    ({"engine": "ollama", "model": None}, True, False),
])
def test_only_models_in_this_pcs_memory_count(monkeypatch, cfg, loopback, local):
    monkeypatch.setattr(svc.settings_service, "ollama_endpoint_is_loopback", lambda: loopback)
    assert svc._loads_here("translation", cfg) is local


@pytest.mark.parametrize("model,first,waits", [
    ("qwen3:8b", True, 1), ("qwen3:8b", False, 0), (None, True, 0)])
def test_an_ollama_arm_waits_once_and_only_for_a_local_model(monkeypatch, model, first, waits):
    calls = []
    monkeypatch.setattr(svc.settings_service, "ollama_endpoint_is_loopback", lambda: True)
    monkeypatch.setattr(svc.memory_headroom, "wait_for_free_ram", lambda step, **kw: calls.append(step))
    svc._start_case("j", "translation", {"engine": "ollama", "model": model}, {"id": 1}, 0, 2,
                    lambda frac, message: None, first)
    assert len(calls) == waits


@pytest.mark.parametrize("others,released", [({}, 1), ({"live": {"status": "running"}}, 0),
                                             ({"old": {"status": "done"}}, 1)])
def test_cached_models_are_dropped_only_when_no_other_job_runs(monkeypatch, others, released):
    calls = []
    monkeypatch.setattr(svc.background_jobs, "list_all_jobs",
                        lambda: {"mine": {"status": "running"}, **others})
    monkeypatch.setattr(svc.whisper_models, "release_gpu_models", lambda: calls.append(1))
    svc._release_if_alone("mine")
    assert len(calls) == released
