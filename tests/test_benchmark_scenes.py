"""
Benchmark Lab translation arms that run a title's cases as batches in order
(services/benchmark_scene_service.py): batch size, context window, style and glossary reach the
engine; results are matched back by case id; the older one-case run is unchanged; a
paid arm honours the estimate and the cap. Mocked engines only.
"""
import json

import pytest

import background_jobs
import db
from engine_backends import engine_registry, pricing
from services import benchmark_lab_service as lab
from services import benchmark_scene_service as scene
from services import translate_service
from lib.errors import InvalidInputError, UnsupportedOperationError
from tests.job_helpers import wait_for_job


class SceneEngine:
    """Paid-looking engine that records every batch (lines and the context around them) and
    answers `EN <source>`, so a test sees exactly what a batch carried."""
    name = "claude"
    supports_reference = True
    batches = []
    reverse = False

    def __init__(self, api_key=None, model="claude-sonnet-5", **kw):
        self.model = model
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}

    def translate_batch(self, zh_lines, context):
        type(self).batches.append({"lines": list(zh_lines), "context": context})
        self.last_usage = {"input_tokens": 1000, "output_tokens": 1000}
        out = [f"EN {z}" for z in zh_lines]
        return out[::-1] if self.reverse and len(out) > 1 else out


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setitem(engine_registry.ENGINES, "claude", SceneEngine)
    monkeypatch.setattr(translate_service, "resolve_api_key",
                        lambda name, env_path=None: "sk-test" if name == "claude" else "offline")
    SceneEngine.batches, SceneEngine.reverse = [], False
    background_jobs.clear_all_jobs()
    yield SceneEngine
    background_jobs.clear_all_jobs()


def _scene(title="T", n=5, set_name="s", language="zh", start=1):
    rows = [{"label": f"{title} #{i}", "stage": "translation", "content_type": "audio_drama",
             "source_language": language, "source_text": f"{title}{i}", "reference_text": f"EN {title}{i}",
             "tier": "application", "set_name": set_name, "title": title, "scene_order": i}
            for i in range(start, start + n)]
    return db.create_benchmark_clip_cases(rows)


def _run(options, **kw):
    started = lab.start_run("translation", [{"engine": "claude", "options": options}], **kw)
    wait_for_job(lab.JOB_ID, timeout=15)
    return started["session_ids"][0]


class TestOptions:
    def test_missing_options_take_the_engines_defaults(self, isolated_db):
        cfg = lab.check_config("translation", {"engine": "claude", "options": {"batch_size": 7}})
        assert cfg["options"] == {"batch_size": 7, "context_window": 10, "context_window_ahead": 6,
                                  "reflect": False, "style_preset": "audio_drama", "series_id": None,
                                  "memory_examples": False, "temperature": None, "episode_brief": False,
                                  "female_pronouns": False, "genre_notes": True}

    def test_no_options_key_keeps_the_one_case_run(self, isolated_db):
        assert "options" not in lab.check_config("translation", {"engine": "claude"})

    @pytest.mark.parametrize("raw", [{"batch_size": 0}, {"batch_size": True}, {"context_window": -1},
                                     {"reflect": "yes"}, {"style_preset": "nope"}, {"series_id": 999},
                                     {"temperature": 1}, "text"])
    def test_bad_options_are_refused(self, isolated_db, raw):
        with pytest.raises(InvalidInputError):
            lab.check_config("translation", {"engine": "claude", "options": raw})

    def test_ocr_takes_no_options(self, isolated_db):
        with pytest.raises(InvalidInputError):
            lab.check_config("ocr", {"engine": "tesseract", "options": {"batch_size": 5}})


