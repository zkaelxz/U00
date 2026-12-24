"""One-click undo of a structural edit: every write returns the snapshot it took
(`history_id`) and a fingerprint of the lines it left, and restoring with that
fingerprint refuses when anything restorable changed since."""
import contextlib
import dataclasses
import json

import pytest

import background_jobs
import db
from core import Line
from services import review_extras_service as extras
from services import lines_service
from services import resplit_service, restructure_service as svc
from lib.errors import ConflictError

SENT = "我今天早上很早就起床了然后去公园跑步。"
LONG = SENT * 3


@pytest.fixture(autouse=True)
def _env(isolated_db):
    background_jobs.clear_all_jobs()
    yield
    background_jobs.clear_all_jobs()


def _seed(rows):
    did = db.create_drama(title_zh="D", source_language="zh")
    db.save_lines(did, [Line(idx=i, start=float(i * 3), end=i * 3 + 1.0, zh=z, en=e, speaker="S")
                        for i, (z, e) in enumerate(rows)])
    return did, [r["id"] for r in db.load_lines(did)]


def _texts(did):
    return [(r["zh"], r["en"], r["start"], r["end"]) for r in db.load_lines(did)]


def _undo(did, out, ids_now=None, fingerprint=True):
    ids = ids_now if ids_now is not None else out["line_ids"]
    return svc.restore_version(did, out["history_id"], ids,
                               out["lines_fingerprint"] if fingerprint else None)


ROWS = [("你好吗", "Hi"), ("我很好", "Fine"), ("谢谢", "Thanks"), ("再见", "Bye")]


def test_split_returns_its_snapshot_and_undo_round_trips():
    did, ids = _seed(ROWS)
    before = _texts(did)
    out = svc.split_line(did, ids[0], ids, at_char=1, expected_zh="你好吗")
    assert db.list_line_history(did)[0]["id"] == out["history_id"]
    assert db.list_line_history(did)[0]["label"] == "before split"
    assert len(_texts(did)) == 5
    _undo(did, out)
    assert _texts(did) == before


def test_merge_and_delete_undo_round_trip():
    did, ids = _seed(ROWS)
    before = _texts(did)
    merged = svc.merge_lines(did, ids[:2], ids)
    _undo(did, merged)
    assert _texts(did) == before
    ids = [r["id"] for r in db.load_lines(did)]
    deleted = svc.delete_line(did, ids[2], ids, confirm=True)
    _undo(did, deleted)
    assert _texts(did) == before


def test_small_fixes_never_push_out_the_copy_from_before_a_re_transcription():
    did, ids = _seed(ROWS)
    before = _texts(did)
    kept = db.save_line_history_snapshot(did, db.load_line_objects(did), "before re-transcribe")
    for _ in range(3):   # eight copies a round
        for change in (lambda: svc.split_line(did, ids[0], ids, at_char=1, expected_zh="你好吗"),
                       lambda: svc.merge_lines(did, ids[:2], ids),
                       lambda: svc.delete_line(did, ids[2], ids, confirm=True),
                       lambda: svc.add_line(did, ids, after_line_id=ids[3], start=20.0, end=21.0, zh="新")):
            _undo(did, change())
            assert _texts(did) == before
    history = db.list_line_history(did)
    assert len(history) == 21 and history[-1]["id"] == kept


def test_joining_several_lines_and_a_restore_from_the_list_are_not_small_fixes():
    did, ids = _seed(ROWS)
    svc.merge_lines(did, ids[:3], ids)
    assert db.list_line_history(did)[0]["small_change"] == 0
    did, ids = _seed(ROWS)
    out = svc.delete_line(did, ids[2], ids, confirm=True)
    svc.restore_version(did, out["history_id"], out["line_ids"])
    # The restore's own copy first, then the delete's.
    assert [h["small_change"] for h in db.list_line_history(did)] == [0, 1]


