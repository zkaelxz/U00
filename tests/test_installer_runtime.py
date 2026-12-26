"""Step 80b: the installed app's runtime scripts -- installer/launcher.py
(the Start-menu shortcut) and installer/postinstall.py (the install step).
No real server, browser, pip or Windows process calls: those are faked."""
import hashlib
import subprocess
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "installer"))

import launcher  # noqa: E402
import portable  # noqa: E402
import postinstall  # noqa: E402
import service_config  # noqa: E402


@pytest.fixture(autouse=True)
def no_boot_service(monkeypatch):
    """No installed boot service unless a test sets one up (a developer's
    Windows PC may have one)."""
    monkeypatch.setattr(launcher, "service_config_file", lambda: None)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv(portable.DATA_DIR_ENV, str(d))
    return d


class TestServerEnv:
    def test_forces_loopback_and_sets_defaults(self):
        env = launcher.server_env({"BAIHE_API_HOST": "0.0.0.0", "PIP_USER": "1",
                                   "PIP_REQUIRE_VIRTUALENV": "true", "PATH": "x"})
        assert env["BAIHE_API_HOST"] == "127.0.0.1"
        assert env["BAIHE_API_ALLOW_KEY_WRITES"] == "1"
        assert env["BAIHE_API_PORT"] == str(launcher.DEFAULT_PORT)
        assert env["PYTHONNOUSERSITE"] == "1"
        assert "PIP_USER" not in env and "PIP_REQUIRE_VIRTUALENV" not in env
        assert env["PATH"] == "x"

    def test_respects_explicit_choices(self):
        env = launcher.server_env({"BAIHE_API_ALLOW_KEY_WRITES": "0", "BAIHE_API_PORT": "8601"})
        assert env["BAIHE_API_ALLOW_KEY_WRITES"] == "0"
        assert launcher.port_from_env(env) == 8601

    @pytest.mark.parametrize("bad", ["abc", "0", "70000"])
    def test_bad_port(self, bad):
        with pytest.raises(launcher.LaunchError):
            launcher.port_from_env({"BAIHE_API_PORT": bad})

    def test_server_command(self):
        assert launcher.server_command("py.exe") == ["py.exe", "-s", "-m", "api"]


class TestBrowser:
    def test_edge_before_chrome(self):
        cands = launcher.browser_candidates({"ProgramFiles": "P", "ProgramFiles(x86)": "X",
                                             "LOCALAPPDATA": "L"})
        assert "msedge" in cands[0] and "chrome" in cands[-1]
        assert launcher.find_app_browser(cands, exists=lambda p: "chrome" in p) == cands[3]
        assert launcher.find_app_browser(cands, exists=lambda p: True) == cands[0]
        assert launcher.find_app_browser(cands, exists=lambda p: False) is None


class TestLaunch:
    def test_already_running_just_opens_a_window(self, data_dir, monkeypatch):
        opened, started = [], []
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: True)
        monkeypatch.setattr(launcher, "start_server", lambda *a: started.append(a))
        monkeypatch.setattr(launcher, "open_window", opened.append)
        assert launcher.launch() == 0
        assert started == [] and opened == [f"http://127.0.0.1:{launcher.DEFAULT_PORT}/"]

    def test_a_busy_server_that_answers_slowly_still_just_opens_a_window(self, data_dir, monkeypatch):
        opened = []
        waits = []

        def health(port, timeout=1.0):
            waits.append(timeout)
            return timeout >= launcher.BUSY_HEALTH_SECONDS

        monkeypatch.setattr(launcher, "health_ok", health)
        monkeypatch.setattr(launcher, "port_open", lambda port: True)
        monkeypatch.setattr(launcher, "start_server", lambda *a: pytest.fail("started a server"))
        monkeypatch.setattr(launcher, "open_window", opened.append)
        assert launcher.launch() == 0
        assert opened == [f"http://127.0.0.1:{launcher.DEFAULT_PORT}/"]

    def test_refuses_an_install_without_its_marker(self, monkeypatch, tmp_path):
        # No app\INSTALLED and no BAIHE_DATA_DIR: the library would land in
        # the program folder, so nothing is started.
        monkeypatch.delenv(portable.DATA_DIR_ENV, raising=False)
        monkeypatch.setattr(portable, "_INSTALLED_MARKER_PATH", str(tmp_path / "INSTALLED"))
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "start_server", lambda *a: pytest.fail("started a server"))
        with pytest.raises(launcher.LaunchError, match="install is incomplete"):
            launcher.launch()

    def test_refuses_a_damaged_marker_and_creates_nothing(self, monkeypatch, tmp_path, capsys):
        monkeypatch.delenv(portable.DATA_DIR_ENV, raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
        (tmp_path / "INSTALLED").write_bytes(b"")
        monkeypatch.setattr(portable, "_INSTALLED_MARKER_PATH", str(tmp_path / "INSTALLED"))
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        for name in ("apply_pending_install", "start_server", "open_window"):
            monkeypatch.setattr(launcher, name, lambda *a, _n=name: pytest.fail(f"{_n} ran"))
        assert launcher.main(["--no-browser"]) == 1
        assert "can't tell where your library is" in capsys.readouterr().err
        ended = []
        assert "can't tell" in launcher.stop_server(end_group=ended.append)
        assert ended == [launcher.group_name()]   # Setup, which repairs the marker, stops the app first
        assert [p.name for p in tmp_path.iterdir()] == ["INSTALLED"]

    def test_refuses_a_missing_data_folder_and_creates_nothing(self, monkeypatch, tmp_path, capsys):
        missing = tmp_path / "unplugged" / "Baihe Studio"
        monkeypatch.setenv(portable.DATA_DIR_ENV, str(missing))
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        for name in ("apply_pending_install", "start_server", "open_window"):
            monkeypatch.setattr(launcher, name, lambda *a, _n=name: pytest.fail(f"{_n} ran"))
        with pytest.raises(launcher.LaunchError, match="data folder .* can't be found"):
            launcher.launch()
        assert launcher.main(["--no-browser"]) == 1
        assert str(missing) in capsys.readouterr().err
        assert list(tmp_path.iterdir()) == []

    def test_a_running_app_is_opened_without_looking_for_its_data_folder(self, monkeypatch, tmp_path):
        monkeypatch.setenv(portable.DATA_DIR_ENV, str(tmp_path / "gone"))
        opened = []
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: True)
        monkeypatch.setattr(launcher, "open_window", opened.append)
        assert launcher.launch() == 0 and opened

    def test_a_queued_install_does_not_run_while_something_holds_the_port(self, data_dir, monkeypatch):
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: True)
        monkeypatch.setattr(launcher, "apply_pending_install",
                            lambda *a: pytest.fail("ran pip while a server held the port"))
        with pytest.raises(launcher.LaunchError, match="already using port"):
            launcher.launch()

    def test_a_running_apply_is_waited_for_even_with_nothing_queued(self, data_dir, monkeypatch):
        lock = data_dir / "pending_install" / "apply.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text("{}")
        ran = []
        monkeypatch.setattr(launcher.subprocess, "run", lambda argv, **kw: ran.append(argv))
        launcher.apply_pending_install("python", {}, True)
        assert ran and ran[0][-1] == "pending_install"
        lock.unlink()
        ran.clear()
        launcher.apply_pending_install("python", {}, True)
        assert ran == []

    def test_a_lock_whose_pid_is_dead_is_not_waited_for(self, data_dir, monkeypatch):
        lock = data_dir / "pending_install" / "apply.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(json.dumps({"pid": 4242, "time": int(time.time())}))
        monkeypatch.setattr(launcher, "_pid_alive", lambda pid: False)
        ran = []
        monkeypatch.setattr(launcher.subprocess, "run", lambda argv, **kw: ran.append(argv))
        launcher.apply_pending_install("python", {}, True)
        assert ran == []

    def test_a_lock_of_a_really_dead_pid_is_not_waited_for(self, data_dir, monkeypatch):
        import subprocess
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        lock = data_dir / "pending_install" / "apply.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(json.dumps({"pid": proc.pid, "time": int(time.time())}))
        ran = []
        monkeypatch.setattr(launcher.subprocess, "run", lambda argv, **kw: ran.append(argv))
        launcher.apply_pending_install("python", {}, True)
        assert ran == []

    def test_a_lock_with_an_oversized_pid_does_not_crash_the_launcher(self, data_dir, monkeypatch):
        lock = data_dir / "pending_install" / "apply.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(json.dumps({"pid": 10 ** 30, "time": int(time.time())}))
        ran = []
        monkeypatch.setattr(launcher.subprocess, "run", lambda argv, **kw: ran.append(argv))
        launcher.apply_pending_install("python", {}, True)
        assert ran == []

    def test_a_lock_held_by_a_live_pid_is_waited_for(self, data_dir, monkeypatch, capsys):
        lock = data_dir / "pending_install" / "apply.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(json.dumps({"pid": os.getpid(), "time": int(time.time())}))
        ran = []
        monkeypatch.setattr(launcher.subprocess, "run", lambda argv, **kw: ran.append(argv))
        launcher.apply_pending_install("python", {}, True)
        assert ran and ran[0][-1] == "pending_install"
        assert "Waiting for an install" in capsys.readouterr().out

    def test_port_taken_by_something_else(self, data_dir, monkeypatch):
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: True)
        with pytest.raises(launcher.LaunchError, match="already using port"):
            launcher.launch()

    def test_starts_waits_and_opens(self, data_dir, monkeypatch):
        calls = []
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server",
                            lambda py, env, headless: calls.append(("start", env["BAIHE_API_HOST"], headless)))
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc: True)
        monkeypatch.setattr(launcher, "open_window", lambda url: calls.append(("open", url)))
        assert launcher.launch() == 0
        assert calls == [("start", "127.0.0.1", False), ("open", f"http://127.0.0.1:{launcher.DEFAULT_PORT}/")]

    def test_headless_never_opens_a_window(self, data_dir, monkeypatch):
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server", lambda py, env, headless: None)
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc: True)
        monkeypatch.setattr(launcher, "open_window", lambda url: pytest.fail("opened a window"))
        assert launcher.launch(headless=True) == 0

    def test_server_never_answers(self, data_dir, monkeypatch):
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server", lambda py, env, headless: None)
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc: False)
        with pytest.raises(launcher.LaunchError, match="server.log"):
            launcher.launch(headless=True)

    def test_main_reports_errors_without_raising(self, data_dir, monkeypatch):
        shown = []
        monkeypatch.setattr(launcher, "launch", lambda headless: (_ for _ in ()).throw(
            launcher.LaunchError("nope")))
        monkeypatch.setattr(launcher, "show_message", lambda text, headless=False: shown.append(text))
        assert launcher.main([]) == 1
        assert shown == ["nope"]

    @pytest.mark.parametrize("error, text", [
        (OSError(28, "No space left on device", "C:\\data\\launcher\\shutdown.token"),
         "Baihe Studio couldn't start: The disk is full."),
        (PermissionError(13, "Access is denied", "C:\\data\\launcher\\server.log"),
         "Baihe Studio couldn't start: Access is denied (C:\\data\\launcher\\server.log)."),
    ])
    def test_main_reports_a_file_error_instead_of_failing_silently(self, data_dir, monkeypatch,
                                                                   error, text):
        # Under pythonw.exe nothing shows an uncaught error: the shortcut would do nothing.
        shown = []
        monkeypatch.setattr(launcher, "launch", lambda headless: (_ for _ in ()).throw(error))
        monkeypatch.setattr(launcher, "show_message", lambda text, headless=False: shown.append(text))
        assert launcher.main([]) == 1
        assert shown == [text]