class TestSceneRun:
    def test_a_title_runs_in_batches_in_order_with_context(self, isolated_db, engine):
        _scene("T", 5)
        sid = _run({"batch_size": 2, "context_window": 2, "context_window_ahead": 1})
        assert [b["lines"] for b in engine.batches] == [["T1", "T2"], ["T3", "T4"], ["T5"]]
        run = lab.get_run(sid)
        assert run["run"]["status"] == "done" and run["run"]["aggregate_score"] == 1.0
        assert run["run"]["context_settings"]["translate_options"]["batch_size"] == 2
        assert run["run"]["context_settings"]["translate_changes"] == {
            "batch_size": 2, "context_window": 2, "context_window_ahead": 1}

    def test_scenes_are_ordered_by_scene_order_not_case_id(self, isolated_db, engine):
        ids = _scene("T", 3)
        with db.get_conn() as conn:
            conn.execute("UPDATE benchmark_cases SET scene_order = 10 - id WHERE id IN (?, ?, ?)", tuple(ids))
            conn.commit()
        _run({"batch_size": 5})
        assert engine.batches[0]["lines"] == ["T3", "T2", "T1"]

    def test_results_follow_the_case_not_the_order_the_run_lists_them(self, isolated_db, engine):
        ids = _scene("T", 4)
        sid = _run({"batch_size": 2}, case_ids=list(reversed(ids)))
        assert engine.batches[0]["lines"] == ["T1", "T2"]
        assert all(r["score"] == 1.0 for r in lab.get_run(sid)["results"])

    def test_cases_of_two_titles_never_share_a_batch(self, isolated_db, engine):
        _scene("A", 2)
        _scene("B", 2)
        _run({"batch_size": 10})
        assert sorted(b["lines"] for b in engine.batches) == [["A1", "A2"], ["B1", "B2"]]

    def test_a_case_without_a_title_is_translated_alone(self, isolated_db, engine):
        lab.create_case("c1", "你好", "EN 你好")
        lab.create_case("c2", "再见", "EN 再见")
        _run({"batch_size": 10})
        assert [b["lines"] for b in engine.batches] == [["你好"], ["再见"]]

    def test_the_series_glossary_and_style_reach_the_engine(self, isolated_db, engine):
        series_id = db.create_series("Saga")
        db.upsert_glossary_term(series_id, "T1", "Tee One")
        _scene("T", 2)
        _run({"series_id": series_id, "style_preset": "novel"})
        ctx = engine.batches[0]["context"]
        assert [t["term_original"] for t in ctx["glossary_terms"]] == ["T1"]
        assert "Tee One" in ctx["style_guidelines"]
        assert ctx["source_language"] == "zh"

    def test_without_a_series_the_run_has_no_glossary(self, isolated_db, engine):
        _scene("T", 2)
        _run({})
        assert not engine.batches[0]["context"]["glossary_terms"]

    def test_memory_examples_come_from_the_series_and_never_from_a_case(self, isolated_db, engine):
        title = "ABCDEFGHIJKLMNOPQRST"
        series_id = db.create_series("Saga")
        db.record_translation_memory(series_id, f"{title}1", "Own answer")
        db.record_translation_memory(series_id, f"{title}2abcdef", "Approved near")
        db.record_translation_memory(series_id, f"{title}2。", "Near copy")
        db.record_translation_memory(series_id, "Unrelated line entirely", "Never shown")
        _scene(title, 2)
        _run({"series_id": series_id, "memory_examples": True})
        guidelines = engine.batches[0]["context"]["style_guidelines"]
        assert f"{title}2abcdef → Approved near" in guidelines
        assert "Near copy" not in guidelines, "a punctuation variant of a case is still that case"
        assert "Own answer" not in guidelines, "a line under test must not be shown its own answer"
        assert "Never shown" not in guidelines

    def test_memory_examples_are_off_unless_asked_for(self, isolated_db, engine):
        series_id = db.create_series("Saga")
        db.record_translation_memory(series_id, "T1x", "Approved near")
        _scene("T", 2)
        _run({"series_id": series_id})
        assert "APPROVED EXAMPLES" not in engine.batches[0]["context"]["style_guidelines"]

    def test_memory_examples_need_a_series(self, isolated_db):
        with pytest.raises(InvalidInputError):
            lab.check_config("translation", {"engine": "claude", "options": {"memory_examples": True}})

    @pytest.mark.parametrize("raw", [{"temperature": -0.1}, {"temperature": 2.5}, {"temperature": True},
                                     {"temperature": "0.3"}, {"memory_examples": "yes"}])
    def test_bad_temperature_and_example_values_are_refused(self, isolated_db, raw):
        with pytest.raises(InvalidInputError):
            lab.check_config("translation", {"engine": "ollama", "options": raw})

    def test_a_temperature_is_refused_for_an_engine_that_would_reject_it(self, isolated_db):
        with pytest.raises(InvalidInputError):
            lab.check_config("translation", {"engine": "claude", "options": {"temperature": 0.3}})
        cfg = lab.check_config("translation", {"engine": "ollama", "options": {"temperature": 0.3}})
        assert cfg["options"]["temperature"] == 0.3

    def test_the_temperature_reaches_the_engine_and_unset_sends_none(self, isolated_db, engine, monkeypatch):
        monkeypatch.setattr(scene, "TEMPERATURE_ENGINES", ("claude",))
        _scene("T", 2)
        _run({"temperature": 0.3})
        assert engine.batches[0]["context"]["temperature"] == 0.3
        engine.batches.clear()
        _run({})
        assert engine.batches[0]["context"]["temperature"] is None

    def test_a_run_that_sets_neither_records_the_options_it_did_before(self, isolated_db, engine):
        _scene("T", 2)
        recorded = lab.get_run(_run({}))["run"]["context_settings"]["translate_options"]
        assert {"memory_examples", "temperature"}.isdisjoint(recorded)

    def test_a_run_at_the_old_values_of_the_switches_keeps_its_setup_key(self, isolated_db, engine):
        _scene("T", 2)
        recorded = lab.get_run(_run({}))["run"]["context_settings"]["translate_options"]
        assert {"episode_brief", "female_pronouns", "genre_notes"}.isdisjoint(recorded)
        changed = lab.get_run(_run({"female_pronouns": True, "genre_notes": False}))["run"]
        assert changed["context_settings"]["translate_options"]["genre_notes"] is False
        assert changed["context_settings"]["translate_changes"] == {"female_pronouns": True, "genre_notes": False}

    def test_the_pronoun_and_genre_switches_reach_the_guidelines(self, isolated_db, engine):
        from translate.translation_guide import BAIHE_SPECIFIC_GUIDANCE, FEMALE_PRONOUN_DEFAULT_GUIDANCE
        _scene("T", 2)
        _run({})
        plain = engine.batches[0]["context"]["style_guidelines"]
        assert BAIHE_SPECIFIC_GUIDANCE in plain and FEMALE_PRONOUN_DEFAULT_GUIDANCE not in plain
        engine.batches.clear()
        _run({"female_pronouns": True, "genre_notes": False})
        changed = engine.batches[0]["context"]["style_guidelines"]
        assert FEMALE_PRONOUN_DEFAULT_GUIDANCE in changed and BAIHE_SPECIFIC_GUIDANCE not in changed

    def test_the_episode_brief_is_read_once_per_scene_and_reaches_every_batch(self, isolated_db, engine, monkeypatch):
        reads, seen_terms = [], []
        monkeypatch.setattr(scene.llm_tasks, "generate_episode_brief",
                            lambda lines, eng, meta, **kw: (reads.append([ln.zh for ln in lines]),
                                                            seen_terms.append("glossary_terms" in kw))
                            and "Lin is the boss.")
        _scene("T", 4)
        _run({"batch_size": 2, "episode_brief": True})
        assert reads == [["T1", "T2", "T3", "T4"]]
        assert len(engine.batches) == 2
        assert seen_terms == [True]
        assert all("Lin is the boss." in b["context"]["style_guidelines"] + str(b["context"]) for b in engine.batches)

    def test_a_failed_brief_leaves_the_arm_scored_without_one(self, isolated_db, engine, monkeypatch):
        def fail(*a, **k):
            raise RuntimeError("boom")
        monkeypatch.setattr(scene.llm_tasks, "generate_episode_brief", fail)
        _scene("T", 2)
        sid = _run({"episode_brief": True})
        assert lab.get_run(sid)["run"]["scored_count"] == 2

    def test_the_brief_is_priced_into_the_estimate_and_counts_against_the_cap(self, isolated_db, engine, monkeypatch):
        _scene("T", 6)
        cost = lambda o: lab.estimate("translation", [{"engine": "claude", "options": o}])["estimated_cost_usd"]
        assert cost({"episode_brief": True}) > cost({})
        # Reflect repeats the batches, not the pre-read.
        extra = cost({"episode_brief": True}) - cost({})
        assert cost({"episode_brief": True, "reflect": True}) - cost({"reflect": True}) == pytest.approx(extra)

    def test_the_older_run_is_unchanged_without_options(self, isolated_db, engine):
        _scene("T", 3)
        lab.start_run("translation", [{"engine": "claude"}])
        wait_for_job(lab.JOB_ID, timeout=15)
        assert [b["lines"] for b in engine.batches] == [["T1"], ["T2"], ["T3"]]

    def test_each_case_is_scored_and_spend_is_logged_once(self, isolated_db, engine):
        _scene("T", 4)
        before = db.get_month_spend()
        sid = _run({"batch_size": 2})
        results = lab.get_run(sid)["results"]
        assert len(results) == 4 and all(r["score"] == 1.0 for r in results)
        run = lab.get_run(sid)["run"]
        assert run["total_cost_usd"] == pytest.approx(sum(r["cost_usd"] for r in results))
        assert db.get_month_spend() - before == pytest.approx(run["total_cost_usd"])

    def test_a_scene_the_engine_cannot_translate_is_a_failed_case(self, isolated_db, engine, monkeypatch):
        class Down(SceneEngine):
            def translate_batch(self, zh_lines, context):
                raise RuntimeError("boom abcd-secret-1234")
        monkeypatch.setitem(engine_registry.ENGINES, "claude", Down)
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "abcd-secret-1234")
        _scene("T", 2)
        sid = _run({})
        results = lab.get_run(sid)["results"]
        assert all(r["score"] == 0.0 and r["error"] for r in results)
        assert "abcd-secret-1234" not in json.dumps(results)

    def test_estimate_grows_with_context_and_reflect(self, isolated_db, engine):
        _scene("T", 6)
        cost = lambda o: lab.estimate("translation", [{"engine": "claude", "options": o}])["estimated_cost_usd"]
        plain = cost({"context_window": 0, "context_window_ahead": 0})
        assert cost({"context_window": 20, "context_window_ahead": 10}) > plain
        assert cost({"context_window": 0, "context_window_ahead": 0, "reflect": True}) == pytest.approx(plain * 3)
        assert cost({"batch_size": 1, "context_window": 0, "context_window_ahead": 0}) > plain

    def test_refused_when_the_estimate_is_above_the_cap(self, isolated_db, engine, monkeypatch):
        _scene("T", 6)
        monkeypatch.setattr(lab.settings_service, "get_monthly_cap_usd", lambda: 0.0000001)
        with pytest.raises(UnsupportedOperationError):
            lab.start_run("translation", [{"engine": "claude", "options": {}}])

    def _capped_run(self, monkeypatch, max_cost_usd):
        monkeypatch.setattr(lab.settings_service, "get_monthly_cap_usd", lambda: 100.0)
        monkeypatch.setattr(lab, "estimate", lambda *a, **k: {"monthly_refusal": None, "estimate_above_cap": False,
                                                              "estimated_cost_usd": 0})
        started = lab.start_run("translation", [{"engine": "claude", "options": {"batch_size": 1}}],
                                max_cost_usd=max_cost_usd)
        wait_for_job(lab.JOB_ID, timeout=15)
        sid = started["session_ids"][0]
        return lab.get_run(sid)["run"], lab.get_run(sid)["results"]

    def test_the_run_stops_at_the_cap_mid_scene(self, isolated_db, engine, monkeypatch):
        _scene("T", 6)
        # Room for two of the six one-line batches, each billed like SceneEngine's 1000 + 1000 tokens.
        batch = pricing.estimate_cost_for_engine(SceneEngine(), 1000, 1000)
        run, results = self._capped_run(monkeypatch, batch * 2.5)
        assert run["status"] == "stopped_cap" and run["note"] == "Stopped at the spending cap."
        assert 0 < len(engine.batches) < 6
        assert len(results) == len(engine.batches) and all(not r["error"] for r in results)

    def test_a_cap_too_small_for_the_first_batch_stops_the_run_at_the_cap(self, isolated_db, engine, monkeypatch):
        _scene("T", 6)
        run, results = self._capped_run(monkeypatch, 0.0000001)
        assert run["status"] == "stopped_cap" and run["note"] == "Stopped at the spending cap."
        assert engine.batches == [] and results == []

    def test_the_cap_counts_a_scene_when_it_is_translated_not_as_its_cases_are_read(self, isolated_db, engine, monkeypatch):
        # Cases of three titles interleaved by id: reading A1 pays for all of A, so the cap must already be
        # used up by B1 even though only one of A's cases has been read.
        rows = [{"label": f"{t}{i}", "stage": "translation", "content_type": "audio_drama", "source_language": "zh",
                 "source_text": f"{t}{i}", "reference_text": f"EN {t}{i}", "tier": "application", "set_name": "s",
                 "title": t, "scene_order": i} for i in (1, 2) for t in "ABC"]
        db.create_benchmark_clip_cases(rows)
        batch = pricing.estimate_cost_for_engine(SceneEngine(), 1000, 1000)
        monkeypatch.setattr(lab.settings_service, "get_monthly_cap_usd", lambda: 100.0)
        monkeypatch.setattr(lab, "estimate", lambda *a, **k: {"monthly_refusal": None, "estimate_above_cap": False,
                                                              "estimated_cost_usd": 0})
        before = db.get_month_spend()
        started = lab.start_run("translation", [{"engine": "claude", "options": {"batch_size": 6}}],
                                max_cost_usd=batch * 0.8)
        wait_for_job(lab.JOB_ID, timeout=15)
        run = lab.get_run(started["session_ids"][0])["run"]
        assert run["status"] == "stopped_cap" and len(engine.batches) == 1
        assert run["total_cost_usd"] == pytest.approx(db.get_month_spend() - before)


