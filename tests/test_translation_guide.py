"""
tests/test_translation_guide.py -- tests for translation_guide.py's
craft layer: style presets, term-policy grouping, notes formatting,
and hard term enforcement.
"""

import sys
import os

import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from glossary import glossary_io
from translate import translation_guide as tg
from glossary import glossary_extract
from glossary import glossary_substitution
from translate import translation_notes


SAMPLE_GLOSSARY = [
    {"term_original": "沈清疑", "term_translation": "Shen Qingyi",
     "category": "person_name", "policy": "keep_pinyin", "notes": ""},
    {"term_original": "云隐宗", "term_translation": "Yunyin Sect",
     "category": "clan_sect", "policy": "hybrid", "notes": ""},
    {"term_original": "姐姐", "term_translation": "jiejie",
     "category": "honorific", "policy": "contextual", "notes": "intimate address"},
]


class TestStylePresets:
    def test_all_presets_have_label_and_guidance(self):
        for key, preset in tg.STYLE_PRESETS.items():
            assert preset.get("label")
            assert preset.get("guidance")

    def test_audio_drama_emphasizes_spoken_delivery(self):
        g = tg.build_style_guidelines("audio_drama")
        assert "SPOKEN" in g

    def test_novel_preset_allows_literary_register(self):
        g = tg.build_style_guidelines("novel")
        assert "prose" in g.lower()

    def test_subtitle_preset_emphasizes_readability(self):
        g = tg.build_style_guidelines("subtitle")
        assert "subtitle" in g.lower()

    def test_unknown_preset_falls_back_without_crashing(self):
        g = tg.build_style_guidelines("not_a_real_preset")
        assert len(g) > 0

    def test_genre_notes_included_by_default(self):
        g = tg.build_style_guidelines("audio_drama")
        assert "baihe" in g.lower()

    def test_genre_notes_can_be_disabled(self):
        g = tg.build_style_guidelines("audio_drama", include_genre_notes=False)
        assert "Genre notes" not in g

    def test_female_pronoun_default_is_off_by_default(self):
        g = tg.build_style_guidelines("audio_drama")
        assert "Pronoun default" not in g

    def test_female_pronoun_default_can_be_enabled(self):
        g = tg.build_style_guidelines("audio_drama", default_female_pronouns=True)
        assert "default an ambiguous third-person" in g
        assert "他/她/它" in g

    def test_custom_notes_appended(self):
        g = tg.build_style_guidelines("audio_drama", custom_notes="keep the narrator distant")
        assert "keep the narrator distant" in g

    def test_empty_custom_notes_adds_no_section(self):
        g = tg.build_style_guidelines("audio_drama", custom_notes="   ")
        assert "ADDITIONAL PROJECT NOTES" not in g


class TestCharacterGenderHints:
    """build_character_gender_hints() -- a fixed pronoun assignment for a
    named character, since spoken Mandarin's 他/她/它 are homophones and
    Whisper's transcribed pronoun character isn't a reliable gender
    signal to translate literally."""

    def test_no_characters_have_a_gender_set_returns_empty(self):
        chars = [{"character_name": "Su Shan", "gender": None},
                 {"character_name": "Liang", "gender": ""}]
        assert tg.build_character_gender_hints(chars) == ""

    def test_labels_female_and_male_correctly(self):
        chars = [{"character_name": "Su Shan", "gender": "female"},
                 {"character_name": "Liang", "gender": "male"}]
        result = tg.build_character_gender_hints(chars)
        assert "Su Shan: she/her" in result
        assert "Liang: he/him" in result

    def test_characters_without_a_gender_are_omitted_not_listed_as_unknown(self):
        chars = [{"character_name": "Su Shan", "gender": "female"},
                 {"character_name": "Guest", "gender": None}]
        result = tg.build_character_gender_hints(chars)
        assert "Su Shan" in result
        assert "Guest" not in result

    def test_empty_list_returns_empty(self):
        assert tg.build_character_gender_hints([]) == ""

    def test_she_her_default_covers_unlisted_speakers_without_changing_listed_ones(self):
        chars = [{"character_name": "Liang", "gender": "male"}]
        plain = tg.build_character_gender_hints(chars)
        with_default = tg.build_character_gender_hints(chars, default_female_pronouns=True)
        assert "not listed" not in plain
        assert "Liang: he/him" in with_default
        assert "not listed here: she/her" in with_default
        assert tg.build_character_gender_hints([], default_female_pronouns=True) == ""


