"""
Tests for api/routers/review_extras_routes.py + services/review_extras_service.py
(inventory R46, R37, R35, R03): merge short adjacent lines (preview/apply),
learn my style (mocked LLM), SenseVoice tagging (mocked model) and the
burned-subtitle preview clip (mocked ffmpeg). TestClient against an
`isolated_db` library -- no network, GPU, model or ffmpeg.
"""

import whisper_models
import json
import os
import subprocess

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from translate import adaptive_style
import background_jobs
import db
from api.api_config import ApiSettings
from api.server import create_app
from core import Line
from services import review_extras_service as svc
from tests.job_helpers import wait_for_job

BASE = "/api/review-extras/dramas"


def _error(resp, status, code):
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code
    return resp.json()["error"]["message"]



def _snapshot(did):
    return [(ln.id, ln.idx, ln.start, ln.end, ln.zh, ln.en) for ln in db.load_line_objects(did)]


# ---------------------------------------------------------------------------
# R46: merge short adjacent lines
# ---------------------------------------------------------------------------

def _mergeable():
    """Lines 0+1 merge (short, same speaker, close); line 2 stays."""
    did = db.create_drama(title_en="M", source_language="zh")
    db.save_lines(did, [Line(idx=0, start=0.0, end=0.5, zh="你", en="You"),
                        Line(idx=1, start=0.6, end=1.0, zh="好", en="good"),
                        Line(idx=2, start=5.0, end=9.0, zh="再见了朋友", en="Goodbye, friend")])
    return did, [ln.id for ln in db.load_line_objects(did)]


class TestMergeShort:
    def test_preview_is_read_only(self, client):
        did, ids = _mergeable()
        before = _snapshot(did)
        r = client.get(f"{BASE}/{did}/merge-short/preview")
        assert r.status_code == 200, r.text
        p = r.json()
        assert p["source_line_ids"] == ids
        assert (p["line_count_before"], p["line_count_after"]) == (3, 2)
        assert p["groups"] == [[ids[0], ids[1]]]
        m = p["merges"][0]
        assert (m["line_id"], m["idx"], m["zh"], m["en"]) == (ids[0], 0, "你好", "You good")
        assert p["options"] == {"min_duration": 1.2, "max_gap": 0.5, "max_chars": 80}
        assert _snapshot(did) == before and db.list_line_history(did) == []

    def test_preview_does_not_mutate_loaded_lines(self, isolated_db, monkeypatch):
        did, _ = _mergeable()
        loaded = db.load_line_objects(did)
        monkeypatch.setattr(svc.db, "load_line_objects", lambda _d: loaded)
        svc.preview_merge_short(did)
        assert [(ln.zh, ln.idx, ln.end, ln.merged_ids) for ln in loaded] == [
            ("你", 0, 0.5, []), ("好", 1, 1.0, []), ("再见了朋友", 2, 9.0, [])]

    def test_options_change_the_plan_and_are_bounded(self, client):
        did, _ = _mergeable()
        p = client.get(f"{BASE}/{did}/merge-short/preview?max_gap=0.05").json()
        assert p["groups"] == [] and p["line_count_after"] == 3
        _error(client.get(f"{BASE}/{did}/merge-short/preview?max_chars=5"), 422, "validation_error")
        _error(client.get(f"{BASE}/{did}/merge-short/preview?min_duration=0"), 422,
               "validation_error")

    def test_apply_merges_snapshots_and_can_be_restored(self, client):
        did, ids = _mergeable()
        db.save_translation_notes(did, [{"line_idx": 1, "term": "T", "note_type": "cultural",
                                         "note": "on the second line"}])
        p = client.get(f"{BASE}/{did}/merge-short/preview").json()
        r = client.post(f"{BASE}/{did}/merge-short/apply",
                        json={"expected_line_ids": p["source_line_ids"],
                              "expected_groups": p["groups"]})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["line_ids"] == [ids[0], ids[2]] and body["merged_groups"] == 1
        assert [ln.zh for ln in db.load_line_objects(did)] == ["你好", "再见了朋友"]
        # the merged-away line's note moved onto the line it merged into
        assert [n["line_id"] for n in db.list_translation_notes(did)] == [ids[0]]
        hist = db.list_line_history(did)
        assert [h["label"] for h in hist] == ["before merge"]
        restored = client.post(f"/api/restructure/dramas/{did}/history/{hist[0]['id']}/restore",
                               json={"expected_line_ids": body["line_ids"]})
        assert restored.status_code == 200, restored.text
        assert [ln.zh for ln in db.load_line_objects(did)] == ["你", "好", "再见了朋友"]

    def test_apply_refuses_stale_line_ids(self, client):
        did, ids = _mergeable()
        p = client.get(f"{BASE}/{did}/merge-short/preview").json()
        lines = db.load_line_objects(did)
        lines.append(Line(idx=3, start=10.0, end=11.0, zh="新", en="new"))
        db.save_lines(did, lines)
        before = _snapshot(did)
        _error(client.post(f"{BASE}/{did}/merge-short/apply",
                           json={"expected_line_ids": p["source_line_ids"],
                                 "expected_groups": p["groups"]}), 409, "conflict")
        assert _snapshot(did) == before and db.list_line_history(did) == []

    def test_apply_refuses_when_the_plan_changed(self, client):
        did, ids = _mergeable()
        p = client.get(f"{BASE}/{did}/merge-short/preview").json()
        lines = db.load_line_objects(did)
        lines[1].start, lines[1].end = 3.0, 3.5   # same ids, no longer mergeable
        db.save_lines(did, lines)
        before = _snapshot(did)
        msg = _error(client.post(f"{BASE}/{did}/merge-short/apply",
                                 json={"expected_line_ids": p["source_line_ids"],
                                       "expected_groups": p["groups"]}), 409, "conflict")
        assert "preview again" in msg
        assert _snapshot(did) == before and db.list_line_history(did) == []

    def test_apply_refused_while_a_job_runs(self, client, monkeypatch):
        from services import drama_service
        did, ids = _mergeable()
        p = client.get(f"{BASE}/{did}/merge-short/preview").json()
        monkeypatch.setattr(drama_service, "job_running_for_drama", lambda _d: True)
        before = _snapshot(did)
        _error(client.post(f"{BASE}/{did}/merge-short/apply",
                           json={"expected_line_ids": ids, "expected_groups": p["groups"]}),
               409, "conflict")
        assert _snapshot(did) == before

    def test_apply_with_nothing_to_merge_is_refused(self, client):
        did, ids = _mergeable()
        _error(client.post(f"{BASE}/{did}/merge-short/apply",
                           json={"expected_line_ids": ids, "expected_groups": []}),
               422, "validation_error")

    def test_unknown_drama(self, client):
        _error(client.get(f"{BASE}/999/merge-short/preview"), 404, "not_found")


