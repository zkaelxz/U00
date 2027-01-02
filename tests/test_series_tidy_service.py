"""Tidying one-title series: who is offered, what each outcome keeps, and that a run's terms don't change."""
import os
import sqlite3

import pytest

import db
from lib.errors import InvalidInputError
from services import glossary_service, series_tidy_service as tidy, series_service, workspace_job_service as wjs


class _Line:
    def __init__(self, zh):
        self.zh = zh


def _run_terms(drama_id, text):
    _t, guidelines, _n = wjs.build_run_style_context(
        drama_id, db.get_drama(drama_id), [_Line(text)], "audio_drama",
        engine_name="ollama", model="gemma4:31b-cloud")
    return guidelines


def _one_title_series(title="Sample Work", **series_kw):
    sid = db.create_series(title)
    d = db.create_drama(title_en=title, series_id=sid, content_mode="streamer_vod")
    return sid, d


def _offered():
    return {i["series_id"]: i for i in tidy.preview()["items"]}


def test_only_empty_ones_are_pre_ticked_and_the_outcomes_are_named(isolated_db):
    empty, _ = _one_title_series("Empty Work")
    filled, d = _one_title_series("Filled Work")
    db.upsert_glossary_term(filled, "小明", "Xiaoming")
    got = _offered()
    assert got[empty]["outcome"] == "remove" and got[empty]["pre_ticked"] is True
    assert got[filled]["outcome"] == "keep" and got[filled]["pre_ticked"] is False


def test_real_series_hidden_ones_and_renamed_ones_are_not_offered_and_reasons_are_counted(isolated_db):
    real = db.create_series("Saga")
    db.create_drama(title_en="A", series_id=real)
    db.create_drama(title_en="B", series_id=real)
    renamed = db.create_series("My own name")
    db.create_drama(title_en="Other Work", series_id=renamed)
    streamer = db.create_series("Streamed Work")
    db.create_drama(title_en="Streamed Work", series_id=streamer)
    db.set_series_streamer(streamer, "Someone")
    d = db.create_drama(title_en="Own Terms")
    glossary_service.upsert_glossary_term(d, {"term_original": "大白", "term_translation": "Dabai"})
    offered = tidy.preview()
    assert offered["items"] == []
    assert {r["reason"] for r in offered["left_out"]} == {tidy._LEFT_OUT["name"], tidy._LEFT_OUT["in_use"]}
    assert sum(r["count"] for r in offered["left_out"]) == 2


def test_an_empty_series_is_removed_its_title_kept_and_a_copy_saved_first(isolated_db):
    sid, d = _one_title_series("Empty Work")
    out = tidy.apply(None, [sid])
    assert [r["series_id"] for r in out["removed"]] == [sid] and out["kept_with_title"] == []
    assert db.get_drama(d)["series_id"] is None and sid not in {s["id"] for s in db.list_series()}
    copy = os.path.join(db.LIBRARY_DIR, *tidy.COPY_SUBDIR, out["saved_copy"])
    with sqlite3.connect(copy) as conn:
        assert conn.execute("SELECT COUNT(*) FROM series WHERE id = ?", (sid,)).fetchone()[0] == 1


def test_a_series_holding_names_and_characters_becomes_the_titles_hidden_own_one_and_runs_use_the_same_terms(isolated_db):
    sid, d = _one_title_series("Filled Work")
    db.upsert_glossary_term(sid, "小明", "Xiaoming")
    db.insert_series_character(sid, "Alex Example")
    before_terms = db.list_run_glossary_terms(db.get_drama(d))
    before_text = _run_terms(d, "小明")
    before_chars = db.list_series_characters(sid)
    out = tidy.apply(None, [sid])
    assert [r["series_id"] for r in out["kept_with_title"]] == [sid] and out["removed"] == []
    assert db.get_drama(d)["series_id"] == sid
    assert db.get_title_glossary_series(d) == sid
    assert sid in db.glossary_only_series_ids()
    assert sid not in {s["id"] for s in series_service.list_series(None)}
    assert db.list_run_glossary_terms(db.get_drama(d)) == before_terms
    assert _run_terms(d, "小明") == before_text and db.list_series_characters(sid) == before_chars
    assert before_chars


def test_a_tidied_title_keeps_its_names_when_it_joins_a_real_series_later(isolated_db):
    sid, d = _one_title_series("Filled Work")
    db.upsert_glossary_term(sid, "小明", "Xiaoming")
    tidy.apply(None, [sid])
    real = db.create_series("Saga")
    db.assign_drama_series(d, real)
    assert "小明 -> Xiaoming" in _run_terms(d, "小明")


