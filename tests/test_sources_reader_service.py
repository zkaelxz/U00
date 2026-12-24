"""Reading a source's chapter in the app: pages listed once, pictures fetched lazily at the reader's pace, never from an address the client sends."""
import threading

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from api.api_config import ApiSettings
from api.server import create_app
from lib.errors import DependencyUnavailableError, NotFoundError, UnsupportedOperationError
from services import sources_reader_service as reader
from sources import ladder, registry, store
from sources.models import PageRef

CDN = "https://img.example-cdn.test"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class _Client:
    def __init__(self, body):
        self.body, self.calls, self.max_image_bytes, self.max_page_bytes = body, [], 0, 0

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if isinstance(self.body, Exception):
            raise self.body
        return type("R", (), {"content": self.body})()


@pytest.fixture
def setup(isolated_db, monkeypatch):
    client = _Client(PNG)

    class Adapter:
        def __init__(self):
            self.client, self.listed = client, 0

        def capabilities(self):
            return None

        def get_pages(self, chapter):
            self.listed += 1
            return [PageRef("mangak", chapter.chapter_id, i, f"{CDN}/{i}.png", {"Referer": "https://site.test/"})
                    for i in range(3)]

    adapter = Adapter()

    class Mangak:
        name = "mangak"
    monkeypatch.setattr(registry, "adapter_classes", lambda: {"mangak": Mangak, "other": Mangak})
    monkeypatch.setattr(registry, "get_adapter", lambda name, **kw: adapter)
    monkeypatch.setattr(reader.search, "enabled_source", lambda name: registry.adapter_classes()[name])
    monkeypatch.setattr(reader, "require_not_extension_only", lambda name: None)
    monkeypatch.setattr(ladder, "check_terms", lambda *a, **k: None)
    reader._chapters.clear()
    reader._failed.clear()
    reader._fetch_locks.clear()
    reader._waiting.clear()
    return adapter


def test_pages_are_listed_once_and_each_picture_fetched_once_at_the_reader_pace(setup):
    assert reader.chapter_pages("pc", "mangak", "s1", "c1") == 3
    assert reader.chapter_pages("pc", "mangak", "s1", "c1") == 3
    assert setup.listed == 1
    path, media = reader.page_file("pc", "mangak", "s1", "c1", 1)
    assert media == "image/png" and open(path, "rb").read() == PNG
    reader.page_file("pc", "mangak", "s1", "c1", 1)
    calls = setup.client.calls
    assert len(calls) == 1
    url, kw = calls[0]
    assert url == f"{CDN}/1.png" and kw["image_pace"] == reader.READER_IMAGE_PACE
    assert kw["headers"] == {"Referer": "https://site.test/"}


def test_a_page_of_a_chapter_that_was_not_opened_or_past_the_end_is_not_found(setup):
    with pytest.raises(NotFoundError):
        reader.page_file("pc", "mangak", "s1", "c1", 0)
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    with pytest.raises(NotFoundError):
        reader.page_file("pc", "mangak", "s1", "c1", 3)
    assert setup.client.calls == []


def test_another_member_cannot_read_a_chapter_the_owner_opened(setup):
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    with pytest.raises(NotFoundError):
        reader.page_file("u7", "mangak", "s1", "c1", 0)


def test_only_the_listed_sources_can_be_read(setup):
    with pytest.raises(UnsupportedOperationError):
        reader.chapter_pages("pc", "other", "s1", "c1")


def test_ids_that_could_change_the_host_are_refused(setup):
    for bad in ("//evil.test/x", "a/../b", "a@b", "http://x"):
        with pytest.raises(Exception):
            reader.chapter_pages("pc", "mangak", bad, "c1")
        with pytest.raises(Exception):
            reader.chapter_pages("pc", "mangak", "s1", bad)


def test_something_that_is_not_a_picture_is_refused_and_not_kept(setup):
    setup.client.body = b"<html>blocked</html>"
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    with pytest.raises(NotFoundError):
        reader.page_file("pc", "mangak", "s1", "c1", 0)
    assert reader._kept("pc", "mangak", "s1", "c1", 0) is None


def test_a_failed_page_is_not_retried_straight_away(setup):
    setup.client.body = RuntimeError("down")
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    for _ in range(3):
        with pytest.raises(NotFoundError):
            reader.page_file("pc", "mangak", "s1", "c1", 2)
    assert len(setup.client.calls) == 1


def test_a_page_known_to_be_missing_is_not_answered_as_busy(setup):
    setup.client.body = RuntimeError("down")
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    with pytest.raises(NotFoundError):
        reader.page_file("pc", "mangak", "s1", "c1", 2)
    reader._waiting["pc"] = reader._MAX_WAITING_PER_OWNER
    with pytest.raises(NotFoundError):
        reader.page_file("pc", "mangak", "s1", "c1", 2)


def test_a_locked_sources_database_is_busy_and_is_not_remembered_against_the_page(setup):
    setup.client.body = store.SourcesDatabaseBusy()
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    with pytest.raises(store.SourcesDatabaseBusy):
        reader.page_file("pc", "mangak", "s1", "c1", 0)
    setup.client.body = PNG
    assert reader.page_file("pc", "mangak", "s1", "c1", 0)[1] == "image/png"


def test_a_busy_source_does_not_hold_the_request_for_ever(setup, monkeypatch):
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    monkeypatch.setattr(reader, "_WAIT_FOR_TURN_SECONDS", 0.05)
    busy = reader._fetch_locks["mangak"] = threading.Lock()
    busy.acquire()
    with pytest.raises(DependencyUnavailableError):
        reader.page_file("pc", "mangak", "s1", "c1", 0)
    assert setup.client.calls == []


def test_one_member_cannot_queue_more_requests_than_the_cap(setup, monkeypatch):
    reader.chapter_pages("pc", "mangak", "s1", "c1")
    reader._waiting["pc"] = reader._MAX_WAITING_PER_OWNER
    with pytest.raises(DependencyUnavailableError):
        reader.page_file("pc", "mangak", "s1", "c1", 0)
    assert reader._waiting["pc"] == reader._MAX_WAITING_PER_OWNER


def test_one_member_opening_many_chapters_keeps_another_members_chapter(setup):
    reader.chapter_pages("u7", "mangak", "s1", "keep")
    for n in range(reader._MAX_CHAPTERS_PER_OWNER + 3):
        reader.chapter_pages("pc", "mangak", "s1", f"c{n}")
    reader.page_file("u7", "mangak", "s1", "keep", 0)
    assert len([k for k in reader._chapters if k[0] == "pc"]) == reader._MAX_CHAPTERS_PER_OWNER


def test_the_routes_answer_a_picture_and_never_the_site_address(setup):
    client = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    params = {"series_id": "s1", "chapter_id": "c1"}
    assert client.get("/api/sources/mangak/chapter-pages", params=params).json() == {"page_count": 3}
    r = client.get("/api/sources/mangak/page-image", params={**params, "index": 0})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff" and CDN not in str(r.headers)
    assert client.get("/api/sources/mangak/page-image", params={**params, "index": 9}).status_code == 404
