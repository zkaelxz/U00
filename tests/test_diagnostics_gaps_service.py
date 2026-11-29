"""Tests for services/diagnostics_gaps_service.py (mocked, no network)."""

import getpass
import json
import os

import pytest

import background_jobs
from jobs import job_launch, job_runner
import db
import diagnostics
import diagnostics_torch
import diarize
from services import diagnostics_gaps_service as svc
from services import diagnostics_admin_service as admin_svc
from services import diagnostics_installs_service as installs_svc
from services import diagnostics_packages_service as packages_svc
from services import settings_service

SECRET_KEY = "sk-ant-api03-SECRETSECRETSECRET123456"
HF_TOKEN = "hf_AbCdEfGhIjKlMnOpQrStUvWxYz0123"
ABS_PATH = "/home/someone/private/library/drama.mp4"
WIN_PATH = r"C:\Users\someone\private\drama.mp4"
DIRTY = f"failed with {SECRET_KEY} token {HF_TOKEN} at {ABS_PATH} and {WIN_PATH}"


def _assert_clean(obj):
    text = json.dumps(obj, default=str) if not isinstance(obj, str) else obj
    for bad in (SECRET_KEY, HF_TOKEN, ABS_PATH, "/home/someone", "someone\\\\private",
                "Users\\\\someone", r"C:\Users"):
        assert bad not in text, bad
    user = getpass.getuser()
    if user and len(user) > 3:
        assert user not in text


@pytest.fixture
def dirty_jobs(monkeypatch):
    jobs = {
        "emotion_999999": {"status": "failed", "message": DIRTY, "error": DIRTY,
                           "description": DIRTY, "started_at": 10.0, "finished_at": 12.5},
        "custom_job": {"status": "done", "message": "ok", "started_at": 1.0, "finished_at": 2.0},
        "live_capture": {"status": "running", "message": DIRTY},
    }
    monkeypatch.setattr(background_jobs, "list_all_jobs", lambda: dict(jobs))
    return jobs


@pytest.fixture
def dirty_log(isolated_db):
    log_dir = os.path.join(db.LIBRARY_DIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, "app.log"), "w", encoding="utf-8") as f:
        for i in range(500):
            f.write(f"INFO line {i}\n")
        f.write(f"ERROR {DIRTY}\n")


def test_describe_job_moved():
    assert svc.describe_job("x_y") == "x_y"


class TestDescribeJob:
    """describe_job() turns a raw job_id like 'emotion_42' into a
    human-readable line for the Running jobs panel (moved from
    tests/test_diagnostics_and_export.py)."""

    def test_known_prefix_includes_the_drama_title(self, isolated_db):
        did = isolated_db.create_drama(title_en="Test Drama")
        result = svc.describe_job(f"emotion_{did}")
        assert "Detecting emotional register" in result
        assert "Test Drama" in result

    def test_deleted_drama_says_so_instead_of_crashing(self, isolated_db):
        result = svc.describe_job("flag_999999")
        assert "deleted" in result

    def test_unrecognized_job_id_falls_back_to_the_raw_string(self):
        assert svc.describe_job("some_custom_thing") == "some_custom_thing"


def test_setup_checks_have_no_paths(isolated_db, monkeypatch):
    monkeypatch.setattr(diagnostics, "check_ffmpeg",
                        lambda: {"found": True, "path": ABS_PATH, "version": "ffmpeg 6 " + ABS_PATH})
    monkeypatch.setattr(diagnostics, "check_js_runtime",
                        lambda: {"found": True, "name": "deno", "path": ABS_PATH})
    monkeypatch.setattr(diagnostics_torch, "check_cuda_isolated",
                        lambda wait=True: {"torch_installed": False, "cuda_available": None})
    out = svc.get_setup_checks()
    assert out["ffmpeg"]["found"] is True and out["js_runtime"]["name"] == "deno"
    assert out["library_writable"] is True
    assert isinstance(out["files"]["all_present"], bool)
    assert "path" not in out["ffmpeg"] and "path" not in out["js_runtime"]
    _assert_clean(out)


def test_model_versions_shape():
    rows = svc.get_model_versions("qwen2.5:7b")
    assert rows and rows[-1]["version"] == "qwen2.5:7b"
    assert all(isinstance(r["installed"], bool) for r in rows)


def test_model_cache_names_and_sizes_only(monkeypatch, tmp_path):
    monkeypatch.setattr(diagnostics, "scan_hf_cache", lambda d=None: [
        {"repo_id": "org/model", "repo_type": "model", "revision": "abc", "size_bytes": 100}])
    import audio_preprocess
    checkpoints = tmp_path / "torch" / "hub" / "checkpoints"
    checkpoints.mkdir(parents=True)
    (checkpoints / "model.pt").write_bytes(b"x" * 7)
    monkeypatch.setenv("TORCH_HOME", str(tmp_path / "torch"))
    sep = tmp_path / "sep"
    sep.mkdir()
    (sep / "vocals_mel_band_roformer.ckpt").write_bytes(b"x" * 20)
    monkeypatch.setattr(audio_preprocess, "MODEL_DIR", str(sep))
    out = svc.get_model_cache()
    assert out["hf_total_bytes"] == 100
    assert "piper_voices" not in out and "piper_total_bytes" not in out
    assert out["model_files"] == [
        {"folder": "torch", "name": "model.pt", "size_bytes": 7},
        {"folder": "audio_separator", "name": "vocals_mel_band_roformer.ckpt", "size_bytes": 20}]
    assert out["model_files_total_bytes"] == 27
    assert str(tmp_path) not in json.dumps(out)


def test_pyannote_readiness_booleans_no_token(monkeypatch):
    monkeypatch.setattr(settings_service, "resolve_key", lambda k, env_path=None: HF_TOKEN)
    monkeypatch.setattr(diagnostics, "check_dependency", lambda name: True)
    out = svc.get_pyannote_readiness()
    assert out == {"pyannote_installed": True, "hf_token_configured": True,
                   "models": None, "ready": True}

    class FakeApi:
        def get_hf_file_metadata(self, url, token=None, timeout=None):
            assert token == HF_TOKEN
            raise RuntimeError(f"403 for {token} at {ABS_PATH}")

    out = svc.get_pyannote_readiness(check_access=True, api=FakeApi())
    assert out["models"] and all(m["accessible"] is False for m in out["models"])
    assert out["ready"] is False
    _assert_clean(out)


def test_pyannote_readiness_without_hf_hub_returns_models_none(monkeypatch):
    """Check requested but huggingface_hub can't be imported: models is None
    (the UI's "can't check" message), not an empty list."""
    import sys
    monkeypatch.setattr(settings_service, "resolve_key", lambda k, env_path=None: HF_TOKEN)
    monkeypatch.setattr(diagnostics, "check_dependency", lambda name: True)
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)  # import raises ImportError
    out = svc.get_pyannote_readiness(check_access=True)
    assert out["models"] is None
    assert out["ready"] is True


