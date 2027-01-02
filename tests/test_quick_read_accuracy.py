"""Quick read's accuracy aids: the previous page's lines beside a page, and the second look at low-confidence text."""

import io
import threading

import pytest

from image_ocr import ocr
from comic import page_turns
from scanlate import scanlate_translate
from services import page_reread_service as reread


def _png(width=200, height=120) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(out, "PNG")
    return out.getvalue()


def _bubble(text, conf=None, **over):
    return {"x": 10, "y": 10, "w": 80, "h": 40, "source_text": text, "ocr_confidence": conf,
            "kind": "bubble", "skip": False, **over}


class TestPreviousLines:
    def test_the_first_page_has_none_and_the_next_sees_source_then_english(self):
        order = page_turns.PageOrder(2, ordered_translation=False)
        first, second = order.turn(0), order.turn(1)
        bubbles = [_bubble("彼は誰？"), _bubble("ドン", kind="sfx"), _bubble("", conf=None),
                   _bubble("隠し", skip=True)]
        first.keep(bubbles)
        assert first.previous_lines() == []
        assert second.previous_lines() == [{"source": "彼は誰？", "english": ""}]
        bubbles[0]["translated_text"] = "Who is he?"
        assert second.previous_lines() == [{"source": "彼は誰？", "english": "Who is he?"}]

    def test_a_page_that_failed_to_read_does_not_hold_the_next_one_up(self, monkeypatch):
        monkeypatch.setattr(page_turns, "PREVIOUS_LINES_WAIT_SECONDS", 5.0)
        order = page_turns.PageOrder(2, ordered_translation=False)
        done = []
        thread = threading.Thread(target=lambda: done.append(order.turn(1).previous_lines()))
        thread.start()
        order.finish(0)
        thread.join(2)
        assert done == [[]]

    def test_only_a_page_worth_of_lines_is_kept(self):
        order = page_turns.PageOrder(2, ordered_translation=False)
        order.turn(0).keep([_bubble(f"行{i}") for i in range(40)])
        assert len(order.turn(1).previous_lines()) == page_turns.PREVIOUS_LINES_MAX

    def test_an_unordered_turn_has_no_lines(self):
        page_turns.UNORDERED.keep([_bubble("x")])
        assert page_turns.UNORDERED.previous_lines() == []


class TestPreviousPagePrompt:
    def test_block_marks_untranslated_lines_and_forbids_answering_them(self):
        block = scanlate_translate.previous_page_block(
            [{"source": "彼は？", "english": "Who?"}, {"source": "あの人", "english": ""}])
        assert "1. 彼は？ => Who?" in block
        assert block.endswith("2. あの人")
        assert "Do not translate these lines" in block
        assert scanlate_translate.previous_page_block([]) == ""

    def test_the_block_reaches_the_translation_request(self, monkeypatch):
        seen = {}

        def fake(texts, engine, meta, **kwargs):
            seen.update(kwargs)
            return {"0": "Hello"}, "ctx"

        monkeypatch.setattr(scanlate_translate, "translate_regions_by_id", fake)
        bubbles = [_bubble("こんにちは")]
        scanlate_translate.translate_page_bubbles(
            bubbles, object(), {}, character_notes="CAST",
            previous_lines=[{"source": "前", "english": ""}])
        assert seen["character_notes"].startswith("CAST\n\nThe previous page")
        assert bubbles[0]["translated_text"] == "Hello"


class TestConfidenceFromOcr:
    def test_the_mean_line_score_is_kept_once_per_read(self, monkeypatch):
        class Result:
            txts = ("あ", "い")
            scores = (0.9, 0.5)
            boxes = None

        monkeypatch.setattr(ocr, "_run_rapidocr", lambda key, source: Result())
        ocr.take_read_confidence()
        assert ocr.extract_text_rapidocr("/fake.png", "ja") == "あ\nい"
        assert ocr.take_read_confidence() == pytest.approx(0.7)
        assert ocr.take_read_confidence() is None


