"""Preferences an account keeps on the server (`/api/auth/preferences`, services/account_prefs_service.py)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from api import auth as api_auth
from services import account_prefs_service, auth_service
from tests.test_api_device_sessions import _app, _h, _remote

URL = "/api/auth/preferences"


def _session(email):
    user = auth_service.add_user(email)
    return user, auth_service.create_session(user["id"], "Mozilla/5.0", "203.0.113.77")


def test_routes_are_authenticated_only(isolated_db):
    decls = {(m, p): d for _r, p, ms, d in api_auth.iter_route_declarations(_app())
             for m in ms if p == URL}
    assert set(decls) == {("PUT", URL)}
    assert all(d == [("authenticated", None)] for d in decls.values())


def test_a_choice_follows_the_account_to_another_device_and_not_to_another_account(isolated_db):
    c = _remote(_app())
    _a, laptop = _session("a@example.com")
    me = lambda s: c.get("/api/auth/me", headers=_h(s, csrf=False)).json()  # noqa: E731
    assert "preferences" not in me(laptop)
    assert c.put(URL, json={"theme": "sepia"}, headers=_h(laptop)).json() == {"theme": "sepia"}
    # The same account on a second device reads the same choice.
    phone = auth_service.create_session(_a["id"], "Mozilla/5.0 (iPhone)", "203.0.113.78")
    assert me(phone)["preferences"] == {"theme": "sepia"}
    _b, other = _session("b@example.com")
    assert "preferences" not in me(other)


def test_a_value_the_app_does_not_know_is_refused_and_nothing_is_stored(isolated_db):
    c = _remote(_app())
    user, s = _session("a@example.com")
    assert c.put(URL, json={"theme": "neon"}, headers=_h(s)).status_code == 422
    assert c.put(URL, json={"language": "fr"}, headers=_h(s)).status_code == 422
    assert account_prefs_service.get(user["id"]) == {}


def test_anonymous_is_401_and_auth_off_is_404(isolated_db):
    assert _remote(_app()).put(URL, json={"theme": "dark"}).status_code == 401
    local = TestClient(_app("off"), base_url="http://127.0.0.1:8600",
                       client=("127.0.0.1", 5000), raise_server_exceptions=False)
    assert local.put(URL, json={"theme": "dark"}).status_code == 404


def test_live_focus_is_kept_on_the_account_and_false_is_a_saved_choice(isolated_db):
    c = _remote(_app())
    _a, laptop = _session("a@example.com")
    assert c.put(URL, json={"live_focus": False}, headers=_h(laptop)).json() == {"live_focus": False}
    assert c.put(URL, json={"theme": "dark"}, headers=_h(laptop)).json() == {"live_focus": False, "theme": "dark"}
    assert c.put(URL, json={"live_focus": "maybe"}, headers=_h(laptop)).status_code == 422


def test_the_reader_look_follows_the_account_whole_and_a_bad_value_is_refused(isolated_db):
    c = _remote(_app())
    user, laptop = _session("a@example.com")
    look = {"tap_zones": "sides", "background": "app", "page_number": False, "brightness": 70, "colour": "none"}
    assert c.put(URL, json={"reader_look": look}, headers=_h(laptop)).json() == {"reader_look": look}
    phone = auth_service.create_session(user["id"], "Mozilla/5.0 (iPhone)", "203.0.113.78")
    assert c.get("/api/auth/me", headers=_h(phone, csrf=False)).json()["preferences"] == {"reader_look": look}
    # A later save replaces the look as a whole, and leaves the other preferences alone.
    c.put(URL, json={"theme": "dark"}, headers=_h(laptop))
    c.put(URL, json={"reader_look": {"keep_awake": False}}, headers=_h(laptop))
    assert account_prefs_service.get(user["id"]) == {"theme": "dark", "reader_look": {"keep_awake": False}}
    for bad in ({"brightness": 10}, {"brightness": True}, {"tap_zones": "left"}, {"zoom": 2}, {}):
        assert c.put(URL, json={"reader_look": bad}, headers=_h(laptop)).status_code in (400, 422), bad
    assert account_prefs_service.get(user["id"])["reader_look"] == {"keep_awake": False}


def test_a_stored_look_with_a_value_the_reader_cannot_draw_is_left_out(isolated_db):
    user = auth_service.add_user("a@example.com")
    import db
    db.update_app_setting(account_prefs_service.KEY.format(user["id"]), lambda _r: {"theme": "sepia", "reader_look": {"brightness": 5}}, default={})
    assert account_prefs_service.get(user["id"]) == {"theme": "sepia"}