class TestServicePort:
    """With the boot service installed, the launcher uses the port the
    service stores (installer/service.py), so it attaches to the service
    instead of starting a second server on the same data folder."""

    ROOT = str(launcher.APP_DIR.parent)

    def _config(self, tmp_path, text):
        path = tmp_path / "config.json"
        path.write_text(text, encoding="utf-8")
        return path

    def _ours(self, tmp_path, extra=""):
        """A config.json written for this install (service.py's format)."""
        import json
        return self._config(tmp_path, '{"install_root": ' + json.dumps(self.ROOT)
                            + ', "data_dir": "y"' + extra + "}")

    def test_reads_the_stored_port(self, tmp_path):
        assert launcher.service_port(self._ours(tmp_path, ', "api_port": 8711')) == 8711

    def test_the_install_root_is_compared_like_service_py(self, tmp_path):
        path = self._config(tmp_path, '{"install_root": "C:/Baihe/", "api_port": 8711}')
        assert launcher.service_port(path, install_root="C:/Baihe") == 8711
        assert launcher.service_port(path, install_root="C:/Other") is None

    def test_the_same_folder_spelled_differently_still_matches(self, tmp_path):
        import json, os
        real = tmp_path / "Baihe Studio"
        real.mkdir()
        alias = tmp_path / "alias"
        try:
            os.symlink(real, alias, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not available")
        path = self._config(tmp_path, json.dumps({"install_root": str(alias), "api_port": 8711}))
        assert launcher.service_port(path, install_root=str(real)) == 8711
        other = tmp_path / "Other"
        other.mkdir()
        assert launcher.service_port(path, install_root=str(other)) is None

    def test_a_config_from_before_the_port_was_stored_means_the_default(self, tmp_path):
        assert launcher.service_port(self._ours(tmp_path)) == launcher.DEFAULT_PORT

    @pytest.mark.parametrize("text", ['{"api_port": 8711}', '{"install_root": 5, "api_port": 8711}',
                                      '{"install_root": "C:/Other", "api_port": 8711}'])
    def test_another_installs_service_is_ignored(self, tmp_path, text):
        assert launcher.service_port(self._config(tmp_path, text)) is None

    @pytest.mark.parametrize("text", ["", "{", "[]", '"8711"'])
    def test_an_unreadable_config_means_no_service_port(self, tmp_path, text):
        assert launcher.service_port(self._config(tmp_path, text)) is None

    @pytest.mark.parametrize("value", ['"8711"', "true", "8711.0", "80", "70000", "8756", "8610"])
    def test_an_unusable_stored_port_means_the_default_like_the_service(self, tmp_path, value):
        from installer import service_config
        path = self._ours(tmp_path, ', "api_port": ' + value)
        assert launcher.service_port(path) == launcher.DEFAULT_PORT == service_config.stored_api_port(path)

    def test_no_config_means_no_service(self, tmp_path):
        assert launcher.service_port(tmp_path / "missing.json") is None

    def test_as_strict_as_the_service(self, tmp_path):
        from installer import service_config, service_layout
        for port in (1023, 1024, 8600, 8601, 8610, 8611, 8756, 65535, 65536):
            path = self._ours(tmp_path, f', "api_port": {port}')
            assert launcher.service_port(path) == service_config.stored_api_port(path), port
        assert launcher.SERVICE_CONFIG_PATH == (service_layout.ADMIN_FOLDER_NAME, "helper",
                                                service_layout.CONFIG_FILE_NAME)

    def test_found_in_program_files_on_windows(self, monkeypatch):
        monkeypatch.undo()       # the autouse stand-in
        monkeypatch.setenv("ProgramW6432", "PF")
        real_name = os.name
        monkeypatch.setattr(launcher.os, "name", "nt")
        found = launcher.service_config_file()
        monkeypatch.setattr(launcher.os, "name", real_name)
        assert found == os.path.join("PF", "Baihe Studio Services", "helper", "config.json")
        if real_name != "nt":
            assert launcher.service_config_file() is None

    def _launch(self, monkeypatch, tmp_path, config_text, env_port="8601"):
        if config_text is not None:
            path = self._config(tmp_path, config_text)
            monkeypatch.setattr(launcher, "service_config_file", lambda: path)
        monkeypatch.setenv("BAIHE_API_PORT", env_port)
        seen = {}
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server",
                            lambda py, env, headless: seen.update(env_port=env["BAIHE_API_PORT"]))
        monkeypatch.setattr(launcher, "wait_for_health",
                            lambda port, proc: seen.update(port=port) or True)
        monkeypatch.setattr(launcher, "open_window", lambda url: seen.update(url=url))
        assert launcher.launch() == 0
        return seen

    def test_the_service_port_wins_over_baihe_api_port(self, data_dir, monkeypatch, tmp_path):
        import json
        seen = self._launch(monkeypatch, tmp_path, json.dumps({"install_root": self.ROOT,
                                                               "api_port": 8711}))
        assert seen == {"env_port": "8711", "port": 8711, "url": "http://127.0.0.1:8711/"}

    def test_another_installs_service_port_is_not_followed(self, data_dir, monkeypatch, tmp_path):
        seen = self._launch(monkeypatch, tmp_path,
                            '{"install_root": "C:/Somewhere else", "api_port": 8711}')
        assert seen == {"env_port": "8601", "port": 8601, "url": "http://127.0.0.1:8601/"}

    def test_without_a_service_baihe_api_port_is_used(self, data_dir, monkeypatch, tmp_path):
        seen = self._launch(monkeypatch, tmp_path, None)
        assert seen == {"env_port": "8601", "port": 8601, "url": "http://127.0.0.1:8601/"}

    def test_a_corrupt_config_falls_back(self, data_dir, monkeypatch, tmp_path):
        seen = self._launch(monkeypatch, tmp_path, "{not json")
        assert seen == {"env_port": "8601", "port": 8601, "url": "http://127.0.0.1:8601/"}

    def test_a_port_in_use_points_at_the_service_menu(self, data_dir, monkeypatch, tmp_path):
        path = self._ours(tmp_path, ', "api_port": 8711')
        monkeypatch.setattr(launcher, "service_config_file", lambda: path)
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: True)
        with pytest.raises(launcher.LaunchError, match="port 8711.*Baihe Studio service"):
            launcher.launch()


