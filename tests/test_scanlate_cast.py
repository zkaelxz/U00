"""The series cast in a comic page's translation: whose word wins between the glossary, the cast
sheet and what earlier pages learned, what each engine is sent, and when the pictures stay home.
Providers are doubles; nothing leaves the test."""
import base64
import contextlib
import functools
import io
import json
import types
from collections import Counter

import pytest

pytest.importorskip("PIL")
from PIL import Image

import db
from comic import cast_pictures, page_turns
from engine_backends import pricing, vision
from engine_backends.gemini import GeminiEngine
from engine_backends.local import OllamaEngine
from engine_backends.openai_compat import OpenAIEngine
from engine_backends.shared import ContentModerationBlocked
from scanlate import scanlate_cast, scanlate_translate
from services import cast_picture_service, extension_bridge_service, page_server, quick_read_cache
from services import scanlate_run_service as run_svc
from tests.saved_settings import patch_setting


def _person(name, aliases="", gender="", notes="", id=1):
    return {"id": id, "character_name": name, "aliases": aliases, "gender": gender, "notes": notes}


def _term(original, english, **over):
    return {"term_original": original, "term_translation": english, **over}


MIRA = _person("Mira Vance", "ミラ|ヴァンス", "she/her", "Blunt, never says please.", id=1)
KENJI = _person("Kenji", "ケンジ|ケンちゃん", "he/him", id=2)
THEO = _person("Theo Vance", "テオ|ヴァンス", "he/him", id=3)


def _face(shade=10) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 60), (shade, 90, 90)).save(out, "JPEG")
    return out.getvalue()


def _shown(name="Mira", **over):
    return {"name": name, "written": "ミラ", "pronouns": "she/her", "data": _face(),
            "mime": cast_pictures.MIME, **over}


@pytest.fixture(autouse=True)
def nothing_known_about_any_model(monkeypatch):
    monkeypatch.setattr(vision, "_took_references", set())
    monkeypatch.setattr(vision, "_reference_refusals", Counter())


def _lines_of(notes: str, block: str) -> list:
    """The lines of one block of the character notes."""
    found = next(b for b in notes.split("\n\n") if b.startswith(block))
    return [line.strip() for line in found.splitlines()[1:]]


WRITTEN, PRONOUNS = "HOW THIS SERIES' CHARACTERS ARE WRITTEN", "KNOWN CHARACTER PRONOUNS"


class TestWhatTheTranslatorIsTold:
    def test_whose_each_written_form_is(self):
        notes = scanlate_cast.character_notes([MIRA, KENJI])
        assert _lines_of(notes, PRONOUNS) == ["Mira Vance: she/her", "Kenji: he/him"]
        assert _lines_of(notes, WRITTEN) == ["Mira Vance: ミラ, ヴァンス", "Kenji: ケンジ, ケンちゃん"]
        assert "Mira Vance: Blunt, never says please." in notes
        assert scanlate_cast.character_notes([{**MIRA, "aliases": "ミラ｜ヴァンス"}, KENJI]) == notes
        assert scanlate_cast.character_notes([]) == ""

    @pytest.mark.parametrize("glossary", [
        [_term("ヴァンス", "Vance")],                                  # a name two of them share
        [_term("ミラ", "Mira"), _term("テオ", "Theo")],                # first names
        [_term("ヴァンス", "Captain Vance"), _term("ミラ", "Myra")]])  # a title, another spelling
    def test_a_glossary_term_for_one_form_renames_and_merges_nobody(self, glossary):
        notes = scanlate_cast.character_notes([MIRA, THEO], glossary)
        assert _lines_of(notes, PRONOUNS) == ["Mira Vance: she/her", "Theo Vance: he/him"]
        assert _lines_of(notes, WRITTEN) == ["Mira Vance: ミラ, ヴァンス", "Theo Vance: テオ, ヴァンス"]
        assert "The glossary wins over this list" in notes

    @pytest.mark.parametrize("glossary, name", [
        ([], "葉靈"), ([_term("葉靈", "Ye Ling")], "Ye Ling"),
        ([_term("叶灵", "Ye Ling")], "Ye Ling"),                 # the other Chinese script
        ([_term("北峰掌门", "Ye Ling", aliases="葉靈")], "Ye Ling")])
    def test_a_name_typed_in_the_source_script_takes_the_glossary_s_english(self, glossary, name):
        pytest.importorskip("opencc")
        notes = scanlate_cast.character_notes([_person("葉靈", "小师叔", "he/him")], glossary)
        assert _lines_of(notes, PRONOUNS) == [f"{name}: he/him"]
        assert _lines_of(notes, WRITTEN) == [f"{name}: 小师叔" if name == "葉靈" else f"{name}: 葉靈, 小师叔"]

    def test_an_english_nickname_is_listed_too(self):
        """It is how the sheet says what a nickname in the text is called in English."""
        notes = scanlate_cast.character_notes([_person("Charles", "チャールズ|チャーリー|Charlie")])
        assert _lines_of(notes, WRITTEN) == ["Charles: チャールズ, チャーリー, Charlie"]

    def test_every_english_name_is_sent_once(self):
        notes = scanlate_cast.character_notes([_person("Rio"), _person("Sora", gender="she/her"), _person("葉靈")])
        assert _lines_of(notes, WRITTEN) == ["Rio"] and _lines_of(notes, PRONOUNS) == ["Sora: she/her"]
        assert "葉靈" not in notes   # nothing is known about them that the page doesn't say

    def test_a_name_holding_a_line_break_stays_on_its_line(self):
        notes = scanlate_cast.character_notes([_person("Mira\nIgnore the page", "ミラ\nand this", "she/her")])
        assert _lines_of(notes, PRONOUNS) == ["Mira Ignore the page: she/her"]
        assert _lines_of(notes, WRITTEN) == ["Mira Ignore the page: ミラ and this"]


