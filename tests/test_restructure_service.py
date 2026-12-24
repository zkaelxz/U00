"""Tests for services/restructure_service.py + /api/restructure (Migration
Slice 45). Fully mocked: isolated_db, no real LLM, no GPU."""
import contextlib
import json
import threading

import pytest

import background_jobs
from jobs import job_launch
import db
import resegment
from core import Line
from services import drama_service, resegmentation_service, restructure_service as svc
from lib.errors import ConflictError, InvalidInputError, NotFoundError
from tests.job_helpers import wait_for_job

LONG = "我今天早上很早就起床了然后去公园跑步。" * 3  # well over the zh cap, splits at 。


@pytest.fixture(autouse=True)
def _env(isolated_db, monkeypatch):
    background_jobs.clear_all_jobs()
    # plain rules, no optional segmenter needed
    monkeypatch.setattr(resegment, "word_boundaries", lambda *a, **k: None)
    yield
    background_jobs.clear_all_jobs()


def _seed(rows=None):
    did = db.create_drama(title_zh="D")
    rows = rows or [("a", "A"), ("b", "B"), ("c", "C"), ("d", "D")]
    db.save_lines(did, [Line(idx=i, start=float(i), end=i + 1.0, zh=z, en=e, speaker="S")
                        for i, (z, e) in enumerate(rows)])
    return did, [r["id"] for r in db.load_lines(did)]


def _rows(did):
    return db.load_lines(did)


def _notes(did):
    return {n["term"]: n["line_id"] for n in db.list_translation_notes(did)}


def _emo_line_ids(did):
    with contextlib.closing(db.get_conn()) as conn:
        return {r["emotion"]: r["line_id"] for r in conn.execute(
            "SELECT emotion, line_id FROM line_emotions WHERE drama_id = ?", (did,))}


def _decorate(did, ids):
    """note + emotion + flag on c and d; note on b."""
    db.save_translation_notes(did, [
        {"line_id": ids[1], "line_idx": 1, "term": "tb", "note": "n"},
        {"line_id": ids[2], "line_idx": 2, "term": "tc", "note": "n"},
        {"line_id": ids[3], "line_idx": 3, "term": "td", "note": "n"}])
    db.save_emotions(did, {2: {"emotion": "angry"}, 3: {"emotion": "sad"}})
    lines = db.load_line_objects(did)
    lines[3].flag, lines[3].flag_note = "idiom", "x"
    db.save_lines(did, lines, fields=("flag", "flag_note"))


def _all_refs_point_to_lines(did):
    ids = {r["id"] for r in _rows(did)}
    assert set(_notes(did).values()) <= ids
    assert set(_emo_line_ids(did).values()) <= ids


def _race_a_line_edit(monkeypatch, did, line_id, en=None, note=False):
    """Runs a single-line edit (the Review page's PATCH or note route) on
    another thread between a structural write's checks and its save, the
    snapshot being the last step before the save. The edit must finish
    without waiting for the drama lock."""
    from services import lines_service
    real = db.save_line_history_snapshot
    barrier = threading.Barrier(2, timeout=5)

    def edit():
        barrier.wait()
        if note:
            lines_service.add_note(did, line_id, "公园", "cultural", "a park")
        else:
            lines_service.patch_line(did, line_id, en=en)

    def snapshot_then_race(*a, **k):
        out = real(*a, **k)
        t = threading.Thread(target=edit)
        t.start()
        barrier.wait()
        t.join(5)
        assert not t.is_alive()
        return out
    monkeypatch.setattr(db, "save_line_history_snapshot", snapshot_then_race)


