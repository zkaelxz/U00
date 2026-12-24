"""
sources/adapters/rawkuma.py -- Rawkuma (rawkuma.net, Japanese raw manga).

Rawkuma is a server-rendered WordPress site, so plain GETs are enough and
no JavaScript runs. Selectors and endpoints were checked against the live
site on 2026-11-01:

  search      GET  /wp-admin/admin-ajax.php?type=search_form&action=get_nonce
                                                  hidden `search_nonce` value
              POST /wp-admin/admin-ajax.php?nonce=<n>&action=search
                   body `search_nonce=<n>&query=<q>`   an HTML fragment of
                                                  <a href=".../manga/<slug>/">
                                                  cards (img + h3)
  series      GET  /manga/<slug>/                 ld+json ComicSeries (name,
                                                  author, genre, status) and
                                                  every chapter link
                                                  /manga/<slug>/chapter-<n>.<id>/
  pages       GET  /manga/<slug>/chapter-<n>.<id>/  <img src='https://cdn...'>
                                                  tags under /<slug>/chapter-<n>/

Series and chapter ids come from URLs the site hands us and end up in
request paths and file names, so anything that isn't a plain slug is
refused rather than passed through.
"""

import json
import re
import threading
import time
from html import unescape
from urllib.parse import quote, urljoin, urlsplit

from ..base import (PlainImageDownload, SourceAdapter, blocks, first_block, https_only, img_attrs, last_match,
                    layout_changed_class, soup as _soup)
from ..models import (AutomationPermission, ChapterInfo, ContentAccess, ContentType, FetchFailed, PageRef,
                      SearchResult, SeriesInfo)
from ..registry import register

BASE_URL = "https://rawkuma.net"
AJAX_URL = BASE_URL + "/wp-admin/admin-ajax.php"
REFERER = BASE_URL + "/"
HOST = "rawkuma.net"

_SAFE_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")
_NONCE = re.compile(r"name=['\"]search_nonce['\"]\s+value=['\"]([A-Za-z0-9]{4,40})['\"]")
_CARD = re.compile(r"<a\s+href=\"https?://rawkuma\.net/manga/([^\"/]+)/\"[^<>]*>")
_LINK_END = re.compile(r"</a>")
_MANGA_HREF = re.compile(r"^/manga/([^/]+)/?$")
_CARD_IMG_SRC = re.compile(r"\bsrc=\"([^\"]+)\"")
_CARD_TITLE = re.compile(r"<h3[^<>]*>")
_CARD_TITLE_END = re.compile(r"</h3>")
_CHAPTER_LINK = re.compile(r"href=\"\s*https?://rawkuma\.net/manga/([^\"/]+)/(chapter-([\d.]+?)\.(\d+))/\s*\"")
_PAGE_IMG_SRC = re.compile(r"\bsrc=['\"](https://cdn\.rawkuma\.com/[^'\"]+)['\"]")
_LD_JSON = re.compile(r"<script type=\"application/ld\+json\">")
_SCRIPT_END = re.compile(r"</script>")
_TAGS = re.compile(r"<[^<>]+>")

# First path segments on Senmanga that are site pages, not series.
_SENMANGA_PAGES = {"api", "assets", "img", "search", "genres", "latest", "popular", "login"}

LayoutChanged = layout_changed_class("Rawkuma")

# Adapters are built per call, so the token lives at module level: fetching it per search cost a
# second request plus the pacing gap between the two. The hour cap only bounds how long a
# rotated token is reused; a refused one is dropped so the next search fetches a new one.
_TOKEN_TTL = 3600.0
_token_lock = threading.Lock()
_token = {"value": "", "at": 0.0}


def _safe_slug(value, what: str) -> str:
    slug = str(value or "")
    if not _SAFE_SLUG.fullmatch(slug):
        raise LayoutChanged(f"a usable {what}")
    return slug


def _text(fragment: str) -> str:
    return unescape(_TAGS.sub("", fragment)).strip()


def _number_key(label: str) -> float:
    try:
        return float(label)
    except ValueError:
        return 0.0


def _comic_ld(html: str) -> dict:
    for _, body in blocks(_LD_JSON, _SCRIPT_END, html or ""):
        try:
            data = json.loads(body)
        except ValueError:
            continue
        types = data.get("@type") if isinstance(data, dict) else None
        if types and "ComicSeries" in (types if isinstance(types, list) else [types]):
            return data
    return {}