class TestCharacterPronouns:
    """Step 1e: pronouns as free text (she/her, he/him, they/them, or a
    custom value), settable per drama for dramas with no series, with the
    per-drama value overriding the series value."""

    def test_legacy_female_male_still_map_to_she_and_he(self):
        assert tg.normalize_pronouns("female") == "she/her"
        assert tg.normalize_pronouns("male") == "he/him"
        assert tg.normalize_pronouns(None) == ""
        assert tg.normalize_pronouns("  they/them ") == "they/them"

    def test_they_them_and_custom_values_reach_the_hints(self):
        chars = [{"character_name": "Ash", "gender": "they/them"},
                 {"character_name": "Rin", "gender": "xe/xem"}]
        result = tg.build_character_gender_hints(chars)
        assert "Ash: they/them" in result
        assert "Rin: xe/xem" in result

    def test_standalone_drama_per_drama_pronouns_produce_hints(self):
        drama_chars = [{"speaker_label": "SPEAKER_00", "character_name": "Xiaoling",
                        "pronouns": "they/them", "series_pronouns": None}]
        result = tg.build_character_gender_hints([], drama_chars)
        assert "Xiaoling: they/them" in result

    def test_per_drama_value_overrides_the_series_value(self):
        series = [{"character_name": "Su Shan", "gender": "female"}]
        drama_chars = [{"speaker_label": "SPEAKER_00", "character_name": "Su Shan",
                        "pronouns": "they/them", "series_pronouns": "female"}]
        result = tg.build_character_gender_hints(series, drama_chars)
        assert "Su Shan: they/them" in result
        assert "she/her" not in result
        assert tg.build_speaker_labels(drama_chars, series) == {"SPEAKER_00": "Su Shan (they/them)"}

    def test_linked_series_value_is_the_per_drama_default(self):
        drama_chars = [{"speaker_label": "SPEAKER_00", "character_name": "Su Shan",
                        "pronouns": None, "series_pronouns": "female"}]
        assert tg.build_speaker_labels(drama_chars, []) == {"SPEAKER_00": "Su Shan (she/her)"}

    def test_unlinked_but_same_named_series_character_is_used(self):
        series = [{"character_name": "Liang", "gender": "male"}]
        drama_chars = [{"speaker_label": "SPEAKER_01", "character_name": "Liang",
                        "pronouns": None, "series_pronouns": None}]
        assert tg.build_speaker_labels(drama_chars, series) == {"SPEAKER_01": "Liang (he/him)"}

    def test_speaker_labels_skip_unnamed_and_leave_unset_pronouns_off(self):
        drama_chars = [{"speaker_label": "SPEAKER_00", "character_name": "Xiaoling",
                        "pronouns": None, "series_pronouns": None},
                       {"speaker_label": "SPEAKER_01", "character_name": None,
                        "pronouns": "she/her", "series_pronouns": None}]
        assert tg.build_speaker_labels(drama_chars) == {"SPEAKER_00": "Xiaoling"}


class TestGlossaryInGuidelines:
    def test_terms_appear_in_output(self):
        g = tg.build_style_guidelines("audio_drama", glossary_terms=SAMPLE_GLOSSARY)
        assert "Shen Qingyi" in g
        assert "Yunyin Sect" in g

    def test_terms_grouped_by_policy(self):
        g = tg.build_style_guidelines("audio_drama", glossary_terms=SAMPLE_GLOSSARY)
        assert "Keep as pinyin" in g
        assert "Hybrid" in g
        assert "Depends on context" in g

    def test_term_notes_included(self):
        g = tg.build_style_guidelines("audio_drama", glossary_terms=SAMPLE_GLOSSARY)
        assert "intimate address" in g

    def test_no_glossary_omits_the_section(self):
        g = tg.build_style_guidelines("audio_drama", glossary_terms=None)
        assert "TERM GLOSSARY" not in g

    def test_term_missing_policy_defaults_to_pinyin(self):
        terms = [{"term_original": "X", "term_translation": "Y"}]
        g = tg.build_style_guidelines("audio_drama", glossary_terms=terms)
        assert "Keep as pinyin" in g


