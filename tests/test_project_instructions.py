"""
Tests for Step 12e: persisted per-drama / per-series project instructions
that reach the translation prompt, and the Draft / Standard / Release
starting tiers.
"""

from engine_backends import prompts, engine_registry, pricing


def _prompt(drama_meta, style_note=""):
    return prompts.build_llm_instructions(style_note, drama_meta)


class TestInstructionsInPrompt:
    def test_drama_instructions_appear_alongside_the_global_style_note(self):
        prompt = _prompt({"project_instructions": "Keep the narrator distant."},
                         style_note="Short lines.")
        assert "Keep the narrator distant." in prompt
        assert "- Additional style notes: Short lines." in prompt
        # Two separate entries, not one merged into the other.
        assert "Short lines.\n- Project instructions" in prompt

    def test_series_instructions_come_first_then_the_dramas_own(self):
        prompt = _prompt({"series_instructions": "SERIES RULE",
                          "project_instructions": "DRAMA RULE"})
        assert prompt.index("SERIES RULE") < prompt.index("DRAMA RULE")

    def test_multi_line_instructions_are_kept_whole(self):
        text = "Line one.\nLine two.\n\nLine four."
        assert text in _prompt({"project_instructions": text})

    def test_no_instructions_means_no_block(self):
        for meta in ({}, {"project_instructions": "   ", "series_instructions": None}):
            assert "Project instructions" not in _prompt(meta)
        assert prompts.build_project_instructions_block({}) == ""

    def test_instructions_stay_before_the_output_format_rule(self):
        prompt = _prompt({"project_instructions": "DRAMA RULE"})
        assert prompt.index("DRAMA RULE") < prompt.index("Return ONLY a JSON object")


class TestInstructionsPersistAndInherit:
    def test_drama_instructions_round_trip_and_reach_the_prompt(self, isolated_db):
        did = isolated_db.create_drama(title_en="A")
        isolated_db.update_drama(did, project_instructions="Formal register throughout.")
        drama = isolated_db.get_drama(did)
        assert drama["project_instructions"] == "Formal register throughout."
        assert "Formal register throughout." in _prompt(drama)

    def test_second_drama_in_the_series_inherits_series_instructions(self, isolated_db):
        sid = isolated_db.get_or_create_series("Series X")
        first = isolated_db.create_drama(title_en="Ep 1", series_id=sid)
        second = isolated_db.create_drama(title_en="Ep 2", series_id=sid)
        other = isolated_db.create_drama(title_en="Unrelated")
        isolated_db.update_series_instructions(sid, "Keep 师姐 as Shijie.")
        isolated_db.update_drama(first, project_instructions="Only for episode 1.")

        ep2 = isolated_db.get_drama(second)
        assert ep2["series_instructions"] == "Keep 师姐 as Shijie."
        assert not ep2.get("project_instructions")
        prompt = _prompt(ep2)
        assert "Keep 师姐 as Shijie." in prompt and "Only for episode 1." not in prompt

        assert "Keep 师姐 as Shijie." not in _prompt(isolated_db.get_drama(other))

        # list_dramas (the CLI's source of drama_meta) carries it too.
        by_id = {d["id"]: d for d in isolated_db.list_dramas()}
        assert by_id[second]["series_instructions"] == "Keep 师姐 as Shijie."
        assert by_id[other]["series_instructions"] is None

    def test_list_dramas_filters_still_work(self, isolated_db):
        isolated_db.create_drama(title_en="Needle", status="aligned")
        isolated_db.create_drama(title_en="Hay", status="translated")
        assert [d["title_en"] for d in isolated_db.list_dramas(search="Needle")] == ["Needle"]
        assert [d["title_en"] for d in isolated_db.list_dramas(status="translated")] == ["Hay"]

    def test_init_db_is_idempotent_with_the_new_columns(self, isolated_db):
        isolated_db.init_db()
        isolated_db.init_db()


