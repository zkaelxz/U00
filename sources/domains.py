"""
sources/domains.py -- a domain list for a site that moves between domains.

An adapter opts in with a few lines: it declares `base_urls` (https
origins, the first is the default) and `verify_site(text)`, builds a
`SiteDomains(self, base_url)` in __init__ and fetches its own pages through
it (`get`/`post`), reading `.base` for the origin that answered.

A domain is a DNS name with an optional non-default port ("host" or
"host:port"; 443 stays implicit, a trailing dot is dropped). The list is
the owner's saved one (settings key `source_domains.<source>`, https
origins) or else the adapter's `base_urls`; the last good one is
`source_domain_last_good.<source>`. Both are sources.db settings, so they
survive a restart and apply to every caller of the adapter.

  * Requests go to the listed domains in order, the last good one first,
    through the ordinary SourceClient (its transport follows redirects and
    checks every hop's address is public). A domain is skipped on the same
    failures get_with_mirrors skips a mirror on (http.mirror_unreachable).
  * A result that ended on a host that isn't on the list (or moved from
    https to http) is never used as content, and the client doesn't cache it
    under the listed URL: that domain counts as failed and the next one is
    tried. If that final URL is https and its page passes the adapter's
    `verify_site`, its host[:port] becomes a pending proposal (at most
    store.MAX_PENDING_PROPOSALS per source; a dismissed host never comes
    back). Only the owner's confirmation (services/source_domains_service.py,
    PC only) adds it to the list. No extra request is made to find it.
  * An adapter that also declares `host_pattern` (a regex the whole host name must match, such as
    its own name plus any digits and a known ending) gets one more step for a GET: when the
    redirect is https, comes from a listed domain, the host fits the pattern, the source needs no
    sign-in and the page passes `verify_site`, the host is put first on the list at once instead of
    waiting. The list it replaced and the time are kept (`store.set_auto_applied`) so the owner sees
    a notice and can undo it; a host the owner dismissed before is never applied. Everything else
    stays a proposal.
  * A listed domain that answers 200 with an address-guide page instead of the site (the old
    address of a site that moved without redirecting) is a failed domain, however fast it
    answered. The adapter's `moved_to(text)` names the hosts such a page points to; each fitting
    host is checked on its home page (https, same host after redirects, `verify_site`) and then
    handled like a redirect target: applied at once when the guards above hold, else proposed.
  * A POST (xbanxia's search) that ended on another host counts as failed
    too. Its form may already have been re-sent by a 307/308 redirect: the
    transport follows those as any HTTP client does.
  * A challenge on any domain stops everything and hands off to the person.
  * After a whole day of every domain failing, a numbered domain (name108)
    is probed for the next ten numbers, once a day; one that serves the site
    becomes a proposal like any other ("found by trying the next numbers").
  * When every domain failed, the source's health records
    ALL_DOMAINS_UNREACHABLE.

A `base_url` passed to the adapter explicitly (tests, a one-off override)
is the whole list: nothing is read from or saved to settings and nothing
is proposed.
"""

import re
import time
from urllib.parse import urljoin, urlsplit

from engine_backends.shared import redact_for_storage

from . import health, store
from .http import NotModified, mirror_unreachable
from .models import ChallengeDetected, FailureReason, FetchFailed, SourceUnavailable

_DEFAULT_PORTS = {"https": 443, "http": 80}
# A DNS name with an alphabetic TLD. IP literals of every form fail it.
_HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")

# Sites that change by counting up (name108 -> name113) are probed this many numbers ahead, at most
# once a day and only after a whole day of every domain failing, so a short outage never spends requests.
NEXT_NUMBERS = 10
# The probes run inside the request that found every domain dead, so they stop after this long
# in total; the rest wait for the next day's try.
NUMBERS_BUDGET_SECONDS = 30.0
_NUMBERED_WAIT_SECONDS = 24 * 3600
_NUMBERED_HOST = re.compile(r"^([a-z][a-z-]*?)(\d{1,4})(\..+)$")

