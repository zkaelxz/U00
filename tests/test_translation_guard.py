"""Merged / shifted / untranslated replies that still carry every id, and
Reflect's cached system block. Mocked engines, no network."""
import json
from types import SimpleNamespace as NS

import pytest

from engine_backends import (
    translate_pipeline,
    engine_registry,
    reflect_pass,
    reflect_prompts,
    shared,
)
from core import Line
from engine_backends import translation_guard as guard
from engine_backends.claude import ClaudeEngine
from engine_backends.llm_tasks import call_llm_json

# 14 CJK characters each: about 7 English words expected.
SOURCES = ["今天晚上我们一起去吃饭吧", "明天早上我要去公司开会啊", "你昨天为什么没有给我打电话",
           "这个周末我们去海边玩好吗", "我真的不知道他到底在想什么", "请你把这份文件交给王经理吧"]
GOOD = ["Let's all go out for dinner together tonight.", "I have to go to the office for a meeting tomorrow.",
        "Why didn't you call me yesterday, not even once?", "Shall we go and play at the beach this weekend?",
        "I honestly have no idea what he is thinking.", "Please hand this document over to Manager Wang."]
FLAG = "uncertain_translation"


def _lines(n=6, sources=None):
    sources = sources or SOURCES
    return [Line(idx=i, start=i, end=i + 1, zh=sources[i], id=100 + i) for i in range(n)]


class Scripted:
    """Answers each call from `script` (a list of {line id: text}); a call past
    the script, or an id the script leaves out, gets GOOD text for that id."""
    name = "scripted"
    supports_reference = True
    model = "m"

    def __init__(self, *script, usage=None):
        self.script = list(script)
        self.calls = []
        self.usage = usage

    def translate_batch(self, zh_lines, context):
        ids = list(context["line_ids"])
        self.calls.append(ids)
        reply = self.script.pop(0) if self.script else {}
        if self.usage:
            self.last_usage = dict(self.usage)
        return [reply.get(i, GOOD[i - 100]) for i in ids]


def _run(engine, lines, **kw):
    return translate_pipeline.translate_lines_with_engine(lines, engine, {}, batch_size=kw.pop("batch_size", 6), **kw)


def _flagged(lines):
    return {ln.id for ln in lines if ln.flag}


class TestChecks:
    def test_a_clean_batch_has_no_suspects(self):
        assert guard.suspect_positions(SOURCES, GOOD) == {}

    def test_one_line_taking_its_neighbours_text_is_caught(self):
        replies = list(GOOD)
        replies[1] = GOOD[1] + " " + GOOD[2] + " Why didn't you call?"
        replies[2] = "Why?"
        assert set(guard.suspect_positions(SOURCES, replies)) >= {1, 2}

    def test_leftover_source_script_is_caught_but_not_quoted_or_glossary_text(self):
        assert guard.leftover_source_script("Let's go eat 吃饭 now")
        assert not guard.leftover_source_script('He said "吃饭" to me')
        assert not guard.leftover_source_script("Master 白鹤 arrived", {"白鹤"})

    def test_short_identical_replies_for_different_lines_are_fine(self):
        assert guard.duplicate_positions(["嗯", "哦"], ["I see.", "I see."]) == set()

    def test_four_word_identical_replies_for_near_identical_sources_are_fine(self):
        assert guard.duplicate_positions(["銃が無かった", "銃は無かった"],
                                         ["- There was no gun.", "- There was no gun."]) == set()

    def test_five_word_identical_replies_for_different_lines_are_still_caught(self):
        assert guard.duplicate_positions(["今日は寒い", "明日は暑い"],
                                         ["It is very cold today.", "It is very cold today."]) == {0, 1}

    def test_a_short_reply_inside_a_longer_one_is_fine(self):
        assert guard.duplicate_positions(
            ["彼はレッドジョンだ", "どうして彼がレッドジョンだと分かった"],
            ["He's Red John.", "How did you know he was Red John?"]) == set()

    def test_a_long_reply_swallowed_by_a_longer_one_is_still_caught(self):
        long_reply = "We have to leave this place right now."
        assert guard.duplicate_positions(
            ["早く出よう", "何を言っているの"],
            [long_reply, "Why are you saying that? " + long_reply]) == {0, 1}

    def test_allowed_runs_come_from_the_glossary_and_guidelines(self):
        runs = guard.allowed_source_runs([{"term_original": "白鹤", "term_translation": "Baihe"}],
                                         "- 青云 -> Qingyun")
        assert runs == {"白鹤", "青云"}

    def test_the_apps_own_guidance_text_allows_no_source_script(self):
        from translate import translation_guide as tguide
        guidelines = tguide.build_style_guidelines(
            "audio_drama", [{"term_original": "白鹤", "term_translation": "Baihe", "policy": "keep_pinyin"}],
            include_genre_notes=True, default_female_pronouns=True, custom_notes="Keep 师尊 as written.")
        runs = guard.allowed_source_runs([], guidelines)
        assert runs == {"白鹤", "师尊"}
        assert guard.unusable_reply("她来了", "她 came.", runs) == "source text left in it"
        assert guard.unusable_reply("姐姐等等", "姐姐, wait.", runs) == "source text left in it"
        assert guard.unusable_reply("师尊来了", "师尊 came.", runs) is None

    def test_an_apology_about_the_task_is_unusable_but_apologetic_dialogue_is_not(self):
        assert guard.unusable_reply(SOURCES[0], "I'm sorry, but I can't translate this line.") == "a refusal"
        assert guard.unusable_reply(SOURCES[0], "I apologize, but I cannot assist with this request.") == "a refusal"
        assert guard.unusable_reply("对不起，我不能留下", "I'm sorry, but I can't stay.") is None
        assert guard.unusable_reply("对不起，我帮不了你", "Sorry, I can't help you.") is None
        assert guard.unusable_reply("陛下恕罪，臣不能从命", "I'm sorry, Your Majesty, I cannot comply.") is None
        assert guard.unusable_reply("抱歉，我不行，助理在等我", "Sorry, I can't, my assistant is waiting.") is None
        assert guard.unusable_reply("抱歉，我去不了。你能帮我翻译吗？",
                                    "Sorry, I can't go. Will you translate for me?") is None

    def test_the_first_json_value_of_the_wanted_type_is_taken_from_prose(self):
        from engine_backends.line_text import extract_first_json_value
        text = 'Line [3] looks off. Result: {"title": "X"}'
        assert extract_first_json_value(text, expect=dict) == {"title": "X"}
        assert extract_first_json_value('Here: ["a", "b"]', expect=list) == ["a", "b"]
        assert extract_first_json_value('Here: ["a", "b"]') == ["a", "b"]
        assert extract_first_json_value("Line [3] only", expect=dict) is None

    def test_a_line_with_no_source_text_is_not_sent(self):
        engine = Scripted()
        lines = _lines()
        lines[2].zh = "  "
        _run(engine, lines)
        assert engine.calls == [[100, 101, 103, 104, 105]]
        assert lines[2].en == ""


