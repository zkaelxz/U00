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
    adapter = type("A", (), {"client": client})()

    class Alpha:
        name = "alpha"
    monkeypatch.setattr(registry, "adapter_classes", lambda: {"alpha": Alpha})
    monkeypatch.setattr(registry, "get_adapter", lambda name, **kw: adapter)
    monkeypatch.setattr(covers, "require_not_extension_only", lambda name: None)
    covers._remembered.clear()
    covers._failed.clear()
    return client


def test_fetches_once_at_the_cover_pace_then_serves_from_the_kept_copy(setup):
    covers.remember("alpha", "s1", f"{SECRET_HOST}/c.png", "https://site.test/series/s1")
    path, media = covers.cover_file("alpha", "s1")
    assert media == "image/png" and open(path, "rb").read()[:4] == b"\x89PNG"
    covers.cover_file("alpha", "s1")
    assert len(setup.calls) == 1
    url, kw = setup.calls[0]
    assert url == f"{SECRET_HOST}/c.png" and kw["image_pace"] == covers.COVER_PACE
    # A picture on another host gets only the page's origin as referer.
    assert kw["headers"] == {"Referer": "https://site.test/"}


def test_a_series_no_search_returned_has_no_cover(setup):
    with pytest.raises(NotFoundError):
        covers.cover_file("alpha", "never-searched")
    assert setup.calls == []


def test_a_failed_fetch_is_not_retried_for_an_hour(setup):
    setup.body = RuntimeError("down")
    covers.remember("alpha", "s2", f"{SECRET_HOST}/x.png")
    for _ in range(3):
        with pytest.raises(NotFoundError):
            covers.cover_file("alpha", "s2")
    assert len(setup.calls) == 1


def test_something_that_is_not_an_image_is_refused_and_not_kept(setup):
    setup.body = b"<html>blocked</html>"
    covers.remember("alpha", "s3", f"{SECRET_HOST}/x.png")
    with pytest.raises(NotFoundError):
        covers.cover_file("alpha", "s3")
    assert covers._cached("alpha", "s3") is None


def test_an_unknown_or_switched_off_source_is_refused(setup, monkeypatch):
    with pytest.raises(NotFoundError):
        covers.cover_file("nope", "s1")
    monkeypatch.setattr(registry, "is_enabled", lambda name: False)
    with pytest.raises(UnsupportedOperationError):
        covers.cover_file("alpha", "s1")


def test_only_http_addresses_are_remembered(setup):
    covers.remember("alpha", "s4", "file:///etc/passwd")
    covers.remember("alpha", "s5", "")
    assert not covers._remembered


def test_the_route_answers_the_picture_and_never_the_site_address(setup):
    covers.remember("alpha", "s1", f"{SECRET_HOST}/c.png")
    client = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    r = client.get("/api/sources/alpha/cover", params={"series_id": "s1"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert SECRET_HOST not in str(r.headers)
    assert client.get("/api/sources/alpha/cover", params={"series_id": "other"}).status_code == 404