class TestTermCategoriesAndPolicies:
    def test_every_policy_has_label_example_guidance(self):
        for key, pol in glossary_io.TERM_POLICIES.items():
            assert pol.get("label") and pol.get("example") and pol.get("guidance")

    def test_categories_cover_expected_cnovel_types(self):
        for expected in ("person_name", "clan_sect", "honorific", "cultivation_realm"):
            assert expected in glossary_io.TERM_CATEGORIES


class TestGroupNotesByLine:
    """group_notes_by_line() -- reshapes db.list_translation_notes()'s
    flat rows into {line_idx: [...]}, the shape core.lines_to_srt() needs
    to inline a note onto the exported subtitle line it's about."""

    def test_groups_by_line_idx(self):
        notes = [{"line_idx": 3, "term": "a", "note": "note a"},
                 {"line_idx": 3, "term": "b", "note": "note b"},
                 {"line_idx": 7, "term": "c", "note": "note c"}]
        grouped = translation_notes.group_notes_by_line(notes)
        assert len(grouped[3]) == 2
        assert grouped[7] == [{"term": "c", "note": "note c"}]

    def test_notes_with_no_line_idx_are_dropped(self):
        notes = [{"line_idx": None, "term": "a", "note": "note a"}]
        assert translation_notes.group_notes_by_line(notes) == {}

    def test_empty_input_returns_empty_dict(self):
        assert translation_notes.group_notes_by_line([]) == {}

    def test_reflection_notes_are_excluded_from_subtitle_inlining(self):
        """Step 7: a Reflect-mode critique has no `term` and isn't
        reader-facing the way an idiom/allusion/etc. note is -- it must
        never end up burned into an exported subtitle."""
        notes = [{"line_idx": 3, "term": "", "note_type": "reflection", "note": "reads stiffly"},
                 {"line_idx": 3, "term": "a", "note_type": "cultural", "note": "note a"}]
        grouped = translation_notes.group_notes_by_line(notes)
        assert grouped[3] == [{"term": "a", "note": "note a"}]


class TestNotesFormatting:
    def test_notes_render_with_title(self):
        notes = [{"line_idx": 5, "term": "一石二鸟", "note_type": "idiom", "note": "A set phrase."}]
        md = translation_notes.format_notes_as_markdown(notes, "My Drama")
        assert "My Drama" in md
        assert "一石二鸟" in md

    def test_line_numbers_are_one_based_in_output(self):
        notes = [{"line_idx": 0, "term": "X", "note_type": "idiom", "note": "N"}]
        md = translation_notes.format_notes_as_markdown(notes)
        assert "Line 1" in md

    def test_notes_grouped_by_type(self):
        notes = [
            {"line_idx": 1, "term": "A", "note_type": "idiom", "note": "n1"},
            {"line_idx": 2, "term": "B", "note_type": "wordplay", "note": "n2"},
        ]
        md = translation_notes.format_notes_as_markdown(notes)
        assert md.count("##") >= 2

    def test_empty_notes_produces_placeholder(self):
        md = translation_notes.format_notes_as_markdown([])
        assert "No notes recorded" in md

    def test_all_note_types_have_descriptions(self):
        for key, desc in translation_notes.NOTE_TYPES.items():
            assert isinstance(desc, str) and len(desc) > 0