def test_pyannote_readiness_with_hf_hub_returns_list(monkeypatch):
    """An installed huggingface_hub still yields one row per gated model."""
    import sys
    import types
    monkeypatch.setattr(settings_service, "resolve_key", lambda k, env_path=None: HF_TOKEN)
    monkeypatch.setattr(diagnostics, "check_dependency", lambda name: True)

    class FakeHfApi:
        def get_hf_file_metadata(self, url, token=None, timeout=None):
            return object()

    fake_hub = types.ModuleType("huggingface_hub")
    fake_hub.HfApi = FakeHfApi
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hub)
    out = svc.get_pyannote_readiness(check_access=True)
    assert out["models"] == [{"model": m, "accessible": True, "status": "ok"}
                             for m in diarize.GATED_MODELS]
    assert out["ready"] is True


def test_job_history_redacted(isolated_db, dirty_jobs):
    hist = svc.get_job_history()
    assert [h["job_id"] for h in hist] == ["emotion_999999", "custom_job"]
    assert hist[0]["duration_seconds"] == 2.5
    assert "[REDACTED]" in hist[0]["error"]
    _assert_clean(hist)


def test_log_tail_capped_and_redacted(dirty_log):
    assert len(svc.get_log_tail(10_000)) == svc.LOG_TAIL_MAX
    assert len(svc.get_log_tail(5)) == 5
    assert svc.get_log_tail(-3) == []
    errs = svc.get_log_tail(5, keyword="ERROR")
    assert len(errs) == 1
    _assert_clean(svc.get_log_tail(10_000))


def test_support_report_clean(dirty_log, monkeypatch):
    monkeypatch.setattr(settings_service, "key_status",
                        lambda env_path=None: {"claude": True, "hf_token": False})
    monkeypatch.setattr(diagnostics, "scan_hf_cache", lambda d=None: [])
    report = svc.build_support_report()
    assert "OS:" in report and "Python:" in report and "Recent errors:" in report
    assert "API keys set: claude" in report
    _assert_clean(report)


def test_log_tail_and_support_report_strip_ansi(isolated_db, monkeypatch):
    """yt-dlp colours its errors; neither the Log view nor the support
    report should show the raw escape codes."""
    log_dir = os.path.join(db.LIBRARY_DIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, "app.log"), "w", encoding="utf-8") as f:
        f.write("INFO started\n")
        f.write("ERROR download failed: \x1b[0;31mERROR:\x1b[0m [youtube] abc123: Sign in\n")
    tail = svc.get_log_tail(10)
    assert tail[-1].endswith("download failed: ERROR: [youtube] abc123: Sign in")
    assert not any("\x1b" in ln for ln in tail)
    monkeypatch.setattr(settings_service, "key_status", lambda env_path=None: {})
    monkeypatch.setattr(diagnostics, "scan_hf_cache", lambda d=None: [])
    report = svc.build_support_report()
    assert "ERROR: [youtube] abc123: Sign in" in report
    assert "\x1b" not in report


def _no_jobs(monkeypatch, running=False):
    from services import library_admin_service, previous_library_service
    monkeypatch.setattr(library_admin_service, "any_job_running", lambda: running)
    # These tests fake the reset itself; the copy kept before it would move the
    # session library's media away for good.
    monkeypatch.setattr(previous_library_service, "snapshot_before_reset", lambda: None)
    monkeypatch.setattr(previous_library_service, "move_media_before_reset", lambda dest: None)
    monkeypatch.setattr(previous_library_service, "discard_snapshot", lambda dest: None)
    monkeypatch.setattr(previous_library_service, "after_reset", lambda kept, ok: None)


def _fake_pip(monkeypatch, returncode=0, timed_out=False, seen=None):
    def fake(cmd, timeout, cwd=None, env=None, **_kw):
        if seen is not None:
            seen.append((cmd, timeout))
        yield {"line": DIRTY}
        yield {"returncode": returncode, "timed_out": timed_out}
    monkeypatch.setattr(packages_svc, "stream_tree", fake)


def test_log_keyword_filter_runs_on_redacted_text(dirty_log):
    """A keyword must not act as an oracle for redacted text."""
    assert svc.get_log_tail(200, keyword="someone") == []
    assert svc.get_log_tail(200, keyword="SECRETSECRET") == []
    assert svc.get_log_tail(200, keyword="private") == []
    assert len(svc.get_log_tail(200, keyword="ERROR")) == 1


@pytest.mark.parametrize("call", [
    lambda c: packages_svc.install_dependency("pydub", confirm=c),
    lambda c: installs_svc.start_dependency_upgrade("pydub", confirm=c),
    lambda c: admin_svc.reset_library(confirm=c),
])
def test_admin_requires_confirm(call, monkeypatch):
    monkeypatch.setattr(db, "reset_library", lambda: pytest.fail("must not run"))
    monkeypatch.setattr(packages_svc, "stream_tree", lambda *a, **k: pytest.fail("must not run"))
    _no_jobs(monkeypatch)
    for bad in (False, None, "yes", 1):
        with pytest.raises(admin_svc.AdminActionRefused):
            call(bad)


def test_admin_refuses_while_jobs_run_here_or_elsewhere(monkeypatch):
    _no_jobs(monkeypatch, running=True)
    monkeypatch.setattr(db, "reset_library", lambda: pytest.fail("must not run"))
    monkeypatch.setattr(packages_svc, "stream_tree", lambda *a, **k: pytest.fail("must not run"))
    with pytest.raises(admin_svc.AdminActionJobsRunning):
        admin_svc.reset_library(confirm=True)
    with pytest.raises(admin_svc.AdminActionJobsRunning):
        packages_svc.install_dependency("pydub", confirm=True)


def test_guard_sees_queued_jobs_and_other_process_records(isolated_db, monkeypatch):
    monkeypatch.setattr(db, "reset_library", lambda: pytest.fail("must not run"))
    monkeypatch.setattr(background_jobs, "list_all_jobs",
                        lambda: {"translate_1": {"status": "queued"}})
    with pytest.raises(admin_svc.AdminActionJobsRunning):
        admin_svc.reset_library(confirm=True)
    monkeypatch.setattr(background_jobs, "list_all_jobs", lambda: {})
    db.save_job_record("dub_3", "running")
    with pytest.raises(admin_svc.AdminActionJobsRunning):
        admin_svc.reset_library(confirm=True)


def test_install_rejects_unknown_package(monkeypatch):
    _no_jobs(monkeypatch)
    with pytest.raises(admin_svc.AdminActionRefused):
        packages_svc.install_dependency("evil-package; rm -rf /", confirm=True)
    with pytest.raises(admin_svc.AdminActionRefused):
        packages_svc.install_dependency("fastapi", confirm=True)  # required tier