class TestSceneBugHunt:
    def test_a_title_is_one_scene_per_set_and_language(self, isolated_db):
        _scene("T", 2, set_name="v1")
        _scene("T", 2, set_name="v2")
        _scene("T", 2, set_name="v1", language="ko", start=10)
        groups = scene.scenes(db.list_benchmark_cases("translation"))
        assert sorted(len(g) for g in groups) == [2, 2, 2]
        assert all(len({(c["set_name"], c["source_language"]) for c in g}) == 1 for g in groups)

    def test_lines_left_unsent_after_a_run_ending_error_carry_its_reason(self, isolated_db, engine, monkeypatch):
        class Expired(SceneEngine):
            def translate_batch(self, zh_lines, context):
                err = RuntimeError("quota used up abcd-secret-1234")
                err.stops_run = True
                raise err
        monkeypatch.setitem(engine_registry.ENGINES, "claude", Expired)
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "abcd-secret-1234")
        _scene("T", 3)
        results = lab.get_run(_run({"batch_size": 1}))["results"]
        assert len(results) == 3
        assert all("quota used up" in r["error"] for r in results)
        assert "abcd-secret-1234" not in json.dumps(results)

    def test_an_error_on_an_earlier_batch_is_not_blamed_for_a_later_empty_line(self, isolated_db, engine, monkeypatch):
        class Picky(SceneEngine):
            def translate_batch(self, zh_lines, context):
                if zh_lines == ["T1"]:
                    raise RuntimeError("blocked by the content filter")
                return ["" if z == "T2" else f"EN {z}" for z in zh_lines]
        monkeypatch.setitem(engine_registry.ENGINES, "claude", Picky)
        _scene("T", 3)
        errors = {r["case_label"]: r["error"] or "" for r in lab.get_run(_run({"batch_size": 1}))["results"]}
        assert "content filter" in errors["T #1"] and not errors["T #3"]
        assert "content filter" not in errors["T #2"]


class TestCjkEstimate:
    OPTIONS = {"batch_size": 5, "context_window": 0, "context_window_ahead": 0, "memory_examples": False,
               "reflect": False, "series_id": None, "episode_brief": False}

    def _cost(self, monkeypatch, text, guidelines="", context=0):
        probe = type("P", (), {"name": "claude", "model": "claude-sonnet-5-5", "free_tier": False,
                               "supports_reference": True})()
        monkeypatch.setattr(scene, "style_context", lambda options, examples=None: (None, guidelines))
        cases = [{"id": i, "source_text": text, "title": "T", "scene_order": i} for i in range(5)]
        return scene.estimate_cost(probe, dict(self.OPTIONS, context_window=context), cases)

    def test_cjk_style_guidelines_cost_more_than_latin_ones(self, monkeypatch):
        assert self._cost(monkeypatch, "x", "术" * 3000) > self._cost(monkeypatch, "x", "a" * 3000)

    def test_cjk_context_lines_cost_more_than_latin_ones(self, monkeypatch):
        def grown(text):
            return self._cost(monkeypatch, text, context=20) - self._cost(monkeypatch, text)
        assert grown("你" * 200) > grown("a" * 200) * 2