# ---------------------------------------------------------------------------
# English cleanup: deterministic fix of common errors
# ---------------------------------------------------------------------------

def _messy(**drama):
    did = db.create_drama(title_en="C", source_language="zh", **drama)
    db.save_lines(did, [
        Line(idx=0, start=0, end=1, zh="一", en="hello  , i think so", speaker="Ann", flag="check",
             flag_note="why"),
        Line(idx=1, start=1, end=2, zh="二", en="Already fine."),
        Line(idx=2, start=2, end=3, zh="三", en="Go to the the store!!"),
        Line(idx=3, start=3, end=4, zh="四", en="你好  ,i"),
    ])
    return did, [ln.id for ln in db.load_line_objects(did)]


class TestEnCleanup:
    def test_preview_counts_rules_caps_nothing_and_writes_nothing(self, client):
        did, ids = _messy()
        before = _snapshot(did)
        r = client.get(f"{BASE}/{did}/en-cleanup/preview")
        assert r.status_code == 200, r.text
        p = r.json()
        assert (p["lines_scanned"], p["lines_changed"], p["truncated"]) == (4, 2, False)
        assert {x["rule"]: x["lines"] for x in p["rules"]} == {
            "extra_space": 1, "space_before_punctuation": 1, "pronoun_i": 1, "doubled_word": 1}
        assert [(c["line_id"], c["before"], c["after"]) for c in p["changes"]] == [
            (ids[0], "hello  , i think so", "hello, I think so"),
            (ids[2], "Go to the the store!!", "Go to the store!!")]
        assert _snapshot(did) == before and db.list_line_history(did) == []

    def test_preview_list_is_capped_but_counts_are_not(self, client, monkeypatch):
        monkeypatch.setattr(svc, "CLEANUP_PREVIEW_CAP", 1)
        did, _ = _messy()
        p = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        assert p["lines_changed"] == 2 and len(p["changes"]) == 1 and p["truncated"] is True

    def test_apply_writes_only_en_snapshots_first_and_can_be_restored(self, client):
        did, ids = _messy()
        p = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        r = client.post(f"{BASE}/{did}/en-cleanup/apply", json={"expected_plan_hash": p["plan_hash"]})
        assert r.status_code == 200, r.text
        assert (r.json()["applied"], r.json()["stale"]) == (2, 0)
        after = db.load_line_objects(did)
        assert [ln.en for ln in after] == ["hello, I think so", "Already fine.",
                                           "Go to the store!!", "你好  ,i"]
        assert (after[0].speaker, after[0].flag, after[0].flag_note, after[0].zh) == (
            "Ann", "check", "why", "一")
        hist = db.list_line_history(did)
        assert [h["label"] for h in hist] == ["before English cleanup"]
        assert r.json()["history_id"] == hist[0]["id"]
        assert client.post(f"/api/restructure/dramas/{did}/history/{hist[0]['id']}/restore",
                           json={"expected_line_ids": ids}).status_code == 200
        assert db.load_line_objects(did)[0].en == "hello  , i think so"
        # a second preview of the cleaned text finds nothing, and apply says so
        client.post(f"{BASE}/{did}/en-cleanup/apply", json={"expected_plan_hash": p["plan_hash"]})
        p2 = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        assert p2["lines_changed"] == 0
        _error(client.post(f"{BASE}/{did}/en-cleanup/apply",
                           json={"expected_plan_hash": p2["plan_hash"]}), 422, "validation_error")

    def test_apply_refuses_when_the_plan_changed(self, client):
        did, ids = _messy()
        p = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        lines = db.load_line_objects(did)
        lines[1].en = "also  bad"
        db.save_lines(did, lines)
        before = _snapshot(did)
        _error(client.post(f"{BASE}/{did}/en-cleanup/apply",
                           json={"expected_plan_hash": p["plan_hash"]}), 409, "conflict")
        assert _snapshot(did) == before and db.list_line_history(did) == []

    def test_apply_refused_while_a_job_runs(self, client, monkeypatch):
        from services import drama_service
        did, _ = _messy()
        p = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        monkeypatch.setattr(drama_service, "job_running_for_drama", lambda _d: True)
        before = _snapshot(did)
        _error(client.post(f"{BASE}/{did}/en-cleanup/apply",
                           json={"expected_plan_hash": p["plan_hash"]}), 409, "conflict")
        assert _snapshot(did) == before

    def test_a_line_edited_during_the_write_keeps_its_edit(self, client, monkeypatch):
        did, ids = _messy()
        p = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        real = db.save_line_history_snapshot

        def snapshot_then_edit(*a, **kw):
            out = real(*a, **kw)
            lines = db.load_line_objects(did)
            lines[0].en = "someone else's edit"
            db.save_lines(did, lines, fields=("en",))
            return out
        monkeypatch.setattr(db, "save_line_history_snapshot", snapshot_then_edit)
        r = client.post(f"{BASE}/{did}/en-cleanup/apply", json={"expected_plan_hash": p["plan_hash"]})
        assert (r.json()["applied"], r.json()["stale"]) == (1, 1)
        assert [ln.en for ln in db.load_line_objects(did)][:3] == [
            "someone else's edit", "Already fine.", "Go to the store!!"]

    def test_glossary_translations_are_protected(self, client):
        sid = db.get_or_create_series("G")
        db.upsert_glossary_term(sid, "狼王", "the wolf ,king")
        did = db.create_drama(title_en="G", series_id=sid)
        db.save_lines(did, [Line(idx=0, start=0, end=1, zh="狼王", en="Meet the wolf ,king  now")])
        p = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        assert p["changes"][0]["after"] == "Meet the wolf ,king now"

    def test_follows_the_titles_quote_and_ellipsis_majority(self, client):
        did = db.create_drama(title_en="Q")
        db.save_lines(did, [Line(idx=0, start=0, end=1, zh="一", en="“One” and “two”…"),
                            Line(idx=1, start=1, end=2, zh="二", en="“Three”…"),
                            Line(idx=2, start=2, end=3, zh="三", en='He said "go"...')])
        p = client.get(f"{BASE}/{did}/en-cleanup/preview").json()
        assert [c["after"] for c in p["changes"]] == ['He said “go”…']

    def test_unknown_drama_and_bad_hash(self, client):
        _error(client.get(f"{BASE}/99999/en-cleanup/preview"), 404, "not_found")
        did, _ = _messy()
        _error(client.post(f"{BASE}/{did}/en-cleanup/apply", json={}), 422, "validation_error")
        _error(client.post(f"{BASE}/{did}/en-cleanup/apply", json={"expected_plan_hash": "x"}),
               409, "conflict")


