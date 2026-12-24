"""User administration and the read-only audit log view
(api/routers/admin_users_routes.py, services/auth_service.py)."""

import contextlib
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import env_reader
import db
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service
from lib.errors import ConflictError, ForbiddenError, NotFoundError
from tests.api_helpers import loopback_client
from tests.test_api_household_listener import _h as _household_h, _household_client
from lib import acting
import paid_limits

REMOTE = "https://baihe.example.com"
LOCAL_POST = {"X-Baihe-Local": "1"}
ROUTES = [("GET", "/api/admin/users"), ("GET", "/api/admin/audit"), ("POST", "/api/admin/users"),
          ("POST", "/api/admin/users/{id}/deactivate"), ("POST", "/api/admin/users/{id}/activate"),
          ("POST", "/api/admin/users/{id}/revoke-sessions"),
          ("POST", "/api/admin/users/{id}/revoke-admin"),
          ("DELETE", "/api/admin/users/{id}/ollama-key"),
          ("POST", "/api/admin/users/{id}/permissions/{permission}"),
          ("DELETE", "/api/admin/users/{id}/permissions/{permission}"),
          ("POST", "/api/admin/users/{id}/paid-limit"),
          ("POST", "/api/admin/users/{id}/job-limit"),
          ("POST", "/api/admin/users/{id}/display-name"),
          ("GET", "/api/admin/users/{id}/devices"),
          ("POST", "/api/admin/users/{id}/devices/{device_session_id}/revoke"),
          ("DELETE", "/api/admin/users/{id}"),
          ("GET", "/api/admin/household-link")]


def _app(auth="on"):
    return create_app(ApiSettings(auth_mode=auth, serve_frontend=False), frontend_dist=None)


def _remote(app):
    return TestClient(app, base_url=REMOTE, raise_server_exceptions=False)



def _h(session, csrf=True):
    h = {"Cookie": f"{api_auth.COOKIE_NAME}={session['session_token']}"}
    if csrf:
        h[api_auth.CSRF_HEADER] = session["csrf_token"]
    return h


def _admin(email="admin@example.com"):
    u = auth_service.grant_admin_local(email)
    return u, auth_service.create_session(u["id"], "pytest", "203.0.113.9")


def _member(email="kid@example.com"):
    u = auth_service.add_user(email)
    return u, auth_service.create_session(u["id"], "pytest", "198.51.100.4")


def _audit(action):
    return [a for a in auth_service.list_audit(500) if a["action"] == action]


# --- devices: last seen, the list and signing one out -----------------------------

def test_admin_sees_a_members_devices_and_signs_one_out(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, ms = _member()
    phone = auth_service.create_session(m["id"], "Mozilla/5.0 (Linux; Android 14) Chrome/120", "198.51.100.8")
    users = {u["id"]: u for u in c.get("/api/admin/users", headers=_h(s)).json()["users"]}
    assert users[m["id"]]["last_seen_at"] is not None and users[m["id"]]["active_sessions"] == 2

    r = c.get(f"/api/admin/users/{m['id']}/devices", headers=_h(s))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    devices = r.json()["devices"]
    assert len(devices) == 2
    for secret in (ms["session_token"], phone["session_token"], phone["csrf_token"], "id_hash", "Mozilla"):
        assert secret not in r.text
    ids = [d["id"] for d in devices]

    gone = ids[0]
    r = c.post(f"/api/admin/users/{m['id']}/devices/{gone}/revoke", headers=_h(s))
    assert r.status_code == 200 and r.json() == {"user_id": m["id"], "revoked": 1}
    left = c.get(f"/api/admin/users/{m['id']}/devices", headers=_h(s)).json()["devices"]
    assert [d["id"] for d in left] == [i for i in ids if i != gone]
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("session.revoke_device")] == \
        [(a["id"], f"user {m['id']} session {gone}")]