def test_merge_short_undo_round_trips():
    did, ids = _seed([("a", "A"), ("b", "B"), ("c", "C")])
    before = _texts(did)
    preview = extras.preview_merge_short(did, min_duration=5, max_gap=5, max_chars=50)
    assert preview["groups"]
    out = extras.apply_merge_short(did, ids, preview["groups"], min_duration=5, max_gap=5,
                                   max_chars=50)
    assert len(_texts(did)) < len(before)
    _undo(did, out)
    assert _texts(did) == before


def test_resplit_undo_round_trips():
    did, ids = _seed([("你好。", ""), (LONG, "x"), ("再见。", "")])
    before = _texts(did)
    out = resplit_service.resplit_long_lines(did, ids, confirm=True)
    assert out["split_lines"] == 1 and out["history_id"] and out["lines_fingerprint"]
    assert db.list_line_history(did)[0]["label"] == "before re-split"
    now = [r["id"] for r in db.load_lines(did)]
    svc.restore_version(did, out["history_id"], now, out["lines_fingerprint"])
    assert _texts(did) == before


def test_nothing_to_resplit_offers_no_undo():
    did, ids = _seed(ROWS)
    out = resplit_service.resplit_long_lines(did, ids)
    assert out["split_lines"] == 0 and "history_id" not in out


def test_undo_refused_after_a_text_edit_that_kept_the_ids():
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[0], ids, at_char=1, expected_zh="你好吗")
    line = db.load_line_objects(did)[3]
    line.en = "Edited after the split"
    db.save_lines(did, [line], fields=("en",))
    edited = _texts(did)
    with pytest.raises(ConflictError):
        _undo(did, out)
    assert _texts(did) == edited
    # the Records route (no fingerprint) still restores, as before
    _undo(did, out, fingerprint=False)
    assert len(_texts(did)) == 4


def test_undo_refused_when_the_line_set_changed():
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[0], ids, at_char=1, expected_zh="你好吗")
    newer = svc.delete_line(did, ids[3], out["line_ids"], confirm=True)
    after = _texts(did)
    with pytest.raises(ConflictError):
        svc.restore_version(did, out["history_id"], out["line_ids"], out["lines_fingerprint"])
    assert _texts(did) == after
    assert newer["history_id"] != out["history_id"]