def test_install_and_upgrade_run_with_timeout_and_redact(monkeypatch):
    _no_jobs(monkeypatch)
    # The command line depends on whether torch is installed on the machine
    # running the tests (it then gets a `-c <pins>` file); pin that down.
    monkeypatch.setattr(packages_svc.gpu_torch, "torch_pin_lines", lambda: [])
    seen = []
    _fake_pip(monkeypatch, seen=seen)
    upgrade = lambda n, confirm: packages_svc.upgrade_dependency(n, packages_svc.upgrade_specs(n))
    for fn in (packages_svc.install_dependency, upgrade):
        out = fn("pydub", confirm=True)
        assert out["ok"] is True and out["package"] == "pydub"
        _assert_clean(out)
    assert all(t == packages_svc.PIP_TIMEOUT_SECONDS for _c, t in seen)
    assert seen[0][0][3:] == ["install", "--no-cache-dir", "--disable-pip-version-check",
                              "pydub", *CONSTRAINTS]


def test_install_pins_the_installed_torch_family_with_a_temporary_constraints_file(monkeypatch):
    _no_jobs(monkeypatch)
    monkeypatch.setattr(packages_svc.gpu_torch, "torch_pin_lines",
                        lambda: ["torch==2.11.0+cpu", "torchaudio==2.11.0+cpu"])
    contents = {}

    def fake(cmd, timeout, cwd=None, env=None, **_kw):
        path = cmd[-1]     # the pins file is appended after constraints.txt
        with open(path, encoding="utf-8") as f:
            contents["pins"] = f.read().split()
        contents["path"] = path
        yield {"returncode": 0, "timed_out": False}
    monkeypatch.setattr(packages_svc, "stream_tree", fake)
    assert packages_svc.install_dependency("pydub", confirm=True)["ok"] is True
    assert contents["pins"] == ["torch==2.11.0+cpu", "torchaudio==2.11.0+cpu"]
    assert not os.path.exists(contents["path"])      # removed after the run


def test_pip_timeout_or_failure_is_not_ok(monkeypatch):
    _no_jobs(monkeypatch)
    _fake_pip(monkeypatch, returncode=-9, timed_out=True)
    out = packages_svc.install_dependency("pydub", confirm=True)
    assert out["ok"] is False and "took too long" in out["output_tail"][-1]


