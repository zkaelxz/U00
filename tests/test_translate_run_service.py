"""Tests for services/translate_run_service.py (Migration Slice 39)."""
import json

import pytest

import db
from engine_backends import engine_registry
from engine_backends import gemini as engine_gemini
from engine_backends import local as engine_local
from core import Line
from services import settings_service, translate_run_service as svc
from lib.errors import (InvalidInputError, NotFoundError,
                                      UnsupportedOperationError)
from tests.saved_settings import patch_setting


pytestmark = pytest.mark.usefixtures("isolated_db")


def _drama(**fields):
    return db.create_drama(title_zh="D", **fields)


def _seed(did, texts):
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=z, en=en)
                        for i, (z, en) in enumerate(texts)])


@pytest.fixture(autouse=True)
def _no_ollama_probe(monkeypatch):
    """No test here touches the network: the Ollama health check is
    stubbed (unreachable) unless a test swaps in its own."""
    monkeypatch.setattr(engine_local, "check_ollama_reachable", lambda url: False)


@pytest.fixture
def cap(monkeypatch):
    """Sets the resolved monthly cap and month spend."""
    def _set(cap_usd, spend=0.0):
        real = settings_service.resolve_key
        monkeypatch.setattr(settings_service, "resolve_key",
                            lambda k, *a, **kw: str(cap_usd) if k == "monthly_cap_usd" else real(k, *a, **kw))
        monkeypatch.setattr(db, "get_month_spend", lambda *a, **kw: spend)
    return _set


def test_unknown_drama(isolated_db):
    with pytest.raises(NotFoundError):
        svc.get_translate_config(999)
    with pytest.raises(NotFoundError):
        svc.estimate_translate_cost(999)


def test_config_defaults_audio_vs_novel(isolated_db):
    a = svc.get_translate_config(_drama())
    # The default engine is Claude Sonnet, which keeps the standard batch size.
    assert a["defaults"] == {"context_window": 10, "context_window_ahead": 6, "batch_size": 30}
    assert a["default_style_preset"] == "audio_drama"
    assert a["translation_engine"] == "claude"
    n = svc.get_translate_config(_drama(content_mode="novel_narration"))
    assert n["defaults"] == {"context_window": 30, "context_window_ahead": 15, "batch_size": 30}
    assert n["default_style_preset"] == "novel"
    assert {"key": "novel", "label": "Novel / prose"} in [{"key": p["key"], "label": p["label"]} for p in n["style_presets"]]
    assert "en-US" in n["locales"]
    assert {t["key"] for t in n["workflow_tiers"]} == set(engine_registry.WORKFLOW_TIERS)


def test_counts(isolated_db):
    did = _drama()
    _seed(did, [("你好", "hi"), ("再见", ""), ("谢谢", "")])
    cfg = svc.get_translate_config(did)
    assert cfg["line_count"] == 3 and cfg["untranslated_count"] == 2


def test_novel_reference_flag_never_text(isolated_db):
    import os
    did = _drama(novel_reference_filename="ref.txt")
    assert svc.get_translate_config(did)["has_novel_reference"] is False
    with open(os.path.join(db.drama_dir(did), "ref.txt"), "w", encoding="utf-8") as f:
        f.write("SECRET-NOVEL-TEXT")
    cfg = svc.get_translate_config(did)
    assert cfg["has_novel_reference"] is True
    assert "SECRET-NOVEL-TEXT" not in json.dumps(cfg)


def test_last_translate_errors_parsing(isolated_db):
    assert svc.get_translate_config(_drama())["last_translate_errors"] is None
    ok = _drama(last_translate_errors=json.dumps([1, 2]))
    assert svc.get_translate_config(ok)["last_translate_errors"] == [1, 2]
    bad = _drama(last_translate_errors="{not json")
    assert svc.get_translate_config(bad)["last_translate_errors"] is None


@pytest.mark.parametrize("cap_usd", [0, 12.5])
def test_month_spend_reported_with_or_without_a_cap(isolated_db, cap, cap_usd):
    cap(cap_usd, spend=4.25)
    cfg = svc.get_translate_config(_drama())
    assert cfg["monthly_cap_usd"] == float(cap_usd)
    assert cfg["month_spend"] == 4.25