def test_undo_over_the_api(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from api.api_config import ApiSettings
    from api.server import create_app
    client = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    did, ids = _seed(ROWS)
    base = f"/api/restructure/dramas/{did}"
    r = client.post(f"{base}/lines/{ids[0]}/split", json={
        "expected_line_ids": ids, "at_char": 1, "expected_zh": "你好吗"})
    body = r.json()
    assert r.status_code == 200 and body["history_id"] and body["lines_fingerprint"]
    url = f"{base}/history/{body['history_id']}/restore"
    stale = client.post(url, json={"expected_line_ids": body["line_ids"],
                                   "expected_fingerprint": "0" * 64})
    assert stale.status_code == 409 and "details" not in stale.json()["error"]
    piece = _new_piece(did, ids)
    lines_service.add_note(did, piece, "好", "idiom", "n")
    noted = client.post(url, json={"expected_line_ids": body["line_ids"],
                                   "expected_fingerprint": body["lines_fingerprint"]})
    assert noted.status_code == 409
    assert noted.json()["error"]["details"] == {"reason": "notes_on_removed_lines"}
    view = client.get(f"/api/review/dramas/{did}/history/{body['history_id']}").json()
    assert view["lines_with_notes_removed"] == 1
    db.delete_translation_note(db.list_translation_notes(did)[0]["id"])
    ok = client.post(url, json={"expected_line_ids": body["line_ids"],
                                "expected_fingerprint": body["lines_fingerprint"]})
    assert ok.status_code == 200 and len(ok.json()["line_ids"]) == 4


def _new_piece(did, before_ids):
    return next(r["id"] for r in db.load_lines(did) if r["id"] not in set(before_ids))


def _emotions(did):
    with contextlib.closing(db.get_conn()) as conn:
        return {r[0] for r in conn.execute("SELECT line_id FROM line_emotions WHERE drama_id = ?",
                                           (did,))}


def test_undo_refused_when_a_split_piece_got_a_note():
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    piece = _new_piece(did, ids)
    lines_service.add_note(did, piece, "好", "idiom", "A note on the new piece")
    after = _texts(did)
    with pytest.raises(ConflictError):
        _undo(did, out)
    assert _texts(did) == after
    assert [n["line_id"] for n in db.list_translation_notes(did)] == [piece]


def test_undo_refused_when_a_split_piece_got_an_emotion():
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    piece = _new_piece(did, ids)
    db.save_emotions(did, {2: {"emotion": "joy", "intensity": 0.8}},
                     id_by_idx={2: piece})
    with pytest.raises(ConflictError):
        _undo(did, out)
    assert _emotions(did) == {piece}


def test_undo_refused_when_a_resplit_piece_got_a_note():
    did, ids = _seed([("你好。", ""), (LONG, "x"), ("再见。", "")])
    out = resplit_service.resplit_long_lines(did, ids, confirm=True)
    piece = _new_piece(did, ids)
    lines_service.add_note(did, piece, "公园", "cultural", "A note on a re-split piece")
    now = [r["id"] for r in db.load_lines(did)]
    with pytest.raises(ConflictError):
        svc.restore_version(did, out["history_id"], now, out["lines_fingerprint"])
    assert [r["id"] for r in db.load_lines(did)] == now
    assert [n["line_id"] for n in db.list_translation_notes(did)] == [piece]


def test_undo_still_works_with_notes_only_on_lines_it_keeps():
    did, ids = _seed(ROWS)
    lines_service.add_note(did, ids[1], "好", "idiom", "On the line being split")
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    lines_service.add_note(did, ids[3], "再见", "cultural", "Added after the split")
    _undo(did, out)
    assert [r["id"] for r in db.load_lines(did)] == ids
    assert sorted(n["line_id"] for n in db.list_translation_notes(did)) == [ids[1], ids[3]]


@pytest.mark.parametrize("edit", [
    lambda did, lid: lines_service.patch_line(did, lid, speaker="B"),
    lambda did, lid: lines_service.patch_line(did, lid, start=0.1),
    lambda did, lid: db.save_lines(did, [dataclasses.replace(
        next(ln for ln in db.load_line_objects(did) if ln.id == lid), flag="check", flag_note="x")],
        fields=("flag", "flag_note")),
], ids=["speaker", "timing", "flag"])
def test_undo_refused_after_a_field_edit(edit):
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[0], ids, at_char=1, expected_zh="你好吗")
    edit(did, ids[0])
    after = [dict(r) for r in db.load_lines(did)]
    with pytest.raises(ConflictError):
        _undo(did, out)
    assert [dict(r) for r in db.load_lines(did)] == after


def test_a_reading_position_on_a_split_piece_does_not_block_undo():
    """A reading position only loses its line_id when its line goes (its
    line_idx still places it), so it isn't a reason to refuse."""
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    piece = _new_piece(did, ids)
    db.save_progress(did, last_line_idx=2)
    _undo(did, out)
    assert [r["id"] for r in db.load_lines(did)] == ids
    with contextlib.closing(db.get_conn()) as conn:
        assert [tuple(r) for r in conn.execute(
            "SELECT line_id, line_idx FROM reading_history WHERE drama_id = ?", (did,))] == [(None, 2)]
    assert piece not in db.load_line_ids(did)


def test_a_merge_repoints_a_reading_position_onto_the_head():
    did, ids = _seed(ROWS)
    db.save_progress(did, last_line_idx=3)
    svc.merge_lines(did, ids[2:], ids)
    with contextlib.closing(db.get_conn()) as conn:
        assert [r[0] for r in conn.execute(
            "SELECT line_id FROM reading_history WHERE drama_id = ?", (did,))] == [ids[2]]


