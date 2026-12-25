"""The loopback-only guard that keeps pytest, the browser-test server and the smoke test's app off other hosts."""
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests import network_guard

ROOT = Path(__file__).resolve().parent.parent
# Reserved names and documentation addresses: never a real host, so a guard that
# failed to load could not reach anyone either.
OUTSIDE_NAME = "alpha.invalid"
OUTSIDE_ADDRESS = "192.0.2.10"


@pytest.fixture
def loopback_listener():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        yield server.getsockname()


def test_refuses_outside_hosts_and_reports_them():
    refused = []
    undo = network_guard.install(lambda kind, host: refused.append((kind, host)))
    try:
        with pytest.raises(socket.gaierror):
            socket.getaddrinfo(OUTSIDE_NAME, 443)
        with socket.socket() as sock, pytest.raises(ConnectionRefusedError, match=network_guard.REFUSED_MARKER):
            sock.connect((OUTSIDE_ADDRESS, 443))
        with socket.socket() as sock, pytest.raises(ConnectionRefusedError):
            sock.connect_ex((OUTSIDE_ADDRESS, 443))
    finally:
        undo()
    assert refused == [("lookup", OUTSIDE_NAME), ("connect", OUTSIDE_ADDRESS), ("connect", OUTSIDE_ADDRESS)]


def test_allows_loopback(loopback_listener):
    refused = []
    undo = network_guard.install(lambda kind, host: refused.append((kind, host)))
    try:
        assert socket.getaddrinfo("127.0.0.1", loopback_listener[1])
        assert socket.getaddrinfo("localhost", loopback_listener[1])
        with socket.socket() as sock:
            sock.connect(loopback_listener)
        with socket.socket() as sock:
            assert sock.connect_ex(loopback_listener) == 0
    finally:
        undo()
    assert refused == []


def test_undo_puts_back_what_was_there():
    before = (socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex)
    network_guard.install()()
    assert (socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex) == before


_CHILD = f"""
import socket
listener = socket.socket(); listener.bind(("127.0.0.1", 0)); listener.listen(1)
with socket.socket() as sock:
    sock.connect(listener.getsockname())
print("loopback ok")
try:
    socket.getaddrinfo({OUTSIDE_NAME!r}, 443)
except OSError:
    pass
with socket.socket() as sock:
    sock.settimeout(2)
    try:
        sock.connect(({OUTSIDE_ADDRESS!r}, 443))
    except OSError:
        pass
"""


@pytest.mark.parametrize("hook_dir", ["tests/network_guard_site", "frontend/e2e/python-site"])
def test_start_up_hooks_guard_every_python_process(hook_dir, tmp_path):
    """The smoke test's server and the browser tests' Python processes load these
    hooks through PYTHONPATH; a child started that way is loopback-only from its
    first line and says on stderr what it refused."""
    env = {**os.environ, "PYTHONPATH": str(ROOT / hook_dir)}
    done = subprocess.run([sys.executable, "-c", _CHILD], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "loopback ok" in done.stdout
    refused = [line for line in done.stderr.splitlines() if network_guard.REFUSED_MARKER in line]
    assert refused == [f"{network_guard.REFUSED_MARKER}: lookup {OUTSIDE_NAME}",
                       f"{network_guard.REFUSED_MARKER}: connect {OUTSIDE_ADDRESS}"]
