"""
tests/test_sources_rawkuma.py -- the Rawkuma adapter, against small invented
fixtures shaped like the rebuilt site's pages seen 2026-12-26. No request reaches
the real site.
"""
import json

import pytest

from sources.adapters import rawkuma
from sources.http_transport import Response
from sources.models import ChapterInfo, PageRef, SourceError

from .sources_helpers import FakeClock, ScriptedTransport, html, make_client

pytestmark = pytest.mark.usefixtures("isolated_db")

BASE = rawkuma.BASE_URL
HOME_URL = f"{BASE}/"
SERIES_URL = f"{BASE}/series/test-camp"
CHAPTER_URL = f"{BASE}/series/test-camp/chapter/2"

HOME = (
    '<html><body><section id="top50"><div id="topScroll">'
    '<a href="/series/test-camp" data-slug="test-camp" class="card"><div class="cover">'
    '<img src="https://cdn.rawkuma.com/cover/c1.jpg" alt="Test Camp &amp; Co cover"></div>'
    '<div class="title">Test Camp &amp; Co...</div></a>'
    '<a href="/series/other-title" class="card"><div class="title">Other Title</div></a>'
    '<a href="/series/test-camp" class="card"><div class="title">Dup</div></a>'
    '<a href="/series/../etc" class="card"><div class="title">Bad</div></a>'
    '</div></section>'
    '<section id="latest"><div id="latestGrid">'
    '<article class="updateItem"><a href="/series/fresh-one" title="Fresh One" class="thumb">'
    '<img src="https://cdn.rawkuma.com/cover/f1.jpg" alt="Fresh One cover"></a>'
    '<div><a href="/series/fresh-one" title="Fresh One" class="uTitle">Fresh One</a>'
    '<div class="chapters"><a href="/series/fresh-one/chapter/3">Chapter 3</a></div></div></article>'
    '<article class="updateItem"><a href="/series/test-camp" title="Test Camp" class="thumb"></a></article>'
    '</div></section></body></html>')

_LD = {"@context": "https://schema.org", "@graph": [
    {"@type": "WebSite", "name": "Site"},
    {"@type": "ComicSeries", "name": "Test Camp", "description": "Cut\u2026",
     "author": [{"@type": "Person", "name": "Some Author"}], "genre": ["Action", "Comedy"]}]}
SERIES = (f'<html><head><script type="application/ld+json">{json.dumps(_LD)}</script>'
          '<meta property="og:image" content="https://cdn.rawkuma.com/cover/c1.jpg"></head><body>'
          '<span class="mangaStatusPill">manga</span><span class="mangaStatusPill">Ongoing</span>'
          '<p class="mangaSynopsis">A camping &amp; story.</p>'
          '<a href="/series/test-camp/chapter/10">10</a>'
          '<a href="/series/test-camp/chapter/2">2</a>'
          '<a href="/series/test-camp/chapter/2">dup</a>'
          '<a href="/series/test-camp/chapter/1.5">1.5</a>'
          '<a href="/series/other/chapter/1">elsewhere</a></body></html>')
CHAPTER = ("<html><img src='https://rawkuma.net/logo.png'>"
           "<img class='fitWidth readerPage' src='https://cdn.rawkuma.com/i/test-camp/2/1.jpg'>"
           "<img class='fitWidth readerPage' src='https://cdn.rawkuma.com/i/test-camp/2/2.jpg'>"
           "<img class='fitWidth readerPage' src='https://cdn.rawkuma.com/i/test-camp/2/1.jpg'></html>")


def _adapter(routes):
    clock = FakeClock()
    t = ScriptedTransport(routes, clock)
    return rawkuma.RawkumaSource(client=make_client("rawkuma", t, clock, max_retries=0)), t


class TestLists:
    def test_popular_reads_the_home_page_cards_once_per_series(self):
        a, _ = _adapter({HOME_URL: html(HOME)})
        rows = a.popular()
        assert [(r.series_id, r.title) for r in rows] == [("test-camp", "Test Camp & Co"), ("other-title", "Other Title")]
        assert rows[0].url == SERIES_URL and rows[0].cover_url == "https://cdn.rawkuma.com/cover/c1.jpg"
        assert rows[1].cover_url == ""

    def test_latest_reads_the_update_cards(self):
        a, _ = _adapter({HOME_URL: html(HOME)})
        assert [(r.series_id, r.title) for r in a.latest()] == [("fresh-one", "Fresh One"), ("test-camp", "Test Camp")]

    def test_later_pages_are_empty_without_a_request(self):
        a, t = _adapter({})
        assert a.popular(2) == [] and a.latest(2) == [] and not t.calls

    def test_a_home_page_without_the_lists_is_a_layout_change(self):
        a, _ = _adapter({HOME_URL: html("<html>new</html>")})
        with pytest.raises(rawkuma.LayoutChanged):
            a.popular()
        with pytest.raises(rawkuma.LayoutChanged):
            a.latest()



