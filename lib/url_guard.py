"""
lib/url_guard.py -- the one public-address check for server-side
fetches of a user- or site-supplied URL.

`resolve_public(url)` accepts http(s) URLs only (no userinfo) whose host
resolves, and whose EVERY resolved address is global: private, loopback,
link-local, reserved, multicast and v4-mapped non-global addresses, and the
home's own public addresses (`set_home_addresses`), are refused before any
connection. It returns the first validated address so
the caller can pin its connection to it.

Callers: `lib.http` (and through it `services.safe_fetch`,
`services.metadata_service`), `services.metadata_service.check_public_url`, `sources.http_transport._requests_transport`, which re-validate every redirect hop, and
`services.egress_proxy`, which checks every connection ffmpeg and yt-dlp
make during live capture. Error
messages are fixed strings with no URL, host or IP in them.

`is_home_server(url)` sorts an address the PC owner typed into "on the home
network" or "public", so a caller can allow the first without the public check.

`cross_origin_headers` and `referer_origin` limit what a request tells
another host about the page it came from. `split_proxy_signin` takes the
sign-in off a proxy address; it is here, below `db/`, because the copies
taken before an upgrade keep a proxy's address without it.

Standard library only, so `sources/` can import it without pulling in the
service layer.
"""
import ipaddress
import socket
import threading
from urllib.parse import urlsplit

NOT_PUBLIC = "The address is not a public web address."
BAD_URL = "The address must be a valid http:// or https:// URL."
RESOLVE_FAILED = "The address could not be resolved."
NOT_A_SERVER = "No server can have that address. Use localhost or the server's own IP address."
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_SIXTOFOUR = ipaddress.ip_network("2002::/16")
_SITE_LOCAL = ipaddress.ip_network("fec0::/10")
# Where a server on this PC or the home network can be. 100.64/10 is what home VPNs
# (Tailscale) hand out.
_PRIVATE_NETWORKS = tuple(map(ipaddress.ip_network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
    "::1/128", "fc00::/7")))


# This home's own public addresses (set_home_addresses). A router that serves
# its admin page to hairpin traffic would hand that page to a fetch of the
# home's WAN address, so these are refused like private ones.
_home_networks: tuple = ()
# Cleared while the first lookup of those addresses is running, so a fetch made
# in the first seconds after start waits for them instead of going out unchecked.
_home_known = threading.Event()
_home_known.set()
HOME_WAIT_SECONDS = 25.0   # the first lookup: IP check 10 s, name 5 s, own name 5 s


def expect_home_addresses() -> None:
    """Makes fetches wait (up to HOME_WAIT_SECONDS) until the next
    set_home_addresses or home_lookup_done."""
    _home_known.clear()


def home_lookup_done() -> None:
    """Releases waiting fetches, also when the lookup found nothing."""
    _home_known.set()


def set_home_addresses(addresses, exact=()) -> None:
    """Replaces the home's own public addresses. An IPv6 address in
    `addresses` stands for its /64, which is the home network, so other
    devices there are refused too; one in `exact` stands only for itself, for
    an address that may be a CDN's, shared with other sites. Non-global
    addresses are ignored: they are refused anyway."""
    global _home_networks
    networks = set()
    for addr, whole_v6_net in [(a, True) for a in addresses] + [(a, False) for a in exact]:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if ip.is_global:
            bits = 32 if ip.version == 4 else (64 if whole_v6_net else 128)
            networks.add(ipaddress.ip_network(f"{ip}/{bits}", strict=False))
    _home_networks = tuple(networks)
    _home_known.set()


class UnsafeURLError(ValueError):
    """The URL is malformed, not http(s), or points at a non-public host."""


class URLResolveError(OSError):
    """The host did not resolve (an ordinary network failure)."""