class TestStartRefusal:
    """The server's refusal sentence reaches the launcher's message box: its
    own console closes with it."""

    def test_the_server_leaves_its_refusal_for_the_launcher(self, tmp_path, monkeypatch):
        import api.__main__ as entry
        assert entry.START_REFUSAL_FILE_ENV == launcher.START_REFUSAL_ENV
        target = tmp_path / "refused.txt"
        monkeypatch.setenv(entry.START_REFUSAL_FILE_ENV, str(target))
        with pytest.raises(SystemExit) as exc:
            entry._refuse_to_start("The library is damaged. Restore it.", log=False)
        assert exc.value.code == "ERROR: The library is damaged. Restore it."
        assert target.read_text(encoding="utf-8") == "The library is damaged. Restore it."

    def test_without_the_launcher_no_file_is_written(self, tmp_path, monkeypatch):
        import api.__main__ as entry
        monkeypatch.delenv(entry.START_REFUSAL_FILE_ENV, raising=False)
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit):
            entry._refuse_to_start("x", log=False)
        assert os.listdir(tmp_path) == []

    def test_a_secret_in_the_sentence_is_redacted(self, tmp_path, monkeypatch):
        import api.__main__ as entry
        target = tmp_path / "refused.txt"
        monkeypatch.setenv(entry.START_REFUSAL_FILE_ENV, str(target))
        with pytest.raises(SystemExit):
            entry._refuse_to_start("bad key sk-ant-api03-" + "a" * 40, log=False)
        assert "a" * 40 not in target.read_text(encoding="utf-8")

    def _exits_at_once(self, monkeypatch):
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher.subprocess, "Popen", lambda cmd, **kw: _Proc(exited=True))

    def test_the_message_box_shows_the_servers_sentence(self, data_dir, monkeypatch):
        self._exits_at_once(monkeypatch)
        real_popen = launcher.subprocess.Popen

        def refuse(cmd, **kw):
            Path(kw["env"][launcher.START_REFUSAL_ENV]).write_text("The library is damaged.", encoding="utf-8")
            return real_popen(cmd, **kw)
        monkeypatch.setattr(launcher.subprocess, "Popen", refuse)
        with pytest.raises(launcher.LaunchError) as exc:
            launcher.launch()
        assert str(exc.value) == "The library is damaged."
        assert not (data_dir / "launcher" / launcher.START_REFUSAL_NAME).exists()

    def test_an_old_refusal_never_explains_a_new_failure(self, data_dir, monkeypatch):
        self._exits_at_once(monkeypatch)
        (data_dir / "launcher").mkdir(parents=True)
        (data_dir / "launcher" / launcher.START_REFUSAL_NAME).write_text("old reason", encoding="utf-8")
        with pytest.raises(launcher.LaunchError, match="didn't answer") as exc:
            launcher.launch()
        assert "old reason" not in str(exc.value)


    def test_waiting_for_another_click_shows_that_clicks_reason(self, data_dir, monkeypatch):
        # The first click cleared old files under the start lock, so a file
        # there while this one waits is the first click's own refusal, even
        # one written before this click got as far as waiting.
        (data_dir / "launcher").mkdir(parents=True)
        (data_dir / "launcher" / launcher.START_REFUSAL_NAME).write_text("fresh reason", encoding="utf-8")
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "apply_pending_install", lambda *a: None)
        monkeypatch.setattr(launcher, "acquire_start_lock", lambda: False)
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc=None: False)
        with pytest.raises(launcher.LaunchError, match="fresh reason"):
            launcher.launch()


class TestWaitForHealth:
    def test_stops_waiting_when_the_server_exits(self, monkeypatch):
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        slept = []
        assert launcher.wait_for_health(launcher.DEFAULT_PORT, lambda: False, tries=50, sleep=slept.append) is False
        assert slept == []

    def test_answers_after_a_while(self, monkeypatch):
        answers = iter([False, False, True])
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: next(answers))
        assert launcher.wait_for_health(launcher.DEFAULT_PORT, None, tries=5, sleep=lambda s: None) is True


class _Proc:
    def __init__(self, pid=999, exited=False):
        self.pid, self._exited = pid, exited

    def poll(self):
        return 1 if self._exited else None


class TestStartServer:
    def test_runs_python_m_api_from_the_app_dir(self, data_dir, monkeypatch):
        seen = {}

        def fake_popen(cmd, **kwargs):
            seen["cmd"], seen["kwargs"] = cmd, kwargs
            return _Proc()
        monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)
        launcher.start_server("py", {"BAIHE_API_HOST": "127.0.0.1"}, headless=True)
        assert seen["cmd"] == ["py", "-s", "-m", "api"]
        assert seen["kwargs"]["cwd"] == str(launcher.APP_DIR)

    def test_records_the_pid_only_of_a_running_server(self, data_dir):
        pid_file = data_dir / "launcher" / launcher.PID_FILE_NAME
        assert launcher.record_pid(_Proc(111, exited=True)) is False
        assert not pid_file.exists()
        assert launcher.record_pid(_Proc(222)) is True
        assert pid_file.read_text().split() == ["222", str(launcher.DEFAULT_PORT)]


