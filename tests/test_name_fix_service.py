import pytest

import db
from core import Line
from services import name_fix_service as nf


def _title(texts, terms):
    sid = db.get_or_create_series("creator")
    did = db.create_drama(title_en="T", series_id=sid, source_language="ja")
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=t, en="") for i, t in enumerate(texts)])
    for original, aliases in terms:
        db.upsert_glossary_term(sid, original, "X", aliases="|".join(aliases))
    return did, sid


def _texts(did):
    return [ln.zh for ln in db.load_line_objects(did)]


def test_confirmed_alias_is_rewritten_and_term_kept(isolated_db):
    did, _ = _title(["ヤソーが来た", "ヤソ、行こう", "関係ない"], [("ヤソ", ["ヤソー"])])
    out = nf.apply_known_aliases(did)
    assert out == {"lines_changed": 1, "replacements": 1}
    assert _texts(did) == ["ヤソが来た", "ヤソ、行こう", "関係ない"]


def test_longer_term_containing_alias_is_not_mangled(isolated_db):
    did, _ = _title(["ヤソーが来た"], [("ヤソ", ["ロ"]), ("ヤソー", [])])
    assert nf.apply_known_aliases(did)["lines_changed"] == 0
    assert _texts(did) == ["ヤソーが来た"]


def test_ambiguous_alias_and_short_alias_are_left_alone(isolated_db):
    did, _ = _title(["アキが来た", "Bの話"], [("アカ", ["アキ"]), ("アオ", ["アキ", "B"])])
    assert nf.apply_known_aliases(did)["lines_changed"] == 0


def test_latin_alias_needs_word_boundary(isolated_db):
    did, _ = _title(["Yaso is here", "Yasodeen is here"], [("Yasoch", ["Yaso"])])
    nf.apply_known_aliases(did)
    assert _texts(did) == ["Yasoch is here", "Yasodeen is here"]


def test_other_line_fields_survive(isolated_db):
    did, _ = _title(["ヤソーが来た"], [("ヤソ", ["ヤソー"])])
    ln = db.load_line_objects(did)[0]
    ln.en = "He came"
    db.save_lines(did, [ln], fields=("en",))
    nf.apply_known_aliases(did)
    assert db.load_line_objects(did)[0].en == "He came"


def test_a_saved_alias_is_fixed_on_later_titles_of_the_series(isolated_db):
    did, sid = _title(["ヤソーが来た"], [("ヤソ", ["ヤソー"])])
    # A second title of the same creator (series) is fixed with no further input.
    did2 = db.create_drama(title_en="T2", series_id=sid, source_language="ja")
    db.save_lines(did2, [Line(idx=0, start=0, end=1, zh="ヤソーだ", en="")])
    assert nf.after_transcription(did2)["lines_changed"] == 1
    assert _texts(did2) == ["ヤソだ"]
    # The pass after a transcription rewrites new lines, not corrections, so it logs nothing.
    assert db.list_source_edits(did2) == []


def test_after_transcription_swallows_failures(isolated_db, monkeypatch):
    monkeypatch.setattr(nf, "apply_known_aliases", lambda *a: 1 / 0)
    assert nf.after_transcription(1) == {"lines_changed": 0, "replacements": 0}


def test_alias_inside_a_novel_chapter_title_line_is_left_alone(isolated_db):
    from sources import pipeline
    from sources.models import ChapterInfo
    did, sid = _title([], [("ヤソ", ["ヤソー"])])
    for n, (title, body) in enumerate([("ヤソー来る", "ヤソーが来た"), ("次", "終わり")], 1):
        ch = ChapterInfo(source="xbanxia", series_id="s1", chapter_id=f"c{n}", title=title)
        assert pipeline._append_chapter_text("xbanxia", ch, did, body) == ""
        assert pipeline._record_imported("xbanxia", ch, did)
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=t, en="") for i, t in
                        enumerate(["ヤソー来る", "ヤソーが来た", "次", "終わり"])])
    out = nf.apply_known_aliases(did)
    assert out == {"lines_changed": 1, "replacements": 1}
    assert _texts(did) == ["ヤソー来る", "ヤソが来た", "次", "終わり"]


