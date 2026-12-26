"""misheard_finder / misheard_service: sound-alike suggestions, offline with a fake word cutter."""
import importlib.util

import pytest

import db
from glossary import misheard_finder as mf
from core import Line
from lib.errors import ConflictError, InvalidInputError
from services import misheard_service

pytest.importorskip("pypinyin")


def cut(text):
    """Two-character words, which is all these fake lines hold."""
    return [text[i:i + 2] for i in range(0, len(text), 2)]


def cut4(text):
    return [text[i:i + 4] for i in range(0, len(text), 4)]


def _lines(*texts):
    return [(i, 100 + i, t) for i, t in enumerate(texts)]


class TestFinder:
    def test_rare_sound_alike_of_a_glossary_name_is_suggested(self):
        out = mf.find_misheard(_lines("達羅赫來了"[:4], "達洛赫說"[:4]), [("達洛", "glossary")], cut)
        found = {s["heard"]: s for s in out["suggestions"]}
        assert found["達羅"]["suggested"] == "達洛"
        assert found["達羅"]["source"] == "glossary" and found["達羅"]["lines"][0]["line_id"] == 100

    def test_a_word_heard_often_is_trusted_and_a_rare_twin_points_to_it(self):
        lines = _lines("書院學生", "書院學生", "書院學生", "數院學生")
        out = mf.find_misheard(lines, [], cut4)
        assert [(s["heard"], s["suggested"], s["source"]) for s in out["suggestions"]] == [
            ("數院學生", "書院學生", "frequent")]
        assert out["suggestions"][0]["suggested_count"] == 3

    def test_traditional_and_simplified_are_one_word(self):
        fold = {"书": "書"}.get
        out = mf.find_misheard(_lines("书院", "書院", "書院", "書院"), [], cut,
                               canon=lambda w: "".join(fold(c, c) for c in w))
        assert out["suggestions"] == []

    def test_different_length_or_unrelated_sound_is_not_suggested(self):
        out = mf.find_misheard(_lines("今天", "今天", "今天", "明年"), [("達洛赫", "name")], cut)
        assert out["suggestions"] == []

    def test_glossary_outranks_a_frequent_word(self):
        lines = _lines("書院學生", "書院學生", "書院學生", "數院學生")
        out = mf.find_misheard(lines, [("輸院學生", "glossary")], cut4)
        assert out["suggestions"][0]["suggested"] == "輸院學生"

    def test_capped_and_reports_more_existed(self, monkeypatch):
        monkeypatch.setattr(mf, "MAX_SUGGESTIONS", 1)
        out = mf.find_misheard(
            _lines("書院學生", "書院學生", "書院學生", "數院學生", "疏院學生"), [], cut4)
        assert len(out["suggestions"]) == 1 and out["truncated"]

    def test_two_characters_must_sound_the_same(self):
        # 子女 / 直女 sound alike in speech; 下不 / 下播 are only near, so another word.
        out = mf.find_misheard(_lines("子女", "下不"), [("直女", "glossary"), ("下播", "glossary")], cut)
        assert [(s["heard"], s["suggested"]) for s in out["suggestions"]] == [("子女", "直女")]

    def test_three_characters_may_change_only_one(self):
        out = mf.find_misheard(_lines("要如何"), [("雅如赫", "glossary")], lambda t: [t])
        assert out["suggestions"] == []

    def test_everyday_title_and_frequent_words_are_not_slips(self):
        # Short title and frequent words are ordinary speech, never offered.
        lines = _lines("然後他", "然後他", "然後他", "然後它", "要吃", "要吃")
        out = mf.find_misheard(lines, [("好吃", "title")], lambda t: [t])
        assert out["suggestions"] == []

    def test_a_name_next_to_an_exclamation_is_not_a_slip(self):
        # 哎唷洛赫啊 is 哎唷 + the name 洛赫, so the window 唷洛赫 must not be offered as 達洛赫.
        lines = _lines("唷洛赫", "卡洛赫")
        out = mf.find_misheard(lines, [("達洛赫", "glossary")], lambda t: [t])
        assert [s["heard"] for s in out["suggestions"]] == ["卡洛赫"]

    def test_a_spelling_inside_a_longer_known_one_is_left_alone(self):
        # 子女 sounds like 直女, but it is part of the known alias 子女鶴, so it is that name.
        lines = _lines("子女")
        assert mf.find_misheard(lines, [("直女", "glossary")], lambda t: [t])["suggestions"]
        out = mf.find_misheard(lines, [("直女", "glossary"), ("子女鶴", "glossary")], lambda t: [t])
        assert out["suggestions"] == []