class TestStartLock:
    def test_second_launcher_waits_instead_of_starting(self, data_dir):
        assert launcher.acquire_start_lock() is True
        assert launcher.acquire_start_lock() is False
        launcher.release_start_lock()
        assert launcher.acquire_start_lock() is True
        launcher.release_start_lock()

    def test_a_stale_lock_is_taken_over(self, data_dir):
        assert launcher.acquire_start_lock() is True
        future = lambda: 10 ** 12  # noqa: E731
        assert launcher.acquire_start_lock(now=future) is True
        launcher.release_start_lock()

    def test_launch_while_another_start_is_in_progress(self, data_dir, monkeypatch):
        assert launcher.acquire_start_lock() is True
        waited, opened = [], []
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: True)   # the first server binding
        monkeypatch.setattr(launcher, "start_server", lambda *a: pytest.fail("started a second server"))
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc=None: waited.append(proc) or True)
        monkeypatch.setattr(launcher, "open_window", opened.append)
        assert launcher.launch() == 0
        assert waited == [None] and opened

    def test_launch_records_pid_and_releases_the_lock(self, data_dir, monkeypatch):
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server", lambda py, env, headless: _Proc(4321))
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc=None: True)
        assert launcher.launch(headless=True) == 0
        assert (data_dir / "launcher" / launcher.PID_FILE_NAME).read_text().split() == ["4321", str(launcher.DEFAULT_PORT)]
        assert not (data_dir / "launcher" / launcher.START_LOCK_NAME).exists()

    def test_a_server_too_slow_to_answer_can_still_be_stopped(self, data_dir, monkeypatch):
        # An app update stops a version that never came up before it puts the
        # old one back, and --stop reaches only a recorded pid.
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server", lambda py, env, headless: _Proc(4321))
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc=None: False)
        with pytest.raises(launcher.LaunchError, match="didn't answer"):
            launcher.launch(headless=True)
        assert (data_dir / "launcher" / launcher.PID_FILE_NAME).read_text().split() == ["4321", str(launcher.DEFAULT_PORT)]

    def test_a_click_while_a_slow_server_opens_the_library_waits_for_it(self, data_dir, monkeypatch):
        # Such a server holds no port yet, and the first click let go of the
        # start lock when it gave up waiting.
        from lib import file_lock
        waited, opened = [], []
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server", lambda *a: pytest.fail("started a second server"))
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, proc=None: waited.append(proc) or True)
        monkeypatch.setattr(launcher, "open_window", opened.append)
        (data_dir / "launcher").mkdir()
        with file_lock.hold(portable.server_lock_path()):
            assert launcher.launch() == 0
        assert waited and opened

    def test_a_click_right_after_a_stop_starts_the_app_again(self, data_dir, monkeypatch):
        # A stopped server closes its port first and keeps the library until its
        # jobs have ended, so it looks like one that is still opening the library.
        from lib import file_lock
        (data_dir / "launcher").mkdir()
        stopping = file_lock.hold(portable.server_lock_path())
        stopping.__enter__()
        asked, started = [], []

        def health(port, timeout=1.0):
            asked.append(port)
            if len(asked) == 3:
                stopping.__exit__(None, None, None)   # its last job has ended
            return bool(started)
        monkeypatch.setattr(launcher, "health_ok", health)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        wait = launcher.wait_for_health
        monkeypatch.setattr(launcher, "wait_for_health",
                            lambda port, alive=None: wait(port, alive, tries=5, sleep=lambda s: None))
        monkeypatch.setattr(launcher, "apply_pending_install", lambda *a: started.append("queued packages"))
        monkeypatch.setattr(launcher, "start_server", lambda *a: started.append("server") or _Proc(4321))
        assert launcher.launch(headless=True) == 0
        assert started == ["queued packages", "server"]

    @pytest.mark.parametrize("ours", [True, False])
    def test_a_server_that_is_still_busy_is_not_called_a_broken_install(self, data_dir, monkeypatch, ours):
        """Changing a large library for a new version can outlast the wait."""
        from lib import file_lock
        (data_dir / "launcher").mkdir()
        busy = file_lock.hold(portable.server_lock_path())
        waits, started = [], []

        def start(*args):
            started.append(busy.__enter__())
            return _Proc(4321)
        monkeypatch.setattr(launcher, "health_ok", lambda port, timeout=1.0: False)
        monkeypatch.setattr(launcher, "port_open", lambda port: False)
        monkeypatch.setattr(launcher, "start_server", start)
        monkeypatch.setattr(launcher, "wait_for_health", lambda port, alive=None: bool(waits.append(alive)))
        if not ours:
            busy.__enter__()   # an earlier click's
        try:
            with pytest.raises(launcher.LaunchError, match="still starting") as told:
                launcher.launch()
        finally:
            busy.__exit__(None, None, None)
        assert "installer" not in str(told.value) and len(started) == ours and len(waits) == 1

    def test_headless_errors_go_to_stderr(self, capsys):
        launcher.show_message("boom", headless=True)
        assert "boom" in capsys.readouterr().err


# ---------------------------------------------------------------- postinstall


class TestValidateDataDir:
    def test_ok(self, tmp_path):
        assert postinstall.validate_data_dir(str(tmp_path / "data"), tmp_path / "app") == \
            Path(os.path.abspath(tmp_path / "data"))

    @pytest.mark.parametrize("bad", ["", "relative/path"])
    def test_needs_a_full_path(self, tmp_path, bad):
        with pytest.raises(postinstall.PostInstallError) as e:
            postinstall.validate_data_dir(bad, tmp_path / "app")
        assert e.value.code == 2

    def test_not_a_drive_root(self, tmp_path):
        with pytest.raises(postinstall.PostInstallError, match="whole drive"):
            postinstall.validate_data_dir(os.path.abspath(os.sep), tmp_path / "app")

    @pytest.mark.parametrize("rel", ["app", "app/data", "app/app/library"])
    def test_not_inside_the_install_folder(self, tmp_path, rel):
        with pytest.raises(postinstall.PostInstallError, match="inside the install folder"):
            postinstall.validate_data_dir(str(tmp_path / rel), tmp_path / "app")

    def test_a_sibling_with_a_shared_prefix_is_fine(self, tmp_path):
        postinstall.validate_data_dir(str(tmp_path / "app-data"), tmp_path / "app")


class TestMarker:
    def test_portable_reads_what_postinstall_writes(self, tmp_path, monkeypatch):
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        data = tmp_path / "Dữ liệu"   # non-ASCII survives (utf-8 with BOM)
        marker = postinstall.write_marker(app_dir, data)
        assert marker.read_bytes().startswith(b"\xef\xbb\xbf")
        monkeypatch.setattr(portable, "_INSTALLED_MARKER_PATH", str(marker))
        monkeypatch.delenv(portable.DATA_DIR_ENV, raising=False)
        assert portable.data_dir() == str(data)


class TestPipEnvAndCommands:
    def test_pip_env_drops_every_pip_setting_and_config_file(self):
        env = postinstall.pip_env({"PIP_INDEX_URL": "https://evil", "PIP_USER": "1",
                                   "PIP_REQUIRE_VIRTUALENV": "1", "pip_no_binary": ":all:",
                                   "PIP_CONFIG_FILE": r"C:\pip.ini", "PATH": "x"})
        assert not [k for k in env if k.upper().startswith("PIP_")
                    and k not in ("PIP_CONFIG_FILE", "PIP_DISABLE_PIP_VERSION_CHECK")]
        assert env["PIP_CONFIG_FILE"] == os.devnull
        assert env["PYTHONNOUSERSITE"] == "1" and env["PATH"] == "x"

    def test_commands_are_offline_and_isolated(self, tmp_path):
        wheels = tmp_path / "wheels"
        wheels.mkdir()
        (wheels / "pip-26.2-py3-none-any.whl").write_bytes(b"")
        boot = postinstall.bootstrap_pip_command("py", wheels)
        core = postinstall.core_install_command("py", wheels)
        for cmd in (boot, core):
            assert cmd[:2] == ["py", "-s"]
            assert "--no-index" in cmd and "--find-links" in cmd
        assert boot[2] == "-c" and "runpy.run_module('pip'" in boot[3]
        assert boot[4].endswith("pip-26.2-py3-none-any.whl")
        assert "--require-hashes" in core and "--no-deps" in core
        assert core[core.index("-r") + 1] == str(wheels / postinstall.LOCK_NAME)
        assert "-c" not in core and "--require-hashes" not in boot

    def test_no_pip_wheel(self, tmp_path):
        with pytest.raises(postinstall.PostInstallError) as e:
            postinstall.bootstrap_pip_command("py", tmp_path)
        assert e.value.code == 3