class TestHardRegions:
    def test_only_low_scores_are_picked_worst_first_and_capped(self):
        bubbles = [_bubble("a", 0.95), _bubble("b", 0.7), _bubble("c", 0.4), _bubble("d", None),
                   _bubble("e", 0.5, skip=True), _bubble("f", 0.5, kind="sfx"),
                   _bubble("g", 0.85, kind="caption"), _bubble("h", 0.85)]
        assert [b["source_text"] for b in reread.hard_regions(bubbles)] == ["c", "b", "g"]
        many = [_bubble(str(i), 0.1 + i / 100) for i in range(10)]
        assert len(reread.hard_regions(many)) == reread.MAX_REGIONS_PER_PAGE

    @pytest.mark.parametrize("answer,expected", [
        ("魔王が来た", "魔王が来た"), ("「魔王が来た」", "魔王が来た"), ("UNREADABLE", ""),
        ("I cannot read this.", ""), ("", ""), ("魔王" * 40, "")])
    def test_a_reading_is_used_only_when_it_is_the_lettering(self, answer, expected):
        assert reread.clean_reading(answer, "魔王", "ja") == expected


class TestReread:
    def _readers(self, monkeypatch, answers):
        calls = []

        def ask(engine, prompt, image, mime, max_tokens=0, on_done=None, references=()):
            calls.append({"prompt": prompt, "mime": mime, "size": len(image)})
            answer = answers[len(calls) - 1] if isinstance(answers, list) else answers
            if isinstance(answer, Exception):
                raise answer
            return answer, {"input_tokens": 10, "output_tokens": 2}

        monkeypatch.setattr(reread.vision, "ask_about_image", ask)
        spent = []
        return calls, spent, [{"engine": object(), "usage_cb": lambda i, o: spent.append((i, o))}]

    def test_a_low_confidence_line_gets_the_picture_models_reading(self, monkeypatch):
        calls, spent, readers = self._readers(monkeypatch, "魔王が来た")
        bubbles = [_bubble("魔玉が来た", 0.5), _bubble("正しい", 0.97)]
        assert reread.reread(bubbles, _png(), "ja", readers) == 1
        assert bubbles[0]["source_text"] == "魔王が来た" and bubbles[1]["source_text"] == "正しい"
        assert len(calls) == 1 and calls[0]["mime"] == "image/jpeg" and "魔玉が来た" in calls[0]["prompt"]
        assert spent == [(10, 2)]

    def test_a_failed_or_unusable_answer_keeps_the_ocr_text(self, monkeypatch):
        _, _, readers = self._readers(monkeypatch, [RuntimeError("down"), "sorry, no"])
        bubbles = [_bubble("魔玉", 0.5), _bubble("勇書", 0.4)]
        assert reread.reread(bubbles, _png(), "ja", readers) == 0
        assert [b["source_text"] for b in bubbles] == ["魔玉", "勇書"]

    def test_nothing_is_asked_without_a_reader_or_a_hard_line(self, monkeypatch):
        calls, _, readers = self._readers(monkeypatch, "x")
        assert reread.reread([_bubble("魔玉", 0.5)], _png(), "ja", []) == 0
        assert reread.reread([_bubble("魔王", 0.99)], _png(), "ja", readers) == 0
        assert calls == []


def test_quick_read_rereads_before_matching_the_glossary(isolated_db, monkeypatch):
    from services import extension_service, page_server
    monkeypatch.setattr(extension_service, "page_extras",
                        lambda *a: {"page_image": {"readers": [{"engine": object()}]}})
    monkeypatch.setattr(reread.vision, "ask_about_image",
                        lambda *a, **k: ("勇者が来た", {"input_tokens": 1, "output_tokens": 1}))
    bubbles = [_bubble("勇有が来た", 0.4)]
    extras = page_server._page_extras(None, {}, None, _png(), bubbles, "ja", None, reread=True)
    assert bubbles[0]["source_text"] == "勇者が来た"
    assert "勇者 → default: Hero" in extras["character_notes"]
    # A saved page keeps the read it stored, so it is not corrected.
    other = [_bubble("勇有が来た", 0.4)]
    page_server._page_extras(None, {}, None, _png(), other, "ja", None)
    assert other[0]["source_text"] == "勇有が来た"


