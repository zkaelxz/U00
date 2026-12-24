"""Phone setup file: export carries only the listed fields, import is checked whole before it changes anything and is PC-only."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from services import phone_sites_service as sites_svc
from sources import phone_sites, store

SITE_A = {"name": "Site A", "popular_url": "https://a.example.test/top", "latest_url": "https://a.example.test/new", "lang": "en"}
SITE_B = {"name": "Site B", "popular_url": "", "latest_url": "https://b.example.test/new", "lang": "ko"}


def _file(sites=(), hosts=()):
    return {"version": 1, "phone_sites": list(sites), "allowed_hosts": list(hosts)}


def test_export_has_only_the_listed_fields(client):
    client.post("/api/sources/phone-sites", json=SITE_A)
    store.set_setting("import_allowed_hosts", ["one.example.test"])
    body = client.get("/api/sources/phone-setup/export").json()
    assert body == {**_file([SITE_A], ["one.example.test"]), "extension_sites": []}


def test_import_merges_skips_duplicates_and_reports_counts(client):
    client.post("/api/sources/phone-sites", json=SITE_A)
    store.set_setting("import_allowed_hosts", ["one.example.test"])
    r = client.post("/api/sources/phone-setup/import", json={"file": _file([SITE_A, SITE_B], ["One.Example.test", "two.example.test"])})
    assert r.status_code == 200
    assert r.json() == {"sites_added": 1, "sites_skipped": 1, "hosts_added": 1, "extension_sites_added": 0}
    assert [s["name"] for s in phone_sites.rows()] == ["Site A", "Site B"]
    assert store.get_setting("import_allowed_hosts") == ["one.example.test", "two.example.test"]


def test_import_replace_swaps_everything(client):
    client.post("/api/sources/phone-sites", json=SITE_A)
    store.set_setting("import_allowed_hosts", ["old.example.test"])
    r = client.post("/api/sources/phone-setup/import", json={"file": _file([SITE_B], ["new.example.test"]), "replace": True})
    assert r.json() == {"sites_added": 1, "sites_skipped": 0, "hosts_added": 1, "extension_sites_added": 0}
    assert [s["name"] for s in phone_sites.rows()] == ["Site B"]
    assert store.get_setting("import_allowed_hosts") == ["new.example.test"]


def test_replace_keeps_the_id_of_a_site_that_stays(client):
    """Followed titles are synced under the site's id."""
    ids = [client.post("/api/sources/phone-sites", json=s).json()["id"] for s in (SITE_A, SITE_B)]
    for sites in ([{**SITE_B, "name": "Renamed"}], [SITE_B, SITE_A]):
        client.post("/api/sources/phone-setup/import", json={"file": _file(sites), "replace": True})
    assert [(s["id"], s["name"]) for s in phone_sites.rows()] == list(zip(ids, ("Site A", "Site B")))


def test_a_bad_row_leaves_everything_as_it_was(client):
    client.post("/api/sources/phone-sites", json=SITE_A)
    store.set_setting("import_allowed_hosts", ["keep.example.test"])
    for bad in (_file([SITE_B, {**SITE_B, "name": "Bad", "popular_url": "ftp://x.example.test/a"}]),
                _file([SITE_B], ["not a host"]),
                _file([{"name": "No list", "lang": "en"}])):
        r = client.post("/api/sources/phone-setup/import", json={"file": bad, "replace": True})
        assert r.status_code == 422
    assert [s["name"] for s in phone_sites.rows()] == ["Site A"]
    assert store.get_setting("import_allowed_hosts") == ["keep.example.test"]


def test_the_limits_apply_to_the_whole_result(client):
    for i in range(sites_svc.MAX_SITES):
        client.post("/api/sources/phone-sites", json={**SITE_A, "name": f"S{i}", "popular_url": f"https://s{i}.example.test/l", "latest_url": ""})
    r = client.post("/api/sources/phone-setup/import", json={"file": _file([SITE_B])})
    assert r.status_code == 422
    assert len(phone_sites.rows()) == sites_svc.MAX_SITES
    assert client.post("/api/sources/phone-setup/import", json={"file": _file([SITE_B]), "replace": True}).status_code == 200


def test_unknown_fields_and_versions_are_refused(client):
    assert client.post("/api/sources/phone-setup/import", json={"file": {**_file(), "secret": "x"}}).status_code == 422
    assert client.post("/api/sources/phone-setup/import", json={"file": {**_file(), "version": 2}}).status_code == 422


def test_import_writes_an_audit_row_with_counts_only(client):
    from services import auth_service
    client.post("/api/sources/phone-setup/import", json={"file": _file([SITE_A], ["secret-looking.example.test"])})
    rows = [a for a in auth_service.list_audit(50) if a["action"] == "phone_setup.import"]
    assert rows and "example.test" not in str(rows[0])


def test_only_the_pc_can_use_it(isolated_db):
    from tests.test_api_admin_users import _admin, _app, _h, _remote
    c = _remote(_app())
    _a, admin = _admin()
    assert c.get("/api/sources/phone-setup/export", headers=_h(admin)).status_code == 403
    assert c.post("/api/sources/phone-setup/import", json={"file": _file([SITE_A])}, headers=_h(admin)).status_code == 403
    assert phone_sites.rows() == []


def test_a_failed_write_part_way_rolls_the_whole_import_back(client, monkeypatch):
    client.post("/api/sources/phone-sites", json=SITE_A)
    store.set_setting("import_allowed_hosts", ["keep.example.test"])
    real_add, calls = phone_sites.add, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return real_add(*args, **kwargs)

    monkeypatch.setattr(phone_sites, "add", flaky)
    two = _file([SITE_B, {**SITE_B, "name": "Site C", "latest_url": "https://c.example.test/new"}], ["new.example.test"])
    assert client.post("/api/sources/phone-setup/import", json={"file": two, "replace": True}).status_code == 500
    assert len(calls) == 2  # the failure really happened part-way through
    assert [s["name"] for s in phone_sites.rows()] == ["Site A"]
    assert store.get_setting("import_allowed_hosts") == ["keep.example.test"]