@register
class RawkumaSource(PlainImageDownload, SourceAdapter):
    name = "rawkuma"
    display_name = "Rawkuma"
    homepage = "https://rawkuma.net"
    content_types = [ContentType.MANGA.value]
    languages = ["ja"]
    # raw.senmanga.com serves Rawkuma's catalogue under the same slugs and chapter ids.
    url_patterns = [r"rawkuma\.net/manga/[A-Za-z0-9]", r"raw\.senmanga\.com/[A-Za-z0-9]"]
    # Fast stays off: the site has no terms page to vet, and the sources pacing tests allow Fast
    # only for sites whose evidence was recorded on the vetting date.
    host_min_interval = {HOST: 2.5}
    default_headers = {"Referer": REFERER}
    images_only = True

    def _nonce(self) -> str:
        with _token_lock:
            if _token["value"] and time.monotonic() - _token["at"] < _TOKEN_TTL:
                return _token["value"]
            resp = self.client.get(f"{AJAX_URL}?type=search_form&action=get_nonce",
                                   action="Preparing the Rawkuma search", use_cache=False)
            m = _NONCE.search(resp.text)
            if not m:
                _token["value"] = ""
                raise LayoutChanged("the search form's token")
            _token.update(value=m.group(1), at=time.monotonic())
            return _token["value"]

    def _search_html(self, query: str, nonce: str) -> str:
        resp = self.client.post(
            f"{AJAX_URL}?nonce={nonce}&action=search",
            data=f"search_nonce={nonce}&query=" + quote(query, safe=""),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            action=f"Searching Rawkuma for {query!r}")
        # WordPress answers a refused nonce with a bare 0 or -1 rather than an HTML fragment.
        if resp.text.strip() in ("0", "-1"):
            raise FetchFailed("Rawkuma refused the search token")
        return resp.text

    def search(self, query: str, page: int = 1):
        query = query.strip()
        if page > 1 or not query:
            # The site's search box returns one fixed-size list with no paging.
            return []
        try:
            text = self._search_html(query, self._nonce())
        except FetchFailed:
            # Fetching a fresh token here ran past the search deadline on the test PC, so this search
            # is lost either way; failing at once frees its slot and the next search fetches the token.
            with _token_lock:
                _token.update(value="", at=0.0)
            raise
        out, seen = [], set()
        for m, body in blocks(_CARD, _LINK_END, text):
            slug, title = m.group(1), _text(first_block(_CARD_TITLE, _CARD_TITLE_END, body))
            if not _SAFE_SLUG.fullmatch(slug) or slug in seen or not title:
                continue
            seen.add(slug)
            img = next(filter(None, (last_match(_CARD_IMG_SRC, a) for a in img_attrs(body))), "")
            out.append(SearchResult(self.name, slug, title,
                                    f"{BASE_URL}/manga/{slug}/", https_only(img)))
        return out

    def latest(self, page: int = 1):
        resp = self.client.get(f"{BASE_URL}/latest-update/?the_page={int(page)}",
                               action="Loading Rawkuma's latest list", use_cache=False)
        # Each series appears as a large and a small card, so the fields merge by slug.
        rows = {}
        for a in _soup(resp.text).find_all("a", href=True):
            m = _MANGA_HREF.match(urlsplit(str(a["href"])).path)
            if not m or not _SAFE_SLUG.fullmatch(m.group(1)):
                continue
            row = rows.setdefault(m.group(1), {"title": "", "cover": ""})
            h1 = a.find("h1")
            img = a.find("img")
            row["title"] = row["title"] or _text(h1.get_text(" ") if h1 else "")
            row["cover"] = row["cover"] or (https_only(img.get("src")) if img else "")
        if not rows and "/manga/" not in resp.text:
            raise LayoutChanged("the latest list")
        return [SearchResult(self.name, slug, r["title"], f"{BASE_URL}/manga/{slug}/", r["cover"])
                for slug, r in rows.items() if r["title"]]

    def _series_html(self, series_id: str) -> str:
        series_id = _safe_slug(series_id, "series id")
        return self.client.get(f"{BASE_URL}/manga/{series_id}/", action=f"Loading series {series_id}",
                               use_cache=False).text

    def get_series(self, series_id: str):
        html = self._series_html(series_id)
        ld = _comic_ld(html)
        if not ld.get("name"):
            raise LayoutChanged("this series's details")
        author = ld.get("author")
        author_list = author if isinstance(author, list) else [author]
        authors = [a["name"] for a in author_list if isinstance(a, dict) and a.get("name")]
        raw_genres = ld.get("genre")
        genres = [str(g) for g in raw_genres] if isinstance(raw_genres, list) else []
        image = ld.get("image")
        cover = image.get("url") if isinstance(image, dict) else image
        done = str(ld.get("isCompleted")).lower() == "true"
        return SeriesInfo(
            self.name, series_id, unescape(str(ld["name"])), f"{BASE_URL}/manga/{series_id}/",
            https_only(cover), authors=authors, description=unescape(str(ld.get("description") or "")),
            genres=genres,
            status="completed" if done else "ongoing",
            content_type=ContentType.MANGA.value, language="ja")

    def get_chapters(self, series_id: str):
        html = self._series_html(series_id)
        rows, seen = [], set()
        for slug, chapter_id, label, _site_id in _CHAPTER_LINK.findall(html):
            if slug != series_id or chapter_id in seen:
                continue
            seen.add(chapter_id)
            rows.append((_number_key(label), label, chapter_id))
        if not rows:
            raise LayoutChanged("any chapters in this series")
        rows.sort()
        return [ChapterInfo(self.name, series_id, chapter_id, f"Chapter {label}",
                            f"{BASE_URL}/manga/{series_id}/{chapter_id}/")
                for _, label, chapter_id in rows]

    def _resolve_chapter_id(self, series_id: str, chapter_id: str) -> str:
        """A pasted Senmanga link can carry just the chapter number; the real id has the site's suffix."""
        if re.fullmatch(r"chapter-[\d.]+\.\d+", chapter_id):
            return chapter_id
        wanted = chapter_id.removeprefix("chapter-")
        for chapter in self.get_chapters(series_id):
            if chapter.chapter_id.startswith(f"chapter-{wanted}."):
                return chapter.chapter_id
        raise LayoutChanged("that chapter in this series")

    def get_pages(self, chapter):
        chapter = ChapterInfo(chapter.source, chapter.series_id,
                              self._resolve_chapter_id(_safe_slug(chapter.series_id, "series id"),
                                                       _safe_slug(chapter.chapter_id, "chapter id")),
                              chapter.title, chapter.url)
        path = f"/manga/{_safe_slug(chapter.series_id, 'series id')}/" \
               f"{_safe_slug(chapter.chapter_id, 'chapter id')}/"
        html = self.client.get(urljoin(BASE_URL, path), action=f"Loading chapter {chapter.title}").text
        srcs = (last_match(_PAGE_IMG_SRC, a) for a in img_attrs(html))
        urls = list(dict.fromkeys(u for u in srcs if u))
        if not urls:
            raise LayoutChanged("any page images in this chapter")
        return [PageRef(self.name, chapter.chapter_id, i, u, headers={"Referer": REFERER})
                for i, u in enumerate(urls)]

    def parse_url(self, url: str):
        if not self.matches_url(url):
            return None
        split = urlsplit(url)
        parts = [p for p in split.path.split("/") if p]
        if (split.hostname or "").endswith("senmanga.com"):
            # /<slug> or /<slug>/<number>[.<id>], the same slugs and ids as Rawkuma
            if not parts or not _SAFE_SLUG.fullmatch(parts[0]) or parts[0] in _SENMANGA_PAGES:
                return None
            if len(parts) == 1:
                return ("series", parts[0])
            if len(parts) == 2 and re.fullmatch(r"\d+(?:\.\d+){0,2}", parts[1]):
                return ("chapter", ChapterInfo(self.name, parts[0], f"chapter-{parts[1]}",
                                               f"Chapter {parts[1]}",
                                               f"{BASE_URL}/manga/{parts[0]}/chapter-{parts[1]}/"))
            return None
        if len(parts) < 2 or parts[0] != "manga" or not _SAFE_SLUG.fullmatch(parts[1]):
            return None
        if len(parts) == 2:
            return ("series", parts[1])
        if len(parts) == 3 and parts[2].startswith("chapter-") and _SAFE_SLUG.fullmatch(parts[2]):
            return ("chapter", ChapterInfo(self.name, parts[1], parts[2], parts[2],
                                           f"{BASE_URL}/manga/{parts[1]}/{parts[2]}/"))
        return None

    def capabilities(self):
        caps = super().capabilities()
        caps.content_access_status = ContentAccess.IMAGES.value
        caps.technical = {
            "extraction_method": "static HTML: the series page's ld+json and chapter links, the "
                                 "chapter page's image tags, and the site's public admin-ajax "
                                 "search; no JavaScript runs",
            "browser_required": False,
            "images": "cdn.rawkuma.com JPEGs; served without a Referer too, one is sent anyway",
        }
        caps.terms = {
            "robots_txt": "rawkuma.net/robots.txt (fetched 2026-11-01): `User-agent: *`, "
                          "`Disallow: /wp-admin/` with `Allow: /wp-admin/admin-ajax.php`; no "
                          "Crawl-delay.",
            "read": "No terms page was found on the site (checked 2026-11-01).",
        }
        caps.automation_permission = AutomationPermission.UNKNOWN.value
        return caps