def test_a_stamp_the_reread_made_readable_is_skipped_not_translated(isolated_db, monkeypatch):
    from services import extension_service, page_server
    monkeypatch.setattr(extension_service, "page_extras",
                        lambda *a: {"page_image": {"readers": [{"engine": object()}]}})
    monkeypatch.setattr(reread.vision, "ask_about_image", lambda *a, **k: (
        "가장 빠른 웹툰제공사이트\n웹툰왕국\nHTTPS://EXAMPLE.COM",
        {"input_tokens": 1, "output_tokens": 1}))
    stamp = _bubble("가장 빠른 입제공사이트\n업툰왕국\nHTTPS:/EXAMPLE.C0", 0.4, kind="sign")
    line = _bubble("코코야. 내 아기.", 0.4)
    page_server._page_extras(None, {}, None, _png(), [stamp, line], "ko", None, reread=True)
    assert stamp["skip"] is True and stamp["kind_rule"] == "site_mark"
    assert not line.get("skip")


def test_a_page_translates_with_the_lines_of_the_page_before_it(isolated_db, monkeypatch):
    from services import page_server
    sent = {}

    def translate(bubbles, engine, meta, **kwargs):
        sent.update(kwargs)
        for b in bubbles:
            b["translated_text"] = "English"
        return "ctx"

    monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
    monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
    order = page_turns.PageOrder(2, ordered_translation=False)
    order.turn(0).keep([_bubble("彼は誰？")])
    page_server._translate_read_page([_bubble("あの人だ")], {}, None, None, "", [], False, b"",
                                     False, "ja", order.turn(1))
    assert sent["previous_lines"] == [{"source": "彼は誰？", "english": ""}]


def test_a_caption_carries_its_weakest_line_score():
    from scanlate import scanlate_art_text as art
    grouped = art.group_lines([
        {"x": 10, "y": 10, "w": 300, "h": 40, "text": "AA", "conf": 0.9},
        {"x": 12, "y": 60, "w": 296, "h": 42, "text": "BB", "conf": 0.65}])
    assert grouped[0]["ocr_confidence"] == 0.65


class TestMisreadsSeenOnRealPages:
    def test_a_misread_banner_a_stylised_caption_and_a_lost_chapter_tag_are_all_picked(self):
        banner = _bubble("シクシーンバッズ部の人は", 0.55, x=0, y=0, w=800, h=60, kind="caption")
        caption = _bubble("大獣の直放言室", 0.7, w=300, h=60, kind="caption")
        tag = _bubble("的\n7", 0.97, w=300, h=40)
        fine = _bubble("追放する", 0.99, w=120, h=40)
        assert {b["source_text"] for b in reread.hard_regions([banner, caption, tag, fine])} == {
            banner["source_text"], caption["source_text"], tag["source_text"]}

    def test_a_short_word_in_a_small_balloon_is_left_alone(self):
        assert reread.hard_regions([_bubble("はい", 0.97, w=60, h=40)]) == []
        assert reread.hard_regions([_bubble("はい", None, w=60, h=40)]) == []

    def test_a_short_read_is_picked_even_when_the_backend_gives_no_score(self):
        assert len(reread.hard_regions([_bubble("的", None, w=300, h=40)])) == 1