def test_notes_refusal_carries_a_reason_and_the_records_view_counts_them():
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    piece = _new_piece(did, ids)
    from services import review_records_service
    assert review_records_service.get_line_history_snapshot(
        did, out["history_id"])["lines_with_notes_removed"] == 0
    lines_service.add_note(did, piece, "好", "idiom", "A note on the new piece")
    with pytest.raises(ConflictError) as err:
        _undo(did, out)
    assert err.value.details == {"reason": "notes_on_removed_lines"}
    assert review_records_service.get_line_history_snapshot(
        did, out["history_id"])["lines_with_notes_removed"] == 1
    # an edit refusal has no reason: only the notes refusal does
    lines_service.patch_line(did, ids[0], speaker="B")
    with pytest.raises(ConflictError) as err:
        _undo(did, out)
    assert err.value.details is None
    # Records (no fingerprint) still restores, and the note goes with its line
    svc.restore_version(did, out["history_id"], [r["id"] for r in db.load_lines(did)])
    assert [r["id"] for r in db.load_lines(did)] == ids and db.list_translation_notes(did) == []


def test_records_view_counts_only_lines_the_restore_removes():
    did, ids = _seed(ROWS)
    lines_service.add_note(did, ids[0], "你", "idiom", "On a line every snapshot keeps")
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    piece = _new_piece(did, ids)
    db.save_emotions(did, {2: {"emotion": "joy"}}, id_by_idx={2: piece})
    from services import review_records_service
    view = review_records_service.get_line_history_snapshot(did, out["history_id"])
    assert view["lines_with_notes_removed"] == 1
    with pytest.raises(ConflictError):
        _undo(did, out)


def _attached(did):
    """What hangs on the title's lines, as stored: every note and every emotion tag."""
    with contextlib.closing(db.get_conn()) as conn:
        return [[tuple(r) for r in conn.execute(query, (did,))] for query in (
            "SELECT id, line_id, term, note_type, note, created_at, typed "
            "FROM translation_notes WHERE drama_id = ? ORDER BY id",
            "SELECT id, line_id, emotion, intensity, note, created_at "
            "FROM line_emotions WHERE drama_id = ? ORDER BY id")]


def test_undo_of_a_delete_or_merge_brings_back_the_line_its_id_notes_and_tag():
    did, ids = _seed(ROWS)
    line = db.load_line_objects(did)[2]
    line.flag, line.flag_note, line.dub_filename = "check", "why", "c.wav"
    db.save_lines(did, [line], fields=("flag", "flag_note", "dub_filename"))
    lines_service.add_note(did, ids[2], "谢谢", "honorific", "n")
    db.save_translation_notes(did, [{"line_id": ids[3], "term": "再见", "note": "generated"}])
    db.save_emotions(did, {2: {"emotion": "joy"}, 3: {"emotion": "sad", "intensity": 0.8, "note": "low"}})
    rows, attached = db.load_lines(did), _attached(did)

    _undo(did, svc.delete_line(did, ids[2], ids, confirm=True))
    assert db.load_lines(did) == rows and _attached(did) == attached

    # The line merged into has no tag or note of its own for the absorbed ones to clash with...
    _undo(did, svc.merge_lines(did, ids[:3], ids))
    assert db.load_lines(did) == rows and _attached(did) == attached
    # ...and here it has.
    _undo(did, svc.merge_lines(did, ids[2:], ids))
    assert db.load_lines(did) == rows and _attached(did) == attached


