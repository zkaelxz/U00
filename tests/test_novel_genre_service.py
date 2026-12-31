import json

import pytest

import db
from core import Line, line_from_row
from engine_backends import local as engine_local
from services import novel_genre_service as genre, profile_service, translate_run_service

HISTORICAL = ["殿下说：", "公主在府中等你。", "将军进了宫中。", "陛下召见微臣。"]
MODERN = ["她拿起手机。", "公司楼下的咖啡很好喝。", "老师在学校等同学。"]


def _novel(texts, **fields):
    fields.setdefault("content_mode", "novel_narration")
    did = db.create_drama(title_zh="D", **fields)
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=z) for i, z in enumerate(texts)])
    return db.get_drama(did)


@pytest.fixture(autouse=True)
def _no_ollama_probe(monkeypatch):
    monkeypatch.setattr(engine_local, "check_ollama_reachable", lambda url: False)


def test_detect_setting_needs_a_clear_majority():
    assert genre.detect_setting("".join(HISTORICAL)) == "historical"
    assert genre.detect_setting("".join(MODERN)) == "modern"
    # Too few clues, or both settings at once (a transmigration story): no call.
    assert genre.detect_setting("公主来了。") is None
    assert genre.detect_setting("".join(HISTORICAL[:2] + MODERN)) is None
    assert genre.detect_setting("") is None


def test_only_chinese_novel_titles_are_read(isolated_db):
    assert genre.title_setting(_novel(HISTORICAL)) == "historical"
    assert genre.title_setting(_novel(HISTORICAL, content_mode="audio_drama")) is None
    assert genre.title_setting(_novel(HISTORICAL, source_language="ja")) is None


def test_default_note_prefers_settings_then_historical_then_none(isolated_db):
    historical, modern = _novel(HISTORICAL), _novel(MODERN)
    assert genre.default_style_note(historical, "Mine.") == "Mine."
    assert genre.default_style_note(historical, "") == genre.HISTORICAL_STYLE_NOTE
    assert genre.default_style_note(modern, "") == ""


def test_translate_form_starts_with_the_note_for_a_historical_novel(isolated_db):
    historical, modern = _novel(HISTORICAL), _novel(MODERN)
    config = translate_run_service.get_translate_config
    assert config(historical["id"])["default_style_note"] == genre.HISTORICAL_STYLE_NOTE
    assert config(modern["id"])["default_style_note"] == ""


def test_unattended_run_keeps_the_titles_own_note(isolated_db):
    historical = _novel(HISTORICAL)
    assert profile_service.locale_and_note(historical, "en-US", "")[1] == genre.HISTORICAL_STYLE_NOTE
    # A note chosen for the title before, even an empty one, is the title's choice.
    db.update_drama(historical["id"], translate_start_json=json.dumps({"style_note": ""}))
    assert profile_service.locale_and_note(db.get_drama(historical["id"]), "en-US", "")[1] == ""


GEMMA = "gemma4:31b-cloud"


def _ollama_answers(monkeypatch, answers=True):
    monkeypatch.setattr(engine_local, "check_ollama_reachable", lambda url: answers)


def test_a_historical_novel_starts_on_gemma_and_other_titles_keep_the_settings_engine(isolated_db, monkeypatch):
    _ollama_answers(monkeypatch)
    historical, modern = _novel(HISTORICAL), _novel(MODERN)
    config = translate_run_service.get_translate_config
    everyday = config(modern["id"])["translation_engine"]
    assert everyday != "ollama"
    assert config(historical["id"])["translation_engine"] == "ollama"
    assert translate_run_service.run_engine_name(historical["id"]) == "ollama"
    # The Translate form's model is the one Ollama runs with no model named: Gemma 4.
    assert translate_run_service.run_model_and_batch_size(historical["id"], "ollama")[0] in (None, GEMMA)
    assert genre.default_engine(_novel(HISTORICAL, content_mode="audio_drama")) is None


def test_a_title_with_its_own_engine_keeps_it(isolated_db, monkeypatch):
    _ollama_answers(monkeypatch)
    own = _novel(HISTORICAL, translation_engine="deepseek")
    assert translate_run_service.run_engine_name(own["id"]) == "deepseek"


def _novel_made_in_app(texts, preset_id=None, series_id=None):
    from services import drama_service
    did = drama_service.create_drama(source_language="zh", title_zh="D", media_type="novel",
                                     preset_id=preset_id, series_id=series_id)["id"]
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=z) for i, z in enumerate(texts)])
    return did


def test_an_engine_chosen_for_the_title_wins_even_when_it_is_the_everyday_one(isolated_db, monkeypatch):
    from engine_backends import engine_registry
    from services import series_defaults_service, settings_service, translate_preset_service
    _ollama_answers(monkeypatch)
    everyday = engine_registry.WORKFLOW_TIERS["draft"]["translation_engine"]
    assert everyday != "ollama"
    settings_service.set_settings({"default_engine": everyday})
    local = {"user_id": None, "is_admin": True, "is_local_owner": True}
    series = db.create_series("Saga")
    series_defaults_service.set_defaults(local, series, {"translation_engine": everyday})
    preset = db.save_preset("Mine", translation_engine=everyday)

    stamped = _novel_made_in_app(HISTORICAL)
    assert translate_run_service.run_engine_name(stamped) == "ollama"
    # A run on the stored engine chooses nothing.
    from translate import translation_finish
    translation_finish.finish_translation_run(stamped, [], None, everyday, "natural", [], [],
                                              cancelled=True, enforce_ids=set())
    assert translate_run_service.run_engine_name(stamped) == "ollama"

    tiered, profiled, applied = (_novel_made_in_app(HISTORICAL) for _ in range(3))
    translate_preset_service.apply_workflow_tier(tiered, "draft")
    translate_preset_service.apply_translate_preset(profiled, preset)
    db.update_drama(applied, series_id=series)
    series_defaults_service.apply_defaults(local, series, "overwrite")
    for did in (tiered, profiled, applied,
                _novel_made_in_app(HISTORICAL, preset_id=preset),
                _novel_made_in_app(HISTORICAL, series_id=series)):
        assert translate_run_service.run_engine_name(did) == everyday


