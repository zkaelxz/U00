"""Diagnostics gaps routes (API batch 1, Streamlit retirement M1) over
services/diagnostics_gaps_service.py. Every check that could reach pip,
Hugging Face, ffmpeg or the library is faked; no network, no install."""
import json

import threading

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
from jobs import job_launch
import db
import dependency_updates
import diagnostics
import diagnostics_report
import diagnostics_torch
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service
from services import diagnostics_gaps_service as svc
from services import diagnostics_packages_service as packages_svc
from services import diagnostics_gpu_torch_service as torch_svc
from services import diagnostics_installs_service as installs
from services import settings_service
from tests.api_helpers import session_headers
from tests.job_helpers import wait_for_job

SECRET = "sk-ant-api03-SECRETSECRETSECRET123456"
HF_TOKEN = "hf_AbCdEfGhIjKlMnOpQrStUvWxYz0123"
ABS_PATH = "/home/someone/private/library/drama.mp4"
DIRTY = f"failed with {SECRET} token {HF_TOKEN} at {ABS_PATH}"
REMOTE = "https://baihe.example.com"
RUNNING = {"on": False}   # what the faked "any job running here or elsewhere" check answers


def _install_result(client):
    """Waits for the install job to end, then reads the install state."""
    wait_for_job(installs.DEPENDENCY_JOB_ID)
    return _clean(client.get("/api/diagnostics/dependency-install"))


def _clean(r):
    for bad in (SECRET, HF_TOKEN, ABS_PATH, "/home/someone", db.LIBRARY_DIR):
        assert bad not in r.text, bad
    return r.json()


_real_check_browser = diagnostics.check_browser


@pytest.fixture
def fakes(isolated_db, monkeypatch):
    """Everything the service reaches outside the process, faked dirty."""
    monkeypatch.setattr(diagnostics, "check_python_version",
                        lambda: {"version": "3.11.0", "ok": True, "path": ABS_PATH})
    monkeypatch.setattr(diagnostics, "check_ffmpeg",
                        lambda: {"found": True, "version": f"ffmpeg 6 {ABS_PATH}", "path": ABS_PATH})
    monkeypatch.setattr(diagnostics, "check_js_runtime",
                        lambda: {"found": True, "name": "deno", "path": ABS_PATH})
    monkeypatch.setattr(diagnostics, "check_browser",
                        lambda: {"found": True, "name": "Chrome", "path": ABS_PATH})
    monkeypatch.setattr(diagnostics_torch, "check_cuda_isolated",
                        lambda wait=True: {"torch_installed": False, "cuda_available": None})
    monkeypatch.setattr(diagnostics, "scan_hf_cache", lambda *a, **k: [
        {"repo_id": "org/model", "repo_type": "model", "revision": "abc123",
         "size_bytes": 10, "path": ABS_PATH}])
    monkeypatch.setattr(diagnostics, "scan_model_folder", lambda kind, *a, **k: [
        {"name": f"{kind}.bin", "size_bytes": 3, "path": ABS_PATH}])
    monkeypatch.setattr(settings_service, "resolve_key",
                        lambda name, env_path=None: HF_TOKEN if name == "hf_token" else None)
    monkeypatch.setattr(diagnostics, "check_dependency", lambda name: True)
    monkeypatch.setattr(settings_service, "get_settings_overview", lambda env_path=None: {
        "endpoints": {"ollama_url": "http://192.0.2.5:11434"}, "preferences": {"folder": ABS_PATH},
        "choices": {}})
    monkeypatch.setattr(diagnostics_report, "check_pyannote_gated_access", lambda token, api=None: [
        {"model": "pyannote/speaker-diarization-3.1", "accessible": True, "status": "ok", "error": DIRTY}])
    monkeypatch.setattr(svc, "_hf_hub_importable", lambda: True)  # the check runs even without the hub installed
    monkeypatch.setattr(background_jobs, "list_all_jobs", lambda: {
        "emotion_999999": {"status": "error", "message": DIRTY, "error": DIRTY,
                           "description": DIRTY, "started_at": 10.0, "finished_at": 12.5},
        "custom_job": {"status": "done", "message": "ok", "started_at": 1.0,
                       "finished_at": 2.0}})
    from services import library_admin_service
    RUNNING["on"] = False
    monkeypatch.setattr(library_admin_service, "any_job_running", lambda: RUNNING["on"])
    import applog
    monkeypatch.setattr(applog, "tail", lambda n: [f"INFO line {i}" for i in range(n - 1)]
                        + [f"ERROR {DIRTY}"])
    monkeypatch.setattr(svc, "build_support_report", lambda recent_error_lines=20:
                        diagnostics_report.redact_for_support(f"Report\nERROR {DIRTY}"))
    calls = []

    def fake_stream(cmd, timeout, cwd=None, env=None, cancel=None, **_kw):
        calls.append(("pip", cmd))
        yield {"line": DIRTY}
        yield {"returncode": 0, "timed_out": False}

    monkeypatch.setattr(packages_svc, "stream_tree", fake_stream)
    monkeypatch.setattr(diagnostics_torch, "nvidia_driver_info",
                        lambda: {"gpu_name": "NVIDIA GeForce RTX 3080 Ti", "driver_version": "580.97"})
    monkeypatch.setattr(torch_svc, "verify_torch", lambda blocking=True, cancel=None: {
        "torch": "2.11.0+cu128", "torchvision": "0.26.0+cu128", "torchaudio": "2.11.0+cu128",
        "cuda_build": "12.8", "cuda_available": True, "device": "RTX", "error": None})
    monkeypatch.setattr(db, "reset_library", lambda: calls.append(("reset",)))
    monkeypatch.setattr(background_jobs, "clear_all_jobs", lambda: calls.append(("clear",)))
    import install_plan
    monkeypatch.setattr(install_plan, "run_dry_run", lambda keys, specs=None: ({"install": []}, None))
    monkeypatch.setattr(install_plan, "torch_setup_blocks", lambda variant, **k: [])
    monkeypatch.setattr(installs, "_writable", lambda folder: True)
    # The test process itself has numpy and the like loaded, which on Windows reads as
    # "in use, restart first"; and the real GPU, not the faked RTX card, picks the variant.
    monkeypatch.setattr(install_plan, "loaded_now", lambda names, *a, **k: [])
    monkeypatch.setattr(diagnostics_torch, "compute_capabilities", lambda: [8.6])
    background_jobs.clear_job(installs.DEPENDENCY_JOB_ID)
    installs._DEPENDENCY.update(kind=None, package=None, last=None)
    yield calls
    background_jobs.clear_job(installs.DEPENDENCY_JOB_ID)