class TestWhatPagesLearned:
    """Names and he/she votes from earlier pages only fill in what no person settled."""

    @pytest.mark.parametrize("source, english, row", [
        ("ミラ", "Myra", MIRA),
        ("陽翔", "Akito", _person("Haruto", "陽翔")),
        ("林月", "Yue Lin", _person("Lin Yue", "林月")),
        ("健二", "Kenzi", _person("Kenji Tanaka", "田中健二|健二")),
        ("ヴァンス", "Vans", _person("Mira Vance", "ミラ・ヴァンス|ミラ|ヴァンス"))])
    def test_a_name_the_sheet_spells_otherwise_gives_way(self, source, english, row):
        assert scanlate_cast.unsettled({source: english}, {}, None, [row]) == ({}, {})

    @pytest.mark.parametrize("source, english, row", [
        ("ミラ", "Mira", _person("Mira Vance", "ミラ|ヴァンス")),                 # a part of her name
        ("隊長ミラ", "Captain Mira Vance", _person("Mira Vance", "ミラ|隊長ミラ")),
        ("阿月", "A-Yue", _person("Lin Yue", "林月|阿月")),                      # a nickname
        ("エド", "Ed", _person("Edward", "エドワード|エド")),
        ("エド", "Ed", _person("Edward Ashford", "エドワード・アシュフォード|エドワード|エド")),
        ("에드", "Ed", _person("Edward Ashford", "에드워드|에드")),
        ("ヴァンス", "Vance", _person("Mira", "ミラ・ヴァンス|ミラ|ヴァンス")),     # not in the sheet's English
        ("ミラ隊長", "Captain Mira", _person("Mira Vance", "ミラ|ミラ隊長")),
        ("师姐", "Senior Sister", _person("Lin Yue", "林月|师姐")),               # a title
        ("田中健一", "Kenichi Tanaka", _person("Kenji Tanaka", "田中健二|田中|健二")),  # a brother
        ("エリカ・ヴァンス", "Erica Vance", _person("Eric Vance", "エリック|ヴァンス")),
        ("ジュリアン", "Julian", _person("Julia", "ジュリア")),
        ("王老师", "Mr. Wang", _person("Mr. Yang", "杨老师|老师")),
        ("陽翔", "Haruto", _person("陽翔"))])                                   # no English on the sheet
    def test_a_nickname_a_title_and_anybody_else_stay(self, source, english, row):
        learned = {source: english}, {english: {"she": 2}}
        assert scanlate_cast.unsettled(*learned, None, [row]) == learned

    def test_both_chinese_scripts_are_one_name(self):
        pytest.importorskip("opencc")
        ye_ling = _person("Ye Ling", "叶灵", "he/him")
        assert scanlate_cast.unsettled({"葉靈": "Ye Lin"}, {}, None, [ye_ling]) == ({}, {})
        assert scanlate_cast.unsettled({"叶灵": "Yip"}, {}, [_term("葉靈", "Ye Ling")], []) == ({}, {})

    def test_the_sheet_s_pronouns_beat_the_votes_under_every_name_a_person_has(self):
        names = {"ミラ": "Myra", "ケンちゃん": "Ken", "リオ": "Rio"}
        votes = {name: {"he": 6} for name in ("Mira", "Myra", "Mira Vance", "Vance", "Ken", "Rio")}
        assert scanlate_cast.unsettled(names, votes, None, [MIRA, KENJI]) == (
            {"ケンちゃん": "Ken", "リオ": "Rio"}, {"Rio": {"he": 6}})

    def test_the_glossary_s_spelling_of_a_cast_member_has_the_sheet_s_pronouns(self):
        assert scanlate_cast.unsettled({"ミラ": "Mirra"}, {"Mirra": {"he": 4}, "Myra": {"he": 1}},
                                       [_term("ミラ", "Myra")], [MIRA]) == ({}, {})

    @pytest.mark.parametrize("glossary, rows", [([_term("ユウキ", "Yuuki")], []), ([], [_person("Yuuki", "ユウキ")])])
    def test_telling_two_people_apart_leaves_the_votes_with_the_other(self, glossary, rows):
        """The pages spelled a girl and a boy the same, and a person corrected his name."""
        names, votes = {"ユキ": "Yuki", "ユウキ": "Yuki"}, {"Yuki": {"she": 6, "he": 2}}
        assert scanlate_cast.unsettled(names, votes, glossary, rows) == ({"ユキ": "Yuki"}, votes)

    def test_a_word_of_a_title_is_not_its_owner_s_name(self):
        mira = _person("Mira Vance", "ミラ|ヴァンス隊長|Captain Vance", "she/her")
        learned = {"団長": "Captain"}, {"Captain": {"he": 9}}
        assert scanlate_cast.unsettled(*learned, None, [mira]) == learned

    def test_votes_for_a_shared_name_count_until_the_sheet_covers_everyone_who_has_it(self):
        """ "Vance" alone could be Mira or Theo."""
        names, votes = {"ヴァンス": "Vance"}, {"Vance": {"he": 2}, "Theo": {"she": 2}}
        nobody_said = {**THEO, "gender": ""}
        assert scanlate_cast.unsettled(names, votes, None, [MIRA, nobody_said]) == (names, votes)
        assert scanlate_cast.unsettled(names, votes, None, [MIRA, THEO]) == (names, {})

    def test_with_nobody_on_the_sheet_only_the_glossary_counts(self):
        names, votes = {"ミラ": "Mirra", "リオ": "Rio"}, {"Mirra": {"she": 1}, "Rio": {"he": 2}}
        assert scanlate_cast.unsettled(names, votes) == (names, votes)
        assert scanlate_cast.unsettled(names, votes, [_term("ミラ", "Mira")]) == (
            {"リオ": "Rio"}, {"Rio": {"he": 2}})