class TestSearch:
    URL = f"{BASE}/search?q=camp%20site"
    PAGE = ('<html><main><div class="catalogHeader"><h1>Search: camp site</h1></div><div class="catalogGrid">'
            '<article class="card"><a href="/series/test-camp" title="Test Camp &amp; Co">'
            '<div class="cover"><img src="https://cdn.rawkuma.com/cover/c1.jpg"></div></a></article>'
            '<article class="card"><a href="/series/other-title" title="Other Title"><div class="cover"></div></a></article>'
            '<article class="card"><a href="/series/test-camp" title="Dup"></a></article>'
            '<article class="card"><a href="/series/../etc" title="Bad"></a></article>'
            '</div></main></html>')

    def test_reads_the_result_cards_once_per_series(self):
        a, _ = _adapter({self.URL: html(self.PAGE)})
        rows = a.search(" camp site ")
        assert [(r.series_id, r.title) for r in rows] == [("test-camp", "Test Camp & Co"), ("other-title", "Other Title")]
        assert rows[0].url == SERIES_URL and rows[0].cover_url == "https://cdn.rawkuma.com/cover/c1.jpg"
        assert rows[1].cover_url == ""

    def test_no_match_is_an_empty_list_but_a_changed_page_is_a_layout_change(self):
        a, _ = _adapter({self.URL: html('<html><div class="catalogHeader"></div></html>')})
        assert a.search("camp site") == []
        b, _ = _adapter({self.URL: html("<html>new</html>")})
        with pytest.raises(rawkuma.LayoutChanged):
            b.search("camp site")

    def test_later_pages_and_blank_queries_make_no_request(self):
        a, t = _adapter({})
        assert a.search("camp", page=2) == [] and a.search("  ") == [] and not t.calls


class TestSeries:
    def test_parses_details(self):
        a, _ = _adapter({SERIES_URL: html(SERIES)})
        info = a.get_series("test-camp")
        assert (info.title, info.authors, info.genres) == ("Test Camp", ["Some Author"], ["Action", "Comedy"])
        assert info.description == "A camping & story."
        assert info.cover_url == "https://cdn.rawkuma.com/cover/c1.jpg"
        assert info.status == "ongoing" and info.language == "ja"

    def test_a_completed_pill_gives_completed(self):
        a, _ = _adapter({SERIES_URL: html(SERIES.replace("Ongoing", "completed"))})
        assert a.get_series("test-camp").status == "completed"

    def test_missing_details_is_a_layout_change(self):
        a, _ = _adapter({SERIES_URL: html("<html></html>")})
        with pytest.raises(rawkuma.LayoutChanged):
            a.get_series("test-camp")

    def test_unsafe_series_id_is_refused_before_any_request(self):
        a, t = _adapter({})
        with pytest.raises(rawkuma.LayoutChanged):
            a.get_series("../etc")
        assert not t.calls


class TestChapters:
    def test_sorted_oldest_first_deduplicated_and_scoped_to_the_series(self):
        a, _ = _adapter({SERIES_URL: html(SERIES)})
        chapters = a.get_chapters("test-camp")
        assert [c.chapter_id for c in chapters] == ["chapter-1.5", "chapter-2", "chapter-10"]
        assert chapters[1].title == "Chapter 2" and chapters[1].url == CHAPTER_URL

    def test_no_chapters_is_a_layout_change(self):
        a, _ = _adapter({SERIES_URL: html("<html></html>")})
        with pytest.raises(rawkuma.LayoutChanged):
            a.get_chapters("test-camp")

    def test_a_chapter_the_series_had_under_an_old_id_is_not_new(self, isolated_db):
        from sources import store
        store.track_series("rawkuma", "test-camp", "Test Camp")
        old = ChapterInfo("rawkuma", "test-camp", "chapter-2.200", "Chapter 2", "")
        store.record_new_chapters("rawkuma", "test-camp", [old])
        a, _ = _adapter({SERIES_URL: html(SERIES)})
        from sources import chapter_check
        new = chapter_check.check_series(a, {"source": "rawkuma", "series_id": "test-camp"})
        assert [c.title for c in new] == ["Chapter 1.5", "Chapter 10"]