@pytest.fixture
def client(fakes):
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False)


@pytest.mark.parametrize("installed", [True, False])
def test_setup_checks_report_the_playwright_package(client, monkeypatch, installed):
    # Through the real check_browser so a dropped key can't hide behind a fake.
    from sources import browser_support
    from sources import page_fetch_browser
    monkeypatch.setattr(diagnostics, "check_browser", _real_check_browser)
    monkeypatch.setattr(page_fetch_browser, "browser_status", lambda: {"found": True, "name": "Chrome"})
    monkeypatch.setattr(browser_support, "package_installed", lambda: installed)
    b = _clean(client.get("/api/diagnostics/setup-checks"))
    assert b["browser"]["package"] is installed


def test_reads(client):
    b = _clean(client.get("/api/diagnostics/setup-checks"))
    assert b["python"] == {"version": "3.11.0", "ok": True}
    assert b["ffmpeg"]["found"] is True and b["js_runtime"] == {"found": True, "name": "deno"}
    assert b["browser"] == {"found": True, "name": "Chrome", "package": False, "needed": False}
    assert "path" not in json.dumps(b)
    m = _clean(client.get("/api/diagnostics/model-cache"))
    assert m["hf_total_bytes"] == 10
    assert "piper_voices" not in m and "piper_total_bytes" not in m
    assert m["model_files"] == [
        {"folder": "torch", "name": "torch.bin", "size_bytes": 3},
        {"folder": "audio_separator", "name": "audio_separator.bin", "size_bytes": 3}]
    assert m["model_files_total_bytes"] == 6
    p = _clean(client.get("/api/diagnostics/pyannote"))
    assert p["hf_token_configured"] is True and p["models"] is None
    p = _clean(client.get("/api/diagnostics/pyannote?check_access=true"))
    assert p["models"] == [{"model": "pyannote/speaker-diarization-3.1", "accessible": True, "status": "ok"}]
    assert p["ready"] is True
    assert client.get("/api/diagnostics/job-history").status_code == 404
    lg = _clean(client.get("/api/diagnostics/log?n=5&keyword=ERROR"))
    assert len(lg["lines"]) == 1 and lg["lines"][0].startswith("ERROR")
    assert len(_clean(client.get("/api/diagnostics/log"))["lines"]) == svc.LOG_TAIL_DEFAULT
    rep = _clean(client.get("/api/diagnostics/support-report"))
    assert rep["report"].startswith("Report")