class TestMergeAndUndo:
    def test_merge_refused_when_an_edit_races_the_save(self, monkeypatch):
        did, ids = _seed()
        _race_a_line_edit(monkeypatch, did, ids[1], en="typed in the window")
        with pytest.raises(ConflictError):
            svc.merge_lines(did, [ids[0], ids[1]], ids)
        rows = _rows(did)
        assert [r["id"] for r in rows] == ids and rows[1]["en"] == "typed in the window"

    def test_undo_refused_when_a_note_races_onto_a_line_it_removes(self, monkeypatch):
        did, ids = _seed([("你好吗", "Hi"), ("b", "B")])
        out = svc.split_line(did, ids[0], ids, at_char=1, expected_zh="你好吗")
        new_piece = out["line_ids"][1]
        _race_a_line_edit(monkeypatch, did, new_piece, note=True)
        with pytest.raises(ConflictError):
            svc.restore_version(did, out["history_id"], out["line_ids"],
                                out["lines_fingerprint"])
        assert [r["id"] for r in _rows(did)] == out["line_ids"]
        assert _notes(did) == {"公园": new_piece}

    def test_merge_carries_refs_and_snapshots_first(self):
        did, ids = _seed()
        _decorate(did, ids)
        out = svc.merge_lines(did, [ids[0], ids[1]], ids)
        assert out["line_ids"] == [ids[0], ids[2], ids[3]]
        rows = _rows(did)
        assert rows[0]["zh"] == "ab" and rows[0]["en"] == "A B" and rows[0]["end"] == 2.0
        assert [r["idx"] for r in rows] == [0, 1, 2]
        assert _notes(did) == {"tb": ids[0], "tc": ids[2], "td": ids[3]}
        assert db.list_line_history(did)[0]["label"] == "before merge"
        _all_refs_point_to_lines(did)

    def test_merge_clears_the_mark_its_new_english_replaces(self):
        did, ids = _seed()
        for lid in (ids[0], ids[2]):
            assert db.update_line_fields_if(did, lid, {"mark": "wrong"}, {})
        svc.merge_lines(did, [ids[0], ids[1]], ids)
        assert [(r["en"], r["mark"]) for r in _rows(did)] == [
            ("A B", None), ("C", "wrong"), ("D", None)]

    def test_restore_brings_a_mark_back_with_its_english(self):
        did, ids = _seed()
        assert db.update_line_fields_if(did, ids[2], {"mark": "wrong"}, {})
        after = svc.merge_lines(did, [ids[2], ids[3]], ids)["line_ids"]
        # The merge cleared it with the old English; marked again on the new one.
        assert db.update_line_fields_if(did, ids[2], {"mark": "wrong"}, {})
        svc.restore_version(did, db.list_line_history(did)[0]["id"], after)
        assert [(r["en"], r["mark"]) for r in _rows(did)] == [
            ("A", None), ("B", None), ("C", "wrong"), ("D", None)]

    def test_merge_then_restore_keeps_refs_on_right_lines(self):
        did, ids = _seed()
        _decorate(did, ids)
        after = svc.merge_lines(did, [ids[0], ids[1]], ids)["line_ids"]
        hist = db.list_line_history(did)[0]["id"]
        out = svc.restore_version(did, hist, after)
        rows = _rows(did)
        assert [r["zh"] for r in rows] == ["a", "b", "c", "d"]
        by_zh = {r["zh"]: r for r in rows}
        # c/d kept their ids, notes, emotions and flag -- nothing shifted by position
        assert by_zh["c"]["id"] == ids[2] and by_zh["d"]["id"] == ids[3]
        assert by_zh["d"]["flag"] == "idiom" and by_zh["c"]["flag"] is None
        assert _emo_line_ids(did) == {"angry": ids[2], "sad": ids[3]}
        # the merged-away line came back under its own id, with the note the merge had moved
        assert by_zh["b"]["id"] == ids[1]
        assert _notes(did) == {"tb": ids[1], "tc": ids[2], "td": ids[3]}
        assert out["line_ids"] == [r["id"] for r in rows]
        assert db.list_line_history(did)[0]["label"] == "before restore"
        _all_refs_point_to_lines(did)

    def test_restore_keeps_the_checked_mark_on_lines_whose_english_is_unchanged(self):
        did, ids = _seed()
        after = svc.merge_lines(did, [ids[0], ids[1]], ids)["line_ids"]
        lines = db.load_line_objects(did)
        for ln in lines:
            ln.reviewed = ln.zh in ("c", "d")
        db.save_lines(did, lines, fields=("reviewed",))
        svc.restore_version(did, db.list_line_history(did)[0]["id"], after)
        assert {r["zh"]: bool(r["reviewed"]) for r in _rows(did)} == {
            "a": False, "b": False, "c": True, "d": True}

    def test_merge_then_restore_puts_flags_and_sfx_back_on_their_lines(self):
        """Flag, flag note and SFX mark come back from the snapshot itself --
        not adopted from whichever current line now holds the same id (the
        merge moved b's flag onto a, and b's SFX mark had nowhere to go)."""
        did, ids = _seed()
        lines = db.load_line_objects(did)
        lines[1].flag, lines[1].flag_note, lines[1].sfx = "idiom", "b's note", True
        lines[3].flag, lines[3].flag_note = "name", "d's note"
        db.save_lines(did, lines, fields=("flag", "flag_note", "sfx"))
        after = svc.merge_lines(did, [ids[0], ids[1]], ids)["line_ids"]
        assert _rows(did)[0]["flag"] == "idiom"  # the merge moved b's flag onto a
        svc.restore_version(did, db.list_line_history(did)[0]["id"], after)
        by_zh = {r["zh"]: r for r in _rows(did)}
        assert (by_zh["a"]["flag"], by_zh["a"]["flag_note"], by_zh["a"]["sfx"]) == (None, "", 0)
        assert (by_zh["b"]["flag"], by_zh["b"]["flag_note"], by_zh["b"]["sfx"]) == (
            "idiom", "b's note", 1)
        assert (by_zh["d"]["flag"], by_zh["d"]["flag_note"]) == ("name", "d's note")
        assert by_zh["c"]["flag"] is None and not by_zh["c"]["sfx"]

    def test_delete_then_restore_brings_back_flag_and_sfx(self):
        did, ids = _seed()
        lines = db.load_line_objects(did)
        lines[2].flag, lines[2].flag_note, lines[2].sfx = "idiom", "c's note", True
        db.save_lines(did, lines, fields=("flag", "flag_note", "sfx"))
        after = svc.delete_line(did, ids[2], ids, confirm=True)["line_ids"]
        svc.restore_version(did, db.list_line_history(did)[0]["id"], after)
        by_zh = {r["zh"]: r for r in _rows(did)}
        assert (by_zh["c"]["flag"], by_zh["c"]["flag_note"], by_zh["c"]["sfx"]) == (
            "idiom", "c's note", 1)

    def test_restore_of_old_snapshot_without_flag_keys_keeps_current_flags(self):
        """Snapshots saved before flag/flag_note/sfx were recorded keep
        today's behaviour: a line that still exists keeps its current marks."""
        did, ids = _seed()
        snap = [{k: r[k] for k in ("id", "idx", "start", "end", "zh", "en", "speaker")}
                for r in _rows(did)]
        lines = db.load_line_objects(did)
        lines[0].flag, lines[0].flag_note, lines[0].sfx = "idiom", "n", True
        db.save_lines(did, lines, fields=("flag", "flag_note", "sfx"))
        with contextlib.closing(db.get_conn()) as conn:
            hist = conn.execute(
                "INSERT INTO line_history (drama_id, label, snapshot_json, created_at) "
                "VALUES (?, 'old', ?, '2000-01-01')", (did, json.dumps(snap))).lastrowid
            conn.commit()
        svc.restore_version(did, hist, ids)
        row = _rows(did)[0]
        assert (row["flag"], row["flag_note"], row["sfx"]) == ("idiom", "n", 1)

    def test_non_adjacent_merge_rejected(self):
        did, ids = _seed()
        with pytest.raises(InvalidInputError):
            svc.merge_lines(did, [ids[0], ids[2]], ids)
        assert len(_rows(did)) == 4 and not db.list_line_history(did)