def normalize_host(value, default_port: int = 443) -> str:
    """"host" or "host:port", lowercased, trailing dot dropped, the default
    port left implicit; "" for anything else (a scheme, path, IP literal,
    whitespace or control character, or a port that is empty, non-numeric,
    0 or above 65535)."""
    text = str(value or "").strip(" ").lower()
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text):
        return ""
    host, sep, port = text.partition(":")
    if sep:
        if not (port.isascii() and port.isdigit()) or not 1 <= int(port) <= 65535:
            return ""
        port = int(port)
    host = host.rstrip(".")
    if len(host) > 253 or not _HOST_RE.fullmatch(host):
        return ""
    return host if not sep or port == default_port else f"{host}:{port}"


def hostport(url) -> str:
    """normalize_host of an http(s) URL's host and port; "" if invalid."""
    try:
        parts = urlsplit(str(url or "").strip())
        scheme, port, host = parts.scheme.lower(), parts.port, parts.hostname or ""
    except ValueError:
        return ""
    if scheme not in _DEFAULT_PORTS or not host:
        return ""
    return normalize_host(f"{host}:{port}" if port is not None else host, _DEFAULT_PORTS[scheme])


def _scheme(url) -> str:
    return urlsplit(str(url or "")).scheme.lower()


def origin(url) -> str:
    """scheme://host[:port] of an http(s) URL; "" otherwise."""
    hp = hostport(url)
    return f"{_scheme(url)}://{hp}" if hp else ""


def configured_origins(adapter_cls) -> list:
    """The source's domain list: the owner's saved one, else base_urls."""
    return store.domain_list(adapter_cls.name) or [origin(u) for u in adapter_cls.base_urls]


def current_homepage(adapter_cls) -> str:
    """The site link to show: the address the app uses now. A class's `homepage` is the built-in
    address, which goes stale after the site moves and the list or last-good address follows it."""
    try:
        first = _ordered(adapter_cls.name, configured_origins(adapter_cls))[:1]
    except Exception:
        return adapter_cls.homepage
    if not first or not (store.domain_list(adapter_cls.name) or store.last_good_domain(adapter_cls.name)):
        return adapter_cls.homepage
    return first[0]


def _failed_since_key(source: str) -> str:
    return f"source_domain_failed_since.{source}"


def _numbers_tried_key(source: str) -> str:
    return f"source_domain_numbers_tried.{source}"


def _ordered(source: str, origins: list) -> list:
    last = store.last_good_domain(source)
    if last in origins:
        return [last] + [o for o in origins if o != last]
    return list(origins)


def _probe_line(host: str, exc) -> str:
    """One redacted line per failed domain: host, failure type and HTTP
    status or exception class -- never a URL or the raw error text."""
    attempt = getattr(exc, "attempt", None)
    status = getattr(attempt, "http_status", None)
    detail = f"HTTP {status}" if status else \
        str(getattr(attempt, "detail", "") or "").split(":", 1)[0].strip()
    line = f"{host}: {exc.reason.value}" + (f" ({detail})" if detail else "")
    return redact_for_storage(line)


