"""The "works only with the browser extension" marker: storage, the write route, the status
fields, and the early stop on every import entry point. Mocked: no network, no real adapter
fetch (any fetch raises)."""

import sqlite3
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
from jobs import job_runner
import db
from api.api_config import ApiSettings
from api.server import create_app
from services import sources_extension_service as ext
from lib import url_guard
from sources import extension_marker, generic_import, ladder, registry, store
from services import chapter_check_service
from sources.base import SourceAdapter

SOURCE = "mh03"
CHAPTER_URL = "https://www.mh03.com/comic_12.html"
OTHER_URL = "https://novel.example/book/1/ch2.html"


@pytest.fixture
def client(isolated_db, monkeypatch):
    monkeypatch.setattr(url_guard.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))])

    def no_network(*a, **kw):
        raise AssertionError("a marked source must not be fetched")

    monkeypatch.setattr(generic_import, "fetch_page", no_network)
    # Adapters override these methods, so patching only the base class would let a general
    # search run every real adapter's search against the network.
    for cls in [SourceAdapter, *registry.adapter_classes().values()]:
        for method in ("search", "get_series", "get_chapters", "get_pages"):
            if cls is SourceAdapter or method in vars(cls):
                monkeypatch.setattr(cls, method, no_network, raising=False)
    yield TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    ids = [jid for jid in background_jobs.list_all_jobs() if jid.startswith(("sources_", "sourceimport_"))]
    # Clearing a record does not stop its thread; a thread still running here
    # writes into the next test's library, and the autouse fixture otherwise
    # joins it for up to 5 s per test.
    assert job_runner.wait_for_job_threads(10.0, set(ids))
    for jid in ids:
        background_jobs.clear_job(jid)


def _mark(client, on=True, note=None):
    body = {"extension_only": on}
    if note is not None:
        body["note"] = note
    return client.post(f"/api/sources/{SOURCE}/extension-only", json=body)


def _assert_stopped(r):
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert err["code"] == "extension_only"
    assert err["message"] == ext.EXTENSION_ONLY_MESSAGE
    assert err["details"] == {"reason": "EXTENSION_ONLY", "help": "settings"}
    assert "http" not in r.text


# --- store -----------------------------------------------------------------

def test_default_is_not_marked(isolated_db):
    assert extension_marker.is_marked(SOURCE) is False
    assert extension_marker.marked_sources() == {}
    assert extension_marker.view(SOURCE)["extension_only"] is False


def test_old_sources_db_gains_the_table(isolated_db):
    # A sources.db from before the marker existed has no such table; opening it adds one.
    path = store.db_path()
    store.connect().close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE source_extension_only")
    conn.commit()
    conn.close()
    store._initialised.discard(__import__("os").path.abspath(path))
    assert extension_marker.is_marked(SOURCE) is False
    extension_marker.mark(SOURCE, 7, "note")
    assert extension_marker.get(SOURCE)["marked_by_user_id"] == 7


def test_mark_keeps_first_date_and_updates_note(isolated_db):
    first = extension_marker.mark(SOURCE, 1, "a")
    time.sleep(0.01)
    again = extension_marker.mark(SOURCE, 2, "b")
    assert again["marked_at"] == first["marked_at"] and again["note"] == "b"
    assert again["marked_by_user_id"] == 1
    extension_marker.clear(SOURCE)
    assert extension_marker.get(SOURCE) is None


def test_note_validation():
    assert extension_marker.clean_note("  hi\x00there ") == "hi there"
    assert extension_marker.clean_note(None) == ""
    with pytest.raises(ValueError):
        extension_marker.clean_note("x" * (extension_marker.MAX_NOTE_LEN + 1))
    with pytest.raises(ValueError):
        extension_marker.clean_note(5)


def test_works_without_needs_a_later_automated_success():
    tiers = {"STATIC_HTTP": {"ok": True, "at": 100.0}, "RENDERED_BROWSER": {"ok": False, "at": 300.0}}
    assert extension_marker.works_without_extension(50.0, tiers) is True
    assert extension_marker.works_without_extension(150.0, tiers) is False
    assert extension_marker.works_without_extension(50.0, {"OFFICIAL_API": {"ok": True, "at": 900.0}}) is False


# --- route and fields -------------------------------------------------------

