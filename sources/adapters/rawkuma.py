"""
sources/adapters/rawkuma.py -- Rawkuma (rawkuma.net, Japanese raw manga).

The site is server-rendered (Nuxt), so plain GETs are enough and no JavaScript
runs. Selectors were read from saved pages of the rebuilt site on 2026-12-26:

  search      GET  /search?q=<query>             `.catalogGrid article.card` cards, one list
                                                 (no paging); `.catalogHeader` is on the page
                                                 even when nothing matched
  popular     GET  /                             `#top50 a.card[data-slug]`, the home page's
  latest      GET  /                             "Popular Today" row and `#latest .updateItem`
                                                 cards; the home page is the only list there
                                                 is, so later pages are empty
  series      GET  /series/<slug>                ld+json ComicSeries (name, author, genre),
                                                 `og:image`, `p.mangaSynopsis`, the status
                                                 pill, and every chapter link
                                                 /series/<slug>/chapter/<number>
  pages       GET  /series/<slug>/chapter/<n>    `img.readerPage`

Before the rebuild chapters were /manga/<slug>/chapter-<n>.<site id>/; a chapter id is now
`chapter-<n>` and the old suffixed ids are still understood when a chapter is opened.

Series and chapter ids come from URLs the site hands us and end up in request paths and file
names, so anything that isn't a plain slug is refused rather than passed through.
"""

import json
import re
from html import unescape
from urllib.parse import quote, urlsplit

from ..base import PlainImageDownload, SourceAdapter, https_only, layout_changed_class, soup as _soup
from ..models import (AutomationPermission, ChapterInfo, ContentAccess, ContentType, PageRef, SearchResult,
                      SeriesInfo)
from ..registry import register

BASE_URL = "https://rawkuma.net"
REFERER = BASE_URL + "/"
HOST = "rawkuma.net"

_SAFE_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")
_NUMBER = r"\d{1,5}(?:\.\d{1,2})?"
_CHAPTER_PATH = re.compile(rf"^/series/([^/]+)/chapter/({_NUMBER})/?$")
_SERIES_PATH = re.compile(r"^/series/([^/]+)/?$")
_NEW_ID = re.compile(rf"chapter-({_NUMBER})")
# Before the rebuild an id ended in the site's own chapter id: chapter-5.1234, chapter-4.5.1234.
_OLD_ID = re.compile(rf"chapter-({_NUMBER})\.\d{{3,}}")
_COVER_SUFFIX = re.compile(r"\s+cover$")

# First path segments on Senmanga that are site pages, not series.
_SENMANGA_PAGES = {"api", "assets", "img", "search", "genres", "latest", "popular", "login"}

LayoutChanged = layout_changed_class("Rawkuma")


def _safe_slug(value, what: str) -> str:
    slug = str(value or "")
    if not _SAFE_SLUG.fullmatch(slug):
        raise LayoutChanged(f"a usable {what}")
    return slug


def chapter_number(chapter_id: str) -> str:
    """The chapter number in a chapter id of either era, or "" when it holds none."""
    m = _OLD_ID.fullmatch(chapter_id) or _NEW_ID.fullmatch(chapter_id)
    return m.group(1) if m else ""


def _number_key(label: str) -> float:
    try:
        return float(label)
    except ValueError:
        return 0.0


def _text(node) -> str:
    return re.sub(r"\s+", " ", unescape(node.get_text(" ") if node else "")).strip()


def _comic_ld(html: str) -> dict:
    for script in _soup(html).find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        graph = data.get("@graph") if isinstance(data, dict) else None
        for node in (graph if isinstance(graph, list) else [data]):
            types = node.get("@type") if isinstance(node, dict) else None
            if types and "ComicSeries" in (types if isinstance(types, list) else [types]):
                return node
    return {}


