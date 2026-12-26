"""
sources/adapters/newxtoon.py -- NewXToon (newxtoon5.com, Korean webtoons).

A server-rendered Laravel site, so plain GETs are enough and no JavaScript
runs. The layout below was reported from a browser on the owner's PC
(2026-11-01); this adapter was written against that description and
invented fixtures, not against a live fetch.

  search      GET /search?q=<query>                 links to /comics/<id>
  series      GET /comics/<id>                      og:title / h1, og:image,
                                                    chapter links
  chapters    <a href="/comics/<id>/chapters/<chapter id>"> on the series page
              (the first 20 only); the rest come from the JSON endpoint
              GET /comics/<id>/chapters?page=N, 20 a page, until has_more is false
  pages       GET /comics/<id>/chapters/<chapter id>
                                                    <img class="reader-page">,
                                                    hosted on a rotating file host
                                                    (the first <img> on the page is
                                                    an ad and has another class)

Ad links (`/ads/`, the file host's `/ads/` images, the statistics script)
are never fetched or followed. Series and chapter ids are numeric ids the
site hands us; anything else is refused before it reaches a URL.
"""

import json
import re
from urllib.parse import quote, urljoin, urlsplit

from ..base import PlainImageDownload, SourceAdapter, layout_changed_class, soup as _soup, https_only
from ..domains import SiteDomains
from ..models import (AutomationPermission, ChapterInfo, ContentAccess, ContentType, PageRef,
                      SearchResult, SeriesInfo)
from ..registry import register

BASE_URL = "https://newxtoon5.com"
MAX_LIST_PAGES = 30

_ID = re.compile(r"[0-9]{1,12}")
_SERIES_PATH = re.compile(r"^/comics/([0-9]{1,12})/?$")
_CHAPTER_PATH = re.compile(r"^/comics/([0-9]{1,12})/chapters/([0-9]{1,12})/?$")

LayoutChanged = layout_changed_class("NewXToon")

_SITE_SUFFIX = re.compile(r"\s*[—–-]\s*뉴엑스툰\s*$")


def _is_ad(url: str) -> bool:
    return "/ads/" in urlsplit(url).path


