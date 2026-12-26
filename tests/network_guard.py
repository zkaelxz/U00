"""Loopback-only network guard for test runs: pytest, the browser-test server and the smoke test's app.

Standard library only, so a start-up hook can load it by path before the repo is importable.
"""
import ipaddress
import socket
import sys

LOOPBACK_HOSTS = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback", ""})
REFUSED_MARKER = "network guard refused"


def is_loopback_literal(host) -> bool:
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


def is_ip_literal(host) -> bool:
    try:
        ipaddress.ip_address(str(host).split("%")[0])
    except ValueError:
        return False
    return True


def _remote_name(host):
    """The name if looking it up would need DNS, else None. An IP literal needs no
    lookup; the connect check below decides whether that address may be reached."""
    name = host.decode("ascii", "replace") if isinstance(host, bytes) else host
    if name is None or str(name).lower() in LOOPBACK_HOSTS or is_ip_literal(name):
        return None
    return str(name)


def _remote_host(address):
    if (isinstance(address, tuple) and address and isinstance(address[0], str)
            and not is_loopback_literal(address[0]) and address[0].lower() not in LOOPBACK_HOSTS):
        return address[0]
    return None


def _refused_connection(host):
    return ConnectionRefusedError(f"{REFUSED_MARKER}: only loopback is reachable here, not {host}")


def install(on_refused=None, connect_error=_refused_connection):
    """Refuses every lookup of a non-loopback name and every connect to a non-loopback
    address in this process; returns a function that undoes it.

    A refused lookup fails as an offline machine's would (unresolvable name), which the
    app already handles. `on_refused(kind, host)` hears each refusal ("lookup" or
    "connect"), because code under test often swallows the error; `connect_error(host)`
    builds what a refused connect raises."""
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def getaddrinfo(host, *args, **kwargs):
        name = _remote_name(host)
        if name is not None:
            if on_refused:
                on_refused("lookup", name)
            raise socket.gaierror(socket.EAI_NONAME, f"{REFUSED_MARKER}: no DNS here")
        return real_getaddrinfo(host, *args, **kwargs)

    def refuse_remote(address):
        host = _remote_host(address)
        if host is not None:
            if on_refused:
                on_refused("connect", host)
            raise connect_error(host)

    def connect(self, address):
        refuse_remote(address)
        return real_connect(self, address)

    def connect_ex(self, address):
        refuse_remote(address)
        return real_connect_ex(self, address)

    getaddrinfo.loopback_only = True
    socket.getaddrinfo = getaddrinfo
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex

    def undo():
        socket.getaddrinfo = real_getaddrinfo
        socket.socket.connect = real_connect
        socket.socket.connect_ex = real_connect_ex
    return undo


def is_installed() -> bool:
    return getattr(socket.getaddrinfo, "loopback_only", False)


def install_for_process():
    """For a whole test process (a launcher or start-up hook): each refusal is also
    written to stderr, so the run's log shows anything that tried to go out even when
    the app swallowed the error. A second call (the e2e start-up hook, then the
    launcher) changes nothing, so each refusal is reported once."""
    if is_installed():
        return None

    def report(kind, host):
        print(f"{REFUSED_MARKER}: {kind} {host}", file=sys.stderr, flush=True)
    return install(report)