class TestMergedPair:
    def test_one_reask_repairs_a_merged_pair(self):
        engine = Scripted({101: GOOD[1] + " " + GOOD[2] + " Why didn't you call?", 102: "Why?"})
        lines = _lines()
        _run(engine, lines)
        assert engine.calls == [[100, 101, 102, 103, 104, 105], [101, 102]]
        assert [ln.en for ln in lines] == GOOD
        assert _flagged(lines) == set()

    def test_still_merged_after_the_reask_is_kept_and_flagged(self):
        merged = {101: GOOD[1] + " " + GOOD[2] + " Why didn't you call?", 102: "Why?"}
        engine = Scripted(merged, merged)
        lines = _lines()
        _run(engine, lines)
        assert len(engine.calls) == 2
        assert lines[1].en == merged[101]  # the reply is kept, not blanked
        assert _flagged(lines) == {101, 102}
        assert all(ln.flag == FLAG and ln.flag_note == "check: may be merged or shifted"
                   for ln in lines if ln.id in (101, 102))


class TestShiftedPair:
    def test_swapped_neighbours_are_reasked(self):
        a_text = "Let's all go out for dinner together tonight and then go and see a film."  # 15 words
        b_text = "I have to go to the office tomorrow."  # 8 words
        lines = _lines()
        lines[0].zh = "今天晚上我们一起去吃饭然后再去看一场电影吧大家觉得怎么样"  # 28 characters
        lines[1].zh = "明天早上我要去公司开会啊"  # 12 characters
        engine = Scripted({100: b_text, 101: a_text}, {100: a_text, 101: b_text})
        _run(engine, lines)
        assert engine.calls[1] == [100, 101]
        assert (lines[0].en, lines[1].en) == (a_text, b_text)
        assert _flagged(lines) == set()


class TestDuplicates:
    def test_identical_replies_for_different_lines_are_reasked(self):
        engine = Scripted({103: GOOD[0]})
        lines = _lines()
        _run(engine, lines)
        assert engine.calls == [[100, 101, 102, 103, 104, 105], [100, 103]]
        assert [ln.en for ln in lines] == GOOD


class TestLeftoverScript:
    def test_untranslated_text_is_reasked(self):
        engine = Scripted({102: "Why didn't you 给我打电话 yesterday?"})
        lines = _lines()
        _run(engine, lines)
        assert engine.calls[1] == [102]
        assert lines[2].en == GOOD[2]

    def test_a_title_glossary_term_kept_in_source_script_is_not_a_problem(self):
        engine = Scripted({102: "Why didn't you call 白鹤 yesterday?"})
        lines = _lines()
        _run(engine, lines, glossary_terms=[{"term_original": "白鹤", "term_translation": "白鹤"}])
        assert len(engine.calls) == 1
        assert _flagged(lines) == set()