def test_a_device_of_someone_else_is_not_found_and_own_or_admin_devices_are_refused(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, _ms = _member()
    other, os_ = _member("other@example.com")
    other_id = db.auth_list_sessions(other["id"])[0]["id"]
    r = c.post(f"/api/admin/users/{m['id']}/devices/{other_id}/revoke", headers=_h(s))
    assert r.status_code == 404
    assert auth_service.resolve_session(os_["session_token"]) is not None
    own = db.auth_list_sessions(a["id"])[0]["id"]
    assert c.post(f"/api/admin/users/{a['id']}/devices/{own}/revoke", headers=_h(s)).status_code == 409
    a2, _s2 = _admin("second@example.com")
    sid = db.auth_list_sessions(a2["id"])[0]["id"]
    assert c.post(f"/api/admin/users/{a2['id']}/devices/{sid}/revoke", headers=_h(s)).status_code == 403
    assert auth_service.resolve_session(_s2["session_token"]) is not None
    assert c.get("/api/admin/users/999999/devices", headers=_h(s)).status_code == 404


def test_a_member_cannot_list_or_sign_out_devices(isolated_db):
    c = _remote(_app())
    m, ms = _member()
    sid = db.auth_list_sessions(m["id"])[0]["id"]
    assert c.get(f"/api/admin/users/{m['id']}/devices", headers=_h(ms)).status_code == 403
    assert c.post(f"/api/admin/users/{m['id']}/devices/{sid}/revoke", headers=_h(ms)).status_code == 403


# --- permissions ---------------------------------------------------------------

def test_reads_are_admin_users_read_and_writes_admin_users(isolated_db):
    decls = {(m, p): d for _r, p, ms, d in api_auth.iter_route_declarations(_app())
             for m in ms if p.startswith("/api/admin/")}
    assert {(m, p.replace("{id}", "{user_id}")) for m, p in ROUTES} == set(decls)
    # The household link is only for those who may add people, so it is a read held to the write right.
    writes_only = {("GET", "/api/admin/household-link")}
    for (method, path), d in decls.items():
        want = "admin.users.read" if method == "GET" and (method, path) not in writes_only else "admin.users"
        assert d == [("permission", want)], (method, path)


def test_anonymous_and_household_refused(isolated_db):
    c = _remote(_app())
    target, _ = _member("other@example.com")
    _u, s = _member()
    auth_service.grant_permission(_u["id"], "media.stream")
    for method, path in ROUTES:
        url = path.format(id=target["id"], permission="engines.paid", device_session_id=1)
        assert c.request(method, url).status_code == 401
        r = c.request(method, url, headers=_h(s))
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert db.auth_get_user(target["id"])["is_active"] == 1
    assert _audit("user.deactivate") == [] and _audit("session.revoke_all") == []
    assert _audit("user.revoke_admin") == []
    assert not [e for e in _audit("permission.grant") + _audit("permission.revoke")
                if e["detail_redacted"].startswith(f"user {target['id']}:")]
    assert "engines.paid" not in auth_service.effective_permissions(target["id"])


def test_admin_write_needs_csrf(isolated_db):
    c = _remote(_app())
    _a, s = _admin()
    target, _ = _member()
    r = c.post(f"/api/admin/users/{target['id']}/deactivate", headers=_h(s, csrf=False))
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert db.auth_get_user(target["id"])["is_active"] == 1


def test_remote_admin_lists_users_without_session_details(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, ms = _member()
    r = c.get("/api/admin/users", headers=_h(s))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.headers["pragma"] == "no-cache"
    users = {u["id"]: u for u in r.json()["users"]}
    assert users[a["id"]]["is_self"] and not users[m["id"]]["is_self"]
    assert users[m["id"]]["active_sessions"] == 1 and users[m["id"]]["is_active"]
    text = r.text
    for secret in (s["session_token"], s["csrf_token"], ms["session_token"], "203.0.113",
                   "pytest", "id_hash", "csrf_hash", "google_sub"):
        assert secret not in text


# --- deactivate / activate / revoke ------------------------------------------------

def test_admin_deactivates_activates_and_revokes_with_audit(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, ms = _member()
    extra = auth_service.create_session(m["id"])
    r = c.post(f"/api/admin/users/{m['id']}/revoke-sessions", headers=_h(s))
    assert r.status_code == 200 and r.json() == {"user_id": m["id"], "revoked": 2}
    assert auth_service.resolve_session(ms["session_token"]) is None
    assert auth_service.resolve_session(extra["session_token"]) is None
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("session.revoke_all")] == \
        [(a["id"], f"user {m['id']}: 2")]

    again = auth_service.create_session(m["id"])
    r = c.post(f"/api/admin/users/{m['id']}/deactivate", headers=_h(s))
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == m["id"] and not body["is_active"] and body["active_sessions"] == 0
    assert auth_service.resolve_session(again["session_token"]) is None
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.deactivate")] == \
        [(a["id"], f"user {m['id']}")]

    r = c.post(f"/api/admin/users/{m['id']}/activate", headers=_h(s))
    assert r.status_code == 200 and r.json()["is_active"]
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.activate")] == \
        [(a["id"], f"user {m['id']}")]
    # The admin's own session is untouched by all of it.
    assert auth_service.resolve_session(s["session_token"])["user_id"] == a["id"]


def test_unknown_user_is_404_and_not_audited(isolated_db):
    c = _remote(_app())
    _a, s = _admin()
    for action in ("deactivate", "activate", "revoke-sessions"):
        r = c.post(f"/api/admin/users/9999/{action}", headers=_h(s))
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    for bad in ("0", "-1", str(2 ** 70), "abc"):
        assert c.post(f"/api/admin/users/{bad}/deactivate", headers=_h(s)).status_code == 422
    assert not _audit("user.deactivate") and not _audit("user.activate") \
        and not _audit("session.revoke_all")


def test_admin_cannot_deactivate_or_sign_out_self(isolated_db):
    c = loopback_client(_app())
    a, s = _admin()
    _admin("second@example.com")   # another admin exists, so only the self rule applies
    r = c.post(f"/api/admin/users/{a['id']}/deactivate", headers=_h(s))
    assert r.status_code == 409 and "your own account" in r.json()["error"]["message"]
    r = c.post(f"/api/admin/users/{a['id']}/revoke-sessions", headers=_h(s))
    assert r.status_code == 409 and "Sign out" in r.json()["error"]["message"]
    assert db.auth_get_user(a["id"])["is_active"] == 1
    assert auth_service.resolve_session(s["session_token"])
    assert not _audit("user.deactivate") and not _audit("session.revoke_all")


def test_last_active_admin_cannot_be_deactivated(isolated_db):
    c = loopback_client(_app())
    a, s = _admin()
    b, _ = _admin("second@example.com")
    assert c.post(f"/api/admin/users/{b['id']}/deactivate", headers=_h(s)).status_code == 200
    # a is now the only active admin: the local owner can't deactivate them either.
    r = loopback_client(_app("off")).post(f"/api/admin/users/{a['id']}/deactivate", headers=LOCAL_POST)
    assert r.status_code == 409 and "last active admin" in r.json()["error"]["message"]
    assert db.auth_get_user(a["id"])["is_active"] == 1
    assert len(_audit("user.deactivate")) == 1
    # An inactive admin doesn't count; deactivating them again is harmless.
    assert loopback_client(_app("off")).post(f"/api/admin/users/{b['id']}/deactivate",
                                    headers=LOCAL_POST).status_code == 200


def test_admin_target_is_pc_only(isolated_db):
    """A remote admin session manages non-admin accounts only; anything
    touching an admin account is refused (403) and not audited."""
    remote = _remote(_app())
    _a, s = _admin()
    b, bs = _admin("second@example.com")
    for action in ("deactivate", "revoke-sessions", "activate"):
        r = remote.post(f"/api/admin/users/{b['id']}/{action}", headers=_h(s))
        assert r.status_code == 403, action
        assert r.json()["error"]["message"] == auth_service.ADMIN_AT_PC_ONLY
    assert db.auth_get_user(b["id"])["is_active"] == 1
    assert auth_service.resolve_session(bs["session_token"])
    assert not _audit("user.deactivate") and not _audit("user.activate") \
        and not _audit("session.revoke_all")
    # The same admin session at the PC may.
    local = loopback_client(_app())
    assert local.post(f"/api/admin/users/{b['id']}/revoke-sessions",
                      headers=_h(s)).status_code == 200
    assert local.post(f"/api/admin/users/{b['id']}/deactivate", headers=_h(s)).status_code == 200
    # Activating an inactive admin is PC-only too.
    r = remote.post(f"/api/admin/users/{b['id']}/activate", headers=_h(s))
    assert r.status_code == 403 and not db.auth_get_user(b["id"])["is_active"]
    assert local.post(f"/api/admin/users/{b['id']}/activate", headers=_h(s)).status_code == 200


def test_admin_target_check_order(isolated_db):
    """404, then self (409), then admin target (403), then last admin (409)."""
    remote = _remote(_app())
    a, s = _admin()
    r = remote.post("/api/admin/users/9999/deactivate", headers=_h(s))
    assert r.status_code == 404
    r = remote.post(f"/api/admin/users/{a['id']}/deactivate", headers=_h(s))
    assert r.status_code == 409 and "your own account" in r.json()["error"]["message"]
    with pytest.raises(ForbiddenError):
        auth_service.admin_set_active(a["id"], False, actor_id=None)
    with pytest.raises(ConflictError):
        auth_service.admin_set_active(a["id"], False, actor_id=None, at_pc=True)


def test_guarded_write_refuses_the_second_of_two(isolated_db):
    """Two admins deactivating each other: the second write is refused (the
    check and the write are one statement, so they can't interleave)."""
    a = auth_service.grant_admin_local("a@example.com")
    b = auth_service.grant_admin_local("b@example.com")
    assert db.auth_deactivate_user_keeping_an_admin(a["id"]) is True
    assert db.auth_deactivate_user_keeping_an_admin(b["id"]) is False
    assert db.auth_get_user(b["id"])["is_active"] == 1
    m = auth_service.add_user("m@example.com")
    assert db.auth_deactivate_user_keeping_an_admin(m["id"]) is True   # not an admin
    assert db.auth_deactivate_user_keeping_an_admin(9999) is False


def test_service_guards_and_cli_path_unchanged(isolated_db):
    a = auth_service.grant_admin_local("a@example.com")
    with pytest.raises(ConflictError):
        auth_service.admin_set_active(a["id"], False, actor_id=None, at_pc=True)
    with pytest.raises(NotFoundError):
        auth_service.admin_revoke_sessions(4242, actor_id=None)
    # The CLI recovery path (deactivate_user without keep_an_admin) is not guarded.
    assert not auth_service.deactivate_user(a["id"])["is_active"]


def test_local_owner_manages_users_with_auth_off(isolated_db):
    c = loopback_client(_app("off"))
    m, _ = _member()
    r = c.get("/api/admin/users")
    assert r.status_code == 200 and not r.json()["users"][0]["is_self"]
    r = c.post(f"/api/admin/users/{m['id']}/deactivate", headers=LOCAL_POST)
    assert r.status_code == 200 and not r.json()["is_active"]
    assert [e["user_id"] for e in _audit("user.deactivate")] == [None]
    # Off mode serves loopback only.
    assert _remote(_app("off")).get("/api/admin/users").status_code == 403


# --- revoke admin ------------------------------------------------------------------

def test_revoke_admin_makes_a_normal_active_member(isolated_db):
    a, _s = _admin()
    b, bs = _admin("second@example.com")
    extra = auth_service.create_session(b["id"])
    row = auth_service.revoke_admin(b["id"], actor_id=a["id"], at_pc=True)
    assert row["id"] == b["id"] and not row["is_admin"] and row["is_active"]
    assert row["active_sessions"] == 0 and not row["is_self"]
    assert row["permissions"] == sorted(auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS)
    stored = db.auth_get_user(b["id"])
    assert stored["is_admin"] == 0 and stored["is_active"] == 1
    # Sessions ended: no cached admin session survives.
    assert auth_service.resolve_session(bs["session_token"]) is None
    assert auth_service.resolve_session(extra["session_token"]) is None
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.revoke_admin")] == \
        [(a["id"], f"user {b['id']}")]
    # A fresh sign-in is a member's: no admin.* permission, no override.
    p = auth_service.resolve_session(auth_service.create_session(b["id"])["session_token"])
    assert not p["is_admin"] and not p["admin_override"]
    assert not any(x.startswith("admin.") for x in p["permissions"])


def test_grant_admin_restores_a_demoted_admin(isolated_db):
    a, _s = _admin()
    b, _bs = _admin("second@example.com")
    auth_service.revoke_admin(b["id"], actor_id=a["id"], at_pc=True)
    again = auth_service.grant_admin_local("second@example.com")
    assert again["id"] == b["id"] and again["is_admin"] and again["is_active"]


def test_revoke_admin_gives_defaults_only_to_an_empty_account(isolated_db):
    _admin()
    b = auth_service.grant_admin_local("b@example.com")
    for p in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS:
        db.auth_revoke_permission(b["id"], p)
    db.auth_grant_permission(b["id"], "admin.users")   # a stale admin row doesn't count
    assert auth_service.revoke_admin(b["id"], at_pc=True)["permissions"] == \
        sorted(auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS)
    # A member permission already stored: kept as is, nothing added.
    c = auth_service.grant_admin_local("c@example.com")
    for p in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS:
        db.auth_revoke_permission(c["id"], p)
    db.auth_grant_permission(c["id"], "media.stream")
    assert auth_service.revoke_admin(c["id"], at_pc=True)["permissions"] == ["media.stream"]


def test_revoke_admin_refusals(isolated_db):
    a, _s = _admin()
    m, _ms = _member()
    with pytest.raises(NotFoundError):
        auth_service.revoke_admin(4242, at_pc=True)
    with pytest.raises(ConflictError, match="isn't an admin"):
        auth_service.revoke_admin(m["id"], at_pc=True)
    b = auth_service.grant_admin_local("b@example.com")
    with pytest.raises(ConflictError, match="your own admin rights"):
        auth_service.revoke_admin(b["id"], actor_id=b["id"], at_pc=True)
    with pytest.raises(ForbiddenError):
        auth_service.revoke_admin(b["id"], actor_id=a["id"])   # away from the PC
    auth_service.revoke_admin(b["id"], at_pc=True)
    # a is now the only active admin.
    with pytest.raises(ConflictError, match="last active admin"):
        auth_service.revoke_admin(a["id"], at_pc=True)
    assert db.auth_get_user(a["id"])["is_admin"] == 1
    assert len(_audit("user.revoke_admin")) == 1
    # An inactive admin doesn't count towards the last one, and can be demoted.
    c = auth_service.grant_admin_local("c@example.com")
    auth_service.deactivate_user(c["id"])
    assert not auth_service.revoke_admin(c["id"], at_pc=True)["is_admin"]
    assert db.auth_get_user(c["id"])["is_active"] == 0


def test_revoke_admin_guarded_write_refuses_the_second_of_two(isolated_db):
    a = auth_service.grant_admin_local("a@example.com")
    b = auth_service.grant_admin_local("b@example.com")
    assert db.auth_revoke_admin_keeping_an_admin(a["id"]) is True
    assert db.auth_revoke_admin_keeping_an_admin(b["id"]) is False
    assert db.auth_get_user(b["id"])["is_admin"] == 1
    assert db.auth_revoke_admin_keeping_an_admin(a["id"]) is False   # not an admin now
    assert db.auth_revoke_admin_keeping_an_admin(9999) is False
    # Against a concurrent deactivate too: with only b and c active admins, a
    # deactivate of c and a demote of b can't both pass.
    c = auth_service.grant_admin_local("c@example.com")
    assert db.auth_deactivate_user_keeping_an_admin(c["id"]) is True
    assert db.auth_revoke_admin_keeping_an_admin(b["id"]) is False


def test_revoke_admin_route_pc_only_and_member_forbidden(isolated_db):
    remote, local = _remote(_app()), loopback_client(_app())
    a, s = _admin()
    b, bs = _admin("second@example.com")
    m, ms = _member()
    r = remote.post(f"/api/admin/users/{b['id']}/revoke-admin", headers=_h(s))
    assert r.status_code == 403 and r.json()["error"]["message"] == auth_service.ADMIN_AT_PC_ONLY
    r = local.post(f"/api/admin/users/{b['id']}/revoke-admin", headers=_h(ms))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    r = local.post(f"/api/admin/users/{b['id']}/revoke-admin", headers=_h(s, csrf=False))
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert db.auth_get_user(b["id"])["is_admin"] == 1 and auth_service.resolve_session(bs["session_token"])
    assert not _audit("user.revoke_admin")
    r = local.post(f"/api/admin/users/{a['id']}/revoke-admin", headers=_h(s))
    assert r.status_code == 409 and "your own admin rights" in r.json()["error"]["message"]
    r = local.post(f"/api/admin/users/{m['id']}/revoke-admin", headers=_h(s))
    assert r.status_code == 409 and "isn't an admin" in r.json()["error"]["message"]
    assert local.post("/api/admin/users/9999/revoke-admin", headers=_h(s)).status_code == 404
    r = local.post(f"/api/admin/users/{b['id']}/revoke-admin", headers=_h(s))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.headers["pragma"] == "no-cache"
    body = r.json()
    assert body["id"] == b["id"] and not body["is_admin"] and body["is_active"]
    assert auth_service.resolve_session(bs["session_token"]) is None
    # The local owner (auth off) can't demote the last active admin either.
    r = loopback_client(_app("off")).post(f"/api/admin/users/{a['id']}/revoke-admin", headers=LOCAL_POST)
    assert r.status_code == 409 and "last active admin" in r.json()["error"]["message"]
    assert db.auth_get_user(a["id"])["is_admin"] == 1


def test_cli_revoke_admin(isolated_db, capsys):
    from api.__main__ import main
    a = auth_service.grant_admin_local("a@example.com")
    b = auth_service.grant_admin_local("b@example.com")
    s = auth_service.create_session(b["id"])
    assert main(["revoke-admin", "B@Example.com"]) == 0
    out = capsys.readouterr().out
    assert "b@example.com is no longer an admin" in out and out.count("\n") == 1
    assert s["session_token"] not in out
    assert not db.auth_get_user(b["id"])["is_admin"] and db.auth_get_user(b["id"])["is_active"]
    assert [e["user_id"] for e in _audit("user.revoke_admin")] == [None]
    assert main(["revoke-admin", "b@example.com"]) == 2
    assert "isn't an admin" in capsys.readouterr().err
    assert main(["revoke-admin", "ghost@example.com"]) == 2
    assert "No such user" in capsys.readouterr().err
    assert main(["revoke-admin", a["email"]]) == 2
    assert "last active admin" in capsys.readouterr().err
    assert db.auth_get_user(a["id"])["is_admin"] == 1


# --- audit view --------------------------------------------------------------------

def test_audit_newest_first_paged_and_filtered(isolated_db):
    for i in range(7):
        auth_service.write_audit(1 if i % 2 else 2, "user.add" if i < 5 else "logout", f"n {i}")
    page = auth_service.audit_page(3)
    assert [e["detail"] for e in page["events"]] == ["n 6", "n 5", "n 4"]
    assert page["next_before_id"] == page["events"][-1]["id"]
    assert set(page["actions"]) == {"user.add", "logout"}
    page2 = auth_service.audit_page(3, before_id=page["next_before_id"])
    assert [e["detail"] for e in page2["events"]] == ["n 3", "n 2", "n 1"]
    last = auth_service.audit_page(3, before_id=page2["next_before_id"])
    assert [e["detail"] for e in last["events"]] == ["n 0"] and last["next_before_id"] is None
    assert [e["detail"] for e in auth_service.audit_page(50, action="logout")["events"]] == \
        ["n 6", "n 5"]
    assert [e["detail"] for e in auth_service.audit_page(50, user_id=2)["events"]] == \
        ["n 6", "n 4", "n 2", "n 0"]
    assert auth_service.audit_page(50, action="user.add", user_id=1)["events"][0]["detail"] == "n 3"
    assert len(auth_service.audit_page(10 ** 6)["events"]) == 7   # clamped, not an error


def test_audit_page_is_bounded(isolated_db):
    for i in range(auth_service.AUDIT_PAGE_MAX + 5):
        db.auth_insert_audit(None, "x", str(i))
    page = auth_service.audit_page(10 ** 6)
    assert len(page["events"]) == auth_service.AUDIT_PAGE_MAX
    assert page["next_before_id"] is not None


def test_audit_details_scrubbed_on_the_way_out(isolated_db):
    # Written straight to the table, as a row from before a scrub rule would be.
    raw = ("key sk-abcdefghijklmnopqrstuvwxyz0123456789 token "
           "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_- file C:\\Users\\bob\\library.db "
           "and /home/bob/.baihe/library.db url https://example.com/x?key=1 "
           "ip 203.0.113 ip6 2001:db8:1::/48")
    db.auth_insert_audit(3, "login.success", raw)
    detail = auth_service.audit_page(5)["events"][0]["detail"]
    for leaked in ("sk-abc", "AbCdEfGhIjKlMnOp", "Users", "bob", "example.com", "key=1"):
        assert leaked not in detail
    assert "ip 203.0.113" in detail and "2001:db8:1::/48" in detail   # coarse prefixes kept


def test_audit_route(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, ms = _member()
    r = c.get("/api/admin/audit", headers=_h(s))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.headers["pragma"] == "no-cache"
    body = r.json()
    ids = [e["id"] for e in body["events"]]
    assert ids == sorted(ids, reverse=True) and body["events"][0]["action"] == "session.create"
    assert set(body["events"][0]) == {"id", "ts", "user_id", "action", "detail"}
    for secret in (s["session_token"], s["csrf_token"], ms["session_token"],
                   auth_service._hash(s["session_token"])):
        assert secret not in r.text
    r = c.get("/api/admin/audit", params={"action": "user.add", "limit": 1}, headers=_h(s))
    assert [e["detail"] for e in r.json()["events"]] == [f"user {m['id']}"]
    assert r.json()["next_before_id"] is None
    r = c.get("/api/admin/audit", params={"user_id": m["id"]}, headers=_h(s))
    assert {e["user_id"] for e in r.json()["events"]} == {m["id"]}
    for bad in ({"limit": 0}, {"limit": auth_service.AUDIT_PAGE_MAX + 1}, {"before_id": 0},
                {"user_id": "x"}, {"action": "a" * 81}):
        assert c.get("/api/admin/audit", params=bad, headers=_h(s)).status_code == 422


def test_audit_is_read_only(isolated_db):
    c = _remote(_app())
    _a, s = _admin()
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert c.request(method, "/api/admin/audit", headers=_h(s)).status_code == 405


@pytest.mark.parametrize("stored, shown", [
    ("jane.doe@gmail.com", "j***@gmail.com"),
    ("a@example.com", "***@example.com"),            # one-character local part: nothing of it
    ("ab@example.com", "a***@example.com"),
    ("nobody-at-all", "***"),                         # no "@"
    ("@example.com", "***@example.com"),
    ("émile李@例え.jp", "é***@例え.jp"),                # unicode
])
def test_refused_sign_in_email_masked_on_read_but_stored_in_full(isolated_db, stored, shown):
    db.auth_insert_audit(None, "login.denied", f"not_allowlisted ip 203.0.113 email {stored}")
    detail = auth_service.audit_page(5)["events"][0]["detail"]
    assert detail == f"not_allowlisted ip 203.0.113 email {shown}"
    if stored.split("@")[0]:   # something before the "@" (or no "@"): never returned whole
        assert stored not in detail
    assert auth_service.list_audit(5)[0]["detail_redacted"].endswith(f"email {stored}")


def test_masked_email_through_the_route_and_other_rows(isolated_db):
    c = _remote(_app())
    _a, s = _admin()
    db.auth_insert_audit(None, "login.denied", "not_allowlisted ip 198.51.100 email stranger@gmail.com")
    db.auth_insert_audit(None, "note", "contact someone.else@example.org please")
    r = c.get("/api/admin/audit", headers=_h(s))
    assert r.status_code == 200
    assert "stranger@gmail.com" not in r.text and "someone.else@example.org" not in r.text
    details = [e["detail"] for e in r.json()["events"]]
    assert "not_allowlisted ip 198.51.100 email s***@gmail.com" in details
    assert "contact s***@example.org please" in details


def test_signed_out_and_non_admin_cannot_read_the_audit(isolated_db):
    c = _remote(_app())
    db.auth_insert_audit(None, "login.denied", "not_allowlisted email stranger@gmail.com")
    r = c.get("/api/admin/audit")
    assert r.status_code == 401 and "stranger" not in r.text
    _m, s = _member()
    r = c.get("/api/admin/audit", headers=_h(s))
    assert r.status_code == 403 and "stranger" not in r.text


def test_every_user_id_route_is_admin_users_or_pc_only(isolated_db):
    for auth in ("on", "off"):
        found = [(p, d) for _r, p, _m, d in api_auth.iter_route_declarations(_app(auth))
                 if "{user_id}" in p]
        assert found
        for path, decls in found:
            assert decls in ([("permission", "admin.users")], [("permission", "admin.users.read")],
                             [("local_only", None)]), path


def _set_flags(user_id, **flags):
    with contextlib.closing(db.get_conn()) as conn:
        for k, v in flags.items():
            conn.execute(f"UPDATE users SET {k} = ? WHERE id = ?", (v, user_id))
        conn.commit()


def test_guarded_write_reads_null_and_nonzero_flags_like_the_service(isolated_db):
    a = auth_service.grant_admin_local("a@example.com")
    b = auth_service.grant_admin_local("b@example.com")
    # b's flags are 2/2: truthy, so the service treats b as an active admin, and so does the guard.
    _set_flags(b["id"], is_admin=2, is_active=2)
    assert auth_service.resolve_session(auth_service.create_session(b["id"])["session_token"])
    assert db.auth_deactivate_user_keeping_an_admin(a["id"]) is True
    assert db.auth_deactivate_user_keeping_an_admin(b["id"]) is False
    # NULL flags are off: a NULL-admin is not an admin, a NULL-active admin is not active.
    m = auth_service.add_user("m@example.com")
    _set_flags(m["id"], is_admin=None)
    assert db.auth_deactivate_user_keeping_an_admin(m["id"]) is True
    _set_flags(a["id"], is_active=None)
    assert db.auth_deactivate_user_keeping_an_admin(b["id"]) is False   # a doesn't count
    _set_flags(a["id"], is_active=1)
    assert db.auth_deactivate_user_keeping_an_admin(b["id"]) is True


@pytest.mark.parametrize("action", ["deactivate", "revoke-sessions"])
def test_deactivate_and_revoke_end_the_users_open_event_stream(isolated_db, monkeypatch, action):
    from services import event_stream_service as ev
    monkeypatch.setattr(ev, "MAX_STREAM_SECONDS", 30.0)
    monkeypatch.setattr(ev, "HEARTBEAT_SECONDS", 0.3)
    monkeypatch.setattr(ev, "JOB_SWEEP_SECONDS", 0.2)
    monkeypatch.setattr(ev, "MIN_BATCH_SECONDS", 0.01)
    monkeypatch.setattr(ev, "AUTH_RECHECK_SECONDS", 0.0)
    _a, s = _admin()
    m, ms = _member()
    admin_client, member_client = _remote(_app()), _remote(_app())
    answers, acted_at = [], []

    def act():
        deadline = time.time() + 20
        while ev.open_count() < 1 and time.time() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        answers.append(admin_client.post(f"/api/admin/users/{m['id']}/{action}",
                                         headers=_h(s)).status_code)
        acted_at.append(time.time())
    t = threading.Thread(target=act, daemon=True)
    t.start()
    r = member_client.get("/api/events", headers=_h(ms, csrf=False))
    ended = time.time()
    t.join(20)
    assert r.status_code == 200 and answers == [200]
    # Ended by the action (the next session re-check), long before the 30 s cap.
    assert -1 < ended - acted_at[0] < 10
    assert ev.open_count() == 0


# --- rights toggles ----------------------------------------------------------------

def _rights_url(user_id, permission="engines.paid"):
    return f"/api/admin/users/{user_id}/permissions/{permission}"


def test_list_names_the_member_permissions_in_order(isolated_db):
    c = _remote(_app())
    _a, s = _admin()
    r = c.get("/api/admin/users", headers=_h(s))
    assert r.json()["member_permissions"] == list(auth_service.MEMBER_PERMISSIONS)
    assert not set(auth_service.MEMBER_PERMISSIONS) & set(auth_service.ADMIN_FLAG_PERMISSIONS)


def test_remote_admin_gives_and_takes_a_members_right_with_audit(isolated_db):
    """The single-port sign-in setup: a member account may be changed from
    away, as deactivate may, and the change applies to the member's next request."""
    c = _remote(_app())
    a, s = _admin()
    m, ms = _member()
    r = c.post(_rights_url(m["id"]), headers=_h(s))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    row = r.json()
    assert "engines.paid" in row["permissions"] and row["id"] == m["id"] and not row["is_self"]
    assert "engines.paid" in auth_service.effective_permissions(m["id"])
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("permission.grant")] == [
        (a["id"], f"user {m['id']}: engines.paid")]
    r = c.delete(_rights_url(m["id"]), headers=_h(s))
    assert r.status_code == 200 and "engines.paid" not in r.json()["permissions"]
    assert "engines.paid" not in auth_service.effective_permissions(m["id"])
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("permission.revoke")] == [
        (a["id"], f"user {m['id']}: engines.paid")]
    # A household default can be taken too, and the member's sessions stay.
    r = c.delete(_rights_url(m["id"], "lines.edit"), headers=_h(s))
    assert r.status_code == 200 and "lines.edit" not in r.json()["permissions"]
    assert auth_service.resolve_session(ms["session_token"], touch=False)


def test_rights_toggle_needs_csrf(isolated_db):
    c = _remote(_app())
    _a, s = _admin()
    m, _ = _member()
    for method in ("POST", "DELETE"):
        r = c.request(method, _rights_url(m["id"], "lines.read"), headers=_h(s, csrf=False))
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert set(auth_service.effective_permissions(m["id"])) == set(
        auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS)
    assert not _audit("permission.grant") and not _audit("permission.revoke")


@pytest.mark.parametrize("permission", ["admin.users", "admin.users.read", "media.upload",
                                        "nope", "ENGINES.PAID", "engines.paid "])
def test_rights_toggle_refuses_unknown_and_admin_only_permissions(isolated_db, permission):
    c = loopback_client(_app())
    _a, s = _admin()
    m, _ = _member()
    for method in ("POST", "DELETE"):
        r = c.request(method, _rights_url(m["id"], permission), headers=_h(s))
        assert r.status_code == 422, (method, r.status_code)
        assert r.json()["error"]["message"] == "Unknown permission."
    assert c.post(_rights_url(m["id"], "x" * 41), headers=_h(s)).status_code == 422
    assert set(auth_service.effective_permissions(m["id"])) == set(
        auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS)
    assert not _audit("permission.grant") and not _audit("permission.revoke")


def test_rights_toggle_never_touches_an_admin_or_the_caller(isolated_db):
    """No self-lockout and no admin made or unmade: an admin account (the
    caller's own included) is refused at the PC too, before any write."""
    a, s = _admin()
    b = auth_service.grant_admin_local("b@example.com")
    for c in (_remote(_app()), loopback_client(_app())):
        for target, msg in ((a, "own rights"), (b, "every right")):
            for method in ("POST", "DELETE"):
                r = c.request(method, _rights_url(target["id"], "lines.edit"), headers=_h(s))
                assert r.status_code == 409 and msg in r.json()["error"]["message"]
    for uid in (a["id"], b["id"]):
        assert db.auth_get_user(uid)["is_admin"] == 1
        assert set(auth_service.effective_permissions(uid)) == set(auth_service.PERMISSIONS)
        assert "lines.edit" in db.auth_get_permissions(uid)
    assert not _audit("permission.grant") and not _audit("permission.revoke")
    # The local owner (sign-in off) has no account, so only the admin rule applies.
    r = loopback_client(_app("off")).post(_rights_url(b["id"]), headers=LOCAL_POST)
    assert r.status_code == 409
    assert "engines.paid" not in db.auth_get_permissions(b["id"])


def test_rights_toggle_refuses_unknown_and_inactive_users(isolated_db):
    c = _remote(_app())
    _a, s = _admin()
    assert c.post(_rights_url(9999), headers=_h(s)).status_code == 404
    for bad in ("0", "-1", str(2 ** 70), "abc"):
        assert c.post(_rights_url(bad), headers=_h(s)).status_code == 422
    m, _ = _member()
    auth_service.deactivate_user(m["id"])
    r = c.post(_rights_url(m["id"]), headers=_h(s))
    assert r.status_code == 409 and "Activate" in r.json()["error"]["message"]
    assert "engines.paid" not in db.auth_get_permissions(m["id"])
    assert not _audit("permission.grant") and not _audit("permission.revoke")


def test_member_cannot_toggle_rights_even_their_own(isolated_db):
    c = _remote(_app())
    m, ms = _member()
    for method in ("POST", "DELETE"):
        r = c.request(method, _rights_url(m["id"]), headers=_h(ms))
        assert r.status_code == 403
    assert "engines.paid" not in auth_service.effective_permissions(m["id"])


def test_taking_extension_send_revokes_the_members_device_tokens(isolated_db):
    from services import device_token_service
    c = _remote(_app())
    _a, s = _admin()
    m, _ = _member()
    assert c.post(_rights_url(m["id"], "extension.send"), headers=_h(s)).status_code == 200
    device_token_service.create_token({"user_id": m["id"], "permissions": ["extension.send"]},
                                      "Laptop")
    assert [t["status"] for t in device_token_service.list_own(m["id"])] == ["active"]
    assert c.delete(_rights_url(m["id"], "extension.send"), headers=_h(s)).status_code == 200
    assert [t["status"] for t in device_token_service.list_own(m["id"])] == ["revoked"]


def test_local_owner_toggles_rights_with_auth_off(isolated_db):
    c = loopback_client(_app("off"))
    m, _ = _member()
    r = c.post(_rights_url(m["id"], "media.import_url"), headers=LOCAL_POST)
    assert r.status_code == 200 and "media.import_url" in r.json()["permissions"]
    assert [e["user_id"] for e in _audit("permission.grant")] == [None]


def test_taking_a_right_rechecks_the_members_open_streams_at_once(isolated_db, monkeypatch):
    from services import event_stream_service as ev
    asked = []
    monkeypatch.setattr(ev, "request_recheck", asked.append)
    c = _remote(_app())
    _a, s = _admin()
    m, _ = _member()
    assert c.post(_rights_url(m["id"], "media.stream"), headers=_h(s)).status_code == 200
    assert asked == []
    assert c.delete(_rights_url(m["id"], "library.read"), headers=_h(s)).status_code == 200
    assert asked == [m["id"]]


# --- a grant-admin landing between the check and the write --------------------------

def test_member_only_writes_skip_an_admin_in_the_same_statement(isolated_db):
    a = auth_service.grant_admin_local("a@example.com")
    b = auth_service.grant_admin_local("b@example.com")
    auth_service.create_session(b["id"])
    assert db.auth_deactivate_user_keeping_an_admin(b["id"], member_only=True) is False
    assert db.auth_delete_user_sessions(b["id"], member_only=True) == 0
    assert db.auth_get_user(b["id"])["is_active"] == 1 and db.auth_list_sessions(b["id"])
    m, _ = _member()
    assert db.auth_delete_user_sessions(m["id"], member_only=True) == 1
    assert db.auth_deactivate_user_keeping_an_admin(m["id"], member_only=True) is True
    assert db.auth_get_user(a["id"])["is_active"] == 1


@pytest.mark.parametrize("action", ["deactivate", "revoke-sessions"])
def test_remote_action_on_a_member_promoted_meanwhile_is_refused(isolated_db, monkeypatch, action):
    """The route read the target as a member; `python -m api grant-admin`
    promoted it before the write. Away from the PC the write must miss."""
    c = _remote(_app())
    _a, s = _admin()
    m, _ms = _member()
    stale = db.auth_get_user(m["id"])
    auth_service.grant_admin_local(m["email"])
    real = auth_service._require_user
    monkeypatch.setattr(auth_service, "_require_user",
                        lambda uid: stale if uid == m["id"] else real(uid))
    before = len(auth_service.list_audit(500))
    r = c.post(f"/api/admin/users/{m['id']}/{action}", headers=_h(s))
    assert r.status_code == 403 and "only be changed at the PC" in r.json()["error"]["message"]
    row = db.auth_get_user(m["id"])
    assert row["is_admin"] == 1 and row["is_active"] == 1
    assert db.auth_list_sessions(m["id"])
    assert len(auth_service.list_audit(500)) == before


def test_remote_key_removal_on_a_member_promoted_meanwhile_is_refused(isolated_db, tmp_path,
                                                                      monkeypatch):
    pytest.importorskip("cryptography")
    from db import member_keys
    from services import member_key_service
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(tmp_path / ".env"))
    monkeypatch.delenv(member_key_service.SECRET_ENV, raising=False)
    c = _remote(_app())
    _a, s = _admin()
    m, _ms = _member()
    member_key_service.save(m["id"], "0123456789abcdef0123456789abcdef.AbCdEfGhIjKlMnOpQrStUvWx")
    auth_service.grant_admin_local(m["email"])
    real = auth_service._require_pc_for_admin
    calls = []

    def first_check_sees_a_member(row, at_pc):
        calls.append(at_pc)
        if len(calls) > 1:
            real(row, at_pc)
    monkeypatch.setattr(auth_service, "_require_pc_for_admin", first_check_sees_a_member)
    r = c.delete(f"/api/admin/users/{m['id']}/ollama-key", headers=_h(s))
    assert r.status_code == 403 and len(calls) == 2
    assert member_keys.get(m["id"], "ollama") is not None
    assert not _audit("member_key.remove")