# ---------------------------------------------------------------------------
# R37: learn my style
# ---------------------------------------------------------------------------

class _FakeEngine:
    supports_reference = True
    model = "fake-model"


def _style_drama(samples=8):
    sid = db.get_or_create_series("S")
    did = db.create_drama(title_en="Style", series_id=sid, translation_engine="claude")
    for i in range(samples):
        db.record_edit_sample(did, f"中{i}", f"AI {i}", f"Mine {i}")
    return did, sid


@pytest.fixture
def fake_engine(monkeypatch):
    from services import translate_service
    from engine_backends import engine_registry
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda _n: "k")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: _FakeEngine())


class TestLearnStyle:
    def test_empty_state(self, client):
        did, _ = _style_drama(samples=0)
        s = client.get(f"{BASE}/{did}/style").json()
        assert s["profile"] is None and s["scope"] == "series"
        assert (s["edit_count"], s["min_samples"]) == (0, adaptive_style.MIN_SAMPLES_TO_LEARN)

    def test_learn_needs_enough_edits(self, client, fake_engine):
        did, _ = _style_drama(samples=3)
        _error(client.post(f"{BASE}/{did}/style/learn", json={}), 400, "unsupported_operation")

    def test_learn_saves_profile_for_the_series(self, client, fake_engine, monkeypatch):
        did, sid = _style_drama()
        seen = {}

        def analyze(samples, engine, existing_profile=None, usage_cb=None):
            seen["n"] = len(samples)
            usage_cb(10, 5)
            return {"preferences": ["Keep it short"], "summary": "Terse", "confidence": "high"}
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns", analyze)
        r = client.post(f"{BASE}/{did}/style/learn", json={"engine": "claude"})
        assert r.status_code == 200, r.text
        s = r.json()
        assert seen["n"] == 8
        assert s["profile"]["preferences"] == ["Keep it short"]
        assert s["profile"]["applied"] is True and s["message"].startswith("Learned 1")
        assert db.get_style_profile(f"series:{sid}")["profile"]["summary"] == "Terse"

    def test_learn_without_pattern_saves_nothing(self, client, fake_engine, monkeypatch):
        did, sid = _style_drama()
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: {"preferences": [], "summary": "No pattern."})
        s = client.post(f"{BASE}/{did}/style/learn", json={}).json()
        assert s["profile"] is None and s["message"] == "No pattern."
        assert db.get_style_profile(f"series:{sid}") is None

    def test_engine_error_is_redacted(self, client, fake_engine, monkeypatch):
        did, _ = _style_drama()
        key = "sk-ant-api03-" + "A" * 40

        def boom(*a, **k):
            raise RuntimeError(f"401 bad key {key}")
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns", boom)
        r = client.post(f"{BASE}/{did}/style/learn", json={})
        assert r.status_code == 503 and key not in r.text

    def test_monthly_cap_used_up_refuses_paid_not_free(self, client, fake_engine, monkeypatch,
                                                       free_engine):
        from services import settings_service
        called = []
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: called.append(1) or {"preferences": ["Short"]})
        monkeypatch.setattr(settings_service, "resolve_key",
                            lambda k, *a: "5" if k == "monthly_cap_usd" else None)
        monkeypatch.setattr(db, "get_month_spend", lambda *a: 9.0)
        did, sid = _style_drama()
        msg = _error(client.post(f"{BASE}/{did}/style/learn", json={"engine": "claude"}), 400,
                     "unsupported_operation")
        assert "spending cap" in msg and called == []
        assert db.get_style_profile(f"series:{sid}") is None
        r = client.post(f"{BASE}/{did}/style/learn", json={"engine": free_engine})
        assert r.status_code == 200, r.text
        assert called == [1]

    def test_translation_only_engine_refused(self, client, fake_engine):
        did, _ = _style_drama()
        _error(client.post(f"{BASE}/{did}/style/learn", json={"engine": "fake_mt"}), 400,
               "unsupported_operation")

    def test_apply_toggle_pauses_the_profile_everywhere(self, client, monkeypatch, fake_engine):
        did, sid = _style_drama()
        db.save_style_profile(f"series:{sid}", {"preferences": ["Keep it short"]}, 8)
        r = client.post(f"{BASE}/{did}/style/apply", json={"apply": False})
        assert r.status_code == 200 and r.json()["profile"]["applied"] is False
        stored = db.get_style_profile(f"series:{sid}")["profile"]
        # every translate path renders the block through this one function
        assert adaptive_style.profile_to_prompt_block(stored) == ""
        # a re-learn keeps the toggle off
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: {"preferences": ["Use contractions"]})
        assert client.post(f"{BASE}/{did}/style/learn", json={}).json()["profile"]["applied"] is False
        r = client.post(f"{BASE}/{did}/style/apply", json={"apply": True})
        assert r.json()["profile"]["applied"] is True
        assert "Use contractions" in adaptive_style.profile_to_prompt_block(
            db.get_style_profile(f"series:{sid}")["profile"])

    def test_translate_run_skips_a_paused_profile(self, isolated_db):
        """translate_run_service and line_ai_service build their
        guidelines with workspace_job_service.build_run_style_context (B-20),
        which calls profile_to_prompt_block on the stored profile."""
        import inspect
        from services import line_ai_service, translate_run_service, workspace_job_service
        assert "profile_to_prompt_block" in inspect.getsource(
            workspace_job_service.build_run_style_context)
        for mod in (translate_run_service, line_ai_service):
            assert "build_run_style_context" in inspect.getsource(mod)
        assert adaptive_style.profile_to_prompt_block(
            {"preferences": ["x"], "apply": False}) == ""

    def test_apply_without_profile_is_404(self, client):
        did, _ = _style_drama()
        _error(client.post(f"{BASE}/{did}/style/apply", json={"apply": True}), 404, "not_found")
        _error(client.post(f"{BASE}/{did}/style/apply", json={"apply": "no"}), 422,
               "validation_error")

    def test_reset_needs_confirm(self, client):
        did, sid = _style_drama()
        db.save_style_profile(f"series:{sid}", {"preferences": ["Keep it short"]}, 8)
        _error(client.post(f"{BASE}/{did}/style/reset", json={}), 422, "validation_error")
        assert db.get_style_profile(f"series:{sid}")["profile"]["preferences"]
        r = client.post(f"{BASE}/{did}/style/reset", json={"confirm": True})
        assert r.status_code == 200 and r.json()["profile"] is None
        assert db.get_style_profile(f"series:{sid}")["profile"] == {"preferences": []}


    def test_pause_made_during_learning_is_kept(self, client, fake_engine, monkeypatch):
        did, sid = _style_drama()
        db.save_style_profile(f"series:{sid}", {"preferences": ["Keep it short"]}, 8)

        def analyze(*a, **k):   # the user pauses while the LLM call runs
            svc.set_style_applied(did, False)
            return {"preferences": ["Use contractions"], "summary": "New"}
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns", analyze)
        s = client.post(f"{BASE}/{did}/style/learn", json={}).json()
        assert s["profile"]["preferences"] == ["Use contractions"]
        assert s["profile"]["applied"] is False
        stored = db.get_style_profile(f"series:{sid}")["profile"]
        assert stored["apply"] is False and adaptive_style.profile_to_prompt_block(stored) == ""

    def test_resume_made_during_learning_is_kept(self, client, fake_engine, monkeypatch):
        did, sid = _style_drama()
        db.save_style_profile(f"series:{sid}", {"preferences": ["Keep it short"], "apply": False}, 8)

        def analyze(*a, **k):
            svc.set_style_applied(did, True)
            return {"preferences": ["Use contractions"]}
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns", analyze)
        assert client.post(f"{BASE}/{did}/style/learn", json={}).json()["profile"]["applied"] is True
        assert "apply" not in db.get_style_profile(f"series:{sid}")["profile"]

    def test_reset_made_during_learning_is_not_undone(self, client, fake_engine, monkeypatch):
        did, sid = _style_drama()
        db.save_style_profile(f"series:{sid}", {"preferences": ["Keep it short"]}, 8)

        def analyze(*a, **k):   # the user resets while the LLM call runs
            svc.reset_style(did)
            return {"preferences": ["Keep it short", "Use contractions"]}
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns", analyze)
        msg = _error(client.post(f"{BASE}/{did}/style/learn", json={}), 409, "conflict")
        assert "reset" in msg
        assert db.get_style_profile(f"series:{sid}")["profile"] == {"preferences": []}
        # a fresh learn after the reset saves normally
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: {"preferences": ["Use contractions"]})
        s = client.post(f"{BASE}/{did}/style/learn", json={}).json()
        assert s["profile"]["preferences"] == ["Use contractions"]