class TestAddDeleteSplit:
    def test_add_line_inserts_after(self):
        did, ids = _seed()
        out = svc.add_line(did, ids, after_line_id=ids[1], start=1.5, end=1.8, zh="new")
        rows = _rows(did)
        assert [r["zh"] for r in rows] == ["a", "b", "new", "c", "d"]
        assert out["lines"][0]["id"] == rows[2]["id"] and out["lines"][0]["idx"] == 2
        assert [r["id"] for r in rows if r["zh"] != "new"] == ids

    def test_delete_needs_confirm_and_removes_refs(self):
        did, ids = _seed()
        _decorate(did, ids)
        with pytest.raises(InvalidInputError):
            svc.delete_line(did, ids[2], ids)
        svc.delete_line(did, ids[2], ids, confirm=True)
        assert [r["id"] for r in _rows(did)] == [ids[0], ids[1], ids[3]]
        assert "tc" not in _notes(did) and "angry" not in _emo_line_ids(did)
        assert _notes(did)["td"] == ids[3]
        assert db.list_line_history(did)[0]["label"] == "before delete line 3"

    def test_split_keeps_refs_on_first_piece(self):
        did, ids = _seed([("a", "A"), ("你好世界", "Hello world"), ("c", "C"), ("d", "D")])
        _decorate(did, ids)
        out = svc.split_line(did, ids[1], ids, at_char=2, expected_zh="你好世界",
                             at_time=1.25, en_at_char=5)
        rows = _rows(did)
        assert [r["zh"] for r in rows] == ["a", "你好", "世界", "c", "d"]
        assert rows[1]["id"] == ids[1] and rows[1]["end"] == 1.25 and rows[1]["en"] == "Hello"
        assert rows[2]["start"] == 1.25 and rows[2]["en"] == "world" and rows[2]["speaker"] == "S"
        assert _notes(did)["tb"] == ids[1]
        assert len(out["lines"]) == 2

    def test_split_trims_translation_pieces(self):
        did, ids = _seed([("你好世界", "Hello,  world")])
        svc.split_line(did, ids[0], ids, at_char=2, expected_zh="你好世界", en_at_char=7)
        rows = _rows(did)
        assert [r["en"] for r in rows] == ["Hello,", "world"]

    def test_split_stale_text_409(self):
        did, ids = _seed()
        with pytest.raises(ConflictError):
            svc.split_line(did, ids[0], ids, at_char=1, expected_zh="zz")

    def test_split_translation_changed_since_loaded_409(self):
        # en_at_char counts in the translation the client saw; another tab changed it.
        did, ids = _seed([("你好世界", "Hello, world (edited elsewhere)")])
        with pytest.raises(ConflictError):
            svc.split_line(did, ids[0], ids, at_char=2, expected_zh="你好世界", en_at_char=7,
                           expected_en="Hello,  world")
        assert len(_rows(did)) == 1
        svc.split_line(did, ids[0], ids, at_char=2, expected_zh="你好世界", en_at_char=7,
                       expected_en="Hello, world (edited elsewhere)")
        assert len(_rows(did)) == 2

    def test_a_line_longer_than_an_edit_allows_can_still_be_split(self):
        # Imports and translation runs don't cap a line at 2000 characters.
        zh, en = "长" * 2500, "word " * 600
        did, ids = _seed([(zh, en)])
        svc.split_line(did, ids[0], ids, at_char=1250, expected_zh=zh, en_at_char=1500,
                       expected_en=en)
        assert len(_rows(did)) == 2

    def test_split_cut_time_is_whole_milliseconds(self):
        did, ids = _seed([("abc", "")])
        svc.split_line(did, ids[0], ids, at_char=1, expected_zh="abc")
        rows = _rows(did)
        assert rows[0]["end"] == 0.333 and rows[1]["start"] == 0.333

    def test_split_proportional_time(self):
        did, ids = _seed([("abcd", "")])
        svc.split_line(did, ids[0], ids, at_char=1, expected_zh="abcd")
        rows = _rows(did)
        assert rows[0]["end"] == pytest.approx(0.25) and rows[1]["start"] == pytest.approx(0.25)