def test_no_secret_leak_and_cap_from_resolved(isolated_db, monkeypatch):
    secrets = {"claude": "sk-ant-FAKE1", "deepseek": "sk-ds-FAKE2", "monthly_cap_usd": "12.5"}
    monkeypatch.setattr(settings_service, "resolve_key", lambda k, *a, **kw: secrets.get(k))
    monkeypatch.setattr(db, "get_month_spend", lambda *a, **kw: 3.0)
    cfg = svc.get_translate_config(_drama())
    dumped = json.dumps(cfg)
    assert "FAKE1" not in dumped and "FAKE2" not in dumped
    assert cfg["monthly_cap_usd"] == 12.5 and cfg["month_spend"] == 3.0
    assert cfg["cap_applies_by_engine"]["claude"] is True
    assert cfg["cap_applies_by_engine"]["ollama"] is True
    assert "claude" in cfg["bulk_supported_engines"]


def test_estimate_relationships(isolated_db, cap, monkeypatch, free_engine):
    # A free summary engine, so the ratios below are the translation's alone.
    patch_setting(monkeypatch, "episode_summary_engine", free_engine)
    cap(0)
    did = _drama()
    _seed(did, [("你好世界" * 50, ""), ("再见" * 50, "bye")])
    plain = svc.estimate_translate_cost(did, "claude")
    assert plain["target_line_count"] == 1 and plain["estimated_usd"] > 0
    assert plain["cap_applies"] is True and plain["free"] is False
    # Check and revise was removed: asking for it prices a normal run.
    refl = svc.estimate_translate_cost(did, "claude", reflect=True)
    assert refl["estimated_usd"] == pytest.approx(plain["estimated_usd"])
    bulk = svc.estimate_translate_cost(did, "claude", bulk=True)
    assert bulk["estimated_usd"] == pytest.approx(plain["estimated_usd"] * 0.5)
    forced = svc.estimate_translate_cost(did, "claude", force_retranslate=True)
    assert forced["target_line_count"] == 2
    assert forced["estimated_usd"] > plain["estimated_usd"]


def test_estimate_uses_the_runs_own_batch_size(isolated_db, cap):
    cap(0)
    did = _drama()
    _seed(did, [("你好世界" * 5, "")] * 40)
    default = svc.estimate_translate_cost(did, "claude")["estimated_usd"]
    small = svc.estimate_translate_cost(did, "claude", batch_size=2)["estimated_usd"]
    one = svc.estimate_translate_cost(did, "claude", batch_size=svc.MAX_BATCH_SIZE)["estimated_usd"]
    assert small > default >= one


def test_free_engines(isolated_db, cap, monkeypatch, free_engine):
    patch_setting(monkeypatch, "gemini_free_tier", True)  # a request alone can't grant the free tier
    patch_setting(monkeypatch, "episode_summary_engine", free_engine)  # the default Claude summary is paid
    cap(0)
    did = _drama()
    _seed(did, [("你好" * 20, "")])
    for name in ("fake", free_engine, "fake_mt"):
        r = svc.estimate_translate_cost(did, name)
        assert r["free"] is True and not r["estimated_usd"] and r["cap_applies"] is False
    g = svc.estimate_translate_cost(did, "gemini", gemini_free_tier=True)
    assert g["free"] is True and g["estimated_usd"] == 0.0 and g["cap_applies"] is False
    # Ollama runs hosted tags only, so it is billed and the cap applies.
    o = svc.estimate_translate_cost(did, "ollama")
    assert o["free"] is False and o["cap_applies"] is True


def test_monthly_refusal_and_above_cap(isolated_db, cap):
    did = _drama()
    _seed(did, [("你好世界" * 500, "")])
    cap(5.0, spend=5.0)
    r = svc.estimate_translate_cost(did, "claude")
    assert r["monthly_refusal"] is True
    cap(1000.0, spend=0.0)
    r = svc.estimate_translate_cost(did, "claude", job_cost_cap_usd=0.0001)
    assert r["effective_cap_usd"] == 0.0001
    assert r["monthly_refusal"] is False and r["estimate_above_cap"] is True
    r = svc.estimate_translate_cost(did, "claude")
    assert r["effective_cap_usd"] == 1000.0 and r["estimate_above_cap"] is False


