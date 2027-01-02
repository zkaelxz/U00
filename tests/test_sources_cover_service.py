"""Covers for Sources search results: fetched once at the source's pace, kept, served by the app, never by the site's own address."""
import io

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
PIL = pytest.importorskip("PIL")

from fastapi.testclient import TestClient

from api.api_config import ApiSettings
from api.server import create_app
from lib.errors import NotFoundError, UnsupportedOperationError
from services import sources_cover_service as covers
from sources import registry

SECRET_HOST = "https://img.example-cdn.test"


def _png() -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (8, 12), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


class _Client:
    def __init__(self, body):
        self.body, self.calls, self.max_image_bytes = body, [], 0

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if isinstance(self.body, Exception):
            raise self.body
        return type("R", (), {"content": self.body})()


@pytest.fixture
def setup(isolated_db, monkeypatch):
    client = _Client(_png())
    adapter = type("A", (), {"client": client, "cover_pace": (0.3, 0.9)})()

    class Alpha:
        name = "alpha"
    monkeypatch.setattr(registry, "adapter_classes", lambda: {"alpha": Alpha})
    monkeypatch.setattr(registry, "get_adapter", lambda name, **kw: adapter)
    monkeypatch.setattr(covers, "require_not_extension_only", lambda name: None)
    covers._remembered.clear()
    covers._failed.clear()
    covers._fetch_locks.clear()
    return client


def test_covers_load_at_the_adapters_cover_pace(setup):
    covers.remember("pc", "alpha", "s9", f"{SECRET_HOST}/c.png", "https://site.test/series/s9")
    covers.cover_file("pc", "alpha", "s9")
    assert setup.calls[0][1]["image_pace"] == (0.3, 0.9)


def test_a_source_with_no_cover_pace_still_loads_covers_at_the_default_pace(setup, monkeypatch):
    monkeypatch.setattr(registry, "get_adapter", lambda name, **kw: type("A", (), {"client": setup, "cover_pace": None})())
    covers.remember("pc", "alpha", "s8", f"{SECRET_HOST}/c.png", "https://site.test/series/s8")
    covers.cover_file("pc", "alpha", "s8")
    assert setup.calls[0][1]["image_pace"] == covers._DEFAULT_COVER_PACE


def test_fetches_once_then_serves_from_the_kept_copy(setup):
    covers.remember("pc", "alpha", "s1", f"{SECRET_HOST}/c.png", "https://site.test/series/s1")
    path, media = covers.cover_file("pc", "alpha", "s1")
    assert media == "image/png" and open(path, "rb").read()[:4] == b"\x89PNG"
    covers.cover_file("pc", "alpha", "s1")
    assert len(setup.calls) == 1
    url, kw = setup.calls[0]
    assert url == f"{SECRET_HOST}/c.png"
    # A cover that fails must not count against the source's health (three would pause its search and imports).
    assert kw["record_health"] is False
    # A picture on another host gets only the page's origin as referer.
    assert kw["headers"] == {"Referer": "https://site.test/"}


def test_a_series_no_search_returned_has_no_cover(setup):
    with pytest.raises(NotFoundError):
        covers.cover_file("pc", "alpha", "never-searched")
    assert setup.calls == []


def test_a_failed_fetch_is_not_retried_for_an_hour(setup):
    setup.body = RuntimeError("down")
    covers.remember("pc", "alpha", "s2", f"{SECRET_HOST}/x.png")
    for _ in range(3):
        with pytest.raises(NotFoundError):
            covers.cover_file("pc", "alpha", "s2")
    assert len(setup.calls) == 1


def test_something_that_is_not_an_image_is_refused_and_not_kept(setup):
    setup.body = b"<html>blocked</html>"
    covers.remember("pc", "alpha", "s3", f"{SECRET_HOST}/x.png")
    with pytest.raises(NotFoundError):
        covers.cover_file("pc", "alpha", "s3")
    assert covers._cached("pc", "alpha", "s3") is None


def test_an_unknown_or_switched_off_source_is_refused(setup, monkeypatch):
    with pytest.raises(NotFoundError):
        covers.cover_file("pc", "nope", "s1")
    monkeypatch.setattr(registry, "is_enabled", lambda name: False)
    with pytest.raises(UnsupportedOperationError):
        covers.cover_file("pc", "alpha", "s1")


def test_only_http_addresses_are_remembered(setup):
    covers.remember("pc", "alpha", "s4", "file:///etc/passwd")
    covers.remember("pc", "alpha", "s5", "")
    assert not covers._remembered


def test_another_member_does_not_see_a_cover_the_owner_searched_for(setup):
    covers.remember("pc", "alpha", "s1", f"{SECRET_HOST}/c.png")
    covers.cover_file("pc", "alpha", "s1")
    with pytest.raises(NotFoundError):
        covers.cover_file("u7", "alpha", "s1")


def test_a_source_that_does_not_answer_does_not_hold_up_covers_of_another(setup, monkeypatch):
    covers.remember("pc", "alpha", "s1", f"{SECRET_HOST}/c.png")
    monkeypatch.setattr(covers, "_WAIT_FOR_TURN_SECONDS", 0.05)
    covers._fetch_locks["alpha"] = busy = __import__("threading").Lock()
    busy.acquire()
    with pytest.raises(NotFoundError):
        covers.cover_file("pc", "alpha", "s1")
    assert setup.calls == [] and ("pc", "alpha", "s1") not in covers._failed


def test_the_route_answers_the_picture_and_never_the_site_address(setup):
    covers.remember("pc", "alpha", "s1", f"{SECRET_HOST}/c.png")
    client = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    r = client.get("/api/sources/alpha/cover", params={"series_id": "s1"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert SECRET_HOST not in str(r.headers)
    assert client.get("/api/sources/alpha/cover", params={"series_id": "other"}).status_code == 404
