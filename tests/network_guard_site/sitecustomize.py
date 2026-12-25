"""Start-up hook that makes every Python process of a smoke run loopback-only (tests/network_guard.py).

Only test launchers put this folder on PYTHONPATH (tools/smoke_test.py), so the app's own start never loads it.
Loaded by path because this runs before the repo is on sys.path.
"""
import importlib.util
import os

_spec = importlib.util.spec_from_file_location(
    "baihe_network_guard", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "network_guard.py"))
_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_guard)
_guard.install_for_process()
