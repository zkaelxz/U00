"""Glossary check after each translate batch: lines whose English lacks a
glossary name go back once to the same engine (matched by line id), and a
line still wrong is flagged for Review. Mocked engine, no network."""
from engine_backends import translate_pipeline, prompts
from core import Line
from engine_backends import glossary_check, llm_feature_prompts
import pytest

TERMS = [{"term_original": "白上吹雪", "term_translation": "Shirakami Fubuki", "aliases": "吹雪",
          "enforce_exact": 0, "notes": ""}]


class ScriptedEngine:
    """Answers each requested id from `answers` (one {id: text} per call)."""
    name = "scripted"
    supports_reference = True

    def __init__(self, *answers, name="scripted"):
        self.name = name
        self.answers = list(answers)
        self.calls = []

    def translate_batch(self, zh_lines, context):
        self.calls.append({"ids": list(context["line_ids"]), "context": context})
        reply = self.answers.pop(0)
        return [reply[i] for i in context["line_ids"]]


def _lines():
    return [Line(idx=0, start=0, end=1, zh="白上吹雪来了", id=10),
            Line(idx=1, start=1, end=2, zh="今天天气好", id=11),
            Line(idx=2, start=2, end=3, zh="吹雪你好", id=12)]


def _run(engine, lines, **kw):
    return translate_pipeline.translate_lines_with_engine(
        lines, engine, drama_meta={"source_language": "zh"}, glossary_terms=TERMS,
        context_window=0, context_window_ahead=0, **kw)


def test_wrong_name_then_right_name_is_fixed_by_one_id_keyed_retry():
    engine = ScriptedEngine({10: "Shirokami Buki came.", 11: "Nice weather.", 12: "Hi Fubuki."},
                            {10: "Shirakami Fubuki came.", 12: "Hello, Shirakami Fubuki."})
    lines = _run(engine, _lines())[0]
    assert [ln.en for ln in lines] == ["Shirakami Fubuki came.", "Nice weather.",
                                       "Hello, Shirakami Fubuki."]
    assert len(engine.calls) == 2 and engine.calls[1]["ids"] == [10, 12]
    assert all(not ln.flag for ln in lines)


def test_the_retry_prompt_lists_the_missed_terms_first():
    engine = ScriptedEngine({10: "x", 11: "y", 12: "z"},
                            {10: "Shirakami Fubuki came.", 12: "Hello, Shirakami Fubuki."})
    _run(engine, _lines())
    msg = prompts.build_batch_user_message(engine.calls[1]["context"], "1. a")
    assert msg.startswith("GLOSSARY CORRECTION") and "白上吹雪 -> Shirakami Fubuki" in msg


def test_a_line_that_stays_wrong_is_not_flagged_and_keeps_its_english():
    engine = ScriptedEngine({10: "Buki came.", 11: "Nice.", 12: "Hello Shirakami Fubuki."},
                            {10: "Still Buki."})
    lines = _run(engine, _lines())[0]
    assert len(engine.calls) == 2
    assert lines[0].en == "Buki came."
    assert not any(ln.flag or ln.flag_note for ln in lines)


def test_a_retry_reply_without_the_term_never_replaces_the_first_try():
    engine = ScriptedEngine({10: "Buki came.", 11: "Nice.", 12: "Fubuki, hi."}, {10: "", 12: "Hello"})
    lines = _run(engine, _lines())[0]
    assert lines[0].en == "Buki came." and lines[2].en == "Fubuki, hi."
    assert not lines[0].flag and not lines[2].flag


def test_no_retry_when_every_name_is_present_or_there_is_no_glossary():
    engine = ScriptedEngine({10: "shirakami fubuki came", 11: "Nice.", 12: "Hi Shirakami Fubuki"})
    _run(engine, _lines())
    assert len(engine.calls) == 1
    other = ScriptedEngine({10: "a", 11: "b", 12: "c"})
    translate_pipeline.translate_lines_with_engine(_lines(), other, drama_meta={"source_language": "zh"},
                                   context_window=0, context_window_ahead=0)
    assert len(other.calls) == 1


def test_no_retry_once_the_run_cost_cap_is_spent():
    class Billed(ScriptedEngine):
        def translate_batch(self, zh_lines, context):
            self.last_usage = {"input_tokens": 10 ** 6, "output_tokens": 10 ** 6}
            return super().translate_batch(zh_lines, context)

    engine = Billed({10: "Buki", 11: "ok", 12: "Buki"}, name="claude")
    engine.model = "claude-sonnet-5-5"
    # Room for the short batch as estimated before the run; its billed million tokens spend it all.
    lines = _run(engine, _lines(), cost_cap_usd=1.0, usage_cb=lambda *a: None)[0]
    assert len(engine.calls) == 1 and not lines[0].flag