def test_torchaudio_is_a_plain_install(monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ((cmd, timeout),) = packages_svc._install_commands("torchaudio")
    assert cmd[3:] == ["install", "--no-cache-dir", "--disable-pip-version-check",
                       "torchaudio", *CONSTRAINTS]
    assert "--index-url" not in cmd
    assert timeout == packages_svc.PIP_TIMEOUT_SECONDS


@pytest.mark.parametrize("compute", [7.0, 8.6])
def test_plain_torch_family_installs_are_refused_on_an_nvidia_pc_whatever_the_card(
        monkeypatch, compute):
    # A Packages row or task preset for torch/torchaudio must never pip a CUDA
    # triple of its own (a cu128 one has no Volta kernels); GPU PyTorch picks the build.
    import install_registry
    monkeypatch.setattr(install_registry.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(diagnostics_torch, "lowest_compute_capability", lambda: compute)
    for name in ("torch", "torchaudio"):
        assert "GPU PyTorch" in install_registry.unqueueable_reason([name])
    ((cmd, _),) = packages_svc._install_commands("torchaudio")
    assert "--index-url" not in cmd and not any("+cu1" in a for a in cmd)


def test_pip_holds_the_library_exclusively(monkeypatch):
    """L7: no job, restore, reset or second install can start mid-upgrade."""
    _no_jobs(monkeypatch)
    seen = {}

    def fake(cmd, timeout, **_kw):
        seen["exclusive"] = job_launch.exclusive_active()
        seen["job_started"] = job_launch.start_job("l7_probe", lambda: None)
        seen["maintenance"] = job_launch.enter_maintenance()
        yield {"returncode": 0, "timed_out": False}
    monkeypatch.setattr(packages_svc, "stream_tree", fake)
    assert packages_svc.install_dependency("pydub", confirm=True)["ok"] is True
    assert seen == {"exclusive": True, "job_started": False, "maintenance": False}
    assert job_launch.exclusive_active() is False
    background_jobs.clear_job("l7_probe")


def test_pip_refused_while_another_hold_is_active(monkeypatch):
    _no_jobs(monkeypatch)
    _fake_pip(monkeypatch)
    # a hold taken between _guard and the acquire (e.g. a restore) -> 409
    monkeypatch.setattr(job_launch, "acquire_exclusive", lambda label: False)
    with pytest.raises(admin_svc.AdminActionJobsRunning):
        packages_svc.install_dependency("pydub", confirm=True)


def test_pip_releases_the_hold_when_it_fails(monkeypatch):
    _no_jobs(monkeypatch)

    def boom(cmd, timeout, **_kw):
        raise OSError("no pip")
        yield  # noqa
    monkeypatch.setattr(packages_svc, "stream_tree", boom)
    with pytest.raises(OSError):
        packages_svc.install_dependency("pydub", confirm=True)
    assert job_launch.exclusive_active() is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_stream_tree_kills_the_whole_tree_on_timeout(tmp_path):
    """L7: a child that pip started (here: a grandchild sleeper) dies too."""
    import sys
    import time as _t
    marker = tmp_path / "grandchild.pid"
    script = ("import subprocess, sys, time\n"
              "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              f"open({str(marker)!r}, 'w').write(str(p.pid))\n"
              "print('started', flush=True)\n"
              "time.sleep(60)\n")
    t0 = _t.monotonic()
    items = list(packages_svc.stream_tree([sys.executable, "-c", script], timeout=1.0))
    assert _t.monotonic() - t0 < 30
    assert items[-1]["timed_out"] is True and items[0] == {"line": "started"}
    gpid = int(marker.read_text())
    for _ in range(100):
        try:
            os.kill(gpid, 0)
        except ProcessLookupError:
            break
        # a zombie reparented to init is reaped quickly; poll briefly
        _t.sleep(0.05)
    else:
        # killed but not reaped (no init reaper in some containers): a zombie
        with open(f"/proc/{gpid}/status") as fh:
            assert "zombie" in fh.read().lower(), "grandchild still alive"


def test_reset_runs_when_confirmed(monkeypatch):
    calls = []
    _no_jobs(monkeypatch)
    monkeypatch.setattr(db, "reset_library", lambda: calls.append("reset"))
    monkeypatch.setattr(background_jobs, "clear_all_jobs", lambda: calls.append("clear"))
    assert admin_svc.reset_library(confirm=True)["ok"] is True
    assert calls == ["reset", "clear"]


def test_admin_refuses_during_exclusive_hold_or_maintenance(monkeypatch):
    _no_jobs(monkeypatch)
    monkeypatch.setattr(db, "reset_library", lambda: pytest.fail("must not run"))
    monkeypatch.setattr(packages_svc, "stream_tree", lambda *a, **k: pytest.fail("must not run"))
    assert job_launch.acquire_exclusive("Library restore")
    try:
        for call in (lambda: admin_svc.reset_library(confirm=True, confirm_text="RESET"),
                     lambda: packages_svc.install_dependency("pydub", confirm=True)):
            with pytest.raises(admin_svc.AdminActionJobsRunning):
                call()
    finally:
        job_launch.release_exclusive()
    assert job_launch.enter_maintenance()
    try:
        with pytest.raises(admin_svc.AdminActionJobsRunning):
            admin_svc.reset_library(confirm=True, confirm_text="RESET")
    finally:
        job_launch.exit_maintenance()


def test_reset_holds_the_library_exclusively(monkeypatch):
    _no_jobs(monkeypatch)
    seen = {}

    def fake_reset():
        seen["exclusive"] = job_launch.exclusive_active()
        seen["started"] = job_launch.start_job("m3_probe", lambda: None)
    monkeypatch.setattr(db, "reset_library", fake_reset)
    assert admin_svc.reset_library(confirm=True, confirm_text="RESET")["ok"] is True
    assert seen == {"exclusive": True, "started": False}
    assert job_launch.exclusive_active() is False
    background_jobs.clear_job("m3_probe")


def test_reset_waits_for_a_finished_jobs_thread_to_exit(isolated_db, monkeypatch):
    """A job reads as done while its thread still writes to the database
    (notification, timing row). Deleting and recreating the database under
    it failed the reset with "database is locked"; the reset must wait."""
    import threading
    order = []
    in_tail, release, waiting = threading.Event(), threading.Event(), threading.Event()

    def blocked_notify(*args, **kwargs):
        in_tail.set()
        release.wait(10)
        order.append("job thread done with the database")

    real_wait = job_runner.wait_for_job_threads

    def spy_wait(timeout):
        waiting.set()
        return real_wait(timeout)

    monkeypatch.setattr(job_runner, "_notify_job_finished", blocked_notify)
    monkeypatch.setattr(job_runner, "wait_for_job_threads", spy_wait)
    monkeypatch.setattr(db, "reset_library", lambda: order.append("reset"))
    assert job_launch.start_job("translate_1", lambda: None)
    assert in_tail.wait(10)
    assert background_jobs.get_status("translate_1")["status"] == "done"

    result = {}
    resetter = threading.Thread(
        target=lambda: result.update(admin_svc.reset_library(confirm=True, confirm_text="RESET")))
    resetter.start()
    try:
        assert waiting.wait(10), "the reset did not wait for the job's thread"
    finally:
        release.set()
    resetter.join(10)
    assert result.get("ok") is True
    assert order == ["job thread done with the database", "reset"]



def _kept_copies():
    parent, base = os.path.split(db.LIBRARY_DIR)
    return sorted(n for n in os.listdir(parent) if n.startswith(base + ".pre_reset_"))


def test_reset_keeps_the_last_library_beside_it(isolated_db):
    import sqlite3
    first = isolated_db.create_drama(title_en="First")
    os.makedirs(os.path.join(db.DRAMAS_DIR, str(first)))
    with open(os.path.join(db.DRAMAS_DIR, str(first), "audio.mp3"), "wb") as fh:
        fh.write(b"a")
    admin_svc.reset_library(confirm=True, confirm_text="RESET")
    assert isolated_db.list_dramas() == []
    [copy] = _kept_copies()
    copy = os.path.join(os.path.dirname(db.LIBRARY_DIR), copy)
    assert os.path.isfile(os.path.join(copy, "dramas", str(first), "audio.mp3"))
    conn = sqlite3.connect(os.path.join(copy, "library.db"))
    assert conn.execute("SELECT title_en FROM dramas").fetchall() == [("First",)]
    conn.close()

    isolated_db.create_drama(title_en="Second")
    admin_svc.reset_library(confirm=True, confirm_text="RESET")
    [copy] = _kept_copies()
    conn = sqlite3.connect(os.path.join(os.path.dirname(db.LIBRARY_DIR), copy, "library.db"))
    assert conn.execute("SELECT title_en FROM dramas").fetchall() == [("Second",)]
    conn.close()


def test_reset_changes_nothing_when_the_copy_cannot_be_kept(isolated_db, monkeypatch):
    from lib.errors import ServiceError
    did = isolated_db.create_drama(title_en="Kept")

    def full_disk(dest):
        raise OSError("disk full")
    monkeypatch.setattr(db, "snapshot_database", full_disk)
    with pytest.raises(ServiceError):
        admin_svc.reset_library(confirm=True, confirm_text="RESET")
    assert isolated_db.get_drama(did)["title_en"] == "Kept"
    assert _kept_copies() == []
    assert job_launch.exclusive_active() is False


def test_a_failed_reset_puts_the_media_back_and_keeps_the_older_copy(isolated_db, monkeypatch):
    did = isolated_db.create_drama(title_en="First")
    os.makedirs(os.path.join(db.DRAMAS_DIR, str(did)))
    admin_svc.reset_library(confirm=True, confirm_text="RESET")
    [older] = _kept_copies()
    second = isolated_db.create_drama(title_en="Second")
    media = os.path.join(db.DRAMAS_DIR, str(second), "audio.mp3")
    os.makedirs(os.path.dirname(media))
    with open(media, "wb") as fh:
        fh.write(b"a")

    def locked():
        raise PermissionError("library.db is in use")
    monkeypatch.setattr(db, "reset_library", locked)
    with pytest.raises(PermissionError):
        admin_svc.reset_library(confirm=True, confirm_text="RESET")
    assert os.path.isfile(media)
    assert _kept_copies() == [older]


def test_a_reset_that_fails_after_deleting_the_database_keeps_the_copy_whole(
        isolated_db, monkeypatch):
    """db.reset_library deletes library.db before its last steps; a failure
    there (a file in use on Windows) leaves no database, so the copy is the
    only one left: it keeps both the database and the media."""
    import sqlite3
    did = isolated_db.create_drama(title_en="Only copy")
    media = os.path.join(db.DRAMAS_DIR, str(did), "audio.mp3")
    os.makedirs(os.path.dirname(media))
    with open(media, "wb") as fh:
        fh.write(b"a")

    def fails_after_deleting():
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(db.DB_PATH + suffix):
                os.remove(db.DB_PATH + suffix)
        raise PermissionError("cedict.txt is in use")
    monkeypatch.setattr(db, "reset_library", fails_after_deleting)
    with pytest.raises(PermissionError):
        admin_svc.reset_library(confirm=True, confirm_text="RESET")
    [copy] = _kept_copies()
    copy = os.path.join(os.path.dirname(db.LIBRARY_DIR), copy)
    assert os.path.isfile(os.path.join(copy, "dramas", str(did), "audio.mp3"))
    conn = sqlite3.connect(os.path.join(copy, "library.db"))
    assert conn.execute("SELECT title_en FROM dramas").fetchall() == [("Only copy",)]
    conn.close()

def test_reset_releases_the_hold_when_it_fails(monkeypatch):
    _no_jobs(monkeypatch)

    def boom():
        raise OSError("disk")
    monkeypatch.setattr(db, "reset_library", boom)
    with pytest.raises(OSError):
        admin_svc.reset_library(confirm=True, confirm_text="RESET")
    assert job_launch.exclusive_active() is False


def _pipe_holder_script(marker, child_sleeps):
    # the grandchild gets its own session, so killing pip's process group
    # misses it (as when taskkill fails), and it inherits stdout
    return ("import subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
            " start_new_session=True)\n"
            f"open({str(marker)!r}, 'w').write(str(p.pid))\n"
            "print('started', flush=True)\n"
            f"time.sleep({child_sleeps})\n")


def _kill_pid_from(marker):
    import signal
    try:
        os.kill(int(marker.read_text()), signal.SIGKILL)
    except (OSError, ValueError):
        pass


@pytest.mark.skipif(os.name == "nt", reason="POSIX sessions")
def test_stream_tree_drain_is_bounded_when_a_survivor_holds_the_pipe(tmp_path):
    """A grandchild outside the killed group keeps stdout open after the
    timeout kill: the stream still ends within the drain bound."""
    import sys
    import time as _t
    marker = tmp_path / "gc.pid"
    try:
        t0 = _t.monotonic()
        items = list(packages_svc.stream_tree([sys.executable, "-c", _pipe_holder_script(marker, 60)],
                                      timeout=1.0, drain_seconds=1.0))
        assert _t.monotonic() - t0 < 15
        assert items[0] == {"line": "started"} and items[-1]["timed_out"] is True
    finally:
        _kill_pid_from(marker)


@pytest.mark.skipif(os.name == "nt", reason="POSIX sessions")
def test_stream_tree_returns_when_pip_exits_but_a_child_holds_the_pipe(tmp_path):
    import sys
    import time as _t
    marker = tmp_path / "gc.pid"
    try:
        t0 = _t.monotonic()
        items = list(packages_svc.stream_tree([sys.executable, "-c", _pipe_holder_script(marker, 0)],
                                      timeout=60.0, drain_seconds=1.0))
        assert _t.monotonic() - t0 < 15
        assert items[-1] == {"returncode": 0, "timed_out": False, "cancelled": False}
    finally:
        _kill_pid_from(marker)


def test_hold_released_when_a_hung_install_is_cut_off(monkeypatch, tmp_path):
    """End to end through install_dependency: the survivor can't keep the
    exclusive hold."""
    import sys
    if os.name == "nt":
        pytest.skip("POSIX sessions")
    _no_jobs(monkeypatch)
    marker = tmp_path / "gc.pid"
    real = packages_svc.stream_tree
    monkeypatch.setattr(packages_svc, "_install_commands", lambda n: [
        ([sys.executable, "-c", _pipe_holder_script(marker, 60)], 1.0)])
    monkeypatch.setattr(packages_svc, "stream_tree",
                        lambda cmd, timeout, **kw: real(cmd, timeout, drain_seconds=1.0, **kw))
    try:
        out = packages_svc.install_dependency("pydub", confirm=True)
        assert out["ok"] is False
        assert job_launch.exclusive_active() is False
    finally:
        _kill_pid_from(marker)


def test_pip_rechecks_other_process_jobs_under_the_hold(monkeypatch):
    from services import library_admin_service
    answers = iter([False, True])      # _guard: none; under the hold: one appeared
    monkeypatch.setattr(library_admin_service, "any_job_running", lambda: next(answers))
    monkeypatch.setattr(packages_svc, "stream_tree", lambda *a, **k: pytest.fail("must not run"))
    with pytest.raises(admin_svc.AdminActionJobsRunning):
        packages_svc.install_dependency("pydub", confirm=True)
    assert job_launch.exclusive_active() is False


# --- transformers (Qwen3-ASR's runtime) installs as plain pip; no qwen-asr special case ---

def _scripted_pip(monkeypatch, outputs):
    """stream_tree stand-in: each pip run takes the next (lines, returncode)."""
    seen, runs = [], iter(outputs)

    def fake(cmd, timeout, cwd=None, env=None, **_kw):
        seen.append(cmd)
        lines, rc = next(runs)
        for line in lines:
            yield {"line": line}
        yield {"returncode": rc, "timed_out": False}
    monkeypatch.setattr(packages_svc, "stream_tree", fake)
    monkeypatch.setattr(packages_svc.gpu_torch, "torch_pin_lines", lambda: [])
    return seen


CONSTRAINTS = ["-c", os.path.join(svc.default_project_root(), "constraints.txt")]


def test_transformers_install_is_one_plain_pip_run(monkeypatch):
    _no_jobs(monkeypatch)
    seen = _scripted_pip(monkeypatch, [(["Successfully installed transformers-5.19.0"], 0)])
    out = packages_svc.install_dependency("transformers", confirm=True)
    assert out["ok"] is True and out["hint"] is None
    assert [c[3:] for c in seen] == [["install", "--no-cache-dir", "--disable-pip-version-check",
                                      "transformers", *CONSTRAINTS]]


def test_a_failed_install_is_not_retried_and_the_sox_fallback_is_gone(monkeypatch):
    _no_jobs(monkeypatch)
    seen = _scripted_pip(monkeypatch, [(["Collecting torch", "ERROR: no matching distribution"], 1)])
    out = packages_svc.install_dependency("transformers", confirm=True)
    assert out["ok"] is False and out["hint"] is None and len(seen) == 1
    assert not hasattr(diagnostics, "SoxBuildWatch") and not hasattr(svc, "_install_qwen_asr")



@pytest.fixture
def contrib_swap(monkeypatch):
    # No shipping key needs the contrib build now (PaddleOCR installs without its
    # dependencies), so the swap is exercised with a key that does.
    monkeypatch.setattr(packages_svc.install_registry, "NEEDS_CV2_CONTRIB", frozenset({"paddleocr"}))


def test_paddleocr_leaves_a_plain_opencv_alone(monkeypatch):
    monkeypatch.setattr(packages_svc.pending_install, "snapshot", lambda: {"opencv-python": "5.0.0.93"})
    assert [c[3] for c, _t in packages_svc._install_commands("paddleocr")] == ["install"]


def test_a_plain_opencv_is_uninstalled_before_a_contrib_key_installs(monkeypatch, contrib_swap):
    monkeypatch.setattr(packages_svc.pending_install, "snapshot", lambda: {"opencv-python": "4.10.0.84"})
    cmds = [cmd for cmd, _t in packages_svc._install_commands("paddleocr")]
    assert [c[3] for c in cmds] == ["install", "uninstall", "install"]
    assert "--dry-run" in cmds[0] and "--dry-run" not in cmds[2]     # resolve before removing anything
    assert cmds[1][4:] == ["-y", "opencv-python"]


def test_no_swap_when_contrib_is_already_installed(monkeypatch, contrib_swap):
    monkeypatch.setattr(packages_svc.pending_install, "snapshot",
                        lambda: {"opencv-python": "4.10", "opencv-contrib-python": "4.10"})
    assert [c[3] for c, _t in packages_svc._install_commands("paddleocr")] == ["install"]


def test_the_torch_pins_constraint_goes_only_on_the_install_step(monkeypatch, contrib_swap):
    monkeypatch.setattr(packages_svc.pending_install, "snapshot", lambda: {"opencv-python": "4.10"})
    monkeypatch.setattr(packages_svc.gpu_torch, "torch_pin_lines", lambda: ["torch==2.11.0"])
    seen = []
    monkeypatch.setattr(packages_svc, "_run_commands", lambda cmds, **kw: seen.extend(c for c, _t in cmds)
                        or {"ok": True, "output_tail": [], "hint": None})
    packages_svc.install_dependency("paddleocr", True, job_id="j")
    assert [c[3] for c in seen] == ["install", "uninstall", "install"]
    assert "-c" in seen[0] and "-c" not in seen[1] and "-c" in seen[2]


def test_the_torch_conflict_hint_does_not_claim_nothing_changed_after_an_uninstall():
    lines = ["The conflict is caused by:", "    (constraint) torch==2.11.0"]
    assert "nothing was changed" in packages_svc.torch_conflict_hint(lines, ["torch==2.11.0"])
    hint = packages_svc.torch_conflict_hint(lines, ["torch==2.11.0"], changed=True)
    assert "nothing was changed" not in hint and "not installed" in hint


def test_an_install_refreshes_the_import_caches_so_the_new_package_is_found(monkeypatch):
    import importlib
    calls = []
    monkeypatch.setattr(importlib, "invalidate_caches", lambda: calls.append(1))
    packages_svc._clear_update_cache()
    assert calls == [1]


def test_reset_unlinks_followed_series_from_the_old_titles(isolated_db, monkeypatch):
    """sources.db outlives a reset, but the titles it names do not: the first new title
    gets id 1 again, and a chapter check would import into it."""
    from sources import store as src_store
    _no_jobs(monkeypatch)
    old = db.create_drama(title_en="Old")
    src_store.track_series("site", "s1", "Followed")
    src_store.set_tracked_drama("site", "s1", old)
    src_store.record_imported("site", "s1", "c1", old)
    src_store.record_import_retry("site", "s1", old, [("c2", "t", "failed", "x")])
    admin_svc.reset_library(confirm=True)
    new = db.create_drama(title_en="Unrelated")
    row = src_store.list_tracked_series()[0]
    assert row["series_id"] == "s1" and row["drama_id"] is None
    assert src_store.imported_chapter_ids("site", "s1", new) == set()
    assert src_store.import_retry_rows("site", "s1", new) == []


def test_reset_is_refused_untouched_when_sources_db_cannot_be_unlinked(isolated_db, monkeypatch):
    """Resetting anyway would leave links that name the old titles, and the next chapter
    check could import into a new title that reuses an id. Replaces the earlier test that
    pinned ok:true with a logged failure."""
    import sqlite3
    from lib.errors import ConflictError
    from sources import store as src_store
    _no_jobs(monkeypatch)

    def locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(src_store, "begin_unlink_all_dramas", locked)
    did = db.create_drama(title_en="Old")
    with pytest.raises(ConflictError):
        admin_svc.reset_library(confirm=True)
    assert [d["id"] for d in db.list_dramas()] == [did]


def test_a_failed_reset_keeps_the_followed_series_links(isolated_db, monkeypatch):
    """The unlink is held open until the reset succeeds, so a reset that fails (the
    library folder can't be renamed, a full disk) leaves every link and import record."""
    from sources import store as src_store
    _no_jobs(monkeypatch)
    did = db.create_drama(title_en="Old")
    src_store.track_series("site", "s1", "Followed")
    src_store.set_tracked_drama("site", "s1", did)
    src_store.record_imported("site", "s1", "c1", did)

    def boom():
        raise OSError("folder in use")
    monkeypatch.setattr(db, "reset_library", boom)
    with pytest.raises(OSError):
        admin_svc.reset_library(confirm=True)
    row = src_store.list_tracked_series()[0]
    assert row["drama_id"] == did and src_store.imported_chapter_ids("site", "s1", did) == {"c1"}
    # The write lock is released: the next write goes straight through.
    src_store.set_tracked_drama("site", "s1", did)


def test_reset_snapshots_before_the_lock_and_moves_media_only_while_holding_it(isolated_db, monkeypatch):
    from services import previous_library_service as prev
    from sources import store as src_store
    _no_jobs(monkeypatch)
    order = []
    real_begin = src_store.begin_unlink_all_dramas
    monkeypatch.setattr(prev, "snapshot_before_reset", lambda: order.append("snapshot") or "kept")
    monkeypatch.setattr(prev, "move_media_before_reset", lambda dest: order.append("move media"))
    monkeypatch.setattr(prev, "after_reset", lambda dest, ok: order.append(f"after {ok}"))
    monkeypatch.setattr(src_store, "begin_unlink_all_dramas",
                        lambda: order.append("lock") or real_begin())
    monkeypatch.setattr(db, "reset_library", lambda: order.append("reset"))
    admin_svc.reset_library(confirm=True)
    assert order == ["snapshot", "lock", "move media", "reset", "after True"]


def test_reset_refused_by_a_locked_sources_db_moves_no_media_and_drops_the_snapshot(isolated_db, monkeypatch):
    import sqlite3
    from lib.errors import ConflictError
    from services import previous_library_service as prev
    from sources import store as src_store
    _no_jobs(monkeypatch)
    calls = []
    monkeypatch.setattr(prev, "snapshot_before_reset", lambda: "kept")
    monkeypatch.setattr(prev, "move_media_before_reset", lambda dest: calls.append("moved"))
    monkeypatch.setattr(prev, "discard_snapshot", lambda dest: calls.append(("discard", dest)))

    def locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(src_store, "begin_unlink_all_dramas", locked)
    with pytest.raises(ConflictError):
        admin_svc.reset_library(confirm=True)
    assert calls == [("discard", "kept")]


def test_a_refused_reset_leaves_every_titles_media_in_place(isolated_db, monkeypatch):
    import sqlite3
    from lib.errors import ConflictError
    from sources import store as src_store
    did = db.create_drama(title_en="Old")
    media = os.path.join(db.DRAMAS_DIR, str(did), "audio.mp3")
    os.makedirs(os.path.dirname(media))
    with open(media, "wb") as fh:
        fh.write(b"a")
    from services import library_admin_service
    monkeypatch.setattr(library_admin_service, "any_job_running", lambda: False)

    def locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(src_store, "begin_unlink_all_dramas", locked)
    with pytest.raises(ConflictError):
        admin_svc.reset_library(confirm=True)
    assert os.path.isfile(media)
    assert _kept_copies() == []


def test_failed_reset_puts_media_back_even_when_an_empty_dramas_folder_was_recreated(isolated_db, monkeypatch):
    from services import previous_library_service as prev
    did = db.create_drama(title_en="Old")
    media = os.path.join(db.DRAMAS_DIR, str(did), "audio.mp3")
    os.makedirs(os.path.dirname(media))
    with open(media, "wb") as fh:
        fh.write(b"a")
    dest = prev.snapshot_before_reset()
    prev.move_media_before_reset(dest)
    os.makedirs(db.DRAMAS_DIR)          # a request recreated it empty meanwhile
    prev.after_reset(dest, ok=False)
    assert os.path.isfile(media)
    assert not os.path.exists(dest)


def test_a_failing_copy_restore_does_not_hide_the_reset_error(isolated_db, monkeypatch):
    from services import previous_library_service as prev
    _no_jobs(monkeypatch)

    def broken(dest, ok):
        raise OSError("cannot rename back")
    monkeypatch.setattr(prev, "after_reset", broken)

    def boom():
        raise PermissionError("library.db is in use")
    monkeypatch.setattr(db, "reset_library", boom)
    with pytest.raises(PermissionError, match="library.db is in use"):
        admin_svc.reset_library(confirm=True)


def test_a_rollback_that_fails_does_not_hide_the_reset_error(isolated_db, monkeypatch):
    import sqlite3
    from sources import store as src_store
    _no_jobs(monkeypatch)

    class Conn:
        closed = False

        def rollback(self):
            raise sqlite3.OperationalError("disk I/O error")

        def close(self):
            self.closed = True
    conn = Conn()
    monkeypatch.setattr(src_store, "begin_unlink_all_dramas", lambda: conn)

    def boom():
        raise OSError("folder in use")
    monkeypatch.setattr(db, "reset_library", boom)
    with pytest.raises(OSError, match="folder in use"):
        admin_svc.reset_library(confirm=True)
    assert conn.closed


def test_a_commit_that_fails_after_the_reset_is_retried_on_a_fresh_connection(isolated_db, monkeypatch):
    import sqlite3
    from sources import store as src_store
    _no_jobs(monkeypatch)
    did = db.create_drama(title_en="Old")
    src_store.track_series("site", "s1", "Followed")
    src_store.set_tracked_drama("site", "s1", did)
    real = src_store.begin_unlink_all_dramas

    def failing_commit():
        conn = real()

        class Wrapper:
            def commit(self):
                raise sqlite3.OperationalError("disk I/O error")

            def __getattr__(self, name):
                return getattr(conn, name)
        return Wrapper()
    monkeypatch.setattr(src_store, "begin_unlink_all_dramas", failing_commit)
    assert admin_svc.reset_library(confirm=True)["ok"] is True
    assert src_store.list_tracked_series()[0]["drama_id"] is None


def test_a_commit_failure_whose_retry_also_fails_tells_the_user(isolated_db, monkeypatch):
    import sqlite3
    from sources import store as src_store
    _no_jobs(monkeypatch)
    real = src_store.begin_unlink_all_dramas

    def failing_commit():
        conn = real()

        class Wrapper:
            def commit(self):
                raise sqlite3.OperationalError("disk I/O error")

            def __getattr__(self, name):
                return getattr(conn, name)
        return Wrapper()

    def still_locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(src_store, "begin_unlink_all_dramas", failing_commit)
    monkeypatch.setattr(src_store, "unlink_all_dramas", still_locked)
    result = admin_svc.reset_library(confirm=True)
    assert result["ok"] is True and "followed-series links" in result["warning"]


def test_log_filter_looks_past_the_lines_a_plain_view_shows(isolated_db):
    log_dir = os.path.join(db.LIBRARY_DIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, "app.log"), "w", encoding="utf-8") as f:
        f.write("ERROR early failure\n")
        f.write("".join(f"INFO line {i}\n" for i in range(300)))
    assert all("early failure" not in ln for ln in svc.get_log_tail(svc.LOG_TAIL_MAX))
    assert svc.get_log_tail(50, keyword="ERROR") == ["ERROR early failure"]


# Planted in the Send logs bundle; none may come out.
_TITLE = "Moonlit Example Garden"
_TITLE_ZH = "月光示例花园"
_ODD_KEY = "zz-custom-provider-key-0123456789"      # a format redact_secrets doesn't know
_BUNDLE_SECRETS = {
    "email": "alex.example@example.com",
    "email_in_query": "https://site.example/api?user=alex.example@example.com&q=PRIVATEQUERY&lang=ja",
    "userinfo": "https://alexuser:pwvalue123@cdn.example.com/a.mp4",
    "cookie": "Cookie: sid=PLAINCOOKIEVALUE; theme=dark",
    "password": 'password: "hunter2hunter2"',
    "password_in_query": "login?password=hunter3hunter3&next=PRIVATENEXT",
    "bearer": "Bearer PLAINBEARERVALUE123",
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhbGV4In0.c2lnbmF0dXJlc2ln",
    "signed": "https://cdn.example.com/a.mp4?X-Amz-Signature=SIGNEDVALUE&Expires=1",
    "source_path": "https://novels.example/book/moonlit-example-garden/ch-1",
    "lan_url": "http://172.20.9.77:11434/api/chat",
    "lan_bare": "ollama at 172.20.9.77:11434 or nas-example.local",
    "title": f"Translating 1/3 -- {_TITLE} (0%) and {_TITLE_ZH.upper()}",
    "odd_key": f"rejected key {_ODD_KEY}",
    "bare_path": "HTTPSConnectionPool(host='novels.example', port=443): Max retries exceeded with url: "
                 "/book/moonlit-example-garden?page=2&q=PRIVATESEARCH",
    "bare_query": "GET /search?q=PRIVATEWORDS 404",
    "dotless_host": "HTTPConnectionPool(host='nas', port=80) and http://DESKTOP-EXAMPLE:11434/api/tags",
    "pc_name": "running on DESKTOP-EXAMPLE",
    "home_net": "HTTPConnectionPool(host='alex-desktop.fritz.box', port=11434) via router.home.arpa "
                "or nas-box.localdomain",
    "endpoint_host": "ollama refused at gpu-example-box.example.net:11434",
    "media_path": "Could not remove /srv/media/Moonlit Folder Example/moonlit_example_garden_01.mkv",
    "media_win_path": r"saved D:\Shows\Starlit_Example_Show\starlit_example_pond_02.mp4 ok",
    "folder_path": "scanning /srv/media/Starlit_Example_Folder",
}
_BUNDLE_LEAKS = ("alex.example", "alexuser", "pwvalue123", "PRIVATEQUERY", "PLAINCOOKIEVALUE",
                 "hunter2hunter2", "hunter3hunter3", "PLAINBEARERVALUE123", "eyJhbGciOiJIUzI1NiJ9",
                 "SIGNEDVALUE", "Expires=1", "moonlit-example-garden", "/book/", "172.20.9.77",
                 "nas-example", _TITLE, _TITLE.lower(), _TITLE_ZH, _ODD_KEY, "/api/chat",
                 "PRIVATENEXT", "PRIVATESEARCH", "PRIVATEWORDS", "host='nas'", "DESKTOP-EXAMPLE",
                 "alex-desktop", "fritz.box", "home.arpa", "nas-box", "gpu-example-box",
                 "Moonlit Folder Example", "moonlit_example_garden_01", "Starlit_Example",
                 "starlit_example_pond")


def _bundle(monkeypatch):
    import io
    import platform
    import zipfile
    monkeypatch.setattr(platform, "node", lambda: "DESKTOP-EXAMPLE")
    monkeypatch.setattr(settings_service, "key_status", lambda env_path=None: {"claude": True})
    monkeypatch.setattr(settings_service, "endpoint_values",
                        lambda env_path=None: {"ollama_url": "http://gpu-example-box.example.net:11434"})
    monkeypatch.setattr(settings_service, "resolve_key",
                        lambda name, env_path=None: _ODD_KEY if name == "openai" else None)
    monkeypatch.setattr(diagnostics, "scan_hf_cache", lambda d=None: [])
    monkeypatch.setattr(diagnostics, "check_dependency", lambda name: name != "pydub")
    monkeypatch.setattr(diagnostics_torch, "with_driver_vram_used", lambda gpu: {
        **gpu, "name": "NVIDIA GeForce RTX 3080", "vram_used_gb": 1.0, "vram_total_gb": 12.0})
    with zipfile.ZipFile(io.BytesIO(svc.build_support_bundle())) as zf:
        return {n: zf.read(n).decode("utf-8") for n in zf.namelist()}


def _write_log(name, lines):
    log_dir = os.path.join(db.LIBRARY_DIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, name), "w", encoding="utf-8") as f:
        f.write("".join(ln + "\n" for ln in lines))


