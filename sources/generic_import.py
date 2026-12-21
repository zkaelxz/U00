"""
sources/generic_import.py -- one-off "paste a URL" imports for sites with
no registered adapter.

Deliberately not an adapter: no search, no chapter list, no tracking.
It fetches the one URL it's given (through the same paced client and
access ladder as everything else), and either finds the content or says
plainly that it couldn't -- never a crash, never a silent empty import.

Comic pages: every <img> candidate (incl. lazy-load attributes and
srcset) in reading order, then a content-vs-chrome filter before
anything is kept:
  1. served by a known ad network, too short to be a page (icons, emoji,
     buttons, avatars) or shaped like a banner;
  2. inside an ad, sidebar or related-series box (by its id/class);
  3. off the dominant shape/width cluster (a banner or logo among pages);
  4. the same image already seen on a *different* chapter of this site
     (logos, nav art, recurring ad creatives);
  5. served from a third-party domain that's neither the page's own nor
     the domain the real pages are coming from (a common ad signal).
None of that is per-site knowledge.

Novel text: trafilatura when installed (a maintained main-content
extractor), else a plain largest-text-block heuristic.

The fetch ladder (sources/adaptive.py, sources/ai_extract.py) runs these same
deterministic passes first and only asks an LLM when they come back
empty or ambiguous; this module stays the deterministic tier and the
resource downloader.
"""

import hashlib
import io
import re
from dataclasses import dataclass, field
from statistics import median
from urllib.parse import urljoin, urlsplit, urlunsplit

from lib import url_guard

from . import auth_browser, ladder, pacing, registry, store
from .http import PacingPolicy, SourceClient
from .ladder import LadderResult
from .models import AccessTier, ContentAccess, SourceError

GENERIC_SOURCE = "generic"

MIN_PAGE_HEIGHT = 400
MIN_PAGE_WIDTH = 200
MAX_CANDIDATES = 300
MIN_NOVEL_CHARS = 200

# The widest a page can be: height/width below this is a banner, not a page
# (a two-page spread is about 0.7).
MIN_PAGE_RATIO = 1 / 3
# Callers match on the start of the reason to tell a shape rejection from the others.
SHAPE_MISMATCH = "shape doesn't match"

# Ad, tracker and pop-under networks. Their images can outnumber a page's
# own, which would make one of them the "dominant" domain the third-party
# rule keeps, so they are refused by name, before any download.
AD_HOSTS = frozenset({
    "doubleclick.net", "googlesyndication.com", "googleadservices.com", "adservice.google.com",
    "amazon-adsystem.com", "adnxs.com", "criteo.com", "criteo.net", "taboola.com",
    "outbrain.com", "pubmatic.com", "rubiconproject.com", "openx.net", "adsrvr.org",
    "exoclick.com", "exosrv.com", "juicyads.com", "trafficjunky.net", "trafficjunky.com",
    "popads.net", "popcash.net", "propellerads.com", "adsterra.com", "hilltopads.net",
    "clickadu.com", "adcash.com", "mgid.com", "revcontent.com", "realsrv.com",
    "magsrv.com", "tsyndicate.com", "a-ads.com", "bidgear.com", "adskeeper.com",
    "scorecardresearch.com", "quantserve.com", "facebook.net",
})

# Ids and classes of page parts that hold ads, links to other series or site
# chrome rather than the chapter.
_JUNK_CONTAINER = re.compile(r"sidebar|footer|\bnav\b|navbar|\bmenu\b|related|recommend|"
                             r"advert|\bads?\b|\bad[-_]|banner|sponsor|promo|comment|"
                             r"\bshare\b|social", re.I)

_LAZY_ATTRS = ("data-src", "data-original", "data-lazy-src", "data-lazy", "data-url",
               "data-echo", "src")


class NoContentFound(SourceError):
    pass