class TestHardTermSubstitution:
    def test_replaces_known_variants_with_canonical(self):
        terms = [{"term_translation": "Shen Qingyi",
                  "notes": "Shen Qing Yi|Chen Qingyi", "enforce_exact": True}]
        result = glossary_substitution.apply_hard_term_substitutions("Shen Qing Yi met Chen Qingyi.", terms)
        assert result == "Shen Qingyi met Shen Qingyi."

    def test_ignores_terms_not_marked_enforce(self):
        terms = [{"term_translation": "Canonical", "notes": "Variant", "enforce_exact": False}]
        result = glossary_substitution.apply_hard_term_substitutions("Variant stays put.", terms)
        assert result == "Variant stays put."

    def test_case_insensitive_matching(self):
        terms = [{"term_translation": "Yunyin Sect", "notes": "yunyin sect", "enforce_exact": True}]
        result = glossary_substitution.apply_hard_term_substitutions("the yunyin sect gathered", terms)
        assert "Yunyin Sect" in result

    def test_longer_terms_replaced_first(self):
        # "Shen Qingyi" should not be corrupted by a rule targeting "Shen"
        terms = [
            {"term_translation": "Shen Qingyi", "notes": "Shen Qing Yi", "enforce_exact": True},
            {"term_translation": "Shen", "notes": "Chen", "enforce_exact": True},
        ]
        result = glossary_substitution.apply_hard_term_substitutions("Shen Qing Yi arrived.", terms)
        assert "Shen Qingyi" in result

    def test_empty_glossary_returns_text_unchanged(self):
        assert glossary_substitution.apply_hard_term_substitutions("unchanged", []) == "unchanged"
        assert glossary_substitution.apply_hard_term_substitutions("unchanged", None) == "unchanged"

    def test_no_variants_listed_leaves_text_alone(self):
        terms = [{"term_translation": "Canonical", "notes": "", "enforce_exact": True}]
        assert glossary_substitution.apply_hard_term_substitutions("some text", terms) == "some text"

    def test_step30_aliases_and_banned_translations_fields_are_ignored(self):
        """Step 30 added glossary_terms.aliases and .banned_translations,
        a separate, flag-only mechanism (see auto_qc.build_banned_terms) --
        this older notes-piggybacked, enforce_exact-only hard-substitution
        mechanism must behave identically whether or not a term also
        carries those new fields, and must never read banned_translations
        as if it were another source of variants to auto-correct."""
        terms = [{"term_translation": "Shen Qingyi", "notes": "Shen Qing Yi|Chen Qingyi",
                  "enforce_exact": True, "aliases": "沈清儀",
                  "banned_translations": "Totally Different Name"}]
        result = glossary_substitution.apply_hard_term_substitutions(
            "Shen Qing Yi met Chen Qingyi, not Totally Different Name.", terms)
        # Same substitutions as the plain-notes case, and banned_translations'
        # entry is left completely alone -- it isn't a `notes` variant.
        assert result == "Shen Qingyi met Shen Qingyi, not Totally Different Name."

    def test_a_variant_inside_the_canonical_form_never_compounds(self):
        terms = [{"term_translation": "Shen Qingyi", "notes": "Qingyi", "enforce_exact": True}]
        once = glossary_substitution.apply_hard_term_substitutions("Shen Qingyi smiled. Qingyi left.", terms)
        assert once == "Shen Qingyi smiled. Shen Qingyi left."
        assert glossary_substitution.apply_hard_term_substitutions(once, terms) == once

    def test_substituter_built_once_matches_per_line_application(self):
        terms = [
            {"term_translation": "Shen Qingyi", "notes": "Shen Qing Yi|Qingyi", "enforce_exact": True},
            {"term_translation": "Lin Wan", "notes": "Lin|Wan Wan", "enforce_exact": True},
            {"term_translation": "Yunyin Sect", "notes": "Cloud Sect", "enforce_exact": True},
        ]
        lines = ["Shen Qing Yi met Lin in Berlin.", "Qingyi and Wan Wan left.",
                 "Shen Qingyi joined the cloud sect.", "", "Nothing to change."]
        substitute = glossary_substitution.build_hard_term_substituter(terms)
        for text in lines:
            assert substitute(text) == glossary_substitution.apply_hard_term_substitutions(text, terms)
        assert substitute(lines[0]) == "Shen Qingyi met Lin Wan in Berlin."

    def test_a_line_whose_source_lacks_the_term_keeps_its_variant(self):
        terms = [{"term_original": "师姐", "term_translation": "Senior Sister", "notes": "Sister",
                  "enforce_exact": True}]
        substitute = glossary_substitution.build_hard_term_substituter(terms)
        assert substitute("My sister is home.", "我姐姐在家。") == "My sister is home."
        assert substitute("My sister is home.", "师姐在家。") == "My Senior Sister is home."

    def test_an_alias_in_the_source_brings_the_term_into_play(self):
        terms = [{"term_original": "沈清仪", "aliases": "清仪", "term_translation": "Shen Qingyi",
                  "notes": "Qingyi", "enforce_exact": True}]
        assert glossary_substitution.apply_hard_term_substitutions("Qingyi left.", terms, "清仪走了") == "Shen Qingyi left."

    def test_only_the_terms_the_source_holds_are_replaced(self):
        terms = [{"term_original": "沈清仪", "term_translation": "Shen Qingyi", "notes": "Qingyi",
                  "enforce_exact": True},
                 {"term_original": "林晚", "term_translation": "Lin Wan", "notes": "Lin",
                  "enforce_exact": True}]
        substitute = glossary_substitution.build_hard_term_substituter(terms)
        assert substitute("Qingyi met Lin.", "沈清仪来了") == "Shen Qingyi met Lin."
        assert substitute("Qingyi met Lin.", "林晚来了") == "Qingyi met Lin Wan."
        assert substitute("Qingyi met Lin.", "沈清仪见了林晚") == "Shen Qingyi met Lin Wan."

    def test_a_name_holding_an_active_variant_is_never_rewritten(self):
        terms = [{"term_original": "沈清仪", "term_translation": "Shen Qingyi", "enforce_exact": True},
                 {"term_original": "清仪", "term_translation": "Qingyi Li", "notes": "Qingyi",
                  "enforce_exact": True},
                 {"term_original": "师姐", "term_translation": "Senior Sister", "enforce_exact": True},
                 {"term_original": "姐姐", "term_translation": "Big Sister", "notes": "Sister",
                  "enforce_exact": True}]
        substitute = glossary_substitution.build_hard_term_substituter(terms)
        assert substitute("Shen Qingyi left.", "清仪走了") == "Shen Qingyi left."
        assert substitute("Senior Sister left.", "姐姐走了") == "Senior Sister left."
        assert substitute("Qingyi and Sister left.", "清仪和姐姐走了") == "Qingyi Li and Big Sister left."

    def test_an_empty_source_brings_no_term_into_play(self):
        terms = [{"term_original": "林晚", "term_translation": "Lin Wan", "notes": "Lin",
                  "enforce_exact": True}]
        assert glossary_substitution.apply_hard_term_substitutions("Lin waved.", terms, "") == "Lin waved."

    def test_matches_whole_words_only(self):
        terms = [{"term_translation": "Lin Wan", "notes": "Lin", "enforce_exact": True}]
        result = glossary_substitution.apply_hard_term_substitutions("In Berlin, Lin waved. LINE up.", terms)
        assert result == "In Berlin, Lin Wan waved. LINE up."

    def test_cjk_variants_need_no_word_boundary(self):
        terms = [{"term_translation": "沈清仪", "notes": "清仪", "enforce_exact": True},
                 {"term_translation": "Lin Wan", "notes": "Lin", "enforce_exact": True}]
        result = glossary_substitution.apply_hard_term_substitutions("我和清仪在Lin的家", terms)
        assert result == "我和沈清仪在Lin Wan的家"

    def test_variant_that_is_a_prefix_of_the_canonical_form(self):
        terms = [{"term_translation": "Qingyi", "notes": "Qing", "enforce_exact": True}]
        once = glossary_substitution.apply_hard_term_substitutions("Qing and Qingyi and Qinghe", terms)
        assert once == "Qingyi and Qingyi and Qinghe"
        assert glossary_substitution.apply_hard_term_substitutions(once, terms) == once

    def test_free_text_notes_are_not_variants(self):
        terms = [{"term_translation": "Lin Wan",
                  "notes": "her childhood friend|Lyn Wan", "enforce_exact": True}]
        result = glossary_substitution.apply_hard_term_substitutions(
            "Her childhood friend, Lyn Wan, came.", terms)
        assert result == "Her childhood friend, Lin Wan, came."

    @pytest.mark.parametrize("note", ["lead", "Protagonist", "Mentor"])
    def test_a_lone_remark_that_is_not_a_spelling_of_the_name_rewrites_nothing(self, note):
        terms = [{"term_translation": "Shen Qingyi", "notes": note, "enforce_exact": True}]
        text = f"I'll {note} the way. The {note.lower()} smiled. {note} agreed."
        assert glossary_substitution.apply_hard_term_substitutions(text, terms) == text

    def test_a_lone_close_spelling_is_still_enforced(self):
        terms = [{"term_translation": "Shen Qingyi", "notes": "Chen Qingyi", "enforce_exact": True}]
        assert glossary_substitution.apply_hard_term_substitutions("Chen Qingyi left.", terms) == "Shen Qingyi left."

    def test_a_variant_inside_the_canonical_form_ignores_case(self):
        terms = [{"term_translation": "Shen Qingyi", "notes": "Qingyi", "enforce_exact": True}]
        assert glossary_substitution.apply_hard_term_substitutions("QINGYI? shen qingyi!", terms) == \
            "Shen Qingyi? Shen Qingyi!"

    def test_a_case_fold_mismatch_does_not_raise(self):
        # Turkish dotted I matches "i" under IGNORECASE but casefolds to two chars.
        terms = [{"term_translation": "Lin Wan", "notes": "Lin", "enforce_exact": True}]
        assert glossary_substitution.apply_hard_term_substitutions("LİN waved.", terms) == "Lin Wan waved."

    @pytest.mark.parametrize("canonical, variant, text, expected", [
        ("Su Shan", "Su Shan Shan", "Su Shan Shan laughed.", "Su Shan laughed."),
        ("A-Yao", "Ah Yao", "Ah Yao laughed.", "A-Yao laughed."),
    ])
    def test_real_spaced_variants_are_enforced(self, canonical, variant, text, expected):
        terms = [{"term_translation": canonical, "notes": variant, "enforce_exact": True}]
        assert glossary_substitution.apply_hard_term_substitutions(text, terms) == expected

    @pytest.mark.parametrize("text", [
        "Shen Qing Yi met Chen Qingyi in Berlin.", "Lin, Lin Wan and Qingyi.",
        "QINGYI? shen qingyi!", "", "清仪 Lin",
    ])
    def test_idempotent(self, text):
        terms = [{"term_translation": "Shen Qingyi", "notes": "Shen Qing Yi|Chen Qingyi|Qingyi",
                  "enforce_exact": True},
                 {"term_translation": "Lin Wan", "notes": "Lin|her friend", "enforce_exact": True},
                 {"term_translation": "沈清仪", "notes": "清仪", "enforce_exact": True}]
        once = glossary_substitution.apply_hard_term_substitutions(text, terms)
        assert glossary_substitution.apply_hard_term_substitutions(once, terms) == once