@pytest.mark.skipif(importlib.util.find_spec("jieba") is None, reason="jieba not installed")
def test_service_reads_title_lines(isolated_db):
    sid = db.get_or_create_series("S")
    did = db.create_drama(title_en="T", series_id=sid, source_language="zh")
    db.upsert_glossary_term(sid, "達洛赫", "Yasoch", aliases="")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="達羅赫來了", en="")])
    out = misheard_service.find_for_title(did)
    assert out["available"] and out["suggestions"][0]["suggested"] == "達洛赫"


def test_service_reports_unavailable_for_other_languages(isolated_db):
    sid = db.get_or_create_series("S")
    did = db.create_drama(title_en="T", series_id=sid, source_language="ja")
    out = misheard_service.find_for_title(did)
    assert not out["available"] and out["suggestions"] == []


def test_service_reports_missing_jieba(isolated_db, monkeypatch):
    sid = db.get_or_create_series("S")
    did = db.create_drama(title_en="T", series_id=sid, source_language="zh")
    monkeypatch.setattr(misheard_service.segment, "missing_word_segmenters", lambda lang: ["jieba"])
    out = misheard_service.find_for_title(did)
    assert not out["available"] and "jieba" in out["reason"]


def test_a_dictionary_word_is_not_a_slip_of_a_merely_frequent_word():
    lines = _lines("書院學生", "書院學生", "書院學生", "數院學生")
    kept = mf.find_misheard(lines, [], cut4)
    dropped = mf.find_misheard(lines, [], cut4, is_dictionary_word=lambda w: w == "數院學生")
    assert kept["suggestions"] and dropped["suggestions"] == []


def test_a_dictionary_word_can_still_be_a_slip_of_a_glossary_word():
    out = mf.find_misheard(_lines("達羅"), [("達洛", "glossary")], cut, is_dictionary_word=lambda w: True)
    assert out["suggestions"][0]["suggested"] == "達洛"


def _title_with_slips(isolated_db):
    sid = db.get_or_create_series("S")
    did = db.create_drama(title_en="T", series_id=sid, source_language="zh")
    db.upsert_glossary_term(sid, "達洛赫", "Yasoch", aliases="")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="達羅赫來了", en="Yasoch came"),
                        Line(idx=1, start=1, end=2, zh="達羅赫說話", en=""),
                        Line(idx=2, start=2, end=3, zh="沒有", en="")])
    return did, [ln.id for ln in db.load_line_objects(did)]