@dataclass
class ImageCandidate:
    url: str
    order: int
    content: bytes = b""
    ext: str = ""
    width: int = 0
    height: int = 0
    sha256: str = ""
    reject_reason: str = ""
    # Where the URL came from and what surrounds it -- read by
    # the AI-assisted classifier (sources/ai_extract.py), never used to
    # download anything. `attr` is "srcset"/"data-src"/"src"/.../"manifest".
    attr: str = ""
    hint: str = ""
    width_attr: int = 0
    height_attr: int = 0
    tag: object = field(default=None, repr=False, compare=False)


@dataclass
class ComicImportResult:
    page_url: str
    images: list = field(default_factory=list)        # kept ImageCandidates, reading order
    rejected: list = field(default_factory=list)      # ImageCandidates with reject_reason
    ladder: object = None


@dataclass
class NovelImportResult:
    page_url: str
    title: str
    text: str
    method: str                                       # "trafilatura" / "heuristic"
    ladder: LadderResult | None = None


# ---------------------------------------------------------------------------
# Comic: candidate discovery and filtering
# ---------------------------------------------------------------------------

def attr_str(tag, name: str) -> str:
    """A tag attribute as one string ("" when absent). bs4 hands back a list
    only for its multi-valued attributes (class, rel, ...); those are joined
    with spaces, as bs4 does when multi-valued parsing is off."""
    value = tag.get(name)
    if isinstance(value, str):
        return value
    return " ".join(value) if value else ""


def _best_from_srcset(srcset: str) -> str:
    best, best_w = "", -1.0
    for part in (srcset or "").split(","):
        bits = part.strip().split()
        if not bits:
            continue
        w = 0.0
        if len(bits) > 1:
            m = re.match(r"([\d.]+)[wx]", bits[1])
            w = float(m.group(1)) if m else 0.0
        if w >= best_w:
            best, best_w = bits[0], w
    return best


def image_candidates(html: str, page_url: str) -> list:
    """Every plausible page image URL in document (reading) order."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "html.parser")
    seen, out = set(), []
    for tag in soup.find_all(["img", "source"]):
        url, used = "", ""
        srcset = attr_str(tag, "srcset") or attr_str(tag, "data-srcset")
        if srcset:
            url, used = _best_from_srcset(srcset), "srcset"
        if not url:
            for attr in _LAZY_ATTRS:
                v = attr_str(tag, attr).strip()
                if v and not v.startswith("data:"):
                    url, used = v, attr
                    break
        if not url or url.startswith("data:") or url.lower().endswith(".svg"):
            continue
        absolute = urljoin(page_url, url)
        if absolute in seen:
            continue
        seen.add(absolute)
        out.append(ImageCandidate(url=absolute, order=len(out), attr=used, hint=_tag_hint(tag),
                                  width_attr=_int_attr(tag, "width"),
                                  height_attr=_int_attr(tag, "height"), tag=tag))
        if len(out) >= MAX_CANDIDATES:
            break
    return out


def _int_attr(tag, name: str) -> int:
    m = re.match(r"\s*(\d+)", str(tag.get(name) or ""))
    return int(m.group(1)) if m else 0


def _tag_hint(tag) -> str:
    """alt text plus the id/class chain of the tag and its nearest
    ancestors, and where it links -- the context a person would use to
    tell a page from a cover, an ad or a thumbnail."""
    bits = []
    if tag.get("alt"):
        bits.append(f"alt={tag.get('alt')!r}")
    node, chain = tag, []
    for _ in range(4):
        if node is None or node.name in (None, "[document]", "html", "body"):
            break
        ident = node.name + (f"#{node.get('id')}" if node.get("id") else "") + \
            "".join(f".{c}" for c in (node.get("class") or []))
        chain.append(ident)
        node = node.parent
    bits.append(" < ".join(chain))
    link = tag.find_parent("a")
    if link is not None and link.get("href"):
        bits.append(f"links to {link.get('href')}")
    return " | ".join(bits)[:240]


# Image URLs sitting as text inside inline scripts (a reader's page
# manifest, a JSON-LD block, a framework data blob) -- common on lazy
# readers whose <img> tags are only filled in by script.
#
# A URL is a "//" start, then at most MANIFEST_URL_MAX_PATH characters up to
# the first image extension, then an optional query, all inside one run of
# characters no URL can contain. A single regex for that retries the path
# from every "//" in a long run, which is quadratic on a script full of
# slashes; the scanner below finds each start's extension once instead.
MANIFEST_URL_MAX_PATH = 2048
_URL_RUN = re.compile(r"""[^\s"'<>()]+""")
_URL_START = re.compile(r"(?:https?:)?(?:\\?/){2}", re.I)
_URL_EXT = re.compile(r"""\.(?:jpe?g|png|webp|gif|avif)(?:\?[^\s"'<>()]*)?""", re.I)