class TestBoundedSpend:
    def test_a_clean_batch_makes_no_extra_call(self):
        engine = Scripted()
        _run(engine, _lines())
        assert len(engine.calls) == 1

    def test_the_reask_goes_at_most_one_halving_level_and_never_loops(self):
        bad = {i: "Nonsense 句子 here" for i in range(100, 106)}
        engine = Scripted(bad, bad, bad, bad, bad, bad)
        lines = _lines()
        _run(engine, lines)
        # one request for the batch, then its six suspects in two halves of three
        assert [len(c) for c in engine.calls] == [6, 3, 3]
        assert _flagged(lines) == {ln.id for ln in lines}

    def test_reasks_are_logged_as_usage(self):
        usage = []
        engine = Scripted({102: "Why didn't you 给我打电话 yesterday?"},
                          usage={"input_tokens": 10, "output_tokens": 5})
        _run(engine, _lines(), usage_cb=lambda *a: usage.append(a))
        assert len(engine.calls) == 2 and len(usage) == 2

    def test_a_reached_cost_cap_stops_the_reasks(self):
        engine = Scripted({102: "Why didn't you 给我打电话 yesterday?"},
                          usage={"input_tokens": 1_000_000, "output_tokens": 0})
        engine.model = "claude-sonnet-5"
        lines = _lines()
        _run(engine, lines, cost_cap_usd=0.5, check_replies=True)
        assert len(engine.calls) == 1
        assert lines[2].flag == FLAG  # kept and flagged instead

    def test_a_cancel_stops_the_reasks(self):
        engine = Scripted({102: "Why didn't you 给我打电话 yesterday?"})
        _run(engine, _lines(), cancel_check_cb=lambda: len(engine.calls) >= 1)
        assert len(engine.calls) == 1

    def test_a_failing_reask_keeps_the_original_and_flags_it(self):
        class Failing(Scripted):
            def translate_batch(self, zh_lines, context):
                if self.calls:
                    self.calls.append(None)
                    raise RuntimeError("boom sk-ant-api03-abcdefghijklmnop")
                return super().translate_batch(zh_lines, context)
        engine = Failing({102: "Why didn't you 给我打电话 yesterday?"})
        lines = _lines()
        _, errors = _run(engine, lines)
        assert lines[2].flag == FLAG and lines[2].en.startswith("Why didn't you 给我")
        assert errors == []

    def test_reflect_and_echo_engines_are_not_checked(self):
        class Echo(Scripted):
            checks_replies = False
        engine = Echo({102: "Why didn't you 给我打电话 yesterday?"})
        _run(engine, _lines())
        assert len(engine.calls) == 1


MERGED = {101: GOOD[1] + " " + GOOD[2] + " Why didn't you call?", 102: "Why?"}


def _merged_run(model, **kw):
    engine = Scripted(MERGED)
    engine.model = model
    _run(engine, _lines(), **kw)
    return engine


class TestEngineAwareDefault:
    @pytest.mark.parametrize("model", [
        "claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-1"])
    def test_claude_runs_no_guard_by_default(self, model):
        assert len(_merged_run(model).calls) == 1

    def test_gemini_pro_runs_no_guard_but_flash_does(self):
        from engine_backends.gemini import GeminiEngine
        for model, calls in (("gemini-pro-latest", 1), ("gemini-flash-lite-latest", 2)):
            engine = GeminiEngine("key", model)
            scripted = Scripted(MERGED)
            engine.translate_batch = scripted.translate_batch
            _run(engine, _lines())
            assert len(scripted.calls) == calls

    @pytest.mark.parametrize("model", [
        "deepseek-chat", "gemini-flash-lite-latest", "gemini-flash-latest", "translategemma:12b",
        "some-unknown-model", ""])
    def test_other_engines_and_unknown_models_keep_the_reask(self, model):
        assert len(_merged_run(model).calls) == 2

    def test_registry_classifies_by_engine_name_and_instance(self):
        assert not engine_registry.default_reply_guard("claude")
        assert not engine_registry.default_reply_guard("gemini", "gemini-pro-latest")
        assert engine_registry.default_reply_guard("gemini", "gemini-flash-latest")
        assert engine_registry.default_reply_guard("deepseek")
        assert engine_registry.default_reply_guard("ollama", "llama3")

    def test_an_explicit_choice_wins_both_ways(self):
        assert len(_merged_run("claude-sonnet-5-5", check_replies=True).calls) == 2
        assert len(_merged_run("deepseek-chat", check_replies=False).calls) == 1

    def test_an_engine_that_cannot_be_checked_stays_unchecked_even_when_forced(self):
        class Echo(Scripted):
            checks_replies = False
        engine = Echo(MERGED)
        _run(engine, _lines(), check_replies=True)
        assert len(engine.calls) == 1


