"""A title whose every line has a translation must not stay at "aligned"."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bulk import bulk_providers as bp
from bulk import bulk_poll
import translation_finish
from core import Line
from services import lines_service


def _two_line_drama(db, status="aligned", en=("done", "")):
    did = db.create_drama(title_en="T", status=status)
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="一", en=en[0]),
                        Line(idx=1, start=1, end=2, zh="二", en=en[1])])
    return did


def _status(db, did):
    return db.get_drama(did)["status"]


def test_typing_the_last_missing_translation_marks_translated(isolated_db):
    did = _two_line_drama(isolated_db)
    last = isolated_db.load_lines(did)[1]["id"]
    lines_service.patch_line(did, last, en="two")
    assert _status(isolated_db, did) == "translated"


def test_typing_a_non_final_translation_leaves_aligned(isolated_db):
    did = _two_line_drama(isolated_db, en=("", ""))
    first = isolated_db.load_lines(did)[0]["id"]
    lines_service.patch_line(did, first, en="one")
    assert _status(isolated_db, did) == "aligned"


@pytest.mark.parametrize("status", ["dubbed", "exported", "not started"])
def test_other_statuses_are_never_touched(isolated_db, status):
    did = _two_line_drama(isolated_db, status=status)
    last = isolated_db.load_lines(did)[1]["id"]
    lines_service.patch_line(did, last, en="two")
    assert _status(isolated_db, did) == status


def test_tm_suggestion_filling_the_last_line_marks_translated(isolated_db):
    did = _two_line_drama(isolated_db)
    last = isolated_db.load_lines(did)[1]["id"]
    # Accepting a TM entry writes through update_line_fields_if.
    # Accepting a TM entry (lines_service.accept_tm_suggestion) is a CAS write
    assert isolated_db.update_line_fields_if(did, last, {"en": "two"}, {"en": ""})
    assert translation_finish.mark_translated_if_complete(did)
    assert _status(isolated_db, did) == "translated"


class TestStartupRepair:
    def test_fixes_only_aligned_titles_with_every_line_translated(self, isolated_db):
        stuck = _two_line_drama(isolated_db, en=("a", "b"))
        partial = _two_line_drama(isolated_db)
        empty = isolated_db.create_drama(title_en="E", status="aligned")
        dubbed = _two_line_drama(isolated_db, status="dubbed", en=("a", "b"))
        assert translation_finish.repair_stale_aligned_statuses() == 1
        assert _status(isolated_db, stuck) == "translated"
        assert _status(isolated_db, partial) == "aligned"
        assert _status(isolated_db, empty) == "aligned"
        assert _status(isolated_db, dubbed) == "dubbed"
        assert translation_finish.repair_stale_aligned_statuses() == 0   # idempotent


    def test_a_title_with_a_blank_english_line_is_left_alone(self, isolated_db):
        did = _two_line_drama(isolated_db, en=("a", "  "))
        assert translation_finish.repair_stale_aligned_statuses() == 0
        assert _status(isolated_db, did) == "aligned"


class TestBulkApplyWithNothingNewlyApplied:
    def test_all_lines_typed_meanwhile_still_marks_translated(self, isolated_db):
        from tests.test_bulk_translate import (_answer_every_request, _claude_engine, _drama,
                                               _submit)
        engine = _claude_engine()
        did = _drama(isolated_db, n=3)
        bulk_id = _submit(isolated_db, did, engine)
        lines = isolated_db.load_line_objects(did)
        for ln in lines:
            ln.en = "My own wording."
        isolated_db.save_lines(did, lines, fields=("en",))

        batches = engine.client.messages.batches
        _answer_every_request(batches)
        batches.status = "ended"
        bulk_poll.check_once(bulk_id, bp.make_provider("claude", engine))

        assert isolated_db.get_bulk_job(bulk_id)["result_summary"]["applied"] == 0
        assert _status(isolated_db, did) == "translated"


def test_retranscribe_then_full_finish_run_marks_translated(isolated_db):
    """The reported sequence: the run's own finish step already handles it."""
    from types import SimpleNamespace as NS
    did = _two_line_drama(isolated_db, en=("", ""))
    lines = isolated_db.load_line_objects(did)
    for ln in lines:
        ln.en = "x"
    isolated_db.save_lines(did, lines, fields=("en",))
    translation_finish.finish_translation_run(did, lines, NS(model="fake"), "claude", "audio_drama",
                              glossary_terms=[], errors=[], enforce_ids={ln.id for ln in lines})
    assert _status(isolated_db, did) == "translated"