def test_confirm_amount_is_the_setting_or_a_tenth_of_what_is_left(isolated_db, cap, free_engine):
    did = _drama()
    _seed(did, [("你好", "")])
    cap(0.0)
    assert svc.estimate_translate_cost(did, "claude")["confirm_above_usd"] is None
    assert svc.get_translate_config(did)["confirm_paid_run_usd"] == 0.0
    settings_service.set_settings({"confirm_paid_run_usd": 0.5})
    assert svc.get_translate_config(did)["confirm_paid_run_usd"] == 0.5
    assert svc.estimate_translate_cost(did, "claude")["confirm_above_usd"] == 0.5
    cap(60.0, spend=36.4)
    assert svc.estimate_translate_cost(did, "claude")["confirm_above_usd"] == 0.5
    cap(60.0, spend=58.0)
    assert svc.estimate_translate_cost(did, "claude")["confirm_above_usd"] == 0.2
    assert svc.estimate_translate_cost(did, free_engine)["confirm_above_usd"] is None


@pytest.mark.parametrize("engine", ["deepl", "google", "libretranslate", "nllb"])
def test_a_removed_engine_is_refused_with_a_clear_message(isolated_db, engine):
    did = _drama()
    _seed(did, [("你好", "")])
    with pytest.raises(InvalidInputError, match="was removed"):
        svc.estimate_translate_cost(did, engine)
    with pytest.raises(InvalidInputError, match="was removed"):
        svc.start_translate_run(did, engine_name=engine)


def test_validation(isolated_db, monkeypatch):
    patch_setting(monkeypatch, "gemini_free_tier", True)
    did = _drama()
    with pytest.raises(InvalidInputError):
        svc.estimate_translate_cost(did, "nope")
    svc.estimate_translate_cost(did, "fake_mt", reflect=True)   # ignored, so no longer refused
    bad = next(iter(engine_gemini.GEMINI_FREE_TIER_UNAVAILABLE_MODELS))
    with pytest.raises(UnsupportedOperationError):
        svc.estimate_translate_cost(did, "gemini", model=bad, gemini_free_tier=True)
    with pytest.raises(InvalidInputError):
        svc.estimate_translate_cost(did, "claude", job_cost_cap_usd=-1)


def test_h3_config_does_not_create_folder(isolated_db):
    import os
    did = _drama(novel_reference_filename="novel.txt")
    folder = os.path.join(db.DRAMAS_DIR, str(did))
    assert not os.path.exists(folder)
    assert svc.get_translate_config(did)["has_novel_reference"] is False
    assert not os.path.exists(folder)


def test_config_reports_ollama_reachable_boolean_only(isolated_db, monkeypatch):
    """Parity X24: a boolean from check_ollama_reachable against the
    configured URL; the URL itself is never in the config."""
    seen = []
    real = settings_service.resolve_key
    monkeypatch.setattr(settings_service, "resolve_key",
                        lambda k, *a, **kw: "http://10.9.8.7:11434" if k == "ollama_url"
                        else real(k, *a, **kw))
    monkeypatch.setattr(engine_local, "check_ollama_reachable",
                        lambda url: seen.append(url) or True)
    cfg = svc.get_translate_config(_drama(translation_engine="ollama"))
    assert cfg["ollama_reachable"] is True and seen == ["http://10.9.8.7:11434"]
    assert "10.9.8.7" not in json.dumps(cfg)
    monkeypatch.setattr(engine_local, "check_ollama_reachable", lambda url: False)
    assert svc.get_translate_config(_drama(translation_engine="ollama"))["ollama_reachable"] is False


