"""Phone recipes (reader scripts the PC hands phones): who may write, what is refused, and pack versus admin rows."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from sources import phone_recipes as store

BODY = "(function(){return 1})()"


def test_owner_stores_a_script_and_phones_read_it_back(client):
    assert client.get("/api/sources/phone-recipes").json() == []
    made = client.put("/api/sources/phone-recipes/series_page", json={"body": BODY})
    assert made.status_code == 200 and made.json()["version"] == 1
    again = client.put("/api/sources/phone-recipes/series_page", json={"body": BODY + " "})
    assert again.json()["version"] == 2
    [row] = client.get("/api/sources/phone-recipes").json()
    assert row["sha256"] == store.sha256_of(BODY + " ") and row["body"] == BODY + " "
    assert client.delete("/api/sources/phone-recipes/series_page").status_code == 204
    assert client.get("/api/sources/phone-recipes").json() == []


@pytest.mark.parametrize("name", ["other", "series-page"])
def test_unknown_names_are_refused(client, name):
    assert client.put(f"/api/sources/phone-recipes/{name}", json={"body": BODY}).status_code in (404, 422)


def test_too_big_or_empty_bodies_are_refused(client):
    assert client.put("/api/sources/phone-recipes/series_page", json={"body": "x" * (store.MAX_BODY_BYTES + 1)}).status_code == 422
    assert client.put("/api/sources/phone-recipes/series_page", json={"body": ""}).status_code == 422
    assert client.put("/api/sources/phone-recipes/series_page", json={"body": BODY, "x": 1}).status_code == 422


def test_put_recipe_rules(isolated_db):
    sha = store.sha256_of(BODY)
    assert not store.put_recipe("series_page", 1, BODY, "0" * 64, "pack")
    assert not store.put_recipe("nope", 1, BODY, sha, "pack")
    assert not store.put_recipe("series_page", 0, BODY, sha, "pack")
    assert not store.put_recipe("series_page", 1, BODY, sha, "elsewhere")
    assert store.put_recipe("series_page", 2, BODY, sha, "pack")
    assert not store.put_recipe("series_page", 2, BODY, sha, "pack")
    assert not store.put_recipe("series_page", 1, BODY, sha, "admin")
    assert store.put_recipe("series_page", 3, BODY, sha, "admin")
    assert not store.put_recipe("series_page", 4, BODY, sha, "pack")


def test_pack_rows_are_ignored_while_the_pack_switch_is_off(client, monkeypatch):
    from services import content_pack_service
    assert store.put_recipe("chapter_pages", 1, BODY, store.sha256_of(BODY), "pack")
    monkeypatch.setattr(content_pack_service, "enabled", lambda: True)
    assert [r["name"] for r in client.get("/api/sources/phone-recipes").json()] == ["chapter_pages"]
    monkeypatch.setattr(content_pack_service, "enabled", lambda: False)
    assert client.get("/api/sources/phone-recipes").json() == []
