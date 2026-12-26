"""
sources/base.py -- the adapter interface.

An adapter is one class per site. It declares what it serves (content
types, languages, URL patterns) and implements whichever of these it can:

    search(query)                 -> [SearchResult]
    get_series(series_id)         -> SeriesInfo
    get_chapters(series_id)       -> [ChapterInfo]
    get_pages(chapter)            -> [PageRef]          (image sources)
    download_page(page)           -> (bytes, ext)       (image sources)
    get_chapter_text(chapter)     -> str                (text sources)
    login(url)                    -> LoginCheck         (the person
                                                         signs in in a real browser
                                                         window; no credentials
                                                         pass through the app)

No adapter has to implement everything: an unimplemented method raises
NotSupportedError, which callers catch and show as "this source doesn't
offer X" -- never a traceback. Image sources and text sources share the
one interface without either pretending to be the other.

All network access goes through `self.client` (sources.http.SourceClient),
so pacing, retries, challenge hand-off, health and caching apply to every
adapter automatically -- an adapter can't forget them. How each stage of a
fetch went is noted the same way, around the methods above.
"""

import contextlib
import functools
import os
import re
import threading
from urllib.parse import urlsplit

from . import health, pacing, store
from .http import NotModified, PacingPolicy, SourceClient
from .http_transport import header
from .models import (FailureReason, NotSupportedError, Requirement, SourceCapabilities,
                     SourceError)


def layout_changed_class(site_name: str, subject: str = "page layout"):
    """The `LayoutChanged` error an adapter raises when a page lacks what it
    expects. Each adapter binds its own class, so `except mod.LayoutChanged`
    never catches another site's. `subject` is what changed ("API response"
    for a JSON source); a name ending in an apostrophe (Example') is already
    possessive."""
    possessive = site_name if site_name.endswith("'") else f"{site_name}'s"

    class LayoutChanged(SourceError):
        """The page didn't have what this adapter expects -- most likely the
        site changed its markup. Reported plainly, never guessed around."""

        def __init__(self, what: str):
            super().__init__(f"{possessive} {subject} has changed -- couldn't find {what}. "
                             "The adapter needs updating.", FailureReason.LAYOUT_CHANGED)

    return LayoutChanged


# What adapter parsing raises when a page or API answer lacks the shape it
# expects: a missing key, a list where an object was, an HTML error page
# where JSON was. Adapters guard their selectors, but not every json path.
PARSE_ERRORS = (ValueError, KeyError, TypeError, AttributeError, IndexError)
_ADAPTERS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "adapters") + os.sep
_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep


def as_layout_change(exc) -> "SourceError | None":
    """A LAYOUT_CHANGED SourceError for a parse error raised by adapter code,
    so the person is told the site changed instead of seeing a Python error;
    None for anything else. The innermost app frame decides: json or bs4
    raising for an adapter counts, a bug in shared code an adapter called
    stays a bug."""
    if not isinstance(exc, PARSE_ERRORS) or isinstance(exc, SourceError):
        return None
    innermost = None
    tb = exc.__traceback__
    while tb is not None:
        path = os.path.abspath(tb.tb_frame.f_code.co_filename)
        if path.startswith(_APP_DIR) and os.sep + "site-packages" + os.sep not in path:
            innermost = path
        tb = tb.tb_next
    if innermost is None or not innermost.startswith(_ADAPTERS_DIR):
        return None
    return SourceError("The site's page or data has changed and could not be read. "
                       "The adapter needs updating.", FailureReason.LAYOUT_CHANGED)


@contextlib.contextmanager
def parse_errors_as_layout_change():
    """Re-raises an adapter's parse error as LAYOUT_CHANGED, so one chapter
    whose page no longer reads is reported as such and the run goes on."""
    try:
        yield
    except PARSE_ERRORS as e:
        changed = as_layout_change(e)
        if changed is None:
            raise
        raise changed from e


def https_only(url) -> str:
    """The url when it is https, else "": adapters never hand on an http picture address."""
    url = str(url or "")
    return url if urlsplit(url).scheme == "https" else ""