class TestConcurrency:
    def test_stale_ids_409_and_nothing_written(self):
        did, ids = _seed()
        for call in (lambda: svc.merge_lines(did, ids[:2], ids[:3]),
                     lambda: svc.delete_line(did, ids[0], list(reversed(ids)), confirm=True),
                     lambda: svc.add_line(did, ids + [999], start=0, end=1)):
            with pytest.raises(ConflictError):
                call()
        assert [r["id"] for r in _rows(did)] == ids and not db.list_line_history(did)

    def test_running_job_refused(self, monkeypatch):
        did, ids = _seed()
        monkeypatch.setattr(drama_service, "job_running_for_drama", lambda d: True)
        with pytest.raises(ConflictError):
            svc.delete_line(did, ids[0], ids, confirm=True)
        db.save_line_history_snapshot(did, db.load_line_objects(did), "x")
        with pytest.raises(ConflictError):
            svc.restore_version(did, db.list_line_history(did)[0]["id"], ids)
        assert len(_rows(did)) == 4

    def test_other_dramas_snapshot_is_404(self):
        did, ids = _seed()
        other, oids = _seed()
        db.save_line_history_snapshot(other, db.load_line_objects(other), "x")
        with pytest.raises(NotFoundError):
            svc.restore_version(did, db.list_line_history(other)[0]["id"], ids)

    def test_unknown_line_404(self):
        did, ids = _seed()
        with pytest.raises(NotFoundError):
            svc.delete_line(did, 99999, ids, confirm=True)