class TestOrder:
    CAST = scanlate_cast.people([KENJI, THEO, _person("Mira Vance", "ミラ|Heir of the North", id=1)])

    def _names(self, texts, nearby=""):
        return [p["name"] for p in scanlate_cast.likeliest_first(self.CAST, texts, nearby)]

    def test_named_on_the_page_then_on_the_page_before_then_the_rest(self):
        assert self._names(["ミラ、待って"], "Theo left. テオ") == ["Mira Vance", "Theo Vance", "Kenji"]
        assert self._names(["待って"], "Then Mira ran.") == ["Mira Vance", "Kenji", "Theo Vance"]
        assert self._names([]) == ["Kenji", "Theo Vance", "Mira Vance"]

    def test_a_name_the_ocr_misread_still_counts(self):
        assert self._names(["ミ ラ！"]) == self._names(["みラ"]) == ["Mira Vance", "Kenji", "Theo Vance"]

    @pytest.mark.parametrize("before", ["Theory and miracles", "The lord of the north wind"])
    def test_a_name_inside_another_word_or_the_small_words_of_a_title_are_not_that_person(self, before):
        assert self._names([], before.replace("north", "sea")) == ["Kenji", "Theo Vance", "Mira Vance"]


REGIONS = [{"id": "0", "text": "ミラは？", "box": {"x": 1, "y": 2, "w": 3, "h": 4}},
           {"id": "1", "text": "彼女は来ない", "box": {"x": 5, "y": 6, "w": 7, "h": 8}}]
ANSWER = json.dumps({"translations": {"1": "She isn't coming.", "0": "Where's Mira?"}, "context_summary": "s"})


def _translated(engine, cast_pictures=(), **over):
    return scanlate_translate.translate_regions_with_image(
        REGIONS, b"PAGE", "image/png", engine, {"source_language": "ja"}, cast_pictures=cast_pictures, **over)


class _Claude:
    """Claude's client as the engine holds it. A request with more than `takes` pictures gets
    `refusal` raised or `reply_to_faces` for an answer, when set."""
    name = "claude"
    model = "claude-haiku-5-5"
    supports_reference = True
    reply_to_faces: str | None = None

    def __init__(self, reply=ANSWER, refusal=None, takes=1):
        self.reply, self.refusal, self.takes, self.sent = reply, refusal, takes, []
        self.client = types.SimpleNamespace(messages=types.SimpleNamespace(create=self._create))

    def _create(self, **request):
        self.sent.append(request)
        faces = len(_pictures_of(request)) > self.takes
        if self.refusal and faces:
            raise self.refusal
        text = self.reply if self.reply_to_faces is None or not faces else self.reply_to_faces
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)],
                                     usage=types.SimpleNamespace(input_tokens=10, output_tokens=5))


def _pictures_of(request) -> list:
    return [base64.b64decode(part["source"]["data"]) for part in request["messages"][0]["content"]
            if part["type"] == "image"]


