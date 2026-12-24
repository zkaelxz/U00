"""Tests for /api/sources read endpoints (Migration Slice 56, S-1): mocked, no
network. `isolated_db` also redirects sources.db (its path comes from
db.LIBRARY_DIR); note store.connect() creates that file on the first call, so
even these GETs write it (into the temp library)."""

import json
import os
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


from services import sources_registry_service as svc
from sources import adapters, health, profiles, registry, store

PROXY = "http://user:hunter2pass@10.9.8.7:8899"
SECRET = "sk-abcdefghijklmnop1234"


@pytest.fixture
def seeded(isolated_db):
    """A library whose sources store holds a proxy, a secret, a path and a
    query string in every place the API reads from. Returns the library dir."""
    import db
    lib = db.LIBRARY_DIR
    store.set_setting("http_proxy_url", PROXY)
    store.log_attempt("manhuagui", "https://www.manhuagui.com/comic/1/2.html?token=SIGNED&x=1#frag", {
        "tier": "STATIC_HTTP", "technical_status": "OK", "capability_status": "VERIFIED",
        "reasons": ["HTTP_ERROR"],
        "lines": [f"Static HTTP: FAILED at {lib}/profiles/x -- {SECRET} C:\\Users\\me\\a.txt "
                  "see https://h.example/p?key=abc123"],
        "handoff": {"tier": "STATIC_HTTP", "reason": "BOT_CHALLENGE",
                    "url": "https://h.example/chal?sig=zzz"}})
    health.record_failure("manhuagui", "ConnectError", f"boom {lib}/x/y {SECRET}")
    store.track_series("manhuagui", "1", "T", url="https://www.manhuagui.com/comic/1/?a=b")
    return lib


def test_every_adapter_serializes(client):
    r = client.get("/api/sources")
    assert r.status_code == 200
    rows = r.json()
    unlisted = [n for n, c in registry.adapter_classes().items() if registry.is_unlisted(c)]
    assert len(rows) == len(adapters.BUILTIN) - len(unlisted)
    assert not {x["name"] for x in rows} & set(unlisted)
    by = {x["name"]: x for x in rows}
    assert by["missevan"]["import_supported"] is False
    assert by["bilibili"]["import_supported"] is False
    assert by["manhuagui"]["import_supported"] is True
    assert by["manhuagui"]["supports_adult_toggle"] is True
    assert by["bilibili"]["auth_supported"] is True
    for x in rows:
        assert isinstance(x["has_saved_signin"], bool)
        assert x["health"] in ("green", "yellow", "red")
        assert client.get(f"/api/sources/{x['name']}").status_code == 200
        assert client.get(f"/api/sources/{x['name']}/attempts").status_code == 200


def test_every_real_source_has_an_https_homepage(client):
    rows = client.get("/api/sources").json()
    assert all(x["homepage"].startswith("https://") for x in rows)
    assert client.get("/api/sources/rawkuma").json()["homepage"] == "https://rawkuma.net"


def test_needs_browser_marks_exactly_the_browser_only_adapters(client):
    by = {x["name"]: x for x in client.get("/api/sources").json()}
    assert {n for n, x in by.items() if x["needs_browser"]} == {"fanjiao", "fanjiao_comic", "bilibili_manga"}


def test_demo_source_hidden_until_enabled(client):
    demo = [n for n, c in registry.adapter_classes().items() if getattr(c, "is_demo", False)]
    assert demo
    for n in demo:
        assert client.get(f"/api/sources/{n}").status_code == 404
        store.set_setting("demo_source_enabled", True)
        assert client.get(f"/api/sources/{n}").status_code == 200


def test_unknown_source_404(client):
    for path in ("/api/sources/nope", "/api/sources/nope/attempts"):
        r = client.get(path)
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "not_found"


def test_detail_has_separate_fields_and_terms_info_only(client):
    d = client.get("/api/sources/manhuagui").json()
    for k in ("authentication_required", "purchase_required", "technical_protection",
              "automation_permission", "ai_ml_use", "tiers", "terms", "health_detail"):
        assert k in d
    assert d["terms_enforced"] is False
    assert "permitted" not in json.dumps(d).lower().replace("unknown", "")