def test_config_probes_ollama_only_for_an_ollama_drama(isolated_db, monkeypatch):
    """Review fix: the health check is a network call, so a drama on
    another engine (or the default engine, when it isn't Ollama) gets
    None -- not probed -- and no request is made."""
    seen = []
    monkeypatch.setattr(engine_local, "check_ollama_reachable",
                        lambda url: seen.append(url) or True)
    assert svc.get_translate_config(_drama(translation_engine="claude"))["ollama_reachable"] is None
    patch_setting(monkeypatch, "default_engine", "gemini")
    assert svc.get_translate_config(_drama(translation_engine=None))["ollama_reachable"] is None
    assert seen == []
    patch_setting(monkeypatch, "default_engine", "ollama")
    assert svc.get_translate_config(_drama(translation_engine=None))["ollama_reachable"] is True
    assert len(seen) == 1


def test_api_config_carries_ollama_reachable(isolated_db, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from api.api_config import ApiSettings
    from api.server import create_app
    monkeypatch.setattr(engine_local, "check_ollama_reachable", lambda url: True)
    c = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    r = c.get(f"/api/translate-run/dramas/{_drama(translation_engine='ollama')}/config")
    assert r.status_code == 200 and r.json()["ollama_reachable"] is True
    r = c.get(f"/api/translate-run/dramas/{_drama(translation_engine='claude')}/config")
    assert r.status_code == 200 and r.json()["ollama_reachable"] is None


def test_summary_engine_build_failure_is_logged_without_key(isolated_db, monkeypatch):
    import applog
    from engine_backends import engine_registry
    from services import translate_service, translate_run_service as trs
    seen = []

    class Log:
        def warning(self, msg, *args):
            seen.append(msg % args)
    monkeypatch.setattr(applog, "get_logger", lambda: Log())
    patch_setting(monkeypatch, "episode_summary_engine", "claude")
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda c: "k")

    def boom(*a, **k):
        raise ValueError("bad config sk-ant-abcdefghijklmnopqrstuvwxyz0123")
    monkeypatch.setattr(engine_registry, "get_engine", boom)
    assert trs.pick_summary_engine() == (None, None)
    assert len(seen) == 1 and "bad config" in seen[0] and "sk-ant-abcdef" not in seen[0]


_OK = dict(locale="en-US", style_preset="audio_drama", context_window=6,
           context_window_ahead=3, batch_size=20, job_cost_cap_usd=None, gemini_free_tier=False)


@pytest.mark.parametrize("override,error,text", [
    (dict(locale="xx"), InvalidInputError, "Unknown English variant."),
    (dict(style_preset="nope"), InvalidInputError, "Unknown style preset."),
    (dict(job_cost_cap_usd=-1), InvalidInputError, "can't be negative"),
    (dict(context_window=-1), InvalidInputError, "out of range"),
    (dict(context_window_ahead=-1), InvalidInputError, "out of range"),
    (dict(batch_size=0), InvalidInputError, "out of range"),
    (dict(batch_size=svc.MAX_BATCH_SIZE + 1), InvalidInputError, "Batch size can't be more"),
    (dict(model="not-a-model"), InvalidInputError, "isn't offered"),
])
def test_validate_run_options_refuses_bad_values(override, error, text):
    kwargs = {**_OK, **override}
    model = kwargs.pop("model", None)
    with pytest.raises(error, match=text):
        svc.validate_run_options("claude", model, **kwargs)


def test_validate_run_options_blocks_gemini_free_tier_models():
    model = sorted(engine_gemini.GEMINI_FREE_TIER_UNAVAILABLE_MODELS)[0]
    with pytest.raises(UnsupportedOperationError, match="free tier"):
        svc.validate_run_options("gemini", model, **{**_OK, "gemini_free_tier": True})
    svc.validate_run_options("gemini", model, **_OK)


def test_validate_run_options_accepts_the_defaults():
    svc.validate_run_options("claude", None, **_OK)


def _started_run_sizes(monkeypatch, did, **sizes):
    """Starts a run with the job launch captured and returns the
    (context_window, context_window_ahead, batch_size) it was given."""
    seen = {}

    def fake_start_job(job_id, fn, *args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return True
    monkeypatch.setattr(svc.job_launch, "start_job", fake_start_job)
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: object())
    patch_setting(monkeypatch, "ollama_num_ctx_override", 0)
    svc.start_translate_run(did, engine_name="ollama", **sizes)
    return seen["args"][13], seen["kwargs"]["context_window_ahead"], seen["kwargs"]["batch_size"]


