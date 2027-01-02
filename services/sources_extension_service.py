"""
services/sources_extension_service.py -- the early stop every import entry point takes for a
source the person marked as working only through the browser extension.

The marker itself (sources/extension_marker.py) is the person's own record. It sits beside the
capability record and never edits it, so the Static and Browser results stay as tested. The
write that sets it is `sources_registry_service.set_extension_only`, next to the other
per-source switches.
"""

import re
from urllib.parse import urlsplit

from lib.errors import ExtensionOnlyError
from services import private_sites_service
from sources import extension_marker, registry

EXTENSION_ONLY_MESSAGE = ("This site only works through the browser extension. Open the chapter "
                          "in Chrome and use the extension.")
# The app page holding the extension's help (Settings > Browser extension).
HELP_ROUTE = "settings"
# Sites behind a Cloudflare challenge that a plain fetch can't pass. Baihe does not try to get
# past it, so a pasted link says to use the extension, which reads the page in the person's
# own browser. Matched on the host and its subdomains.
BUILT_IN_EXTENSION_ONLY_HOSTS = ("mangafire.to", "syosetu.org", "novelpia.com",
                                  "novel.naver.com", "novel18.syosetu.com", "soraraw.com")
# Sites shown read-only in Manage sources: they have no adapter, so they are not counted there.
# The host is the address in use today (blacktoon's number rotates and its pattern below accepts any).
ROTATING_SITE_NAME = "Blacktoon"
EXTENSION_ONLY_SITES = ((ROTATING_SITE_NAME, "002.blacktoon573.com"), ("MangaFire", "mangafire.to"),
                        ("Syosetu novel18", "novel18.syosetu.com"),
                        ("Syosetu.org", "syosetu.org"), ("Novelpia", "novelpia.com"),
                        ("Naver Novel", "novel.naver.com"), ("SoraRaw", "soraraw.com"))
# blacktoon rotates its number (510, 511, ...), so any digits match.
_ROTATING_EXTENSION_ONLY_HOST = re.compile(r"(^|\.)blacktoon\d*\.com$")


def remember_rotating_host(url) -> None:
    """The person's own browser just sent a page from the rotating site: the address it shows is the
    one in use, so the saved one follows it. The app never fetches this site (only the extension
    reads it), so nothing here sends a request or a cookie; only the name shown in Manage sources
    changes. Never raises."""
    from sources import store
    try:
        host = (urlsplit(str(url or "")).hostname or "").lower().rstrip(".")
        # Kept whole, numbered subdomain included: the site's bare address may not serve the pages.
        if _ROTATING_EXTENSION_ONLY_HOST.search(host) and store.get_setting("blacktoon_host") != host:
            store.set_setting("blacktoon_host", host)
    except Exception:
        return


def extension_only_error() -> ExtensionOnlyError:
    return ExtensionOnlyError(EXTENSION_ONLY_MESSAGE, details={"reason": "EXTENSION_ONLY",
                                                               "help": HELP_ROUTE})


def require_not_extension_only(name) -> None:
    """Stops an import, series load, search or tracking request for a marked source."""
    if extension_marker.is_marked(str(name or "")):
        raise extension_only_error()


def _is_built_in_extension_only_host(host) -> bool:
    host = str(host or "").lower().rstrip(".")
    return (any(host == h or host.endswith("." + h) for h in BUILT_IN_EXTENSION_ONLY_HOSTS)
            or bool(_ROTATING_EXTENSION_ONLY_HOST.search(host))
            or any(host == h or host.endswith("." + h) for h in private_sites_service.blocked_hosts()))


def require_url_not_extension_only(url) -> None:
    """The same stop for a pasted link whose address belongs to a marked source."""
    try:
        has_host = bool(urlsplit(str(url or "")).hostname)
    except ValueError:
        has_host = False
    if has_host and _is_built_in_extension_only_host(urlsplit(str(url)).hostname):
        raise extension_only_error()
    cls = registry.adapter_class_for_url(url) if has_host else None
    if cls is not None:
        require_not_extension_only(cls.name)