def test_support_bundle_scrubs_planted_secrets(isolated_db, monkeypatch):
    db.create_drama(title_en=_TITLE, title_zh=_TITLE_ZH)
    db.set_app_setting("pref.default_style_note", f"keep {_TITLE} formal")
    home = os.path.expanduser("~")
    dirty = " ".join([DIRTY, *_BUNDLE_SECRETS.values(), f"saved {home}/Videos/clip.mp4"])
    # One per line as well: a cookie header hides the rest of its line.
    per_line = [f"ERROR {v} done" for v in _BUNDLE_SECRETS.values()]
    _write_log("app.log", ["INFO started", f"ERROR {dirty}", *per_line])
    _write_log("app.log.1", [f"ERROR older {dirty}", *per_line])
    db.save_job_record("translate_7", "error", message=dirty, error=dirty,
                       started_at=10.0, finished_at=14.0)
    files = _bundle(monkeypatch)
    assert sorted(files) == ["jobs.json", "logs/app.log", "logs/app.log.1",
                             "support-report.txt", "system.json"]
    everything = "\n".join(files.values())
    _assert_clean(everything)
    for leak in _BUNDLE_LEAKS + (home, db.LIBRARY_DIR):
        assert leak.lower() not in everything.lower(), leak
    log = files["logs/app.log"]
    for kept in ("INFO started", "[EMAIL] done", "[TITLE] (0%)", "[LAN] done", "https://site.example done",
                 "https://novels.example done", "Cookie: [REDACTED]", "remove [PATH].mkv", "saved [PATH].mp4 ok",
                 "scanning [PATH] done"):
        assert kept in log, kept
    job = json.loads(files["jobs.json"])[0]
    assert "message" not in job and job["job_id"] == "translate_7" and job["status"] == "error"
    assert job["duration_seconds"] == 4.0 and len(job["error"]) <= svc.BUNDLE_ERROR_CHARS
    system = json.loads(files["system.json"])
    assert system["gpu"] == {"found": True, "name": "NVIDIA GeForce RTX 3080", "vram_total_gb": 12.0}
    assert system["optional_dependencies"]["pydub"] is False
    settings = system["settings"]
    assert "choices" not in settings
    assert all(isinstance(v, bool) for v in settings["endpoints"].values())
    assert settings["preferences"]["default_style_note"] is True     # free text: set or not
    assert settings["preferences"]["default_locale"] == "en-US"      # a fixed choice stays