class TestRun:
    def _layout(self, tmp_path):
        root = tmp_path / "Baihe Studio"
        app = root / "app"
        app.mkdir(parents=True)
        wheels = tmp_path / "wheels"
        wheels.mkdir()
        (wheels / "pip-26-py3-none-any.whl").write_bytes(b"pip")
        digest = hashlib.sha256(b"pip").hexdigest()
        (wheels / postinstall.LOCK_NAME).write_text(f"pip==26 \\\n    --hash=sha256:{digest}\n")
        return app, wheels, tmp_path / "data"

    def test_success(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)
        cmds = []

        def runner(cmd, log, env, cwd):
            cmds.append(cmd)
            return 0
        assert postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=runner,
                               restrict=lambda *a: False) == 0
        assert (app / "INSTALLED").read_text(encoding="utf-8-sig").splitlines()[0] == str(data)
        log = (data / "launcher" / "install.log").read_text(encoding="utf-8")
        assert "Install finished OK." in log
        assert cmds[0][2] == "-c" and "run_module('pip'" in cmds[0][3] and cmds[1][2:4] == ["-m", "pip"]
        assert cmds[2][2] == "-c"
        assert cmds[3][-1].endswith("check_setup.py")
        assert cmds[4][-3:] == ["-m", "pip", "check"]

    def test_a_key_save_that_was_cut_off_does_not_make_the_data_folder_foreign(self, tmp_path):
        from installer import service_layout
        app, wheels, data = self._layout(tmp_path)
        data.mkdir()
        (data / ".env").write_text("BAIHE_CLAUDE_KEY=k\n")
        (data / ".env.ab12cd_9.tmp").write_text("BAIHE_CLAUDE_KEY=k\n")
        assert "didn't put there" in service_layout.data_folder_contents_problem(data)
        assert postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=lambda *a: 0,
                               restrict=lambda *a: False) == 0
        assert service_layout.data_folder_contents_problem(data) == ""   # what the service step checks next
        assert (data / ".env").read_text() == "BAIHE_CLAUDE_KEY=k\n"
        assert ".env." not in (data / "launcher" / "install.log").read_text(encoding="utf-8")

    def test_a_tampered_wheel_stops_before_pip_runs(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)
        (wheels / "pip-26-py3-none-any.whl").write_bytes(b"tampered")
        with pytest.raises(postinstall.PostInstallError) as e:
            postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                            runner=lambda *a: pytest.fail("ran pip"))
        assert e.value.code == 6 and "pip-26-py3-none-any.whl" in str(e.value)
        assert "FAILED" in (data / "launcher" / "install.log").read_text(encoding="utf-8")

    def test_a_missing_lock_stops_the_install(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)
        (wheels / postinstall.LOCK_NAME).unlink()
        with pytest.raises(postinstall.PostInstallError) as e:
            postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                            runner=lambda *a: pytest.fail("ran pip"))
        assert e.value.code == 6

    @pytest.mark.parametrize("fail_at,code", [(0, 3), (1, 4), (2, 5)])
    def test_failures_stop_with_their_code(self, tmp_path, fail_at, code):
        app, wheels, data = self._layout(tmp_path)
        count = {"n": 0}

        def runner(cmd, log, env, cwd):
            n = count["n"]
            count["n"] += 1
            return 1 if n == fail_at else 0
        with pytest.raises(postinstall.PostInstallError) as e:
            postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=runner)
        assert e.value.code == code
        assert count["n"] == fail_at + 1
        # The marker is written first, so a half-finished install still
        # never puts the library in the program folder.
        assert (app / "INSTALLED").is_file()

    def test_marker_is_written_even_if_the_data_folder_cant_be_created(self, tmp_path, monkeypatch):
        app, wheels, data = self._layout(tmp_path)
        real_mkdir = Path.mkdir

        def failing_mkdir(self, *a, **k):
            if str(self).startswith(str(data)):
                raise PermissionError("denied")
            return real_mkdir(self, *a, **k)
        monkeypatch.setattr(Path, "mkdir", failing_mkdir)
        with pytest.raises(postinstall.PostInstallError) as e:
            postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                            runner=lambda *a: pytest.fail("ran pip"))
        assert e.value.code == 2
        assert (app / "INSTALLED").is_file()

    def test_check_setup_failure_is_not_fatal(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)

        def runner(cmd, log, env, cwd):
            return 1 if cmd[-1].endswith("check_setup.py") else 0
        assert postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=runner) == 0

    def test_a_pip_check_conflict_is_logged_but_not_fatal(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)

        def runner(cmd, log, env, cwd):
            return 1 if cmd[-2:] == ["pip", "check"] else 0
        assert postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=runner,
                               restrict=lambda *a: False) == 0
        log = (data / "launcher" / "install.log").read_text(encoding="utf-8")
        assert "pip check found conflicts" in log and "Install finished OK." in log

    @pytest.mark.parametrize("error", [subprocess.TimeoutExpired("pip", 1800), OSError("gone")])
    def test_a_pip_check_that_cannot_run_is_logged_but_not_fatal(self, tmp_path, error):
        app, wheels, data = self._layout(tmp_path)

        def runner(cmd, log, env, cwd):
            if cmd[-2:] == ["pip", "check"]:
                raise error
            return 0
        assert postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=runner,
                               restrict=lambda *a: False) == 0
        log = (data / "launcher" / "install.log").read_text(encoding="utf-8")
        assert "did not finish" in log and "Install finished OK." in log

    @pytest.mark.parametrize("used_before,library_there,first_install,made", [
        (True, False, True, True),      # installed again after an uninstall that deleted the library
        (True, False, False, False),    # an update: the library is lost, and the app has to say so
        (False, False, True, False),    # a new data folder: the app makes its own library
        (True, True, True, False)])
    def test_an_empty_library_only_for_a_first_install_into_a_used_data_folder(
            self, tmp_path, monkeypatch, used_before, library_there, first_install, made):
        from db import library_folder
        from services import extension_service
        app, wheels, data = self._layout(tmp_path)
        # The extension's folder is the sign the app goes by, wherever it is put.
        monkeypatch.setattr(portable, "data_dir", lambda: str(data))
        used = Path(extension_service.synced_folder())
        assert used == data / library_folder.USED_BEFORE_DIRNAME
        data.mkdir()
        if used_before:
            used.mkdir()
        if library_there:
            (data / "library").mkdir()
            (data / "library" / "library.db").write_bytes(b"titles")
        postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=lambda *a: 0,
                        restrict=lambda *a: False, first_install=first_install)
        assert (data / "library").is_dir() is (made or library_there)
        if library_there:
            assert (data / "library" / "library.db").read_bytes() == b"titles"

    @pytest.mark.parametrize("copy,made", [
        ("library.pre_restore_1700000000", False),      # a restore cut short: the app puts it back
        ("library.pre_reset_1700000000000", True)])     # an uninstall that deletes the library keeps this one
    def test_no_empty_library_in_place_of_one_a_restore_set_aside(self, tmp_path, copy, made):
        app, wheels, data = self._layout(tmp_path)
        (data / "browser-extension").mkdir(parents=True)
        (data / copy).mkdir()
        postinstall.run(wheels, str(data), python_exe="py", app_dir=app, runner=lambda *a: 0,
                        restrict=lambda *a: False, first_install=True)
        assert (data / "library").exists() is made

    def test_key_writes_on_sets_one_line_and_keeps_the_rest(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)
        data.mkdir()
        (data / ".env").write_bytes(b"DEEPSEEK_API_KEY=sk-x\nBAIHE_API_ALLOW_KEY_WRITES=0\nNOTE=\xe9")
        assert postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                               runner=lambda *a: 0, restrict=lambda *a: False, key_writes=True) == 0
        assert (data / ".env").read_bytes() == (
            b"DEEPSEEK_API_KEY=sk-x\nNOTE=\xe9\nBAIHE_API_ALLOW_KEY_WRITES=1\n")
        assert service_config.read_env_file(data / ".env")["BAIHE_API_ALLOW_KEY_WRITES"] == "1"
        assert sorted(p.name for p in (data / "launcher").iterdir()) == ["env.lock", "install.log"]

    def test_key_writes_on_creates_the_env(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)
        postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                        runner=lambda *a: 0, restrict=lambda *a: False, key_writes=True)
        assert (data / ".env").read_text(encoding="utf-8") == "BAIHE_API_ALLOW_KEY_WRITES=1\n"

    def test_key_writes_off_removes_the_line_from_a_utf16_env(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)
        data.mkdir()
        (data / ".env").write_text("A=1\nBAIHE_API_ALLOW_KEY_WRITES=1\n", encoding="utf-16")
        postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                        runner=lambda *a: 0, restrict=lambda *a: False, key_writes=False)
        assert (data / ".env").read_text(encoding="utf-8") == "A=1\n"

    def test_without_key_writes_the_env_is_untouched(self, tmp_path):
        app, wheels, data = self._layout(tmp_path)
        data.mkdir()
        (data / ".env").write_bytes(b"BAIHE_API_ALLOW_KEY_WRITES=1")
        postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                        runner=lambda *a: 0, restrict=lambda *a: False)
        assert (data / ".env").read_bytes() == b"BAIHE_API_ALLOW_KEY_WRITES=1"

    def test_main_passes_key_writes(self, tmp_path, monkeypatch):
        seen = {}
        monkeypatch.setattr(postinstall, "run", lambda *a, **k: seen.update(k) or 0)
        for arg, want in (("on", True), ("off", False)):
            postinstall.main(["--wheels", "w", "--data-dir", "d", "--key-writes", arg])
            assert seen["key_writes"] is want
        postinstall.main(["--wheels", "w", "--data-dir", "d"])
        assert seen["key_writes"] is None

    def test_an_env_that_cant_be_written_stops_the_install(self, tmp_path, monkeypatch):
        app, wheels, data = self._layout(tmp_path)

        def denied(*a, **k):
            raise PermissionError(13, "Access is denied")
        monkeypatch.setattr(postinstall, "set_key_writes", denied)
        with pytest.raises(postinstall.PostInstallError) as e:
            postinstall.run(wheels, str(data), python_exe="py", app_dir=app,
                            runner=lambda *a: pytest.fail("ran pip"), restrict=lambda *a: False,
                            key_writes=True)
        assert e.value.code == 7

    def test_main_bad_data_dir(self, tmp_path, capsys):
        assert postinstall.main(["--wheels", str(tmp_path), "--data-dir", "relative"]) == 2
        assert "full path" in capsys.readouterr().err

    def test_a_failure_before_the_log_opened_still_lands_in_it(self, tmp_path, monkeypatch):
        # Setup's message box sends the owner to install.log; postinstall's
        # stderr goes nowhere under Setup's hidden window.
        data = tmp_path / "data"
        # A checkout straight under the temp root would put tmp_path inside
        # the "install folder" (APP_DIR's parent), which is refused.
        monkeypatch.setattr(postinstall, "APP_DIR", tmp_path / "install" / "app")

        def locked(*a, **k):
            raise PermissionError(13, "Access is denied", "INSTALLED")
        monkeypatch.setattr(postinstall, "write_marker", locked)
        assert postinstall.main(["--wheels", str(tmp_path), "--data-dir", str(data)]) == 2
        log = (data / "launcher" / "install.log").read_text(encoding="utf-8")
        assert "ERROR:" in log and "Access is denied" in log

    def test_a_relative_data_dir_writes_no_log_anywhere(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert postinstall.main(["--wheels", str(tmp_path), "--data-dir", "relative"]) == 2
        assert not (tmp_path / "relative").exists()

    def test_a_step_that_never_ends_is_logged_as_a_failure(self, tmp_path, monkeypatch):
        import io

        def slow(*a, **k):
            raise subprocess.TimeoutExpired(a[0], k.get("timeout"))
        monkeypatch.setattr(postinstall.subprocess, "run", slow)
        log = io.StringIO()
        assert postinstall._run(["pip"], log, {}, tmp_path) != 0
        assert "still running after 30 minutes" in log.getvalue()


# ---------------------------------------------------------- Step 80b stop/clean


class _FakeProc:
    """A process opened by handle (launcher._WinProcess stand-in)."""

    def __init__(self, image, exits_on_shutdown=True, exits_on_terminate=True):
        self._image, self.alive = image, True
        self.exits_on_shutdown, self.exits_on_terminate = exits_on_shutdown, exits_on_terminate
        self.terminated = self.closed = False
        self.waits = []

    def image(self):
        return self._image

    def wait(self, seconds):
        self.waits.append(seconds)
        return not self.alive

    def terminate(self):
        self.terminated = True
        if self.exits_on_terminate:
            self.alive = False
        return True

    def close(self):
        self.closed = True


class TestStopSequence:
    def _setup(self, data_dir, pid="4242", port=str(launcher.DEFAULT_PORT), token="t" * 43):
        d = data_dir / "launcher"
        d.mkdir(parents=True, exist_ok=True)
        (d / launcher.PID_FILE_NAME).write_text(f"{pid}\n{port}\n")
        if token is not None:
            (d / launcher.TOKEN_FILE_NAME).write_text(token)
        return d

    def _stop(self, tmp_path, proc, shutdown=None, ended=None, opened=None, **kw):
        py = str(tmp_path / "python.exe")

        def open_proc(pid):
            if opened is not None:
                opened.append(pid)
            return proc
        return launcher.stop_server(
            py, open_proc=open_proc,
            shutdown=shutdown or (lambda port, token: False),
            end_group=lambda n: (ended.append(n) if ended is not None else None) or False, **kw)

    def test_clean_shutdown_first(self, data_dir, tmp_path):
        d = self._setup(data_dir, port="8601")
        proc = _FakeProc(str(tmp_path / "python.exe"))
        asked, ended, opened = [], [], []

        def shutdown(port, token):
            asked.append((port, token))
            proc.alive = False       # the server exits by itself
            return True
        msg = self._stop(tmp_path, proc, shutdown, ended, opened)
        assert opened == [4242]
        assert asked == [(8601, "t" * 43)]
        assert not proc.terminated and proc.closed
        assert ended == [launcher.group_name()]      # leftover sweep always runs
        assert "clean shutdown" in msg
        assert not (d / launcher.PID_FILE_NAME).exists()
        assert not (d / launcher.TOKEN_FILE_NAME).exists()

    def test_forced_when_the_server_doesnt_stop_in_time(self, data_dir, tmp_path):
        self._setup(data_dir)
        proc = _FakeProc(str(tmp_path / "python.exe"))
        msg = self._stop(tmp_path, proc, lambda port, token: True, grace=1)
        assert proc.terminated and "ended" in msg
        assert proc.waits[0] == 1          # the grace period, through the handle

    def test_reports_a_stop_that_failed(self, data_dir, tmp_path):
        self._setup(data_dir)
        proc = _FakeProc(str(tmp_path / "python.exe"), exits_on_terminate=False)
        assert "Couldn't stop" in self._stop(tmp_path, proc)

    def test_forced_without_a_token(self, data_dir, tmp_path):
        self._setup(data_dir, token=None)
        proc = _FakeProc(str(tmp_path / "python.exe"))
        asked = []
        self._stop(tmp_path, proc, lambda *a: asked.append(a) or True)
        assert asked == [] and proc.terminated

    def test_already_gone_after_a_failed_request_is_clean(self, data_dir, tmp_path):
        # The shutdown request timed out, but the server acted on it.
        self._setup(data_dir)
        proc = _FakeProc(str(tmp_path / "python.exe"))

        def shutdown(port, token):
            proc.alive = False
            return False
        assert "clean shutdown" in self._stop(tmp_path, proc, shutdown)
        assert not proc.terminated

    def test_never_signals_a_process_that_isnt_ours(self, data_dir, tmp_path):
        self._setup(data_dir)
        proc = _FakeProc(r"C:\Windows\notepad.exe")
        asked = []
        msg = self._stop(tmp_path, proc, lambda *a: asked.append(a) or True)
        assert asked == [] and not proc.terminated and proc.closed
        assert "isn't running" in msg
        assert not (data_dir / "launcher" / launcher.PID_FILE_NAME).exists()

    def test_nothing_to_stop(self, data_dir, tmp_path):
        assert "isn't running" in self._stop(tmp_path, None)       # no pid file
        self._setup(data_dir, pid="not a number")
        assert "isn't running" in self._stop(tmp_path, None)
        self._setup(data_dir)
        assert "isn't running" in self._stop(tmp_path, None)       # pid no longer running

    def test_leftovers_are_ended_even_without_a_server(self, data_dir, tmp_path):
        msg = launcher.stop_server(str(tmp_path / "python.exe"), open_proc=lambda p: None,
                                   end_group=lambda n: True)
        assert "left running" in msg

    def test_open_process_is_a_no_op_off_windows(self):
        if os.name != "nt":
            assert launcher.open_process(os.getpid()) is None


class TestShutdownRequest:
    def test_posts_token_as_json_with_the_local_header(self, monkeypatch):
        seen = {}

        class Resp:
            status = 202

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout):
            seen["url"], seen["headers"], seen["data"] = req.full_url, dict(req.header_items()), req.data
            seen["method"], seen["timeout"] = req.get_method(), timeout
            return Resp()
        monkeypatch.setattr(launcher, "_local_open", fake_urlopen)
        assert launcher.request_clean_shutdown(8601, "tok") is True
        assert seen["url"] == "http://127.0.0.1:8601/api/system/shutdown"
        assert seen["method"] == "POST" and seen["data"] == b"{}" and seen["timeout"] == 5.0
        headers = {k.lower(): v for k, v in seen["headers"].items()}
        assert headers["x-baihe-shutdown-token"] == "tok"
        assert headers["x-baihe-local"] == "1"
        assert headers["content-type"] == "application/json"

    def test_loopback_calls_skip_any_proxy(self):
        import urllib.request
        # An empty ProxyHandler replaces the default one (which reads the
        # system proxy), so no proxy handler is left in the opener at all.
        assert not [h for h in launcher._LOOPBACK_OPENER.handlers
                    if isinstance(h, urllib.request.ProxyHandler) and h.proxies]
        assert "http_open" not in dir(urllib.request.ProxyHandler({}))

    def test_failure_is_false(self, monkeypatch):
        def boom(*a, **k):
            raise OSError("refused")
        monkeypatch.setattr(launcher, "_local_open", boom)
        assert launcher.request_clean_shutdown(launcher.DEFAULT_PORT, "tok") is False