def test_a_merge_keeps_both_lines_notes_on_the_same_term():
    did, ids = _seed(ROWS)
    db.save_emotions(did, {2: {"emotion": "joy"}, 3: {"emotion": "sad"}},
                     id_by_idx={2: ids[2], 3: ids[3]})
    lines_service.add_note(did, ids[1], "好", "idiom", "head")
    lines_service.add_note(did, ids[2], "好", "wordplay", "first absorbed")
    lines_service.add_note(did, ids[3], "好", "idiom", "second absorbed")
    lines_service.add_note(did, ids[3], "再见", "cultural", "absorbed, other term")
    attached = _attached(did)
    merged = svc.merge_lines(did, ids[1:], ids)
    assert _emotions(did) == {ids[1]}
    assert sorted((n["line_id"], n["term"], n["note_type"], n["note"])
                  for n in db.list_translation_notes(did)) == [
        (ids[1], "再见", "cultural", "absorbed, other term"), (ids[1], "好", "idiom", "head"),
        (ids[1], "好 (2)", "wordplay", "first absorbed"), (ids[1], "好 (3)", "idiom", "second absorbed")]
    _undo(did, merged)
    assert _attached(did) == attached


def test_a_merge_does_not_keep_the_same_note_twice():
    did, ids = _seed(ROWS)
    for lid in ids[2:]:
        lines_service.add_note(did, lid, "好", "idiom", "the same words")
        db.save_translation_notes(did, [{"line_id": lid, "term": "", "note_type": "reflection",
                                         "note": f"critique of {lid}"}])
    attached = _attached(did)
    merged = svc.merge_lines(did, ids[2:], ids)
    assert [(n["line_id"], n["term"], n["note"]) for n in db.list_translation_notes(did)] == [
        (ids[2], "好", "the same words"), (ids[2], "", f"critique of {ids[2]}")]
    _undo(did, merged)
    assert _attached(did) == attached


def test_undo_of_a_merge_keeps_what_was_typed_since():
    did, ids = _seed(ROWS)
    lines_service.add_note(did, ids[1], "很好", "idiom", "as first typed")
    merged = svc.merge_lines(did, ids[:2], ids)
    lines_service.add_note(did, ids[0], "很好", "idiom", "reworded on the merged line")
    lines_service.add_note(did, ids[0], "你", "honorific", "added on the merged line")
    _undo(did, merged)
    assert [(n["line_id"], n["term"], n["note"]) for n in db.list_translation_notes(did)] == [
        (ids[0], "你", "added on the merged line"), (ids[1], "很好", "reworded on the merged line")]


def test_a_restore_leaves_the_notes_of_a_line_that_was_here_all_along():
    did, ids = _seed(ROWS)
    kept = lines_service.add_note(did, ids[0], "你", "idiom", "before")
    gone = lines_service.add_note(did, ids[0], "好", "idiom", "deleted by hand since")
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    lines_service.add_note(did, ids[0], "你", "idiom", "after")
    lines_service.delete_note(did, gone["id"])
    _undo(did, out)
    assert [(n["id"], n["note"]) for n in db.list_translation_notes(did)] == [(kept["id"], "after")]


def test_merge_short_carries_word_timings_for_the_merged_text():
    import segment_splitting as ss
    did = db.create_drama(title_zh="D", source_language="ko")
    rows = [("안녕", 0.0, 0.5), ("하세요", 0.6, 1.0), ("저는", 5.0, 6.0)]
    db.save_lines(did, [
        Line(idx=i, start=a, end=b, zh=zh, en="x", speaker="S",
             word_timings=ss.encode_line_words(zh, [{"word": zh, "start": a, "end": b}]))
        for i, (zh, a, b) in enumerate(rows)])
    ids = [r["id"] for r in db.load_lines(did)]
    preview = extras.preview_merge_short(did, min_duration=1.2, max_gap=0.5, max_chars=50)
    extras.apply_merge_short(did, ids, preview["groups"], min_duration=1.2, max_gap=0.5,
                             max_chars=50)

    lines = db.load_line_objects(did, with_words=True)
    assert [ln.id for ln in lines] == [ids[0], ids[2]]
    assert lines[0].zh == "안녕 하세요"
    assert [w["word"] for w in ss.line_words(lines[0])] == ["안녕", "하세요"]
    assert ss.line_words(lines[1]) is not None