class TestWorkflowTiers:
    EXPECTED = {
        "draft": ("deepseek", None, False, False),
        "standard": ("claude", "claude-sonnet-5-5", False, False),
        "release": ("claude", "claude-opus-5-5", False, True),
    }

    def test_tier_definitions(self):
        assert set(engine_registry.WORKFLOW_TIERS) == set(self.EXPECTED)
        for name, (engine, model, reflect, auto_qc) in self.EXPECTED.items():
            t = engine_registry.WORKFLOW_TIERS[name]
            assert (t["translation_engine"], t["engine_model"], t["reflect"], t["auto_qc"]) == (
                engine, model, reflect, auto_qc)
            assert t["translation_engine"] in engine_registry.ENGINES
            assert model is None or model in pricing.CLAUDE_MODELS




class TestTermConventions:
    TEXT = "Keep it formal.\n\nTerm conventions:\n- sects: translate\n- names: pinyin"

    def test_split_separates_prose_from_conventions(self):
        from services.glossary_common import split_term_conventions
        assert split_term_conventions(self.TEXT) == ("Keep it formal.", "- sects: translate\n- names: pinyin")
        assert split_term_conventions("Plain.") == ("Plain.", "")
        assert split_term_conventions("Term conventions:\n- a") == ("", "- a")

    def test_conventions_reach_the_translate_prompt(self):
        prompt = _prompt({"project_instructions": self.TEXT})
        assert "- sects: translate" in prompt and "- names: pinyin" in prompt

    def test_conventions_reach_the_glossary_extraction_prompt(self, monkeypatch):
        from glossary import glossary_extract
        prompts = []
        monkeypatch.setattr(glossary_extract, "call_llm_json",
                            lambda engine, prompt, **kw: prompts.append(prompt) or "[]")

        class Engine:
            supports_reference = True

        glossary_extract.extract_glossary_from_novel("林" * 100, Engine(), conventions="- sects: translate")
        glossary_extract.extract_glossary_from_novel("林" * 100, Engine())
        assert "- sects: translate" in prompts[0]
        assert "conventions for terms" not in prompts[1]

    def test_started_novel_run_passes_the_saved_conventions(self, isolated_db, monkeypatch):
        from services import glossary_extract_service as ges
        seen = {}
        monkeypatch.setattr(ges, "_start_extraction_job",
                            lambda job_id, target, *a, **kw: seen.update(kw) or True)
        monkeypatch.setattr(ges, "_read_drama_file", lambda *a, **kw: "原文")
        monkeypatch.setattr(ges, "_glossary_engine", lambda drama, name, model=None: ("claude", object()))
        monkeypatch.setattr("services.translate_run_service.refuse_when_cap_spent", lambda *a: None)
        sid = isolated_db.create_series("S")
        did = isolated_db.create_drama(title_zh="书", series_id=sid, media_type="novel",
                                       project_instructions=self.TEXT)
        ges.start_novel_glossary_run(did)
        assert seen["conventions"] == "- sects: translate\n- names: pinyin"


