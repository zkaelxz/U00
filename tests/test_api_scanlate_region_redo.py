"""POST /api/scanlate/dramas/{id}/pages/{page}/regions/{region}/redo: OCR, engine and render are faked."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("PIL")

import db
from scanlate import scanlate
from scanlate import scanlate_translate
from engine_backends import llm_tasks
from lib.errors import ConflictError
from services import scanlate_pages_service as pages_svc
from services import scanlate_render_service as render_svc
from services import scanlate_run_service as run_svc
from tests.test_api_comic_region_edit import _page, client  # noqa: F401


class Spy:
    def __init__(self):
        self.ocr, self.translated, self.kinds, self.renders = [], [], [], []


@pytest.fixture
def spy(monkeypatch):
    s = Spy()
    monkeypatch.setattr(run_svc, "_require_opencv", lambda: None)
    monkeypatch.setattr(run_svc, "_require_ocr_backend", lambda d: None)
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: object())
    monkeypatch.setattr(llm_tasks, "bound_batches", lambda e: e)
    monkeypatch.setattr(run_svc, "_predecessor_context", lambda d, p: "")

    def ocr(path, box, lang, **kw):
        s.ocr.append(box["id"])
        return s.read_text

    def translate(texts, engine, meta, **kw):
        s.translated.append(dict(texts))
        s.kinds.append(kw.get("kinds_by_id"))
        return ({k: f"EN:{v}" for k, v in texts.items()}, "ctx") if s.answer else (None, "")

    s.read_text, s.answer = "新的字", True
    monkeypatch.setattr(scanlate, "ocr_box_region", ocr)
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id", translate)
    monkeypatch.setattr(render_svc, "start_render", lambda d, p=None: s.renders.append(p) or {"job_id": "x"})
    return s


def _redo(client, did, pid, rid, rev, **body):
    return client.post(f"/api/scanlate/dramas/{did}/pages/{pid}/regions/{rid}/redo",
                       json={"expected_rev": rev, **body})


def _rev(pid):
    return int(db.get_page(pid).get("rev") or 0)


def test_both_reads_translates_saves_and_renders_only_that_region(client, spy):
    did, pid, (r1, r2) = _page()
    other_before = next(b for b in db.load_bubbles(pid) if b["id"] == r2)["translated_text"]
    r = _redo(client, did, pid, r1, _rev(pid))
    assert r.status_code == 200, r.text
    regions = {x["id"]: x for x in r.json()["regions"]}
    assert regions[r1]["translated_text"] == "EN:新的字" and regions[r2]["translated_text"] == other_before
    assert spy.ocr == [r1] and spy.translated == [{str(r1): "新的字"}] and spy.renders == [pid]
    assert next(b for b in db.load_bubbles(pid) if b["id"] == r1)["source_text"] == "新的字"
    assert r.json()["rev"] == _rev(pid) and r.json()["undo_depth"] >= 1


def test_the_translation_is_told_what_kind_of_text_the_box_holds(client, spy):
    did, pid, (r1, _r2) = _page()
    assert db.update_bubble_fields(r1, {"kind": "sign"})
    assert _redo(client, did, pid, r1, _rev(pid)).status_code == 200
    assert spy.kinds == [{str(r1): "sign"}]


def test_translate_mode_keeps_the_stored_source_and_skips_ocr(client, spy):
    did, pid, (r1, _r2) = _page()
    r = _redo(client, did, pid, r1, _rev(pid), mode="translate")
    assert r.status_code == 200 and spy.ocr == []
    assert spy.translated == [{str(r1): "你好"}]


def test_a_box_left_as_drawn_is_turned_on_by_translating_it(client, spy):
    did, pid, (r1, _r2) = _page()
    assert db.update_bubble_fields(r1, {"skip": True})
    r = _redo(client, did, pid, r1, _rev(pid), mode="translate")
    assert next(x for x in r.json()["regions"] if x["id"] == r1)["skip"] is False


def test_stale_rev_is_409_and_nothing_runs(client, spy):
    did, pid, (r1, _r2) = _page()
    r = _redo(client, did, pid, r1, _rev(pid) + 5)
    assert r.status_code == 409 and spy.ocr == [] and spy.translated == []


def test_unreadable_box_is_422_and_changes_nothing(client, spy):
    did, pid, (r1, _r2) = _page()
    spy.read_text = "  "
    before = db.load_bubbles(pid)
    assert _redo(client, did, pid, r1, _rev(pid)).status_code == 422
    assert db.load_bubbles(pid) == before and spy.translated == []


def test_unmatched_translation_is_503_and_changes_nothing(client, spy):
    did, pid, (r1, _r2) = _page()
    spy.answer = False
    before = db.load_bubbles(pid)
    assert _redo(client, did, pid, r1, _rev(pid)).status_code == 503
    assert db.load_bubbles(pid) == before and spy.renders == []


def test_running_job_is_409(client, spy, monkeypatch):
    did, pid, (r1, _r2) = _page()
    monkeypatch.setattr(pages_svc, "job_busy", lambda d: True)
    assert _redo(client, did, pid, r1, _rev(pid)).status_code == 409


def test_a_render_that_loses_the_race_still_saves_the_text(client, spy, monkeypatch):
    did, pid, (r1, _r2) = _page()

    def busy(d, p=None):
        raise ConflictError("busy")
    monkeypatch.setattr(render_svc, "start_render", busy)
    assert _redo(client, did, pid, r1, _rev(pid)).status_code == 200


def test_a_spent_monthly_cap_refuses_before_any_work(client, spy, monkeypatch):
    from services import settings_service
    did, pid, (rid, *_rest) = _page()
    monkeypatch.setattr(settings_service, "get_monthly_cap_usd", lambda *a, **k: 1.0)
    db.log_usage(None, "claude", "claude-sonnet-5-5", "earlier", 1, 1, 1.0)
    r = _redo(client, did, pid, rid, _rev(pid), engine="claude")
    assert r.status_code == 400 and "cap" in r.text
    assert spy.ocr == spy.translated == spy.renders == []


def test_unknown_region_is_404(client, spy):
    did, pid, _ids = _page()
    assert _redo(client, did, pid, 99999, _rev(pid)).status_code == 404


def test_a_box_redo_spells_names_the_way_the_titles_runs_learned(client, spy, monkeypatch):
    import json
    import os
    did, pid, (r1, _r2) = _page()
    with open(os.path.join(db.drama_dir(did), "title_memory.json"), "w", encoding="utf-8") as fh:
        json.dump({"names": {"ミラ": "Mira"}, "cast": {"Mira": {"she": 2}}}, fh)
    seen = []

    def translate(texts, engine, meta, **kw):
        seen.append(kw["character_notes"])
        return {k: "EN" for k in texts}, ""
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id", translate)
    assert _redo(client, did, pid, r1, _rev(pid)).status_code == 200
    assert "ミラ → Mira" in seen[0] and "Mira: she" in seen[0]
    memory_after = json.load(open(os.path.join(db.drama_dir(did), "title_memory.json"), encoding="utf-8"))
    assert memory_after["names"] == {"ミラ": "Mira"}      # a redo reads the memory, never writes it


def test_translate_again_after_correcting_the_original_sends_the_corrected_text(client, spy):
    sid = db.create_series("Fix series")
    did, pid, (r1, _r2) = _page(series_id=sid)
    patched = client.patch(f"/api/scanlate/dramas/{did}/pages/{pid}/regions/{r1}",
                           json={"expected_rev": _rev(pid), "changes": {"source_text": "您好"}})
    assert patched.status_code == 200, patched.text
    r = _redo(client, did, pid, r1, _rev(pid), mode="translate")
    assert r.status_code == 200 and spy.ocr == []
    assert spy.translated == [{str(r1): "您好"}]
    assert next(b for b in db.load_bubbles(pid) if b["id"] == r1)["translated_text"] == "EN:您好"
    assert db.list_translation_memory(sid) == []


def test_a_box_redo_applies_the_series_word_replacements(client, spy, monkeypatch):
    sid = db.create_series("Swaps")
    db.save_word_replacement(sid, "Mira", "Myra")
    did, pid, (r1, _r2) = _page(series_id=sid)
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id",
                        lambda texts, engine, meta, **kw: ({k: "Mira is here." for k in texts}, ""))
    assert _redo(client, did, pid, r1, _rev(pid)).status_code == 200
    assert next(b for b in db.load_bubbles(pid) if b["id"] == r1)["translated_text"] == "Myra is here."
