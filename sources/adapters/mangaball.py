"""
sources/adapters/mangaball.py -- MangaBall (mangaball.com, English manga/manhwa/manhua).

A Next.js app whose pages are client-rendered, so every list comes from its JSON API under
/api/v1 (plain GETs, no cookies, checked 2026-12-01 from a home connection):

  latest      GET /title/recently-updated?page=<n>&limit=24&adult_mode=<mode>
  popular     GET /title/search-advanced?sort=views_week&order=desc&page=<n>&limit=24
  search      GET /title/search-advanced?keyword=<q>&page=<n>&limit=24
  series      GET /title/<id>
  chapters    POST /chapter/chapter-listing-by-title-id {"title_id"}  (every chapter in one reply)
              fallback GET /title/chapter-listing?title_id=<id>&page=<n>   (5 per page by default; `limit=50` is honoured, 2026-12-02)
  pages       GET /chapter-detail?chapter_id=<id>                 data.chapter.pages = image URLs

`adult_mode` is `no_18` (the default here) or `all` when the adult switch is on, on every list.
Lists answer 200 with an empty `data` past the last page. Page images need the site's Referer.

The site's robots.txt disallows /api/ and its site rules prohibit automated scraping without
API approval; shipped by owner decision, recorded in capabilities().
"""

import json
import re
from urllib.parse import quote, urlsplit

from ..base import PlainImageDownload, SourceAdapter, layout_changed_class, https_only
from ..models import (AutomationPermission, ChapterInfo, ContentAccess, ContentType, FetchFailed,
                      PageRef, SearchResult, SeriesInfo)
from ..registry import register

BASE_URL = "https://mangaball.com"
API = BASE_URL + "/api/v1"
REFERER = BASE_URL + "/"
HOST = "mangaball.com"
PAGE_SIZE = 24
# Chapters come in copies from several scan sites; English is the only language the site's
# readers here want, so other languages are dropped.
CHAPTER_LANGUAGE = "en"
# A series of thousands of chapters would otherwise keep a job fetching 5 chapters a request.
# 50 rows a page is 3 requests for 110 chapters instead of 22; at the 5 s host floor that is the
# difference between a minute-plus and a few seconds.
CHAPTER_PAGE_LIMIT = 50
MAX_CHAPTER_PAGES = 400

_ID = re.compile(r"[0-9a-f]{24}")
_COVER_HOST = "https://bulbasaur.poke-black-and-white.net/covers"

LayoutChanged = layout_changed_class("MangaBall", "API response")


def _safe_id(value, what: str) -> str:
    value = str(value or "")
    if not _ID.fullmatch(value):
        raise LayoutChanged(f"a usable {what}")
    return value


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _cover(entry: dict) -> str:
    image = _dict(entry.get("image"))
    for key in ("cdn_mangadex", "cdn_mangaupdate", "cdn_mangaupdates"):
        url = https_only(image.get(key))
        if url:
            return url
    cover = _dict(image.get("cover"))
    name = str(cover.get("name") or "")
    # Only a plain file name reaches the cover address, never a path from the response.
    if _ID.fullmatch(str(entry.get("id") or "")) and re.fullmatch(r"[\w.-]{1,120}", name):
        return f"{_COVER_HOST}/{entry['id']}/{name}"
    return ""


def _number(chapter: dict) -> float | None:
    raw = chapter.get("number", chapter.get("chapter_number"))
    try:
        return float(str(raw))
    except ValueError:
        return None


def _label(number: float) -> str:
    return str(int(number)) if number == int(number) else str(number)