class TestMatchedById:
    def _engine(self, replies_by_call):
        calls = []

        def create(**kw):
            calls.append(kw)
            reply = replies_by_call[len(calls) - 1]
            body = json.dumps(dict(reversed(list(reply.items()))), ensure_ascii=False)
            return NS(content=[NS(type="text", text=body)], stop_reason="end_turn",
                      usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                               cache_creation_input_tokens=0))
        engine = ClaudeEngine("sk-ant-fake")
        engine.client = NS(messages=NS(create=create))
        return engine, calls

    def test_a_reordered_reply_lands_on_the_right_lines(self):
        first = {str(1 + i): GOOD[i] for i in range(6)}
        first["2"] = "Why didn't you 给我打电话 yesterday?"
        first["5"] = "Another 句子 left over."
        # The redo is its own request, numbered from 1 again.
        redo = {"1": GOOD[1], "2": GOOD[4]}
        engine, calls = self._engine([first, redo])
        lines = _lines()
        _run(engine, lines, check_replies=True)
        assert len(calls) == 2
        asked = calls[1]["messages"][0]["content"].split("Translate these lines:")[1]
        assert f"1. {SOURCES[1]}" in asked and f"2. {SOURCES[4]}" in asked
        assert SOURCES[0] not in asked
        assert [ln.en for ln in lines] == GOOD


class TestReflectCachedInstructions:
    class Claude:
        supports_reference = True
        model = "claude-sonnet-5"

        def __init__(self):
            self.client = self
            self.messages = self
            self.requests = []

        def create(self, **kw):
            self.requests.append(kw)
            n = len(self.requests)
            text = {1: '{"1": "Draft."}', 2: '{"1": "awkward"}'}.get(n, '{"1": "Final."}')
            return NS(content=[NS(type="text", text=text)],
                      usage=NS(input_tokens=5, output_tokens=5, cache_read_input_tokens=900,
                               cache_creation_input_tokens=100))

    def test_the_instructions_are_a_cached_system_block_on_every_pass(self):
        engine, usage = self.Claude(), []
        reflect_pass.reflect_translate_batch(engine, ["你好"], {}, usage_cb=lambda *a: usage.append(a))
        assert len(engine.requests) == 3
        for req in engine.requests:
            assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
            assert "translator" in req["system"][0]["text"].lower() or len(req["system"][0]["text"]) > 200
            assert req["system"][0]["text"] not in req["messages"][0]["content"]
        assert len({req["system"][0]["text"] for req in engine.requests}) == 1
        # cache fields reach usage logging: the whole prompt is input + read + write
        assert usage[0] == (1005, 5, 900, 100)

    def test_the_model_sees_the_same_text_as_the_single_string_prompt(self):
        engine = self.Claude()
        reflect_pass.reflect_translate_batch(engine, ["你好"], {})
        req = engine.requests[0]
        instructions = req["system"][0]["text"]
        old = reflect_prompts.build_reflect_faithful_prompt(instructions, "", [1], {1: "你好"})
        assert instructions + "\n\n" + req["messages"][0]["content"] == old

    def test_the_prompt_text_saved_per_request(self):
        """Instructions are the bulk of each request; moving them to the cached
        system block means passes 2 and 3 and every later batch re-read them at
        the cache-read rate instead of paying full input price for them."""
        engine = self.Claude()
        reflect_pass.reflect_translate_batch(engine, ["你好"], {})
        system = len(engine.requests[0]["system"][0]["text"])
        user = len(engine.requests[0]["messages"][0]["content"])
        assert system > user  # the repeated part is now the larger share of each request

    def test_one_pass_returns_the_draft_with_a_single_request(self):
        engine = self.Claude()
        assert reflect_pass.reflect_translate_batch(engine, ["你好"], {}, passes=1) == (["Draft."], [""])
        assert len(engine.requests) == 1

    def test_the_default_is_still_three_passes(self):
        engine = self.Claude()
        reflect_pass.reflect_translate_batch(engine, ["你好"], {})
        assert len(engine.requests) == 3

    def test_a_pass_count_other_than_one_or_three_is_refused(self):
        with pytest.raises(ValueError):
            reflect_pass.reflect_translate_batch(self.Claude(), ["你好"], {}, passes=2)

    def test_call_llm_json_without_system_is_unchanged(self):
        engine = self.Claude()
        call_llm_json(engine, "hi")
        assert "system" not in engine.requests[0]