class TestStylisedLettering:
    def test_lettering_on_the_art_is_read_again_whatever_its_score(self):
        title = _bubble("突然の追放宣告", 0.988, kind="caption", w=300, h=60)
        assert reread.hard_regions([title]) == [title]

    def test_a_sign_with_no_score_is_read_again_but_a_balloon_with_none_is_not(self):
        banner = _bubble("シクシーンバッズ部の人は", None, kind="sign", w=800, h=60)
        balloon = _bubble("こんにちは", None, w=200, h=60)
        assert reread.hard_regions([banner, balloon]) == [banner]

    def test_a_scored_sign_is_left_to_its_score(self):
        assert reread.hard_regions([_bubble("看板", 0.97, kind="sign", w=200, h=60)]) == []

    def test_the_least_certain_go_first_when_the_page_has_more_than_the_cap(self):
        sure = [_bubble(f"題{i}", 0.99, kind="caption", w=300, h=60) for i in range(4)]
        shaky = _bubble("怪しい", 0.3, w=300, h=60)
        picked = reread.hard_regions(sure + [shaky])
        assert picked[0] is shaky and len(picked) == reread.MAX_REGIONS_PER_PAGE


def test_an_unscored_banner_shaped_box_is_read_again_even_as_a_balloon():
    banner = _bubble("シクシーンバッズ部の人は", None, w=800, h=60)
    assert reread.hard_regions([banner]) == [banner]
    assert reread.hard_regions([_bubble("シクシーンバッズ部の人は", 0.97, w=800, h=60)]) == []


def test_a_tall_unscored_column_is_not_taken_for_a_banner():
    assert reread.hard_regions([_bubble("縦書きの文字です", None, w=40, h=400)]) == []