class TestPages:
    def test_only_reader_images_in_order_without_repeats(self):
        a, _ = _adapter({CHAPTER_URL: html(CHAPTER)})
        pages = a.get_pages(ChapterInfo("rawkuma", "test-camp", "chapter-2", "Chapter 2", CHAPTER_URL))
        assert [p.url for p in pages] == ["https://cdn.rawkuma.com/i/test-camp/2/1.jpg",
                                          "https://cdn.rawkuma.com/i/test-camp/2/2.jpg"]
        assert pages[0].headers == {"Referer": rawkuma.REFERER}

    def test_an_id_from_before_the_rebuild_opens_the_same_chapter(self):
        a, _ = _adapter({CHAPTER_URL: html(CHAPTER)})
        pages = a.get_pages(ChapterInfo("rawkuma", "test-camp", "chapter-2.200", "Chapter 2", ""))
        assert len(pages) == 2 and pages[0].chapter_id == "chapter-2"

    def test_a_chapter_without_images_is_a_layout_change(self):
        a, _ = _adapter({CHAPTER_URL: html("<html></html>")})
        with pytest.raises(rawkuma.LayoutChanged):
            a.get_pages(ChapterInfo("rawkuma", "test-camp", "chapter-2", "Chapter 2", CHAPTER_URL))

    def test_an_unusable_chapter_id_is_refused_before_any_request(self):
        a, t = _adapter({})
        with pytest.raises(rawkuma.LayoutChanged):
            a.get_pages(ChapterInfo("rawkuma", "test-camp", "../x", "x", ""))
        assert not t.calls

    def test_download_returns_bytes_and_extension(self):
        url = "https://cdn.rawkuma.com/i/test-camp/2/1.jpg"
        a, _ = _adapter({url: Response(200, {"content-type": "image/jpeg"}, b"JPEG", "")})
        assert a.download_page(PageRef("rawkuma", "c", 0, url)) == (b"JPEG", ".jpg")

    def test_download_refuses_a_non_image(self):
        url = "https://cdn.rawkuma.com/i/x/1.jpg"
        a, _ = _adapter({url: Response(200, {"content-type": "text/html"}, b"blocked", "")})
        with pytest.raises(SourceError):
            a.download_page(PageRef("rawkuma", "c", 0, url))


class TestChapterNumbers:
    @pytest.mark.parametrize("chapter_id,number", [
        ("chapter-5", "5"), ("chapter-4.5", "4.5"), ("chapter-5.1234", "5"), ("chapter-4.5.1234", "4.5"),
        ("chapter-12.25", "12.25"), ("5", ""), ("chapter-", "")])
    def test_both_id_shapes_give_the_number(self, chapter_id, number):
        assert rawkuma.chapter_number(chapter_id) == number


class TestParseUrl:
    def test_series_chapter_and_foreign_urls(self):
        a, _ = _adapter({})
        assert a.parse_url(f"{BASE}/series/test-camp") == ("series", "test-camp")
        kind, ch = a.parse_url(f"{BASE}/series/test-camp/chapter/2")
        assert (kind, ch.chapter_id, ch.url) == ("chapter", "chapter-2", CHAPTER_URL)
        assert a.parse_url(f"{BASE}/library") is None
        assert a.parse_url("https://example.com/series/x") is None

    def test_links_from_before_the_rebuild_still_resolve(self):
        a, _ = _adapter({})
        assert a.parse_url(f"{BASE}/manga/test-camp/") == ("series", "test-camp")
        kind, ch = a.parse_url(f"{BASE}/manga/test-camp/chapter-2.200/")
        assert (kind, ch.chapter_id, ch.url) == ("chapter", "chapter-2", CHAPTER_URL)


class TestSenmangaLinks:
    def test_series_and_chapter_links_map_to_rawkuma_ids(self):
        a, _ = _adapter({})
        assert a.matches_url("https://raw.senmanga.com/test-camp/2.200")
        assert a.parse_url("https://raw.senmanga.com/test-camp") == ("series", "test-camp")
        kind, ch = a.parse_url("https://raw.senmanga.com/test-camp/2.200")
        assert (kind, ch.chapter_id, ch.url) == ("chapter", "chapter-2", CHAPTER_URL)
        kind, ch = a.parse_url("https://raw.senmanga.com/test-camp/2")
        assert ch.chapter_id == "chapter-2"
        assert a.parse_url("https://raw.senmanga.com/api/read/x") is None
        assert a.parse_url("https://raw.senmanga.com/test-camp/not-a-number") is None