def test_new_run_uses_the_defaults_and_explicit_sizes_are_kept(isolated_db, monkeypatch):
    did = _drama()
    _seed(did, [("你好", "")])
    default_batch = engine_registry.default_batch_size(
        "ollama", engine_registry.effective_default_model("ollama"))
    assert _started_run_sizes(monkeypatch, did) == (10, 6, default_batch)
    assert _started_run_sizes(monkeypatch, did, context_window=6, context_window_ahead=3,
                              batch_size=20) == (6, 3, 20)


def test_only_a_chosen_batch_size_lifts_the_novel_character_budget(isolated_db, monkeypatch):
    did = _drama()
    _seed(did, [("你好", "")])
    budgets = []
    monkeypatch.setattr(svc.job_launch, "start_job",
                        lambda *a, **k: budgets.append(k["novel_char_budget"]) or True)
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: object())
    patch_setting(monkeypatch, "ollama_num_ctx_override", 0)
    svc.start_translate_run(did, engine_name="ollama")
    svc.start_translate_run(did, engine_name="ollama", batch_size=20)
    assert budgets == [True, False]


def test_config_reports_the_titles_saved_toggles_and_none_before_a_choice(isolated_db):
    did = isolated_db.create_drama(title_zh="D")
    cfg = svc.get_translate_config(did)
    assert (cfg["default_female_pronouns"], cfg["include_genre_notes"]) == (None, None)
    isolated_db.update_drama(did, default_female_pronouns=1, include_genre_notes=0)
    cfg = svc.get_translate_config(did)
    assert (cfg["default_female_pronouns"], cfg["include_genre_notes"]) == (True, False)


def test_translate_by_sentence_is_off_until_chosen_then_round_trips(isolated_db):
    from services import drama_service
    did = isolated_db.create_drama(title_zh="D")
    assert svc.get_translate_config(did)["translate_by_sentence"] is None
    drama_service.update_drama_metadata(did, translate_by_sentence=True)
    assert svc.get_translate_config(did)["translate_by_sentence"] is True
    assert isolated_db.get_drama(did)["translate_by_sentence"] == 1
    drama_service.update_drama_metadata(did, translate_by_sentence=False)
    assert svc.get_translate_config(did)["translate_by_sentence"] is False


def test_save_style_toggles_stores_translate_by_sentence_and_none_keeps_it(isolated_db):
    did = isolated_db.create_drama(title_zh="D")
    svc.save_style_toggles(did, translate_by_sentence=True)
    svc.save_style_toggles(did, include_genre_notes=False)
    assert isolated_db.get_drama(did)["translate_by_sentence"] == 1


@pytest.mark.parametrize("engine, model, expected", [
    ("claude", "claude-sonnet-5-5", 30),          # lost lines at 60 in repeat tests
    ("claude", "claude-opus-5-5", 30),
    ("claude", "claude-fable-5-1", 30),
    ("claude", None, 30),                         # the engine's default model is Sonnet
    ("claude", "claude-haiku-4-5-20251001", 30),  # small model
    ("gemini", "gemini-pro-latest", 60),
    ("gemini", "gemini-flash-latest", 30),
    ("gemini", "gemini-flash-lite-latest", 30),
    ("gemini", None, 30),                         # default model is Flash-Lite
    ("openai", "gpt-6.1-sol", 30),                # not tested at 60 yet
    ("deepseek", None, 90),
    ("deepseek", "deepseek-v4-flash", 90),
    ("ollama", "gemma4:31b-cloud", 90),
    ("ollama", "gemma4:31b", 30),                 # local 31b not tested at 90
    ("ollama", "translategemma:12b", 30),                   # local
    ("no-such-engine", "claude-sonnet-5-5", 30),  # unknown engine: safe default
    ("claude", "something-new", 30),              # unknown model: safe default
])
def test_default_batch_size_by_engine_and_model(isolated_db, engine, model, expected):
    assert engine_registry.default_batch_size(engine, model) == expected


def test_reflect_keeps_the_old_default_for_long_batch_models(isolated_db):
    assert engine_registry.default_batch_size("deepseek", reflect=True) == 30