def test_the_creation_stamp_is_not_a_choice_after_settings_change(isolated_db, monkeypatch):
    from services import settings_service
    _ollama_answers(monkeypatch)
    did = _novel_made_in_app(HISTORICAL)
    stamp = db.get_drama(did)["translation_engine"]
    other = next(e for e in ("deepseek", "gemini", "claude") if e != stamp)
    settings_service.set_settings({"default_engine": other})
    assert translate_run_service.run_engine_name(did) == "ollama"


def test_without_ollama_or_a_hosted_default_a_historical_novel_keeps_the_settings_engine(isolated_db, monkeypatch):
    historical = _novel(HISTORICAL)
    everyday = translate_run_service.run_engine_name(_novel(MODERN)["id"])
    _ollama_answers(monkeypatch, False)
    assert translate_run_service.run_engine_name(historical["id"]) == everyday
    _ollama_answers(monkeypatch)
    from services import settings_service
    settings_service.set_settings({"ollama_cloud_default": False})
    assert translate_run_service.run_engine_name(historical["id"]) == everyday


def _translate_first_line(drama, engine_name, guidelines=""):
    """One line translated and recorded the way a Translate run records it."""
    from translate import line_provenance
    lines = [line_from_row(row) for row in db.load_lines(drama["id"])]
    saved = line_provenance.translate_run_tracker(
        drama["id"], lines, object(), engine_name, None, style_guidelines=guidelines)
    lines[0].en = "His Highness said:"
    db.save_lines(drama["id"], lines, fields=("en",))
    saved(lines)


def test_a_part_translated_historical_novel_keeps_its_engine_and_prompt(isolated_db, monkeypatch):
    _ollama_answers(monkeypatch)
    started = _novel(HISTORICAL)
    everyday = translate_run_service.run_engine_name(_novel(MODERN)["id"])
    _translate_first_line(started, everyday)
    assert translate_run_service.run_engine_name(started["id"]) == everyday
    # Gemma picked by hand for a run still runs, on the prompt the book already has.
    assert not _prompt(started, "ollama", GEMMA).startswith("You are a literary translator")


def test_a_novel_that_started_on_the_translator_prompt_goes_on_with_it(isolated_db, monkeypatch):
    from engine_backends import novel_recipe
    _ollama_answers(monkeypatch)
    fresh = _novel(HISTORICAL)
    _translate_first_line(fresh, "ollama", novel_recipe.build_guidelines([]))
    assert translate_run_service.run_engine_name(fresh["id"]) == "ollama"
    assert _prompt(fresh, "ollama", GEMMA).startswith("You are a literary translator")


def _prompt(drama, engine_name, model, style_note=genre.HISTORICAL_STYLE_NOTE):
    from engine_backends.prompts import build_llm_instructions
    from services import workspace_job_service
    lines = [Line(idx=0, start=0, end=1, zh="北境掌门来了。")]
    terms, guidelines, _names = workspace_job_service.build_run_style_context(
        drama["id"], drama, lines, "novel", engine_name=engine_name, model=model)
    return build_llm_instructions(style_note, drama, glossary_terms=terms, style_guidelines=guidelines)


def test_gemma_gets_the_translator_prompt_on_a_historical_novel_only(isolated_db):
    historical, modern = _novel(HISTORICAL), _novel(MODERN)
    text = _prompt(historical, "ollama", GEMMA)
    assert text.startswith("You are a literary translator")
    assert "Fixed rules (these never bend):" in text and "Return ONLY a JSON object" in text
    # The long prompt's rule list and the built-in note it carried are both gone.
    for dropped in ("Rules:", "professional novelist", "Translate in the voice of a polished literary translation"):
        assert dropped not in text
    # Another engine, or a modern novel on Gemma, keeps the long prompt and the note.
    for other in (_prompt(historical, "openai", "gpt-6-luna"), _prompt(modern, "ollama", GEMMA)):
        assert "Rules:" in other and "Translate in the voice of a polished literary translation" in other
        assert "literary translator with twenty years" not in other


def test_the_translator_prompt_keeps_a_note_the_person_wrote(isolated_db):
    text = _prompt(_novel(HISTORICAL), "ollama", GEMMA, style_note="Keep the chapter titles short.")
    assert "The person's own notes for this book:\nKeep the chapter titles short." in text


def test_translator_prompt_lists_the_longer_glossary_entry_first(isolated_db):
    series = db.create_series("G")
    db.upsert_glossary_term(series, "掌门", "Sect Leader", category="title_rank", policy="translate")
    db.upsert_glossary_term(series, "北境掌门", "Master of the Northern Marches",
                            category="title_rank", policy="translate")
    text = _prompt(_novel(HISTORICAL, series_id=series), "ollama", GEMMA)
    assert "the longer entry is the one meant" in text
    assert text.index("北境掌门 -> Master of the Northern Marches") < text.index("\n掌门 -> Sect Leader")