# --- paid-engine spending per member ---------------------------------------------

def _limit_url(user_id):
    return f"/api/admin/users/{user_id}/paid-limit"


def _spend_rows():
    with contextlib.closing(db.get_conn()) as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT user_id, estimated_cost_usd FROM usage_log ORDER BY id")]


def _paid_member(email="kid@example.com", limit=None):
    m, ms = _member(email)
    auth_service.grant_permission(m["id"], "engines.paid")
    if limit is not None:
        auth_service.admin_set_paid_limit(m["id"], limit)
    return m, ms


def test_a_paid_call_is_logged_for_the_account_it_ran_for(isolated_db):
    """A request's own user, a job's starter, and no one (the PC owner) when neither applies."""
    from jobs.job_runner import wait_for_job_threads
    from jobs import job_launch
    from lib import acting
    m, _ = _paid_member()
    db.log_usage(None, "claude", "m", "translate", 1, 1, 0.25)
    token = acting.bind_request()
    try:
        acting.note_acting_principal(auth_service.member_principal(m["id"]))
        db.log_usage(None, "claude", "m", "translate", 1, 1, 0.5)
        # The job records its starter here and logs from its own thread.
        assert job_launch.start_job("paid-attr", lambda: db.log_usage(
            None, "claude", "m", "translate", 1, 1, 0.75))
    finally:
        acting.unbind_request(token)
    assert wait_for_job_threads(5)
    assert _spend_rows() == [(None, 0.25), (m["id"], 0.5), (m["id"], 0.75)]
    assert db.get_month_spend_by_user() == {m["id"]: 1.25}