def test_a_series_no_longer_offered_is_skipped_and_nothing_is_saved_for_it(isolated_db):
    sid, d = _one_title_series("Filled Work")
    db.create_drama(title_en="Second", series_id=sid)
    out = tidy.apply(None, [sid, 99999])
    assert out["saved_copy"] is None and out["skipped"] == [sid, 99999]
    assert db.get_drama(d)["series_id"] == sid


def test_a_title_with_a_separate_own_glossary_is_left_alone(isolated_db):
    d = db.create_drama(title_en="Work Title")
    glossary_service.upsert_glossary_term(d, {"term_original": "大白", "term_translation": "Dabai"})
    own = db.get_title_glossary_series(d)
    db.unassign_drama_series(d)
    named = db.create_series("Work Title")
    db.assign_drama_series(d, named)
    assert named not in _offered() and own != named
    assert {r["reason"] for r in tidy.preview()["left_out"]} == {tidy._LEFT_OUT["own_glossary"]}


def test_the_request_must_name_series(isolated_db):
    with pytest.raises(InvalidInputError):
        tidy.apply(None, [])
    with pytest.raises(InvalidInputError):
        tidy.apply(None, ["1"])


def test_only_the_last_copies_are_kept(isolated_db):
    for _ in range(tidy.COPIES_KEPT + 2):
        sid, _d = _one_title_series(f"Empty {_}")
        tidy.apply(None, [sid])
    folder = os.path.join(db.LIBRARY_DIR, *tidy.COPY_SUBDIR)
    assert len(os.listdir(folder)) == tidy.COPIES_KEPT


def test_removing_an_empty_private_series_keeps_its_title_private_and_tidying_never_shows_more(isolated_db):
    from services import ownership_service
    member = {"user_id": 7, "is_local_owner": False}
    private = db.create_series("Private Work", owner_user_id=None, is_private=True)
    d = db.create_drama(title_en="Private Work", series_id=private)
    kept = db.create_series("Private Kept", owner_user_id=None, is_private=True)
    kept_title = db.create_drama(title_en="Private Kept", series_id=kept)
    db.upsert_glossary_term(kept, "小明", "Xiaoming")
    assert not ownership_service.can_see_drama(member, d) and not ownership_service.can_see_drama(member, kept_title)
    tidy.apply(None, [private, kept])
    assert db.get_drama(d)["series_id"] is None and db.get_drama(d)["is_private"]
    assert not ownership_service.can_see_drama(member, d)
    assert not ownership_service.can_see_drama(member, kept_title)
    assert db.get_series_id_by_name("Private Kept (title %d)" % kept_title) == kept
    assert kept not in {s["id"] for s in db.list_series(visible_to=7)}


def test_something_saved_after_the_list_was_read_stops_the_removal(isolated_db, monkeypatch):
    sid, d = _one_title_series("Empty Work")
    real_copy = tidy._save_copy

    def copy_then_a_term_is_saved():
        name = real_copy()
        db.upsert_glossary_term(sid, "小明", "Xiaoming")
        return name
    monkeypatch.setattr(tidy, "_save_copy", copy_then_a_term_is_saved)
    out = tidy.apply(None, [sid])
    assert out["removed"] == [] and out["skipped"] == [sid]
    assert db.get_drama(d)["series_id"] == sid and db.list_glossary_terms(sid)


def test_a_setting_saved_after_the_list_was_read_stops_the_removal(isolated_db, monkeypatch):
    sid, d = _one_title_series("Empty Work")
    real_copy = tidy._save_copy

    def copy_then_defaults_are_saved():
        name = real_copy()
        with db.get_conn() as conn:
            conn.execute("UPDATE series SET default_settings = '{\"a\": 1}' WHERE id = ?", (sid,))
        return name
    monkeypatch.setattr(tidy, "_save_copy", copy_then_defaults_are_saved)
    assert tidy.apply(None, [sid])["removed"] == []
    assert db.get_drama(d)["series_id"] == sid


def test_a_failed_copy_leaves_no_partial_file(isolated_db, monkeypatch):
    sid, _d = _one_title_series("Empty Work")
    def boom(*a, **k):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(tidy.sqlite3, "connect", boom)
    with pytest.raises(sqlite3.OperationalError):
        tidy.apply(None, [sid])
    folder = os.path.join(db.LIBRARY_DIR, *tidy.COPY_SUBDIR)
    assert not os.listdir(folder)
    assert sid in {s["id"] for s in db.list_series()}