def test_proxy_is_bool_only_and_nothing_leaks(client, seeded):
    s = client.get("/api/sources/settings").json()
    assert s["proxy_configured"] is True
    assert "http_proxy_url" not in s and "page_server_enabled" not in s
    blob = ""
    for path in ("/api/sources", "/api/sources/settings", "/api/sources/profiles",
                 "/api/sources/tracked", "/api/sources/notifications"):
        blob += client.get(path).text
    for name in [x["name"] for x in client.get("/api/sources").json()]:
        blob += client.get(f"/api/sources/{name}").text
        blob += client.get(f"/api/sources/{name}/attempts").text
    for needle in (PROXY, "hunter2pass", "10.9.8.7", SECRET, seeded, "C:\\Users", "abc123",
                   "SIGNED", "sig=zzz", "token="):
        assert needle not in blob, needle


def test_proxy_false_when_unset(client):
    assert client.get("/api/sources/settings").json()["proxy_configured"] is False


def test_attempt_urls_have_no_query_and_text_is_scrubbed(client, seeded):
    a = client.get("/api/sources/manhuagui/attempts").json()
    assert len(a) == 1
    assert a[0]["url"] == "https://www.manhuagui.com/comic/1/2.html"
    assert a[0]["handoff"]["url"] == "https://h.example/chal"
    assert "?" not in json.dumps(a)
    assert "[REDACTED]" in a[0]["lines"][0] and "[path]" in a[0]["lines"][0]


def test_the_text_of_the_last_error_is_not_served(client, seeded):
    """It can name the page of a series someone else follows; its type and category say what went wrong."""
    health.record_failure("manhuagui", "BOT_CHALLENGE", "Challenge at https://fake.invalid/comic/777/")
    r = client.get("/api/sources/manhuagui")
    assert r.json()["health_detail"]["last_error_category"] == "blocked"
    assert "last_error" not in r.json()["health_detail"] and "/comic/777" not in r.text
    assert SECRET not in r.text and seeded not in r.text


def test_health_detail_has_a_plain_category(client, seeded):
    h = client.get("/api/sources/manhuagui").json()["health_detail"]
    assert h["last_error_type"] == "ConnectError" and h["last_error_category"] == "other"
    health.record_failure("manhuagui", "LAYOUT_CHANGED", "x")
    h = client.get("/api/sources/manhuagui").json()["health_detail"]
    assert h["last_error_category"] == "layout_changed"


def test_tracked_url_has_no_query(client, seeded):
    t = client.get("/api/sources/tracked").json()
    assert t[0]["url"] == "https://www.manhuagui.com/comic/1/"


def test_notifications_and_profiles(client, isolated_db):
    store.track_series("manhuagui", "1", "Series")
    store.record_new_chapters("manhuagui", "1", [SimpleNamespace(chapter_id="c1", title="Ch 1")])
    n = client.get("/api/sources/notifications").json()
    assert n[0]["chapter_id"] == "c1" and n[0]["dismissed"] is False
    os.makedirs(profiles.profiles_dir(), exist_ok=True)
    rec = {"domain": "a.example", "format": 1, "active": {"novel": 1}, "versions": [
        {"version": 1, "kind": "novel", "status": "active", "origin": "auto",
         "rules": {"content": "SECRET-SELECTOR"}, "created_at": 1.0}]}
    with open(os.path.join(profiles.profiles_dir(), "a.example.json"), "w") as f:
        json.dump(rec, f)
    r = client.get("/api/sources/profiles")
    assert r.json()[0]["domain"] == "a.example" and r.json()[0]["versions"][0]["version"] == 1
    assert "SECRET-SELECTOR" not in r.text


def test_scrub_and_safe_url_units():
    assert svc.safe_url("https://u:p@h.example:8080/a/b?q=1#f") == "https://h.example:8080/a/b"
    assert svc.safe_url("not a url") == ""
    out = svc.scrub("open /home/alex/lib/x.db and C:\\a\\b, \\\\srv\\share\\f, ~/x/y")
    assert "/home/alex" not in out and "C:\\a" not in out and "srv" not in out and "~/x" not in out
    assert svc.scrub("https://example.com/a/b is down") == "https://example.com/a/b is down"