def test_finish_run_logs_how_long_each_step_took(isolated_db):
    """The job's Finish stage is one number; the log says which step made it long."""
    import applog
    from types import SimpleNamespace as NS
    did = _two_line_drama(isolated_db, en=("", ""))
    lines = isolated_db.load_line_objects(did)
    for ln in lines:
        ln.en = "x"
    isolated_db.save_lines(did, lines, fields=("en",))
    translation_finish.finish_translation_run(did, lines, NS(model="fake"), "claude", "audio_drama",
                              glossary_terms=[], errors=[], enforce_ids={ln.id for ln in lines})
    for handler in applog.get_logger().handlers:
        handler.flush()
    with open(os.path.join(isolated_db.LIBRARY_DIR, "logs", "app.log"), encoding="utf-8") as f:
        log = f.read()
    assert f"finish step translation version for title {did}" in log
    assert f"finish step review flags for title {did}" in log


@pytest.mark.parametrize("status", ["dubbed", "exported"])
def test_a_finished_translation_run_never_moves_a_later_stage_back(isolated_db, status):
    from types import SimpleNamespace as NS
    did = _two_line_drama(isolated_db, status=status, en=("a", "b"))
    lines = isolated_db.load_line_objects(did)
    translation_finish.finish_translation_run(did, lines, NS(model="fake"), "claude", "audio_drama",
                              glossary_terms=[], errors=[], enforce_ids={ln.id for ln in lines})
    assert _status(isolated_db, did) == status


@pytest.mark.parametrize("status,expected", [("dubbed", False), ("exported", False),
                                             ("aligned", True), ("translated", True)])
def test_only_earlier_stages_may_become_translated(isolated_db, status, expected):
    did = _two_line_drama(isolated_db, status=status, en=("a", "b"))
    assert translation_finish.set_translated_if_complete(did) is expected
    assert _status(isolated_db, did) == ("translated" if expected else status)


def test_a_status_read_as_null_matches_nothing(isolated_db):
    did = _two_line_drama(isolated_db, status="aligned", en=("a", "b"))
    assert isolated_db.set_status_if(did, None, "exported") is False
    assert _status(isolated_db, did) == "aligned"


def test_a_full_width_space_counts_as_a_blank_translation(isolated_db):
    did = _two_line_drama(isolated_db, status="aligned", en=("a", "\u3000"))
    assert translation_finish.untranslated_line_count(did) == 1
    assert translation_finish.set_translated_if_complete(did) is False
    assert _status(isolated_db, did) == "aligned"


def test_bulk_apply_leaves_a_dubbed_title_dubbed(isolated_db):
    from tests.test_bulk_translate import _answer_every_request, _claude_engine, _drama, _submit
    engine = _claude_engine()
    did = _drama(isolated_db, n=3)
    bulk_id = _submit(isolated_db, did, engine)
    isolated_db.update_drama(did, status="dubbed")
    batches = engine.client.messages.batches
    _answer_every_request(batches)
    batches.status = "ended"
    bulk_poll.check_once(bulk_id, bp.make_provider("claude", engine))
    assert isolated_db.get_bulk_job(bulk_id)["result_summary"]["applied"] > 0
    assert _status(isolated_db, did) == "dubbed"


def _land_before_status_write(monkeypatch, db, new_status, competing_write):
    """Runs `competing_write` once, just before the first write that would set the
    status to `new_status`: the last moment a check made in a separate statement could
    still be stale. Covers both a plain update_drama and a set_status_if."""
    real_update, real_set_if = db.update_drama, db.set_status_if
    fired = []

    def land_once(drama_id):
        if not fired:
            fired.append(1)
            competing_write(drama_id)

    def update(drama_id, **fields):
        if fields.get("status") == new_status or (new_status == "translated" and "translation_engine" in fields):
            land_once(drama_id)
        return real_update(drama_id, **fields)

    def set_if(drama_id, expected, new, **kwargs):
        if new == new_status:
            land_once(drama_id)
        return real_set_if(drama_id, expected, new, **kwargs)

    monkeypatch.setattr(db, "update_drama", update)
    monkeypatch.setattr(db, "set_status_if", set_if)
    return fired