class TestApply:
    def test_the_list_counts_the_lines_that_hold_the_heard_spelling(self, isolated_db):
        pytest.importorskip("jieba")
        did, _ = _title_with_slips(isolated_db)
        [s] = misheard_service.find_for_title(did)["suggestions"]
        assert (s["heard"], s["line_count"]) == ("達羅赫", 2)

    def test_use_it_changes_one_line_flags_its_translation_and_snapshots(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        out = misheard_service.apply(did, "達羅赫", "達洛赫", ids[0], "達羅赫來了")
        assert out == {"applied": 1, "skipped": 0}
        lines = {ln.id: ln for ln in db.load_line_objects(did)}
        assert lines[ids[0]].zh == "達洛赫來了" and lines[ids[0]].flag == "source_changed"
        assert lines[ids[1]].zh == "達羅赫說話"
        [copy] = db.list_line_history(did)
        assert (copy["label"], copy["small_change"]) == ("before mis-heard word fix", 1)

    def test_use_everywhere_changes_every_line_holding_it(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        assert misheard_service.apply(did, "達羅赫", "達洛赫")["applied"] == 2
        assert [ln.zh for ln in db.load_line_objects(did)] == ["達洛赫來了", "達洛赫說話", "沒有"]
        assert db.list_line_history(did)[0]["small_change"] == 0

    def test_a_line_edited_since_is_refused(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        with pytest.raises(ConflictError):
            misheard_service.apply(did, "達羅赫", "達洛赫", ids[0], "達羅赫去了")
        assert db.load_line_objects(did)[0].zh == "達羅赫來了"

    def test_one_line_needs_the_text_the_person_saw(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        with pytest.raises(InvalidInputError):
            misheard_service.apply(did, "達羅赫", "達洛赫", ids[0])

    def test_the_change_is_logged_as_a_person_correction(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        misheard_service.apply(did, "達羅赫", "達洛赫", ids[0], "達羅赫來了")
        [row] = db.list_source_edits(did)
        assert (row["path"], row["before_zh"], row["after_zh"]) == ("person", "達羅赫來了", "達洛赫來了")

    def test_use_it_accepts_the_stripped_text_the_list_shows(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        ln = db.load_line_objects(did)[0]
        ln.zh = " 達羅赫來了 "
        db.save_lines(did, [ln], fields=("zh",))
        assert misheard_service.apply(did, "達羅赫", "達洛赫", ids[0], "達羅赫來了")["applied"] == 1


class TestKeepAsHeard:
    def test_a_kept_suggestion_is_not_offered_again_until_shown_again(self, isolated_db):
        pytest.importorskip("jieba")
        did, _ = _title_with_slips(isolated_db)
        misheard_service.keep_as_heard(did, "達羅赫", "達洛赫")
        out = misheard_service.find_for_title(did)
        assert out["suggestions"] == [] and out["kept_count"] == 1
        assert misheard_service.show_kept_again(did) == {"cleared": 1}
        assert len(misheard_service.find_for_title(did)["suggestions"]) == 1

    def test_the_kept_count_ignores_words_since_edited_away(self, isolated_db):
        pytest.importorskip("jieba")
        did, ids = _title_with_slips(isolated_db)
        misheard_service.keep_as_heard(did, "達羅赫", "達洛赫")
        misheard_service.apply(did, "達羅赫", "達洛赫")
        assert misheard_service.find_for_title(did)["kept_count"] == 0

    def test_keeping_twice_stores_one_row_and_is_per_title(self, isolated_db):
        did, _ = _title_with_slips(isolated_db)
        other = db.create_drama(title_en="U", source_language="zh")
        misheard_service.keep_as_heard(did, "達羅赫", "達洛赫")
        misheard_service.keep_as_heard(did, "達羅赫", "達洛赫")
        assert db.list_misheard_keeps(did) == [("達羅赫", "達洛赫")]
        assert db.list_misheard_keeps(other) == []

    def test_keep_refuses_empty_or_identical_spellings(self, isolated_db):
        did, _ = _title_with_slips(isolated_db)
        with pytest.raises(InvalidInputError):
            misheard_service.keep_as_heard(did, "甲乙", "甲乙")

    def test_deleting_the_title_removes_its_keeps(self, isolated_db):
        did, _ = _title_with_slips(isolated_db)
        misheard_service.keep_as_heard(did, "達羅赫", "達洛赫")
        db.delete_drama(did)
        assert db.list_misheard_keeps(did) == []


def test_kept_pairs_are_dropped_before_the_cap():
    lines = _lines("達羅赫來了"[:4], "達洛赫說"[:4])
    trusted = [("達洛", "glossary")]
    assert mf.find_misheard(lines, trusted, cut)["suggestions"][0]["heard"] == "達羅"
    assert mf.find_misheard(lines, trusted, cut, skip={("達羅", "達洛")})["suggestions"] == []


class TestSafeEverywhere:
    def test_replace_skips_the_heard_spelling_inside_a_longer_ordinary_word(self, monkeypatch):
        monkeypatch.setattr(misheard_service, "_in_dictionary", lambda w: w == "達羅斯")
        cut = lambda t: ["達羅斯", "達羅", "來了"]  # noqa: E731
        out = misheard_service._replace("達羅斯達羅來了", "達羅", "達洛", (cut, lambda w: w))
        assert out == "達羅斯達洛來了"

    def test_replace_without_the_word_cutter_changes_every_occurrence(self):
        assert misheard_service._replace("達羅達羅", "達羅", "達洛", None) == "達洛達洛"

    def test_replace_leaves_a_longer_typed_spelling_alone(self):
        out = misheard_service._replace("楊若鶴說楊若", "楊若", "雅若", None, ["楊若鶴"])
        assert out == "楊若鶴說雅若"

    def test_remember_does_not_save_a_fragment_of_a_longer_alias(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        sid = db.get_drama(did)["series_id"]
        [term] = db.list_glossary_terms(sid)
        db.upsert_glossary_term(sid, term["term_original"], "Yasoch", aliases="達洛哈")
        out = misheard_service.remember_spelling(did, "洛哈", "達洛赫", term["id"])
        assert out["aliases_added"] == 0
        assert db.list_glossary_terms(sid)[0]["aliases"] == "達洛哈"

    def test_remember_rewrites_lines_with_one_snapshot_and_saves_the_alias(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        sid = db.get_drama(did)["series_id"]
        [term] = db.list_glossary_terms(sid)
        out = misheard_service.remember_spelling(did, "達羅赫", "達洛赫", term["id"])
        assert out == {"applied": 2, "skipped": 0, "aliases_added": 1}
        assert [ln.zh for ln in db.load_line_objects(did)][:2] == ["達洛赫來了", "達洛赫說話"]
        assert db.list_glossary_terms(sid)[0]["aliases"] == "達羅赫"
        assert db.list_line_history(did)[0]["label"] == "before mis-heard word fix"

    def test_remember_writes_the_alias_the_card_suggested_not_the_main_spelling(self, isolated_db, monkeypatch):
        monkeypatch.setattr(misheard_service, "_text_tools", lambda drama: None)
        sid = db.get_or_create_series("S")
        did = db.create_drama(title_en="T", series_id=sid, source_language="zh")
        db.upsert_glossary_term(sid, "楊若鶴", "Yang Ruohe", aliases="若鶴")
        db.save_lines(did, [Line(idx=0, start=0, end=1, zh="楊若賀你來了", en=""),
                            Line(idx=1, start=1, end=2, zh="若賀說話", en="")])
        [term] = db.list_glossary_terms(sid)
        out = misheard_service.remember_spelling(did, "若賀", "若鶴", term["id"])
        assert out == {"applied": 2, "skipped": 0, "aliases_added": 1}
        assert [ln.zh for ln in db.load_line_objects(did)] == ["楊若鶴你來了", "若鶴說話"]
        assert db.list_glossary_terms(sid)[0]["aliases"] == "若鶴|若賀"

    def test_remember_refuses_a_term_that_is_not_the_suggestion_and_writes_nothing(self, isolated_db):
        did, ids = _title_with_slips(isolated_db)
        sid = db.get_drama(did)["series_id"]
        db.upsert_glossary_term(sid, "別人", "Other", aliases="")
        other = [t for t in db.list_glossary_terms(sid) if t["term_original"] == "別人"][0]
        with pytest.raises(InvalidInputError):
            misheard_service.remember_spelling(did, "達羅赫", "達洛赫", other["id"])
        assert db.load_line_objects(did)[0].zh == "達羅赫來了" and db.list_line_history(did) == []


def test_a_simplified_glossary_term_is_suggested_in_a_traditional_titles_script(isolated_db):
    pytest.importorskip("jieba")
    pytest.importorskip("opencc")
    sid = db.get_or_create_series("S")
    did = db.create_drama(title_en="T", series_id=sid, source_language="zh", chinese_script="traditional")
    db.upsert_glossary_term(sid, "达洛赫", "Yasoch", aliases="")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="達羅赫來了", en=""),
                        Line(idx=1, start=1, end=2, zh="達羅赫說話", en="")])
    [item] = misheard_service.find_for_title(did)["suggestions"]
    assert item["suggested"] == "達洛赫" and item["term_id"] is not None
    out = misheard_service.remember_spelling(did, item["heard"], item["suggested"], item["term_id"])
    assert out["applied"] == 2
    assert [ln.zh for ln in db.load_line_objects(did)] == ["達洛赫來了", "達洛赫說話"]