def _manifest_urls(text: str):
    for run in _URL_RUN.finditer(text):
        run = run.group(0)
        pos = 0
        while True:
            start = _URL_START.search(run, pos)
            if not start:
                break
            ext = _URL_EXT.search(run, start.end() + 1)
            if not ext:
                break                   # a later start can only search further right
            if ext.start() - start.end() > MANIFEST_URL_MAX_PATH:
                # Starts before this point can't reach `ext`, the nearest extension.
                pos = max(start.start() + 1, ext.start() - MANIFEST_URL_MAX_PATH - 16)
                continue
            yield run[start.start():ext.end()]
            pos = ext.end()


def manifest_candidates(html: str, page_url: str, skip=()) -> list:
    """Image URLs found in <script> bodies, in document order, as
    candidates with attr="manifest" (order numbers left for the caller to
    assign). Nothing is decoded or executed -- only URLs already in the
    page as plain text."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "html.parser")
    seen, out = set(skip), []
    for script in soup.find_all("script"):
        body = script.string or script.get_text() or ""
        for raw in _manifest_urls(body):
            raw = raw.replace("\\/", "/")
            if raw.startswith("//"):
                raw = (urlsplit(page_url).scheme or "https") + ":" + raw
            absolute = urljoin(page_url, raw)
            if absolute in seen:
                continue
            seen.add(absolute)
            kind = f" type={script.get('type')}" if script.get("type") else ""
            out.append(ImageCandidate(url=absolute, order=len(out), attr="manifest",
                                      hint=f"listed inside <script{kind}>"))
            if len(out) >= MAX_CANDIDATES:
                return out
    return out


def measure(c: ImageCandidate):
    from PIL import Image
    try:
        with Image.open(io.BytesIO(c.content)) as im:
            c.width, c.height = im.size
            c.ext = "." + (im.format or "png").lower().replace("jpeg", "jpg")
    except Exception:
        c.reject_reason = "not a readable image"
    c.sha256 = hashlib.sha256(c.content).hexdigest()


def _domain(url: str) -> str:
    host = urlsplit(url).hostname or ""
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def is_ad_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in AD_HOSTS)


def _junk_containers(tag) -> list:
    """The tag's nearest ancestors (up to eight) that are an ad, sidebar or
    related-series box by tag name, id or class."""
    out, node = [], getattr(tag, "parent", None)
    for _ in range(8):
        if node is None or node.name in (None, "[document]", "html", "body"):
            break
        ident = " ".join([attr_str(node, "id"), attr_str(node, "class")])
        if node.name in ("aside", "nav", "footer") or (ident.strip() and _JUNK_CONTAINER.search(ident)):
            out.append(node)
        node = node.parent
    return out


def _drop_junk_containers(kept: list, rejected: list) -> list:
    # A box holding at least half the kept images is a layout wrapper (a
    # "has-sidebar" column around the chapter itself), not an ad box.
    boxes = {id(c): _junk_containers(c.tag) for c in kept if c.tag is not None}
    holds: dict[int, int] = {}
    for found in boxes.values():
        for node in found:
            holds[id(node)] = holds.get(id(node), 0) + 1
    junk = {id(c) for c in kept
            if any(holds[id(n)] * 2 < len(kept) for n in boxes.get(id(c), ()))}
    # Pages split over several small wrappers with a nav-like class would
    # all match; ads are never most of a chapter, so then nothing is dropped.
    if len(junk) * 2 >= len(kept):
        return kept
    still = []
    for c in kept:
        if id(c) in junk:
            c.reject_reason = "in an ad, sidebar or related-series box"
            rejected.append(c)
        else:
            still.append(c)
    return still


def _cluster(values, tolerance: float):
    """Indices of the largest group of values within ±tolerance of a
    shared centre (centre = each value in turn; small n, so O(n²) is fine)."""
    best = []
    for v in values:
        group = [i for i, x in enumerate(values) if v and abs(x - v) / v <= tolerance]
        if len(group) > len(best):
            best = group
    return set(best)


def filter_page_images(candidates, page_url: str, seen_elsewhere: set | frozenset = frozenset(),
                       judge_domains: bool = True) -> tuple:
    """Splits measured candidates into (kept, rejected). Pure: no network,
    no database -- `seen_elsewhere` is the set of hashes already seen on
    other chapters of this site. judge_domains=False skips the third-party
    rule, for candidates whose URLs are labels rather than where the image
    was served from."""
    kept, rejected = [], []
    within = set()
    for c in candidates:
        if c.reject_reason:
            rejected.append(c)
            continue
        if is_ad_host(c.url):
            c.reject_reason = "served by an ad network"
        elif c.height < MIN_PAGE_HEIGHT or c.width < MIN_PAGE_WIDTH:
            c.reject_reason = f"too small to be a page ({c.width}x{c.height})"
        elif c.height / c.width < MIN_PAGE_RATIO:
            c.reject_reason = f"shaped like a banner ({c.width}x{c.height})"
        elif c.sha256 in seen_elsewhere:
            c.reject_reason = "same image appears on other chapters (logo/ad/nav)"
        elif c.sha256 in within:
            c.reject_reason = "duplicate of an earlier image on this page"
        if c.reject_reason:
            rejected.append(c)
        else:
            within.add(c.sha256)
            kept.append(c)

    kept = _drop_junk_containers(kept, rejected)

    # Third-party domains: keep the page's own domain and whichever domain
    # most of the surviving page-sized images come from (a site's own CDN).
    if kept and judge_domains:
        page_dom = _domain(page_url)
        counts: dict[str, int] = {}
        for c in kept:
            counts[_domain(c.url)] = counts.get(_domain(c.url), 0) + 1
        dominant = max(counts, key=lambda d: counts[d])
        allowed = {page_dom, dominant}
        still = []
        for c in kept:
            if _domain(c.url) not in allowed:
                c.reject_reason = f"served from a third-party domain ({_domain(c.url)})"
                rejected.append(c)
            else:
                still.append(c)
        kept = still

    # Shape: real pages from one chapter share a width or an aspect ratio.
    if len(kept) >= 3:
        ratios = [c.height / c.width for c in kept]
        widths = [float(c.width) for c in kept]
        by_ratio = _cluster(ratios, 0.15)
        by_width = _cluster(widths, 0.10)
        ok = by_ratio | by_width
        if len(ok) >= max(2, len(kept) // 2):
            still = []
            for i, c in enumerate(kept):
                if i in ok:
                    still.append(c)
                else:
                    c.reject_reason = (f"{SHAPE_MISMATCH} the other pages "
                                       f"({c.width}x{c.height}, median ratio {median(ratios):.2f})")
                    rejected.append(c)
            kept = still

    kept.sort(key=lambda c: c.order)
    return kept, rejected


def http_client(client=None, url: str = "") -> SourceClient:
    """A URL a registered adapter recognizes is fetched (and recorded)
    under that adapter's source name, so its capability record -- and
    its terms -- apply here too; anything else is GENERIC_SOURCE. It
    declares the owning adapter's per-host minimum interval, so a pasted
    URL waits as long as the adapter's own client would."""
    if client is not None:
        return client
    cls = registry.adapter_class_for_url(url)
    policy = PacingPolicy.from_settings(cls.host_min_interval if cls else None)
    if cls:
        policy = pacing.for_source(policy, cls.name, cls.pacing_profile)
    return SourceClient(cls.name if cls else GENERIC_SOURCE, policy=policy)