def test_support_bundle_is_a_scrubbed_zip(client, monkeypatch):
    import io
    import os
    import zipfile
    import diagnostics_torch
    monkeypatch.setattr(diagnostics_torch, "with_driver_vram_used", lambda gpu: {**gpu, "vram_used_gb": None})
    log_dir = os.path.join(db.LIBRARY_DIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, "app.log"), "w", encoding="utf-8") as f:
        f.write(f"ERROR {DIRTY} for alex.example@example.com\n")
    url = "/api/diagnostics/support-bundle"
    assert client.get(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get(url, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert svc._BUNDLE_LOCK.acquire(blocking=False)
    try:
        busy = client.get(url)
    finally:
        svc._BUNDLE_LOCK.release()
    assert busy.status_code == 409 and "already being made" in busy.text
    r = client.get(url, headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"].startswith('attachment; filename="baihe-logs-')
    assert r.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        text = "\n".join(zf.read(n).decode("utf-8") for n in zf.namelist())
    assert "[EMAIL]" in text and '"ollama_url": true' in text
    for bad in (SECRET, HF_TOKEN, ABS_PATH, "/home/someone", db.LIBRARY_DIR, "alex.example",
                "192.0.2.5"):
        assert bad not in text, bad


def test_install_presets(client):
    b = _clean(client.get("/api/diagnostics/install-presets"))
    ids = [t["id"] for t in b["tasks"]]
    assert "transcribe" in ids and "scanlate" in ids
    cv2 = b["packages"]["cv2"]
    assert cv2["dist"] == "opencv-python" and cv2["installed"] is True   # fakes: all installed
    assert cv2["source_url"] == "https://pypi.org/project/opencv-python/"
    assert b["packages"]["lightnovel-crawler"]["not_offered_reason"]


def test_install_failure_hint(client, monkeypatch):
    def fake_stream(cmd, timeout, cancel=None, **_kw):
        yield {"line": "ERROR: [Errno 13] Permission denied: "
                       "'C:\\users\\x\\appdata\\local\\pip\\cache\\wheels\\a.whl'"}
        yield {"returncode": 1, "timed_out": False, "cancelled": False}
    monkeypatch.setattr(packages_svc, "stream_tree", fake_stream)
    client.post("/api/diagnostics/dependencies/jieba/install", json={"confirm": True})
    b = _install_result(client)
    assert b["result"]["ok"] is False and "pip\\cache" in b["result"]["hint"]
    assert b["job"]["status"] == "error"


def test_log_bounds_422(client):
    assert client.get("/api/diagnostics/log?n=201").status_code == 422
    assert client.get("/api/diagnostics/log?n=-1").status_code == 422
    assert client.get("/api/diagnostics/log?keyword=" + "a" * 101).status_code == 422


def test_install_and_upgrade_run_as_jobs(client, fakes):
    r = client.post("/api/diagnostics/dependencies/pydub/install", json={"confirm": True})
    assert r.status_code == 200 and r.json() == {"job_id": "dependency_install", "started": True}
    b = _install_result(client)
    assert b["kind"] == "package" and b["package"] == "pydub"
    assert b["result"]["ok"] is True and b["result"]["package"] == "pydub"
    assert b["job"]["status"] == "done" and not job_launch.exclusive_active()
    r = client.post("/api/diagnostics/dependencies/pydub/upgrade", json={"confirm": True})
    assert r.status_code == 200 and r.json() == {"job_id": "dependency_install", "started": True}
    b = _install_result(client)
    assert b["kind"] == "upgrade" and b["package"] == "pydub"
    assert b["result"]["ok"] is True and DIRTY not in str(b["result"]["output_tail"])
    assert len(fakes) == 2


def test_install_state_reads_while_and_after_an_outdated_upgrade_runs(client, fakes, monkeypatch):
    release = threading.Event()

    def fake_upgrade(arg, specs):
        release.wait(10)
        return {"package": "yt-dlp", "ok": True, "output_tail": [], "hint": None}
    monkeypatch.setattr(installs, "_upgrade_outdated", fake_upgrade)
    assert installs._start_install_job(
        "upgrade_outdated", "yt-dlp", "Updating 1 packages", "yt-dlp", ["yt-dlp==2"])["started"]
    during = client.get("/api/diagnostics/dependency-install")
    assert during.status_code == 200 and during.json()["kind"] == "upgrade_outdated"
    release.set()
    b = _install_result(client)
    assert b["kind"] == "upgrade_outdated" and b["result"]["ok"] is True


def test_install_state_before_any_install(client):
    b = _clean(client.get("/api/diagnostics/dependency-install"))
    assert b["result"] is None and b["job"] is None and b["job_id"] == "dependency_install"


def test_install_takes_only_the_risks_the_owner_was_shown(client, fakes, monkeypatch):
    import install_plan
    import pending_install
    risk = "numpy 9.0 -> 8.0 is a downgrade of a package Baihe itself needs."
    monkeypatch.setattr(install_plan, "run_dry_run", lambda keys, specs=None: (
        {"install": [{"metadata": {"name": "numpy", "version": "8.0"}}]}, None))
    monkeypatch.setattr(pending_install, "snapshot", lambda: {"numpy": "9.0"})
    monkeypatch.setattr(install_plan, "app_required_names", lambda: {"numpy"})
    url = "/api/diagnostics/dependencies/pydub/install"
    for body in ({"confirm": True, "accept_risk": True, "accepted_risks": ["x" * 501]},
                 {"confirm": True, "accept_risk": True, "accepted_risks": ["x"] * 21},
                 {"confirm": True, "accept_risk": True, "accepted_risks": [1]}):
        assert client.post(url, json=body).status_code == 422
    r = client.post(url, json={"confirm": True, "accept_risk": True})
    assert r.status_code == 409 and "numpy 9.0" in r.text
    assert fakes == []
    r = client.post(url, json={"confirm": True, "accept_risk": True, "accepted_risks": [risk]})
    assert r.status_code == 200 and r.json()["started"] is True
    assert _install_result(client)["result"]["ok"] is True


def test_upgrade_previews_then_needs_the_shown_risks(client, fakes, monkeypatch):
    import install_plan
    import pending_install
    monkeypatch.setattr(dependency_updates, "pypi_release_versions", lambda dist: ["1.0.0", "2.0.0"])
    monkeypatch.setattr(diagnostics, "get_installed_version", lambda d: "1.0.0")
    packages_svc._UPDATES.update(checked_at=None, packages={})
    assert client.post("/api/diagnostics/package-updates/check", json={}).status_code == 200
    risk = "numpy 9.0 -> 8.0 is a downgrade of a package Baihe itself needs."
    asked = []
    monkeypatch.setattr(install_plan, "run_dry_run", lambda keys, specs=None: asked.append(specs) or (
        {"install": [{"metadata": {"name": "numpy", "version": "8.0"}}]}, None))
    monkeypatch.setattr(pending_install, "snapshot", lambda: {"numpy": "9.0"})
    monkeypatch.setattr(install_plan, "app_required_names", lambda: {"numpy"})
    url = "/api/diagnostics/dependencies/pydub/upgrade"
    plan = _clean(client.post(url + "/plan", json={"target": "2.0.0"}))
    assert plan["needs_confirm"] == [risk] and asked == [["pydub==2.0.0"]]
    assert client.post(url + "/plan", json={"target": "1.5.0"}).status_code == 409
    r = client.post(url, json={"confirm": True, "target": "2.0.0", "accept_risk": True})
    assert r.status_code == 409 and "numpy 9.0" in r.text and fakes == []
    r = client.post(url, json={"confirm": True, "target": "2.0.0", "accept_risk": True,
                               "accepted_risks": [risk]})
    assert r.status_code == 200 and r.json()["started"] is True
    assert _install_result(client)["result"]["ok"] is True
    assert "pydub==2.0.0" in fakes[0][1]
    packages_svc._UPDATES.update(checked_at=None, packages={})


def test_install_refusals(client, fakes, monkeypatch):
    url = "/api/diagnostics/dependencies/pydub/install"
    for body in ({}, {"confirm": False}, {"confirm": "yes"}, {"confirm": 1}):
        assert client.post(url, json=body).status_code == 422, body
    assert client.post(url, json={"confirm": True, "extra": 1}).status_code == 422
    r = client.post("/api/diagnostics/dependencies/fastapi/install", json={"confirm": True})
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert client.post("/api/diagnostics/dependencies/evil;rm/install",
                       json={"confirm": True}).status_code in (404, 422)
    assert client.post("/api/diagnostics/dependencies/-e/install",
                       json={"confirm": True}).status_code == 422
    RUNNING["on"] = True
    r = client.post(url, json={"confirm": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    assert fakes == []


def test_reset_library(client, fakes, monkeypatch):
    url = "/api/diagnostics/reset-library"
    for body in ({"confirm": True}, {"confirm": True, "confirm_text": "reset"},
                 {"confirm": False, "confirm_text": "RESET"}, {"confirm_text": "RESET"}):
        assert client.post(url, json=body).status_code == 422, body
    RUNNING["on"] = True
    assert client.post(url, json={"confirm": True, "confirm_text": "RESET"}).status_code == 409
    assert fakes == []
    RUNNING["on"] = False
    r = client.post(url, json={"confirm": True, "confirm_text": "RESET"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert fakes == [("reset",), ("clear",)]


def _admin_session():
    u = auth_service.grant_admin_local("admin@example.com")
    return auth_service.create_session(u["id"])


READS = ("/api/diagnostics/setup-checks", "/api/diagnostics/model-cache",
         "/api/diagnostics/pyannote",
         "/api/diagnostics/log", "/api/diagnostics/support-report",
         "/api/diagnostics/support-bundle",
         "/api/diagnostics/install-presets", "/api/diagnostics/gpu-torch",
         "/api/diagnostics/dependency-install")
WRITES = (("/api/diagnostics/dependencies/pydub/install", {"confirm": True}),
          ("/api/diagnostics/gpu-torch/setup", {"confirm": True, "variant": "cu128"}),
          ("/api/diagnostics/dependencies/pydub/upgrade", {"confirm": True}),
          ("/api/diagnostics/reset-library", {"confirm": True, "confirm_text": "RESET"}))


def test_gpu_torch_status_and_setup(client, fakes):
    b = _clean(client.get("/api/diagnostics/gpu-torch"))
    assert b["nvidia"]["found"] is True and b["nvidia"]["status"] == "ok"
    assert b["recommended"]["variant"] == "cu128" and b["probe"] is None
    assert b["recommended"]["index_url"] == "https://download.pytorch.org/whl/cu128"
    assert _clean(client.get("/api/diagnostics/gpu-torch?probe=true"))["probe"] is None
    assert _clean(client.post("/api/diagnostics/gpu-torch/check", json={}))["probe"]["cuda_available"]
    RUNNING["on"] = True        # the CUDA check takes VRAM: not while a job runs
    assert client.post("/api/diagnostics/gpu-torch/check", json={}).status_code == 409
    RUNNING["on"] = False
    r = client.post("/api/diagnostics/gpu-torch/setup", json={"confirm": True})
    assert r.status_code == 200 and r.json()["started"] is True
    state = _install_result(client)
    out = state["result"]
    assert state["kind"] == "gpu_torch" and out["ok"] is True and out["variant"] == "cu128"
    assert out["verify"]["torch"] == "2.11.0+cu128"
    assert len(fakes) == 2        # force-reinstall --no-deps, then the deps pass


def test_gpu_torch_setup_refusals(client, fakes):
    url = "/api/diagnostics/gpu-torch/setup"
    for body in ({}, {"confirm": False}, {"confirm": True, "variant": "cu130"},
                 {"confirm": True, "index_url": "https://evil.example/simple"},
                 {"confirm": True, "variant": "cu128", "version": "2.14.0"}):
        assert client.post(url, json=body).status_code == 422, body
    RUNNING["on"] = True
    assert client.post(url, json={"confirm": True}).status_code == 409
    assert fakes == []


def test_auth_on_reads_need_admin(fakes):
    c = TestClient(create_app(ApiSettings(auth_mode="on")), base_url=REMOTE,
                   raise_server_exceptions=False)
    for path in READS:
        assert c.get(path).status_code == 401, path
    u = auth_service.add_user("kid@example.com")
    for p in auth_service.PERMISSIONS:
        if p not in auth_service.ADMIN_FLAG_PERMISSIONS:
            auth_service.grant_permission(u["id"], p)
    kid = auth_service.create_session(u["id"])
    for path in READS:
        assert c.get(path, headers=session_headers(kid)).status_code == 403, path
    admin = _admin_session()
    for path in READS:
        assert c.get(path, headers=session_headers(admin)).status_code == 200, path


def test_auth_on_writes_are_pc_only(fakes):
    app = create_app(ApiSettings(auth_mode="on"))
    remote = TestClient(app, base_url=REMOTE, raise_server_exceptions=False)
    admin = _admin_session()
    for path, body in WRITES:
        assert remote.post(path, json=body, headers=session_headers(admin)).status_code == 403, path
        assert remote.post(path, json=body).status_code == 403, path
    local = TestClient(app, base_url="http://127.0.0.1:8600", client=("127.0.0.1", 5000),
                       raise_server_exceptions=False)
    for path, body in WRITES:
        assert local.post(path, json=body, headers={"X-Forwarded-For": "1.2.3.4"}
                          ).status_code == 403, path
    assert fakes == []
    for path, body in WRITES:
        assert local.post(path, json=body).status_code == 200, path
        if "/install" in path or "/upgrade" in path or "gpu-torch/setup" in path:
            wait_for_job(installs.DEPENDENCY_JOB_ID)      # one install at a time
    assert ("reset",) in fakes


def test_package_updates_check_needs_admin_and_asks_only_when_called(fakes, monkeypatch):
    asked = []
    monkeypatch.setattr(dependency_updates, "pypi_release_versions",
                        lambda dist: asked.append(dist) or ["99.0.0"])
    monkeypatch.setattr(diagnostics, "get_installed_version", lambda d: "1.0.0")
    packages_svc._UPDATES.update(checked_at=None, packages={})
    c = TestClient(create_app(ApiSettings(auth_mode="on")), base_url=REMOTE,
                   raise_server_exceptions=False)
    url = "/api/diagnostics/package-updates/check"
    admin = _admin_session()
    c.get("/api/diagnostics/install-presets", headers=session_headers(admin))
    assert asked == []                                     # page load never asks PyPI
    assert c.post(url, json={}).status_code in (401, 403)
    r = c.post(url, json={}, headers=session_headers(admin))
    b = _clean(r)
    assert r.status_code == 200 and asked
    assert b["packages"]["pydub"]["status"] == "update"
    assert b["packages"]["pydub"]["target"] == "99.0.0"
    assert c.post("/api/diagnostics/gpu-torch/check", json={}).status_code in (401, 403)
    packages_svc._UPDATES.update(checked_at=None, packages={})


def test_upgrade_binds_the_confirmed_target(client, fakes, monkeypatch):
    monkeypatch.setattr(dependency_updates, "pypi_release_versions", lambda dist: ["1.0.0", "2.0.0"])
    monkeypatch.setattr(diagnostics, "get_installed_version", lambda d: "1.0.0")
    packages_svc._UPDATES.update(checked_at=None, packages={})
    assert client.post("/api/diagnostics/package-updates/check", json={}).status_code == 200
    url = "/api/diagnostics/dependencies/pydub/upgrade"
    for bad in ("--index-url=x", "1.0 --pre", "", "a" * 65):
        assert client.post(url, json={"confirm": True, "target": bad}).status_code == 422, bad
    r = client.post(url, json={"confirm": True, "target": "1.5.0"})
    assert r.status_code == 409 and fakes == []
    r = client.post(url, json={"confirm": True, "target": "2.0.0"})
    assert r.status_code == 200
    wait_for_job(installs.DEPENDENCY_JOB_ID)
    assert "pydub==2.0.0" in fakes[0][1]
    packages_svc._UPDATES.update(checked_at=None, packages={})


@pytest.mark.parametrize("method,expected", [("RENDERED_BROWSER", True), ("AUTHENTICATED_BROWSER", True),
                                             ("STATIC_HTTP", False), (None, False)])
def test_browser_is_needed_only_when_a_saved_source_worked_through_one(client, method, expected):
    from sources import store
    store.save_capabilities("example", {"platform": "example", "access_method": method})
    b = _clean(client.get("/api/diagnostics/setup-checks"))
    assert b["browser"]["needed"] is expected