def test_a_local_model_gets_the_names_in_the_first_request_too():
    engine = ScriptedEngine({10: "Shirakami Fubuki", 11: "ok", 12: "Shirakami Fubuki"}, name="ollama")
    _run(engine, _lines())
    first = engine.calls[0]["context"]
    assert first["glossary_required"] == [("白上吹雪", "Shirakami Fubuki"), ("白上吹雪", "Shirakami Fubuki")]
    assert prompts.build_batch_user_message(first, "1. a").startswith("REQUIRED NAMES")


def test_the_plain_stream_recipe_requires_only_the_terms_its_prompt_lists():
    """The plain recipe leaves ordinary words (culture_item) out of its glossary, so a
    line saying "steak" for 牛肉 = beef is not re-asked or flagged for it."""
    from engine_backends import stream_recipe
    terms = TERMS + [{"term_original": "牛肉", "term_translation": "beef", "aliases": "",
                      "category": "culture_item", "enforce_exact": 0, "notes": ""}]
    lines = [Line(idx=0, start=0, end=1, zh="白上吹雪吃牛肉", id=10)]
    guidelines = stream_recipe.build_guidelines(terms)
    engine = ScriptedEngine({10: "Shirakami Fubuki eats steak."}, name="ollama")
    out = translate_pipeline.translate_lines_with_engine(
        lines, engine, drama_meta={"source_language": "zh"}, glossary_terms=terms,
        style_guidelines=guidelines, context_window=0, context_window_ahead=0)[0]
    assert len(engine.calls) == 1 and not out[0].flag
    assert engine.calls[0]["context"]["glossary_required"] == [("白上吹雪", "Shirakami Fubuki")]
    # Outside the recipe the same entry is required, as before.
    engine = ScriptedEngine({10: "Shirakami Fubuki eats steak."}, {10: "Shirakami Fubuki eats beef."},
                            name="ollama")
    lines = [Line(idx=0, start=0, end=1, zh="白上吹雪吃牛肉", id=10)]
    out = translate_pipeline.translate_lines_with_engine(
        lines, engine, drama_meta={"source_language": "zh"}, glossary_terms=terms,
        context_window=0, context_window_ahead=0)[0]
    assert len(engine.calls) == 2 and out[0].en == "Shirakami Fubuki eats beef."


def test_a_cloud_engine_first_request_has_no_extra_block():
    engine = ScriptedEngine({10: "Shirakami Fubuki", 11: "ok", 12: "Shirakami Fubuki"})
    _run(engine, _lines())
    assert "glossary_required" not in engine.calls[0]["context"]


def test_a_flag_is_cleared_when_a_new_translation_has_the_name():
    ln = Line(idx=0, start=0, end=1, zh="吹雪", en="Shirakami Fubuki", id=1,
              flag=glossary_check.GLOSSARY_FLAG, flag_note="Glossary: x missing")
    glossary_check.enforce([ln], TERMS, lambda *a: None, lambda: False)
    assert ln.flag is None and ln.flag_note == ""


def test_another_flag_is_not_overwritten():
    ln = Line(idx=0, start=0, end=1, zh="吹雪", en="Buki", id=1, flag="content_blocked")
    glossary_check.enforce([ln], TERMS, lambda *a: None, lambda: True)
    assert ln.flag == "content_blocked"


def test_a_name_only_reply_is_rejected_and_the_first_try_stays():
    zh = "白上吹雪今天来到了我们这里参加聚会"
    lines = [Line(idx=0, start=0, end=1, zh=zh, id=10)]
    engine = ScriptedEngine({10: "Shirokami Buki arrived today to join our party."},
                            {10: "Shirakami Fubuki"})
    out = _run(engine, lines)[0]
    assert out[0].en == "Shirokami Buki arrived today to join our party."
    assert not out[0].flag


def test_a_reply_far_longer_than_its_source_is_rejected():
    lines = [Line(idx=0, start=0, end=1, zh="吹雪好", id=10)]
    merged = "Shirakami Fubuki is good. " + "And then the next speaker said something else entirely. " * 4
    engine = ScriptedEngine({10: "Buki is good."}, {10: merged})
    out = _run(engine, lines)[0]
    assert out[0].en == "Buki is good." and not out[0].flag