def test_mark_and_clear_through_the_route(client):
    r = _mark(client, True, "needs Chrome")
    assert r.status_code == 200
    body = r.json()
    assert body["extension_only"] is True and body["extension_note"] == "needs Chrome"
    assert body["extension_works_without"] is False and body["extension_marked_at"] > 0

    detail = client.get(f"/api/sources/{SOURCE}").json()
    assert detail["extension_only"] is True and detail["extension_marked_at"] == body["extension_marked_at"]
    listed = {s["name"]: s for s in client.get("/api/sources").json()}
    assert listed[SOURCE]["extension_only"] is True
    assert listed["manhuagui"]["extension_only"] is False

    r = _mark(client, False)
    assert r.json() == {"extension_only": False, "extension_marked_at": None,
                        "extension_note": "", "extension_works_without": False}
    assert client.get(f"/api/sources/{SOURCE}").json()["extension_only"] is False


def test_route_validation(client):
    assert _mark(client, True, "x" * 201).status_code == 422
    assert client.post(f"/api/sources/{SOURCE}/extension-only", json={"extension_only": "yes"}).status_code == 422
    assert client.post(f"/api/sources/{SOURCE}/extension-only", json={"extension_only": True, "x": 1}).status_code == 422
    assert client.post("/api/sources/nope/extension-only", json={"extension_only": True}).status_code == 404


def test_a_note_that_scrubbing_lengthens_is_cut_not_rejected(client):
    note = "C:/ " * 50
    assert len(note) == 200
    r = _mark(client, True, note)
    assert r.status_code == 200, r.text
    stored = r.json()["extension_note"]
    assert stored.startswith("[path]") and 0 < len(stored) <= extension_marker.MAX_NOTE_LEN
    assert "C:/" not in stored
    assert extension_marker.get(SOURCE)["note"] == stored


def test_service_cuts_a_lengthened_note(isolated_db):
    from services import sources_registry_service as reg
    out = reg.set_extension_only(SOURCE, True, "C:/ " * 50)
    assert len(out["extension_note"]) <= extension_marker.MAX_NOTE_LEN


def test_response_carries_no_paths_or_urls(client):
    _mark(client, True, f"see {db.LIBRARY_DIR}/x and https://h.example/p?token=abc123")
    text = client.get(f"/api/sources/{SOURCE}").text
    assert db.LIBRARY_DIR not in text and "token=abc123" not in text


def test_marker_leaves_the_tier_record_alone(client):
    caps = ladder.load_capabilities(SOURCE)
    caps.tiers["STATIC_HTTP"].tested = True
    caps.tiers["STATIC_HTTP"].reason = "EMPTY_SPA_SHELL"
    ladder.save_capabilities(SOURCE, caps)
    _mark(client)
    tiers = client.get(f"/api/sources/{SOURCE}").json()["tiers"]
    assert tiers["STATIC_HTTP"]["tested"] and not tiers["STATIC_HTTP"]["ok"]
    assert tiers["STATIC_HTTP"]["reason"] == "EMPTY_SPA_SHELL"
    assert tiers["USER_ASSISTED_BROWSER"]["tested"] is False


def test_later_static_success_sets_the_hint_but_keeps_the_marker(client):
    _mark(client)
    caps = ladder.load_capabilities(SOURCE)
    caps.tiers["STATIC_HTTP"].tested = caps.tiers["STATIC_HTTP"].ok = True
    caps.tiers["STATIC_HTTP"].at = time.time() + 5
    ladder.save_capabilities(SOURCE, caps)
    detail = client.get(f"/api/sources/{SOURCE}").json()
    assert detail["extension_only"] is True and detail["extension_works_without"] is True


# --- early stop on every entry point -----------------------------------------

def test_paste_a_link_stops_early(client):
    _mark(client)
    drama = db.create_drama(title_en="N", media_type="novel", content_mode="novel_narration")
    comic = db.create_drama(title_en="M", media_type="manhua")
    _assert_stopped(client.post("/api/sources/url/preview", json={"url": CHAPTER_URL}))
    _assert_stopped(client.post("/api/sources/url/import", json={"url": CHAPTER_URL, "drama_id": drama}))
    _assert_stopped(client.post("/api/sources/url/import-comic", json={"url": CHAPTER_URL, "drama_id": comic}))


def test_a_link_to_another_site_still_goes_ahead(client):
    _mark(client)
    r = client.post("/api/sources/url/preview", json={"url": OTHER_URL})
    assert r.status_code == 200


def test_unmarked_link_is_not_stopped(client):
    r = client.post("/api/sources/url/preview", json={"url": CHAPTER_URL})
    assert r.status_code == 200


def test_series_import_save_and_ai_recover_stop_early(client):
    _mark(client)
    comic = db.create_drama(title_en="M", media_type="manhua")
    _assert_stopped(client.post(f"/api/sources/{SOURCE}/series", json={"series_id": "12"}))
    _assert_stopped(client.post(f"/api/sources/{SOURCE}/import",
                                json={"series_id": "12", "chapter_ids": ["1"], "drama_id": comic}))
    _assert_stopped(client.post(f"/api/sources/{SOURCE}/save",
                                json={"series_id": "12", "chapter_ids": ["1"]}))