def _default_capabilities(client: SourceClient):
    cls = registry.adapter_classes().get(client.source)
    return cls(client=client).capabilities() if cls else None


def fetch_page(url: str, client=None, rendered_fetch=None, user_html: str | None = None,
               authenticated_fetch=None, allow_signed_in: bool = False,
               allow_browser: bool = False, record: bool = True):
    """Runs the ladder for one URL: static HTTP, then a real browser if
    that failed (unless a challenge stopped everything). With `user_html`
    -- the page source the person saved after completing a verification
    themselves -- the USER_ASSISTED tier is used instead of any request.
    Once the person has signed in to this source through its browser
    window, the page is read through that saved, signed-in
    profile instead, so they see what their account sees. Raises
    TermsProhibited, before anything is sent, when the source's record (or
    the site's own terms entry) restricts automated access -- signed in or
    not; otherwise the run is folded into that record.

    `allow_signed_in=False` never uses the saved signed-in profile and
    `allow_browser=False` never starts a browser (static HTTP only): the
    API turns both off for a request that isn't from this PC. Both default
    to off, so a caller that forgets to say opens neither. `record=False`
    leaves the source's capability record alone (page source pasted from
    another device must not rewrite it)."""
    client = http_client(client, url)
    default = _default_capabilities(client)
    ladder.check_terms(client.source, default, url=url)
    if user_html is not None:
        tiers = {AccessTier.USER_ASSISTED_BROWSER: ladder.user_assisted_tier(user_html)}
    elif allow_signed_in and auth_browser.has_profile(url, client.source):
        tiers = {AccessTier.AUTHENTICATED_BROWSER: ladder.authenticated_tier(
            auth_browser.profile_dir(url, client.source), client, authenticated_fetch)}
    else:
        tiers = {AccessTier.STATIC_HTTP: ladder.static_tier(client)}
        if allow_browser:
            tiers[AccessTier.RENDERED_BROWSER] = ladder.rendered_tier(client, rendered_fetch)
    result = ladder.run_ladder(url, tiers, source=client.source)
    if result.ok:
        from .ai_extract_media import content_access_for, resource_types
        result.resource_types = resource_types(result.html, url)
        if result.content_access == ContentAccess.UNKNOWN.value:
            result.content_access = content_access_for(result.resource_types)
    if record:
        ladder.record_ladder_result(client.source, result, default)
    return result