def test_bulk_apply_does_not_undo_a_dub_landing_between_check_and_write(isolated_db, monkeypatch):
    from tests.test_bulk_translate import _answer_every_request, _claude_engine, _drama, _submit
    engine = _claude_engine()
    did = _drama(isolated_db, n=3)
    bulk_id = _submit(isolated_db, did, engine)
    real_update = isolated_db.update_drama
    fired = _land_before_status_write(monkeypatch, isolated_db, "translated",
                                      lambda drama_id: real_update(drama_id, status="dubbed"))
    batches = engine.client.messages.batches
    _answer_every_request(batches)
    batches.status = "ended"
    bulk_poll.check_once(bulk_id, bp.make_provider("claude", engine))
    assert isolated_db.get_bulk_job(bulk_id)["result_summary"]["applied"] > 0
    assert fired
    assert _status(isolated_db, did) == "dubbed"


# A later stage ("dubbed", "exported") must never go back, so a dub or export landing
# between the translate finish's check and its status write must stand.
@pytest.mark.parametrize("landing", ["dubbed", "exported"])
def test_translate_finish_does_not_undo_a_later_stage_landing_between_check_and_write(isolated_db, monkeypatch, landing):
    from types import SimpleNamespace as NS
    from services import export_service
    did = _two_line_drama(isolated_db, status="aligned", en=("a", ""))
    lines = isolated_db.load_line_objects(did)
    lines[1].en = "b"
    isolated_db.save_lines(did, lines, fields=("en",))
    real_update = isolated_db.update_drama

    def stage_lands(drama_id):
        if landing == "dubbed":
            real_update(drama_id, status="dubbed")   # as a dub apply landing
        else:
            assert export_service.mark_exported_if_complete(drama_id, "en")

    fired = _land_before_status_write(monkeypatch, isolated_db, "translated", stage_lands)
    translation_finish.finish_translation_run(did, lines, NS(model="fake"), "claude", "audio_drama",
                                              glossary_terms=[], errors=[], enforce_ids={ln.id for ln in lines})
    assert fired
    assert _status(isolated_db, did) == landing
    assert isolated_db.get_drama(did)["translation_engine"] == "claude"


# "exported" is later than "dubbed" and must not go back, so an export landing between
# the dub apply's check and its status write must stand.
def test_dub_apply_does_not_undo_an_export_landing_between_check_and_write(isolated_db, monkeypatch):
    from services import export_service, listen_service
    did = _two_line_drama(isolated_db, status="translated", en=("a", "b"))
    lines = isolated_db.load_line_objects(did)
    for ln in lines:
        ln.dub_filename = f"clip{ln.id}.wav"
    fired = _land_before_status_write(
        monkeypatch, isolated_db, "dubbed",
        lambda drama_id: export_service.mark_exported_if_complete(drama_id, "en") or pytest.fail("export refused"))
    listen_service.apply_narration_result(did, {"lines": lines, "errors": []})
    assert fired
    assert _status(isolated_db, did) == "exported"


def test_dub_apply_marks_a_translated_title_dubbed(isolated_db):
    from services import listen_service
    did = _two_line_drama(isolated_db, status="translated", en=("a", "b"))
    lines = isolated_db.load_line_objects(did)
    for ln in lines:
        ln.dub_filename = f"clip{ln.id}.wav"
    listen_service.apply_narration_result(did, {"lines": lines, "errors": []})
    assert _status(isolated_db, did) == "dubbed"


# A blanking edit whose own status sync runs between the promotion's count and its
# write sees "aligned" and does nothing, so the write itself must see the blank.
def test_blanking_edit_between_count_and_promotion_does_not_leave_translated_with_a_blank(isolated_db, monkeypatch):
    did = _two_line_drama(isolated_db, status="aligned", en=("a", "b"))
    last = isolated_db.load_lines(did)[1]["id"]
    fired = _land_before_status_write(
        monkeypatch, isolated_db, "translated",
        lambda drama_id: lines_service.patch_line(drama_id, last, en=""))   # runs its own status sync
    translation_finish.mark_translated_if_complete(did)
    assert fired
    assert translation_finish.untranslated_line_count(did) == 1
    assert _status(isolated_db, did) == "aligned"