def test_tracking_stops_early(client):
    _mark(client)
    r = client.post("/api/sources/tracked", json={"source": SOURCE, "series_id": "12", "tracked": True,
                                                  "title": "T"})
    _assert_stopped(r)


def test_explicit_search_stops_and_a_general_search_skips_quietly(client):
    _mark(client)
    _assert_stopped(client.post("/api/sources/search", json={"query": "abc", "sources": [SOURCE]}))
    r = client.post("/api/sources/search", json={"query": "abc"})
    assert r.status_code == 200
    deadline = time.time() + 10
    while time.time() < deadline and (background_jobs.get_status("sources_search") or {}).get("status") in (
            "running", "queued"):
        time.sleep(0.02)
    result = client.get("/api/sources/jobs/sources_search/result").json()["result"]
    assert SOURCE not in result["errors"] and SOURCE not in result["per_source_counts"]


def test_scheduled_check_skips_quietly(isolated_db):
    store.track_series(SOURCE, "12", "Marked", url="https://www.mh03.com/comic_12.html")
    store.track_series("manhuagui", "1", "Other", url="https://www.manhuagui.com/comic/1/")
    asked = []

    def factory(name):
        asked.append(name)
        raise RuntimeError("not reached")

    extension_marker.mark(SOURCE)
    summary = chapter_check_service.run_check_cycle(adapter_factory=factory)
    assert asked == ["manhuagui"]
    assert summary["extension_only"] == ["Marked"]
    assert "Marked" not in summary["errors"]
    row = {r["title"]: r for r in store.list_tracked_series()}["Marked"]
    assert not row.get("last_check_error")
    from services import sources_registry_service as registry_svc
    flags = {t["title"]: t["extension_only"] for t in registry_svc.list_tracked()}
    assert flags == {"Marked": True, "Other": False}


@pytest.mark.parametrize("url", [
    "https://blacktoon510.com/webtoon/18608.html",
    "https://blacktoon511.com/webtoon/18608.html",
    "https://www.blacktoon.com/webtoon/1.html",
    "https://mangafire.to/title/70px7-example",
    "https://syosetu.org/novel/12345/1.html",
    "https://novelpia.com/novel/1",
    "https://novel.naver.com/webnovel/list?novelId=1",
    "https://novel18.syosetu.com/n0000aa/1/",
    "https://soraraw.com/manga/example-1/ch-1",
])
def test_challenge_protected_sites_stop_early_without_a_marker(isolated_db, url):
    with pytest.raises(ext.ExtensionOnlyError):
        ext.require_url_not_extension_only(url)


def test_lookalike_host_is_not_stopped(isolated_db):
    ext.require_url_not_extension_only("https://notmangafire.to/title/1")
    ext.require_url_not_extension_only("https://mangafire.to.example/title/1")
    ext.require_url_not_extension_only("https://notblacktoon511.com/webtoon/1.html")
    ext.require_url_not_extension_only("https://blacktoon511.com.example/webtoon/1.html")


def test_extension_sites_row_lists_blacktoon_and_only_hosts_the_import_stop_covers(isolated_db):
    from services import sources_registry_service as reg

    shown = reg.get_settings()["extension_sites"]
    assert {"name": "Blacktoon", "host": "002.blacktoon573.com", "rotating": True} in shown
    assert all(ext._is_built_in_extension_only_host(x["host"]) for x in shown)
    from urllib.parse import urlsplit
    adapter_hosts = {urlsplit(s["homepage"]).hostname for s in reg.list_sources()}
    assert not {x["host"] for x in shown} & adapter_hosts


def test_rotating_site_address_can_be_changed_and_still_stops_imports(isolated_db):
    from lib.errors import InvalidInputError
    from services import sources_registry_service as reg

    reg.update_settings({"blacktoon_host": "https://www.blacktoon999.com/webtoon/1.html"})
    shown = reg.get_settings()["extension_sites"]
    assert {"name": "Blacktoon", "host": "blacktoon999.com", "rotating": True} in shown
    assert not any(x["host"] == "blacktoon511.com" for x in shown)
    with pytest.raises(ext.ExtensionOnlyError):
        ext.require_url_not_extension_only("https://blacktoon999.com/webtoon/2.html")
    with pytest.raises(InvalidInputError):
        reg.update_settings({"blacktoon_host": "example.com"})
    reg.update_settings({"blacktoon_host": ""})
    assert {"name": "Blacktoon", "host": "002.blacktoon573.com", "rotating": True} in reg.get_settings()["extension_sites"]


_GUIDE = '<a href="https://twitter.example/x">x</a><a class="btn" href="https://002.blacktoon600.com">go</a>'