class TestServerStartToken:
    def test_fresh_token_passed_to_the_server_and_kept_privately(self, data_dir, monkeypatch):
        seen = {}

        def fake_popen(cmd, **kwargs):
            seen["env"] = kwargs["env"]
            return _Proc()
        monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)
        launcher.start_server("py", {"A": "1"}, headless=True)
        token = (data_dir / "launcher" / launcher.TOKEN_FILE_NAME).read_text()
        assert len(token) >= 32 and seen["env"][launcher.SHUTDOWN_TOKEN_ENV] == token
        assert seen["env"]["A"] == "1"
        if os.name != "nt":
            assert oct((data_dir / "launcher" / launcher.TOKEN_FILE_NAME).stat().st_mode & 0o777) == "0o600"
        launcher.start_server("py", {}, headless=True)
        assert (data_dir / "launcher" / launcher.TOKEN_FILE_NAME).read_text() != token

    def test_server_env_names_this_installs_process_group(self):
        import process_guard
        env = launcher.server_env({})
        assert env[process_guard.GROUP_NAME_ENV] == launcher.group_name()
        assert env[process_guard.GROUP_NAME_ENV].startswith("Local\\BaiheStudio-")

    def test_server_env_turns_off_the_fortran_console_handler_unless_set(self):
        assert launcher.server_env({})["FOR_DISABLE_CONSOLE_CTRL_HANDLER"] == "1"
        assert launcher.server_env({"FOR_DISABLE_CONSOLE_CTRL_HANDLER": "0"})["FOR_DISABLE_CONSOLE_CTRL_HANDLER"] == "0"


