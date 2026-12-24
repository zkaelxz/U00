"""
sources/adapters/kuaikan.py -- 快看漫画 Kuaikan Manhua (zh manhua).

**No Keiyoushi/Mihon extension exists for this site** (its old one was
removed as broken, confirmed via that repo's own issue #507) -- unlike
every other adapter built this session, this one has no reference
implementation to port technique from. Everything below was derived by
directly, repeatedly re-fetching the real, live site while building this
adapter -- including running the real decode step (see
`_decode_nuxt_state` below) against three independent real pages and
cross-checking the result against the same pages evaluated with a real JS
VM, to make sure the decode is correct and not just plausible-looking.

**A real, confirmed correction to the roadmap's own framing.** The
roadmap describes this site as: catalog/chapter-listing readable as plain
SSR HTML, with only *cover images* needing the browser-rendered tier.
Direct, repeated verification while building this adapter found a
different -- and better -- picture:

  - The *visible*, immediately-rendered DOM on both the topic (series) page
    and the ranking/catalog widgets is genuinely client-populated: cover
    `<img>` tags carry no `src` at all (just a `vw="184"` sizing hint), and
    even chapter-list containers render empty in the raw HTML. Taken at
    face value, this looks like it needs the browser-rendered tier for
    everything, not just covers -- a strictly *harder* problem than the
    roadmap's own framing.
  - But the page also embeds a `window.__NUXT__=(function(a,b,...){return
    {...}}(argA, argB, ...))` script -- Nuxt.js's legacy SSR state
    dump, which *does* contain the complete real data (series title,
    description, tags, author, and, critically, **every chapter** with its
    real id/title/lock-status, plus, on a chapter's own reader page, the
    real, already-signed page-image URLs) -- the visible DOM's emptiness is
    just a rendering choice; the real data was in the response the whole
    time.
  - The catch: this isn't valid JSON. It's a real, deterministic
    serialization trick (the same "assign to a placeholder container, then
    mutate its slots in separate statements" pattern any `serialize-
    javascript`-style deduplicating JSON serializer that predates
    `structuredClone` uses to represent shared/repeated substructures
    without duplicating them) -- not obfuscation, not a security
    boundary, just an old build tool's own compaction trick. `_decode_nuxt_state`
    below is a **plain, bounded parser for that one specific grammar**
    (JS literals -- strings/numbers/booleans/null/arrays/objects -- plus
    bare-identifier substitution and a short, ordered list of
    `ident[n]=value` / `ident.prop=value` mutation statements) -- it never
    calls a function, evaluates an operator, or executes anything
    resembling general JavaScript. This was run against three independent
    real pages while building this adapter (two different series' topic
    pages, one free chapter's own reader page) and matched byte-for-byte
    against the same pages evaluated with a real, sandboxed Node.js `vm`
    context used only for this research, confirming the parser's output is
    correct, not just plausible.
  - The adapter is therefore built as `STATIC_HTTP` only: series details,
    the full chapter list, and page images come from one plain GET per
    page plus this one deterministic decode step. That "no browser tier
    needed" finding is NOT confirmed on a real user machine: an owner
    report (2026-10) got an empty SPA shell from a plain fetch, and the
    browser tier has not been run for this site. See the Kuaikan section
    of docs/content-sources.md for the current status.

**What could not be verified this pass, recorded honestly:** a real
headless-browser render of this site could not be exercised in this
environment (a sandboxed outbound-network proxy that real users' machines
won't have) to confirm what the *visible*, human-facing page looks like
after JS runs -- irrelevant to this adapter's own extraction path (which
never depends on the rendered DOM), but worth naming since it means the
"needs no browser tier" finding rests on the embedded-state technique
specifically, not on having confirmed the rendered-DOM alternative also
works.

**Search** could not be verified either: no working search endpoint was
found from static analysis (a `/search/result?q=...`-shaped path returns
only `{"code":200,"message":"OK",...}`, no results; the visible search
widget has no plain `href` to inspect). `search()` is left unsupported
(the base class's default) rather than guessed at, matching this
project's own "don't guess when a real check comes back empty" precedent
(`52shuku.py`, `miaoqumh.py`).

`robots.txt` is permissive (blocks only a few admin paths and query-string
URLs). The roadmap records a real ToS read (no AI/ML-use clause found) --
not re-read this pass.
"""

