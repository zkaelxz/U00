"""GET /api/workflow/dramas/{id}/progress (API batch 1) and /overview. isolated_db, no network."""
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import db
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from core import Line
from services import auth_service


def _url(did):
    return f"/api/workflow/dramas/{did}/progress"


def _states(body):
    return {s["key"]: s["state"] for s in body["stages"]}


def _no_leak(r):
    assert db.LIBRARY_DIR not in r.text and "dub_track.wav" not in r.text
    assert "audio.wav" not in r.text


def test_empty_drama_source_current_rest_blocked(client):
    did = db.create_drama(title_en="D")
    r = client.get(_url(did))
    assert r.status_code == 200
    b = r.json()
    assert b["stage_index"] == 0 and b["stage"] == "source" and b["line_count"] == 0
    assert _states(b) == {"source": "current", "translate": "blocked", "review": "blocked", "export": "blocked"}
    assert not os.path.exists(os.path.join(db.DRAMAS_DIR, str(did)))  # read never creates


def test_has_audio_no_lines_is_transcript_step(client):
    did = db.create_drama(title_en="D", audio_filename="audio.wav")
    b = client.get(_url(did)).json()
    assert b["stage_index"] == 1 and b["stage"] == "source" and b["has_audio"] is True
    _no_leak(client.get(_url(did)))


def test_translate_current_with_counts(client):
    did = db.create_drama(title_en="D", audio_filename="audio.wav")
    lines = [Line(idx=i, start=i, end=i + 0.5, zh=f"中{i}", en="" if i < 2 else "x",
                  speaker="A") for i in range(5)]
    lines[4].flag = "uncertain"
    db.save_lines(did, lines)
    b = client.get(_url(did)).json()
    assert b["stage_index"] == 3 and b["stage"] == "translate"
    assert (b["line_count"], b["untranslated_count"], b["flagged_count"]) == (5, 2, 1)
    assert _states(b) == {"source": "done", "translate": "current", "review": "pending", "export": "pending"}


def test_a_flac_narration_track_counts(client):
    did = db.create_drama(title_en="D", audio_filename="audio.flac")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="中", en="x", speaker="A")])
    with open(os.path.join(db.drama_dir(did), "narration_track.flac"), "wb") as f:
        f.write(b"fLaC")
    assert client.get(_url(did)).json()["has_narration_track"] is True


def test_review_then_dub_track_then_exported(client):
    did = db.create_drama(title_en="D", audio_filename="audio.wav")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="中", en="x", speaker="A")])
    b = client.get(_url(did)).json()
    assert b["stage"] == "review"
    assert _states(b)["translate"] == "done" and _states(b)["review"] == "current"
    assert b["has_dub_track"] is False and b["has_narration_track"] is False
    ddir = db.drama_dir(did)
    with open(os.path.join(ddir, "narration_track.wav"), "wb") as f:
        f.write(b"RIFF")
    assert client.get(_url(did)).json()["has_narration_track"] is True
    with open(os.path.join(ddir, "dub_track.wav"), "wb") as f:
        f.write(b"RIFF")
    r = client.get(_url(did))
    b = r.json()
    assert b["stage_index"] == 6 and b["stage"] == "export" and b["has_dub_track"] is True
    assert _states(b) == {"source": "done", "translate": "done", "review": "done", "export": "current"}
    _no_leak(r)
    db.update_drama(did, status="exported")
    b = client.get(_url(did)).json()
    assert b["exported"] is True and _states(b)["export"] == "done"


def test_404_and_422(client):
    r = client.get(_url(999))
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert client.get(_url(0)).status_code == 422
    assert client.get(_url("abc")).status_code == 422
    assert client.get(_url(2**40)).status_code == 422


def test_auth_on(isolated_db):
    did = db.create_drama(title_en="D")
    c = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                   raise_server_exceptions=False)
    assert c.get(_url(did)).status_code == 401
    u = auth_service.add_user("kid@example.com")
    s = auth_service.create_session(u["id"])
    h = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}"}
    assert c.get(_url(did), headers=h).status_code == 200      # household default
    auth_service.revoke_permission(u["id"], "library.read")
    assert c.get(_url(did), headers=h).status_code == 403


def _overview(client, did):
    return client.get(f"/api/workflow/dramas/{did}/overview")