def _clean(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()



@register
class NewXToonSource(PlainImageDownload, SourceAdapter):
    name = "newxtoon"
    display_name = "NewXToon"
    homepage = "https://newxtoon5.com"
    content_types = [ContentType.MANHWA.value]
    languages = ["ko"]
    url_patterns = [r"(?:newxtoon\d*\.com|xn--vg1b002axlc8ts\.com)/comics/\d+"]
    base_urls = [BASE_URL, "https://xn--vg1b002axlc8ts.com"]
    # Fast stays off: no terms page to vet, and Fast is limited to vetted sites.
    host_min_interval = {"newxtoon5.com": 2.5, "xn--vg1b002axlc8ts.com": 2.5}
    images_only = True
    chapter_notice = ""

    def __init__(self, client=None, base_url: str | None = None, **client_kwargs):
        super().__init__(client, **client_kwargs)
        self.site = SiteDomains(self, base_url)

    @property
    def base_url(self) -> str:
        return self.site.base

    @classmethod
    def verify_site(cls, text: str) -> bool:
        """A page of this site: it links to /comics/<id> series at least three times."""
        ids = set(re.findall(r'href="(?:https?://[^"/]+)?/comics/(\d{1,12})/?"', text or ""))
        return len(ids) >= 3

    def _page(self, path: str, action: str) -> str:
        return self.site.get(path, action=action, use_cache=False).text

    @staticmethod
    def _card_title(a, img) -> str:
        """The card's link text also holds the latest-episode line and counts, so read the title element."""
        h3 = a.find("h3")
        label = _clean(a.get("aria-label")).split(",")[0]
        return _clean((h3.get("title") or h3.get_text(" ") if h3 else "")
                      or label or a.get("title") or a.get_text(" ") or (img.get("alt") if img else ""))

    def search(self, query: str, page: int = 1):
        if page > 1 or not query.strip():
            return []
        html = self._page(f"/search?q={quote(query.strip())}", f"Searching NewXToon for {query!r}")
        return self._cards(html)

    def popular(self, page: int = 1):
        return self._listing("/comics?sort=popular&page=", page, "popular")

    def latest(self, page: int = 1):
        return self._listing("/comics?page=", page, "latest")

    def _listing(self, path: str, page: int, label: str):
        return self._cards(self._page(f"{path}{int(page)}", f"Loading NewXToon's {label} list"))

    def _cards(self, html: str):
        # Sponsored cards link to /ads/..., which the series-path match drops.
        out, seen = [], set()
        for a in _soup(html).find_all("a", href=True):
            m = _SERIES_PATH.match(urlsplit(str(a["href"])).path)
            if not m or m.group(1) in seen:
                continue
            img = a.find("img")
            title = self._card_title(a, img)
            if not title:
                continue
            seen.add(m.group(1))
            cover = urljoin(self.base_url + "/", str(img["src"])) if img and img.get("src") else ""
            out.append(SearchResult(self.name, m.group(1), title,
                                    f"{self.base_url}/comics/{m.group(1)}",
                                    "" if _is_ad(cover) else https_only(cover)))
        return out

    def _series_id(self, value) -> str:
        sid = str(value or "")
        if not _ID.fullmatch(sid):
            raise LayoutChanged("a usable series id")
        return sid

    def _series_soup(self, series_id: str):
        return _soup(self._page(f"/comics/{series_id}", f"Loading series {series_id}"))

    def get_series(self, series_id: str):
        sid = self._series_id(series_id)
        soup = self._series_soup(sid)
        og = soup.find("meta", attrs={"property": "og:title"})
        h1 = soup.find("h1")
        title = _SITE_SUFFIX.sub("", _clean((og.get("content") if og else "") or (h1.get_text() if h1 else "")))
        if not title:
            raise LayoutChanged("this series's title")
        cover = soup.find("meta", attrs={"property": "og:image"})
        desc = soup.find("meta", attrs={"property": "og:description"}) \
            or soup.find("meta", attrs={"name": "description"})
        cover_url = https_only(cover.get("content")) if cover else ""
        return SeriesInfo(self.name, sid, title, f"{self.base_url}/comics/{sid}",
                          "" if _is_ad(cover_url) else cover_url,
                          description=_clean(desc.get("content")) if desc else "",
                          content_type=ContentType.MANHWA.value, language="ko")

    def _more_chapters(self, sid: str, page: int):
        """One page of the JSON chapter list as ([(id, title)], has_more).
        The series page ignores `?page=N`, so this endpoint is the only way past the first 20."""
        text = self._page(f"/comics/{sid}/chapters?page={page}", f"Loading chapter list page {page} of series {sid}")
        try:
            data = json.loads(text)
            rows = [(str(c["id"]), _clean(c.get("title"))) for c in data["chapters"]]
            return rows, bool(data.get("has_more"))
        except (ValueError, KeyError, TypeError):
            raise LayoutChanged("the chapter list") from None

    def get_chapters(self, series_id: str):
        sid = self._series_id(series_id)
        # Read by the caller after the call: the list alone can't say that it is short.
        self.chapter_notice = ""
        soup = self._series_soup(sid)
        titles: dict[str, str] = {}

        def add(cid: str, title: str):
            if _ID.fullmatch(cid) and (title or cid not in titles):
                titles[cid] = title

        # Rows in a chapter list carry date, count and badge in their text; the hero
        # "first episode" link is not a list row. Both are untitled here, and the JSON
        # list below (clean titles) fills them in.
        has_lists = bool(soup.select_one("[data-chapter-list]"))
        for a in soup.find_all("a", href=True):
            m = _CHAPTER_PATH.match(urlsplit(str(a["href"])).path)
            if not (m and m.group(1) == sid):
                continue
            if not has_lists:
                title = _clean(a.get_text())
            else:
                name = a.select_one("span.truncate") if a.find_parent(attrs={"data-chapter-list": True}) else None
                title = _clean(name.get_text()) if name else ""
            add(m.group(2), title)
        # Only a series with more than one page of chapters names the endpoint.
        if soup.select_one("[data-chapters-url]"):
            for page in range(2, MAX_LIST_PAGES + 1):
                more, has_more = self._more_chapters(sid, page)
                for cid, title in more:
                    add(cid, title)
                if not has_more:
                    break
            else:
                # A very long series: one request a page at this site's pace takes minutes, and
                # throwing away what was read would waste all of it.
                self.chapter_notice = (f"Only the first {MAX_LIST_PAGES} pages of this chapter list were read, "
                                       "so some chapters are missing.")
        rows = sorted((int(cid), cid, title or f"Chapter {cid}") for cid, title in titles.items())
        if not rows:
            raise LayoutChanged("any chapters in this series")
        # Chapter ids grow with upload order, which is reading order on this site.
        return [ChapterInfo(self.name, sid, cid, title,
                            f"{self.base_url}/comics/{sid}/chapters/{cid}") for _, cid, title in rows]

    def get_pages(self, chapter):
        sid = self._series_id(chapter.series_id)
        cid = str(chapter.chapter_id or "")
        if not _ID.fullmatch(cid):
            raise LayoutChanged("a usable chapter id")
        html = self._page(f"/comics/{sid}/chapters/{cid}", f"Loading chapter {chapter.title}")
        urls = []
        for img in _soup(html).find_all("img", class_="reader-page"):
            url = https_only(img.get("data-src") or img.get("src"))
            if url and not _is_ad(url) and url not in urls:
                urls.append(url)
        if not urls:
            raise LayoutChanged("any page images in this chapter")
        # The image host answers 403 without a Referer from the site itself (ordinary hotlink handling).
        referer = self.base_url + "/"
        return [PageRef(self.name, cid, i, u, headers={"Referer": referer}) for i, u in enumerate(urls)]

    def parse_url(self, url: str):
        if not self.matches_url(url):
            return None
        path = urlsplit(url).path
        m = _CHAPTER_PATH.match(path)
        if m:
            return ("chapter", ChapterInfo(self.name, m.group(1), m.group(2), m.group(2),
                                           f"{self.base_url}/comics/{m.group(1)}/chapters/{m.group(2)}"))
        m = _SERIES_PATH.match(path)
        return ("series", m.group(1)) if m else None

    def capabilities(self):
        caps = super().capabilities()
        caps.content_access_status = ContentAccess.IMAGES.value
        caps.technical = {
            "extraction_method": "static HTML (server-rendered Laravel); page images are "
                                 "img.reader-page tags; no JavaScript runs",
            "browser_required": False,
            "images": "served by a rotating file host; answers 403 unless the request carries a Referer of the site (plain hotlink check, images are not scrambled). Ad images and ad "
                      "links (/ads/) are never fetched",
        }
        caps.terms = {
            "robots_txt": "Not read: the site answered 403 to this project's cloud container, so "
                          "it was checked only from the owner's PC (2026-11-01).",
            "read": "No terms page was reviewed.",
        }
        caps.automation_permission = AutomationPermission.UNKNOWN.value
        return caps