class TestReaskFailuresAndForcedRetranslate:
    def test_a_reask_that_hits_the_daily_limit_is_recorded_and_stops_the_run(self):
        class Limited(Scripted):
            def translate_batch(self, zh_lines, context):
                if self.calls:
                    raise shared.FreeTierDailyLimitReached("daily limit")
                return super().translate_batch(zh_lines, context)
        engine = Limited({102: "Why didn't you 给我打电话 yesterday?"})
        lines = _lines(6) + [Line(idx=10 + i, start=10 + i, end=11 + i, zh=SOURCES[i], id=200 + i)
                             for i in range(6)]
        _, errors = _run(engine, lines)
        assert len(errors) == 1 and errors[0]["batch_index"] == 0
        assert errors[0]["lines"] == [lines[2].idx] and "daily limit" in errors[0]["error"]
        assert all(not ln.en for ln in lines[6:])  # the run stopped; the error says why

    def test_force_retranslate_leaves_a_line_the_reply_omitted_alone(self):
        class Omits(Scripted):
            def translate_batch(self, zh_lines, context):
                out = super().translate_batch(zh_lines, context)
                return ["" if i == 102 else t for i, t in zip(context["line_ids"], out)]
        engine = Omits()
        lines = _lines()
        lines[2].en = "My own hand-edited English 吗"  # would look suspect to the checks
        _run(engine, lines, force_retranslate=True)
        assert lines[2].en == "My own hand-edited English 吗" and not lines[2].flag
        assert len(engine.calls) == 1


TAGGED = "童楚驚恐叫道：“姑娘！下面有妖……”"
NOVEL = {"content_mode": "novel_narration"}


class TestLostDialogue:
    def test_lost_quotes_and_lost_tags_are_caught(self):
        assert guard.dialogue_lost(TAGGED, "Miss! There's a beast down...")
        assert guard.dialogue_lost(TAGGED, '"Miss! There is a monster below!"')
        assert not guard.dialogue_lost(TAGGED, 'Tong Chu cried out in terror, "Miss! A monster!"')
        assert not guard.dialogue_lost(TAGGED, '"Miss! A monster!" Tong Chu cried out.')

    def test_a_tagless_quote_only_needs_its_quotes(self):
        assert not guard.dialogue_lost("“我也是！”", '"Me too!"')
        assert guard.dialogue_lost("“我也是！”", "Me too!")

    def test_narration_and_subtitle_lines_are_never_flagged(self):
        assert not guard.dialogue_lost("晨霧霭霭，林寒澗肅。", "Morning mist hung low.")
        assert guard.line_problems(TAGGED, "Miss! There's a beast down...") == []

    def test_a_novel_line_reports_dialogue_as_its_problem(self):
        assert guard.line_problems(TAGGED, "Miss! A monster!", novel=True) == ["dialogue"]

    def test_a_lost_quote_does_not_make_its_neighbour_look_shifted(self):
        sources = [TAGGED, "今天晚上我们一起去吃饭吧"]
        found = guard.suspect_positions(sources, ["Miss! A monster!", "Let us all go out for dinner together tonight."], novel=True)
        assert found == {0: "dialogue"}


class TestNovelDialogueRetry:
    def _lines(self):
        sources = [TAGGED, "晨霧霭霭，林寒澗肅，琅琊山啼聲清脆"]
        return [Line(idx=i, start=i, end=i + 1, zh=sources[i], id=200 + i) for i in range(2)]

    class Engine(Scripted):
        def translate_batch(self, zh_lines, context):
            ids = list(context["line_ids"])
            self.calls.append(ids)
            replies = self.script.pop(0) if self.script else {}
            return [replies.get(i, "Morning mist hung low over the cold forest, birds crying.")
                    for i in ids]

    def test_only_the_line_that_lost_its_quotes_is_asked_again(self):
        engine = self.Engine({200: "Miss! A monster below!"}, {200: 'Tong Chu cried out, "Miss! A monster!"'})
        lines = self._lines()
        translate_pipeline.translate_lines_with_engine(lines, engine, NOVEL, batch_size=2)
        assert engine.calls == [[200, 201], [200]]
        assert lines[0].en == 'Tong Chu cried out, "Miss! A monster!"'
        assert not lines[0].flag

    def test_a_second_miss_is_kept_unflagged_and_not_asked_again(self):
        engine = self.Engine({200: "Miss! A monster below!"}, {200: "Miss! A monster below!"})
        lines = self._lines()
        translate_pipeline.translate_lines_with_engine(lines, engine, NOVEL, batch_size=2)
        assert len(engine.calls) == 2
        assert lines[0].en == "Miss! A monster below!"
        assert not lines[0].flag

    def test_a_subtitle_title_is_not_checked(self):
        engine = self.Engine({200: "Miss! A monster below!"})
        translate_pipeline.translate_lines_with_engine(self._lines(), engine, {}, batch_size=2)
        assert len(engine.calls) == 1