class TestDataDirLockdown:
    class _Log:
        def __init__(self):
            self.text = ""

        def write(self, s):
            self.text += s

    def _run(self, calls, sid_out='"pc\\\\alex","S-1-5-21-1-2-3-1001"\r\n', rc=0):
        class R:
            def __init__(self, out="", code=0):
                self.stdout, self.returncode = out, code

        def run(cmd, **kw):
            calls.append(cmd)
            return R(sid_out) if cmd[0].lower().endswith("whoami.exe") else R(code=rc)
        return run

    def test_new_folder_outside_the_profile_is_limited_to_this_account(self, tmp_path):
        calls, log = [], self._Log()
        ok = postinstall.restrict_new_data_dir(tmp_path / "D-Baihe", True, log, run=self._run(calls),
                                               profile=str(tmp_path / "Users" / "alex"), is_windows=True)
        assert ok is True
        icacls = calls[-1]
        assert icacls[0].lower().endswith(os.path.join("system32", "icacls.exe"))
        assert icacls[1:3] == [str(tmp_path / "D-Baihe"), "/inheritance:r"]
        assert "*S-1-5-21-1-2-3-1001:(OI)(CI)F" in icacls
        assert "*S-1-5-18:(OI)(CI)F" in icacls and "*S-1-5-32-544:(OI)(CI)F" in icacls
        assert "Limited the data folder" in log.text

    @pytest.mark.parametrize("created,inside,windows", [(False, False, True), (True, True, True),
                                                        (True, False, False)])
    def test_left_alone(self, tmp_path, created, inside, windows):
        calls = []
        profile = tmp_path / "Users" / "alex"
        data = profile / "AppData" / "Local" / "Baihe Studio" if inside else tmp_path / "D-Baihe"
        assert postinstall.restrict_new_data_dir(data, created, self._Log(), run=self._run(calls),
                                                 profile=str(profile), is_windows=windows) is False
        assert calls == []

    def test_no_sid_means_no_change(self, tmp_path):
        calls, log = [], self._Log()
        assert postinstall.restrict_new_data_dir(tmp_path / "D", True, log, run=self._run(calls, sid_out=""),
                                                 profile=str(tmp_path / "P"), is_windows=True) is False
        assert len(calls) == 1 and calls[0][0].lower().endswith("whoami.exe")

    def test_undecodable_output_never_fails_the_install(self, tmp_path):
        def run(cmd, **kw):
            raise UnicodeDecodeError("cp1252", b"\x81", 0, 1, "undefined")
        assert postinstall.current_user_sid(run) is None
        log = self._Log()
        assert postinstall.restrict_new_data_dir(tmp_path / "D", True, log, run=run,
                                                 profile=str(tmp_path / "P"), is_windows=True) is False

    def test_decoding_is_tolerant(self, tmp_path):
        seen = []

        class R:
            stdout, returncode = '"pc\\k","S-1-5-21-9"', 0

        def run(cmd, **kw):
            seen.append(kw)
            return R()
        postinstall.restrict_new_data_dir(tmp_path / "D", True, self._Log(), run=run,
                                          profile=str(tmp_path / "P"), is_windows=True)
        assert seen and all(kw.get("errors") == "replace" for kw in seen)


class TestCreatedFlag:
    def test_marker_records_a_setup_created_folder(self, tmp_path, monkeypatch):
        app = tmp_path / "app"
        app.mkdir()
        m = postinstall.write_marker(app, tmp_path / "data", created=True)
        lines = m.read_text(encoding="utf-8-sig").splitlines()
        assert lines[0] == str(tmp_path / "data")
        assert postinstall.CREATED_FLAG_LINE in lines
        # portable.py still reads the path from it.
        monkeypatch.setattr(portable, "_INSTALLED_MARKER_PATH", str(m))
        monkeypatch.delenv(portable.DATA_DIR_ENV, raising=False)
        assert portable.data_dir() == str(tmp_path / "data")
        assert postinstall.CREATED_FLAG_LINE not in postinstall.write_marker(app, tmp_path / "d").read_text(
            encoding="utf-8-sig")

    def test_main_passes_the_flag(self, monkeypatch, tmp_path):
        seen = {}
        monkeypatch.setattr(postinstall, "run", lambda w, d, **flags: seen.update(flags) or 0)
        assert postinstall.main(["--wheels", "w", "--data-dir", str(tmp_path), "--data-dir-created"]) == 0
        assert (seen["created"], seen["new"], seen["first_install"]) == (True, False, False)
        assert postinstall.main(["--wheels", "w", "--data-dir", str(tmp_path), "--data-dir-created",
                                 "--data-dir-new", "--first-install"]) == 0
        assert (seen["created"], seen["new"], seen["first_install"]) == (True, True, True)