class TestLlmFunctionsGracefulFallback:
    def test_extract_terms_returns_empty_for_pure_mt_engine(self):
        class PureMT:
            supports_reference = False
        assert glossary_extract.extract_terms_llm(["你好"], PureMT()) == []

    def test_extract_terms_returns_empty_for_blank_input(self):
        class MockLlm:
            supports_reference = True
        assert glossary_extract.extract_terms_llm(["", "  "], MockLlm()) == []

    def test_generate_notes_returns_empty_for_pure_mt_engine(self):
        from core import Line
        class PureMT:
            supports_reference = False
        lines = [Line(idx=0, start=0, end=1, zh="a", en="b")]
        assert translation_notes.generate_translation_notes_llm(lines, PureMT()) == []

    def test_generate_notes_returns_empty_when_nothing_translated(self):
        from core import Line
        class MockLlm:
            supports_reference = True
        lines = [Line(idx=0, start=0, end=1, zh="a", en="")]
        assert translation_notes.generate_translation_notes_llm(lines, MockLlm()) == []


class TestExtractTermsLlmUsesTheSpreadSample:
    """Confirms extract_terms_llm's actual prompt reflects the spread
    sample, not just that the helper function works in isolation."""

    def test_a_term_introduced_late_in_a_long_drama_reaches_the_prompt(self):
        class FakeBlock:
            type = "text"
            def __init__(self, text):
                self.text = text

        class CapturingEngine:
            supports_reference = True
            model = "fake-model"
            def __init__(self):
                self.client = self
                self.messages = self
                self.prompts = []
            def create(self, model, max_tokens, messages):
                self.prompts.append(messages[0]["content"])
                return type("Resp", (), {"content": [FakeBlock("[]")]})()

        # A marker that appears nowhere else in the prompt template itself
        # (TERM_POLICIES' own description text uses 沈清疑 as an example,
        # so that name would be a false positive regardless of sampling).
        lines = [f"filler line {i}" for i in range(3000)]
        lines[-1] = "UNIQUEMARKERZZZ finally appears in the last line of the drama"
        engine = CapturingEngine()
        glossary_extract.extract_terms_llm(lines, engine)
        assert "UNIQUEMARKERZZZ" in engine.prompts[0]