class TestEchoedLabel:
    def test_a_copied_speaker_label_is_stripped(self):
        from engine_backends.line_text import strip_echoed_label
        assert strip_echoed_label("Tong Chu", '[Tong Chu] "Miss!" he cried.') == '"Miss!" he cried.'
        assert strip_echoed_label("Tong Chu", '[tong chu]  Fine.') == "Fine."

    def test_any_other_bracket_or_a_label_only_reply_is_kept(self):
        from engine_backends.line_text import strip_echoed_label
        assert strip_echoed_label("Tong Chu", "[laughs] Fine.") == "[laughs] Fine."
        assert strip_echoed_label("Tong Chu", "[Tong Chu]") == "[Tong Chu]"
        assert strip_echoed_label(None, "[Tong Chu] Fine.") == "[Tong Chu] Fine."

    def test_the_pipeline_strips_it_from_the_saved_line(self):
        lines = [Line(idx=0, start=0, end=1, zh="他说好", id=300, speaker="c1")]

        class Echo(Scripted):
            def translate_batch(self, zh_lines, context):
                self.calls.append(list(context["line_ids"]))
                return ["[Tong Chu] He said fine."]
        translate_pipeline.translate_lines_with_engine(
            lines, Echo(), NOVEL, batch_size=1, character_names={"c1": "Tong Chu"})
        assert lines[0].en == "He said fine."


class TestFirstAlternative:
    def test_a_list_of_alternatives_is_cut_to_the_first(self):
        from engine_backends.line_text import keep_first_alternative
        assert keep_first_alternative("Strange. Or: Weird. Or: Odd. Or: Unusual.") == "Strange."
        assert keep_first_alternative("That's odd! Alternatively: How strange.") == "That's odd!"

    def test_ordinary_dialogue_with_or_is_kept(self):
        from engine_backends.line_text import keep_first_alternative
        for text in ("Stay or go.", "Is it this? Or that?", "Or: so he said.", "Fine."):
            assert keep_first_alternative(text) == text

    def test_the_pipeline_saves_only_the_first_alternative(self):
        lines = [Line(idx=0, start=0, end=1, zh="奇怪", id=301)]

        class Listy(Scripted):
            def translate_batch(self, zh_lines, context):
                self.calls.append(list(context["line_ids"]))
                return ["Strange. Or: Weird. Or: Odd. Or: Unusual."]
        translate_pipeline.translate_lines_with_engine(lines, Listy(), NOVEL, batch_size=1)
        assert lines[0].en == "Strange."

    def test_the_pipeline_saves_no_em_dashes(self):
        lines = [Line(idx=0, start=0, end=1, zh="我知道，不，我希望", id=302)]

        class Dashy(Scripted):
            def translate_batch(self, zh_lines, context):
                self.calls.append(list(context["line_ids"]))
                return ["I knew—no, I hoped."]
        translate_pipeline.translate_lines_with_engine(lines, Dashy(), {}, batch_size=1)
        assert lines[0].en == "I knew, no, I hoped."

    def test_the_smaller_re_ask_saves_no_em_dashes_either(self):
        lines = [Line(idx=0, start=0, end=1, zh="我知道", id=303), Line(idx=1, start=1, end=2, zh="他来了", id=304)]

        class HalfThenDash(Scripted):
            def translate_batch(self, zh_lines, context):
                self.calls.append(list(context["line_ids"]))
                if len(zh_lines) == 2:
                    return ["I knew—no, I hoped.", ""]
                return ["He—the king—came."]
        translate_pipeline.translate_lines_with_engine(lines, HalfThenDash(), {}, batch_size=2)
        assert [ln.en for ln in lines] == ["I knew, no, I hoped.", "He, the king, came."]


class TestNovelImperialUnits:
    def test_metric_source_turned_imperial_is_detected(self):
        assert guard.converted_to_imperial("气温三十五度", "It was ninety-five degrees Fahrenheit")
        assert guard.converted_to_imperial("他身高一米八", "He stood 6 feet tall")

    def test_source_that_uses_imperial_or_plain_english_is_not(self):
        assert not guard.converted_to_imperial("他身高六英尺", "He stood 6 feet tall")
        assert not guard.converted_to_imperial("他身高一米八", "He stood 1.8 metres tall")

    def test_novel_line_is_flagged_and_subtitle_is_not(self):
        sources = ["他身高一米八，站在门口一动不动"]

        class Eng(Scripted):
            def translate_batch(self, zh_lines, context):
                return ["He stood six feet tall in the doorway, not moving at all."]

        for meta, flagged in ((NOVEL, True), ({}, False)):
            lines = [Line(idx=0, start=0, end=1, zh=sources[0], id=300)]
            translate_pipeline.translate_lines_with_engine(lines, Eng(), meta, batch_size=1)
            assert (lines[0].flag == FLAG) is flagged


class TestNovelInventedSpeakerTag:
    def test_tag_the_source_does_not_have_is_removed(self):
        assert guard.strip_invented_speaker_tag("“下来吧。”", '[Tong Chu] "Come down."') == '"Come down."'

    def test_source_with_its_own_bracket_or_plain_reply_is_kept(self):
        assert guard.strip_invented_speaker_tag("[旁白] 下来", "[Narrator] Come down") == "[Narrator] Come down"
        assert guard.strip_invented_speaker_tag("下来吧", "Come down [now]") == "Come down [now]"

    def test_novel_run_removes_the_tag_and_subtitle_run_keeps_it(self):
        class Eng(Scripted):
            def translate_batch(self, zh_lines, context):
                return ['[Tong Chu] "Come down," she said gently, standing beneath the tree.']

        source = "“下来吧，”她站在树下，温和地说。"
        for meta, expected in ((NOVEL, '"Come down,'), ({}, "[Tong Chu]")):
            lines = [Line(idx=0, start=0, end=1, zh=source, id=400)]
            translate_pipeline.translate_lines_with_engine(lines, Eng(), meta, batch_size=1)
            assert lines[0].en.startswith(expected)