def test_the_reask_honours_stop_before_batch():
    engine = ScriptedEngine({10: "Buki", 11: "ok", 12: "Buki"}, {10: "Shirakami Fubuki came.", 12: "Hi Shirakami Fubuki."})
    gate = iter([False, True, True])
    lines = _run(engine, _lines(), stop_before_batch=lambda: next(gate))[0]
    assert len(engine.calls) == 1 and not lines[0].flag


def test_a_failed_reask_that_ends_the_run_is_logged_without_naming_lines_as_failed():
    from engine_backends.shared import TranslationCancelled  # noqa: F401
    class Dies(ScriptedEngine):
        def translate_batch(self, zh_lines, context):
            if self.calls:
                exc = RuntimeError("quota used up sk-ant-abc123")
                exc.stops_run = True
                raise exc
            return super().translate_batch(zh_lines, context)
    engine = Dies({10: "Buki", 11: "ok", 12: "Buki"})
    errors = _run(engine, _lines())[1]
    assert all(e["lines"] == [] for e in errors) and errors
    assert "sk-ant-abc123" not in str(errors)


class TestSourceAndEnglishMatching:
    NAMES = [{"term_original": "李", "term_translation": "Li", "category": "person_name"},
             {"term_original": "王", "term_translation": "King", "category": "title_rank"},
             {"term_original": "王明", "term_translation": "Wang Ming", "category": "person_name"},
             {"term_original": "道", "term_translation": "dao", "category": "concept"},
             {"term_original": "姐姐", "term_translation": "jiejie", "policy": "contextual"}]

    def test_a_single_character_that_is_not_a_name_is_not_demanded_of_every_line(self):
        assert glossary_check.required_terms("你知道吗", self.NAMES) == []
        assert glossary_check.required_terms("王明来了", self.NAMES) == [("王明", "Wang Ming")]

    def test_a_contextual_term_is_not_demanded(self):
        assert glossary_check.required_terms("姐姐在这里", self.NAMES) == []

    def test_enforce_exact_demands_even_a_single_character(self):
        terms = [{**self.NAMES[3], "enforce_exact": 1}]
        assert glossary_check.required_terms("你知道吗", terms) == [("道", "dao")]

    def test_a_short_english_name_must_stand_alone(self):
        assert glossary_check.missing_terms("李", "Lily came", self.NAMES) == [("李", "Li")]
        assert glossary_check.missing_terms("李", "Li's car", self.NAMES) == []
        assert glossary_check.missing_terms("李", "Then Li left", self.NAMES) == []


class TestEitherChineseScript:
    """A term typed in Traditional is found in Simplified lines and the other way round,
    so it reaches the prompt and the check instead of silently dropping out."""
    BOSS = [{"term_original": "霸總", "term_translation": "Domineering CEO", "category": "title_rank"}]

    @pytest.fixture(autouse=True)
    def _opencc(self):
        pytest.importorskip("opencc")

    def test_a_traditional_term_is_required_of_a_simplified_line_and_back(self):
        assert glossary_check.required_terms("对啊霸总", self.BOSS) == [("霸總", "Domineering CEO")]
        simplified = [{**self.BOSS[0], "term_original": "霸总"}]
        assert glossary_check.required_terms("對啊霸總", simplified) == [("霸总", "Domineering CEO")]

    def test_an_alias_in_the_other_script_matches_too(self):
        terms = [{"term_original": "Anvil", "term_translation": "Anvil", "aliases": "達洛赫",
                  "category": "person_name"}]
        assert llm_feature_prompts.matching_glossary_terms("达洛赫来了", terms) == terms

    def test_a_longer_name_in_the_other_script_still_covers_its_shorter_part(self):
        terms = [{"term_original": "王", "term_translation": "King", "category": "title_rank",
                  "enforce_exact": 1},
                 {"term_original": "王陽明", "term_translation": "Wang Yangming", "category": "person_name"}]
        assert glossary_check.required_terms("王阳明来了", terms) == [("王陽明", "Wang Yangming")]

    def test_a_single_character_stays_exact(self):
        terms = [{"term_original": "幹", "term_translation": "do", "enforce_exact": 1}]
        assert glossary_check.required_terms("干杯", terms) == []

    def test_a_term_in_the_lines_own_script_does_not_match_inside_another_word(self):
        # 後 and 后 are one character in Simplified; a converted line would hold 天后.
        terms = [{"term_original": "天后", "term_translation": "Diva", "category": "person_name"}]
        assert glossary_check.required_terms("三天後見", terms) == []
        assert glossary_check.required_terms("天后來了", terms) == [("天后", "Diva")]

    def test_enforced_spelling_applies_when_the_source_has_the_term_in_the_other_script(self):
        from glossary import glossary_substitution
        terms = [{"term_original": "師姐", "term_translation": "Senior Sister", "notes": "Sister",
                  "enforce_exact": True}]
        substitute = glossary_substitution.build_hard_term_substituter(terms)
        assert substitute("My sister is home.", "师姐在家。") == "My Senior Sister is home."

    def test_the_run_keeps_a_series_term_written_in_the_other_script(self, isolated_db):
        import db
        from services import workspace_job_service
        series = db.create_series("S")
        drama_id = db.create_drama(title_en="T", series_id=series, source_language="zh")
        db.upsert_glossary_term(series, "霸總", "Domineering CEO", category="title_rank")
        db.upsert_glossary_term(series, "小明", "Xiaoming", category="person_name")
        terms, _g, _n = workspace_job_service.build_run_style_context(
            drama_id, db.get_drama(drama_id), [Line(idx=0, start=0, end=1, zh="对啊霸总", id=1)],
            "audio_drama")
        assert [t["term_original"] for t in terms] == ["霸總"]