def test_records_restore_refuses_a_note_added_after_its_warning():
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    now = [r["id"] for r in db.load_lines(did)]
    from services import review_records_service
    warned = review_records_service.get_line_history_snapshot(did, out["history_id"])
    assert warned["lines_with_notes_removed"] == 0
    # Another tab notes the split-off line while the confirm is open.
    lines_service.add_note(did, _new_piece(did, ids), "很", "idiom", "keep me")
    with pytest.raises(ConflictError) as err:
        svc.restore_version(did, out["history_id"], now, None, warned["lines_with_notes_removed"])
    assert err.value.details == {"reason": "notes_on_removed_lines"}
    assert [r["id"] for r in db.load_lines(did)] == now and len(db.list_translation_notes(did)) == 1
    # Warned about it, the restore goes ahead (and deletes the note, as it said).
    svc.restore_version(did, out["history_id"], now, None, 1)
    assert [r["id"] for r in db.load_lines(did)] == ids


def test_records_restore_checks_notes_added_between_its_check_and_save(monkeypatch):
    did, ids = _seed(ROWS)
    out = svc.split_line(did, ids[1], ids, at_char=1, expected_zh="我很好")
    now = [r["id"] for r in db.load_lines(did)]
    piece = _new_piece(did, ids)
    real = db.save_line_history_snapshot

    def note_lands(*a, **k):
        lines_service.add_note(did, piece, "很", "idiom", "keep me")
        return real(*a, **k)
    monkeypatch.setattr(db, "save_line_history_snapshot", note_lands)
    with pytest.raises(ConflictError):
        svc.restore_version(did, out["history_id"], now, None, 0)
    assert len(db.list_translation_notes(did)) == 1


def test_a_long_line_splits_over_the_api():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from api.api_config import ApiSettings
    from api.server import create_app
    client = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    zh, en = "长" * 2500, "word " * 600
    did, ids = _seed([(zh, en)])
    r = client.post(f"/api/restructure/dramas/{did}/lines/{ids[0]}/split", json={
        "expected_line_ids": ids, "at_char": 1250, "expected_zh": zh,
        "en_at_char": 1500, "expected_en": en})
    assert r.status_code == 200 and len(r.json()["line_ids"]) == 2


def _copy_of(did, change):
    """A history copy of the title's lines whose stored rows went through `change`, as an
    imported or hand-edited library can hold them."""
    history_id = db.save_line_history_snapshot(did, db.load_line_objects(did), "copy")
    rows = db.get_line_history_snapshot(history_id)
    change(rows)
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE line_history SET snapshot_json = ? WHERE id = ?",
                     (json.dumps(rows), history_id))
        conn.commit()
    return history_id


def _restore_after_delete(did, ids, history_id):
    """Deletes the third line, then restores the copy; returns the lines' ids."""
    left = svc.delete_line(did, ids[2], ids, confirm=True)["line_ids"]
    return svc.restore_version(did, history_id, left)["line_ids"]


def test_a_restored_line_never_takes_an_id_another_line_has():
    did, ids = _seed(ROWS)
    lines_service.add_note(did, ids[2], "谢谢", "honorific", "n")
    other, other_ids = _seed(ROWS)
    lines_service.add_note(other, other_ids[0], "你", "idiom", "another title's")

    def another_titles_ids(rows):
        rows[2]["id"] = other_ids[0]
        rows[2]["attached"]["translation_notes"][0]["id"] = db.list_translation_notes(other)[0]["id"]
    history_id = _copy_of(did, another_titles_ids)
    before = db.load_lines(other), _attached(other)
    back = _restore_after_delete(did, ids, history_id)
    assert (db.load_lines(other), _attached(other)) == before
    assert back[2] not in ids + other_ids
    assert [(n["line_id"], n["note"]) for n in db.list_translation_notes(did)] == [(back[2], "n")]