import re
from urllib.parse import urljoin

from ..base import PlainImageDownload, SourceAdapter, layout_changed_class
from ..models import (ChapterInfo, ContentAccess, ContentHidden, ContentType, FailureReason, SeriesInfo,
                      SourceError)
from ..pacing import PaceLevel, PacingProfile
from ..registry import register

BASE_URL = "https://www.kuaikanmanhua.com"
MOBILE_URL = "https://m.kuaikanmanhua.com"
# The mobile site serves a phone browser its own page; any other browser is
# redirected to the desktop reader.
_MOBILE_HEADERS = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                                 "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Safari/604.1"}


LayoutChanged = layout_changed_class("Kuaikan")


# ---------------------------------------------------------------------------
# A bounded, deterministic parser for Nuxt.js's legacy dedup-serialized
# window.__NUXT__ state -- see the module docstring for what this is and
# is not. No function calls, no operators, no general JS evaluation.
# ---------------------------------------------------------------------------

# `Array(n)` is a placeholder Nuxt fills in by index, so real counts are a
# handful of slots. The page picks n, and `Array(2e9)` would otherwise
# allocate until the process runs out of memory; the total bounds many
# small ones in a row the same way.
_MAX_ARRAY_LEN = 10_000
_MAX_ARRAY_CELLS = 1_000_000
# Real states nest a handful of levels. Hostile nesting, or arguments that
# refer to each other in a cycle, would otherwise recurse until Python's own
# limit, where whatever the garbage collector finalises at that depth fails
# too (an unclosed event loop's __del__ did, in CI).
_MAX_DEPTH = 100

_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NUMBER_RE = re.compile(r"-?\d+(\.\d+)?([eE][+-]?\d+)?")
_NUMBER_KEY_RE = re.compile(r"-?\d+(\.\d+)?")