class TestNovelScriptLeak:
    SRC = "他的脸凹了下去，一动不动地站在门口"

    class Eng(Scripted):
        def translate_batch(self, zh_lines, context):
            ids = list(context["line_ids"])
            self.calls.append(ids)
            self.contexts = getattr(self, "contexts", []) + [context]
            reply = self.script.pop(0) if self.script else {}
            return [reply.get(i, "His face caved in and he stood perfectly still in the doorway.") for i in ids]

    def _run(self, engine, check_replies=None):
        lines = [Line(idx=0, start=0, end=1, zh=self.SRC, id=500)]
        translate_pipeline.translate_lines_with_engine(
            lines, engine, NOVEL, batch_size=1, check_replies=check_replies,
            style_guidelines="Keep 凹 as written.")
        return lines[0]

    def test_a_kept_term_or_a_quote_is_still_a_leak_in_a_novel(self):
        assert guard.line_problems(self.SRC, "His face was 凹 now", allowed_runs={"凹"}, novel=True) == ["leftover"]
        assert guard.line_problems(self.SRC, 'He said "凹" and stood still in the doorway.', novel=True) == ["leftover"]
        assert guard.line_problems(self.SRC, "His face was 凹 now", allowed_runs={"凹"}) == []

    def test_leak_is_asked_again_once_with_a_correction_and_then_clean(self):
        engine = self.Eng({500: "His face 凹 and he stood perfectly still in the doorway."})
        ln = self._run(engine)
        assert engine.calls == [[500], [500]]
        assert engine.contexts[1].get("script_correction") and not engine.contexts[0].get("script_correction")
        assert "凹" not in ln.en and not ln.flag

    def test_second_leak_is_flagged_and_not_asked_a_third_time(self):
        bad = {500: "His face 凹 and he stood perfectly still in the doorway."}
        engine = self.Eng(bad, bad)
        ln = self._run(engine)
        assert len(engine.calls) == 2
        assert ln.flag == FLAG and ln.flag_note == guard.SCRIPT_LEAK_NOTE

    def test_the_check_runs_even_where_the_general_guard_is_off(self):
        bad = {500: "His face 凹 and he stood perfectly still in the doorway."}
        engine = self.Eng(bad, bad)
        ln = self._run(engine, check_replies=False)
        assert len(engine.calls) == 2 and ln.flag_note == guard.SCRIPT_LEAK_NOTE

    def test_a_subtitle_title_is_left_alone(self):
        engine = self.Eng({500: "His face 凹 and he stood perfectly still in the doorway."})
        lines = [Line(idx=0, start=0, end=1, zh=self.SRC, id=500)]
        translate_pipeline.translate_lines_with_engine(lines, engine, {}, batch_size=1,
                                                       style_guidelines="Keep 凹 as written.")
        assert len(engine.calls) == 1


class TestNovelNumbersAndHeaders:
    def test_a_changed_number_is_found(self):
        assert guard.changed_number("气温三十五度，温度35度", "It was 95 degrees")
        assert guard.changed_number("他花了1,200元", "He spent 120 yuan")

    def test_same_spelled_out_or_single_digit_numbers_are_not(self):
        assert not guard.changed_number("温度35度", "It was 35 degrees")
        assert not guard.changed_number("花了1,200元", "He spent 1200 yuan")
        assert not guard.changed_number("温度35度", "It was thirty-five degrees")
        assert not guard.changed_number("他有3个苹果", "He had 4 apples")

    def test_a_carried_over_heading_is_found_unless_the_source_has_one(self):
        assert guard.added_chapter_header("他走进房间。", "Chapter 1 1: He walked into the room.")
        assert not guard.added_chapter_header("第一章 开始", "Chapter 1: The Beginning")
        assert not guard.added_chapter_header("他走进房间。", "He walked into the room.")

    def test_novel_line_with_a_changed_number_is_flagged(self):
        class Eng(Scripted):
            def translate_batch(self, zh_lines, context):
                return ["It was 95 degrees outside and nobody moved in the street."]
        lines = [Line(idx=0, start=0, end=1, zh="外面气温35度，街上没有人动", id=501)]
        translate_pipeline.translate_lines_with_engine(lines, Eng(), NOVEL, batch_size=1)
        assert lines[0].flag == FLAG and lines[0].flag_note == guard.NUMBER_NOTE