class TestDefaultPortIsDefinedOnce:
    """api/api_config.DEFAULT_PORT is the one place to change the default API
    port. The files below cannot import it (batch files, PowerShell, Vite,
    CI YAML, prose), so this fails when one of their literals drifts."""

    LITERAL_FILES = (
        "start.bat", "README.md", "docs/user-guide.md", "docs/user-guide-setup.md", "CLAUDE.md",
        "frontend/vite.config.ts", "frontend/src/report/capture.test.ts", "extension/popup.js",
        ".github/workflows/windows-installer.yml", ".github/workflows/windows-bootstrap.yml",
    )

    def test_launcher_uses_the_api_config_constant(self):
        from api import api_config
        assert launcher.DEFAULT_PORT is api_config.DEFAULT_PORT

    @pytest.mark.parametrize("rel", LITERAL_FILES)
    def test_literal_ports_match(self, rel):
        import re
        from api import api_config
        text = Path(ROOT, rel).read_text(encoding="utf-8")
        # 8601 is the "pick another port" example in the docs and start scripts;
        # 8611 is the e2e suite's own port (docs/user-guide-operations.md).
        ports = {int(p) for p in re.findall(r"\b86\d\d\b", text)} - {8601, 8611}
        assert ports == {api_config.DEFAULT_PORT}, f"{rel} disagrees with api_config.DEFAULT_PORT"


class TestPythonVersionMatchesTheInstaller:
    @pytest.mark.parametrize("workflow", ["tests.yml", "windows-bootstrap.yml", "windows-installer.yml"])
    def test_workflows_use_the_bundled_major_minor(self, workflow):
        import re
        import build_installer
        want = ".".join(build_installer.PYTHON_VERSION.split(".")[:2])
        text = Path(ROOT, ".github", "workflows", workflow).read_text(encoding="utf-8")
        found = re.findall(r'python-version:\s*"([^"]+)"', text)
        assert found and set(found) == {want}, f"{workflow} must test on Python {want}"


class TestFinishAppUpdate:
    """launcher.finish_app_update: an app-only update left unfinished is
    settled before anything starts from app\\ (installer/app_swap.py)."""

    @pytest.fixture
    def root(self, tmp_path, monkeypatch):
        from installer import app_swap
        root = tmp_path / "Baihe Studio"
        (root / "app").mkdir(parents=True)
        (root / "app" / "VERSION").write_text("0.1.0")
        (root / "manifest.json").write_text(json.dumps({"product": "Baihe Studio",
                                                        "app_version": "0.1.0"}))
        monkeypatch.setattr(launcher, "APP_DIR", root / "app")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv(app_swap.DEFER_ENV, raising=False)
        spawned = []
        monkeypatch.setattr(launcher, "spawn_app_update", spawned.append)
        return root, app_swap, spawned

    def test_nothing_to_do_without_a_journal(self, root):
        root, _, spawned = root
        assert launcher.finish_app_update(headless=False) is False
        assert spawned == []

    def test_a_queued_switch_is_handed_to_the_helper(self, root):
        root, sw, spawned = root
        sw.write_journal(root, sw.QUEUED, "0.1.0", "0.2.0", "0.1.0")
        assert launcher.finish_app_update(headless=False) is True
        assert spawned == [root]

    def test_a_queued_switch_waits_while_the_data_folder_is_missing(self, root, monkeypatch, tmp_path):
        root, sw, spawned = root
        sw.write_journal(root, sw.QUEUED, "0.1.0", "0.2.0", "0.1.0")
        monkeypatch.setenv(portable.DATA_DIR_ENV, str(tmp_path / "unplugged"))
        with pytest.raises(launcher.LaunchError, match="can't be found"):
            launcher.finish_app_update(headless=False)
        assert spawned == [] and sw.read_journal(root)["state"] == sw.QUEUED

    def test_a_queued_switch_waits_while_setup_is_open(self, root, monkeypatch):
        root, sw, spawned = root
        sw.write_journal(root, sw.QUEUED, "0.1.0", "0.2.0", "0.1.0")
        from installer import setup_lock
        monkeypatch.setattr(setup_lock, "setup_is_open", lambda mutexes=None: True)
        assert launcher.finish_app_update(headless=False) is False
        assert spawned == [] and sw.read_journal(root)["state"] == sw.QUEUED

    def test_a_lost_helper_copy_is_replaced_from_the_app(self, tmp_path, monkeypatch):
        from installer import app_swap as sw
        root = tmp_path / "Baihe Studio"
        (root / "app" / "installer").mkdir(parents=True)
        monkeypatch.setattr(launcher, "APP_DIR", root / "app")
        (root / "app" / "installer" / sw.HELPER_NAME).write_text("# helper\n")
        sw.write_journal(root, sw.QUEUED, "0.1.0", "0.2.0", "0.1.0")
        assert not (sw.work_dir(root) / sw.HELPER_NAME).exists()
        started = []
        monkeypatch.setattr(launcher.subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw)))
        launcher.spawn_app_update(root)
        assert (sw.work_dir(root) / sw.HELPER_NAME).read_text() == "# helper\n"
        ((cmd, kw),) = started
        assert str(sw.work_dir(root) / sw.HELPER_NAME) in cmd and "apply" in cmd

    def test_the_start_right_after_queueing_leaves_it_for_the_next(self, root, monkeypatch):
        root, sw, spawned = root
        sw.write_journal(root, sw.QUEUED, "0.1.0", "0.2.0", "0.1.0")
        monkeypatch.setenv(sw.DEFER_ENV, "1")
        assert launcher.finish_app_update(headless=False) is False
        assert spawned == [] and sw.DEFER_ENV not in os.environ
        assert sw.read_journal(root)["state"] == sw.QUEUED

    @pytest.mark.parametrize("state,refused", [("switching", True), ("checking", False)])
    def test_a_start_while_the_helper_works_waits_only_until_its_own_start(self, root,
                                                                           monkeypatch, state,
                                                                           refused):
        # While the helper replaces the packages a server must not load them;
        # from "checking" on, the start asking is the helper's own.
        root, sw, _ = root
        sw.write_journal(root, state, "0.1.0", "0.2.0", "0.1.0", step=2, packages=True)
        monkeypatch.setattr(sw, "recover", lambda root, stop=None: "busy")
        if refused:
            with pytest.raises(launcher.LaunchError, match="installing an update"):
                launcher.finish_app_update(headless=False)
        else:
            assert launcher.finish_app_update(headless=False) is False

    def test_an_interrupted_check_is_rolled_back_after_stopping_the_server(self, root):
        root, sw, _ = root
        os.rename(root / "app", root / "app-0.1.0")
        (root / "app").mkdir()
        (root / "app" / "VERSION").write_text("0.2.0")
        sw.write_journal(root, sw.CHECKING, "0.1.0", "0.2.0", "0.1.0")
        stopped = []
        assert launcher.finish_app_update(headless=False, stop=lambda: stopped.append(1)) is False
        assert stopped == [1]
        assert (root / "app" / "VERSION").read_text() == "0.1.0"
        assert sw.read_result(root)["code"] == "recovered"

    def test_an_update_it_cant_settle_stops_the_start(self, root):
        root, sw, _ = root
        os.rename(root / "app", root / "app-0.1.0")
        (root / "app-update").mkdir()
        (root / "app-update" / "swap.json").write_text("{}")
        with pytest.raises(launcher.LaunchError, match="installer again"):
            launcher.finish_app_update(headless=False)
