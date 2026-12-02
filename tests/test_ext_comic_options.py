"""The phone's comic cleaning choices (/api/ext-bridge/comic-options): any device reads them, only an admin account's device changes them."""

import pytest
from fastapi.testclient import TestClient

from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service, comic_options_service, settings_service
from services import device_token_service as svc

BASE = "/api/ext-bridge/comic-options"
# Real settings stand in for the three comic keys, so the test does not depend on which of them this build has.
KEYS = ("scanlate_rect_layout", "ocr_backend", "scanlate_not_in_this_build")


@pytest.fixture(autouse=True)
def stand_in_keys(monkeypatch):
    monkeypatch.setattr(comic_options_service, "COMIC_KEYS", KEYS)
    monkeypatch.setattr(svc, "_create_limiter", auth_service.SlidingWindowRateLimiter(50, 3600))


def _token(email, admin=False):
    u = auth_service.grant_admin_local(email) if admin else auth_service.add_user(email)
    auth_service.grant_permission(u["id"], "extension.send")
    perms = auth_service.effective_permissions(u["id"])
    return svc.create_token(dict(user_id=u["id"], is_admin=admin, permissions=perms), "Phone", at_pc=True)["token"]


def _client(household):
    cfg = dict(serve_frontend=False, google_client_id="cid", google_client_secret="s3cr3t-value", public_url="https://baihe.example.com")
    if household:
        app = create_app(ApiSettings(household_port=8610, **cfg), listener="household")
        return TestClient(app, base_url="https://baihe.example.com", client=("198.51.100.7", 5000), raise_server_exceptions=False)
    return TestClient(create_app(ApiSettings(**cfg)), base_url="https://baihe.example.com", client=("127.0.0.1", 5000), raise_server_exceptions=False)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_a_device_reads_the_choices_the_pc_has_and_is_told_it_cannot_change_them(isolated_db):
    r = _client(True).get(BASE, headers=_auth(_token("member@example.com")))
    assert r.status_code == 200
    body = r.json()
    assert [o["key"] for o in body["options"]] == ["scanlate_rect_layout", "ocr_backend"]
    assert body["can_change"] is False
    kinds = {o["key"]: o["kind"] for o in body["options"]}
    assert kinds == {"scanlate_rect_layout": "bool", "ocr_backend": "choice"}
    assert "auto" in next(o for o in body["options"] if o["key"] == "ocr_backend")["choices"]


def test_a_member_device_cannot_change_them(isolated_db):
    r = _client(True).put(BASE, json={"values": {"scanlate_rect_layout": True}}, headers=_auth(_token("member@example.com")))
    assert r.status_code == 403
    assert settings_service.get("scanlate_rect_layout") is False


def test_an_admin_account_changes_them_through_the_normal_validation(isolated_db):
    client = _client(True)
    token = _token("owner@example.com", admin=True)
    ok = client.put(BASE, json={"values": {"scanlate_rect_layout": True, "ocr_backend": "auto"}}, headers=_auth(token))
    assert ok.status_code == 200, ok.text
    assert ok.json()["can_change"] is True
    assert settings_service.get("scanlate_rect_layout") is True
    for bad in ({"ocr_backend": "not-a-backend"}, {"scanlate_rect_layout": "yes"}, {"default_engine": "claude"}, {"scanlate_not_in_this_build": True}, {}):
        assert client.put(BASE, json={"values": bad}, headers=_auth(token)).status_code in (422, 400)
    assert settings_service.get("scanlate_rect_layout") is True


def test_no_token_is_refused(isolated_db):
    assert _client(True).get(BASE).status_code == 401


def test_a_demoted_admin_device_can_no_longer_change_them(isolated_db):
    import db
    token = _token("owner@example.com", admin=True)
    uid = db.auth_get_user_by_email("owner@example.com")["id"]
    db.auth_update_user(uid, is_admin=0)
    r = _client(True).put(BASE, json={"values": {"scanlate_rect_layout": True}}, headers=_auth(token))
    assert r.status_code == 403
    assert settings_service.get("scanlate_rect_layout") is False


def test_promoting_an_account_revokes_the_devices_it_had_as_a_member(isolated_db):
    token = _token("later-admin@example.com")
    assert _client(True).get(BASE, headers=_auth(token)).status_code == 200
    auth_service.grant_admin_local("later-admin@example.com")
    assert _client(True).get(BASE, headers=_auth(token)).status_code == 401


def test_a_change_leaves_an_audit_row_with_key_names_only(isolated_db):
    token = _token("owner@example.com", admin=True)
    _client(True).put(BASE, json={"values": {"scanlate_rect_layout": True}}, headers=_auth(token))
    rows = [r for r in auth_service.list_audit() if r["action"] == "comic_options.change"]
    assert len(rows) == 1 and "scanlate_rect_layout" in rows[0]["detail_redacted"] and "device" in rows[0]["detail_redacted"] and "True" not in rows[0]["detail_redacted"]


def test_only_plain_switches_and_choices_are_ever_offered(monkeypatch):
    from lib import settings_schema
    monkeypatch.setattr(comic_options_service, "COMIC_KEYS", ("tesseract_cmd", "scanlate_rect_layout"))
    assert [s.key for s in comic_options_service._offered()] == ["scanlate_rect_layout"]
    real = [settings_schema.BY_KEY[k] for k in ("scanlate_hisam_erase", "scanlate_ja_reader", "scanlate_detector") if k in settings_schema.BY_KEY]
    assert all(s.type in ("bool", "choice") and not s.secret and not s.dev_only for s in real)


def test_the_answer_says_which_models_are_downloaded(isolated_db, monkeypatch):
    from scanlate import scanlate_koharu, scanlate_text_mask
    monkeypatch.setattr(scanlate_text_mask, "weights_cached", lambda: True)
    monkeypatch.setattr(scanlate_koharu, "weights_cached", lambda: False)
    body = _client(True).get(BASE, headers=_auth(_token("member@example.com"))).json()
    assert body["downloaded"] == {"hisam": True, "koharu": False}