def test_default_batch_size_accepts_an_engine_instance(isolated_db):
    strong = engine_registry.ENGINES["gemini"]("k", model="gemini-pro-latest")
    small = engine_registry.ENGINES["gemini"]("k", model="gemini-flash-latest")
    assert engine_registry.default_batch_size(strong) == 60
    assert engine_registry.default_batch_size(small) == 30
    assert engine_registry.default_batch_size(object()) == 30


def test_config_offers_a_batch_default_per_engine_and_model(isolated_db):
    table = svc.get_translate_config(_drama())["batch_size_defaults"]
    assert table["claude"]["claude-sonnet-5-5"] == 30 and table["claude"][""] == 30
    assert "claude-haiku-4-5-20251001" not in table["claude"]
    assert table["gemini"]["gemini-pro-latest"] == 60
    assert table["gemini"]["gemini-flash-lite-latest"] == 30


def test_config_default_follows_the_titles_engine(isolated_db):
    did = _drama(translation_engine="deepseek")
    assert svc.get_translate_config(did)["defaults"]["batch_size"] == 90


def _batch_size_validated(monkeypatch, did, **kw):
    seen = {}
    real = svc.validate_run_options

    def spy(*a, **k):
        seen["batch_size"] = k["batch_size"]
        return real(*a, **k)
    monkeypatch.setattr(svc, "validate_run_options", spy)
    try:
        svc.start_translate_run(did, **kw)
    except Exception:  # no API key in tests: only the resolved value matters
        pass
    return seen["batch_size"]


def test_run_without_a_batch_size_uses_the_engines_default(isolated_db, monkeypatch):
    did = _drama()
    assert _batch_size_validated(monkeypatch, did, engine_name="gemini",
                                 model="gemini-pro-latest") == 60
    assert _batch_size_validated(monkeypatch, did, engine_name="claude",
                                 model="claude-sonnet-5-5") == 30


def test_a_chosen_batch_size_is_never_overridden(isolated_db, monkeypatch):
    did = _drama()
    assert _batch_size_validated(monkeypatch, did, engine_name="claude",
                                 model="claude-sonnet-5-5", batch_size=25) == 25


def test_a_new_run_waits_while_a_cancelled_requests_provider_call_is_still_running(isolated_db, monkeypatch):
    from engine_backends import llm_tasks
    from lib.errors import ConflictError
    did = _drama()
    _seed(did, [("你好", "")])
    monkeypatch.setattr(llm_tasks, "abandoned_request_alive", lambda job_id: job_id == f"translate_{did}")

    with pytest.raises(ConflictError, match="still finishing"):
        svc.start_translate_run(did, engine_name="fake")


def test_a_saved_retired_gpt5_model_still_passes_the_model_check(isolated_db):
    svc._require_offered_model("openai", "gpt-5-mini")
    svc._require_offered_model("openai", "gpt-6-luna")
    with pytest.raises(InvalidInputError):
        svc._require_offered_model("openai", "gpt-4")


def test_estimate_counts_the_title_prompt_and_the_reply(isolated_db, cap, monkeypatch):
    patch_setting(monkeypatch, "episode_brief", False)
    cap(0)
    did = _drama()
    _seed(did, [("你好世界" * 5, "")] * 40)
    bare = svc.estimate_translate_cost(did, "claude")["estimated_usd"]
    db.update_drama(did, project_instructions="Keep every name in pinyin. " * 400)
    with_notes = svc.estimate_translate_cost(did, "claude")["estimated_usd"]
    assert with_notes > bare  # the title's own instructions ride in every batch


def test_estimate_counts_the_pre_read_and_a_paid_summary(isolated_db, cap, monkeypatch):
    cap(0)
    did = _drama()
    _seed(did, [("你好世界" * 5, "")] * 40)
    patch_setting(monkeypatch, "episode_brief", False)
    patch_setting(monkeypatch, "episode_summary_engine", "ollama")
    base = svc.estimate_translate_cost(did, "claude")["estimated_usd"]
    patch_setting(monkeypatch, "episode_brief", True)
    with_brief = svc.estimate_translate_cost(did, "claude")["estimated_usd"]
    assert with_brief > base
    # A saved brief is read, not written again, and a line-scoped run never writes one.
    db.update_drama(did, episode_brief="Saved by hand.")
    saved = svc.estimate_translate_cost(did, "claude")["estimated_usd"]
    assert base <= saved < with_brief  # carried in each batch, but no extra call
    db.update_drama(did, episode_brief=None)
    patch_setting(monkeypatch, "episode_summary_engine", "claude")
    with_summary = svc.estimate_translate_cost(did, "claude")["estimated_usd"]
    assert with_summary > with_brief