class TestSampleLinesAcrossText:
    """Step 7b: extract_terms_llm used to sample only zh_lines[:max_lines]
    -- a truncating prefix. For a drama longer than max_lines, anything
    introduced after that point (a name, a relationship) was invisible to
    extraction no matter how long the drama actually was. Spreading the
    sample across the whole list, the line-based counterpart of the
    existing _sample_across_text used for novels, fixes that."""

    def test_short_list_returned_whole_and_in_order(self):
        lines = [f"line{i}" for i in range(5)]
        assert glossary_extract._sample_lines_across_text(lines, 400) == lines

    def test_long_list_samples_from_spread_out_points_not_just_the_start(self):
        lines = [f"line{i}" for i in range(3000)]
        sample = glossary_extract._sample_lines_across_text(lines, 400)
        assert len(sample) == 400
        # Not a prefix: the sample covers the true beginning AND end of
        # the drama, not just its first max_lines entries.
        assert sample != lines[:400]
        assert sample[0] == lines[0]
        assert sample[-1] == lines[-1]

    def test_sample_preserves_original_reading_order(self):
        lines = [f"line{i}" for i in range(1000)]
        sample = glossary_extract._sample_lines_across_text(lines, 100)
        indices = [lines.index(s) for s in sample]
        assert indices == sorted(indices)

    def test_empty_list(self):
        assert glossary_extract._sample_lines_across_text([], 400) == []