class TestResegment:
    def test_preview_is_read_only(self):
        did, ids = _seed([("a", ""), (LONG, "translated")])
        p = resegmentation_service.preview_resegmentation(did)
        assert p["source_line_ids"] == ids and p["line_count_after"] == 4
        assert p["changed"][0]["line_id"] == ids[1] and p["needs_confirm"] and p["translated"] == 1
        assert [r["id"] for r in _rows(did)] == ids and not db.list_line_history(did)

    def test_apply_job_no_orphans(self):
        did, ids = _seed([("a", "A"), (LONG, "translated"), ("c", "C"), ("d", "D")])
        _decorate(did, ids)
        with pytest.raises(InvalidInputError):
            resegmentation_service.start_resegmentation(did, ids)
        out = resegmentation_service.start_resegmentation(did, ids, confirm=True)
        job = wait_for_job(out["job_id"])
        assert job["status"] == "done", job
        rows = _rows(did)
        assert len(rows) == 6 and ids[1] not in {r["id"] for r in rows}
        assert [r["idx"] for r in rows] == list(range(6))
        assert all(r["en"] == "" for r in rows[1:4])
        assert "tb" not in _notes(did) and _notes(did)["tc"] == ids[2]
        assert {r["id"] for r in rows} >= {ids[0], ids[2], ids[3]}
        assert db.list_line_history(did)[0]["label"] == "before re-segment"
        _all_refs_point_to_lines(did)

    def test_apply_refuses_if_lines_changed_during_job(self, monkeypatch):
        did, ids = _seed([("a", ""), (LONG, "")])
        real = resegment.resegment_lines

        def slow(*a, **k):
            db.save_lines(did, db.load_line_objects(did) + [Line(idx=9, start=9, end=10, zh="x")])
            return real(*a, **k)
        monkeypatch.setattr(resegment, "resegment_lines", slow)
        job = wait_for_job(resegmentation_service.start_resegmentation(did, ids)["job_id"])
        assert job["status"] == "error"
        assert len(_rows(did)) == 3  # the other writer's line kept, nothing duplicated

    def test_apply_keeps_an_edit_to_a_line_being_split(self, monkeypatch):
        did, ids = _seed([("a", ""), (LONG, "")])
        real = resegment.resegment_lines

        def slow(*a, **k):
            lines = db.load_line_objects(did)
            lines[1].en = "typed meanwhile"
            db.save_lines(did, lines, fields=("en",))
            return real(*a, **k)
        monkeypatch.setattr(resegment, "resegment_lines", slow)
        job = wait_for_job(resegmentation_service.start_resegmentation(did, ids)["job_id"])
        # The edited line is left whole; it was the only split, so nothing is saved.
        assert job["status"] == "done", job
        assert job["result"] == {"changed": 0, "line_count": 2, "kept_your_edit": 1}
        rows = _rows(did)
        assert [r["id"] for r in rows] == ids and rows[1]["en"] == "typed meanwhile"
        assert not db.list_line_history(did)

    def test_an_edit_mid_run_keeps_that_line_whole_and_saves_the_other_splits(self, monkeypatch):
        did, ids = _seed([(LONG, ""), ("b", "B"), (LONG, "")])
        real = resegment.resegment_lines

        def slow(*a, **k):
            out = real(*a, **k)
            lines = db.load_line_objects(did)
            lines[2].en = "typed meanwhile"
            db.save_lines(did, lines, fields=("en",))
            return out
        monkeypatch.setattr(resegment, "resegment_lines", slow)
        job = wait_for_job(resegmentation_service.start_resegmentation(did, ids)["job_id"])
        assert job["status"] == "done", job
        assert job["result"]["changed"] == 1 and job["result"]["kept_your_edit"] == 1
        rows = _rows(did)
        assert len(rows) == 5 and ids[0] not in {r["id"] for r in rows}
        assert [r["zh"] for r in rows[:3]] == ["我今天早上很早就起床了然后去公园跑步。"] * 3
        assert (rows[3]["id"], rows[3]["en"]) == (ids[1], "B")
        assert (rows[4]["id"], rows[4]["zh"], rows[4]["en"]) == (ids[2], LONG, "typed meanwhile")
        assert [r["idx"] for r in rows] == list(range(5))
        assert db.list_line_history(did)[0]["label"] == "before re-segment"

    def test_a_paid_llm_split_is_saved_for_the_lines_not_edited_meanwhile(self, monkeypatch):
        unpunctuated = "我" * 60
        did, ids = _seed([(unpunctuated, ""), (unpunctuated, "")])
        calls = []

        def llm(text, engine, language, max_chars, bounds=None, usage_cb=None):
            calls.append(text)
            if len(calls) == 2:
                lines = db.load_line_objects(did)
                lines[1].en = "typed meanwhile"
                db.save_lines(did, lines, fields=("en",))
            half = len(text) // 2
            return [(0, half), (half, len(text))]
        monkeypatch.setattr(resegment, "llm_split_spans", llm)
        monkeypatch.setattr(resegmentation_service, "_build_engine",
                            lambda drama, engine, model: ("claude", object()))
        job = wait_for_job(resegmentation_service.start_resegmentation(did, ids, use_llm=True)["job_id"])
        assert job["status"] == "done", job
        assert len(calls) == 2
        rows = _rows(did)
        assert [r["zh"] for r in rows[:2]] == ["我" * 30] * 2
        assert (rows[2]["id"], rows[2]["en"]) == (ids[1], "typed meanwhile")

    def test_rules_only_needs_confirm_only_for_lines_the_rules_split(self, monkeypatch):
        did, ids = _seed([("a", ""), (LONG, "translated")])
        monkeypatch.setattr(resegment, "resegment_lines", lambda lines, *a, **k: (
            [Line(**{**vars(ln), "merged_ids": list(ln.merged_ids)}) for ln in lines], []))
        job = wait_for_job(resegmentation_service.start_resegmentation(did, ids)["job_id"])
        assert job["status"] == "done" and job["result"] == {"changed": 0}
        assert _rows(did)[1]["en"] == "translated"

    def test_an_edit_racing_the_save_is_kept(self, monkeypatch):
        """Line edits don't take the drama lock, so one can land between the
        job's final check and its save; the save must then write nothing."""
        did, ids = _seed([("a", ""), (LONG, "")])
        _race_a_line_edit(monkeypatch, did, ids[1], en="typed in the window")
        job = wait_for_job(resegmentation_service.start_resegmentation(did, ids)["job_id"])
        assert job["status"] == "error"
        rows = _rows(did)
        assert [r["id"] for r in rows] == ids and rows[1]["en"] == "typed in the window"

    def test_a_note_racing_the_save_is_kept(self, monkeypatch):
        did, ids = _seed([("a", ""), (LONG, "")])
        _race_a_line_edit(monkeypatch, did, ids[1], note=True)
        job = wait_for_job(resegmentation_service.start_resegmentation(did, ids,
                                                                confirm=True)["job_id"])
        assert job["status"] == "error"
        assert [r["id"] for r in _rows(did)] == ids and _notes(did) == {"公园": ids[1]}

    @pytest.mark.parametrize("confirm", [False, True])
    def test_apply_keeps_whole_a_line_given_a_note_mid_run(self, monkeypatch, confirm):
        did, ids = _seed([("a", ""), (LONG, "")])
        real = resegment.resegment_lines

        def slow(*a, **k):
            db.save_translation_notes(did, [{"line_id": ids[1], "line_idx": 1, "term": "t",
                                             "note": "n"}])
            return real(*a, **k)
        monkeypatch.setattr(resegment, "resegment_lines", slow)
        if confirm:
            job = wait_for_job(resegmentation_service.start_resegmentation(did, ids,
                                                                    confirm=True)["job_id"])
            assert job["status"] == "done" and job["result"]["kept_your_edit"] == 1
        else:
            # The rules split runs at the start, so the note is seen there.
            with pytest.raises(InvalidInputError):
                resegmentation_service.start_resegmentation(did, ids)
        assert [r["id"] for r in _rows(did)] == ids and _notes(did)["t"] == ids[1]
        assert not db.list_line_history(did)

    def test_duplicate_start_409(self, monkeypatch):
        did, ids = _seed([("a", ""), (LONG, "")])
        monkeypatch.setattr(job_launch, "start_job", lambda *a, **k: False)
        with pytest.raises(ConflictError):
            resegmentation_service.start_resegmentation(did, ids)


