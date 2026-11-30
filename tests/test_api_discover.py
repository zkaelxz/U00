"""Discover catalog API (Migration Slice 55). Mocked; no network or LLM."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


import db
from api.schemas import DramaDetail

BODY = {"title_original": "余情", "title_en": "Lingering", "language": "zh",
        "media_type": "audio_drama"}


def _code(r):
    return r.json()["error"]["code"]


def test_crud_flow(local_client):
    r = local_client.post("/api/discover/titles", json=BODY)
    assert r.status_code == 201
    tid = r.json()["id"]
    g = local_client.get("/api/discover/titles", params={"q": "Linger", "language": "zh"}).json()
    assert g["total"] == 1 and g["titles"][0]["id"] == tid
    assert local_client.post(f"/api/discover/titles/{tid}/delete", json={"confirm": True}).json() == \
        {"deleted": True, "id": tid}
    assert local_client.get("/api/discover/titles").json()["titles"] == []


def test_create_rejects_unknown_and_invalid(local_client):
    assert local_client.post("/api/discover/titles", json={**BODY, "id": 3}).status_code == 422
    assert local_client.post("/api/discover/titles", json={**BODY, "media_type": "x"}).status_code == 422
    assert local_client.post("/api/discover/titles", json={**BODY, "language": "en"}).status_code == 422
    assert local_client.post("/api/discover/titles",
                       json={**BODY, "title_en": "x" * 301}).status_code == 422
    assert db.list_known_titles() == []


def test_delete_confirm_and_404(local_client):
    tid = local_client.post("/api/discover/titles", json=BODY).json()["id"]
    assert local_client.post(f"/api/discover/titles/{tid}/delete", json={}).status_code == 422
    assert local_client.post(f"/api/discover/titles/{tid}/delete",
                       json={"confirm": False}).status_code == 422
    assert len(db.list_known_titles()) == 1
    r = local_client.post("/api/discover/titles/999/delete", json={"confirm": True})
    assert r.status_code == 404 and _code(r) == "not_found"


def test_seed_idempotent(local_client):
    a = local_client.post("/api/discover/titles/seed").json()
    b = local_client.post("/api/discover/titles/seed").json()
    assert a["added"] > 0 and b["added"] == 0 and a["total"] == b["total"]


def test_import_and_duplicate_409(local_client):
    tid = local_client.post("/api/discover/titles", json=BODY).json()["id"]
    r = local_client.post(f"/api/discover/titles/{tid}/import-to-library")
    assert r.status_code == 201
    drama_id = r.json()["id"]
    assert set(r.json()) == set(DramaDetail.model_fields)
    r2 = local_client.post(f"/api/discover/titles/{tid}/import-to-library")
    assert r2.status_code == 409 and _code(r2) == "conflict"
    assert r2.json()["error"]["details"] == {"drama_id": drama_id}
    assert local_client.post("/api/discover/titles/777/import-to-library").status_code == 404


def test_platforms_and_search_links(local_client):
    p = local_client.get("/api/discover/platforms", params={"language": "zh"})
    assert p.status_code == 200 and p.json()["platforms"]
    assert local_client.get("/api/discover/platforms", params={"language": "q"}).status_code == 422
    s = local_client.get("/api/discover/search-links", params={"q": "女将军", "format": "novel"})
    assert s.status_code == 200 and s.json()["links"]
    assert local_client.get("/api/discover/search-links", params={"q": ""}).status_code == 422
    a = local_client.get("/api/discover/search-links", params={"q": "x", "genre": "any"})
    assert a.status_code == 200 and not any("bq=" in l["url"] for l in a.json()["links"])
    assert local_client.get("/api/discover/search-links", params={"q": "x", "genre": "zz"}).status_code == 422
    assert local_client.get("/api/discover/search-links",
                      params={"q": "x", "format": "zz"}).status_code == 422


def test_no_path_or_secret_in_responses(local_client, isolated_db):
    local_client.post("/api/discover/titles/seed")
    tid = local_client.post("/api/discover/titles", json=BODY).json()["id"]
    texts = [
        local_client.get("/api/discover/titles").text,
        local_client.get("/api/discover/platforms").text,
        local_client.post(f"/api/discover/titles/{tid}/import-to-library").text,
        local_client.post(f"/api/discover/titles/{tid}/import-to-library").text,
        local_client.post("/api/discover/titles/999/delete", json={"confirm": True}).text,
    ]
    for t in texts:
        assert str(isolated_db) not in t
        assert "/home/" not in t and "api_key" not in t.lower()


def test_all_genres_search_is_for_admins_only(isolated_db):
    from fastapi.testclient import TestClient
    from api import auth as api_auth
    from api.server import create_app
    from api.api_config import ApiSettings
    from services import auth_service

    app = create_app(ApiSettings(auth_mode="on", serve_frontend=False), frontend_dist=None)
    c = TestClient(app, base_url="https://baihe.example.com", client=("203.0.113.9", 5000),
                   raise_server_exceptions=False)

    def get(user, genre):
        s = auth_service.create_session(user["id"], "pytest", "203.0.113.9")
        h = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}"}
        return c.get("/api/discover/search-links", params={"q": "x", "genre": genre}, headers=h)

    member = auth_service.add_user("kid@example.com")
    assert get(member, "any").status_code == 403
    assert get(member, "baihe").status_code == 200
    admin = auth_service.grant_admin_local("admin@example.com")
    assert get(admin, "any").status_code == 200