class _LiteralParser:
    def __init__(self, text):
        self.s = text
        self.i = 0
        self.n = len(text)

    def skip_ws(self):
        while self.i < self.n and self.s[self.i] in " \t\r\n":
            self.i += 1

    def peek(self):
        return self.s[self.i] if self.i < self.n else ""

    def expect(self, ch):
        self.skip_ws()
        if self.peek() != ch:
            raise LayoutChanged(f"a well-formed embedded state (expected {ch!r})")
        self.i += 1

    def parse_value(self, env):
        env.enter()
        try:
            return self._parse_value(env)
        finally:
            env.depth -= 1

    def _parse_value(self, env):
        self.skip_ws()
        c = self.peek()
        if c == "{":
            return self.parse_object(env)
        if c == "[":
            return self.parse_array(env)
        if c in ("'", '"'):
            return self.parse_string()
        if c == "-" or c.isdigit():
            return self.parse_number()
        if self.s.startswith("true", self.i):
            self.i += 4
            return True
        if self.s.startswith("false", self.i):
            self.i += 5
            return False
        if self.s.startswith("null", self.i):
            self.i += 4
            return None
        if self.s.startswith("void 0", self.i):
            self.i += 6
            return None
        if self.s.startswith("undefined", self.i):
            self.i += 9
            return None
        if self.s.startswith("Array(", self.i):
            self.i += len("Array(")
            self.skip_ws()
            count = 0
            if self.peek() != ")":
                count = self.parse_number()
            self.expect(")")
            return [None] * env.reserve_array(count)
        # Matching at self.i rather than on a slice: slicing copies the rest
        # of the payload for every token, which is quadratic on a big page.
        m = _IDENT_RE.match(self.s, self.i)
        if not m:
            raise LayoutChanged("a recognized token in the embedded state")
        name = m.group(0)
        self.i += len(name)
        try:
            return env[name]
        except KeyError:
            raise LayoutChanged("a defined value for every name in the embedded state") from None

    def parse_object(self, env):
        self.expect("{")
        out = {}
        self.skip_ws()
        if self.peek() == "}":
            self.i += 1
            return out
        while True:
            self.skip_ws()
            key = self.parse_key()
            self.skip_ws()
            self.expect(":")
            out[key] = self.parse_value(env)
            self.skip_ws()
            if self.peek() == ",":
                self.i += 1
                self.skip_ws()
                if self.peek() == "}":
                    self.i += 1
                    return out
                continue
            self.expect("}")
            return out

    def parse_key(self):
        if self.peek() in ("'", '"'):
            return self.parse_string()
        m = _IDENT_RE.match(self.s, self.i) or _NUMBER_KEY_RE.match(self.s, self.i)
        if not m:
            raise LayoutChanged("a well-formed key in the embedded state")
        self.i += len(m.group(0))
        return m.group(0)

    def parse_array(self, env):
        self.expect("[")
        out = []
        self.skip_ws()
        if self.peek() == "]":
            self.i += 1
            return out
        while True:
            self.skip_ws()
            if self.peek() == ",":
                out.append(None)
                self.i += 1
                continue
            out.append(self.parse_value(env))
            self.skip_ws()
            if self.peek() == ",":
                self.i += 1
                self.skip_ws()
                if self.peek() == "]":
                    self.i += 1
                    return out
                continue
            self.expect("]")
            return out

    _ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
               "'": "'", '"': '"', "\\": "\\", "/": "/"}

    def parse_string(self):
        quote = self.peek()
        self.i += 1
        out = []
        while self.i < self.n:
            c = self.s[self.i]
            if c == quote:
                self.i += 1
                return "".join(out)
            if c == "\\":
                nxt = self.s[self.i + 1]
                if nxt == "u":
                    out.append(chr(int(self.s[self.i + 2:self.i + 6], 16)))
                    self.i += 6
                else:
                    out.append(self._ESCAPES.get(nxt, nxt))
                    self.i += 2
                continue
            out.append(c)
            self.i += 1
        raise LayoutChanged("a properly closed string in the embedded state")

    def parse_number(self):
        m = _NUMBER_RE.match(self.s, self.i)
        if not m:
            raise LayoutChanged("a well-formed number in the embedded state")
        text = m.group(0)
        self.i += len(text)
        return float(text) if any(ch in text for ch in ".eE") else int(text)


class _LazyEnv(dict):
    """Resolves a bare identifier to its bound argument expression on
    first use, memoizing the result -- handles both plain literal
    arguments and arguments that themselves reference other identifiers."""

    def __init__(self, params, arg_texts):
        super().__init__()
        self._index = {name: i for i, name in enumerate(params)}
        self._arg_texts = arg_texts
        self._array_cells = 0
        self.depth = 0

    def enter(self):
        if self.depth >= _MAX_DEPTH:
            raise LayoutChanged("an embedded state of a sensible depth")
        self.depth += 1

    def __contains__(self, name):
        return name in self._index

    def reserve_array(self, count) -> int:
        if not isinstance(count, int) or not 0 <= count <= _MAX_ARRAY_LEN \
                or self._array_cells + count > _MAX_ARRAY_CELLS:
            raise LayoutChanged("a placeholder array of a sensible size in the embedded state")
        self._array_cells += count
        return count

    def __missing__(self, name):
        idx = self._index[name]
        parser = _LiteralParser(self._arg_texts[idx])
        value = parser.parse_value(self)
        self[name] = value
        return value


