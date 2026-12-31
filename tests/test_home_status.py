"""services/home_status_service.py and its two routes: the heavy-job line and the listed services, up or down."""
import socket

import pytest
from fastapi.testclient import TestClient

from lib import heavy_line
from lib.errors import InvalidInputError
from services import home_status_service as svc


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv(heavy_line.FOLDER_ENV, str(tmp_path))
    monkeypatch.setattr(svc, "_cache", (0.0, None, None))
    return str(tmp_path)


def _listener():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock, sock.getsockname()[1]


def test_status_shows_the_line_and_each_service(isolated_db, folder):
    sock, port = _listener()
    try:
        heavy_line.try_take(folder, "test-run", 8 * 1024)
        svc.set_services([{"name": "Media", "port": port}, {"name": "Gone", "port": 1}])
        out = svc.snapshot()
    finally:
        sock.close()
    assert out["heavy_job"]["name"] == "test-run" and out["heavy_job"]["need_gb"] == 8.0
    assert {s["name"]: s["up"] for s in out["services"]} == {"Media": True, "Gone": False}
    assert all("port" not in s for s in out["services"])


def test_free_line_is_none(isolated_db, folder):
    assert svc.snapshot() == {"heavy_job": None, "services": []}


def test_a_reading_is_reused_for_a_few_seconds(isolated_db, folder, monkeypatch):
    svc.set_services([{"name": "Media", "port": 1}])
    calls = []
    monkeypatch.setattr(svc, "_port_open", lambda port: calls.append(port) or False)
    svc.snapshot()
    svc.snapshot()
    assert calls == [1]


@pytest.mark.parametrize("items", [[{"name": "", "port": 80}], [{"name": "x", "port": 0}],
                                   [{"name": "x", "port": 70000}], [{"name": "x", "port": True}],
                                   [{"name": "s%d" % i, "port": 80} for i in range(13)]])
def test_a_bad_list_is_refused_whole(isolated_db, items):
    svc.set_services([{"name": "kept", "port": 81}])
    with pytest.raises(InvalidInputError):
        svc.set_services(items)
    assert svc.get_services() == [{"name": "kept", "port": 81}]


def test_routes(isolated_db, folder):
    from api.api_config import ApiSettings
    from api.server import create_app
    client = TestClient(create_app(ApiSettings(serve_frontend=False)), base_url="http://127.0.0.1:8600",
                        client=("127.0.0.1", 5000))
    r = client.put("/api/diagnostics/home-services", json={"services": [{"name": "Media", "port": 1}]})
    assert r.status_code == 200 and r.json()["services"] == [{"name": "Media", "port": 1}]
    assert client.get("/api/diagnostics/home-services").json()["services"] == [{"name": "Media", "port": 1}]
    got = client.get("/api/diagnostics/resources").json()
    assert got["heavy_job"] is None and got["services"] == [{"name": "Media", "up": False}]
    assert client.put("/api/diagnostics/home-services", json={"services": [{"name": "x", "port": 0}]}).status_code == 422


def test_damaged_line_file_keeps_the_services_list(isolated_db, folder):
    import json
    import os
    (os.path.join(folder, heavy_line.LINE_FILE) and open(os.path.join(folder, heavy_line.LINE_FILE), "w")).write(
        json.dumps({"name": "x", "need_mb": "lots", "since": 1, "processes": [{"pid": os.getpid(), "token": None}]}))
    svc.set_services([{"name": "Media", "port": 1}])
    out = svc.snapshot()
    assert out["heavy_job"] is None and out["services"] == [{"name": "Media", "up": False}]


def test_a_path_as_the_job_label_is_not_sent(isolated_db, folder):
    heavy_line.try_take(folder, "C:/Users/someone/run", 1024)
    assert svc.snapshot()["heavy_job"]["name"] == "A heavy job"
