"""/api/quick-read-cache: PC only, no confirmation, clears all pages or those older than N days."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from api.api_config import ApiSettings
from api.server import create_app
from services import quick_read_cache
from tests.api_helpers import loopback_client

BASE = "/api/data-usage/quick-read-cache"


def test_the_pc_sees_the_meter_and_clears_without_confirming(isolated_db):
    quick_read_cache.put("a", {"page": 1}, labels=[quick_read_cache.reader_label(5)])   # a member's page
    quick_read_cache.put("b", {"page": 2})
    client = loopback_client(create_app(ApiSettings(auth_mode="off", serve_frontend=False)))
    assert client.get(BASE).json()["pages"] == 2
    assert client.post(f"{BASE}/clear", json={"older_than_days": 3}).json() == {"cleared_pages": 0}
    assert client.post(f"{BASE}/clear", json={}).json() == {"cleared_pages": 2}
    assert client.post(f"{BASE}/clear", json={"older_than_days": -1}).status_code == 422
    assert client.get(BASE).json()["pages"] == 0


def test_a_remote_caller_is_refused(isolated_db):
    app = create_app(ApiSettings(auth_mode="off", serve_frontend=False))
    remote = TestClient(app, base_url="https://baihe.example.com", raise_server_exceptions=False)
    assert remote.get(BASE).status_code == 403
    assert remote.post(f"{BASE}/clear", json={}).status_code == 403


def test_every_pipeline_path_names_real_code():
    # check_change.py only hints at a PIPELINE_VERSION bump for paths that exist,
    # so a moved module with a stale entry would silently stop being watched.
    import os
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    tracked = subprocess.run(["git", "ls-files", "*.py"], cwd=root, capture_output=True,
                             text=True, check=True).stdout.split()
    for prefix in quick_read_cache.PIPELINE_PATHS:
        assert any(f.startswith(prefix) for f in tracked), prefix