REMOTE = "https://baihe.example.com"


def _remote_client():
    return TestClient(create_app(ApiSettings(auth_mode="on")), base_url=REMOTE,
                      raise_server_exceptions=False)


def _session(email="kid@example.com", *extra):
    from api import auth as api_auth
    from services import auth_service
    u = auth_service.add_user(email)
    for p in extra:
        auth_service.grant_permission(u["id"], p)
    s = auth_service.create_session(u["id"], "pytest", "203.0.113.9")
    return {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
            api_auth.CSRF_HEADER: s["csrf_token"]}


class TestStyleRemote:
    @pytest.mark.parametrize("body", [{"engine": "claude"}, {"engine": "gemini"}, {}])
    def test_learn_needs_engines_paid_for_a_paid_or_default_engine(
            self, isolated_db, fake_engine, monkeypatch, body):
        called = []
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: called.append(1) or {"preferences": ["Short"]})
        did, sid = _style_drama()
        c = _remote_client()
        assert c.post(f"{BASE}/{did}/style/learn", json=body, headers=_session()).status_code == 403
        assert called == [] and db.get_style_profile(f"series:{sid}") is None
        r = c.post(f"{BASE}/{did}/style/learn", json=body,
                   headers=_session("paid@example.com", "engines.paid"))
        assert r.status_code == 200, r.text
        assert called == [1]

    def test_learn_with_a_free_engine_needs_no_engines_paid(self, isolated_db, fake_engine,
                                                            monkeypatch):
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: {"preferences": ["Short"]})
        did, _ = _style_drama()
        r = _remote_client().post(f"{BASE}/{did}/style/learn", json={"engine": "ollama"},
                                  headers=_session())
        assert r.status_code == 200, r.text

    def test_reset_is_pc_only_but_pause_is_not(self, isolated_db):
        did, sid = _style_drama()
        c = _remote_client()
        h = _session("owner@example.com", "engines.paid")
        # Learned by this member: a profile someone else learned doesn't reach
        # them at all (test_learned_style_visibility.py).
        uid = db.auth_get_user_by_email("owner@example.com")["id"]
        db.save_style_profile(f"series:{sid}", {"preferences": ["Keep it short"],
                                                "learned_by": uid}, 8)
        assert c.post(f"{BASE}/{did}/style/reset", json={"confirm": True},
                      headers=h).status_code == 403
        assert db.get_style_profile(f"series:{sid}")["profile"]["preferences"] == ["Keep it short"]
        r = c.post(f"{BASE}/{did}/style/apply", json={"apply": False}, headers=h)
        assert r.status_code == 200 and r.json()["profile"]["applied"] is False


    def test_global_learn_and_pause_are_pc_only(self, isolated_db, fake_engine, monkeypatch):
        """No series: the library-wide profile feeds every drama's prompts."""
        called = []
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: called.append(1) or {"preferences": ["Short"]})
        did = db.create_drama(title_en="Solo", translation_engine="claude")
        for i in range(8):
            db.record_edit_sample(did, f"中{i}", f"AI {i}", f"Mine {i}")
        db.save_style_profile("global", {"preferences": ["Keep it short"]}, 8)
        c = _remote_client()
        h = _session("owner@example.com", "engines.paid")
        assert c.post(f"{BASE}/{did}/style/learn", json={"engine": "ollama"},
                      headers=h).status_code == 403
        assert c.post(f"{BASE}/{did}/style/apply", json={"apply": False},
                      headers=h).status_code == 403
        assert c.post(f"{BASE}/{did}/style/restore", json={}, headers=h).status_code == 403
        assert called == []
        assert db.get_style_profile("global")["profile"] == {"preferences": ["Keep it short"]}
        # reading it stays allowed
        assert c.get(f"{BASE}/{did}/style", headers=h).status_code == 200

    def test_series_learn_is_allowed_remotely(self, isolated_db, fake_engine, monkeypatch):
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: {"preferences": ["Short"]})
        did, sid = _style_drama()
        r = _remote_client().post(f"{BASE}/{did}/style/learn", json={"engine": "ollama"},
                                  headers=_session())
        assert r.status_code == 200, r.text
        assert db.get_style_profile("global") is None