def test_a_line_edited_since_it_was_read_is_kept(isolated_db, monkeypatch):
    did, _ = _title(["ヤソーが来た"], [("ヤソ", ["ヤソー"])])
    real = db.load_line_objects

    def load_then_edit(drama_id):
        lines = real(drama_id)
        edited = real(drama_id)
        edited[0].zh = "手で直した"
        db.save_lines(drama_id, edited, fields=("zh",))
        return lines
    monkeypatch.setattr(db, "load_line_objects", load_then_edit)
    assert nf.apply_known_aliases(did) == {"lines_changed": 0, "replacements": 0}
    monkeypatch.undo()
    assert _texts(did) == ["手で直した"]


def _zh_title(texts, terms, script="traditional"):
    sid = db.get_or_create_series("creator")
    did = db.create_drama(title_en="T", series_id=sid, source_language="zh", chinese_script=script)
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=t, en="") for i, t in enumerate(texts)])
    for original, aliases in terms:
        db.upsert_glossary_term(sid, original, "X", aliases="|".join(aliases))
    return did, sid


def test_traditional_alias_matches_a_simplified_line_and_is_written_in_the_title_script(isolated_db):
    pytest.importorskip("opencc")
    did, _ = _zh_title(["艾米莉亞來了", "关于艾米莉亞"], [("愛蜜莉雅", ["艾米莉亞"])])
    out = nf.apply_known_aliases(did)
    assert out == {"lines_changed": 2, "replacements": 2}
    assert _texts(did) == ["愛蜜莉雅來了", "关于愛蜜莉雅"]


def test_joining_a_series_later_fixes_existing_lines_in_one_history_step(isolated_db):
    did, sid = _title(["ヤソーが来た", "ヤソーだ", "関係ない"], [("ヤソ", ["ヤソー"])])
    own = db.create_drama(title_en="Own", source_language="ja")
    db.save_lines(own, [Line(idx=0, start=0, end=1, zh="ヤソーが来た", en="He came"),
                        Line(idx=1, start=1, end=2, zh="ヤソーだ", en="")])
    db.update_drama(own, series_id=sid)
    out = nf.after_series_change(own)
    assert out == {"names_fixed": 2, "lines_changed": 2}
    assert _texts(own) == ["ヤソが来た", "ヤソだ"]
    lines = db.load_line_objects(own)
    assert lines[0].en == "He came"
    assert len(db.list_line_history(own)) == 1


def test_a_line_a_person_edited_is_left_alone_when_joining_a_series(isolated_db):
    from services import edit_log_service
    did, sid = _title([], [("ヤソ", ["ヤソー"])])
    own = db.create_drama(title_en="Own", source_language="ja")
    db.save_lines(own, [Line(idx=0, start=0, end=1, zh="ヤソーが来た"),
                        Line(idx=1, start=1, end=2, zh="ヤソーだ")])
    lines = db.load_line_objects(own)
    db.record_source_edits(own, [{"line_id": lines[0].id, "path": edit_log_service.PERSON,
                                  "before_zh": "x", "after_zh": "ヤソーが来た"}])
    db.update_drama(own, series_id=sid)
    assert nf.after_series_change(own)["lines_changed"] == 1
    assert _texts(own) == ["ヤソーが来た", "ヤソだ"]


def test_moving_a_title_into_a_series_reports_the_names_fixed(isolated_db):
    from services import drama_service
    _, sid = _title([], [("ヤソ", ["ヤソー"])])
    own = db.create_drama(title_en="Own", source_language="ja")
    db.save_lines(own, [Line(idx=0, start=0, end=1, zh="ヤソーが来た")])
    out = drama_service.update_drama_metadata(own, series_id=sid)
    assert out["names_fixed"] == 1
    assert _texts(own) == ["ヤソが来た"]
    assert "names_fixed" not in drama_service.update_drama_metadata(own, genre="x")


def test_a_new_title_answers_with_no_names_fixed(client):
    r = client.post("/api/dramas", json={"source_language": "zh", "title_en": "New title"})
    assert r.status_code == 201, r.text
    assert r.json()["names_fixed"] == 0