@register
class MangaBallSource(PlainImageDownload, SourceAdapter):
    name = "mangaball"
    display_name = "MangaBall"
    homepage = BASE_URL
    content_types = [ContentType.MANGA.value]
    languages = ["en"]
    url_patterns = [r"mangaball\.(?:com|net)/title-detail/[0-9a-f]"]
    # The API took about 7 s a request in a 10-request probe; no crawl delay is published.
    host_min_interval = {HOST: 5.0}
    default_headers = {"Referer": REFERER, "Accept": "application/json"}
    images_only = True
    default_page_ext = ".webp"
    supports_adult_toggle = True
    # Covers sit on a picture server of their own; the API host keeps its 5 s floor above.
    cover_pace = (0.3, 0.9)
    phone_covers = True

    def _json(self, path: str, action: str) -> dict:
        resp = self.client.get(API + path, action=action, use_cache=False)
        try:
            data = json.loads(resp.content)
        except ValueError:
            raise LayoutChanged("a JSON reply") from None
        if not isinstance(data, dict) or data.get("status") != "success":
            raise LayoutChanged("a successful reply")
        return data

    @property
    def _adult_mode(self) -> str:
        # Server-side filter, so pages stay full and totals match; with no value the site
        # already mixes adult titles in.
        return "all" if self.allow_adult else "no_18"

    def _rows(self, path: str, action: str):
        data = self._json(f"{path}&adult_mode={self._adult_mode}", action)
        rows = data.get("data")
        if not isinstance(rows, list):
            raise LayoutChanged("the title list")
        out = []
        for entry in rows:
            if not isinstance(entry, dict) or (entry.get("is18plus") and not self.allow_adult):
                continue
            sid, name = str(entry.get("id") or ""), str(entry.get("name") or "").strip()
            if not _ID.fullmatch(sid) or not name:
                continue
            out.append(SearchResult(self.name, sid, name, f"{BASE_URL}/title-detail/{sid}",
                                    _cover(entry)))
        return out

    def search(self, query: str, page: int = 1):
        query = query.strip()
        if not query:
            return []
        return self._rows(f"/title/search-advanced?keyword={quote(query, safe='')}"
                          f"&page={int(page)}&limit={PAGE_SIZE}",
                          f"Searching MangaBall for {query!r}")

    def popular(self, page: int = 1):
        return self._rows(f"/title/search-advanced?sort=views_week&order=desc"
                          f"&page={int(page)}&limit={PAGE_SIZE}", "Loading MangaBall's popular list")

    def latest(self, page: int = 1):
        return self._rows(f"/title/recently-updated?page={int(page)}&limit={PAGE_SIZE}",
                          "Loading MangaBall's latest list")

    def get_series(self, series_id: str):
        series_id = _safe_id(series_id, "series id")
        data = self._json(f"/title/{series_id}", f"Loading series {series_id}").get("data")
        if not isinstance(data, dict) or not str(data.get("name") or "").strip():
            raise LayoutChanged("this series's details")
        authors = []
        for a in data.get("author") or []:
            name = a.get("name") if isinstance(a, dict) else a
            if isinstance(name, str) and name.strip():
                authors.append(name.strip())
        genres = [str(t["name"]) for t in data.get("tags") or []
                  if isinstance(t, dict) and t.get("name")]
        status = str(data.get("status") or "").lower()
        return SeriesInfo(
            self.name, series_id, str(data["name"]).strip(), f"{BASE_URL}/title-detail/{series_id}",
            _cover(data), authors=authors, description=str(data.get("description") or "").strip(),
            genres=genres, status=status if status in ("ongoing", "completed") else "unknown",
            content_type=ContentType.MANGA.value, language=CHAPTER_LANGUAGE)

    def get_chapters(self, series_id: str):
        series_id = _safe_id(series_id, "series id")
        try:
            rows = self._all_chapter_rows(series_id)
        except (FetchFailed, LayoutChanged):
            # A challenge or an "unavailable" mark must stop the job, so only a refused or
            # reshaped reply falls back to the slower paged list.
            rows = self._paged_chapter_rows(series_id)
        by_number = {}
        for chapter in rows:
            if not isinstance(chapter, dict) or chapter.get("lang") != CHAPTER_LANGUAGE:
                continue
            number, cid = _number(chapter), chapter.get("id")
            # The same chapter appears once per scan site; the first copy listed is kept.
            if number is None or not _ID.fullmatch(str(cid or "")) or number in by_number:
                continue
            by_number[number] = cid
        if not by_number:
            raise LayoutChanged("any English chapters in this series")
        return [ChapterInfo(self.name, series_id, by_number[n], f"Chapter {_label(n)}",
                            f"{BASE_URL}/chapter-detail/{by_number[n]}")
                for n in sorted(by_number)]

    def _all_chapter_rows(self, series_id: str) -> list:
        # One request returns every chapter, so the 5 s host floor is paid once per series.
        resp = self.client.post(
            API + "/chapter/chapter-listing-by-title-id",
            data=json.dumps({"title_id": series_id}).encode(),
            # A charset suffix on the content type makes the site answer 400.
            headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"},
            action="Loading the chapter list")
        try:
            data = json.loads(resp.content)
        except ValueError:
            raise LayoutChanged("a JSON reply") from None
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            raise LayoutChanged("the full chapter list")
        return rows

    def _paged_chapter_rows(self, series_id: str) -> list:
        out, page, total = [], 1, 1
        while page <= min(total, MAX_CHAPTER_PAGES):
            data = self._json(f"/title/chapter-listing?title_id={series_id}&limit={CHAPTER_PAGE_LIMIT}&page={page}",
                              f"Loading the chapter list (page {page})")
            rows = data.get("data")
            pagination = data.get("pagination")
            if not isinstance(rows, list) or not isinstance(pagination, dict):
                raise LayoutChanged("the chapter list")
            total = int(pagination.get("total_pages") or 1)
            if self.progress_cb:
                self.progress_cb(min(page / max(total, 1), 1.0), f"Loading the chapter list (page {page} of {total})...")
            out.extend(rows)
            page += 1
        return out

    def get_pages(self, chapter):
        chapter_id = _safe_id(chapter.chapter_id, "chapter id")
        data = self._json(f"/chapter-detail?chapter_id={chapter_id}",
                          f"Loading chapter {chapter.title}")
        pages = ((data.get("data") or {}).get("chapter") or {}).get("pages")
        urls = [u for u in (https_only(p) for p in pages or []) if u]
        if not urls:
            raise LayoutChanged("any page images in this chapter")
        return [PageRef(self.name, chapter_id, i, u, headers={"Referer": REFERER})
                for i, u in enumerate(urls)]

    def parse_url(self, url: str):
        if not self.matches_url(url):
            return None
        parts = [p for p in urlsplit(url).path.split("/") if p]
        # A chapter link carries no series id, so only series links are routed here.
        if len(parts) == 2 and parts[0] == "title-detail" \
                and _ID.fullmatch(parts[1].split("-", 1)[0]):
            return ("series", parts[1].split("-", 1)[0])
        return None

    def capabilities(self):
        caps = super().capabilities()
        caps.content_access_status = ContentAccess.IMAGES.value
        caps.technical = {
            "extraction_method": "the site's JSON API under /api/v1 (lists, search, series, "
                                 "chapter list and chapter page URLs); the pages are "
                                 "client-rendered, so there is no static HTML to read",
            "browser_required": False,
            "images": "webp pages from third-party CDNs; a request without the site's Referer "
                      "is refused (403)",
        }
        caps.terms = {
            "robots_txt": "mangaball.com/robots.txt (read 2026-12-01): `User-agent: *` has "
                          "`Allow: /` and `Disallow: /api/`, the same list again for named AI "
                          "crawlers; Sitemap: /sitemap.xml; no Crawl-delay.",
            "read": "/article/site-rule (read 2026-12-01): \"Automated scraping tools or spam "
                    "scripts are prohibited without explicit API approval.\" The privacy "
                    "policy only mentions preventing automated spam and DDoS.",
            "decision": "Shipped by owner decision 2026-12-01 although robots.txt disallows "
                        "/api/ and the site rule forbids automated tools.",
        }
        caps.automation_permission = AutomationPermission.EXPLICITLY_RESTRICTED.value
        return caps