@dataclass
class DownloadBudget:
    """Caps for download_candidates, shared across every call for
    one page: how many downloads may be attempted (a failed or timed-out
    one counts too) and how many bytes may be kept in total (the per-image
    byte cap is the client's own). With `allowed_formats`, a response that
    says it is neither an image nor a generic binary is refused, and so is
    one whose header (read without decoding) shows a type outside them;
    with `max_image_pixels`, one over that many pixels. default_budget()
    sets only the two caps; the API's pasted-URL comic import adds the
    format and pixel gates of page_import_limits.py on top."""
    max_images: int
    max_total_bytes: int
    max_image_pixels: int = 0            # 0 = no pixel check
    allowed_formats: tuple = ()          # Pillow format names; () = any
    images: int = 0
    total_bytes: int = 0


_BINARY_TYPES = ("", "application/octet-stream", "binary/octet-stream")


def _refused_by_budget(c: ImageCandidate, resp, budget: DownloadBudget) -> str:
    ctype = next((str(v) for k, v in (resp.headers or {}).items()
                  if k.lower() == "content-type"), "").split(";")[0].strip().lower()
    if budget.allowed_formats and not ctype.startswith("image/") and ctype not in _BINARY_TYPES:
        return "couldn't download (the server didn't send an image)"
    if budget.total_bytes + len(resp.content) > budget.max_total_bytes:
        return "not downloaded (the page's images are over the total size limit)"
    if budget.allowed_formats or budget.max_image_pixels:
        from PIL import Image
        try:
            with Image.open(io.BytesIO(resp.content)) as im:   # header only
                fmt, (w, h) = (im.format or "").upper(), im.size
        except Exception:
            return "not a readable image of an accepted image type"
        if budget.allowed_formats and fmt not in budget.allowed_formats:
            return f"{fmt or 'this'} is not an accepted image type"
        if budget.max_image_pixels and w * h > budget.max_image_pixels:
            return (f"over the {budget.max_image_pixels // 1_000_000} megapixel limit "
                    f"({w}x{h})")
    return ""