def resolve_public(url: str, *, wait_for_home: bool = True) -> str:
    """Validate `url` and return the first resolved (global) address.
    `wait_for_home=False` is for the home address lookup's own fetch, which
    would otherwise wait for itself."""
    if wait_for_home:
        _home_known.wait(HOME_WAIT_SECONDS)
    if not isinstance(url, str):
        raise UnsafeURLError(BAD_URL)
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise UnsafeURLError(BAD_URL) from None
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise UnsafeURLError(BAD_URL)
    try:
        infos = socket.getaddrinfo(host, port or (443 if parts.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except (UnicodeError, OSError):
        raise URLResolveError(RESOLVE_FAILED) from None
    if not infos:
        raise URLResolveError(RESOLVE_FAILED)
    pinned = None
    for info in infos:
        raw_ip = str(info[4][0]).split("%")[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            raise UnsafeURLError(NOT_PUBLIC) from None
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        # Python reports both tunnel prefixes as global, yet they reach
        # arbitrary IPv4 hosts (including private ones) through a gateway; it
        # also reports most multicast ranges, the deprecated IPv4-compatible
        # ::/96 (inside reserved ::/8, so ::7f00:1 names 127.0.0.1 on a stack
        # that still maps it) and deprecated site-local fec0::/10 as global.
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip in _NAT64
                or ip in _SIXTOFOUR or ip in _SITE_LOCAL
                or any(ip in net for net in _home_networks)):
            raise UnsafeURLError(NOT_PUBLIC)
        if pinned is None:
            pinned = raw_ip
    if pinned is None:
        raise URLResolveError(RESOLVE_FAILED)
    return pinned


def is_home_server(url: str) -> bool:
    """Whether a server address is on this PC or the home network: `localhost` or a private
    IP address. Judged from the text alone: a name counts as public whatever it resolves to,
    so no DNS answer can turn one kind into the other, and `resolve_public` then refuses a
    name that leads home. UnsafeURLError for anything but a plain http(s) address, and for
    an IP address that is neither private nor public (0.0.0.0, link-local with its cloud
    metadata, multicast, reserved)."""
    # urlsplit drops tabs and line breaks and other parsers read a backslash as a slash,
    # so with one of them inside, the host judged here need not be the host called.
    if not isinstance(url, str) or any(c <= " " or c in "\\\x7f" or c.isspace() for c in url):
        raise UnsafeURLError(BAD_URL)
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname, parts.port
    except ValueError:
        raise UnsafeURLError(BAD_URL) from None
    if (parts.scheme not in ("http", "https") or not host or "@" in parts.netloc
            or "%" in parts.netloc or parts.query or parts.fragment):
        raise UnsafeURLError(BAD_URL)
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if any(ip in net for net in _PRIVATE_NETWORKS):
        return True
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise UnsafeURLError(NOT_A_SERVER)
    return False


def referer_origin(url: str) -> str:
    """`url` cut to scheme, host and port (no credentials, path, query or
    fragment), or "" when it has no http(s) host."""
    try:
        parts = urlsplit(url or "")
    except ValueError:                              # a malformed host
        return ""
    try:
        port = parts.port
    except ValueError:                              # a malformed port
        port = None
    host = parts.hostname or ""
    if not host or parts.scheme not in ("http", "https"):
        return ""
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}/"


def is_credential_header(name: str) -> bool:
    n = name.lower()
    return n in ("authorization", "proxy-authorization", "cookie") or any(
        k in n for k in ("api-key", "apikey", "token", "secret"))


def cross_origin_headers(headers: dict) -> dict:
    """`headers` for a redirect to another origin: no credential headers
    (Authorization, Cookie, API keys, tokens), and a Referer cut to its origin (dropped when it has none). The
    Referer was chosen for the first URL's host -- often a whole chapter
    URL whose query carries a token -- and a same-site link can redirect to
    a third party."""
    out = {}
    for k, v in headers.items():
        low = k.lower()
        if is_credential_header(low):
            continue
        if low == "referer":
            v = referer_origin(v)
            if not v:
                continue
        out[k] = v
    return out


def split_proxy_signin(url: str) -> tuple[str, str | None, str | None]:
    """(address without the sign-in, user, password) of a proxy URL. The
    user and password are the raw userinfo halves (percent-encoding kept);
    a half that is not there is None, an empty password after the colon is
    ""."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url, None, None
    userinfo, hostport = parts.netloc.rsplit("@", 1)
    user, sep, password = userinfo.partition(":")
    address = f"{parts.scheme}://{hostport}{parts.path}"
    return address, user or None, password if sep else None