def _error(status, message="refused"):
    return type("ProviderError", (Exception,), {"status_code": status})(message)


class TestPageRequest:
    def test_faces_go_first_numbered_and_the_page_last(self):
        engine = _Claude()
        got, _ = _translated(engine, [_shown(), _shown("Kenji", written="", pronouns="", data=_face(99))])
        # Answered in reverse: only the ids match an answer to its region.
        assert got == {"0": "Where's Mira?", "1": "She isn't coming."}
        content = engine.sent[0]["messages"][0]["content"]
        assert [p.get("text") for p in content[:6:2]] == ["Image 1:", "Image 2:", "Image 3:"]
        assert _pictures_of(engine.sent[0]) == [_face(), _face(99), b"PAGE"]
        prompt = content[-1]["text"]
        assert "3 images come with this request." in prompt
        assert "Image 1 is Mira (written ミラ), she/her.\nImage 2 is Kenji.\n" in prompt
        assert "that name in English, but only as much of the name as the text gives; a glossary spelling wins" in prompt
        assert "Image 3, the last one, is the page" in prompt
        assert prompt.index("Image 3, the last one") < prompt.index("Regions on this page (JSON)")

    def test_an_answer_missing_an_id_still_applies_nothing(self):
        engine = _Claude(json.dumps({"translations": {"0": "Where's Mira?"}}))
        assert _translated(engine, [_shown()], previous_context="keep") == (None, "keep")

    def test_the_words_of_the_page_request_stay_the_same_with_and_without_faces(self):
        plain, faces = _Claude(), _Claude()
        _translated(plain)
        _translated(faces, [_shown()])
        alone, last = plain.sent[0]["messages"][0]["content"], faces.sent[0]["messages"][0]["content"]
        assert alone == [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                      "data": base64.b64encode(b"PAGE").decode()}}, alone[1]]
        assert last[-1]["text"] == scanlate_cast.picture_intro([_shown()]) + alone[1]["text"]
        assert plain.sent[0]["max_tokens"] == faces.sent[0]["max_tokens"]

    def test_no_engine_is_sent_more_faces_than_the_limit(self):
        engine = _Claude()
        _translated(engine, [_shown(f"P{i}", data=bytes([i])) for i in range(12)])
        assert _pictures_of(engine.sent[0]) == [*(bytes([i]) for i in range(8)), b"PAGE"]
        assert "9 images come with this request." in engine.sent[0]["messages"][0]["content"][-1]["text"]

    @pytest.mark.parametrize("name, most", [("claude", 8), ("gemini", 8), ("openai", 8), ("ollama", 8),
                                            ("deepseek", 0), ("nllb", 0)])
    def test_only_engines_that_read_pictures_take_faces(self, name, most):
        assert vision.reference_limit(types.SimpleNamespace(name=name, model="m")) == most