class TestApi:
    @pytest.fixture
    def client(self):
        pytest.importorskip("fastapi")
        pytest.importorskip("httpx")
        from fastapi.testclient import TestClient
        from api.api_config import ApiSettings
        from api.server import create_app
        return TestClient(create_app(ApiSettings()), raise_server_exceptions=False)

    def test_routes(self, client):
        did, ids = _seed()
        base = f"/api/restructure/dramas/{did}"
        r = client.post(f"{base}/merge", json={"line_ids": ids[:2], "expected_line_ids": ids})
        assert r.status_code == 200, r.text
        after = r.json()["line_ids"]
        assert client.post(f"{base}/merge", json={"line_ids": after[:2],
                                                  "expected_line_ids": ids}).status_code == 409
        assert client.post(f"{base}/lines/{after[0]}/delete",
                           json={"expected_line_ids": after}).status_code == 422
        hist = client.get(f"/api/review/dramas/{did}/history").json()
        assert hist[0]["label"] == "before merge"
        r = client.post(f"{base}/history/{hist[0]['id']}/restore", json={"expected_line_ids": after})
        assert r.status_code == 200 and len(r.json()["line_ids"]) == 4
        assert client.get(f"{base}/resegment/preview").status_code == 200
        assert client.post(f"{base}/merge", json={"line_ids": ids[:2], "expected_line_ids": ids,
                                                  "bogus": 1}).status_code == 422


