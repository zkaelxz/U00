"""Sources search/series routes (API batch 1, spec S-3). Fake adapters on a
scripted transport (tests/test_sources_search_service.py); no network."""
import threading

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
import db
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service
from services import sources_search_service as svc
from sources import registry
from sources.models import ChallengeDetected, FailureReason, SearchResult, SourceUnavailable
from tests.test_sources_search_service import HOST, SECRET, _make, _ok_routes
from tests.job_helpers import wait_for_job


@pytest.fixture
def fakes(isolated_db, monkeypatch):
    classes = {}
    monkeypatch.setattr(registry, "adapter_classes", lambda: dict(classes))
    for jid in (svc.SEARCH_JOB_ID, svc.SERIES_JOB_PREFIX + "alpha"):
        background_jobs.clear_job(jid)
    yield classes
    for jid in list(background_jobs.list_all_jobs()):
        if jid.startswith("sources_"):
            wait_for_job(jid, missing_ok=True)
            background_jobs.clear_job(jid)


@pytest.fixture
def client(fakes):
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False)


def _clean(r):
    assert SECRET not in r.text and db.LIBRARY_DIR not in r.text and "?" not in r.text
    return r.json()


def test_search_flow_partial_failure(client, fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    fakes["beta"] = _make("beta", search_exc=SourceUnavailable("down", retry_after=42.0))
    r = client.post("/api/sources/search", json={"query": "abc"})
    assert r.status_code == 200 and r.json() == {"job_id": "sources_search"}
    wait_for_job("sources_search", missing_ok=True)
    g = client.get("/api/sources/jobs/sources_search/result")
    b = _clean(g)
    assert g.status_code == 200 and b["status"] == "done"
    assert b["result"]["per_source_counts"] == {"alpha": 2, "beta": 0}
    assert b["result"]["errors"]["beta"]["details"]["retry_after"] == 42.0
    assert f"{HOST}/alpha/series/1" in g.text


def test_a_search_remembers_its_covers_for_the_one_who_searched(client, fakes, monkeypatch):
    from services import sources_cover_service as covers
    seen = []
    monkeypatch.setattr(covers, "remember", lambda owner, *a, **k: seen.append(owner))
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    client.post("/api/sources/search", json={"query": "abc"})
    wait_for_job("sources_search", missing_ok=True)
    assert seen and set(seen) == {"pc"}


def test_series_flow_and_challenge_409(client, fakes):
    fakes["alpha"] = _make("alpha")
    r = client.post("/api/sources/alpha/series", json={"series_id": "s1"})
    assert r.status_code == 200 and r.json() == {"job_id": "sources_series_alpha"}
    wait_for_job("sources_series_alpha", missing_ok=True)
    b = _clean(client.get("/api/sources/jobs/sources_series_alpha/result"))
    assert [c["chapter_id"] for c in b["result"]["chapters"]] == ["c1", "c2", "c10"]
    assert (b["source"], b["series_id"]) == ("alpha", "s1")
    from services import sources_list_cache
    sources_list_cache.clear()  # a kept good answer would otherwise hide the challenge
    fakes["alpha"] = _make("alpha", series_exc=ChallengeDetected(
        "challenge", f"{HOST}/p?cf_token={SECRET}", FailureReason.CLOUDFLARE_CHALLENGE))
    client.post("/api/sources/alpha/series", json={"series_id": "s1"})
    wait_for_job("sources_series_alpha", missing_ok=True)
    e = client.get("/api/sources/jobs/sources_series_alpha/result")
    assert e.status_code == 409
    err = _clean(e)["error"]
    assert err["code"] == "conflict" and err["details"]["handoff"] is True
    assert err["details"]["open_url"] == f"{HOST}/p"


def test_second_search_409(client, fakes):
    gate = threading.Event()
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"), on_request=lambda u: gate.wait(5))
    assert client.post("/api/sources/search", json={"query": "abc"}).status_code == 200
    r = client.post("/api/sources/search", json={"query": "abc"})
    assert r.status_code == 409
    gate.set()
    wait_for_job("sources_search", missing_ok=True)


def test_404_422_400(client, fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    idle = client.get("/api/sources/jobs/sources_search/result")
    assert idle.status_code == 200
    assert idle.json()["status"] == "idle" and idle.json()["result"] is None
    assert client.get("/api/sources/jobs/translate_1/result").status_code == 404
    assert client.post("/api/sources/search",
                       json={"query": "abc", "sources": ["nope"]}).status_code == 404
    assert client.post("/api/sources/nope/series", json={"series_id": "s1"}).status_code == 404
    for body in ({"query": ""}, {"query": "https://fake.invalid/x"}, {"query": "a" * 201},
                 {"query": "abc", "url": "https://x"}, {}):
        assert client.post("/api/sources/search", json=body).status_code == 422, body
    for sid in ("http://evil/x", "//169.254.169.254/x", "a@evil.invalid", "", "a" * 201):
        r = client.post("/api/sources/alpha/series", json={"series_id": sid})
        assert r.status_code == 422, sid
    assert background_jobs.get_status("sources_series_alpha") is None
    registry.set_enabled("alpha", False)
    r = client.post("/api/sources/search", json={"query": "abc", "sources": ["alpha"]})
    assert r.status_code == 400


def test_does_not_shadow_catalog_routes(client, fakes):
    fakes["alpha"] = _make("alpha")
    assert client.get("/api/sources/alpha").status_code == 200
    assert client.get("/api/sources/tracked").status_code == 200


def test_auth_on(fakes):
    fakes["alpha"] = _make("alpha", _ok_routes("alpha"))
    c = TestClient(create_app(ApiSettings(auth_mode="on")),
                   base_url="https://baihe.example.com", raise_server_exceptions=False)
    assert c.post("/api/sources/search", json={"query": "abc"}).status_code == 401
    assert c.get("/api/sources/jobs/sources_search/result").status_code == 401
    u = auth_service.add_user("kid@example.com")
    s = auth_service.create_session(u["id"])
    h = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
         api_auth.CSRF_HEADER: s["csrf_token"]}
    assert c.post("/api/sources/search", json={"query": "abc"}, headers=h).status_code == 200
    wait_for_job("sources_search", missing_ok=True)
    assert c.get("/api/sources/jobs/sources_search/result", headers=h).status_code == 200
    auth_service.revoke_permission(u["id"], "library.read")
    assert c.post("/api/sources/alpha/series", json={"series_id": "s1"},
                  headers=h).status_code == 403
    assert c.get("/api/sources/jobs/sources_search/result", headers=h).status_code == 403


def _listing(fakes, name="alpha", kinds=("popular", "latest")):
    cls = _make(name)
    for kind in kinds:
        def lister(self, page=1, _kind=kind):
            if page > 2:
                return []
            return [SearchResult(name, f"{_kind}{page}-{i}", f"{_kind} {page}.{i}",
                                 f"{HOST}/{name}/series/{i}?sig={SECRET}", f"{HOST}/img/{i}.jpg?sig={SECRET}") for i in (1, 2)]
        setattr(cls, kind, lister)
    fakes[name] = cls


def test_browse_lists_a_page_of_popular_without_site_addresses_or_secrets(client, fakes):
    from services import sources_cover_service as covers
    covers._remembered.clear()
    _listing(fakes)
    r = client.post("/api/sources/alpha/browse", json={"kind": "popular", "page": 2})
    assert r.status_code == 200 and r.json() == {"job_id": "sources_browse"}
    wait_for_job("sources_browse", missing_ok=True)
    g = client.get("/api/sources/jobs/sources_browse/result")
    b = _clean(g)
    assert g.status_code == 200 and b["status"] == "done"
    assert [e["series_id"] for e in b["result"]["entries"]] == ["popular2-1", "popular2-2"]
    assert (b["result"]["list"], b["result"]["page"]) == ("popular", 2)
    # Each row's cover is remembered for the one who asked, so the cover route can serve it.
    assert {k[0] for k in covers._remembered} == {"pc"} and len(covers._remembered) == 2


def test_an_empty_first_page_is_an_error_not_the_end_of_the_list(client, fakes):
    cls = _make("alpha")
    cls.popular = lambda self, page=1: []
    fakes["alpha"] = cls
    client.post("/api/sources/alpha/browse", json={"kind": "popular", "page": 1})
    wait_for_job("sources_browse", missing_ok=True)
    b = _clean(client.get("/api/sources/jobs/sources_browse/result"))
    assert b["error"]["details"] == {"reason": "LAYOUT_CHANGED"}
    assert "Nothing could be read" in b["error"]["message"]


def test_a_list_load_gives_up_fast_on_a_dead_site(client, fakes):
    seen = []
    cls = _make("alpha")

    def popular(self, page=1):
        seen.append((self.client.policy.max_retries, self.client.policy.backoff_base, self.client.timeout))
        return [SearchResult("alpha", "a1", "A", f"{HOST}/a1", "")]

    cls.popular = popular
    fakes["alpha"] = cls
    client.post("/api/sources/alpha/browse", json={"kind": "popular"})
    wait_for_job("sources_browse", missing_ok=True)
    assert seen == [(1, 1.0, 8)]


def test_browse_refuses_a_list_the_source_does_not_have_and_bad_pages(client, fakes):
    _listing(fakes, kinds=("popular",))
    assert client.post("/api/sources/alpha/browse", json={"kind": "latest"}).status_code == 400
    assert client.post("/api/sources/alpha/browse", json={"kind": "popular", "page": 0}).status_code == 422
    assert client.post("/api/sources/alpha/browse", json={"kind": "newest"}).status_code == 422
    assert client.post("/api/sources/nope/browse", json={"kind": "popular"}).status_code == 404


def test_browse_passes_filters_to_an_adapter_that_declares_them(client, fakes):
    received = []
    cls = _make("alpha")

    def filter_schema(self):
        return {"genre": ["Action", "Romance"]}

    def popular(self, page=1, filters=None):
        received.append(filters)
        return []

    cls.filter_schema = filter_schema
    cls.popular = popular
    fakes["alpha"] = cls
    r = client.post("/api/sources/alpha/browse", json={"kind": "popular", "filters": {"genre": "Action"}})
    assert r.status_code == 200
    wait_for_job("sources_browse", missing_ok=True)
    assert received == [{"genre": "Action"}]


def test_browse_filter_schema_appears_in_source_summary(client, fakes):
    cls = _make("alpha")
    cls.filter_schema = lambda self: {"genre": ["Action", "Romance"]}
    fakes["alpha"] = cls
    row = next(r for r in client.get("/api/sources").json() if r["name"] == "alpha")
    assert row["filter_schema"] == {"genre": ["Action", "Romance"]}


def test_the_source_list_says_which_lists_a_source_has(client, fakes):
    _listing(fakes, kinds=("latest",))
    row = next(r for r in client.get("/api/sources").json() if r["name"] == "alpha")
    assert (row["supports"]["popular"], row["supports"]["latest"]) == (False, True)


def test_browse_never_opens_a_browser_and_stays_private_to_who_started_it(client, fakes):
    seen = []
    cls = _make("alpha")

    def popular(self, page=1):
        seen.append(self.allow_browser)
        return []
    cls.popular = popular
    fakes["alpha"] = cls
    client.post("/api/sources/alpha/browse", json={"kind": "popular"})
    wait_for_job("sources_browse", missing_ok=True)
    assert seen == [False]
    other = {"user_id": 9, "is_admin": False, "is_local_owner": False, "permissions": ["library.read"]}
    shown = svc.get_job_result("sources_browse", principal=other)
    assert shown["status"] == "idle" and shown["result"] is None