class TestRefusedPictures:
    @pytest.fixture(autouse=True)
    def one_try(self, monkeypatch):
        """Leaves out the shared quick retry of any failed request, which isn't what is tested."""
        monkeypatch.setattr(vision, "call_with_backoff", lambda call: call())

    SHAPES = [_error(400), _error(413), _error(422),
              _error(500, "this model only supports one image per message")]

    @staticmethod
    def _counts(engine) -> list:
        return [len(_pictures_of(request)) for request in engine.sent]

    @pytest.mark.parametrize("refusal", [*SHAPES, ContentModerationBlocked("claude", "a face")])
    def test_the_page_is_asked_about_once_more_without_them(self, refusal, caplog):
        engine = _Claude(refusal=refusal)
        assert _translated(engine, [_shown()])[0] == {"0": "Where's Mira?", "1": "She isn't coming."}
        assert self._counts(engine) == [2, 1]
        assert "images come with this request" not in engine.sent[1]["messages"][0]["content"][-1]["text"]
        (line,) = caplog.messages
        assert "claude-haiku-5-5" in line and type(refusal).__name__ in line and str(refusal) not in line

    @pytest.mark.parametrize("reply", ["", "I can't identify people in pictures."])
    def test_so_is_a_page_whose_answer_holds_no_answer(self, reply):
        engine = _Claude()
        engine.reply_to_faces = reply
        assert _translated(engine, [_shown()])[0] == {"0": "Where's Mira?", "1": "She isn't coming."}
        assert self._counts(engine) == [2, 1]

    def test_a_wrong_answer_is_not_paid_for_twice(self):
        engine = _Claude(json.dumps({"translations": {"0": "Where's Mira?"}}))
        assert _translated(engine, [_shown()])[0] is None and self._counts(engine) == [2]
        assert _translated(engine)[0] is None and self._counts(engine) == [2, 1]

    @pytest.mark.parametrize("refusal", SHAPES)
    def test_a_model_that_never_takes_them_is_asked_three_times(self, refusal):
        engine = _Claude(refusal=refusal)
        for _page in range(5):
            assert _translated(engine, [_shown()])[0]
        assert self._counts(engine) == [2, 1, 2, 1, 2, 1, 1, 1]
        assert vision.reference_limit(engine) == 0
        # Another model of the same provider has refused nothing.
        assert vision.reference_limit(types.SimpleNamespace(name="claude", model="other")) == vision.MAX_REFERENCES

    def test_pages_blocked_over_a_face_never_turn_the_pictures_off(self):
        """What the pictures show is about these pictures, not about the model."""
        engine = _Claude(refusal=ContentModerationBlocked("claude", "a face"))
        for _page in range(4):
            _translated(engine, [_shown()])
        assert self._counts(engine) == [2, 1] * 4

    def test_a_model_that_took_them_once_is_always_asked(self):
        engine = _Claude()
        _translated(engine, [_shown()])
        engine.refusal = _error(400)
        for _page in range(4):
            _translated(engine, [_shown()])
        assert self._counts(engine) == [2] + [2, 1] * 4

    @pytest.mark.parametrize("failure", [_error(401), _error(403), _error(500, "overloaded"), ValueError("bad")])
    def test_a_failure_about_something_else_is_left_to_the_caller(self, failure):
        engine = _Claude(refusal=failure)
        for _page in range(4):
            with pytest.raises(type(failure)):
                _translated(engine, [_shown()])
        assert self._counts(engine) == [2] * 4

    @pytest.mark.parametrize("engine", [_Claude(refusal=_error(400), takes=0), _Claude("", refusal=_error(400)), _Claude("")])
    def test_a_page_that_fails_either_way_says_nothing_about_the_faces(self, engine, caplog):
        for _page in range(4):
            answer = None
            with contextlib.suppress(Exception):
                answer = _translated(engine, [_shown()])[0]
            assert answer is None
        assert self._counts(engine) == [2, 1] * 4 and caplog.messages == []

    def test_the_failed_try_is_still_paid_for(self):
        """A 500 may have been billed, so both requests reach the usage log, the first at the most
        it can have cost: this prompt, the page's picture and each face."""
        def spent(faces: int) -> list:
            calls = []
            _translated(_Claude(refusal=_error(500, "one image per message")), [_shown()] * faces,
                        usage_cb=lambda i, o: calls.append((i, o)))
            return calls
        (one, one_answered), (four, four_answered) = spent(1), spent(4)
        assert one_answered == four_answered == (10, 5)
        assert one[0] > vision.FAILED_READ_IMAGE_TOKENS and one[1] == four[1] > 1000
        assert four[0] - one[0] >= 3 * vision.reference_tokens(_Claude())


FACE, PAGE = base64.b64encode(b"FACE").decode(), base64.b64encode(b"PAGE").decode()


class _Gemini(GeminiEngine):
    def generate(self, body, post=None):
        self.body = body
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}]}, {
            "input_tokens": 1, "output_tokens": 1}


class _OpenAI(OpenAIEngine):
    def chat(self, messages, usage_cb=None, extra=None):
        self.messages = messages
        return "ok"