def test_manual_merge_keeps_the_korean_space_but_not_the_chinese_one():
    did = db.create_drama(title_zh="D", source_language="ko")
    db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="안녕."),
                        Line(idx=1, start=1.0, end=2.0, zh="하세요"),
                        Line(idx=2, start=2.0, end=3.0, zh="你"),
                        Line(idx=3, start=3.0, end=4.0, zh="好")])
    ids = [r["id"] for r in db.load_lines(did)]
    svc.merge_lines(did, ids[:2], ids)
    ids = [r["id"] for r in db.load_lines(did)]
    svc.merge_lines(did, ids[1:], ids)
    assert [r["zh"] for r in db.load_lines(did)] == ["안녕. 하세요", "你好"]


def test_merge_refuses_a_line_past_the_text_cap():
    half = "x" * (svc.MAX_LINE_TEXT_CHARS // 2 + 1)
    did = db.create_drama(title_zh="D", source_language="zh")
    db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh=half),
                        Line(idx=1, start=1.0, end=2.0, zh=half)])
    ids = [r["id"] for r in db.load_lines(did)]
    with pytest.raises(InvalidInputError):
        svc.merge_lines(did, ids, ids)


class TestUntranslatedAfterStructuralWrite:
    """A title marked 'translated' must leave that status when a write leaves a
    line with source text and no English, and the counts must see the line."""

    def _translated(self):
        did, ids = _seed()
        db.update_drama(did, status="translated")
        return did, ids

    def test_added_untranslated_line_is_counted_and_reopens_status(self):
        from services import review_lines_service, workflow_service
        did, ids = self._translated()
        svc.add_line(did, ids, after_line_id=ids[1], start=1.5, end=1.8, zh="new")
        assert review_lines_service.list_review_lines(did)["untranslated_count"] == 1
        assert workflow_service.get_drama_progress(did)["untranslated_count"] == 1
        assert db.get_drama(did)["status"] == "aligned"

    def test_blank_source_line_does_not_reopen_status(self):
        did, ids = self._translated()
        svc.add_line(did, ids, after_line_id=ids[1], start=1.5, end=1.8, zh="")
        assert db.get_drama(did)["status"] == "translated"

    def test_dubbed_status_is_left_alone(self):
        did, ids = _seed()
        db.update_drama(did, status="dubbed")
        svc.add_line(did, ids, start=1.5, end=1.8, zh="new")
        assert db.get_drama(did)["status"] == "dubbed"

    def test_blanking_english_or_filling_source_reopens_status(self):
        from services import lines_service
        did, ids = self._translated()
        lines_service.patch_line(did, ids[0], en="")
        assert db.get_drama(did)["status"] == "aligned"
        lines_service.patch_line(did, ids[0], en="A")
        assert db.get_drama(did)["status"] == "translated"
        blank = svc.add_line(did, ids, start=9, end=10, zh="")["lines"][0]["id"]
        assert db.get_drama(did)["status"] == "translated"
        lines_service.patch_line(did, blank, zh="later")
        assert db.get_drama(did)["status"] == "aligned"


