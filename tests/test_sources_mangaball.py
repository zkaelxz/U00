"""
tests/test_sources_mangaball.py -- the MangaBall adapter, against small invented JSON shaped
like the live API replies seen 2026-12-01. No request reaches the real site.
"""
import json

import pytest

from sources.adapters import mangaball
from sources.http_transport import Response
from sources.models import ChapterInfo, SourceError

from .sources_helpers import FakeClock, ScriptedTransport, make_client

pytestmark = pytest.mark.usefixtures("isolated_db")

API = mangaball.API
SID = "68528127a377e45f934bf104"
OTHER = "6afd4d88c6e5a3f890c761f6"
C1, C2, C3 = ("6b0e10bddf2ada302cf008f%d" % i for i in (1, 2, 3))
LATEST = f"{API}/title/recently-updated?page=%d&limit=24&adult_mode=no_18"
POPULAR = f"{API}/title/search-advanced?sort=views_week&order=desc&page=1&limit=24&adult_mode=no_18"


@pytest.fixture(autouse=True)
def _forget_redirect(monkeypatch):
    monkeypatch.setitem(mangaball._api_root, "value", mangaball.API)
    mangaball._saved_lists.clear()


def js(body, status=200):
    return Response(status, {"content-type": "application/json"}, json.dumps(body).encode(), "")


def entry(id_, name, **extra):
    return {"id": id_, "name": name, "is18plus": False,
            "image": {"cdn_mangadex": "https://uploads.example/c/1.jpg"}, **extra}


def listing(rows, total_pages=2):
    return {"status": "success", "data": rows,
            "pagination": {"page": 1, "limit": 24, "total": 48, "total_pages": total_pages}}


def _adapter(routes):
    clock = FakeClock()
    t = ScriptedTransport(routes, clock)
    return mangaball.MangaBallSource(client=make_client("mangaball", t, clock, max_retries=0)), t


class TestLists:
    def test_latest_skips_adult_and_unusable_rows(self):
        rows = [entry(SID, "Test Camp"), entry(OTHER, "Adult", is18plus=True),
                entry("not-an-id", "Bad"), entry("6afd4d88c6e5a3f890c761f7", " ")]
        a, _ = _adapter({LATEST % 2: js(listing(rows))})
        results = a.latest(2)
        assert [r.series_id for r in results] == [SID]
        assert results[0].title == "Test Camp"
        assert results[0].url == f"{mangaball.BASE_URL}/title-detail/{SID}"
        assert results[0].cover_url == "https://uploads.example/c/1.jpg"

    def test_adult_switch_asks_the_site_for_adult_titles_and_keeps_them(self):
        rows = [entry(SID, "Test Camp"), entry(OTHER, "Adult", is18plus=True)]
        a, _ = _adapter({LATEST.replace("no_18", "all") % 1: js(listing(rows))})
        a.allow_adult = True
        assert [r.series_id for r in a.latest()] == [SID, OTHER]
        assert mangaball.MangaBallSource.supports_adult_toggle

    def test_adult_rows_are_dropped_when_the_switch_is_off(self):
        rows = [entry(SID, "Test Camp"), entry(OTHER, "Adult", is18plus=True)]
        a, _ = _adapter({LATEST % 1: js(listing(rows))})
        assert [r.series_id for r in a.latest()] == [SID]

    def test_popular_sorts_by_weekly_views(self):
        a, _ = _adapter({POPULAR: js(listing([entry(SID, "Test Camp")]))})
        assert [r.series_id for r in a.popular()] == [SID]

    def test_past_the_end_is_an_empty_list(self):
        a, _ = _adapter({LATEST % 99999: js(listing([]))})
        assert a.latest(99999) == []

    def test_search_quotes_the_query(self):
        url = f"{API}/title/search-advanced?keyword=sword%20art&page=1&limit=24&adult_mode=no_18"
        a, _ = _adapter({url: js(listing([entry(SID, "Sword Art")]))})
        assert [r.title for r in a.search(" sword art ")] == ["Sword Art"]
        assert a.search("  ") == []

    def test_cover_falls_back_to_the_site_cover_host_with_a_plain_name(self):
        row = {"id": SID, "name": "X", "image": {"cover": {"name": "cover_1.jpg"}}}
        bad = {"id": OTHER, "name": "Y", "image": {"cover": {"name": "../../etc"}}}
        a, _ = _adapter({POPULAR: js(listing([row, bad]))})
        assert [r.cover_url for r in a.popular()] == [
            f"{mangaball._COVER_HOST}/{SID}/cover_1.jpg", ""]

    def test_a_reply_without_the_list_is_a_layout_change(self):
        a, _ = _adapter({LATEST % 1: js({"status": "success"})})
        with pytest.raises(mangaball.LayoutChanged):
            a.latest()

    def test_an_error_reply_is_a_layout_change(self):
        a, _ = _adapter({LATEST % 1: js({"status": "error"})})
        with pytest.raises(mangaball.LayoutChanged):
            a.latest()


