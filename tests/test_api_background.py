"""API startup hook (api/background.py + create_app lifespan). Everything the
hook would start is faked: no thread, no port."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from api import background
from api.api_config import ApiSettings, load_settings
from api.server import create_app


@pytest.fixture
def fakes(monkeypatch, isolated_db):
    calls = {"scheduler": 0, "page_server": 0}
    from services import page_server
    from services import chapter_check_service

    def sched():
        calls["scheduler"] += 1
    started = {"on": False}

    def serve():
        calls["page_server"] += 1
        started["on"] = True
        return True
    monkeypatch.setattr(chapter_check_service, "ensure_scheduler_started", sched)
    monkeypatch.setattr(page_server, "ensure_server_started", serve)
    monkeypatch.setattr(page_server, "server_running", lambda: started["on"])
    monkeypatch.setattr(background, "_started", None)
    return calls


def test_settings_flag():
    assert ApiSettings().background_services is False
    assert load_settings({}).background_services is True
    assert load_settings({"BAIHE_API_BACKGROUND": "0"}).background_services is False
    with pytest.raises(ValueError):
        load_settings({"BAIHE_API_BACKGROUND": "maybe"})


def test_conftest_keeps_it_off_for_the_module_app():
    import api.server
    assert api.server.app.state.settings.background_services is False


def test_lifespan_off_starts_nothing(fakes):
    with TestClient(create_app(ApiSettings())) as c:
        assert c.get("/api/health").status_code == 200
    assert fakes == {"scheduler": 0, "page_server": 0}


def test_lifespan_hands_the_extension_bridge_the_apps_port(fakes, monkeypatch):
    from services import page_server
    monkeypatch.setattr(page_server, "_app_port", None)
    with TestClient(create_app(ApiSettings(port=8711))):
        pass
    assert page_server._app_port == 8711


def test_lifespan_on_starts_scheduler_not_page_server_by_default(fakes):
    with TestClient(create_app(ApiSettings(background_services=True))) as c:
        assert c.get("/api/health").status_code == 200
    assert fakes == {"scheduler": 1, "page_server": 0}


def test_page_server_only_when_enabled_and_idempotent(fakes):
    from sources import store as src_store
    src_store.set_setting("page_server_enabled", True)
    assert background.start_background_services() == {"chapter_scheduler": True,
                                                       "page_server": True}
    app = create_app(ApiSettings(background_services=True))
    with TestClient(app):
        pass
    with TestClient(app):
        pass
    assert fakes == {"scheduler": 1, "page_server": 1}


def test_failure_does_not_stop_startup(fakes, monkeypatch):
    from services import chapter_check_service

    def boom():
        raise RuntimeError("C:\\Users\\me\\secret sk-ant-xxxxxxxxxxxxxxxxxxxxxxxx")
    monkeypatch.setattr(chapter_check_service, "ensure_scheduler_started", boom)
    with TestClient(create_app(ApiSettings(background_services=True))) as c:
        assert c.get("/api/health").status_code == 200
    assert background._started == {"chapter_scheduler": False, "page_server": False}


def test_startup_runs_the_update_start_steps(fakes, monkeypatch):
    from services import update_service
    ran = []
    monkeypatch.setattr(update_service, "at_start", lambda: ran.append(1))
    background.start_background_services()
    assert ran == [1]


def test_startup_recovers_a_bulk_job_left_mid_apply(fakes, isolated_db):
    did = isolated_db.create_drama(title_en="B")
    bulk_id = isolated_db.create_bulk_job(did, "claude", "m", "applying", [])
    import contextlib
    with contextlib.closing(isolated_db.get_conn()) as conn:   # left by a crash long ago
        conn.execute("UPDATE bulk_jobs SET updated_at = '2000-01-01T00:00:00' WHERE id = ?",
                     (bulk_id,))
        conn.commit()
    background.start_background_services()
    job = isolated_db.get_bulk_job(bulk_id)
    assert job["status"] == "failed" and "stopped while applying" in job["last_error"]


def _until(cond, timeout=5.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_gpu_queue_poller_only_with_background_services_and_stops(fakes, monkeypatch):
    import time

    from jobs import job_runner
    calls = []

    def recheck():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("one failure must not stop the loop")
    monkeypatch.setattr(job_runner, "recheck_gpu_queue", recheck)
    monkeypatch.setattr(background, "GPU_QUEUE_POLL_SECONDS", 0.01)
    with TestClient(create_app(ApiSettings())):
        time.sleep(0.1)
    assert calls == [] and background._gpu_poller is None
    with TestClient(create_app(ApiSettings(background_services=True))):
        assert _until(lambda: len(calls) >= 3)
        thread = background._gpu_poller[0]
        assert background.start_gpu_queue_poller() is False      # one per process
    assert background._gpu_poller is None and not thread.is_alive()
    n = len(calls)
    time.sleep(0.1)
    assert len(calls) == n


def test_each_poll_runs_the_gpu_guard_before_the_queue_recheck(fakes, monkeypatch):
    """A hold that just cleared lets a queued job start on the same poll."""
    from jobs import gpu_guard, job_runner
    order = []

    def tick():
        order.append("guard")
        if order.count("guard") == 1:
            raise RuntimeError("a failing guard must not stop the re-check")
    monkeypatch.setattr(gpu_guard, "tick", tick)
    monkeypatch.setattr(job_runner, "recheck_gpu_queue", lambda: order.append("recheck"))
    monkeypatch.setattr(background, "GPU_QUEUE_POLL_SECONDS", 0.01)
    with TestClient(create_app(ApiSettings(background_services=True))):
        assert _until(lambda: len(order) >= 4)
    assert order[:4] == ["guard", "recheck", "guard", "recheck"]


def _app_log(db_module) -> str:
    import os
    with open(os.path.join(db_module.LIBRARY_DIR, "logs", "app.log"), encoding="utf-8") as fh:
        return fh.read()


def test_the_library_access_check_writes_its_count_to_the_log(isolated_db):
    import db
    background._repair_library_access(str(isolated_db), lambda folder: 3)
    assert "library access check done: 3 files and folders got their inherited access back" in _app_log(db)


def test_a_failed_library_access_check_logs_why(isolated_db):
    import db

    def refuse(folder):
        raise OSError("refused")
    background._repair_library_access(str(isolated_db), refuse)
    assert "library file access was not repaired: refused" in _app_log(db)


def test_the_start_line_names_the_updated_program_files(fakes, monkeypatch):
    import db
    import portable
    monkeypatch.setattr(portable, "app_update_version", lambda: "9.9.9")
    monkeypatch.setattr(portable, "installed_app_version", lambda: "9.0.0")
    with TestClient(create_app(ApiSettings(background_services=True))):
        pass
    assert "Baihe 9.9.9 started" in _app_log(db)
