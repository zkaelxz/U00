"""Start-up hook for every Python process an e2e run starts: loopback-only network, and sqlite waits 30 s, not 5 s, for another writer."""
import importlib.machinery
import importlib.util
import os
import sqlite3
import sys

# The specs seed the library from their own `python -c` processes while the API
# server has the same library.db open. On a busy CI runner a commit can hold the
# write lock past sqlite3's 5 s default, and the seed then fails with "database
# is locked". A caller that passes its own timeout keeps it.
_connect = sqlite3.connect


def _connect_patiently(database, *args, **kwargs):
    if not args:
        kwargs.setdefault("timeout", 30.0)
    return _connect(database, *args, **kwargs)


sqlite3.connect = _connect_patiently

# Browser tests run on shared CI machines and must never reach outside this one:
# the API server, its child processes and the seeding scripts get the same
# loopback-only guard as pytest. Loaded by path because this runs before the
# repo is on sys.path.
_guard_spec = importlib.util.spec_from_file_location(
    "baihe_network_guard",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "tests", "network_guard.py"))
_guard = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(_guard)
_guard.install_for_process()

# This file hides any sitecustomize the Python install has, so that one runs too. samefile, not
# a path compare: this folder reached under another spelling (a link, other letter case) would load this file again.
_here = os.path.dirname(os.path.abspath(__file__))


def _elsewhere(entry):
    try:
        return not os.path.samefile(entry or ".", _here)
    except OSError:
        return True


_spec = importlib.machinery.PathFinder.find_spec("sitecustomize", [p for p in sys.path if _elsewhere(p)])
if _spec and _spec.loader:
    _spec.loader.exec_module(importlib.util.module_from_spec(_spec))