class TestTitleMemory:
    """Names, pronouns and language Quick read learns from a title's pages, kept across its
    chapters (no saved series, so no glossary or cast list to take them from)."""

    @staticmethod
    def _reply(monkeypatch, replies, prompts):
        import json
        from engine_backends import llm_tasks

        def call(engine, prompt, **kw):
            prompts.append(prompt)
            return json.dumps(replies[len(prompts) - 1])
        monkeypatch.setattr(llm_tasks, "call_llm_json", call)

    def test_a_pronoun_a_page_showed_is_sent_with_the_next_page(self, monkeypatch):
        prompts = []
        self._reply(monkeypatch, [
            {"translations": {"0": "Mira, wait!"}, "context_summary": "x",
             "names": {"ミラ": "Mira"}, "cast": {"Mira": "she", "the girl": "she", "Kenji": "he"}},
            {"translations": {"0": "Got it."}, "context_summary": "y", "cast": {}},
        ], prompts)
        names, cast = {}, {}
        scanlate_translate.translate_page_bubbles([_bubble("ミラ、待って！")], _Engine(),
                                                  {"source_language": "ja"}, chapter_names=names,
                                                  cast=cast)
        # Only a name this page's English or the title's names use becomes a character.
        assert cast == {"Mira": {"she": 1}}
        assert '"cast"' in prompts[0] and "pronouns, from earlier pages" not in prompts[0]
        scanlate_translate.translate_page_bubbles([_bubble("分かった")], _Engine(),
                                                  {"source_language": "ja"}, chapter_names=names,
                                                  cast=cast)
        assert "Mira: she" in prompts[1]

    def test_pages_side_by_side_ask_for_no_summary_but_still_for_names(self, monkeypatch):
        prompts = []
        self._reply(monkeypatch, [{"translations": {"0": "Mira!"}, "names": {"ミラ": "Mira"}},
                                  {"translations": {"0": "Mira!"}, "context_summary": "x"},
                                  {"translations": {"0": "Mira!"}}], prompts)
        page_turns.translate_in_chain(None, "side", [_bubble("ミラ！")], _Engine(),
                                      {"source_language": "ja"}, None, None, wait_for_turn=False)
        assert "context_summary" not in prompts[0] and '"names"' in prompts[0]
        assert page_turns.title_memory(None, "side")["names"] == {"ミラ": "Mira"}
        # A saved title's pages translate in turn and still carry the summary to the next page.
        page_turns.translate_in_chain(None, "saved", [_bubble("ミラ！")], _Engine(),
                                      {"source_language": "ja"}, None, None)
        assert "context_summary" in prompts[1]
        assert page_turns._contexts[page_turns._chain_key(None, "saved")] == "x"
        # A capture with no title has no chain to carry a summary to.
        page_turns.translate_in_chain(None, "", [_bubble("ミラ！")], _Engine(),
                                      {"source_language": "ja"}, None, None)
        assert "context_summary" not in prompts[2]

    def test_a_page_is_sent_only_its_own_glossary_terms(self, monkeypatch):
        prompts = []
        self._reply(monkeypatch, [{"translations": {"0": "Mira!"}}], prompts)
        glossary = [{"term_original": "ミラ", "term_translation": "Mira"},
                    {"term_original": "ケンジ", "term_translation": "Kenji"}]
        page_turns.translate_in_chain(None, "trimmed", [_bubble("ミラ！")], _Engine(),
                                      {"source_language": "ja"}, glossary, None)
        assert "ミラ → Mira" in prompts[0] and "Kenji" not in prompts[0]
        # The caller's list is the whole title's, and later pages still need it.
        assert len(glossary) == 2

    def test_a_side_by_side_page_asks_its_leak_recheck_for_no_summary_either(self, monkeypatch):
        prompts = []
        self._reply(monkeypatch, [{"translations": {"0": "ミラ!"}},
                                  {"translations": {"0": "Mira!"}}], prompts)
        bubbles = [_bubble("ミラ！")]
        page_turns.translate_in_chain(None, "side", bubbles, _Engine(),
                                      {"source_language": "ja"}, None, None, wait_for_turn=False)
        assert len(prompts) == 2 and "context_summary" not in prompts[1]
        assert bubbles[0]["translated_text"] == "Mira!"

    def test_a_tied_pronoun_is_not_sent(self):
        assert scanlate_translate.settled_pronouns({"Ren": {"she": 1, "he": 1},
                                                    "Mira": {"she": 2, "he": 1}}) == {"Mira": "she"}
        assert scanlate_translate.cast_block({"Ren": {"she": 1, "he": 1}}) == ""

    def test_pages_in_flight_together_add_only_their_own_votes(self, monkeypatch):
        def translate(bubbles, engine, meta, cast=None, **kw):
            cast.setdefault("Mira", {})["she"] = cast.get("Mira", {}).get("she", 0) + 1
            return "ctx"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
        page_turns.seed_title_memory(None, "t", {"cast": {"Mira": {"she": 2}}})
        for _ in range(2):
            page_turns.translate_in_chain(None, "t", [], object(), None, None, None,
                                          wait_for_turn=False)
        assert page_turns.title_memory(None, "t")["cast"] == {"Mira": {"she": 4}}

    @pytest.mark.parametrize("url, title", [
        ("https://rawkuma.net/manga/psycho-eyes/chapter-1/", "rawkuma:psycho-eyes"),
        ("https://site.invalid/comic/abc-chapter-12", "site.invalid/comic/abc"),
        ("https://site.invalid/comic/abc/ch-3/", "site.invalid/comic/abc"),
        ("https://site.invalid/m/123/第3话", "site.invalid/m/123"),
        # Nothing that reads as a chapter: the link stays its own title.
        ("https://site.invalid/comic/12345/678.html", "https://site.invalid/comic/12345/678.html"),
        ("https://site.invalid/12", "https://site.invalid/12"),
    ])
    def test_a_chapter_link_names_its_title(self, url, title):
        from services import quick_read_cache
        assert quick_read_cache.title_key(url) == title

    def test_a_page_with_no_language_takes_its_sources_then_what_the_title_showed(self, isolated_db):
        from services import page_server
        assert page_server._page_source_language(
            None, "", "https://rawkuma.net/manga/psycho-eyes/chapter-1/") == "ja"
        url = "https://site.invalid/comic/abc/chapter-1"
        assert page_server._page_source_language(None, "", url) == "zh"
        # Kana read by the Chinese reader: the title is Japanese, and its next chapter knows it.
        assert page_server._learn_page_language([_bubble("あの人は誰ですか")], "zh", url) == "ja"
        assert page_server._page_source_language(None, "", url.replace("-1", "-2")) == "ja"
        assert page_server._page_source_language(None, "ko", url) == "ko"
        assert page_server._page_source_language({"source_language": "zh"}, "", url) == "zh"

    def test_the_next_chapter_starts_from_what_the_last_one_learned(self, isolated_db, monkeypatch):
        from services import page_server
        seen = []

        def translate(bubbles, engine, meta, chapter_names=None, cast=None, **kw):
            seen.append((meta, dict(chapter_names), {k: dict(v) for k, v in cast.items()}))
            chapter_names.setdefault("ミラ", "Mira")
            cast.setdefault("Mira", {"she": 1})
            for b in bubbles:
                b["translated_text"] = "English"
            return "ctx"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        base = "https://site.invalid/comic/abc/chapter-"
        page_server._translate_read_page([_bubble("ミラ")], {}, None, None, base + "1", [], False,
                                         b"", False, "ja")
        # A restart forgets what is in memory; the title's memory on disk is still there.
        with page_turns._context_lock:
            page_turns._chapter_names.clear()
            page_turns._cast.clear()
        page_server._translate_read_page([_bubble("ミラ")], {}, None, None, base + "2", [], False,
                                         b"", False, "ja")
        assert seen[0] == ({"source_language": "ja"}, {}, {})
        assert seen[1] == ({"source_language": "ja"}, {"ミラ": "Mira"}, {"Mira": {"she": 1}})