class TestSeries:
    def test_details(self):
        data = entry(SID, "Test Camp", description=" A story. ", status="completed",
                     author=[{"name": "Some Author"}, "Second"],
                     tags=[{"name": "Historical"}, {"slug": "x"}])
        a, _ = _adapter({f"{API}/title/{SID}": js({"status": "success", "data": data})})
        info = a.get_series(SID)
        assert (info.title, info.description, info.status) == ("Test Camp", "A story.", "completed")
        assert info.authors == ["Some Author", "Second"] and info.genres == ["Historical"]
        assert info.language == "en"

    def test_an_id_that_is_not_hex_is_refused_before_a_request(self):
        a, t = _adapter({})
        with pytest.raises(SourceError):
            a.get_series("../x")
        assert t.calls == []


def _chapter(cid, number, lang="en"):
    return {"id": cid, "number": number, "lang": lang, "name": f"Ch.{number}"}


class TestChapters:
    def test_pages_are_followed_and_copies_and_other_languages_dropped(self):
        def page(n, rows):
            return js({"status": "success", "data": rows,
                       "pagination": {"page": n, "limit": 5, "total": 4, "total_pages": 2}})
        a, t = _adapter({
            f"{API}/title/chapter-listing?title_id={SID}&limit=100&page=1": page(
                1, [_chapter(C2, 2), _chapter(C1, 1), _chapter("6b0e10bddf2ada302cf00999", 1)]),
            f"{API}/title/chapter-listing?title_id={SID}&limit=100&page=2": page(
                2, [_chapter(C3, 1.5), _chapter("6b0e10bddf2ada302cf00998", 3, lang="es")]),
        })
        chapters = a.get_chapters(SID)
        assert [(c.chapter_id, c.title) for c in chapters] == [
            (C1, "Chapter 1"), (C3, "Chapter 1.5"), (C2, "Chapter 2")]
        assert chapters[0].url == f"{mangaball.BASE_URL}/chapter-detail/{C1}"
        assert len(t.calls) == 2

    def test_a_refused_big_page_size_falls_back_to_50(self):
        a, t = _adapter({
            f"{API}/title/chapter-listing?title_id={SID}&limit=100&page=1": js({"status": "error"}, 422),
            f"{API}/title/chapter-listing?title_id={SID}&limit=50&page=1": js(
                {"status": "success", "data": [_chapter(C1, 1)], "pagination": {"total_pages": 1}})})
        assert [c.chapter_id for c in a.get_chapters(SID)] == [C1]
        assert [c["url"].split("limit=")[1].split("&")[0] for c in t.calls] == ["100", "50"]

    def test_a_site_that_caps_the_size_still_gets_every_page(self):
        def page(n):
            return js({"status": "success", "data": [_chapter(f"6b0e10bddf2ada302cf0000{n}", n)],
                       "pagination": {"page": n, "limit": 1, "total": 3, "total_pages": 3}})
        a, t = _adapter({f"{API}/title/chapter-listing?title_id={SID}&limit=100&page={n}": page(n)
                         for n in (1, 2, 3)})
        assert len(a.get_chapters(SID)) == 3 and len(t.calls) == 3

    def test_each_page_reports_progress(self):
        def page(n):
            return js({"status": "success", "data": [_chapter(f"6b0e10bddf2ada302cf0000{n}", n)],
                       "pagination": {"page": n, "limit": 5, "total": 2, "total_pages": 2}})
        a, _ = _adapter({f"{API}/title/chapter-listing?title_id={SID}&limit=100&page={n}": page(n) for n in (1, 2)})
        ticks = []
        a.progress_cb = lambda frac, text: ticks.append((frac, text))
        a.get_chapters(SID)
        assert [f for f, _ in ticks] == [0.5, 1.0] and "page 2 of 2" in ticks[1][1]

    def test_no_english_chapters_is_a_layout_change(self):
        a, _ = _adapter({f"{API}/title/chapter-listing?title_id={SID}&limit=100&page=1": js(
            {"status": "success", "data": [_chapter(C1, 1, lang="fr")],
             "pagination": {"total_pages": 1}})})
        with pytest.raises(mangaball.LayoutChanged):
            a.get_chapters(SID)