class TestStyleHistory:
    def test_learn_keeps_the_previous_profile_restorable(self, client, fake_engine, monkeypatch):
        did, sid = _style_drama()
        scope = f"series:{sid}"
        db.save_style_profile(scope, {"preferences": ["Keep it short"], "summary": "Old"}, 8)
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns",
                            lambda *a, **k: {"preferences": ["Rewrite everything"],
                                             "summary": "New"})
        s = client.post(f"{BASE}/{did}/style/learn", json={}).json()
        assert s["profile"]["preferences"] == ["Rewrite everything"]
        assert [(h["summary"], h["preference_count"]) for h in s["history"]] == [("Old", 1)]
        r = client.post(f"{BASE}/{did}/style/restore", json={})
        assert r.status_code == 200, r.text
        assert r.json()["profile"]["preferences"] == ["Keep it short"]
        # the replaced one is kept in turn, so the restore is itself undoable
        assert [h["summary"] for h in r.json()["history"]] == ["New"]
        assert db.get_style_profile(scope)["profile"]["preferences"] == ["Keep it short"]

    def test_reset_is_restorable_and_history_is_bounded(self, client):
        did, sid = _style_drama()
        scope = f"series:{sid}"
        for i in range(db.STYLE_HISTORY_KEEP + 3):
            db.replace_style_profile(scope, {"preferences": [f"p{i}"]}, i)
        assert len(db.get_style_profile(scope)["history"]) == db.STYLE_HISTORY_KEEP
        assert client.post(f"{BASE}/{did}/style/reset", json={"confirm": True}).status_code == 200
        hist = db.get_style_profile(scope)["history"]
        assert hist[0]["profile"]["preferences"] == [f"p{db.STYLE_HISTORY_KEEP + 2}"]
        r = client.post(f"{BASE}/{did}/style/restore", json={"index": 0})
        assert r.json()["profile"]["preferences"] == [f"p{db.STYLE_HISTORY_KEEP + 2}"]
        # the empty (reset) profile isn't kept as a history entry
        assert all(h["profile"]["preferences"] for h in db.get_style_profile(scope)["history"])

    def test_restore_without_history_is_404(self, client):
        did, _ = _style_drama()
        _error(client.post(f"{BASE}/{did}/style/restore", json={}), 404, "not_found")
        _error(client.post(f"{BASE}/{did}/style/restore", json={"index": -1}), 422,
               "validation_error")

    def test_restore_is_pc_only_for_a_series_too(self, isolated_db):
        did, sid = _style_drama()
        db.replace_style_profile(f"series:{sid}", {"preferences": ["a"]}, 1)
        db.replace_style_profile(f"series:{sid}", {"preferences": ["b"]}, 1)
        r = _remote_client().post(f"{BASE}/{did}/style/restore", json={},
                                  headers=_session("owner@example.com", "engines.paid"))
        assert r.status_code == 403
        assert db.get_style_profile(f"series:{sid}")["profile"]["preferences"] == ["b"]


# ---------------------------------------------------------------------------
# R35: SenseVoice tagging
# ---------------------------------------------------------------------------

def _audio_drama():
    did = db.create_drama(title_en="A")
    with open(os.path.join(db.drama_dir(did), "a.mp3"), "wb") as f:
        f.write(b"ID3")
    db.update_drama(did, audio_filename="a.mp3")
    db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="哈哈", en="Haha"),
                        Line(idx=1, start=1.0, end=2.0, zh="唉", en="Sigh")])
    return did, [ln.id for ln in db.load_line_objects(did)]