def default_budget() -> DownloadBudget:
    """The page-upload count and total-size caps, for a caller that brings
    no budget of its own: without them, a page could keep up to
    MAX_CANDIDATES images of the client's per-image cap each in memory.
    No format or content-type gate: adapter chapters have always kept GIF
    pages and pages a CDN mislabels (text/plain), and refusing them would
    import a chapter with pages missing."""
    from comic import page_import_limits as limits
    return DownloadBudget(limits.MAX_FILES_PER_IMPORT, limits.MAX_IMPORT_BYTES)


def image_referer(image_url: str, page_url: str) -> str:
    """The Referer for an image on `page_url`: the page URL (without
    credentials or fragment, which a browser never sends) for the page's
    own origin, only its origin for any other host, so a chapter URL's
    path and query (which can carry tokens) never reach a third-party
    image server. Image CDNs that check the Referer check the site, not the
    page."""
    image, page = urlsplit(image_url), urlsplit(page_url)
    try:
        same = (image.scheme, image.hostname, image.port) == (page.scheme, page.hostname, page.port)
    except ValueError:                              # a malformed port
        same = False
    origin = url_guard.referer_origin(page_url)
    if not same or not origin:
        return origin
    return urlunsplit((page.scheme, page.netloc.rsplit("@", 1)[-1], page.path, page.query, ""))


def download_candidates(candidates, page_url: str, client,
                        budget: DownloadBudget | None = None) -> None:
    """The resource downloader: fetches and measures each candidate not
    fetched yet, through the paced client and within `budget` (by default
    `default_budget()`)."""
    if budget is None:
        budget = default_budget()
    for c in candidates:
        if c.content or c.reject_reason:
            continue
        if budget.images >= budget.max_images:
            c.reject_reason = "not downloaded (too many images on the page)"
            continue
        if is_ad_host(c.url):
            c.reject_reason = "served by an ad network"
            continue
        budget.images += 1                      # every attempt counts, even a failed one
        referer = image_referer(c.url, page_url)
        try:
            resp = client.get(c.url, classify_body=False,
                              headers={"Referer": referer} if referer else {},
                              action=f"Checking image {c.order + 1}/{len(candidates)}")
        except SourceError as e:
            c.reject_reason = f"couldn't download ({e.reason.value})"
            continue
        refused = _refused_by_budget(c, resp, budget)
        if refused:
            c.reject_reason = refused
            continue
        budget.total_bytes += len(resp.content)
        c.content = resp.content
        measure(c)


def filter_candidates(candidates, page_url: str, remember: bool = True,
                      learn: bool = True) -> tuple:
    """filter_page_images plus this site's cross-chapter image memory:
    read when `remember`, and also written when `learn` (the API reads it
    for every import but writes it only for one started at this PC)."""
    domain = _domain(page_url)
    hashes = [c.sha256 for c in candidates if c.sha256]
    seen = store.hashes_seen_elsewhere(domain, page_url, hashes) if remember else set()
    kept, rejected = filter_page_images(candidates, page_url, seen)
    if remember and learn:
        store.remember_images(domain, page_url, hashes)
    return kept, rejected