class TestPages:
    def test_pages_carry_the_referer_and_skip_non_https(self):
        pages = ["https://img.example/1.webp", "http://img.example/2.webp",
                 "https://img.example/3.webp"]
        a, _ = _adapter({f"{API}/chapter-detail?chapter_id={C1}": js(
            {"status": "success", "data": {"chapter": {"pages": pages}}})})
        refs = a.get_pages(ChapterInfo("mangaball", SID, C1, "Chapter 1"))
        assert [r.url for r in refs] == [pages[0], pages[2]]
        assert refs[0].headers == {"Referer": mangaball.REFERER}

    def test_a_chapter_with_no_pages_is_a_layout_change(self):
        a, _ = _adapter({f"{API}/chapter-detail?chapter_id={C1}": js(
            {"status": "success", "data": {"chapter": {"pages": []}}})})
        with pytest.raises(mangaball.LayoutChanged):
            a.get_pages(ChapterInfo("mangaball", SID, C1, "Chapter 1"))


class TestUrls:
    def test_series_links_on_either_domain(self):
        a, _ = _adapter({})
        assert a.parse_url(f"https://mangaball.com/title-detail/{SID}-test-camp") == ("series", SID)
        assert a.parse_url(f"https://mangaball.net/title-detail/{SID}") == ("series", SID)
        assert a.parse_url(f"https://mangaball.com/chapter-detail/{C1}") is None
        assert a.parse_url("https://mangaball.com/title-detail/not-hex") is None


def test_the_terms_finding_is_recorded():
    caps = mangaball.MangaBallSource(client=None).capabilities()
    assert caps.automation_permission == "EXPLICITLY_RESTRICTED"
    assert "/api/" in caps.terms["robots_txt"] and "prohibited" in caps.terms["read"]


class TestRedirectAndLoop:
    def test_a_redirect_target_is_called_directly_afterwards_and_keeps_the_floor(self):
        other = "https://mangaball.net/api/v1"
        first = Response(200, {"content-type": "application/json"},
                         json.dumps({"status": "success", "data": {"id": SID, "name": "Test"}}).encode(),
                         f"{other}/title/{SID}")
        a, t = _adapter({f"{API}/title/{SID}": first,
                         f"{other}/chapter-detail?chapter_id={C1}": js(
                             {"status": "success", "data": {"chapter": {"pages": ["https://i.example/1.webp"]}}})})
        a.get_series(SID)
        a.get_pages(ChapterInfo("mangaball", SID, C1, "Chapter 1"))
        assert t.urls() == [f"{API}/title/{SID}", f"{other}/chapter-detail?chapter_id={C1}"]
        assert mangaball.MangaBallSource.host_aliases == {"mangaball.com": "mangaball.com",
                                                          "mangaball.net": "mangaball.com"}

    def test_a_redirect_to_another_site_is_not_followed_up(self):
        a, t = _adapter({f"{API}/title/{SID}": Response(
            200, {"content-type": "application/json"},
            json.dumps({"status": "success", "data": {"id": SID, "name": "Test"}}).encode(),
            "https://elsewhere.example/api/v1/title/x")})
        a.get_series(SID)
        assert mangaball._api_root["value"] == mangaball.API

    def test_a_page_of_repeated_rows_ends_the_list(self):
        def page(n):
            return js({"status": "success", "data": [_chapter(C1, 1), _chapter(C2, 2)],
                       "pagination": {"page": n, "total_pages": 400}})
        a, t = _adapter({f"{API}/title/chapter-listing?title_id={SID}&limit=100&page={n}": page(n)
                         for n in range(1, 6)})
        assert [c.chapter_id for c in a.get_chapters(SID)] == [C1, C2]
        assert len(t.calls) == 2

    def test_an_empty_page_ends_the_list(self):
        def page(n, rows):
            return js({"status": "success", "data": rows,
                       "pagination": {"page": n, "total_pages": 400}})
        a, t = _adapter({
            f"{API}/title/chapter-listing?title_id={SID}&limit=100&page=1": page(1, [_chapter(C1, 1)]),
            f"{API}/title/chapter-listing?title_id={SID}&limit=100&page=2": page(2, [])})
        assert len(a.get_chapters(SID)) == 1 and len(t.calls) == 2