class TestSenseVoice:
    def test_missing_funasr_is_503(self, client, monkeypatch):
        did, _ = _audio_drama()
        monkeypatch.setattr(svc, "_sensevoice_installed", lambda: False)
        refused = client.post(f"{BASE}/{did}/sensevoice", json={})
        _error(refused, 503, "dependency_unavailable")
        assert "Diagnostics" in refused.text and "pip install" not in refused.text
        assert client.get(f"{BASE}/{did}/sensevoice").json()["installed"] is False

    def test_no_audio_is_refused(self, client, monkeypatch):
        monkeypatch.setattr(svc, "_sensevoice_installed", lambda: True)
        did = db.create_drama(title_en="N")
        _error(client.post(f"{BASE}/{did}/sensevoice", json={}), 400, "unsupported_operation")

    def test_job_tags_by_line_id_and_rows_come_back(self, client, monkeypatch):
        import sensevoice_tags
        did, ids = _audio_drama()
        monkeypatch.setattr(svc, "_sensevoice_installed", lambda: True)
        monkeypatch.setattr(whisper_models, "release_gpu_models", lambda: None)
        seen = {}

        def tag_lines(audio_path, lines, use_gpu=False, progress_cb=None, cancel_check=None):
            seen["audio"] = os.path.basename(audio_path)
            progress_cb(1.0)
            return {ids[1]: {"emotion": "sad", "events": ["Cry", "Speech"]}}
        monkeypatch.setattr(sensevoice_tags, "tag_lines", tag_lines)
        db.save_emotions(did, {0: {"emotion": "happy", "intensity": "high", "note": ""},
                               1: {"emotion": "angry", "intensity": "low", "note": ""}})
        r = client.post(f"{BASE}/{did}/sensevoice", json={})
        assert r.status_code == 200, r.text
        job = wait_for_job(r.json()["job_id"])
        assert job["status"] == "done", job
        assert seen["audio"] == "a.mp3"
        g = client.get(f"{BASE}/{did}/sensevoice").json()
        assert g["tagged"] == 1 and g["has_audio"] is True
        by_id = {row["line_id"]: row for row in g["rows"]}
        assert by_id[ids[1]]["audio_emotion"] == "sad"
        assert by_id[ids[1]]["audio_events"] == "crying"
        assert by_id[ids[0]]["audio_emotion"] == "" and by_id[ids[0]]["text_emotion"] == "happy"

    def test_no_tags_yet_returns_no_rows(self, client):
        did, _ = _audio_drama()
        g = client.get(f"{BASE}/{did}/sensevoice").json()
        assert g["rows"] == [] and g["tagged"] == 0


# ---------------------------------------------------------------------------
# R03: burned-subtitle preview clip
# ---------------------------------------------------------------------------

def _video_drama(long_line=False):
    did = db.create_drama(title_en="V")
    with open(os.path.join(db.drama_dir(did), "v.mp4"), "wb") as f:
        f.write(b"\0" * 64)
    db.update_drama(did, source_video_filename="v.mp4")
    db.save_lines(did, [Line(idx=0, start=1.0, end=100.0 if long_line else 3.0, zh="你好",
                             en="Hello")])
    return did, db.load_line_objects(did)[0].id


@pytest.fixture
def fake_ffmpeg(monkeypatch):
    import video_export
    calls = []

    def render(video, ass, out, start, end, timeout=None, fps=None):
        calls.append({"video": os.path.basename(video), "ass": ass, "start": start, "end": end,
                      "timeout": timeout, "fps": fps})
        with open(out, "wb") as f:
            f.write(b"CLIPDATA" * 16)
        return out
    monkeypatch.setattr(svc, "_ffmpeg_available", lambda: True)
    monkeypatch.setattr(video_export, "render_preview_clip", render)
    return calls