def import_comic_page(url: str, client=None, rendered_fetch=None, user_html: str | None = None,
                      remember: bool = True, allow_signed_in: bool = False,
                      allow_browser: bool = False) -> ComicImportResult:
    """Fetches a chapter URL and returns its page images, filtered.
    `allow_signed_in`/`allow_browser`: see fetch_page. Raises
    NoContentFound (with the ladder's per-tier lines in the message) when
    nothing usable is there; ChallengeDetected-shaped hand-offs come back
    via `result.ladder.handoff` with no images."""
    client = http_client(client, url)
    lr = fetch_page(url, client, rendered_fetch, user_html, allow_signed_in=allow_signed_in,
                    allow_browser=allow_browser)
    out = ComicImportResult(page_url=url, ladder=lr)
    if lr.handoff:
        return out
    if not lr.ok:
        raise NoContentFound("Couldn't load this page:\n" + "\n".join(lr.summary_lines()))

    candidates = image_candidates(lr.html, url)
    if not candidates:
        raise NoContentFound("Couldn't find page images here -- the page has no image tags "
                             "this importer recognizes. Upload the pages manually instead.")
    download_candidates(candidates, url, client)
    kept, rejected = filter_candidates(candidates, url, remember)
    out.images, out.rejected = kept, rejected
    if not kept:
        raise NoContentFound("Couldn't find page images here -- every image on the page was "
                             "filtered out as site furniture (icons, banners, logos). "
                             f"{len(rejected)} image(s) checked.")
    return out


# ---------------------------------------------------------------------------
# Novel text
# ---------------------------------------------------------------------------

_DROP_TAGS = ["script", "style", "noscript", "nav", "header", "footer", "aside", "form",
              "iframe", "button", "select"]
_DROP_HINT = re.compile(r"comment|sidebar|footer|header|nav|menu|breadcrumb|share|related|"
                        r"advert|\bads?\b|recommend|login|copyright", re.I)
# Ids and classes that hold the chapter although a hint is inside them: Chinese novel
# sites put it in class="txtnav". Matched whole, so "bottomnav" or "mainNav" still go.
_CONTENT_IDENTS = frozenset({"txtnav"})


# A container is a candidate only within this depth; its text still counts
# towards the containers above it.
MAX_TEXT_DEPTH = 200


def _text_sizes(soup) -> dict:
    """id(tag) -> (text, p_text, a_text, depth) for every tag, in one pass:
    `text` is len(tag.get_text(" ", strip=True)), `p_text`/`a_text` the sum
    of that over the <p>/<a> tags beneath it. Asking each container
    separately re-walks every subtree, which is quadratic on deeply nested
    markup."""
    from bs4.element import CData, NavigableString, Tag
    nodes = list(soup.descendants)
    depth = {id(soup): 0}
    for node in nodes:
        if isinstance(node, Tag):
            depth[id(node)] = depth[id(node.parent)] + 1
    chars, strings, p_text, a_text, out = {}, {}, {}, {}, {}
    for node in reversed(nodes):                    # every subtree before its root
        pid = id(node.parent)
        if isinstance(node, Tag):
            nid = id(node)
            n = strings.get(nid, 0)
            text = chars.get(nid, 0) + max(n - 1, 0)    # stripped strings joined by " "
            below_p, below_a = p_text.get(nid, 0), a_text.get(nid, 0)
            out[nid] = (text, below_p, below_a, depth[nid])
            chars[pid] = chars.get(pid, 0) + chars.get(nid, 0)
            strings[pid] = strings.get(pid, 0) + n
            p_text[pid] = p_text.get(pid, 0) + below_p + (text if node.name == "p" else 0)
            a_text[pid] = a_text.get(pid, 0) + below_a + (text if node.name == "a" else 0)
        elif type(node) in (NavigableString, CData):  # what get_text() reads
            stripped = len(node.strip())
            if stripped:
                chars[pid] = chars.get(pid, 0) + stripped
                strings[pid] = strings.get(pid, 0) + 1
    return out