class TestPartialList:
    @staticmethod
    def _page(n, total=5):
        return js({"status": "success", "data": [_chapter(f"6b0e10bddf2ada302cf0000{n}", n)],
                   "pagination": {"page": n, "total_pages": total}})

    def test_a_later_page_that_fails_keeps_what_was_read_and_says_so(self):
        routes = {f"{API}/title/chapter-listing?title_id={SID}&limit=100&page={n}": self._page(n)
                  for n in (1, 2)}
        a, _ = _adapter(routes)
        chapters = a.get_chapters(SID)
        assert len(chapters) == 2
        assert "first 2 of 5 pages" in a.chapter_notice and "carry on" in a.chapter_notice

    def test_a_complete_list_has_no_notice_and_a_second_call_clears_an_old_one(self):
        a, _ = _adapter({f"{API}/title/chapter-listing?title_id={SID}&limit=100&page=1": self._page(1, total=1)})
        a.chapter_notice = "old"
        a.get_chapters(SID)
        assert a.chapter_notice == ""

    def test_a_first_page_that_fails_is_still_a_failure(self):
        a, _ = _adapter({})
        with pytest.raises(SourceError):
            a.get_chapters(SID)
        assert a.chapter_notice == ""

    def test_a_list_taking_too_long_is_handed_back_partial(self, monkeypatch):
        monkeypatch.setattr(mangaball, "MAX_LIST_SECONDS", -1.0)
        routes = {f"{API}/title/chapter-listing?title_id={SID}&limit=100&page={n}": self._page(n)
                  for n in (1, 2, 3)}
        a, t = _adapter(routes)
        assert len(a.get_chapters(SID)) == 1 and len(t.calls) == 1
        assert "taking too long" in a.chapter_notice


class TestCarryingOn:
    @staticmethod
    def _page(n, total=4, newest_first=True):
        a, b = (n * 2 - 1, n * 2) if not newest_first else (100 - n * 2 + 1, 100 - n * 2)
        return js({"status": "success",
                   "data": [_chapter(f"6b0e10bddf2ada302cf{n}{i:04d}", x) for i, x in enumerate((a, b))],
                   "pagination": {"page": n, "total_pages": total}})

    def _routes(self, upto, **kw):
        return {f"{API}/title/chapter-listing?title_id={SID}&limit=100&page={n}": self._page(n, **kw)
                for n in range(1, upto + 1)}

    def test_a_stopped_list_carries_on_from_the_next_page_and_says_the_order(self):
        a, t = _adapter(self._routes(2))
        short = a.get_chapters(SID)
        assert len(short) == 4 and "newest chapters are listed" in a.chapter_notice
        assert "first 2 of 4 pages" in a.chapter_notice and "carry on" in a.chapter_notice
        t.routes.update(self._routes(4))
        t.calls.clear()
        full = a.get_chapters(SID)
        assert len(full) == 8 and a.chapter_notice == ""
        # The last page already read is read again, so rows that shifted are not lost.
        assert [c["url"].split("page=")[1] for c in t.calls] == ["2", "3", "4"]
        assert mangaball._saved_lists == {}

    def test_an_oldest_first_list_says_so(self):
        a, _ = _adapter(self._routes(2, newest_first=False))
        a.get_chapters(SID)
        assert "oldest chapters are listed" in a.chapter_notice

    def test_a_kept_list_is_dropped_after_half_an_hour(self):
        a, t = _adapter(self._routes(2))
        a.get_chapters(SID)
        t.clock.t += mangaball.RESUME_SECONDS + 1
        t.routes.update(self._routes(4))
        t.calls.clear()
        a.get_chapters(SID)
        assert t.calls[0]["url"].endswith("page=1")