def test_overview_of_a_new_title_is_empty(client):
    did = db.create_drama(title_en="D")
    r = _overview(client, did)
    assert r.status_code == 200
    b = r.json()
    assert b["cost"] == {"total_usd": 0, "translation_usd": 0, "checks_usd": 0}
    assert b["made"] == {"made_at": None, "speech_engine": None, "speech_model": None,
                         "translation_engine": None, "translation_model": None}
    assert b["length_seconds"] == 0 and b["owner_name"] is None and b["private"] is False
    assert not os.path.exists(os.path.join(db.DRAMAS_DIR, str(did)))  # read never creates


def test_overview_sums_this_titles_cost_by_kind(client):
    did = db.create_drama(title_en="D")
    other = db.create_drama(title_en="Other")
    db.log_usage(did, "claude", "claude-sonnet", "translate", 10, 10, 0.20)
    db.log_usage(did, "claude", "claude-sonnet", "translate_offpeak", 10, 10, 0.04)
    db.log_usage(did, "claude", "claude-sonnet", "flag_review", 10, 10, 0.03)
    db.log_usage(did, "claude", "claude-sonnet", "consistency_check", 10, 10, 0.01)
    db.log_usage(did, "claude", "claude-sonnet", "episode_brief", 10, 10, 0.05)
    # Batch runs, the Reflect stages and the flagged-line fix belong to the same two parts.
    db.log_usage(did, "claude", "claude-sonnet", "translate_bulk", 10, 10, 0.40)
    db.log_usage(did, "claude", "claude-sonnet", "reflect_faithful_bulk", 10, 10, 0.02)
    db.log_usage(did, "claude", "claude-sonnet", "fix_flagged_line", 10, 10, 0.06)
    db.log_usage(did, "claude", "claude-sonnet", "flag_review_bulk", 10, 10, 0.05)
    db.log_usage(other, "claude", "claude-sonnet", "translate", 10, 10, 9.0)
    cost = _overview(client, did).json()["cost"]
    assert cost["translation_usd"] == pytest.approx(0.72)
    assert cost["checks_usd"] == pytest.approx(0.09)
    # A kind the row does not name still counts in the total.
    assert cost["total_usd"] == pytest.approx(0.86)


def test_overview_names_what_made_the_lines_and_their_length(client):
    import raw_transcript
    from translate import line_provenance
    did = db.create_drama(title_en="D", audio_filename="audio.wav")
    db.save_lines(did, [Line(idx=0, start=0, end=1, zh="中", en="x"),
                        Line(idx=1, start=2, end=2820.5, zh="文", en="y")])
    lines = db.load_line_objects(did)
    raw_transcript.write_raw_transcript(db.drama_dir(did), [{"start": 0, "end": 1, "text": "中"}], lines,
                                        backend="faster-whisper", model="large-v3")
    line_provenance.record(did, {ln.id: (ln.zh, ln.en) for ln in lines}, "claude", "claude-sonnet",
                           "v1", "", now=4102444800.0)
    r = _overview(client, did)
    made = r.json()["made"]
    assert (made["speech_engine"], made["speech_model"]) == ("faster-whisper", "large-v3")
    assert (made["translation_engine"], made["translation_model"]) == ("claude", "claude-sonnet")
    # The later of the two runs: the translation, recorded in 2100.
    assert made["made_at"].startswith("2100-01-01")
    assert r.json()["length_seconds"] == pytest.approx(2820.5)
    _no_leak(r)


def test_overview_owner_and_sharing(client):
    u = auth_service.add_user("alex@example.com", display_name="Alex Example")
    did = db.create_drama(title_en="D")
    db.update_drama(did, owner_user_id=u["id"], is_private=1)
    r = _overview(client, did)
    assert r.json()["owner_name"] == "Alex Example" and r.json()["private"] is True
    assert "alex@example.com" not in r.text


def test_overview_404_and_auth(isolated_db):
    did = db.create_drama(title_en="D")
    c = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                   raise_server_exceptions=False)
    assert _overview(c, did).status_code == 401
    u = auth_service.add_user("kid@example.com")
    s = auth_service.create_session(u["id"])
    h = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}"}
    assert c.get(f"/api/workflow/dramas/{did}/overview", headers=h).status_code == 200
    assert c.get("/api/workflow/dramas/999/overview", headers=h).status_code == 404
    auth_service.revoke_permission(u["id"], "library.read")
    assert c.get(f"/api/workflow/dramas/{did}/overview", headers=h).status_code == 403
