"""Developer Mode and Quick read keep switches (services/developer_mode_service.py, /api/developer-mode)."""
import db
from engine_backends import echo, engine_registry
from services import developer_mode_service as svc


def test_off_by_default_and_stored_under_the_key_older_libraries_use(isolated_db):
    assert svc.developer_mode_enabled() is False
    isolated_db.set_app_setting("assistant.developer_mode", True)
    assert svc.get_settings() == {"developer_mode": True, "quick_read_keep_pages": False,
                                  "live_keep_captions": False}


def test_route_round_trips_both_switches_and_syncs_the_echo_engine(client):
    try:
        out = client.post("/api/developer-mode", json={"developer_mode": True, "quick_read_keep_pages": True})
        assert out.status_code == 200
        assert out.json() == {"developer_mode": True, "quick_read_keep_pages": True,
                               "live_keep_captions": False}
        assert client.get("/api/developer-mode").json()["developer_mode"] is True
        assert echo.ENGINE_ID in engine_registry.ENGINES
        client.post("/api/developer-mode", json={"developer_mode": False})
        assert echo.ENGINE_ID not in engine_registry.ENGINES
        assert db.get_app_setting("quick_read_keep_pages") is True
    finally:
        echo.set_enabled(False)


def test_route_refuses_unknown_and_non_boolean_values(client):
    assert client.post("/api/developer-mode", json={"engine": "claude"}).status_code == 422
    assert client.post("/api/developer-mode", json={"developer_mode": "yes"}).status_code == 422
    assert svc.developer_mode_enabled() is False