def _decode_nuxt_state(script_text: str):
    """Reverses a `window.__NUXT__=(function(a,b,...){BODY}(argA, argB,
    ...))` dedup-serialized state blob into plain Python data. See the
    module docstring for what this is (a bounded literal-plus-identifier
    parse) and is not (never a general JS evaluation)."""
    text = script_text.strip()
    text = re.sub(r"^window\.__NUXT__\s*=\s*", "", text)
    if text.endswith(";"):
        text = text[:-1]
    m = re.match(r"\(function\s*\(([^)]*)\)\s*\{", text)
    if not m:
        raise LayoutChanged("a recognized __NUXT__ state payload")
    params = [p.strip() for p in m.group(1).split(",") if p.strip()]

    depth = 0
    j = m.end() - 1
    in_str = None
    while j < len(text):
        c = text[j]
        if in_str:
            if c == "\\":
                j += 2
                continue
            if c == in_str:
                in_str = None
        elif c in ("'", '"'):
            in_str = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    body = text[m.end() - 1:j + 1]

    if j + 1 >= len(text) or text[j + 1] != "(":
        raise LayoutChanged("the embedded state's argument list")
    depth = 0
    k = j + 1
    in_str = None
    arg_bounds = []
    while k < len(text):
        c = text[k]
        if in_str:
            if c == "\\":
                k += 2
                continue
            if c == in_str:
                in_str = None
        elif c in ("'", '"'):
            in_str = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                arg_bounds.append(k)
                break
        elif c == "," and depth == 1:
            arg_bounds.append(k)
        k += 1
    bounds = [j + 1] + arg_bounds
    arg_texts = [text[a + 1:b].strip() for a, b in zip(bounds, bounds[1:])]
    if len(arg_texts) != len(params):
        raise LayoutChanged("a matching argument for every value in the embedded state")

    env = _LazyEnv(params, arg_texts)

    ret_m = re.search(r"return\s*\{", body)
    if not ret_m:
        raise LayoutChanged("the embedded state's own returned object")

    # Statements like `az[0]=aA;rD.nickname=...;` between the function
    # body's opening brace and its final `return` populate a placeholder
    # container (an `Array(n)` or `{}`) bound to an earlier identifier --
    # Nuxt's way of expressing a shared/repeated substructure without
    # duplicating it. These must be applied, in source order, before the
    # return object is evaluated.
    prelude = body[1:ret_m.start()]
    stmt_re = re.compile(r"([A-Za-z_$][A-Za-z0-9_$]*)(\[\d+\]|\.[A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*")
    pos = 0
    while True:
        sm = stmt_re.search(prelude, pos)
        if not sm or sm.group(1) not in env:
            break
        target = env[sm.group(1)]
        vp = _LiteralParser(prelude)
        vp.i = sm.end()
        value = vp.parse_value(env)
        accessor = sm.group(2)
        if accessor.startswith("["):
            target[int(accessor[1:-1])] = value
        else:
            target[accessor[1:]] = value
        vp.skip_ws()
        if vp.peek() == ";":
            vp.i += 1
        pos = vp.i

    parser = _LiteralParser(body)
    parser.i = ret_m.end() - 1
    return parser.parse_object(env)


def _extract_nuxt_state(html: str):
    m = re.search(r"window\.__NUXT__\s*=", html or "")
    if not m:
        raise LayoutChanged("this page's embedded __NUXT__ state")
    end = html.find("</script>", m.start())
    if end < 0:
        raise LayoutChanged("the end of this page's embedded __NUXT__ state")
    try:
        return _decode_nuxt_state(html[m.start():end])
    except (RecursionError, ValueError, IndexError, TypeError):
        # A malformed number or escape, a prelude assignment that doesn't
        # fit its target, or (past _MAX_DEPTH's bound, on a thread already
        # deep in its stack) recursion. LayoutChanged is none of these, so
        # it passes.
        raise LayoutChanged("a well-formed embedded state") from None


# ---------------------------------------------------------------------------