def _Page(text, status=200):
    from lib import http
    return http.Response(status, {}, text.encode(), "https://guide.example/")


def _follow(monkeypatch, page, now):
    from lib import http
    calls = []
    monkeypatch.setattr(http, "get", lambda url, **kw: calls.append(url) or page)
    ext.follow_rotating_host(now)
    return calls


def test_guide_page_with_one_fitting_link_moves_the_saved_address(isolated_db, monkeypatch):
    from services import sources_registry_service as reg
    assert len(_follow(monkeypatch, _Page(_GUIDE), 1000.0)) == 1
    s = reg.get_settings()
    assert s["blacktoon_host"] == "002.blacktoon600.com"
    assert s["blacktoon_followed"] == {"host": "002.blacktoon600.com", "previous": "002.blacktoon573.com"}


def test_guide_page_is_read_once_a_day(isolated_db, monkeypatch):
    assert len(_follow(monkeypatch, _Page("nothing here"), 1000.0)) == 1
    assert _follow(monkeypatch, _Page(_GUIDE), 1000.0 + 3600) == []
    assert len(_follow(monkeypatch, _Page(_GUIDE), 1000.0 + 90000)) == 1


@pytest.mark.parametrize("page", [
    _Page('<a href="https://002.blacktoon600.com">a</a><a href="https://blacktoon601.com">b</a>'),
    _Page('<a href="http://blacktoon600.com">plain http</a>'),
    _Page('<a href="https://blacktoon600.com.evil.example">x</a><a href="https://evilblacktoon6.com">y</a>'),
    _Page(_GUIDE, status=503),
])
def test_guide_page_that_is_ambiguous_or_does_not_fit_changes_nothing(isolated_db, monkeypatch, page):
    from services import sources_registry_service as reg
    _follow(monkeypatch, page, 1000.0)
    s = reg.get_settings()
    assert s["blacktoon_host"] == "" and s["blacktoon_followed"] is None


def test_undo_restores_the_address_and_it_does_not_come_back(isolated_db, monkeypatch):
    from services import sources_registry_service as reg
    _follow(monkeypatch, _Page(_GUIDE), 1000.0)
    reg.update_settings({"blacktoon_host": "002.blacktoon573.com"})
    s = reg.get_settings()
    assert s["blacktoon_host"] == "002.blacktoon573.com" and s["blacktoon_followed"] is None
    _follow(monkeypatch, _Page(_GUIDE), 1000.0 + 90000)
    assert reg.get_settings()["blacktoon_host"] == "002.blacktoon573.com"


def test_keep_closes_the_note(isolated_db, monkeypatch):
    from services import sources_registry_service as reg
    _follow(monkeypatch, _Page(_GUIDE), 1000.0)
    reg.update_settings({"blacktoon_host": "002.blacktoon600.com"})
    s = reg.get_settings()
    assert s["blacktoon_host"] == "002.blacktoon600.com" and s["blacktoon_followed"] is None


def test_second_change_waits_until_the_first_is_kept_or_undone(isolated_db, monkeypatch):
    from services import sources_registry_service as reg
    _follow(monkeypatch, _Page(_GUIDE), 1000.0)
    _follow(monkeypatch, _Page(_GUIDE.replace("600", "700")), 1000.0 + 90000)
    s = reg.get_settings()
    assert s["blacktoon_host"] == "002.blacktoon600.com"
    assert s["blacktoon_followed"]["previous"] == "002.blacktoon573.com"


def test_an_injected_second_link_or_plain_http_makes_the_page_unreadable():
    assert ext.guide_host(_GUIDE) == "002.blacktoon600.com"
    assert ext.guide_host(_GUIDE + '<a href="http://blacktoon601.com/x?y=1">i</a>') == ""
    assert ext.guide_host(_GUIDE + '<a href="//blacktoon601.com/home">i</a>') == ""
    assert ext.guide_host('<a href="https://-a.blacktoon600.com">x</a>') == ""
    assert ext.guide_host('<a href="https://www.blacktoon600.com">x</a>') == ""


def test_a_failed_settings_save_keeps_the_followed_note(isolated_db, monkeypatch):
    from services import sources_registry_service as reg
    _follow(monkeypatch, _Page(_GUIDE), 1000.0)
    with pytest.raises(Exception):
        reg.update_settings({"blacktoon_host": "002.blacktoon573.com", "cache_mode": "nonsense"})
    assert reg.get_settings()["blacktoon_followed"] is not None


def test_no_look_while_a_proxy_is_set(isolated_db, monkeypatch):
    from sources import store
    store.set_setting("http_proxy_url", "http://127.0.0.1:9")
    assert _follow(monkeypatch, _Page(_GUIDE), 1000.0) == []