class _Engine:
    name = "claude"
    supports_reference = True
    client = object()


@pytest.mark.parametrize("sent, used", [("ja", "ja"), ("KO", "ko"), ("en", ""), ("<x>", ""), (None, "")])
def test_the_language_a_sender_read_off_the_page_reaches_the_reader(isolated_db, monkeypatch, sent, used):
    import base64
    from services import extension_bridge_service as bridge
    from services import page_server
    seen = []

    def fake_translate(data, content_type, **kw):
        seen.append(kw["source_language"])
        return {"regions": [], "notes": []}
    monkeypatch.setattr(page_server, "translate_image", fake_translate)
    from PIL import Image
    out = io.BytesIO()
    picture = Image.new("RGB", (600, 900), (240, 240, 240))
    picture.paste((10, 10, 10), (150, 225, 450, 450))   # a blank page is refused before reading
    picture.save(out, "PNG")
    image = {"key": "a", "data": base64.b64encode(out.getvalue()).decode(), "content_type": "image/png"}
    bridge.run_images({"store": False, "filter_pages": False, "source_language": sent}, [image])
    assert seen == [used]


class _LLM:
    supports_reference = True


class TestEnglishOnlyAnswers:
    def _llm(self, monkeypatch, answers):
        """Each call to the engine answers with the next dict of {id: text}."""
        import json
        from engine_backends import llm_tasks
        prompts = []

        def fake(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None):
            prompts.append(prompt)
            return json.dumps({"translations": answers.pop(0), "context_summary": "s"})
        monkeypatch.setattr(llm_tasks, "call_llm_json", fake)
        return prompts

    def test_prompt_demands_english_only(self, monkeypatch):
        prompts = self._llm(monkeypatch, [{"0": "Hi"}])
        scanlate_translate.translate_regions_by_id({"0": "やあ"}, _LLM(), {"source_language": "ja"})
        assert "English only" in prompts[0]

    def test_a_leaked_term_is_asked_for_again_and_the_clean_answer_kept(self, monkeypatch):
        prompts = self._llm(monkeypatch, [{"0": "An accomplice of the Notice Criminal"}])
        keyed = {"0": "予告犯の共犯者"}
        result, leaking = scanlate_translate.recheck_source_script(
            keyed, {"0": "An accomplice of the 予告犯 (Yokokuhan)"}, _LLM(), {"source_language": "ja"})
        assert result == {"0": "An accomplice of the Notice Criminal"}
        assert leaking == []
        assert "予告犯 (Yokokuhan)" in prompts[0]

    def test_a_retry_that_still_leaks_is_flagged_and_never_worse(self, monkeypatch):
        self._llm(monkeypatch, [{"0": "The 予告犯 and 共犯 came"}])
        result, leaking = scanlate_translate.recheck_source_script(
            {"0": "x"}, {"0": "The 予告犯 came"}, _LLM(), {})
        assert result == {"0": "The 予告犯 came"}
        assert leaking == ["0"]

    def test_clean_answers_cost_no_extra_call(self, monkeypatch):
        prompts = self._llm(monkeypatch, [])
        result, leaking = scanlate_translate.recheck_source_script(
            {"0": "x"}, {"0": "“Fine.” Murata Yusuke"}, _LLM(), {})
        assert (result, leaking, prompts) == ({"0": "“Fine.” Murata Yusuke"}, [], [])

    def test_quick_read_bubbles_get_the_clean_retry(self, monkeypatch):
        self._llm(monkeypatch, [{"0": "Who is the 予告犯?"}, {"0": "Who is the Notice Criminal?"}])
        bubbles = [_bubble("予告犯は誰？")]
        scanlate_translate.translate_page_bubbles(bubbles, _LLM(), {"source_language": "ja"})
        assert bubbles[0]["translated_text"] == "Who is the Notice Criminal?"