def test_support_bundle_keeps_cjk_readable(isolated_db, monkeypatch):
    _write_log("app.log", ["INFO 字幕を保存しました"])
    files = _bundle(monkeypatch)
    assert files["logs/app.log"] == "INFO 字幕を保存しました\n"
    assert "\\u" not in files["system.json"]


def test_support_bundle_caps_the_logs_newest_first(isolated_db, monkeypatch):
    monkeypatch.setattr(svc, "BUNDLE_LOG_BYTES", 2_000)
    _write_log("app.log", [f"INFO new line {i:04d}" for i in range(500)])
    _write_log("app.log.1", ["INFO old line"])
    files = _bundle(monkeypatch)
    assert "logs/app.log.1" not in files
    log = files["logs/app.log"]
    assert "new line 0499" in log and "new line 0000" not in log
    assert len(log.encode()) <= 2_000
    assert log.splitlines()[0].startswith("INFO new line ")    # no half line at the cut


def test_support_bundle_skips_a_log_rotated_away_and_keeps_an_empty_one_empty(isolated_db, monkeypatch):
    _write_log("app.log", [])
    _write_log("app.log.1", ["INFO old line"])
    gone = os.path.join(db.LIBRARY_DIR, "logs", "app.log.1")
    real = svc._log_files
    monkeypatch.setattr(svc, "_log_files", lambda: (os.remove(gone), real())[1] + [gone])
    files = _bundle(monkeypatch)
    assert files["logs/app.log"] == ""
    assert "logs/app.log.1" not in files


def test_support_bundle_one_at_a_time(isolated_db, monkeypatch):
    from lib.errors import ConflictError
    assert svc._BUNDLE_LOCK.acquire(blocking=False)
    try:
        with pytest.raises(ConflictError):
            svc.build_support_bundle()
    finally:
        svc._BUNDLE_LOCK.release()
    assert _bundle(monkeypatch)["jobs.json"] == "[]"


def test_bundle_redaction_keeps_ordinary_text():
    import diagnostics_report
    text = "INFO translated 12 lines with claude in 3.2s (cookie browser: none, 2 GB free) via https://api.example.com"
    assert diagnostics_report.bundle_redactor(titles=["Go"])(text) == text