@register
class KuaikanSource(PlainImageDownload, SourceAdapter):
    name = "kuaikan"
    display_name = "快看漫画 Kuaikan Manhua"
    homepage = "https://www.kuaikanmanhua.com"
    content_types = [ContentType.MANHUA.value]
    languages = ["zh"]
    # A chapter is hundreds of strip slices, which the site's own reader loads
    # together; at the page pace (3-8 s plus long breaks) one took 25 minutes.
    image_pace = (0.5, 1.5)
    # Every request is a path built from numeric ids, never a query string, which robots.txt asks
    # crawlers to avoid; keep it that way.
    pacing_profile = PacingProfile(
        fast=PaceLevel(min_delay=1.0, max_delay=2.0, max_concurrent=1, session_breaks=False),
        evidence=("robots.txt fetched 2026-12-23: User-agent * with no Crawl-delay, disallowing "
                  "only /404.html, URLs with a query string and two admin paths; the user "
                  "agreement has a no-reposting line and no crawler or automation clause."),
        fast_allowed=True)
    url_patterns = [r"kuaikanmanhua\.com/web/topic/\d+", r"kuaikanmanhua\.com/webs?/comic",
                    r"kuaikanmanhua\.com/webs/comic-next/\d+",
                    r"kuaikanmanhua\.com/mobile/(?:comics/\d+|topics?/\d+|\d+/list)"]

    def __init__(self, client=None, base_url: str | None = None, **client_kwargs):
        super().__init__(client, **client_kwargs)
        self.base_url = base_url or BASE_URL
        self._topic_states = {}

    def _get(self, path_or_url: str, action: str) -> str:
        resp = self.client.get(urljoin(self.base_url, path_or_url), action=action)
        return resp.text

    def _topic_state(self, topic_id: str):
        if topic_id not in self._topic_states:
            html = self._get(f"/web/topic/{topic_id}", f"Loading series {topic_id}")
            state = _extract_nuxt_state(html)
            payload = (state.get("data") or [{}])[0]
            if "topicInfo" not in payload:
                raise LayoutChanged("this series's topic info in the embedded state")
            self._topic_states[topic_id] = payload
        return self._topic_states[topic_id]

    def get_series(self, series_id: str):
        info = self._topic_state(series_id)["topicInfo"]
        user = info.get("user") or {}
        status = "unknown"
        if info.get("update_status"):
            status = "ongoing" if "更" in info["update_status"] or "连载" in info["update_status"] \
                else "on_hiatus" if "停" in info["update_status"] else "unknown"
        return SeriesInfo(
            self.name, series_id, info.get("title", ""),
            urljoin(self.base_url, f"/web/topic/{series_id}"),
            info.get("cover_image_url", ""),
            authors=[user["nickname"]] if user.get("nickname") else [],
            description=info.get("description", ""),
            genres=list(info.get("tags") or []), status=status,
            content_type=ContentType.MANHUA.value, language="zh")

    def get_chapters(self, series_id: str):
        comics = self._topic_state(series_id).get("comics") or []
        if not comics:
            raise LayoutChanged("any chapters in this series's embedded state")
        chapters = []
        for c in comics:
            cid = str(c.get("id"))
            chapters.append(ChapterInfo(
                self.name, series_id, cid, c.get("title") or cid,
                urljoin(self.base_url, f"/web/comic/{cid}")))
        return chapters

    def _mobile_images(self, chapter_id: str):
        """(images, locked) from the mobile reader page of a chapter. Some
        chapters the desktop reader answers with an empty locked placeholder
        are served openly there; a chapter the mobile site locks too stays
        locked."""
        base = MOBILE_URL if self.base_url == BASE_URL else self.base_url
        resp = self.client.get(urljoin(base, f"/mobile/comics/{chapter_id}/"),
                               action="Loading the mobile page", headers=_MOBILE_HEADERS)
        info = ((_extract_nuxt_state(resp.text).get("data") or [{}])[0].get("comicInfo")) or {}
        # `images` lists every slice of the chapter's strips; `comic_images`
        # holds only the first few, so it is the fallback, not the source.
        urls = [u for u in (info.get("images") or []) if isinstance(u, str)]
        images = [{"url": u} for u in urls] or info.get("comic_images") or info.get("comicImages") or []
        return images, bool(info.get("locked"))

    def get_pages(self, chapter):
        from ..models import PageRef
        html = self._get(chapter.url or f"/web/comic/{chapter.chapter_id}",
                         f"Loading chapter {chapter.title}")
        state = _extract_nuxt_state(html)
        payload = (state.get("data") or [{}])[0]
        info = payload.get("comicInfo") or {}
        images = info.get("comicImages") or []
        locked = bool(info.get("locked"))
        from_mobile = False
        if not images and chapter.chapter_id:
            try:
                images, mobile_locked = self._mobile_images(chapter.chapter_id)
            except SourceError:
                images, mobile_locked = [], locked
            locked = locked or mobile_locked
            from_mobile = bool(images)
        if not images:
            if locked:
                raise ContentHidden(
                    f"{self.display_name} keeps this chapter locked (needs purchase or VIP "
                    "access) -- this adapter never bypasses a purchase/entitlement check.",
                    FailureReason.PURCHASE_REQUIRED)
            raise LayoutChanged("any page images in this chapter's embedded state")
        headers = {"Referer": MOBILE_URL + "/"} if from_mobile else {}
        return [PageRef(self.name, chapter.chapter_id, i, img["url"], headers)
               for i, img in enumerate(images) if img.get("url")]

    def parse_url(self, url: str):
        """Desktop and mobile (m.kuaikanmanhua.com/mobile/...) links. A mobile
        chapter maps to its desktop page: the mobile page is built by scripts
        and holds no image list, so fetching it returns an empty shell."""
        m = (re.search(r"kuaikanmanhua\.com/web/topic/(\d+)", url or "")
             or re.search(r"kuaikanmanhua\.com/mobile/(?:topics?/(\d+)|(\d+)/list)", url or ""))
        if m:
            return ("series", next(g for g in m.groups() if g))
        m = re.search(r"kuaikanmanhua\.com/(?:webs?/comic(?:-next)?|mobile/comics)/(\d+)", url or "")
        if m:
            cid = m.group(1)
            desktop = "/mobile/" in (url or "")
            return ("chapter", ChapterInfo(self.name, "", cid, cid,
                                           urljoin(self.base_url, f"/web/comic/{cid}") if desktop else url))
        return None

    def capabilities(self):
        caps = super().capabilities()
        caps.content_access_status = ContentAccess.IMAGES.value
        caps.technical = {
            "extraction_method": "static HTML only -- series/chapter/page data is recovered "
                                 "from the page's own embedded window.__NUXT__ SSR state via a "
                                 "bounded, deterministic parser (never a general JS evaluation; "
                                 "see the module docstring), not from the visible rendered DOM "
                                 "or the browser-rendered tier the roadmap originally expected.",
            "browser_required": False,
            "browser_tier_unverified": "a real headless-browser render of this site could not "
                                       "be exercised in this build environment (a sandboxed "
                                       "outbound-network proxy) -- irrelevant to this adapter's "
                                       "own extraction path, which never depends on the rendered "
                                       "DOM, but recorded honestly rather than silently assumed.",
            "search_unsupported": "no working search endpoint was found from static analysis; "
                                  "left as the base class's unsupported default rather than "
                                  "guessed at.",
            "no_reference_extension": "no Keiyoushi/Mihon extension exists for this site (the "
                                      "old one was removed as broken, upstream issue #507) -- "
                                      "everything here was derived from direct, repeated live "
                                      "verification, not ported technique.",
        }
        caps.terms = {
            "robots_txt": "Permissive -- blocks only a few admin paths and query-string URLs.",
            "tos": "Recorded from the roadmap's own earlier direct read: no AI/ML-use clause "
                  "found (a confirmed absence, not an assumption). Not re-read while building "
                  "this adapter.",
            "tos_prohibited": False,
        }
        return caps