def test_the_merged_or_shifted_re_ask_saves_no_em_dashes():
    lines = [Line(idx=0, start=0, end=1, zh="他来了", id=1), Line(idx=1, start=1, end=2, zh="好", id=2)]
    lines[0].en, lines[1].en = "他来了", "Fine."
    guard.guard_batch(lines, lambda part: ["He—the king—came."] * len(part), lambda: False)
    assert lines[0].en == "He, the king, came."


def test_the_pipeline_keeps_an_em_dash_the_source_has():
    lines = [Line(idx=0, start=0, end=1, zh="我知道——不，我希望", id=310)]

    class Dashy(Scripted):
        def translate_batch(self, zh_lines, context):
            self.calls.append(list(context["line_ids"]))
            return ["I knew—no, I hoped."]
    translate_pipeline.translate_lines_with_engine(lines, Dashy(), {}, batch_size=1)
    assert lines[0].en == "I knew—no, I hoped."


def test_a_novel_divider_line_becomes_a_scene_break_without_a_model_call():
    lines = [Line(idx=0, start=0, end=1, zh="————————", id=5), Line(idx=1, start=1, end=2, zh="好", id=6)]

    class Eng(Scripted):
        def translate_batch(self, zh_lines, context):
            self.calls.append(list(context["line_ids"]))
            return ["Fine."] * len(zh_lines)
    engine = Eng()
    translate_pipeline.translate_lines_with_engine(lines, engine, NOVEL, batch_size=5)
    assert [ln.en for ln in lines] == ["* * *", "Fine."]
    assert engine.calls == [[6]]


def test_a_dash_line_in_subtitles_still_goes_to_the_model():
    lines = [Line(idx=0, start=0, end=1, zh="———", id=7)]

    class Eng(Scripted):
        def translate_batch(self, zh_lines, context):
            self.calls.append(list(context["line_ids"]))
            return ["..."] * len(zh_lines)
    engine = Eng()
    translate_pipeline.translate_lines_with_engine(lines, engine, {}, batch_size=5)
    assert lines[0].en == "..." and engine.calls == [[7]]


LOOP = "I'm sorry. " * 30


class TestRunawayLoop:
    def test_a_stuck_phrase_is_unusable(self):
        assert guard.unusable_reply("对不起", LOOP) == guard.LOOP_REASON

    @pytest.mark.parametrize("source,reply", [
        ("谢谢！谢谢！谢谢！谢谢！", "Thank you! Thank you! Thank you! Thank you!"),
        ("不，不，不，不！", "No, no, no, no!"),
        ("哈哈哈哈哈哈", "Ha ha ha ha ha ha"),
        ("他说了两遍", '"Run for your lives now." "Run for your lives now."'),
        ("一亿", "100,000,000"),
    ])
    def test_real_repetition_is_not_a_loop(self, source, reply):
        assert not guard.runaway_loop(source, reply)


class TestLoopInATranslateRun:
    """Claude skips the merged-or-shifted guard on Auto; the loop check still runs."""

    def _engine(self, *script):
        engine = Scripted(*script)
        engine.name, engine.model = "claude", "claude-sonnet-5-5"
        return engine

    def test_a_loop_is_asked_again(self):
        engine = self._engine({101: LOOP})
        lines = _lines()
        _, errors = _run(engine, lines)
        assert engine.calls[1:] == [[101]]
        assert [ln.en for ln in lines] == GOOD and not errors and not _flagged(lines)

    def test_a_single_line_batch_is_asked_again_too(self):
        engine = self._engine({100: LOOP})
        lines = _lines(1)
        _run(engine, lines)
        assert engine.calls == [[100], [100]] and lines[0].en == GOOD[0]

    def test_two_loops_leave_the_line_blank_and_flagged(self):
        engine = self._engine({101: LOOP}, {101: LOOP})
        lines = _lines()
        _, errors = _run(engine, lines)
        assert len(engine.calls) == 2 and lines[1].en == ""
        assert lines[1].flag == FLAG and guard.LOOP_REASON in lines[1].flag_note
        assert "merged or shifted" not in lines[1].flag_note
        assert "1 of 6 lines" in errors[0]["error"]

    def test_a_forced_rerun_keeps_the_old_english(self):
        lines = _lines()
        for ln in lines:
            ln.en = "Old."
        _run(self._engine({101: LOOP}), lines, force_retranslate=True)
        assert lines[1].en == "Old." and lines[0].en == GOOD[0]

    def test_turning_the_check_off_writes_the_loop(self):
        engine = self._engine({101: LOOP})
        lines = _lines()
        _run(engine, lines, check_replies=False)
        assert len(engine.calls) == 1 and lines[1].en.startswith("I'm sorry. I'm sorry.")

    def test_a_guard_reask_cannot_swap_in_a_loop(self):
        sources = ["对不起", "走吧"]
        same = "I really do not know."
        engine = Scripted({100: same, 101: same}, {100: LOOP})
        lines = _lines(2, sources)
        _run(engine, lines)
        assert engine.calls == [[100, 101], [100], [101]] and lines[0].en == same