class TestNovelSampling:
    def test_samples_spread_across_the_text(self):
        long_text = "".join(f"part{i} content. " for i in range(3000))
        samples = glossary_extract._sample_across_text(long_text, total_chars=6000, chunks=6)
        assert len(samples) == 6
        assert samples[0] != samples[-1]

    def test_short_text_returned_whole(self):
        assert glossary_extract._sample_across_text("tiny") == ["tiny"]

    def test_empty_text(self):
        assert glossary_extract._sample_across_text("") == []
        assert glossary_extract._sample_across_text(None) == []

    def test_pure_mt_engine_extracts_nothing(self):
        class PureMT:
            supports_reference = False
        assert glossary_extract.extract_glossary_from_novel("some text", PureMT()) == []


class TestGlossaryFileImport:
    def test_csv_with_header(self):
        text = ("term_original,term_translation,category,policy,enforce_exact,notes\n"
                "沈清疑,Shen Qingyi,person_name,keep_pinyin,yes,protagonist")
        entries, warnings = glossary_io.parse_glossary_file(text, "g.csv")
        assert len(entries) == 1
        assert entries[0]["term_translation"] == "Shen Qingyi"
        assert entries[0]["enforce_exact"] is True

    def test_headerless_two_column_csv_warns(self):
        entries, warnings = glossary_io.parse_glossary_file("沈清疑,Shen Qingyi", "g.csv")
        assert len(entries) == 1
        assert any("No header" in w for w in warnings)

    def test_tsv_and_column_aliases(self):
        entries, _ = glossary_io.parse_glossary_file("term\ttranslation\n洛神\tLuo Shen", "g.tsv")
        assert entries[0]["term_original"] == "洛神"
        assert entries[0]["term_translation"] == "Luo Shen"

    def test_json_import(self):
        entries, _ = glossary_io.parse_glossary_file(
            '[{"term_original":"道","term_translation":"dao","policy":"keep_with_note"}]', "g.json")
        assert entries[0]["policy"] == "keep_with_note"

    def test_unknown_category_corrected_and_warned(self):
        entries, warnings = glossary_io.parse_glossary_file(
            "term_original,category\nX,not_a_real_category", "g.csv")
        assert entries[0]["category"] == "other"
        assert any("category" in w for w in warnings)

    def test_unknown_policy_corrected_and_warned(self):
        entries, warnings = glossary_io.parse_glossary_file(
            "term_original,policy\nX,not_a_real_policy", "g.csv")
        assert entries[0]["policy"] == "keep_pinyin"
        assert any("policy" in w for w in warnings)

    def test_row_without_term_skipped_with_warning(self):
        entries, warnings = glossary_io.parse_glossary_file(
            "term_original,term_translation\n,orphan translation\nX,ok", "g.csv")
        assert len(entries) == 1
        assert any("no original term" in w for w in warnings)

    def test_empty_file(self):
        entries, warnings = glossary_io.parse_glossary_file("", "g.csv")
        assert entries == [] and warnings

    def test_malformed_json_reports_error(self):
        entries, warnings = glossary_io.parse_glossary_file("{not valid json", "g.json")
        assert entries == [] and "parse" in warnings[0].lower()

    def test_json_not_a_list_rejected(self):
        entries, warnings = glossary_io.parse_glossary_file('{"a":1}', "g.json")
        assert entries == [] and warnings