@register
class RawkumaSource(PlainImageDownload, SourceAdapter):
    name = "rawkuma"
    display_name = "Rawkuma"
    homepage = "https://rawkuma.net"
    content_types = [ContentType.MANGA.value]
    languages = ["ja"]
    # raw.senmanga.com serves Rawkuma's catalogue under the same slugs and chapter numbers.
    url_patterns = [r"rawkuma\.net/(?:series|manga)/[A-Za-z0-9]", r"raw\.senmanga\.com/[A-Za-z0-9]"]
    # Fast stays off: the site has no terms page to vet, and the sources pacing tests allow Fast
    # only for sites whose evidence was recorded on the vetting date.
    host_min_interval = {HOST: 2.5}
    default_headers = {"Referer": REFERER}
    images_only = True
    # A chapter changed id with the rebuild; a new id under a title the series already has is the same
    # chapter, so a followed title is not told that all its chapters are new.
    chapter_ids_change = True

    def _home(self) -> str:
        return self.client.get(f"{BASE_URL}/", action="Loading Rawkuma's lists", use_cache=False).text

    def popular(self, page: int = 1):
        if page > 1:
            return []
        rows = []
        for a in _soup(self._home()).select("#top50 a.card[href]"):
            m = _SERIES_PATH.match(urlsplit(str(a["href"])).path)
            img = a.find("img")
            alt = _COVER_SUFFIX.sub("", str(img.get("alt") or "")).strip() if img else ""
            title = alt or _text(a.select_one(".title"))
            if m and _SAFE_SLUG.fullmatch(m.group(1)) and title:
                rows.append((m.group(1), title, https_only(img.get("src")) if img else ""))
        return self._rows(rows, "the popular list")

    def latest(self, page: int = 1):
        if page > 1:
            return []
        rows = []
        for item in _soup(self._home()).select("#latest article.updateItem"):
            a = item.select_one("a[href]")
            m = _SERIES_PATH.match(urlsplit(str(a["href"])).path) if a else None
            img = item.find("img")
            title = str((a.get("title") if a else "") or "").strip() or _text(item.select_one(".uTitle"))
            if m and _SAFE_SLUG.fullmatch(m.group(1)) and title:
                rows.append((m.group(1), title, https_only(img.get("src")) if img else ""))
        return self._rows(rows, "the latest list")

    def search(self, query: str, page: int = 1):
        query = query.strip()
        if page > 1 or not query:
            # The results page is one fixed-size list with no paging seen.
            return []
        soup = _soup(self.client.get(f"{BASE_URL}/search?q={quote(query, safe='')}",
                                     action=f"Searching Rawkuma for {query!r}", use_cache=False).text)
        if not soup.select_one(".catalogHeader"):
            raise LayoutChanged("the search results")
        out, seen = [], set()
        for card in soup.select(".catalogGrid article.card"):
            a = card.select_one("a[href]")
            m = _SERIES_PATH.match(urlsplit(str(a["href"])).path) if a else None
            img = card.find("img")
            title = str((a.get("title") if a else "") or "").strip()
            if m and _SAFE_SLUG.fullmatch(m.group(1)) and title and m.group(1) not in seen:
                seen.add(m.group(1))
                out.append(SearchResult(self.name, m.group(1), title, f"{BASE_URL}/series/{m.group(1)}",
                                        https_only(img.get("src")) if img else ""))
        return out

    def _rows(self, rows: list, what: str):
        if not rows:
            raise LayoutChanged(what)
        out, seen = [], set()
        for slug, title, cover in rows:
            if slug not in seen:
                seen.add(slug)
                out.append(SearchResult(self.name, slug, title, f"{BASE_URL}/series/{slug}", cover))
        return out

    def _series_html(self, series_id: str) -> str:
        series_id = _safe_slug(series_id, "series id")
        return self.client.get(f"{BASE_URL}/series/{series_id}", action=f"Loading series {series_id}",
                               use_cache=False).text

    def get_series(self, series_id: str):
        html = self._series_html(series_id)
        ld = _comic_ld(html)
        if not ld.get("name"):
            raise LayoutChanged("this series's details")
        soup = _soup(html)
        author = ld.get("author")
        author_list = author if isinstance(author, list) else [author]
        authors = [a["name"] for a in author_list if isinstance(a, dict) and a.get("name")]
        raw_genres = ld.get("genre")
        genres = [str(g) for g in raw_genres] if isinstance(raw_genres, list) else []
        og = soup.find("meta", attrs={"property": "og:image"})
        pills = {_text(p).lower() for p in soup.select(".mangaStatusPill")}
        return SeriesInfo(
            self.name, series_id, unescape(str(ld["name"])), f"{BASE_URL}/series/{series_id}",
            https_only(og.get("content")) if og else "", authors=authors,
            description=_text(soup.select_one("p.mangaSynopsis")) or unescape(str(ld.get("description") or "")),
            genres=genres, status="completed" if "completed" in pills else "ongoing",
            content_type=ContentType.MANGA.value, language="ja")

    def get_chapters(self, series_id: str):
        series_id = _safe_slug(series_id, "series id")
        html = self._series_html(series_id)
        found = {}
        for a in _soup(html).find_all("a", href=True):
            m = _CHAPTER_PATH.match(urlsplit(str(a["href"])).path)
            if m and m.group(1) == series_id:
                found[m.group(2)] = None
        if not found:
            raise LayoutChanged("any chapters in this series")
        rows = sorted(found, key=_number_key)
        return [ChapterInfo(self.name, series_id, f"chapter-{n}", f"Chapter {n}",
                            f"{BASE_URL}/series/{series_id}/chapter/{n}") for n in rows]

    def get_pages(self, chapter):
        series_id = _safe_slug(chapter.series_id, "series id")
        number = chapter_number(str(chapter.chapter_id or ""))
        if not number:
            raise LayoutChanged("a usable chapter id")
        html = self.client.get(f"{BASE_URL}/series/{series_id}/chapter/{number}",
                               action=f"Loading chapter {chapter.title}").text
        urls = []
        for img in _soup(html).select("img.readerPage"):
            url = https_only(img.get("src"))
            if url and url not in urls:
                urls.append(url)
        if not urls:
            raise LayoutChanged("any page images in this chapter")
        cid = f"chapter-{number}"
        return [PageRef(self.name, cid, i, u, headers={"Referer": REFERER}) for i, u in enumerate(urls)]

    def parse_url(self, url: str):
        if not self.matches_url(url):
            return None
        split = urlsplit(url)
        parts = [p for p in split.path.split("/") if p]
        if (split.hostname or "").endswith("senmanga.com"):
            # /<slug> or /<slug>/<number>[.<id>], the same slugs and chapter numbers as Rawkuma
            if not parts or not _SAFE_SLUG.fullmatch(parts[0]) or parts[0] in _SENMANGA_PAGES:
                return None
            if len(parts) == 1:
                return ("series", parts[0])
            if len(parts) == 2 and re.fullmatch(r"\d+(?:\.\d+){0,2}", parts[1]):
                number = chapter_number(f"chapter-{parts[1]}") or parts[1].split(".")[0]
                return ("chapter", self._chapter(parts[0], number))
            return None
        if len(parts) < 2 or parts[0] not in ("series", "manga") or not _SAFE_SLUG.fullmatch(parts[1]):
            return None
        if len(parts) == 2:
            return ("series", parts[1])
        if parts[0] == "series" and len(parts) == 4 and parts[2] == "chapter" and re.fullmatch(_NUMBER, parts[3]):
            return ("chapter", self._chapter(parts[1], parts[3]))
        if parts[0] == "manga" and len(parts) == 3 and chapter_number(parts[2]):
            return ("chapter", self._chapter(parts[1], chapter_number(parts[2])))
        return None

    def _chapter(self, series_id: str, number: str) -> ChapterInfo:
        return ChapterInfo(self.name, series_id, f"chapter-{number}", f"Chapter {number}",
                           f"{BASE_URL}/series/{series_id}/chapter/{number}")

    def capabilities(self):
        caps = super().capabilities()
        caps.content_access_status = ContentAccess.IMAGES.value
        caps.technical = {
            "extraction_method": "static HTML: the home page's Popular and Latest cards, the search results "
                                 "page, the series page's ld+json and chapter links, the chapter page's "
                                 "image tags; no JavaScript runs.",
            "browser_required": False,
            "images": "cdn.rawkuma.com JPEGs; served without a Referer too, one is sent anyway",
        }
        caps.terms = {
            "robots_txt": "rawkuma.net/robots.txt (fetched 2026-11-01): `User-agent: *`, no Crawl-delay "
                          "(not read again after the 2026-12-26 rebuild).",
            "read": "No terms page was found on the site (checked 2026-11-01).",
        }
        caps.automation_permission = AutomationPermission.UNKNOWN.value
        return caps