class TestMarksOnlyRegions:
    @pytest.mark.parametrize("source, english", [
        ("……", "..."), ("？！", "?!"), ("!?", "!?"), ("・・・", "..."), ("〜", "~"), ("♡", "♡"),
        ("——", "..."), ("あ…", None), ("100", None), ("ㅋㅋ", None), ("ーー", None),
        ("\u200b", None), ("\u200b……\u200b", "...")])
    def test_only_punctuation_and_symbols_are_answered_on_the_pc(self, source, english):
        assert scanlate_translate.marks_only_english(source) == english

    def test_marks_are_answered_without_the_model_and_the_rest_still_go(self, monkeypatch):
        prompts = TestEnglishOnlyAnswers()._llm(monkeypatch, [{"0": "Wait!"}])
        bubbles = [_bubble("……"), _bubble("待って！"), _bubble("？！")]
        scanlate_translate.translate_page_bubbles(bubbles, _LLM(), {"source_language": "ja"})
        assert [b["translated_text"] for b in bubbles] == ["...", "Wait!", "?!"]
        assert len(prompts) == 1 and "……" not in prompts[0] and "待って" in prompts[0]

    def test_a_page_of_only_marks_makes_no_call(self, monkeypatch):
        prompts = TestEnglishOnlyAnswers()._llm(monkeypatch, [])
        bubbles = [_bubble("……"), _bubble("！")]
        assert scanlate_translate.translate_page_bubbles(
            bubbles, _LLM(), {"source_language": "ja"}, previous_context="ctx") == "ctx"
        assert prompts == [] and [b["translated_text"] for b in bubbles] == ["...", "!"]


def test_clean_title_memory_keeps_only_the_shapes_the_prompt_reads():
    names, cast = scanlate_translate.clean_title_memory({
        "names": {"ミラ": "Mira", "bad": 5, 7: "x"},
        "cast": {"Mira": {"she": 2, "he": "1", "it": 4}, "Kenji": "he"}})
    assert names == {"ミラ": "Mira"}
    assert cast == {"Mira": {"she": 2}}
    for broken in (None, [], "text", {"names": [1], "cast": 3}):
        assert scanlate_translate.clean_title_memory(broken) == ({}, {})


def test_keep_learned_keeps_names_the_page_has_and_votes_for_names_it_uses():
    names, cast = {}, {}
    found = {"ミラ": "Mira", "ケンジ": "Kenji", scanlate_translate.CAST_KEY: {"Mira": "she", "the girl": "she"}}
    scanlate_translate.keep_learned(found, names, cast, ["ミラ が いる"], ["Mira is here."])
    assert names == {"ミラ": "Mira"}            # ケンジ is not on the page
    assert cast == {"Mira": {"she": 1}}         # "the girl" is a description, not a name
    assert scanlate_translate.CAST_KEY not in found