class TestNovelGlossaryReplyCleaning:
    WINDOW = "戚聞溪看了他一眼，她笑了。阿姨端來茶。"

    def _clean(self, entries):
        from glossary import glossary_extract
        return glossary_extract._clean_window_entries(entries, self.WINDOW)

    def test_a_term_not_copied_from_the_excerpt_is_dropped(self):
        kept = self._clean([{"term": "戚闻溪"}, {"term": "戚聞溪"}, {"term": ""}, "x"])
        assert [e["term"] for e in kept] == ["戚聞溪"]

    def test_a_pronoun_needs_a_quote_from_the_excerpt(self):
        kept = self._clean([
            {"term": "戚聞溪", "reason": "she/her, a student", "evidence": "她笑了"},
            {"term": "阿姨", "reason": "he/him", "evidence": "不在文中"},
            {"term": "茶", "reason": "She/her", "evidence": ""},
        ])
        assert kept[0]["reason"] == "she/her, a student"
        assert kept[1]["reason"] == "unclear"
        assert kept[2]["reason"] == "unclear"

    def test_a_quote_without_a_pronoun_or_title_does_not_support_a_gender(self):
        from glossary import glossary_extract
        window = "戚聞溪看了他一眼，她笑了。眯着的小眼睛裏露出一抹邪笑。阿姨端來茶。"
        kept = glossary_extract._clean_window_entries([
            {"term": "戚聞溪", "reason": "she/her", "evidence": "眯着的小眼睛裏露出一抹邪笑"},
            {"term": "阿姨", "reason": "she/her", "evidence": "阿姨端來茶"},
            {"term": "戚聞溪", "reason": "he/him", "evidence": "戚聞溪看了他一眼"},
        ], window)
        assert [e["reason"] for e in kept] == ["unclear", "she/her", "he/him"]

    def test_more_titles_and_kinship_terms_count_as_a_marker(self):
        from glossary import glossary_extract
        for quote in ("公子看了她一眼", "他兒子來了", "先生請坐", "爹爹笑了", "兄長說話"):
            assert glossary_extract._GENDER_MARKER.search(quote), quote

    def test_japanese_and_korean_quotes_are_not_held_to_the_chinese_markers(self, monkeypatch):
        import json
        from glossary import glossary_extract
        class Engine:
            supports_reference = True
        def run(language, text, term, quote):
            reply = [{"term": term, "reason": "she/her", "evidence": quote,
                      "suggested_translation": "X", "category": "person_name"}]
            monkeypatch.setattr(glossary_extract, "_sample_across_text", lambda *a, **k: [text])
            monkeypatch.setattr(glossary_extract, "call_llm_json", lambda *a, **k: json.dumps(reply))
            (e,) = glossary_extract.extract_glossary_from_novel("x", Engine(), source_language=language)
            return e["reason"]
        # a Chinese-only marker list would reset every ja/ko claim
        assert run("ja", "花子は微笑んだ。彼女は笑った。", "花子", "彼女は笑った") == "she/her"
        assert run("ko", "하나는 웃었다. 그녀는 갔다.", "하나", "그녀는 갔다") == "she/her"
        assert run("zh", "林燕然笑了。眯着的小眼睛。", "林燕然", "眯着的小眼睛") == "unclear"

    def test_a_quote_retyped_with_a_variant_character_or_ascii_punctuation_still_counts(self):
        from glossary import glossary_extract
        window = "陳詩這才回神，揚起笑臉。馮怡說：“随她去吧，只要她開心就好。”"
        assert glossary_extract._quote_is_in("陳詩這才回神,揚起笑臉", window)
        assert glossary_extract._quote_is_in("隨她去吧，只要她開心就好", window)
        assert not glossary_extract._quote_is_in("陳詩用歡快的語調喊了她的名字然後去睡覺", window)
        assert not glossary_extract._quote_is_in("", window)

    def test_an_ambiguity_alternative_joins_the_renderings(self):
        from glossary import glossary_extract
        merged = {}
        glossary_extract._merge_novel_entries(merged, self._clean([
            {"term": "阿姨", "suggested_translation": "Auntie", "alt": "nanny"}]))
        assert merged["阿姨"]["renderings"] == ["Auntie", "nanny"]

    def test_glossary_renderings_reach_the_extraction_prompt(self, monkeypatch):
        from glossary import glossary_extract
        prompts = []
        monkeypatch.setattr(glossary_extract, "call_llm_json",
                            lambda engine, prompt, **kw: prompts.append(prompt) or "[]")

        class Engine:
            supports_reference = True

        glossary_extract.extract_glossary_from_novel(
            "林" * 100, Engine(), known_terms=[{"term_original": "姑姑", "term_translation": "Auntie"}])
        assert "姑姑 = Auntie" in prompts[0]