class TestBurnPreview:
    @pytest.fixture(autouse=True)
    def probe(self, monkeypatch):
        import media_inspect
        from services import export_service
        found = {"streams": [{"codec_type": "video", "codec_name": "h264", "r_frame_rate": "1/1"}]}
        monkeypatch.setattr(export_service, "video_frame_aspect", lambda path: None)
        monkeypatch.setattr(media_inspect, "run_ffprobe", lambda path, **kw: found)
        return found

    def test_long_cjk_rows_fit_a_portrait_video(self, client, fake_ffmpeg, monkeypatch):
        import subtitle_ass
        from services import export_service
        text = "他说这件事我们明天再谈吧今天太晚了然后转身离开了房间"
        did, lid = _video_drama()
        db.save_lines(did, [Line(idx=0, start=1.0, end=3.0, zh=text, en="",
                                 id=lid)])
        monkeypatch.setattr(export_service, "video_frame_aspect", lambda path: 9 / 16)
        wait_for_job(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}).json()["job_id"])
        dialogue = next(l for l in fake_ffmpeg[0]["ass"].splitlines() if l.startswith("Dialogue:"))
        rows = dialogue.split(",", 9)[9].split("\\N")
        limit = subtitle_ass.ass_cjk_row_limit(subtitle_ass.ASS_PRESETS["Clean"], 9 / 16)
        assert "".join(rows) == text and len(rows) > 1 and all(len(r) <= limit for r in rows)

    def test_render_then_stream_with_range(self, client, fake_ffmpeg):
        did, lid = _video_drama()
        r = client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid, "pad_seconds": 1})
        assert r.status_code == 200, r.text
        assert (r.json()["start"], r.json()["end"]) == (0.0, 4.0)
        assert wait_for_job(r.json()["job_id"])["status"] == "done"
        assert fake_ffmpeg[0]["video"] == "v.mp4" and "Hello" in fake_ffmpeg[0]["ass"]
        info = client.get(f"{BASE}/{did}/burn-preview/info").json()
        assert info["clip"]["line_id"] == lid and info["clip"]["preset"] == "Clean"
        full = client.get(f"{BASE}/{did}/burn-preview/clip")
        assert full.status_code == 200 and full.content == b"CLIPDATA" * 16
        assert full.headers["content-type"] == "video/mp4"
        part = client.get(f"{BASE}/{did}/burn-preview/clip", headers={"Range": "bytes=0-3"})
        assert part.status_code == 206 and part.content == b"CLIP"
        assert not os.path.exists(os.path.join(db.drama_dir(did), "_burn_preview.part.mp4"))

    def test_the_sources_frame_rate_reaches_the_render(self, client, fake_ffmpeg):
        did, lid = _video_drama()
        wait_for_job(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}).json()["job_id"])
        assert fake_ffmpeg[0]["fps"] == 1.0

    def test_a_sound_file_with_cover_art_is_refused(self, client, fake_ffmpeg, probe):
        # ffmpeg never finishes a frame-rate step on cover art, so the run must not start.
        probe["streams"][0]["disposition"] = {"attached_pic": 1}
        did, lid = _video_drama()
        msg = _error(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}), 422, "validation_error")
        assert msg == "The source file has no picture, only sound." and fake_ffmpeg == []

    def test_custom_export_style_reaches_the_ass(self, client, fake_ffmpeg):
        did, lid = _video_drama()
        r = client.post(f"{BASE}/{did}/burn-preview", json={
            "line_id": lid, "preset": "Clean", "style": {"font": "Comic Neue", "size": 51},
            "speaker_colors": {"A": "#123456"}})
        assert r.status_code == 200, r.text
        assert wait_for_job(r.json()["job_id"])["status"] == "done"
        ass = fake_ffmpeg[-1]["ass"]
        assert "Comic Neue" in ass and ",51," in ass
        bad = client.post(f"{BASE}/{did}/burn-preview", json={
            "line_id": lid, "style": {"primary": "red"}})
        assert bad.status_code == 422

    def test_reading_line_and_karaoke_reach_the_ass(self, client, fake_ffmpeg, monkeypatch):
        import segment
        from segment_splitting import encode_line_words
        monkeypatch.setattr(segment, "missing_reader_packages", lambda language: [])
        monkeypatch.setattr(segment, "reading_text", lambda text, language, chinese_script="simplified":
                            "nǐ hǎo" if text == "你好" else "")
        did, lid = _video_drama()
        words = [{"word": "你", "start": 1.0, "end": 1.5}, {"word": "好", "start": 1.5, "end": 3.0}]
        db.save_lines(did, [Line(idx=0, start=1.0, end=3.0, zh="你好", en="Hello", id=lid,
                                 word_timings=encode_line_words("你好", words))])
        r = client.post(f"{BASE}/{did}/burn-preview", json={
            "line_id": lid, "pad_seconds": 1, "field": "zh", "reading_line": True, "karaoke": True})
        assert r.status_code == 200, r.text
        wait_for_job(r.json()["job_id"])
        dialogue = next(l for l in fake_ffmpeg[-1]["ass"].splitlines() if l.startswith("Dialogue:"))
        assert dialogue.split(",", 9)[9] == \
            r"{\fscx60\fscy60}nǐ hǎo{\r}\N{\2a&H90&}{\kf50}你{\kf150}好{\r}"

    def test_reading_line_without_its_packages_names_what_to_install(self, client, fake_ffmpeg,
                                                                      monkeypatch):
        import segment
        monkeypatch.setattr(segment, "missing_reader_packages", lambda language: ["pypinyin"])
        did, lid = _video_drama()
        r = client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid, "field": "zh",
                                                            "reading_line": True})
        assert r.status_code == 503 and "pypinyin" in r.text
        bad = client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid, "field": "ja"})
        assert bad.status_code == 422

    def test_server_wide_cap_on_concurrent_renders(self, client, fake_ffmpeg, monkeypatch):
        import threading
        import video_export
        gate = threading.Event()

        def slow(video, ass, out, start, end, timeout=None, fps=None):
            gate.wait(10)
            with open(out, "wb") as f:
                f.write(b"x")
            return out
        monkeypatch.setattr(video_export, "render_preview_clip", slow)
        dramas = [_video_drama() for _ in range(svc.MAX_CONCURRENT_BURN_PREVIEWS + 1)]
        jobs = []
        try:
            for did, lid in dramas[:-1]:
                r = client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid})
                assert r.status_code == 200, r.text
                jobs.append(r.json()["job_id"])
            did, lid = dramas[-1]
            msg = _error(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}), 409,
                         "conflict")
            assert "Other preview clips" in msg
            assert background_jobs.get_status(f"{svc.BURN_PREVIEW_JOB_PREFIX}{did}") is None
        finally:
            gate.set()
            for j in jobs:
                wait_for_job(j)
        r = client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid})
        assert r.status_code == 200, r.text
        wait_for_job(r.json()["job_id"])

    def test_clip_length_is_capped(self, client, fake_ffmpeg):
        did, lid = _video_drama(long_line=True)
        r = client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid})
        body = r.json()
        assert body["end"] - body["start"] == svc.MAX_CLIP_SECONDS
        wait_for_job(body["job_id"])
        assert fake_ffmpeg[0]["end"] - fake_ffmpeg[0]["start"] == svc.MAX_CLIP_SECONDS

    def test_bounds_and_validation(self, client, fake_ffmpeg):
        did, lid = _video_drama()
        _error(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": 99999}), 404, "not_found")
        _error(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid, "pad_seconds": 60}),
               422, "validation_error")
        _error(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid, "preset": "Nope"}),
               422, "validation_error")
        _error(client.post(f"{BASE}/{did}/burn-preview",
                           json={"line_id": lid, "path": "/etc/passwd"}), 422, "validation_error")
        assert fake_ffmpeg == []

    def test_missing_ffmpeg_is_503(self, client, monkeypatch):
        did, lid = _video_drama()
        monkeypatch.setattr(svc, "_ffmpeg_available", lambda: False)
        _error(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}), 503,
               "dependency_unavailable")
        assert client.get(f"{BASE}/{did}/burn-preview/info").json()["ffmpeg_available"] is False

    def test_no_video_is_refused(self, client, fake_ffmpeg):
        did = db.create_drama(title_en="NV")
        db.save_lines(did, [Line(idx=0, start=0, end=1, zh="a", en="b")])
        lid = db.load_line_objects(did)[0].id
        _error(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}), 400,
               "unsupported_operation")

    def test_no_clip_yet_is_404(self, client):
        did, _ = _video_drama()
        _error(client.get(f"{BASE}/{did}/burn-preview/clip"), 404, "not_found")
        assert client.get(f"{BASE}/{did}/burn-preview/info").json()["clip"] is None

    def test_ffmpeg_failure_is_fixed_text(self, client, monkeypatch):
        import video_export
        did, lid = _video_drama()
        monkeypatch.setattr(svc, "_ffmpeg_available", lambda: True)

        def fail(video, ass, out, start, end, timeout=None, fps=None):
            raise subprocess.CalledProcessError(1, ["ffmpeg", "-i", video])
        monkeypatch.setattr(video_export, "render_preview_clip", fail)
        job = wait_for_job(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}).json()["job_id"])
        assert job["status"] == "error" and "v.mp4" not in (job["error"] or "")

    def test_ffmpeg_timeout_ends_the_job_with_fixed_text(self, client, monkeypatch):
        import video_export
        did, lid = _video_drama()
        monkeypatch.setattr(svc, "_ffmpeg_available", lambda: True)
        seen = {}

        def hung(cmd, **kw):
            seen["timeout"] = kw.get("timeout")
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        monkeypatch.setattr(video_export.subprocess, "run", hung)
        job = wait_for_job(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}).json()["job_id"])
        assert job["status"] == "error" and "too long" in job["error"]
        assert "v.mp4" not in job["error"] and seen["timeout"] == svc.BURN_PREVIEW_TIMEOUT_SECONDS
        assert not os.path.exists(os.path.join(db.drama_dir(did), "_burn_preview.part.mp4"))
        assert client.get(f"{BASE}/{did}/burn-preview/info").json()["clip"] is None

    def test_clip_is_not_served_once_the_video_is_removed(self, client, fake_ffmpeg):
        did, lid = _video_drama()
        wait_for_job(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}).json()["job_id"])
        assert client.get(f"{BASE}/{did}/burn-preview/clip").status_code == 200
        db.update_drama(did, source_video_filename=None)
        _error(client.get(f"{BASE}/{did}/burn-preview/clip"), 404, "not_found")
        # the stale clip (and its meta) are dropped, so info reports none either
        for name in (svc.BURN_PREVIEW_FILE, svc.BURN_PREVIEW_META):
            assert not os.path.exists(os.path.join(db.drama_dir(did), name))
        info = client.get(f"{BASE}/{did}/burn-preview/info").json()
        assert info["clip"] is None and info["has_video"] is False

    def test_info_hides_a_clip_whose_video_file_is_gone(self, client, fake_ffmpeg):
        did, lid = _video_drama()
        wait_for_job(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}).json()["job_id"])
        os.remove(os.path.join(db.drama_dir(did), "v.mp4"))
        assert client.get(f"{BASE}/{did}/burn-preview/info").json()["clip"] is None
        _error(client.get(f"{BASE}/{did}/burn-preview/clip"), 404, "not_found")

    @pytest.mark.symlinks
    def test_symlinked_clip_is_not_served(self, client, tmp_path):
        did, _ = _video_drama()
        secret = tmp_path / "secret.mp4"
        secret.write_bytes(b"SECRET")
        os.symlink(secret, os.path.join(db.drama_dir(did), svc.BURN_PREVIEW_FILE))
        _error(client.get(f"{BASE}/{did}/burn-preview/clip"), 404, "not_found")

    def test_meta_file_is_not_trusted_for_paths(self, client, fake_ffmpeg):
        did, lid = _video_drama()
        wait_for_job(client.post(f"{BASE}/{did}/burn-preview", json={"line_id": lid}).json()["job_id"])
        with open(os.path.join(db.drama_dir(did), svc.BURN_PREVIEW_META), "w") as f:
            json.dump({"line_id": lid, "path": "/etc/passwd"}, f)
        info = client.get(f"{BASE}/{did}/burn-preview/info").json()
        assert "path" not in json.dumps(info["clip"])