def _direct_text_len(el) -> int:
    return sum(len(s.strip()) for s in el.find_all(string=True, recursive=False))


def _best_by_descendant_text(containers, sizes):
    """The container holding the most prose *anywhere* beneath it, not
    just in its direct children.

    Link text is discounted, so a dense block of chapter links can't
    out-score the chapter itself, and ties go to the shallower element so
    a whole chapter beats one of its own paragraphs. Returns
    `(element, plain_text_size)` -- the size is undiscounted, so the
    caller compares like with like against the direct-child pass.
    """
    best, best_score, best_size, best_depth = None, 0, 0, None
    for el in containers:
        _text, paras, links, depth = sizes[id(el)]
        size = paras + _direct_text_len(el)
        score = size - links
        if score <= 0:
            continue
        shallower_tie = score == best_score and best_depth is not None and depth < best_depth
        if score > best_score or shallower_tie:
            best, best_score, best_size, best_depth = el, score, size, depth
    return best, best_size


def extract_main_text_heuristic(html: str) -> str:
    """Largest contiguous text block: strip page chrome, then score each
    container by the text it holds directly in paragraphs/line breaks."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "html.parser")
    for t in soup(_DROP_TAGS):
        t.decompose()
    doomed = []
    for t in soup.find_all(True):
        names = [attr_str(t, "id")] + list(t.get("class") or [])
        ident = " ".join(names)
        if any(n.lower() in _CONTENT_IDENTS for n in names):
            continue
        if ident.strip() and _DROP_HINT.search(ident) and t.name not in ("body", "html"):
            doomed.append(t)
    for t in doomed:
        if not t.decomposed:
            t.decompose()
    sizes = _text_sizes(soup)
    containers = [el for el in soup.find_all(["article", "div", "section", "main", "td"])
                  if sizes[id(el)][3] <= MAX_TEXT_DEPTH]
    best, best_len = None, 0
    for el in containers:
        paras = sum(sizes[id(p)][0] for p in el.find_all("p", recursive=False))
        size = paras + _direct_text_len(el)
        if size > best_len:
            best, best_len = el, size
    # The scan above counts only a container's *direct* children, which
    # misses a very ordinary shape: one wrapper element per paragraph
    # (`<div class=content><div><p>..</p></div><div><p>..</p></div>`).
    # There the outer container scores zero and each inner one scores a
    # single paragraph, so the winner is one paragraph and the rest of the
    # chapter is dropped -- silently, since what comes back still looks
    # like text.
    #
    # Note this can't be gated on "the direct pass came up short": one
    # long paragraph already clears MIN_NOVEL_CHARS, so such a gate never
    # fires on exactly the pages that need it. Instead the deeper scan
    # always runs and only wins when it finds *substantially* more prose,
    # so a marginal difference can't flip a page that already extracted
    # correctly.
    alt, alt_len = _best_by_descendant_text(containers, sizes)
    if alt is not None and alt_len > best_len * 1.5:
        best = alt
    if best is None:
        return ""
    lines = []
    for chunk in best.get_text("\n").splitlines():
        chunk = chunk.strip()
        if chunk:
            lines.append(chunk)
    return "\n".join(lines)


def extract_main_text(html: str, url: str = "") -> tuple:
    """(text, method). Uses trafilatura when it's installed."""
    try:
        import trafilatura
    except ImportError:
        trafilatura = None
    if trafilatura is not None:
        try:
            text = trafilatura.extract(html, url=url or None, include_comments=False,
                                       include_tables=False, favor_recall=True) or ""
        except Exception:
            text = ""
        if len(text.strip()) >= MIN_NOVEL_CHARS:
            return text.strip(), "trafilatura"
    return extract_main_text_heuristic(html).strip(), "heuristic"

# The novel import itself (fetch + this extractor + an AI fallback when
# the result is ambiguous) is sources/adaptive.import_novel.