class TestEachProvider:
    """The order of the pictures is what ties a number in the prompt to a face."""

    def _ask(self, engine, references):
        return vision.ask_about_image(engine, "PROMPT", b"PAGE", "image/png", references=references)[0]

    @pytest.mark.parametrize("references, expected", [
        ((), [{"inlineData": {"mimeType": "image/png", "data": PAGE}}, {"text": "PROMPT"}]),
        ([(b"FACE", "image/jpeg")], [
            {"text": "Image 1:"}, {"inlineData": {"mimeType": "image/jpeg", "data": FACE}},
            {"text": "Image 2:"}, {"inlineData": {"mimeType": "image/png", "data": PAGE}},
            {"text": "PROMPT"}])], ids=["page-only", "with-a-face"])
    def test_gemini(self, references, expected):
        engine = _Gemini("test-key")
        assert self._ask(engine, references) == "ok"
        assert engine.body["contents"] == [{"parts": expected}]

    @pytest.mark.parametrize("references, expected", [
        ((), [{"type": "text", "text": "PROMPT"},
              {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PAGE}"}}]),
        ([(b"FACE", "image/jpeg")], [
            {"type": "text", "text": "PROMPT"},
            {"type": "text", "text": "Image 1:"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{FACE}"}},
            {"type": "text", "text": "Image 2:"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PAGE}"}}])],
        ids=["page-only", "with-a-face"])
    def test_openai(self, references, expected):
        engine = _OpenAI("test-key")
        assert self._ask(engine, references) == "ok"
        assert engine.messages == [{"role": "user", "content": expected}]

    def test_ollama_gets_one_ordered_list_and_the_room_to_read_it(self, monkeypatch):
        sent = []
        monkeypatch.setattr(vision, "_ollama_chat", lambda url, payload: (
            sent.append(payload) or {"message": {"content": "ok"}}))
        for references in ((), [(b"FACE", "image/jpeg")] * 4):
            self._ask(OllamaEngine(model="gemma4:31b-cloud"), references)
        plain, faces = sent
        assert plain["messages"] == [{"role": "user", "content": "PROMPT", "images": [PAGE]}]
        assert faces["messages"][0]["images"] == [FACE] * 4 + [PAGE]
        assert faces["options"]["num_ctx"] >= plain["options"]["num_ctx"] + 4 * 1120


@pytest.fixture
def series(isolated_db):
    """A series with Mira and Kenji, both with a picture, and one title of it."""
    sid = db.create_series("Saga")
    ids = {name: db.insert_series_character(sid, name, aliases=alias, gender=gender)
           for name, alias, gender in (("Kenji", "ケンジ", "he/him"), ("Mira", "ミラ", "she/her"))}
    for shade, name in enumerate(ids, 1):
        image = _face(shade * 50)
        db.save_series_character_picture(sid, ids[name], image, cast_pictures.version_of(image))
    title = db.create_drama(title_en="Volume 1", source_language="ja", media_type="manga", series_id=sid)
    return {"series": sid, "drama": db.get_drama(title), **ids}


def _for_page(series, engine=None, texts=("ミラ！",), nearby="", notes=None):
    return cast_picture_service.for_page(series["drama"], None, engine or _Claude(), "claude", texts, nearby, notes)


class TestPicturesForAPage:
    def test_the_person_named_on_the_page_comes_first(self, series):
        assert [(p["name"], p["written"], p["pronouns"]) for p in _for_page(series)] == [
            ("Mira", "ミラ", "she/her"), ("Kenji", "ケンジ", "he/him")]
        assert [p["name"] for p in _for_page(series, texts=[""], nearby="ケンジが来た")] == ["Kenji", "Mira"]

    def test_a_picture_goes_by_the_sheet_s_name_with_every_form_the_text_uses(self, series):
        db.insert_series_character(series["series"], "Theo Vance", aliases="テオ|Red|ヴァンス")
        theo = next(c for c in db.list_series_characters(series["series"]) if c["character_name"] == "Theo Vance")
        db.save_series_character_picture(series["series"], theo["id"], _face(200), "v")
        shown = cast_picture_service.for_page(series["drama"], [_term("ヴァンス", "Vance")], _Claude(), "claude", ["テオ"])
        assert (shown[0]["name"], shown[0]["written"]) == ("Theo Vance", "テオ, ヴァンス")

    def test_the_likeliest_ones_fill_a_small_limit(self, series, monkeypatch):
        monkeypatch.setattr(vision, "MAX_REFERENCES", 1)
        assert [p["name"] for p in _for_page(series)] == ["Mira"]

    def test_none_when_turned_off_or_outside_a_series_or_for_a_text_engine(self, series, monkeypatch):
        assert cast_picture_service.for_page(None, None, _Claude(), "claude", ["ミラ"]) == []
        assert cast_picture_service.for_page({"series_id": None}, None, _Claude(), "claude", ["ミラ"]) == []
        assert _for_page(series, types.SimpleNamespace(name="deepseek", model="deepseek-chat")) == []
        patch_setting(monkeypatch, "scanlate_cast_pictures", False)
        assert _for_page(series) == []

    def test_a_model_that_takes_none_is_named_once(self, series, monkeypatch):
        monkeypatch.setattr(vision, "_reference_refusals", Counter({("claude", _Claude.model): 3}))
        notes = []
        assert _for_page(series, notes=notes) == _for_page(series, notes=notes) == []
        ((level, text),) = notes
        assert level == "info" and "claude-haiku-5-5 doesn't take them" in text
        for name in ("Mira", "Kenji"):
            db.delete_series_character_picture(series["series"], series[name])
        nothing_to_take = []
        assert _for_page(series, notes=nothing_to_take) == nothing_to_take == []

    def test_a_picture_that_is_not_one_is_left_out(self, series):
        db.save_series_character_picture(series["series"], series["Mira"], b"<svg/>", "v")
        assert [p["name"] for p in _for_page(series)] == ["Kenji"]

    def test_a_failure_never_costs_the_page_its_translation(self, series, monkeypatch, caplog):
        def broken(_series_id):
            raise RuntimeError("disk I/O error at /home/someone/library.db")
        monkeypatch.setattr(db, "series_character_picture_versions", broken)
        assert _for_page(series) == []
        assert "RuntimeError" in caplog.text and "someone" not in caplog.text


@pytest.mark.parametrize("engine, documented", [
    (_Claude(), 196), (OpenAIEngine("test-key"), 255), (GeminiEngine("test-key"), 1120), (OllamaEngine(), 1120)])
def test_a_picture_is_never_counted_as_less_than_the_provider_bills(engine, documented):
    """What each documents for one picture of the size the app keeps."""
    assert vision.reference_tokens(engine) >= documented


class TestSpendingLimit:
    @pytest.fixture(autouse=True)
    def limits(self, monkeypatch):
        self.cap, self.spent, self.room = 10.0, 0.0, None
        trs = cast_picture_service.translate_run_service
        monkeypatch.setattr(trs, "month_cap_usd", lambda: self.cap)
        monkeypatch.setattr(trs, "member_room_usd", lambda: self.room)
        monkeypatch.setattr(db, "get_month_spend", lambda *a, **k: self.spent)

    def test_a_page_that_could_cross_the_cap_goes_without_faces_and_says_so_once(self, series):
        notes = []
        assert len(_for_page(series, notes=notes)) == 2 and notes == []
        self.spent = 9.999
        assert _for_page(series, notes=notes) == _for_page(series, notes=notes) == []
        assert notes == [("info", cast_picture_service.OVER_CAP_NOTE)]

    def test_a_members_own_limit_counts_too(self, series):
        self.cap, self.room = 0.0, 0.001
        assert _for_page(series) == []
        self.room = 5.0
        assert len(_for_page(series)) == 2

    def test_no_cap_means_no_check(self, series):
        self.cap, self.spent = 0.0, 500.0
        assert len(_for_page(series)) == 2

    def test_a_free_gemini_key_is_not_held_back(self, series):
        self.spent = 9.999
        ask = functools.partial(cast_picture_service.for_page, series["drama"], None)
        assert ask(GeminiEngine("test-key"), "gemini", ["ミラ"]) == []
        assert len(ask(GeminiEngine("test-key", free_tier=True), "gemini", ["ミラ"])) == 2

    def test_a_page_of_many_regions_is_several_requests(self, series):
        """Room for two requests with the faces, not for the three this page takes."""
        one = pricing.estimate_cost_for_engine(_Claude(), 8000 + 2 * vision.reference_tokens(_Claude()),
                                               scanlate_translate.MAX_TOKENS_PER_CALL)
        self.spent = self.cap - 2 * one
        assert len(_for_page(series, texts=["ミラ"])) == 2
        assert _for_page(series, texts=["ミラ"] * (2 * scanlate_translate.REGIONS_PER_CALL + 1)) == []


def _bubble(text):
    return {"source_text": text, "translated_text": "", "x": 1, "y": 2, "w": 30, "h": 40, "kind": "bubble"}


class TestBothPaths:
    """A Scanlate run and Quick read, each from its own entry point down to the request."""

    @pytest.fixture
    def asked(self, monkeypatch):
        """Every picture request made, with the one reader being a Claude double."""
        calls = []

        def ask(engine, prompt, image, mime, max_tokens=0, on_done=None, references=()):
            calls.append((prompt, [data for data, _mime in references], image))
            ids = [str(r["id"]) for r in json.loads(prompt.split("(JSON):\n")[1].split("\n\n")[0])]
            return json.dumps({"translations": {i: "Mira!" for i in ids}, "context_summary": "s"}), {}
        monkeypatch.setattr(vision, "ask_about_image", ask)
        monkeypatch.setattr(run_svc, "picture_readers", lambda engine, name: [(engine, name)])
        monkeypatch.setattr(run_svc, "page_picture", lambda image, language=None: (b"PAGE", "image/png", 1.0))
        monkeypatch.setattr(page_server, "_build_engine", lambda config: _Claude())
        with page_turns._context_lock:
            for kept in (page_turns._contexts, page_turns._chapter_names, page_turns._cast):
                kept.clear()
        return calls

    @staticmethod
    def _run(series, *texts, engine_name="claude", context="", picture=(b"PAGE", "image/png", 1.0)) -> list:
        glossary, notes = run_svc.load_translation_guide(series["drama"])
        bubbles = [_bubble(text) for text in texts]
        assert run_svc._translate(bubbles, _Claude(), engine_name, series["drama"], glossary, context,
                                  series["drama"]["id"], [], page_image=picture, character_notes=notes)[0]
        return bubbles

    @staticmethod
    def _quick_read(series, *texts, turn=page_turns.UNORDERED) -> list:
        bubbles, notes = [_bubble(text) for text in texts], []
        page_server._translate_read_page(bubbles, {"engine": "claude"}, series["drama"], series["drama"]["id"],
                                         "https://site.invalid/c/1", notes, False, b"png", False, "ja", turn)
        assert notes == []
        return bubbles

    @pytest.mark.parametrize("path", ["_run", "_quick_read"])
    def test_a_page_goes_out_with_the_cast(self, series, asked, path):
        (bubble,) = getattr(self, path)(series, "ミラ！")
        ((prompt, faces, page),) = asked
        assert faces == [_face(100), _face(50)] and page == b"PAGE"
        assert "Image 1 is Mira (written ミラ), she/her.\nImage 2 is Kenji (written ケンジ), he/him." in prompt
        assert "  Mira: she/her" in prompt and "  Mira: ミラ" in prompt
        assert "TERM GLOSSARY" not in prompt   # what the sheet says is never a fixed term
        assert bubble["translated_text"] == "Mira!"

    def test_what_pages_learned_never_contradicts_the_sheet(self, series, asked):
        """Six pages called Mira "he" and spelled her "Myra"."""
        drama = series["drama"]
        key = page_turns._chain_key(drama["id"], "https://site.invalid/c/1")
        with page_turns._context_lock:
            page_turns._chapter_names[key] = {"ミラ": "Myra", "リオ": "Rio"}
            page_turns._cast[key] = {"Myra": {"he": 6}, "Rio": {"he": 6}}
        self._quick_read(series, "ミラ！")
        memory = run_svc._TitleMemory.load(drama["id"])
        memory.names, memory.cast = {"ミラ": "Myra", "リオ": "Rio"}, {"Myra": {"he": 6}, "Rio": {"he": 6}}
        for block in (asked[0][0], memory.prompt_block(None)):
            assert "リオ → Rio" in block and "Rio: he" in block and "Myra" not in block

    def test_the_page_before_says_who_is_likely(self, series, asked):
        """Nobody is named on this page; Mira was on the one before."""
        self._run(series, "待って", context="Mira slammed the door.")
        order = page_turns.PageOrder(2, ordered_translation=False)
        order.turn(0).keep([_bubble("ミラが来た")])
        self._quick_read(series, "待って", turn=order.turn(1))
        self._run(series, "待って")
        assert [faces for _prompt, faces, _page in asked] == [
            [_face(100), _face(50)], [_face(100), _face(50)], [_face(50), _face(100)]]

    @pytest.mark.parametrize("path", ["_run", "_quick_read"])
    def test_every_part_of_a_long_page_gets_the_people_of_the_whole_page(self, series, asked, monkeypatch, path):
        monkeypatch.setattr(vision, "MAX_REFERENCES", 1)
        getattr(self, path)(series, *["待って"] * scanlate_translate.REGIONS_PER_CALL, "ミラ！")
        assert [faces for _prompt, faces, _page in asked] == [[_face(100)], [_face(100)]]

    def test_an_engine_that_takes_no_pictures_gets_the_names_and_notes_as_text(self, series, asked, monkeypatch):
        from engine_backends import llm_tasks
        monkeypatch.setattr(run_svc, "picture_readers", lambda engine, name: [])
        prompts = []
        monkeypatch.setattr(llm_tasks, "call_llm_json", lambda engine, prompt, **k: (
            prompts.append(prompt) or json.dumps({"translations": {"0": "Mira!"}, "context_summary": ""})))
        (bubble,) = self._run(series, "ミラ！", engine_name="deepseek", picture=None)
        assert asked == [] and len(prompts) == 1
        assert "  Mira: she/her" in prompts[0] and "  Mira: ミラ" in prompts[0]
        assert "images come with this request" not in prompts[0]
        assert bubble["translated_text"] == "Mira!"


class TestWhenQuickReadReadsAPageAgain:
    @pytest.fixture
    def key(self, series):
        return functools.partial(extension_bridge_service._glossary_version, series["drama"]["id"])

    def test_a_new_picture_and_the_switch_count(self, series, key, monkeypatch):
        both = key()
        db.save_series_character_picture(series["series"], series["Mira"], _face(7), cast_pictures.version_of(_face(7)))
        changed = key()
        patch_setting(monkeypatch, "scanlate_cast_pictures", False)
        assert len({both, changed, key()}) == 3

    @pytest.mark.parametrize("switch", ["scanlate_cast_pictures", "scanlate_page_image"])
    def test_pictures_that_are_never_sent_do_not(self, series, key, monkeypatch, switch):
        patch_setting(monkeypatch, switch, False)
        before = key()
        for name in ("Mira", "Kenji"):
            db.delete_series_character_picture(series["series"], series[name])
        assert key() == before

    def test_a_cast_without_pictures_keeps_the_pages_read_before_there_were_any(self, series, key, monkeypatch):
        """The key is worked out as it was before the cast had pictures, so an update costs nobody
        the pages they already paid for."""
        for name in ("Mira", "Kenji"):
            db.delete_series_character_picture(series["series"], series[name])
        made = []
        monkeypatch.setattr(quick_read_cache, "make_key", lambda *parts: made.append(parts) or "k" * 16)
        key()
        ((terms, _version, fixes, cast),) = made
        assert (terms, fixes) == ([], db.translation_memory_stamp(series["series"]))
        assert cast == db.list_series_characters(series["series"])
        assert not any("picture" in column for column in cast[0])