class SiteDomains:
    def __init__(self, adapter, base_url: str | None = None):
        self.adapter = adapter
        self.source = adapter.name
        self.fixed = origin(base_url) if base_url else ""
        self.base = self.origins()[0]

    @property
    def client(self):
        return self.adapter.client

    def origins(self) -> list:
        if self.fixed:
            return [self.fixed]
        return _ordered(self.source, configured_origins(type(self.adapter)))

    def _worked(self, base: str):
        self.base = base
        if not self.fixed:
            try:
                if store.get_setting(_failed_since_key(self.source)) is not None:
                    store.set_setting(_failed_since_key(self.source), None)
            except store.SourcesDatabaseBusy:
                pass
        try:
            if not self.fixed and store.last_good_domain(self.source) != base:
                store.set_last_good_domain(self.source, base)
        except store.SourcesDatabaseBusy:
            store.log_dropped("a last-good domain record")

    def _fits_site(self, host_port: str) -> bool:
        """The host name (no port) is one this site could move to, by the adapter's own pattern."""
        pattern = getattr(self.adapter, "host_pattern", None)
        host, _, port = host_port.partition(":")
        return bool(pattern) and not port and re.fullmatch(pattern, host) is not None

    def _auto_apply(self, final_url: str, resp) -> bool:
        """Puts a redirect target first on the list without the owner's tap, only when every guard
        holds. A site with a sign-in is left to the owner: its cookies must not follow a redirect
        nobody confirmed."""
        hp = hostport(final_url)
        if self.fixed or not hp or _scheme(final_url) != "https" or getattr(self.adapter, "login_url", ""):
            return False
        if not self._fits_site(hp):
            return False
        try:
            if not self.adapter.verify_site(resp.text):
                return False
            if store.domain_dismissed(self.source, hp):
                return False
            if store.auto_applied(self.source) is not None:
                # One change at a time: Undo has to be able to put back the list the owner last saw,
                # so a second automatic hop waits for the owner to keep or undo the first.
                return False
            previous = store.domain_list(self.source)
            listed = [hostport(o) for o in self.origins()]
            new = ([hp] + [h for h in listed if h != hp])[:10]
            store.set_domain_list(self.source, [f"https://{h}" for h in new])
            store.set_auto_applied(self.source, {"host": hp, "previous": previous, "at": time.time()})
        except store.SourcesDatabaseBusy:
            store.log_dropped("an automatic domain change")
            return False
        return True

    def _follow_notice(self, hosts) -> bool:
        """The hosts an address-guide page names, each checked on its own home page. True when one
        was put on the list at once, so the caller can ask again."""
        applied = False
        for raw in list(dict.fromkeys(hosts))[:3]:
            hp = normalize_host(raw)
            if not hp or hp in {hostport(o) for o in self.origins()}:
                continue
            url = f"https://{hp}/"
            try:
                home = self.client.get(url, action="Checking the address a notice named",
                                       use_cache=False, record_health=False)
            except ChallengeDetected:
                raise
            except (FetchFailed, SourceUnavailable):
                continue
            if hostport(home.url or url) != hp or _scheme(home.url or url) != "https":
                continue
            if self._auto_apply(url, home):
                applied = True
                break
            self._maybe_propose(url, home)
        return applied

    def _proposals_pending(self) -> bool:
        try:
            return bool(store.domain_proposals(self.source))
        except store.SourcesDatabaseBusy:
            store.log_dropped("a domain proposal lookup")
            return True   # unknown: do not notify on a guess

    def _maybe_propose(self, final_url: str, resp) -> bool:
        """Proposes the host an off-list result came from, if it is https
        and its page is this site. True when a proposal is pending for it."""
        hp = hostport(final_url)
        if self.fixed or not hp or _scheme(final_url) != "https":
            return False
        try:
            if not self.adapter.verify_site(resp.text):
                return False
        except Exception:
            return False
        try:
            return store.propose_domain(self.source, hp) or \
                hp in {p["host"] for p in store.domain_proposals(self.source)}
        except store.SourcesDatabaseBusy:
            store.log_dropped("a domain proposal")
            return False

    def _discover(self, redirected: list) -> bool:
        """Lets an adapter look for a new address (a landing page, or a redirect
        target whose answer was not a page `verify_site` can read, like a JSON
        API) before the source is recorded as unreachable."""
        finder = getattr(self.adapter, "discover_addresses", None)
        if finder is None:
            return False
        try:
            finder(list(dict.fromkeys(redirected)))
            return self._proposals_pending()
        except Exception:
            import applog
            applog.get_logger().warning("Looking for a new address failed", exc_info=True)
            return False

    def _try_next_numbers(self, now: float | None = None) -> bool:
        """After a day of every domain failing, tries the next NEXT_NUMBERS numbers of a numbered
        domain (once a day). A host that serves this site becomes a proposal the owner confirms.
        Returns True when one was proposed."""
        now = time.time() if now is None else now
        try:
            since = store.get_setting(_failed_since_key(self.source))
            if not isinstance(since, (int, float)):
                store.set_setting(_failed_since_key(self.source), now)
                return False
            last = store.get_setting(_numbers_tried_key(self.source))
            if now - since < _NUMBERED_WAIT_SECONDS or (
                    isinstance(last, (int, float)) and now - last < _NUMBERED_WAIT_SECONDS):
                return False
            store.set_setting(_numbers_tried_key(self.source), now)
        except store.SourcesDatabaseBusy:
            store.log_dropped("a numbered-domain check")
            return False
        listed = {hostport(o) for o in self.origins()}
        tried, found = 0, False
        deadline = time.monotonic() + NUMBERS_BUDGET_SECONDS
        for host in listed:
            match = _NUMBERED_HOST.match(host)
            if not match:
                continue
            prefix, number, suffix = match.group(1), int(match.group(2)), match.group(3)
            for n in range(number + 1, number + 1 + NEXT_NUMBERS):
                candidate = f"{prefix}{n}{suffix}"
                if candidate in listed:
                    continue
                if time.monotonic() >= deadline:
                    break
                tried += 1
                try:
                    home = self.client.get(f"https://{candidate}/", action="Checking a possible new address",
                                           use_cache=False, record_health=False)
                    if hostport(home.url or "") == candidate and self.adapter.verify_site(home.text):
                        found = store.propose_domain(self.source, candidate) or found
                        break
                except Exception:
                    continue
        import applog
        applog.get_logger().info("Source domains: %s tried %d next numbers, %s", self.source, tried,
                                 "proposed one" if found else "none served the site")
        return found

    def _log_summary(self, probed: int, redirected: int, found: bool):
        import applog
        applog.get_logger().info("Source domains: %s probed %d, redirected away %d, new address %s",
                                 self.source, probed, redirected, "proposed" if found else "none")

    def get(self, path_or_url: str, **kw):
        return self.request("GET", path_or_url, **kw)

    def post(self, path: str, data=None, **kw):
        kw.setdefault("use_cache", False)
        return self.request("POST", path, data=data, **kw)

    def request(self, method: str, path_or_url: str, data=None, _again: bool = False, **kw):
        """`path_or_url` is a path, or an absolute URL: on a listed host it
        fails over like a path; on any other host it is fetched as given,
        exactly as before this list existed."""
        method = method.upper()
        listed = self.origins()
        by_host = {hostport(o): o for o in listed}
        path = path_or_url
        if "://" in path_or_url or path_or_url.startswith("//"):
            if hostport(path_or_url) not in by_host:
                return self.client.request(method, path_or_url, data=data, **kw)
            parts = urlsplit(path_or_url)
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        errors, found, redirected = [], False, []
        for base in listed:
            url = urljoin(base + "/", path)
            try:
                resp = self.client.request(method, url, data=data, record_health=False, **kw)
            except NotModified:
                health.record_success(self.source, 0.0)
                self._worked(base)
                raise
            except FetchFailed as e:
                if mirror_unreachable(e):
                    errors.append(_probe_line(hostport(base), e))
                    continue
                if e.reason != FailureReason.NOT_FOUND:
                    self.client.record_failure(e.reason.value, str(e))
                raise
            except ChallengeDetected as e:
                health.record_failure(self.source, e.reason.value, str(e))
                raise
            final_url = resp.url or url
            final = by_host.get(hostport(final_url))
            if final is None or _scheme(final_url) != _scheme(url) or \
                    (method == "POST" and final != base):
                if final is None and method == "GET" and self._auto_apply(final_url, resp):
                    health.record_success(self.source, 0.0)
                    self._worked(origin(final_url))
                    return resp
                if final is None:
                    found = self._maybe_propose(final_url, resp) or found
                    if _scheme(final_url) == "https" and hostport(final_url):
                        redirected.append(hostport(final_url))
                errors.append(f"{hostport(base)}: redirected away from this domain")
                continue
            moved_to = getattr(self.adapter, "moved_to", None)
            if method == "GET" and moved_to is not None and not self.fixed and moved_to(resp.text):
                errors.append(f"{hostport(base)}: shows an address notice instead of the site")
                if not _again and self.client.requests_left is None and self._follow_notice(moved_to(resp.text)):
                    return self.request(method, path_or_url, data=data, _again=True, **kw)
                continue
            health.record_success(self.source, 0.0)
            self._worked(final)
            return resp
        # A client limited to so many requests has none to look with, and trying would use up the
        # day's one look at the next numbers.
        may_look = not self.fixed and self.client.requests_left is None
        if not found and may_look:
            found = self._discover(redirected)
        by_numbers = False
        if not found and may_look:
            by_numbers = found = self._try_next_numbers()
        self._log_summary(len(listed), len(redirected), found)
        msg = "Every domain on this source's list failed:\n" + "\n".join(errors)
        if found:
            msg += ("\nA possible new address was found" + (" by trying the next numbers" if by_numbers else "")
                    + ". Confirm it on this PC under "
                    "Sources to add it to the list.")
        self.client.record_failure(FailureReason.ALL_DOMAINS_UNREACHABLE.value, msg)
        raise SourceUnavailable(msg, FailureReason.ALL_DOMAINS_UNREACHABLE)
