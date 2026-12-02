"""Site labels: the Grab list carries language, type and labels, and the owner's private extension sites join it."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from lib.errors import ExtensionOnlyError
from services import extension_bridge_service, sources_extension_service, sources_registry_service
from sources import store

PRIVATE_A = {"name": "Site A", "url": "https://a.example.test/", "lang": "ko", "content_type": "manhwa",
             "screenshot_only": True, "extension_only": True}
PRIVATE_B = {"name": "Site B", "url": "https://b.example.test/", "lang": "ja", "content_type": "novel",
             "screenshot_only": False, "extension_only": False}


def _import(client, entries, replace=False):
    return client.post("/api/sources/phone-setup/import",
                       json={"file": {"version": 1, "extension_sites": entries}, "replace": replace})


def test_adapter_sites_carry_language_and_type_and_an_audio_drama_has_its_own_type(isolated_db):
    sites = extension_bridge_service.sites_payload()["sites"]
    assert sites and all({"lang", "content_type", "labels", "kind"} <= set(s) for s in sites)
    assert any(s["content_type"] == "audio_drama" for s in sites)
    assert {s["kind"] for s in sites} <= {"comic", "novel", "video"}
    assert [(s["lang"], s["content_type"]) for s in sites] == sorted((s["lang"], s["content_type"]) for s in sites)


def test_without_the_private_list_nothing_extra_shows(isolated_db):
    names = {s["name"] for s in extension_bridge_service.sites_payload()["sites"]}
    assert "Site A" not in names
    assert all(not s["labels"] for s in extension_bridge_service.sites_payload()["sites"])


def test_a_private_entry_appears_with_its_labels(client):
    assert _import(client, [PRIVATE_A, PRIVATE_B]).json()["extension_sites_added"] == 2
    by_name = {s["name"]: s for s in extension_bridge_service.sites_payload()["sites"]}
    assert by_name["Site A"]["labels"] == ["Extension only", "Screenshot only"]
    assert (by_name["Site A"]["lang"], by_name["Site A"]["content_type"]) == ("ko", "manhwa")
    assert by_name["Site B"]["labels"] == []


def test_an_http_or_duplicate_host_entry_is_not_listed_twice(client):
    _import(client, [{**PRIVATE_A, "url": "http://a.example.test/"}, PRIVATE_B, {**PRIVATE_B, "name": "Again"}])
    names = [s["name"] for s in extension_bridge_service.sites_payload()["sites"] if s["name"].startswith(("Site", "Again"))]
    assert names == ["Site B"]


def test_only_extension_only_entries_stop_a_pasted_link(client):
    _import(client, [PRIVATE_A, PRIVATE_B])
    with pytest.raises(ExtensionOnlyError):
        sources_extension_service.require_url_not_extension_only("https://m.a.example.test/x")
    sources_extension_service.require_url_not_extension_only("https://b.example.test/x")


def test_the_sources_table_gets_the_private_rows_first(client):
    before = [x["host"] for x in sources_registry_service.get_settings()["extension_sites"]]
    _import(client, [PRIVATE_A])
    rows = sources_registry_service.get_settings()["extension_sites"]
    assert rows[0]["host"] == "a.example.test" and rows[0]["screenshot_only"] is True
    assert [r["host"] for r in rows[1:]] == before  # the built-in rows stay, none doubled


def test_export_round_trips_and_replace_swaps_the_list(client):
    _import(client, [PRIVATE_A])
    assert client.get("/api/sources/phone-setup/export").json()["extension_sites"] == [PRIVATE_A]
    _import(client, [PRIVATE_B], replace=True)
    assert client.get("/api/sources/phone-setup/export").json()["extension_sites"] == [PRIVATE_B]


@pytest.mark.parametrize("bad", [
    {"lang": "fr"}, {"content_type": "comic"}, {"url": "ftp://x.example.test/"}, {"url": "https://u:p@x.example.test/"},
    {"url": "https://com/"},
    {"name": "  "},
])
def test_a_bad_entry_changes_nothing(client, bad):
    _import(client, [PRIVATE_A])
    assert _import(client, [PRIVATE_B, {**PRIVATE_B, **bad}], replace=True).status_code in (422, 400)
    assert client.get("/api/sources/phone-setup/export").json()["extension_sites"] == [PRIVATE_A]


def test_the_list_is_capped(client):
    many = [{**PRIVATE_B, "name": f"S{i}", "url": f"https://s{i}.example.test/"} for i in range(60)]
    assert _import(client, many).status_code == 422
    assert store.get_setting("private_sites") in (None, [])


def test_a_damaged_saved_list_does_not_break_a_merge_import(client):
    store.set_setting("private_sites", [{"url": 5}, "text", {**PRIVATE_A}])
    assert _import(client, [PRIVATE_B]).status_code == 200
    assert client.get("/api/sources/phone-setup/export").json()["extension_sites"] == [PRIVATE_A, PRIVATE_B]