def test_without_opencc_matching_is_exact(monkeypatch):
    import builtins
    import segment
    real_import = builtins.__import__
    monkeypatch.setattr(segment, "_opencc_t2s", None)
    monkeypatch.setattr(segment, "_opencc_s2t", None)

    def no_opencc(name, *args, **kwargs):
        if name == "opencc" or name.startswith("opencc."):
            raise ImportError("no opencc")
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_opencc)
    llm_feature_prompts._script_spellings.cache_clear()
    try:
        assert glossary_check.required_terms("对啊霸总", TestEitherChineseScript.BOSS) == []
    finally:
        llm_feature_prompts._script_spellings.cache_clear()


def test_the_glossary_re_ask_saves_no_em_dashes():
    engine = ScriptedEngine({10: "Shirokami Buki came.", 11: "Nice weather.", 12: "Hi Fubuki."},
                            {10: "Shirakami Fubuki—came.", 12: "Hello, Shirakami Fubuki."})
    lines = _run(engine, _lines())[0]
    assert lines[0].en == "Shirakami Fubuki, came."


def test_reask_count_is_reported_once_per_batch_that_asked():
    engine = ScriptedEngine({10: "Shirokami Buki came.", 11: "Nice weather.", 12: "Hi Fubuki."},
                            {10: "Shirakami Fubuki came.", 12: "Hello, Shirakami Fubuki."})
    counts = []
    _run(engine, _lines(), glossary_reask_cb=counts.append)
    assert counts == [2]


def test_reask_count_is_not_reported_when_nothing_was_asked():
    engine = ScriptedEngine({10: "Shirakami Fubuki came.", 11: "Nice weather.", 12: "Hi, Shirakami Fubuki."})
    counts = []
    _run(engine, _lines(), glossary_reask_cb=counts.append)
    assert counts == []


class TestOcrTolerantMatching:
    """For text read off a comic page. Text runs and checks keep exact matching."""

    @staticmethod
    def _found(source, text, ocr_tolerant=True):
        term = {"term_original": source, "term_translation": "x"}
        return bool(llm_feature_prompts.matching_glossary_terms(text, [term], ocr_tolerant=ocr_tolerant))

    @pytest.mark.parametrize("text", ["ジヨー", "ジョ-", "ジョ〜", "ｼﾞｮｰ", "ジ ョ ー"])
    def test_ocr_slips_still_match(self, text):
        assert self._found("ジョー", text)

    def test_the_default_stays_exact(self):
        assert not self._found("ジョー", "ジヨー", ocr_tolerant=False)

    @pytest.mark.parametrize("source,text", [("せんぱい", "センパイ"), ("김 대리", "김대리"), ("김대리", "김 대리")])
    def test_syllabary_and_spacing_are_folded(self, source, text):
        assert self._found(source, text)

    def test_a_one_character_term_stays_exact(self):
        assert not self._found("ツ", "ッ")

    def test_either_chinese_script_still_matches(self):
        pytest.importorskip("opencc")
        assert self._found("霸总", "那个霸總来了")

    def test_it_works_without_opencc(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, "segment", None)
        llm_feature_prompts._script_spellings.cache_clear()
        try:
            assert self._found("ジョー", "ジヨー")
        finally:
            llm_feature_prompts._script_spellings.cache_clear()