def test_estimate_prices_the_source_match_judge_apart_when_it_would_run(isolated_db, cap, monkeypatch):
    from engine_backends import alignment_judge, pricing
    cap(0)
    did = _drama()
    # 427 lines, the size of the owner's measured range; the one-character line is never checked.
    _seed(did, [("你好世界你好", "")] * 427 + [("嗯", "")])
    patch_setting(monkeypatch, "translate_alignment_check", True)
    monkeypatch.setattr(settings_service, "source_match_model_present", lambda: True)
    plain = svc.estimate_translate_cost(did, "claude", model="claude-sonnet-5-5")
    assert plain["alignment_check_usd"] == pytest.approx(pricing.estimate_cost(
        "claude-sonnet-5-5", *alignment_judge.estimate_tokens(427)))
    assert plain["alignment_check_usd"] == pytest.approx(0.03, rel=0.1)
    deepseek = svc.estimate_translate_cost(did, "deepseek")["alignment_check_usd"]
    assert 0 < deepseek < plain["alignment_check_usd"]
    # The translation's own figure leaves it out, so the run's cap check is unchanged.
    patch_setting(monkeypatch, "translate_alignment_check", False)
    off = svc.estimate_translate_cost(did, "claude", model="claude-sonnet-5-5")
    assert off["alignment_check_usd"] is None
    assert off["estimated_usd"] == pytest.approx(plain["estimated_usd"])


def test_estimate_leaves_the_judge_out_when_it_would_not_run(isolated_db, cap, monkeypatch, free_engine):
    cap(0)
    did = _drama()
    _seed(did, [("你好世界你好", "")] * 20)
    patch_setting(monkeypatch, "translate_alignment_check", True)
    present = {"yes": True}
    monkeypatch.setattr(settings_service, "source_match_model_present", lambda: present["yes"])
    assert svc.estimate_translate_cost(did, "claude", bulk=True)["alignment_check_usd"] is None
    assert svc.estimate_translate_cost(did, free_engine)["alignment_check_usd"] is None  # free on this PC
    present["yes"] = False  # without bge-m3 the check stops before the judge
    assert svc.estimate_translate_cost(did, "claude")["alignment_check_usd"] is None


class TestMemberLimitInTheRunBudget:
    """A member's own limit is part of the run's budget, so parallel lanes
    can't each land a batch past it before the after-spend stop fires."""

    @pytest.fixture
    def member(self, isolated_db, cap, monkeypatch):
        from services import auth_service, translate_service
        monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: "k")
        uid = auth_service.add_user("kid@example.com")["id"]
        auth_service.admin_set_paid_limit(uid, 2.0)
        with db.spending_for(uid):
            db.log_usage(None, "claude", "m", "translate", 1, 1, 1.5)
        return uid

    def _caps(self, uid, job_cap=None, chain=None, engine="claude", model=None):
        with db.spending_for(uid):
            return svc._build_engine_chain(engine, model, chain, False, job_cap)[2]

    def test_the_budget_is_the_smaller_of_the_monthly_cap_and_the_members_room(self, member, cap):
        cap(10.0)
        assert self._caps(member) == [pytest.approx(0.5)]
        assert self._caps(member, job_cap=0.2) == [pytest.approx(0.2)]
        cap(0.3, spend=0.0)
        assert self._caps(member) == [pytest.approx(0.3)]
        cap(0)    # no monthly cap: the member's room alone
        assert self._caps(member) == [pytest.approx(0.5)]

    def test_free_engines_get_no_budget_and_the_pc_owner_no_member_room(self, member, cap, free_engine):
        cap(10.0)
        assert self._caps(member, engine=free_engine) == [None]
        assert self._caps(member, engine="ollama", model="qwen3:8b") == [pytest.approx(0.5)]
        assert self._caps(member, engine="ollama", model="gpt-oss:120b-cloud") == [pytest.approx(0.5)]
        assert self._caps(None) == [pytest.approx(10.0)]

    def test_an_omitted_model_on_a_hosted_default_gets_the_budget(self, member, cap, monkeypatch):
        from engine_backends import engine_registry
        cap(10.0)
        monkeypatch.setattr(engine_registry, "effective_default_model",
                            lambda name: "gemma4:31b-cloud" if name == "ollama" else None)
        assert self._caps(member, engine="ollama", model=None) == [pytest.approx(0.5)]

    def test_a_used_up_limit_refuses_the_run(self, member, cap, free_engine):
        cap(10.0)
        with db.spending_for(member):
            db.log_usage(None, "claude", "m", "translate", 1, 1, 0.5)
        with pytest.raises(UnsupportedOperationError, match="monthly spending limit"):
            self._caps(member)
        with pytest.raises(UnsupportedOperationError, match="monthly spending limit"):
            self._caps(member, engine="ollama", model="gpt-oss:120b-cloud")
        # Free engines keep working once the limit is used up.
        assert self._caps(member, engine=free_engine) == [None]