def test_burn_preview_job_blocks_drama_delete():
    import background_jobs
    assert "burnpreview_" in background_jobs.DRAMA_JOB_PREFIXES


class TestStyleLearningRespectsPrivacy:
    """Edits recorded on a title the user may not see neither feed their
    learned style nor show up in their edit count."""

    @staticmethod
    def _people():
        a = db.auth_create_user("a@example.com")
        b = db.auth_create_user("b@example.com")
        mk = lambda uid: {"user_id": uid, "is_admin": False, "is_local_owner": False,
                          "admin_override": False}
        return mk(a), mk(b), a, b

    def test_edit_count_and_learning_use_only_visible_titles(self, isolated_db, fake_engine,
                                                              monkeypatch):
        from services import review_extras_service as svc
        pa, pb, a, b = self._people()
        mine = db.create_drama(title_en="Mine", owner_user_id=b, translation_engine="claude")
        private = db.create_drama(title_en="Hers", owner_user_id=a, is_private=1)
        for i in range(adaptive_style.MIN_SAMPLES_TO_LEARN):
            db.record_edit_sample(mine, f"中{i}", f"AI {i}", f"Mine {i}")
            db.record_edit_sample(private, f"私{i}", f"AI {i}", f"Secret {i}")
        assert svc.get_style(mine, principal=pb)["edit_count"] == adaptive_style.MIN_SAMPLES_TO_LEARN
        assert svc.get_style(mine, principal=None)["edit_count"] == 2 * adaptive_style.MIN_SAMPLES_TO_LEARN
        seen = []

        def analyze(samples, *a, **k):
            seen.extend(samples)
            return {"summary": "S", "preferences": ["p"], "confidence": 0.5}
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns", analyze)
        svc.learn_style(mine, principal=pb)
        assert seen and {s["drama_id"] for s in seen} == {mine}

    def test_learning_refused_when_only_hidden_edits_exist(self, isolated_db, fake_engine):
        from services import review_extras_service as svc
        from lib.errors import UnsupportedOperationError
        pa, pb, a, b = self._people()
        mine = db.create_drama(title_en="Mine", owner_user_id=b, translation_engine="claude")
        private = db.create_drama(title_en="Hers", owner_user_id=a, is_private=1)
        for i in range(adaptive_style.MIN_SAMPLES_TO_LEARN):
            db.record_edit_sample(private, f"私{i}", f"AI {i}", f"Secret {i}")
        with pytest.raises(UnsupportedOperationError):
            svc.learn_style(mine, principal=pb)

    def test_other_users_newer_private_edits_do_not_crowd_out_mine(self, isolated_db, fake_engine,
                                                                    monkeypatch):
        from services import review_extras_service as svc
        pa, pb, a, b = self._people()
        mine = db.create_drama(title_en="Mine", owner_user_id=b, translation_engine="claude")
        private = db.create_drama(title_en="Hers", owner_user_id=a, is_private=1)
        for i in range(10):
            db.record_edit_sample(mine, f"中{i}", f"AI {i}", f"Mine {i}")
        for i in range(150):
            db.record_edit_sample(private, f"私{i}", f"AI {i}", f"Secret {i}")
        assert svc.get_style(mine, principal=pb)["edit_count"] == 10
        seen = []

        def analyze(samples, *a, **k):
            seen.extend(samples)
            return {"summary": "S", "preferences": ["p"], "confidence": 0.5}
        monkeypatch.setattr(adaptive_style, "analyze_edit_patterns", analyze)
        svc.learn_style(mine, principal=pb)
        assert len(seen) == 10 and {s["drama_id"] for s in seen} == {mine}