def test_removed_source_stored_data_still_lists_and_is_skipped(client, isolated_db):
    from services import chapter_check_service
    assert "mangaz" not in registry.adapter_classes()
    store.track_series("mangaz", "42", "Old Import", url="https://example.invalid/series/detail/42")
    t = client.get("/api/sources/tracked").json()
    assert t[0]["source"] == "mangaz" and t[0]["last_check_error"] == registry.SOURCE_REMOVED
    assert client.get("/api/sources/mangaz").json()["error"]["message"] == registry.SOURCE_REMOVED

    def never(name):
        raise AssertionError("no adapter may be built for a removed source")
    summary = chapter_check_service.run_check_cycle(adapter_factory=never)
    assert summary["errors"] == {"Old Import": registry.SOURCE_REMOVED}
    assert summary["checked"] == 0
    with pytest.raises(KeyError, match="removed"):
        registry.get_adapter("mangaz")

    r = client.post("/api/sources/tracked", json={"source": "mangaz", "series_id": "42",
                                                  "tracked": False})
    assert r.status_code == 200 and r.json() == []


def test_two_followed_series_with_one_title_each_keep_their_own_error(client, isolated_db, monkeypatch):
    from services import chapter_check_service, sources_search_service
    store.track_series("mangaz", "1", "Same Title", url="https://example.invalid/a")
    store.track_series("toonkor", "2", "Same Title", url="https://example.invalid/b")
    summary = chapter_check_service.run_check_cycle(adapter_factory=lambda n: pytest.fail("no adapter"))
    assert sorted(summary["errors"]) == ["Same Title", "Same Title (toonkor)"] \
        or sorted(summary["errors"]) == ["Same Title", "Same Title (mangaz)"]
    # A member who follows only the second series sees only that series' error.
    monkeypatch.setattr(sources_search_service, "visible_tracked_keys", lambda p: {("toonkor", "2")})
    seen = sources_search_service._check_result_for(summary, None)
    assert len(seen["errors"]) == 1 and "error_series" not in seen


def test_toonkor_stored_data_still_lists_and_is_skipped(client, isolated_db):
    from services import chapter_check_service
    assert "toonkor" not in registry.adapter_classes()
    store.track_series("toonkor", "some-title", "Old ToonKor Title", url="https://example.invalid/some-title")
    t = client.get("/api/sources/tracked").json()
    assert t[0]["source"] == "toonkor" and t[0]["last_check_error"] == registry.SOURCE_REMOVED

    def never(name):
        raise AssertionError("no adapter may be built for a removed source")
    summary = chapter_check_service.run_check_cycle(adapter_factory=never)
    assert summary["errors"] == {"Old ToonKor Title": registry.SOURCE_REMOVED}
    with pytest.raises(KeyError, match="removed"):
        registry.get_adapter("toonkor")


def test_ranobes_stored_data_still_lists_and_is_skipped(client, isolated_db):
    from services import chapter_check_service
    assert "ranobes" not in registry.adapter_classes()
    store.track_series("ranobes", "some-title", "Old Ranobes Title", url="https://example.invalid/some-title")
    t = client.get("/api/sources/tracked").json()
    assert t[0]["source"] == "ranobes" and t[0]["last_check_error"] == registry.SOURCE_REMOVED

    def never(name):
        raise AssertionError("no adapter may be built for a removed source")
    summary = chapter_check_service.run_check_cycle(adapter_factory=never)
    assert summary["errors"] == {"Old Ranobes Title": registry.SOURCE_REMOVED}
    with pytest.raises(KeyError, match="removed"):
        registry.get_adapter("ranobes")


def test_manhuaku_stored_data_still_lists_and_is_skipped(client, isolated_db):
    from services import chapter_check_service
    assert "manhuaku" not in registry.adapter_classes()
    store.track_series("manhuaku", "some-title", "Old Manhuaku Title", url="https://example.invalid/some-title")
    t = client.get("/api/sources/tracked").json()
    assert t[0]["source"] == "manhuaku" and t[0]["last_check_error"] == registry.SOURCE_REMOVED

    def never(name):
        raise AssertionError("no adapter may be built for a removed source")
    summary = chapter_check_service.run_check_cycle(adapter_factory=never)
    assert summary["errors"] == {"Old Manhuaku Title": registry.SOURCE_REMOVED}
    with pytest.raises(KeyError, match="removed"):
        registry.get_adapter("manhuaku")


