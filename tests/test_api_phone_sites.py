"""Phone sites (the owner's saved list of sites only a phone can open): validation, limits and who may change it."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from services import phone_sites_service as svc

OK = {"name": "Example Reader", "popular_url": "https://reader.example.test/popular?sort=views", "lang": "en"}


def test_add_list_change_remove(client):
    assert client.get("/api/sources/phone-sites").json() == []
    made = client.post("/api/sources/phone-sites", json=OK)
    assert made.status_code == 200
    body = made.json()
    assert body["url"] == body["popular_url"] == OK["popular_url"] and body["latest_url"] == ""
    assert client.get("/api/sources/phone-sites").json() == [body]
    changed = client.put(f"/api/sources/phone-sites/{body['id']}", json={**OK, "name": "Renamed", "lang": "ko"})
    assert changed.json()["name"] == "Renamed" and changed.json()["lang"] == "ko"
    assert client.delete(f"/api/sources/phone-sites/{body['id']}").status_code == 204
    assert client.get("/api/sources/phone-sites").json() == []


@pytest.mark.parametrize("bad", [
    {"popular_url": "ftp://a.example.test/x"},
    {"popular_url": "javascript:alert(1)"},
    {"popular_url": "https://user:pw@a.example.test/x"},
    {"popular_url": "https://a.example.test/has space"},
    {"popular_url": "https:///nohost"},
    {"lang": "fr"},
    {"name": "   "},
])
def test_refuses_bad_input(client, bad):
    assert client.post("/api/sources/phone-sites", json={**OK, **bad}).status_code == 422
    assert client.get("/api/sources/phone-sites").json() == []


def test_fragment_is_dropped_and_extra_fields_refused(client):
    made = client.post("/api/sources/phone-sites", json={**OK, "popular_url": "https://a.example.test/x#top"})
    assert made.json()["url"] == "https://a.example.test/x"
    assert client.post("/api/sources/phone-sites", json={**OK, "secret": "x"}).status_code == 422


def test_limit_and_unknown_id(client):
    for i in range(svc.MAX_SITES):
        assert client.post("/api/sources/phone-sites", json={**OK, "name": f"S{i}", "popular_url": f"https://s{i}.example.test/list"}).status_code == 200
    assert client.post("/api/sources/phone-sites", json=OK).status_code == 422
    assert client.put("/api/sources/phone-sites/99999", json=OK).status_code == 404
    assert client.delete("/api/sources/phone-sites/99999").status_code == 404


def test_the_fixed_path_is_not_read_as_a_source_name(client):
    assert client.get("/api/sources/phone-sites").status_code == 200


def test_a_duplicate_address_is_refused(client):
    first = client.post("/api/sources/phone-sites", json=OK).json()
    assert client.post("/api/sources/phone-sites", json={**OK, "name": "Other"}).status_code == 422
    second = client.post("/api/sources/phone-sites", json={**OK, "popular_url": "https://b.example.test/x"}).json()
    assert client.put(f"/api/sources/phone-sites/{second['id']}", json=OK).status_code == 422
    assert client.put(f"/api/sources/phone-sites/{first['id']}", json={**OK, "name": "Same address, same site"}).status_code == 200


def test_a_member_may_read_but_not_change_the_list(isolated_db):
    from tests.test_api_admin_users import _admin, _app, _h, _member, _remote
    c = _remote(_app())
    _a, admin = _admin()
    _m, member = _member()
    made = c.post("/api/sources/phone-sites", json=OK, headers=_h(admin))
    assert made.status_code == 200
    assert c.get("/api/sources/phone-sites", headers=_h(member)).status_code == 200
    site = made.json()["id"]
    assert c.post("/api/sources/phone-sites", json=OK, headers=_h(member)).status_code == 403
    assert c.put(f"/api/sources/phone-sites/{site}", json=OK, headers=_h(member)).status_code == 403
    assert c.delete(f"/api/sources/phone-sites/{site}", headers=_h(member)).status_code == 403


def test_a_site_may_have_a_latest_list_only_or_both(client):
    latest = {"name": "Latest Only", "latest_url": "https://latest.example.test/new", "lang": "ko"}
    made = client.post("/api/sources/phone-sites", json=latest).json()
    assert made["popular_url"] == "" and made["url"] == made["latest_url"] == latest["latest_url"]
    both = client.post("/api/sources/phone-sites", json={
        "name": "Both", "popular_url": "https://both.example.test/top", "latest_url": "https://both.example.test/new", "lang": "ja"}).json()
    assert both["url"] == both["popular_url"] and both["latest_url"].endswith("/new")
    assert client.post("/api/sources/phone-sites", json={"name": "None", "lang": "en"}).status_code == 422
    # Either address of an existing site counts as already saved.
    assert client.post("/api/sources/phone-sites", json={**latest, "name": "Again"}).status_code == 422
    assert client.post("/api/sources/phone-sites", json={
        "name": "Cross", "latest_url": both["popular_url"], "lang": "en"}).status_code == 422


def test_a_row_saved_before_the_two_lists_became_its_popular_list(isolated_db):
    from sources import phone_sites, store
    with store.connect() as conn:
        conn.execute("INSERT INTO phone_sites(name, url, popular_url, latest_url, lang, added_at) VALUES('Old', 'https://old.example.test/l', '', '', 'en', 0)")
        conn.execute("INSERT INTO phone_sites(name, url, popular_url, latest_url, lang, added_at) VALUES('New', 'https://n.example.test/l', '', 'https://n.example.test/l', 'en', 0)")
    with store.connect() as conn:
        store._add_missing_columns(conn)
    rows = {r["name"]: r for r in phone_sites.rows()}
    assert rows["Old"]["popular_url"] == "https://old.example.test/l" and rows["Old"]["latest_url"] == ""
    assert rows["New"]["popular_url"] == ""


def test_the_same_address_as_both_lists_is_kept_once(client):
    made = client.post("/api/sources/phone-sites", json={**OK, "latest_url": OK["popular_url"]}).json()
    assert made["popular_url"] == OK["popular_url"] and made["latest_url"] == ""