def blocks(opening, closing, html: str):
    """(opening match, the markup up to `closing`) for each block, in page order.

    A lazy `(.*?)</x>` regex searches to the end of the page again from every
    opening that never closes, so a large page with broken markup could take
    minutes; here the first opening with nothing to close it ends the search."""
    pos = 0
    while m := opening.search(html, pos):
        end = closing.search(html, m.end())
        if not end:
            return
        yield m, html[m.end():end.start()]
        pos = end.end()


def first_block(opening, closing, html: str) -> str:
    return next((body for _, body in blocks(opening, closing, html)), "")


_IMG_OPEN = re.compile(r"<img\b")
_TAG_END = re.compile(r">")


def img_attrs(html: str) -> list:
    """The attribute text of each <img> tag, for an adapter to search one attribute at a time."""
    return [attrs for _, attrs in blocks(_IMG_OPEN, _TAG_END, html)]


def last_match(pattern, text: str) -> str:
    """Group 1 of the last match. An image tag can carry a placeholder `data-src=` or `src=`
    ahead of the real one."""
    return next(reversed(pattern.findall(text)), "")


def soup(html: str):
    from bs4 import BeautifulSoup
    return BeautifulSoup(html or "", "html.parser")



def host_url_search(patterns, url, flags=0):
    """True if `url` is an http(s) URL whose *parsed host* is matched by one of
    the host+path regexes in `patterns`.

    The regex runs on ``hostname + path [+ ?query]`` and must start at the
    beginning of the host or right after a dot inside it (so ``www.``/``m.``
    subdomains match, ``evilbilibili.com`` / ``x.com/?b23.tv/`` /
    ``bilibili.com@evil.com`` / ``bilibili.com.evil.com`` do not)."""
    try:
        parts = urlsplit((url or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not host:
        return False
    cand = host + (parts.path or "/") + ("?" + parts.query if parts.query else "")
    for p in patterns:
        for m in re.finditer(p, cand, flags):
            if m.start() < len(host) and m.end() >= len(host) and \
                    (m.start() == 0 or cand[m.start() - 1] == "." or cand[m.start()] == "."):
                return True
    return False


class PlainImageDownload:
    """`download_page` for a site whose page URLs are plain image links.
    A mixin, not the `SourceAdapter` default: `supports()` reports a method as
    offered only when a subclass overrides it, and text and audio sources
    must keep refusing page downloads."""

    #: (min, max) seconds between downloads from the picture server; None keeps
    #: the person's page pace. Set it for a site whose chapter is hundreds of slices.
    image_pace = None
    #: (min, max) seconds between cover downloads for a site whose covers sit on a picture server of their own, so
    #: a grid of covers fills in seconds; None keeps the person's page pace. A declared host interval still applies.
    cover_pace = None
    #: True when the site turns the PC's cover requests away (a challenge page) but the phone's own browser request
    #: may pass: the phone app loads these covers itself. The PC route stays as the fallback.
    phone_covers = False
    #: Set by a job that wants to show progress while a long list loads: called with (fraction 0-1, text).
    progress_cb = None
    #: The extension for a page URL whose file name has none.
    default_page_ext = ".jpg"
    #: True for a site that can send an error or block page with a 200: a reply not sent
    #: as an image is refused instead of being saved as a page.
    images_only = False
    #: True for a site whose file names don't match their bytes (JPEG under .webp names): the
    #: importer re-encodes an extension it doesn't keep as is, so the bytes name the file.
    name_by_bytes = False
    client: SourceClient

    def download_page(self, page):
        resp = self.client.get(page.url, classify_body=False, headers=page.headers,
                               action=f"Downloading page {page.index + 1}",
                               image_pace=self.image_pace)
        if self.images_only:
            ctype = header(resp.headers, "content-type").split(";")[0].strip().lower()
            if ctype and not ctype.startswith("image/"):
                raise SourceError(f"Page {page.index + 1} didn't come back as an image.",
                                  FailureReason.HTTP_ERROR)
        name = urlsplit(page.url).path.rsplit("/", 1)[-1]
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else self.default_page_ext
        return resp.content, (self.name_by_bytes and _extension_from_bytes(resp.content)) or ext


_JPEG_MAGIC = bytes.fromhex("ffd8ff")
_PNG_MAGIC = bytes.fromhex("89504e470d0a1a0a")


def _extension_from_bytes(content: bytes) -> str:
    if content.startswith(_JPEG_MAGIC):
        return ".jpg"
    if content.startswith(_PNG_MAGIC):
        return ".png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    return ""


# Which stage of a fetch each adapter method is, for the source's per-stage health.
_STAGE_OF = {"search": health.SEARCH, "get_series": health.SERIES, "get_chapters": health.CHAPTERS,
             "get_pages": health.PAGES, "get_chapter_text": health.PAGES, "download_page": health.IMAGES}
_in_stage = threading.local()


def _noting(method, stage: str):
    """`method`, leaving how each call went in the source's health."""
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        # A search that opens the series it found, or pages found through the chapter list, is one
        # use of the stage that was asked for.
        if getattr(_in_stage, "on", False):
            return method(self, *args, **kwargs)
        _in_stage.on = True
        before = _traffic(self)
        try:
            result = method(self, *args, **kwargs)
        except NotModified:
            health.record_stage(self.name, stage)
            raise
        except Exception as e:
            health.record_stage_error(self.name, stage, as_layout_change(e) or e, self.allow_browser)
            raise
        finally:
            _in_stage.on = False
        _note_result(self, stage, result, before)
        return result
    return run


def _traffic(adapter) -> tuple:
    stats = getattr(getattr(adapter, "client", None), "stats", {})
    return stats.get("requests", 0), stats.get("cache_hits", 0)


def _note_result(adapter, stage: str, result, before: tuple) -> None:
    sent, cached = _traffic(adapter)
    if stage == health.PAGES and not result and not isinstance(result, str):
        health.record_stage(adapter.name, stage, FailureReason.LAYOUT_CHANGED.value)
    elif stage == health.IMAGES and result[0][:64].lstrip()[:1] in (b"<", b"{"):
        # An error page sent as a picture, with a 200.
        health.record_stage(adapter.name, stage, FailureReason.HTTP_ERROR.value)
    elif stage in (health.SEARCH, health.CHAPTERS, health.PAGES) and not result:
        # Nothing to list, a chapter of only pictures, or a page that no longer reads: only a caller that
        # knows the work can tell.
        pass
    elif stage == health.CHAPTERS and getattr(adapter, "chapter_notice", ""):
        pass   # a list with a part missing: the same caller judges it
    elif sent == before[0] and cached > before[1]:
        pass   # a copy the app kept says nothing about the site now
    else:
        health.record_stage(adapter.name, stage)


class SourceAdapter:
    #: Stable id, used as the key everywhere (health, capabilities, tracking).
    name = ""
    #: Human-facing name.
    display_name = ""
    #: The site's front page, for the Sources list link. Empty when the source has no site (the offline demo).
    homepage = ""
    #: [ContentType values]
    content_types = []
    #: ISO-639-1 codes
    languages = []
    #: Chinese script the site's search reads: "hans" (Simplified) or "hant" (Traditional).
    query_script = "hans"
    #: True when only a screenshot of a page works there (no direct image grab); Grab labels it.
    screenshot_only = False
    #: Regexes matched against a pasted URL, for the front door's routing.
    url_patterns = []
    #: Stricter-than-default minimum gap per host, in seconds -- e.g. a
    #: site's own robots.txt Crawl-delay.
    host_min_interval = {}
    #: A host that answers for the same site as another one (host -> that other host): the two
    #: share one clock and one declared gap.
    host_aliases = {}
    #: The careful / normal / fast levels the person can pick per source
    #: (sources/pacing.py). The default changes nothing; `fast` stays off
    #: until an adapter records evidence for it.
    pacing_profile = pacing.DEFAULT_PROFILE
    #: Headers every request to this source carries (Referer etc.).
    default_headers = {}
    #: A site that moves between domains: its known https origins, the
    #: first being the default. Non-empty opts in to the persisted domain
    #: list, failover and proposals of sources/domains.py (the adapter
    #: fetches through a SiteDomains and implements verify_site).
    base_urls = []
    #: Regexes for the part of a link after the host, for an adapter on a domain list: a link on any
    #: listed address with such a path is this source's, whatever host the fixed `url_patterns` name.
    path_patterns = []
    #: Adapter-specific auth. `auth_required` seeds the capability
    #: record's `authentication_required` (REQUIRED if True, else UNKNOWN
    #: until a real attempt observes it).
    auth_supported = False
    auth_required = False
    #: Where login() opens the signed-in browser when no page is given.
    login_url = ""
    #: True if the site gates some works behind its own "I'm an adult"
    #: switch (usually a cookie) and this adapter knows how to send it.
    #: The Sources tab then shows a per-source toggle for it.
    supports_adult_toggle = False
    #: True when get_chapters returns the site's own reading order, which
    #: imports and chapter lists then keep. False only for a source whose
    #: listing isn't reliably in reading order; chapter_order.reading_order
    #: sorts those by number.
    chapters_in_site_order = True
    #: True for a site that holds several copies of a chapter, where the one listed first (so
    #: the id get_chapters returns) can change: a new id under a title already known is then
    #: another copy, not a new chapter.
    chapter_ids_change = False
    #: True when a chapter's id is only its place in the site's list, so adding or removing one gives
    #: every later chapter another id. The chapter check then tells them apart by title. For novel sites:
    #: a comic's pages are filed in its title under the chapter's id (comic_chapters), which stays as it was.
    chapter_ids_are_places = False
    #: True only when the work was asked for at this PC (the caller sets it per
    #: job): an adapter that opens a browser inside get_series/get_chapters/
    #: get_pages must refuse otherwise (docs/remote-access-decision.md: "no
    #: browser"). Off by default, so a caller that forgets to say opens none.
    allow_browser = False
    #: True when the site only gives its content to a real browser render
    #: (no static-HTTP path to fall back on), so the Sources tab turns
    #: Search and Import off until the browser is available.
    needs_browser = False

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        for name, stage in _STAGE_OF.items():
            method = getattr(cls, name)
            # A mixin's method counts too; one a parent class already wrapped does not.
            if method is not getattr(SourceAdapter, name) and not hasattr(method, "__wrapped__"):
                setattr(cls, name, _noting(method, stage))

    def __init__(self, client: SourceClient | None = None, allow_adult: bool | None = None, **client_kwargs):
        if client is None:
            client_kwargs.setdefault("policy", pacing.for_source(PacingPolicy.from_settings(self.host_min_interval, self.host_aliases), self.name, self.pacing_profile))
            client_kwargs.setdefault("default_headers", dict(self.default_headers))
            client = SourceClient(self.name, **client_kwargs)
        self.client = client
        # Off unless the person switched it on for this source in the
        # Sources tab (or a caller passes it explicitly, e.g. tests).
        if allow_adult is None:
            allow_adult = self.supports_adult_toggle and store.adult_enabled(self.name)
        self.allow_adult = bool(allow_adult) and self.supports_adult_toggle

    def adult_hidden_message(self, what: str = "this work") -> str:
        """The ContentHidden text for a work the site keeps behind its
        adult switch -- names the exact setting that changes it."""
        name = self.display_name or self.name
        if self.supports_adult_toggle:
            return (f"{name} keeps {what} behind its adult-content switch. To include "
                    f"adult-flagged works, turn on \"🔞 Include adult-flagged works\" for "
                    f"{name} under Sources → Sources, health & diagnostics.")
        return f"{name} keeps {what} behind an adult-content switch this source can't send."

    # -- the interface -------------------------------------------------------
    def filter_schema(self) -> dict[str, list[str]]:
        """Optional: genre/tag filters for popular/latest. Keys are filter names, values are selectable options."""
        return {}

    def search(self, query: str, page: int = 1):
        raise NotSupportedError(f"{self.display_name or self.name} doesn't support search.")

    def popular(self, page: int = 1):
        """Optional: the site's most-read list, `page` counted from 1, as SearchResult rows."""
        raise NotSupportedError(f"{self.display_name or self.name} doesn't have a popular list.")

    def latest(self, page: int = 1):
        """Optional: the site's most recently updated list, `page` counted from 1, as SearchResult rows."""
        raise NotSupportedError(f"{self.display_name or self.name} doesn't have a latest list.")

    def get_series(self, series_id: str):
        raise NotSupportedError(f"{self.display_name or self.name} doesn't provide series details.")

    def get_chapters(self, series_id: str):
        raise NotSupportedError(f"{self.display_name or self.name} doesn't provide a chapter list.")

    def get_pages(self, chapter):
        raise NotSupportedError(f"{self.display_name or self.name} doesn't provide page images.")

    def download_page(self, page):
        raise NotSupportedError(f"{self.display_name or self.name} doesn't download page images.")

    def skipped_pages(self, chapter) -> list:
        """Why get_pages() left images of `chapter` out, one plain reason
        each, so the import job can report them instead of importing a
        shorter chapter silently."""
        return []

    def get_chapter_text(self, chapter):
        raise NotSupportedError(f"{self.display_name or self.name} doesn't provide chapter text.")

    def get_audio_url(self, chapter):
        """Optional: an audio source's equivalent of get_pages()/
        get_chapter_text() -- resolves one episode to
        its real, playable location. Returns models.AudioRef."""
        raise NotSupportedError(f"{self.display_name or self.name} doesn't provide episode audio.")

    def login(self, url: str = "", launcher=None):
        """Manual login: opens this source's persistent browser
        profile at `url` (or `login_url`) for the person to sign in
        themselves, waits until they close the window, then checks the
        page is actually visible in that session. The app never sees or
        takes a password, and never solves a CAPTCHA, passes MFA or
        touches a purchase check. Returns sources.auth_browser.LoginCheck;
        raises TermsProhibited for a source whose terms forbid automated
        access -- before any window opens."""
        url = url or self.login_url
        if not url:
            raise NotSupportedError(f"{self.display_name or self.name} has no login page set -- "
                                    "paste a page from it to sign in there.")
        from . import auth_browser
        return auth_browser.manual_login(url, source=self.name, default=self.capabilities(),
                                         launcher=launcher)

    def refresh_session(self):
        # Deliberately unsupported: a persistent browser profile's session
        # is kept fresh by the site itself during ordinary visits. The app
        # never refreshes, re-issues or forges a session on its own.
        raise NotSupportedError(f"{self.display_name or self.name} has no session to refresh.")

    # -- helpers ---------------------------------------------------------------
    @classmethod
    def verify_site(cls, text: str) -> bool:
        """True only if `text` (a page a listed domain redirected to another
        host) is unmistakably this site. Strict: an unrelated or look-alike
        site must fail, because a pass is what makes that host a proposal."""
        return False

    def supports(self, method: str) -> bool:
        """True if this adapter overrides `method` -- lets the UI hide a
        button instead of offering one that can only fail."""
        mine = getattr(type(self), method, None)
        base = getattr(SourceAdapter, method, None)
        return mine is not None and mine is not base

    def stages(self) -> list:
        """The stages of a fetch this source has, in the order a fetch takes them."""
        return [s for s in health.STAGES
                if any(self.supports(method) for method, stage in _STAGE_OF.items() if stage == s)]

    @classmethod
    def matches_url(cls, url: str) -> bool:
        if host_url_search(cls.url_patterns, url):
            return True
        return bool(cls.base_urls) and cls._on_listed_domain(url)

    @classmethod
    def _on_listed_domain(cls, url: str) -> bool:
        """A link on an address the site moved to, which the fixed patterns can't name: its host is
        on the source's own domain list and the path fits `path_patterns`."""
        from .domains import configured_origins, hostport
        host = hostport(url)
        try:
            listed = {hostport(o) for o in configured_origins(cls)}
        except store.SourcesDatabaseBusy:
            return False
        if not host or host not in listed:
            return False
        path = urlsplit(url).path or "/"
        return any(re.match(p, path) for p in cls.path_patterns)

    def parse_url(self, url: str):
        """Optional: map a pasted URL to ("series", series_id) or
        ("chapter", ChapterInfo). None if it isn't recognized."""
        return None

    def capabilities(self) -> SourceCapabilities:
        """The record an adapter ships with. `status` stays UNTESTED until a
        real import or a Test Now button moves it."""
        return SourceCapabilities(
            platform=self.display_name or self.name,
            content_types=list(self.content_types), languages=list(self.languages),
            authentication_required=(Requirement.REQUIRED.value if self.auth_required
                                     else Requirement.UNKNOWN.value),
            auth_supported=self.auth_supported)