# --- DeepSeek balance warning before a run ------------------------------------------------

from lib.http import Response  # noqa: E402
from services import translate_run_options as run_options  # noqa: E402


@pytest.fixture
def balance(monkeypatch):
    """Answers the balance request with `answer` (a dict, or an exception to raise)."""
    state = {"answer": {"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "0.50"}]},
             "calls": [], "key": "sk-test"}

    def fake_get(url, **kw):
        state["calls"].append((url, kw["headers"]["Authorization"], kw["timeout"]))
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return Response(200, {}, json.dumps(state["answer"]).encode(), url)
    monkeypatch.setattr(run_options.http, "get", fake_get)
    monkeypatch.setattr(run_options, "_balance_cache", {})
    from services import translate_service
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: state["key"])
    return state


def test_a_balance_below_the_estimate_warns(balance):
    assert run_options.balance_too_low("deepseek", 1.00) is True
    assert balance["calls"][0][1] == "Bearer sk-test" and balance["calls"][0][2]
    run_options._balance_cache.clear()
    assert run_options.balance_too_low("deepseek", 0.10) is False


def test_an_empty_account_warns_whatever_its_currency(balance):
    balance["answer"] = {"is_available": False, "balance_infos": [{"currency": "CNY", "total_balance": "0"}]}
    assert run_options.balance_too_low("deepseek", 0.01) is True


def test_the_warning_fails_quietly(balance):
    balance["answer"] = ConnectionError("down")
    assert run_options.balance_too_low("deepseek", 5.0) is False
    balance["answer"] = {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "1"}]}
    run_options._balance_cache.clear()
    assert run_options.balance_too_low("deepseek", 5.0) is False


def test_the_balance_is_asked_once_a_minute_and_only_for_deepseek(balance):
    run_options.balance_too_low("deepseek", 1.0)
    run_options.balance_too_low("deepseek", 2.0)
    run_options.balance_too_low("claude", 2.0)
    balance["key"] = None
    run_options._balance_cache.clear()
    assert run_options.balance_too_low("deepseek", 2.0) is False
    assert len(balance["calls"]) == 1


def test_the_estimate_carries_the_balance_warning(isolated_db, cap, monkeypatch):
    cap(0)
    did = _drama()
    _seed(did, [("你好世界" * 50, "")])
    asked = []
    monkeypatch.setattr(run_options, "balance_too_low", lambda engine, usd: asked.append((engine, usd)) or True)
    est = svc.estimate_translate_cost(did, "deepseek", check_balance=True)
    assert est["balance_too_low"] is True and asked == [("deepseek", est["estimated_usd"])]
    # A caller who may not spend the balance never has it looked up.
    assert svc.estimate_translate_cost(did, "deepseek")["balance_too_low"] is False
    assert len(asked) == 1