def test_a_members_pending_batches_count_against_their_own_limit(isolated_db):
    from lib.errors import UnsupportedOperationError
    from services import paid_job_service
    m, _ = _paid_member(limit=5.0)
    did = db.create_drama(title_zh="D")
    with db.spending_for(m["id"]):
        db.create_bulk_job(did, "claude", "m", "submitted", [], estimated_usd=4.0)
        # The library has no cap; the member's own $1 left is what refuses it.
        with pytest.raises(UnsupportedOperationError, match="your own monthly limit"):
            paid_job_service.hold_bulk_spend(paid_job_service.bulk_hold_key(did, "flag"), 2.0)
        assert paid_job_service._bulk_holds == {}
        assert not paid_limits.paid_limit_reached(m["id"])
        db.log_usage(None, "claude", "m", "translate", 1, 1, 1.0)
    assert db.get_month_spend_by_user() == {m["id"]: 5.0}
    assert paid_limits.paid_limit_reached(m["id"])


def test_people_list_shows_each_accounts_spend_and_the_members_limit(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, _ = _paid_member(limit=5)
    with db.spending_for(m["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 1.5)
    with db.spending_for(a["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 0.5)
    rows = {u["id"]: u for u in c.get("/api/admin/users", headers=_h(s)).json()["users"]}
    assert (rows[m["id"]]["month_paid_spend_usd"], rows[m["id"]]["monthly_paid_cap_usd"]) == (1.5, 5.0)
    assert (rows[a["id"]]["month_paid_spend_usd"], rows[a["id"]]["monthly_paid_cap_usd"]) == (0.5, None)


def test_remote_admin_sets_and_clears_a_members_limit_with_audit(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, _ = _member()
    r = c.post(_limit_url(m["id"]), headers=_h(s), json={"monthly_cap_usd": 12.5})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["monthly_paid_cap_usd"] == 12.5
    r = c.post(_limit_url(m["id"]), headers=_h(s), json={"monthly_cap_usd": None})
    assert r.status_code == 200 and r.json()["monthly_paid_cap_usd"] is None
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.paid_limit")] == [
        (a["id"], f"user {m['id']}: none"), (a["id"], f"user {m['id']}: $12.50")]   # newest first


@pytest.mark.parametrize("value", [0, -1, 100001, "5", True])
def test_a_limit_must_be_a_positive_amount(isolated_db, value):
    c = loopback_client(_app())
    _a, s = _admin()
    m, _ = _member()
    assert c.post(_limit_url(m["id"]), headers=_h(s), json={"monthly_cap_usd": value}).status_code == 422
    assert db.auth_get_user(m["id"])["monthly_paid_cap_usd"] is None


def test_an_admin_has_no_limit_of_their_own(isolated_db):
    c = loopback_client(_app())
    a, s = _admin()
    other, _ = _admin("second@example.com")
    for target in (a, other):
        r = c.post(_limit_url(target["id"]), headers=_h(s), json={"monthly_cap_usd": 5})
        assert r.status_code == 409
    assert not _audit("user.paid_limit")


def _job_limit_url(user_id):
    return f"/api/admin/users/{user_id}/job-limit"


def test_remote_admin_sets_and_clears_a_members_daily_job_limit_with_audit(isolated_db):
    c = _remote(_app())
    a, s = _admin()
    m, _ = _member()
    r = c.post(_job_limit_url(m["id"]), headers=_h(s), json={"jobs_per_day": 5})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert (r.json()["daily_job_limit"], r.json()["jobs_today"]) == (5, 0)
    r = c.post(_job_limit_url(m["id"]), headers=_h(s), json={"jobs_per_day": None})
    assert r.status_code == 200 and r.json()["daily_job_limit"] is None
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.job_limit")] == [
        (a["id"], f"user {m['id']}: none"), (a["id"], f"user {m['id']}: 5 a day")]


@pytest.mark.parametrize("value", [0, -1, 10001, "5", True, 2.5])
def test_a_daily_job_limit_must_be_a_whole_number_above_zero(isolated_db, value):
    c = loopback_client(_app())
    _a, s = _admin()
    m, _ = _member()
    assert c.post(_job_limit_url(m["id"]), headers=_h(s), json={"jobs_per_day": value}).status_code == 422


def test_an_admin_has_no_daily_job_limit(isolated_db):
    c = loopback_client(_app())
    a, s = _admin()
    other, _ = _admin("second@example.com")
    for target in (a, other):
        assert c.post(_job_limit_url(target["id"]), headers=_h(s), json={"jobs_per_day": 5}).status_code == 409
    assert not _audit("user.job_limit")


_PAID_TEXT = {"text": "你好", "engine": "claude", "source_language": "zh", "target_language": "en"}


def test_a_member_over_their_limit_loses_paid_engines_until_it_is_raised(isolated_db):
    c = _remote(_app())
    m, ms = _paid_member(limit=1)
    with db.spending_for(m["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 0.6)
    assert "engines.paid" in auth_service.resolve_session(ms["session_token"], touch=False)["permissions"]
    with db.spending_for(m["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 0.4)
    assert "engines.paid" not in auth_service.resolve_session(ms["session_token"], touch=False)["permissions"]
    assert "engines.paid" not in auth_service.member_principal(m["id"])["permissions"]
    # The right itself stays given: the People screen still shows it ticked.
    assert "engines.paid" in auth_service.effective_permissions(m["id"])
    me = c.get("/api/auth/me", headers=_h(ms)).json()
    assert me["paid_limit_reached"] is True and "engines.paid" not in me["permissions"]
    r = c.post("/api/translate", headers=_h(ms), json=_PAID_TEXT)
    assert r.status_code == 403
    assert r.json()["error"] == {"code": "forbidden", "message": paid_limits.PAID_LIMIT_MESSAGE,
                                 "details": {"reason": "paid_limit_reached"}}
    auth_service.admin_set_paid_limit(m["id"], 3)
    assert "engines.paid" in auth_service.resolve_session(ms["session_token"], touch=False)["permissions"]


def test_a_member_without_the_right_still_gets_the_plain_refusal(isolated_db):
    c = _remote(_app())
    m, ms = _member()
    auth_service.admin_set_paid_limit(m["id"], 1)
    with db.spending_for(m["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 2)
    r = c.post("/api/translate", headers=_h(ms), json=_PAID_TEXT)
    assert r.status_code == 403 and r.json()["error"]["message"] != paid_limits.PAID_LIMIT_MESSAGE


def test_paid_work_for_a_member_over_their_limit_is_refused_before_each_call(isolated_db, free_engine):
    from lib.errors import UnsupportedOperationError
    from services import translate_run_service
    m, _ = _paid_member(limit=1)
    with db.spending_for(m["id"]):
        translate_run_service.refuse_when_cap_spent("claude", False, None)
        db.log_usage(None, "claude", "m", "translate", 1, 1, 1)
        with pytest.raises(UnsupportedOperationError, match="monthly spending limit"):
            translate_run_service.refuse_when_cap_spent("claude", False, None)
        translate_run_service.refuse_when_cap_spent(free_engine, False, None)   # a free engine is not capped
    translate_run_service.refuse_when_cap_spent("claude", False, None)       # the PC owner's own work goes on


def test_a_job_that_crosses_its_starters_limit_is_stopped(isolated_db):
    import background_jobs
    from jobs import job_launch
    from services import ownership_service, paid_job_service  # noqa: F401  (registers the stop)
    m, _ = _paid_member(limit=1)
    seen = {}

    def work():
        for _ in range(3):
            db.log_usage(None, "claude", "m", "translate", 1, 1, 0.6)
            if background_jobs.is_cancel_requested("over-limit"):
                seen["stopped_after"] = len(_spend_rows())
                raise background_jobs.JobCancelled()

    token = acting.bind_request()
    try:
        acting.note_acting_principal(auth_service.member_principal(m["id"]))
        assert job_launch.start_job("over-limit", work)
    finally:
        acting.unbind_request(token)
    from jobs.job_runner import wait_for_job_threads
    assert wait_for_job_threads(5)
    assert seen == {"stopped_after": 2}
    assert background_jobs.get_status("over-limit")["status"] == "cancelled"


# --- add a person ---------------------------------------------------------------

def test_admin_at_the_pc_adds_a_person_with_the_household_rights(isolated_db):
    a, s = _admin()
    r = loopback_client(_app()).post("/api/admin/users", headers=_h(s),
                                     json={"email": " New@Example.com ", "display_name": "  Kid\n Two "})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert (body["email"], body["display_name"]) == ("new@example.com", "Kid Two")
    assert body["is_active"] and not body["is_admin"] and not body["has_google_binding"]
    assert sorted(body["permissions"]) == sorted(auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS)
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.add")] == \
        [(a["id"], f"user {body['id']}")]
    assert _audit("permission.grant") == []


def test_adding_a_person_can_give_the_browser_extension_right(isolated_db):
    c = loopback_client(_app("off"))
    r = c.post("/api/admin/users", headers=LOCAL_POST,
               json={"email": "pc2@example.com", "extension_send": True})
    assert r.status_code == 200
    uid = r.json()["id"]
    assert "extension.send" in r.json()["permissions"]
    assert "extension.send" in auth_service.effective_permissions(uid)
    assert [e["detail_redacted"] for e in _audit("permission.grant")] == [f"user {uid}: extension.send"]
    assert _audit("user.add")[0]["user_id"] is None   # the owner at the PC, sign-in off


def test_adding_a_person_is_refused_away_from_the_pc(isolated_db):
    """Proxied (remote Host) and on the household listener alike: 403 with
    the PC-only text, nothing written, and no hint whether the email exists."""
    _a, s = _admin()
    auth_service.add_user("taken@example.com")
    for email in ("new@example.com", "taken@example.com"):
        for preset in ("member", "admin"):
            body = {"email": email, "preset": preset}
            r = _remote(_app()).post("/api/admin/users", headers=_h(s), json=body)
            assert r.status_code == 403
            assert r.json()["error"]["message"] == auth_service.ADD_AT_PC_ONLY
            r = _household_client().post("/api/admin/users", headers=_household_h(s), json=body)
            assert r.status_code == 403
            assert r.json()["error"]["message"] == auth_service.ADD_AT_PC_ONLY
    assert auth_service.find_user_by_email("new@example.com") is None
    assert len(_audit("user.add")) == 1


def test_adding_a_person_checks_the_email_and_refuses_a_duplicate(isolated_db):
    c = loopback_client(_app("off"))
    assert c.post("/api/admin/users", headers=LOCAL_POST,
                  json={"email": "kid@example.com"}).status_code == 200
    r = c.post("/api/admin/users", headers=LOCAL_POST, json={"email": "KID@example.com"})
    assert r.status_code == 409
    for bad in ({"email": "not-an-email"}, {"email": ""}, {"email": "a@b.co", "is_admin": True},
                {"email": "a@b.co", "display_name": "x" * 101}, {"email": "a@b.co", "extension_send": "yes"}):
        assert c.post("/api/admin/users", headers=LOCAL_POST, json=bad).status_code in (400, 422), bad
    assert [u["email"] for u in auth_service.list_users()] == ["kid@example.com"]


def test_the_default_member_preset_never_makes_an_admin(isolated_db):
    r = loopback_client(_app("off")).post("/api/admin/users", headers=LOCAL_POST,
                                          json={"email": "kid@example.com"})
    assert not db.auth_get_user(r.json()["id"])["is_admin"]
    assert not any(p.startswith("admin.") for p in r.json()["permissions"])


def test_adding_a_paid_member_gives_paid_engines_with_their_own_limit(isolated_db):
    a, s = _admin()
    r = loopback_client(_app()).post("/api/admin/users", headers=_h(s),
                                     json={"email": "kim@example.com", "preset": "paid", "monthly_paid_cap_usd": 5})
    assert r.status_code == 200
    body = r.json()
    assert not body["is_admin"] and body["monthly_paid_cap_usd"] == 5.0
    assert sorted(body["permissions"]) == sorted(auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS + ("engines.paid",))
    assert [e["detail_redacted"] for e in _audit("permission.grant")] == [f"user {body['id']}: engines.paid"]
    assert [e["detail_redacted"] for e in _audit("user.paid_limit")] == [f"user {body['id']}: $5.00"]


def test_adding_a_person_checks_the_preset_and_its_limit_before_writing(isolated_db):
    c = loopback_client(_app("off"))
    for bad in ({"email": "kim@example.com", "preset": "paid"},
                {"email": "kim@example.com", "preset": "paid", "monthly_paid_cap_usd": 0},
                {"email": "kim@example.com", "preset": "paid", "monthly_paid_cap_usd": 100001},
                {"email": "kim@example.com", "preset": "paid", "monthly_paid_cap_usd": "5"},
                {"email": "kim@example.com", "monthly_paid_cap_usd": 5},
                {"email": "kim@example.com", "preset": "admin", "monthly_paid_cap_usd": 5},
                {"email": "kim@example.com", "preset": "owner"}):
        assert c.post("/api/admin/users", headers=LOCAL_POST, json=bad).status_code in (400, 422), bad
    assert auth_service.list_users() == []
    assert _audit("user.add") == []


def test_admin_at_the_pc_adds_an_admin(isolated_db):
    a, s = _admin()
    r = loopback_client(_app()).post("/api/admin/users", headers=_h(s),
                                     json={"email": "second@example.com", "display_name": "Second",
                                           "preset": "admin", "extension_send": True})
    assert r.status_code == 200
    body = r.json()
    assert body["is_admin"] and body["is_active"] and body["monthly_paid_cap_usd"] is None
    assert sorted(body["permissions"]) == sorted(auth_service.PERMISSIONS)
    assert db.auth_get_user(a["id"])["is_admin"]   # adding an admin never touches the others
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.grant_admin")] == \
        [(a["id"], f"user {body['id']}")]
    # No member right is stored beyond the household defaults, so a later demotion leaves nothing extra.
    assert "extension.send" not in db.auth_get_permissions(body["id"])


def test_grant_admin_has_the_safety_of_the_pc_command(isolated_db):
    from services import device_token_service
    m, ms = _member()
    auth_service.grant_permission(m["id"], "extension.send")
    device_token_service.create_token({"user_id": m["id"], "permissions": ["extension.send"]}, "Laptop")
    with pytest.raises(ForbiddenError):
        auth_service.grant_admin(m["id"], at_pc=False)
    assert not db.auth_get_user(m["id"])["is_admin"] and _audit("user.grant_admin") == []
    with pytest.raises(NotFoundError):
        auth_service.grant_admin(999, at_pc=True)
    auth_service.grant_admin(m["id"], at_pc=True)
    assert db.auth_get_user(m["id"])["is_admin"]
    # A device added away from the PC as a member never becomes an admin's device, and each device signs in again.
    assert [t["status"] for t in device_token_service.list_own(m["id"])] == ["revoked"]
    assert db.auth_list_sessions(m["id"]) == []
    with pytest.raises(ConflictError):
        auth_service.grant_admin(m["id"], at_pc=True)
    other, _ = _member("other@example.com")
    auth_service.deactivate_user(other["id"])
    with pytest.raises(ConflictError):
        auth_service.grant_admin(other["id"], at_pc=True)
    assert len(_audit("user.grant_admin")) == 1


def _settings_app(public_url, auth="on"):
    return create_app(ApiSettings(auth_mode=auth, serve_frontend=False, public_url=public_url), frontend_dist=None)


def test_household_link_is_read_at_the_pc_by_those_who_may_add_people(isolated_db, tmp_path, monkeypatch):
    env = tmp_path / ".env"
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(env))
    _a, s = _admin()
    r = loopback_client(_settings_app("https://baihe-home.example.net")).get("/api/admin/household-link", headers=_h(s))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"public_url": "https://baihe-home.example.net", "restart_needed": False}
    assert loopback_client(_settings_app("")).get("/api/admin/household-link",
                                                  headers=_h(s)).json() == {"public_url": "", "restart_needed": False}
    r = _remote(_settings_app("https://baihe-home.example.net")).get("/api/admin/household-link", headers=_h(s))
    assert r.status_code == 403 and r.json()["error"]["message"] == auth_service.ADD_AT_PC_ONLY
    _m, ms = _member()
    r = loopback_client(_settings_app("https://baihe-home.example.net")).get("/api/admin/household-link", headers=_h(ms))
    assert r.status_code == 403 and "baihe-home" not in r.text


def test_household_link_is_the_saved_name_even_before_a_restart(isolated_db, tmp_path, monkeypatch):
    env = tmp_path / ".env"
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(env))
    _a, s = _admin()
    env.write_text("BAIHE_PUBLIC_URL=https://baihe-new.example.net\n", encoding="utf-8")
    assert loopback_client(_settings_app("")).get("/api/admin/household-link", headers=_h(s)).json() == \
        {"public_url": "https://baihe-new.example.net", "restart_needed": True}
    # Saved and loaded agree: nothing to restart.
    assert loopback_client(_settings_app("https://baihe-new.example.net")).get(
        "/api/admin/household-link", headers=_h(s)).json() == {"public_url": "https://baihe-new.example.net", "restart_needed": False}
    # A hand-edited name start-up would refuse is never sent; the loaded one is.
    env.write_text("BAIHE_PUBLIC_URL=http://203.0.113.10\n", encoding="utf-8")
    assert loopback_client(_settings_app("https://baihe-home.example.net")).get(
        "/api/admin/household-link", headers=_h(s)).json() == {"public_url": "https://baihe-home.example.net", "restart_needed": False}


# --- delete a person ------------------------------------------------------------

def test_admin_at_the_pc_deletes_a_deactivated_member_for_good(isolated_db):
    from db import device_tokens
    from db import member_keys
    a, s = _admin()
    m, ms = _member()
    did = db.create_drama(title_zh="t", owner_user_id=m["id"])
    c = loopback_client(_app())
    r = c.delete(f"/api/admin/users/{m['id']}", headers=_h(s))
    assert r.status_code == 409 and r.json()["error"]["message"] == "Deactivate the account first."
    assert db.auth_get_user(m["id"])
    assert c.post(f"/api/admin/users/{m['id']}/deactivate", headers=_h(s)).status_code == 200
    # Rows the deactivation already cleared, put back to show the delete takes them too.
    member_keys.put(m["id"], "ollama", "ciphertext", "1234", time.time())
    device_tokens.insert_under_cap(m["id"], "pc", "hash", time.time(), None, cap=5)
    r = c.delete(f"/api/admin/users/{m['id']}", headers=_h(s))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"user_id": m["id"], "deleted": True}
    assert db.auth_get_user(m["id"]) is None
    assert auth_service.resolve_session(ms["session_token"]) is None
    with contextlib.closing(db.get_conn()) as conn:
        for table in ("auth_sessions", "user_permissions", "extension_device_tokens", "member_api_keys"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?",
                                (m["id"],)).fetchone()[0] == 0, table
    # The title stays, still naming the old id; adding the email again makes a new account.
    assert db.get_drama(did)["owner_user_id"] == m["id"]
    assert auth_service.add_user(m["email"])["id"] > m["id"]
    assert [(e["user_id"], e["detail_redacted"]) for e in _audit("user.delete")] == \
        [(a["id"], f"user {m['id']}")]
    assert c.delete(f"/api/admin/users/{m['id']}", headers=_h(s)).status_code == 404


def test_an_admin_can_delete_a_deactivated_member_from_away(isolated_db):
    _a, s = _admin()
    m, _ = _member()
    active = _remote(_app()).delete(f"/api/admin/users/{m['id']}", headers=_h(s))
    assert active.status_code == 409   # still active: deactivate first
    auth_service.deactivate_user(m["id"])
    r = _household_client().delete(f"/api/admin/users/{m['id']}", headers=_household_h(s))
    assert r.status_code == 200 and r.json() == {"user_id": m["id"], "deleted": True}
    assert _remote(_app()).delete("/api/admin/users/4242", headers=_h(s)).status_code == 404


def test_set_display_name_from_away_on_members_and_admins(isolated_db):
    a, s = _admin()
    m, _ = _member()
    c = _remote(_app())
    r = c.post(f"/api/admin/users/{m['id']}/display-name", json={"display_name": "  Kid   One "}, headers=_h(s))
    assert r.status_code == 200 and r.json()["display_name"] == "Kid One"
    r = c.post(f"/api/admin/users/{a['id']}/display-name", json={"display_name": "Alex"}, headers=_h(s))
    assert r.status_code == 200 and r.json()["display_name"] == "Alex"
    r = c.post(f"/api/admin/users/{m['id']}/display-name", json={"display_name": ""}, headers=_h(s))
    assert r.json()["display_name"] == ""
    assert c.post(f"/api/admin/users/{m['id']}/display-name", json={"display_name": "x" * 101},
                  headers=_h(s)).status_code == 422
    assert c.post("/api/admin/users/4242/display-name", json={"display_name": "A"},
                  headers=_h(s)).status_code == 404
    assert all("Kid" not in e["detail_redacted"] and "Alex" not in e["detail_redacted"]
               for e in _audit("user.rename"))
    assert db.auth_get_user(m["id"]) and not _audit("user.delete")


def test_deleting_a_person_refuses_self_admins_and_unknown_ids(isolated_db):
    a, s = _admin()
    b, _ = _admin("second@example.com")
    auth_service.deactivate_user(b["id"])
    c = loopback_client(_app())
    r = c.delete(f"/api/admin/users/{a['id']}", headers=_h(s))
    assert r.status_code == 409 and r.json()["error"]["message"] == "You can't delete your own account."
    r = c.delete(f"/api/admin/users/{b['id']}", headers=_h(s))
    assert r.status_code == 409 and r.json()["error"]["message"] == "Remove their admin rights first."
    assert c.delete("/api/admin/users/4242", headers=_h(s)).status_code == 404
    assert c.delete(f"/api/admin/users/{b['id']}", headers=_h(s, csrf=False)).status_code == 403
    assert db.auth_get_user(a["id"]) and db.auth_get_user(b["id"]) and not _audit("user.delete")


def test_delete_refuses_an_account_reactivated_after_the_check(isolated_db, monkeypatch):
    """The DELETE itself re-checks inactive and non-admin, so an activate
    landing between the service's check and the write keeps the account."""
    m, _ = _member()
    auth_service.deactivate_user(m["id"])
    real = db.auth_delete_inactive_member
    detached = []

    def reactivate_then_delete(uid):
        db.auth_update_user(uid, is_active=1)
        return real(uid)
    monkeypatch.setattr(db, "auth_delete_inactive_member", reactivate_then_delete)
    monkeypatch.setattr(db, "detach_shared_glossary_owner_groups", detached.append)
    with pytest.raises(ConflictError):
        auth_service.admin_delete_user(m["id"])
    assert db.auth_get_user(m["id"])["is_active"] == 1 and not _audit("user.delete")
    assert detached == []   # a refused delete leaves their shared glossary groups linked


def test_signed_in_accounts_never_reach_each_others_watch_bookmarks(isolated_db):
    c = _remote(_app())
    d = db.create_drama(title_en="Stream")
    (_, a), (_, b) = _member(), _member("other@example.com")
    url = f"/api/reader/dramas/{d}/bookmarks"
    mine = c.post(url, json={"at_seconds": 3, "note": "a's"}, headers=_h(a)).json()["id"]
    assert [x["note"] for x in c.get(url, headers=_h(a)).json()["bookmarks"]] == ["a's"]
    assert c.get(url, headers=_h(b)).json()["bookmarks"] == []
    assert c.patch(f"{url}/{mine}", json={"note": "b's"}, headers=_h(b)).status_code == 404
    assert c.delete(f"{url}/{mine}", headers=_h(b)).status_code == 404
    assert c.get(url, headers=_h(a)).json()["bookmarks"][0]["note"] == "a's"


def test_deleting_an_account_deletes_its_watch_bookmarks_only(isolated_db):
    d = db.create_drama(title_en="Stream")
    m, _ = _member()
    other, _ = _member("other@example.com")
    for uid in (0, m["id"], other["id"]):
        db.add_watch_bookmark(d, uid, 5.0, "", 10)
    auth_service.deactivate_user(m["id"])
    auth_service.admin_delete_user(m["id"])
    assert db.list_watch_bookmarks(d, m["id"]) == []
    assert db.list_watch_bookmarks(d) and db.list_watch_bookmarks(d, other["id"])


def test_deleting_an_account_deletes_its_chapter_marks_only(isolated_db):
    d = db.create_drama(title_en="Comic", media_type="manga")
    m, _ = _member()
    other, _ = _member("other@example.com")
    for uid in (0, m["id"], other["id"]):
        db.set_chapter_marks(d, ["c1"], read=True, user_id=uid)
    auth_service.deactivate_user(m["id"])
    auth_service.admin_delete_user(m["id"])
    assert db.get_chapter_marks(d, m["id"]) == {}
    assert db.get_chapter_marks(d) and db.get_chapter_marks(d, other["id"])



def test_a_member_sees_their_own_limits_and_nobody_elses(isolated_db):
    from jobs import user_caps
    c = _remote(_app())
    a, s = _admin()
    m, ms = _paid_member(limit=2)
    other, _ = _paid_member("other@example.com", limit=9)
    user_caps.set_jobs_per_day(m["id"], 5)
    user_caps.count_daily_start(m["id"])
    db.create_drama(title_en="Mine", owner_user_id=m["id"])
    db.create_drama(title_en="Theirs", owner_user_id=other["id"])
    with db.spending_for(m["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 0.5)
    with db.spending_for(other["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 4.0)
    me = c.get("/api/auth/me", headers=_h(ms)).json()
    assert me["limits"] == {"daily_job_limit": 5, "jobs_today": 1, "monthly_paid_cap_usd": 2.0,
                            "month_paid_spend_usd": 0.5, "title_limit": 200, "titles_owned": 1}
    assert "limits" not in c.get("/api/auth/me", headers=_h(s)).json()
    fresh, fs = _member("new@example.com")
    assert c.get("/api/auth/me", headers=_h(fs)).json()["limits"] == {
        "daily_job_limit": None, "jobs_today": 0, "monthly_paid_cap_usd": None,
        "month_paid_spend_usd": 0.0, "title_limit": 200, "titles_owned": 0}


def test_spend_just_under_the_cap_is_not_shown_as_the_cap(isolated_db):
    c = _remote(_app())
    m, ms = _paid_member(limit=5)
    with db.spending_for(m["id"]):
        db.log_usage(None, "claude", "m", "translate", 1, 1, 4.996)
    assert c.get("/api/auth/me", headers=_h(ms)).json()["limits"]["month_paid_spend_usd"] == 4.99


def test_the_generated_types_say_me_may_leave_limits_out(monkeypatch):
    # me() deletes `limits` and `preferences` when None, so the frontend types must not
    # promise them; every other served field stays required.
    from tools import export_openapi
    monkeypatch.setenv("BAIHE_API_AUTH", "off")
    schema = export_openapi.build_document()["components"]["schemas"]["MeResponse"]
    assert {"limits", "preferences"}.isdisjoint(schema["required"])
    assert {"permissions", "own_ollama_key", "user"} <= set(schema["required"])
    assert schema["properties"]["limits"] == {"$ref": "#/components/schemas/MemberLimits",
                                              "title": "Limits", "x-omitted-when-none": True}