@pytest.mark.parametrize("bad_id", [2 ** 62, 0, -5, "x", 3.5])
def test_a_copy_cannot_set_an_id_the_app_never_gave_out(bad_id):
    """A huge one would leave no ids for the lines saved after it."""
    did, ids = _seed(ROWS)
    lines_service.add_note(did, ids[2], "谢谢", "honorific", "n")

    def edited(rows):
        rows[2]["id"] = bad_id
        rows[2]["attached"]["translation_notes"][0]["id"] = bad_id
    history_id = _copy_of(did, edited)
    assert _restore_after_delete(did, ids, history_id) == [ids[0], ids[1], max(ids) + 1, ids[3]]
    assert [n["id"] for n in db.list_translation_notes(did)] == [2]


@pytest.mark.parametrize("attached", [
    "x", ["x"], {"translation_notes": "x"}, {"translation_notes": ["x", None]},
    {"translation_notes": [{"id": [1], "term": {"a": 1}, "note": "n"}]}, {"line_emotions": {"emotion": "joy"}},
    {"lines": [{"id": 1, "zh": "x"}]}, {"translation_notes": [{}], "line_emotions": [{"id": 3}]},
    {"translation_notes": [{"term": 5, "note": "n"}, {"term": "5", "note": 5}]},
    {"line_emotions": [{"emotion": "joy", "intensity": 10 ** 30}]}])
def test_a_damaged_copy_still_restores_its_lines(attached):
    did, ids = _seed(ROWS)
    history_id = _copy_of(did, lambda rows: rows[2].update(attached=attached))
    assert _restore_after_delete(did, ids, history_id) == ids
    assert _attached(did) == [[], []]


def test_a_note_that_was_given_a_deleted_notes_id_stays_on_its_line():
    """A whole-library restore sets the id counter back to the highest id in the backup."""
    did, ids = _seed(ROWS)
    lines_service.add_note(did, ids[2], "谢谢", "honorific", "the deleted one")
    [deleted] = db.list_translation_notes(did)
    history_id = db.save_line_history_snapshot(did, db.load_line_objects(did), "copy")
    db.delete_translation_note(deleted["id"])
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE sqlite_sequence SET seq = 0 WHERE name = 'translation_notes'")
        conn.commit()
    lines_service.add_note(did, ids[0], "你", "idiom", "written later")
    assert [n["id"] for n in db.list_translation_notes(did)] == [deleted["id"]]
    assert _restore_after_delete(did, ids, history_id) == ids
    assert [(n["line_id"], n["note"]) for n in db.list_translation_notes(did)] == [
        (ids[0], "written later"), (ids[2], "the deleted one")]


def test_a_note_a_merge_moved_goes_back_to_its_line_alone():
    did, ids = _seed(ROWS)
    for lid, note in zip(ids, ("deleted before the merge", "moved by the merge")):
        lines_service.add_note(did, lid, "好", "idiom", note)
    history_id = db.save_line_history_snapshot(did, db.load_line_objects(did), "copy")
    db.delete_translation_note(db.list_translation_notes(did)[0]["id"])
    merged = svc.merge_lines(did, ids[:2], ids)
    assert [(n["line_id"], n["term"]) for n in db.list_translation_notes(did)] == [(ids[0], "好")]
    svc.restore_version(did, history_id, merged["line_ids"])
    assert [(n["line_id"], n["note"]) for n in db.list_translation_notes(did)] == [
        (ids[1], "moved by the merge")]


def test_the_same_note_typed_and_generated_stays_a_persons_when_merged():
    did, ids = _seed(ROWS)
    db.save_translation_notes(did, [{"line_id": ids[0], "term": "好", "note_type": "idiom", "note": "same"}])
    lines_service.add_note(did, ids[1], "好", "idiom", "same")
    svc.merge_lines(did, ids[:2], ids)
    db.save_translation_notes(did, [{"line_id": ids[0], "term": "好", "note": "another run's"}])
    assert [(n["line_id"], n["term"], n["note"]) for n in db.list_translation_notes(did)] == [
        (ids[0], "好", "same")]