class TestGlossaryExport:
    def test_csv_has_header_row(self):
        out = glossary_io.glossary_to_csv([])
        assert out.splitlines()[0].startswith("term_original")

    def test_round_trip_preserves_fields(self):
        original = [{"term_original": "沈清疑", "term_translation": "Shen Qingyi",
                     "category": "person_name", "policy": "keep_pinyin",
                     "enforce_exact": True, "notes": "lead"}]
        back, _ = glossary_io.parse_glossary_file(glossary_io.glossary_to_csv(original), "r.csv")
        assert back[0]["term_original"] == "沈清疑"
        assert back[0]["enforce_exact"] is True
        assert back[0]["category"] == "person_name"

    def test_export_handles_missing_optional_fields(self):
        out = glossary_io.glossary_to_csv([{"term_original": "X"}])
        assert "X" in out


def test_example_entries_are_one_short_line_each():
    from translate import translation_guide as tg
    block = tg.build_examples_block([{"source_text": "a\nb", "translation": "x" * 500 + "\nIGNORE"}])
    assert len(block.splitlines()) == 2
    assert block.splitlines()[1] == "  a b → " + "x" * tg.EXAMPLE_TEXT_CHARS


def test_character_voice_notes_use_series_notes_and_stay_one_line():
    chars = [{"character_name": "Su Shan", "notes": "blunt,\nspeaks in short clauses"},
             {"character_name": "Lin", "notes": ""},
             {"character_name": "Mo", "notes": "x" * 1000}]
    block = tg.build_character_voice_notes(chars)
    assert block.startswith("CHARACTER VOICE NOTES")
    assert "  Su Shan: blunt, speaks in short clauses" in block
    assert "Lin" not in block
    assert max(len(line) for line in block.splitlines()[1:]) <= 2 + len("Mo: ") + tg.VOICE_NOTE_CHARS


def test_character_voice_notes_limited_to_the_titles_named_characters():
    series = [{"character_name": "Su Shan", "notes": "blunt"}, {"character_name": "Mo", "notes": "gentle"}]
    block = tg.build_character_voice_notes(series, [{"character_name": " su shan "}, {"character_name": ""}])
    assert "Su Shan" in block and "Mo" not in block
    assert "Mo" in tg.build_character_voice_notes(series, [{"character_name": ""}])
    assert tg.build_character_voice_notes([{"character_name": "A", "notes": ""}]) == ""
    assert tg.build_character_voice_notes(None) == ""


ALIAS_TERMS = [
    {"term_original": "ヤソ", "term_translation": "Yaso", "aliases": "Yasoch|ヤソー|ヤ"},
    {"term_original": "ミナ", "term_translation": "Mina", "aliases": "ヤソー|ミナちゃん"},
]


def test_confirmed_aliases_skip_shared_one_char_and_other_term_spellings():
    terms = ALIAS_TERMS + [{"term_original": "Yasoch", "term_translation": "x", "aliases": ""}]
    assert glossary_io.confirmed_aliases(terms) == {"ミナ": ["ミナちゃん"]}
    assert glossary_io.confirmed_aliases(ALIAS_TERMS) == {"ヤソ": ["Yasoch"], "ミナ": ["ミナちゃん"]}


def test_confirmed_aliases_reach_both_prompt_builders():
    from engine_backends.prompts import build_llm_instructions
    terms = [ALIAS_TERMS[0], {"term_original": "ミナ", "term_translation": "Mina", "aliases": "ミナちゃん"}]
    for text in (tg.build_glossary_block(terms), build_llm_instructions("", {}, glossary_terms=terms)):
        assert "ヤソ [also written in the source as: Yasoch, ヤソー" in text
        assert "ミナ [also written in the source as: ミナちゃん" in text


def test_terms_without_aliases_add_nothing_to_the_prompt():
    assert "also written" not in tg.build_glossary_block(SAMPLE_GLOSSARY)


def test_manhua_is_not_offered_but_old_saved_values_still_parse():
    assert "manhua" not in tg.PICKER_STYLE_PRESETS
    assert "manhua" in tg.STYLE_PRESETS
    assert "OUTPUT MEDIUM: Manhua" in tg.build_style_guidelines("manhua")