def test_marumaru_is_gone_but_its_tracked_series_are_skipped(client, isolated_db):
    from services import chapter_check_service
    assert "marumaru" not in registry.adapter_classes()
    assert registry.adapter_class_for_url("https://marumaru113.com/webtoon/1284") is None
    store.track_series("marumaru", "1284", "Old Marumaru Title", url="https://example.invalid/webtoon/1284")
    assert client.get("/api/sources/tracked").json()[0]["last_check_error"] == registry.SOURCE_REMOVED

    def never(name):
        raise AssertionError("no adapter may be built for a removed source")
    summary = chapter_check_service.run_check_cycle(adapter_factory=never)
    assert summary["errors"] == {"Old Marumaru Title": registry.SOURCE_REMOVED}


def test_safe_url_refuses_non_http_schemes():
    assert svc.safe_url("javascript://x.com/%0aalert(1)") == ""
    assert svc.safe_url("data://x.com/a") == ""


def test_tracked_next_check_is_listed_and_an_interval_change_clears_it(isolated_db, monkeypatch):
    from services import chapter_check_service, sources_registry_service
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    store.track_series("demo", "1", "Series")
    chapter_check_service.schedule_unscheduled()
    scheduled = store.list_tracked_series()[0]["next_check_at"]
    assert scheduled is not None
    assert sources_registry_service.list_tracked()[0]["next_check_at"] == scheduled
    sources_registry_service.update_settings({"check_interval_hours": 24})     # unchanged
    assert store.list_tracked_series()[0]["next_check_at"] == scheduled
    sources_registry_service.update_settings({"check_interval_hours": 0})
    assert store.list_tracked_series()[0]["next_check_at"] is None
    assert sources_registry_service.list_tracked()[0]["next_check_at"] is None


def test_the_tracked_list_answers_next_check_at(client, isolated_db):
    store.track_series("demo", "1", "Series")
    assert client.get("/api/sources/tracked").json()[0]["next_check_at"] is None


def test_a_tracked_series_says_why_it_may_need_another_site(client, isolated_db):
    from sources import extension_marker
    removed = min(registry.REMOVED_SOURCES)

    def trouble(source="demo"):
        (row,) = [t for t in client.get("/api/sources/tracked").json() if t["source"] == source]
        return row["site_trouble"], row["silent_since"]

    for name in ("demo", "read_by_extension", removed):
        store.track_series(name, "1", "Series")
    assert trouble() == (None, None) and trouble(removed) == ("removed", None)
    # A page that is gone: the site itself still answers.
    health.record_success("demo", 0.1, now=1000.0)
    store.mark_checked("demo", "1", error="gone", failed=True)
    assert trouble() == ("unreadable", None)
    health.record_failure("demo", "TIMEOUT", "slow")
    assert trouble() == ("silent", 1000.0)
    # One slow answer since, but this series was read.
    store.mark_checked("demo", "1")
    assert trouble() == (None, None)
    for _ in range(2):
        health.record_failure("demo", "TIMEOUT", "slow")
    assert trouble() == ("silent", 1000.0)
    # The checks leave these out, so they say nothing about the site.
    extension_marker.mark("read_by_extension")
    for _ in range(3):
        health.record_failure("read_by_extension", "TIMEOUT", "slow")
    assert trouble("read_by_extension") == (None, None)


@pytest.mark.parametrize("failure,trouble", [
    ("TIMEOUT", "silent"), ("SERVER_ERROR", "silent"), ("HTTP_ERROR", "silent"), ("ALL_DOMAINS_UNREACHABLE", "silent"),
    ("ACCESS_DENIED", "unreadable"), ("CLOUDFLARE_CHALLENGE", "unreadable"), ("AUTHENTICATION_REQUIRED", "unreadable"),
    ("RATE_LIMIT", "unreadable"), ("LAYOUT_CHANGED", "unreadable"),
])
def test_only_a_site_that_gives_no_answer_is_called_silent(client, isolated_db, failure, trouble):
    store.track_series("demo", "1", "Series")
    health.record_success("demo", 0.1, now=1000.0)
    store.mark_checked("demo", "1", error="failed", failed=True)
    for _ in range(3):
        health.record_failure("demo", failure, "x")
        assert client.get("/api/sources/tracked").json()[0]["site_trouble"] == trouble
    # "Try again now" clears the count of failures, which is no answer from the site.
    health.reset("demo")
    assert client.get("/api/sources/tracked").json()[0]["site_trouble"] == trouble