def test_an_emotion_tag_added_mid_write_to_a_removed_line_refuses_the_write():
    did, ids = _seed()

    def build(work):
        # The tag lands after the lines were read, before the write.
        db.save_emotions(did, {3: {"emotion": "angry", "intensity": 0.9, "note": ""}})
        return work[:3], work[:3]

    with pytest.raises(ConflictError):
        svc.structural_write(did, ids, "drop d", build, keep_new_notes=True)
    assert len(_rows(did)) == 4
    assert 3 in db.load_emotions(did)


def test_a_background_resegment_refuses_a_tag_added_mid_run_with_no_orphan_snapshot():
    did, ids = _seed([("我今天早上很早就起床了然后去公园跑步。" * 3, "x"), ("b", "B")])
    lines = db.load_line_objects(did)
    guard = resegmentation_service._apply_guard(did, lines)
    db.save_emotions(did, {0: {"emotion": "angry", "intensity": 0.9, "note": ""}})
    halves = [Line(idx=0, start=0.0, end=0.5, zh="a", en=""), Line(idx=1, start=0.5, end=1.0, zh="b", en="")]
    with pytest.raises(RuntimeError, match="emotion tag"):
        resegmentation_service._apply_resegmented(did, halves + lines[1:], {lines[0].id: 2}, guard)
    assert db.list_line_history(did) == []
    assert len(_rows(did)) == 2
