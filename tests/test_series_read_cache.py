"""A series read keeps its answer for a few minutes, except a chapter list its site says is short."""

from types import SimpleNamespace

import pytest

from services import sources_search_service as search


class _Adapter:
    name = "fakesite"
    allow_browser = True
    progress_cb = None

    def __init__(self, notice=""):
        self.chapter_notice = notice
        self.calls = 0

    def capabilities(self):
        return None

    def supports(self, method):
        return False

    def get_chapters(self, series_id):
        self.calls += 1
        return [SimpleNamespace(chapter_id="1", title="One", group="", url="")]


@pytest.fixture(autouse=True)
def _plain(monkeypatch):
    monkeypatch.setattr(search.ladder, "check_terms", lambda name, caps: None)
    monkeypatch.setattr(search.chapter_order, "reading_order", lambda a, chapters: chapters)


def test_a_complete_list_is_kept():
    adapter = _Adapter()
    search.read_series(adapter, "s1")
    search.read_series(adapter, "s1")
    assert adapter.calls == 1


def test_a_short_list_is_shown_with_its_notice_and_not_kept():
    adapter = _Adapter("Only the first 2 of 5 pages of this chapter list were read.")
    first = search.read_series(adapter, "s1")
    search.read_series(adapter, "s1")
    assert "first 2 of 5" in first["notice"] and adapter.calls == 2
