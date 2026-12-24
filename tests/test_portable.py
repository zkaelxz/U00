"""
tests/test_portable.py -- Step 10's portable.py: is_portable() and
activate_portable_mode(). No real Windows launcher/shortcut behavior is
tested here (that's start.bat/make_shortcut.bat/uninstall.bat,
which the roadmap's own exit condition says can't be unit-tested --
they need a person at a real Windows machine) -- this covers the actual
Python-level logic those scripts and app.py/cli.py depend on.
"""
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import portable


class TestIsPortable:
    def test_off_by_default(self, monkeypatch, tmp_path):
        monkeypatch.setattr(portable, "_MARKER_PATH", str(tmp_path / "PORTABLE"))
        monkeypatch.delenv("BAIHE_PORTABLE", raising=False)
        monkeypatch.setattr(sys, "argv", ["app.py"])
        assert portable.is_portable() is False

    def test_marker_file_turns_it_on(self, monkeypatch, tmp_path):
        marker = tmp_path / "PORTABLE"
        marker.write_text("")
        monkeypatch.setattr(portable, "_MARKER_PATH", str(marker))
        monkeypatch.delenv("BAIHE_PORTABLE", raising=False)
        monkeypatch.setattr(sys, "argv", ["app.py"])
        assert portable.is_portable() is True

    def test_command_line_flag_turns_it_on(self, monkeypatch, tmp_path):
        monkeypatch.setattr(portable, "_MARKER_PATH", str(tmp_path / "PORTABLE"))
        monkeypatch.delenv("BAIHE_PORTABLE", raising=False)
        monkeypatch.setattr(sys, "argv", ["app.py", "--portable"])
        assert portable.is_portable() is True

    def test_env_var_turns_it_on(self, monkeypatch, tmp_path):
        monkeypatch.setattr(portable, "_MARKER_PATH", str(tmp_path / "PORTABLE"))
        monkeypatch.setattr(sys, "argv", ["app.py"])
        monkeypatch.setenv("BAIHE_PORTABLE", "1")
        assert portable.is_portable() is True
        monkeypatch.setenv("BAIHE_PORTABLE", "true")
        assert portable.is_portable() is True
        monkeypatch.setenv("BAIHE_PORTABLE", "0")
        assert portable.is_portable() is False


class TestActivatePortableMode:
    def _setup(self, monkeypatch, tmp_path, on: bool):
        monkeypatch.setattr(portable, "_MARKER_PATH", str(tmp_path / "PORTABLE"))
        monkeypatch.setattr(portable, "_INSTALLED_MARKER_PATH", str(tmp_path / "INSTALLED"))
        monkeypatch.delenv(portable.DATA_DIR_ENV, raising=False)
        monkeypatch.setattr(portable, "MODEL_CACHE_DIR", str(tmp_path / "model_cache"))
        monkeypatch.setattr(sys, "argv", ["app.py"])
        for var in portable._REDIRECTS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("BAIHE_PORTABLE", "1" if on else "0")

    def test_off_does_nothing(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path, on=False)
        assert portable.activate_portable_mode() is False
        assert "HF_HOME" not in os.environ
        assert not (tmp_path / "model_cache").exists()

    def test_on_creates_the_cache_dir_and_sets_every_redirect(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path, on=True)
        assert portable.activate_portable_mode() is True
        assert (tmp_path / "model_cache").is_dir()
        for var, subdir in portable._REDIRECTS.items():
            assert os.environ[var] == os.path.join(str(tmp_path / "model_cache"), subdir)

    def test_does_not_override_a_value_already_set(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path, on=True)
        monkeypatch.setenv("HF_HOME", "/already/set/by/the/user")
        portable.activate_portable_mode()
        assert os.environ["HF_HOME"] == "/already/set/by/the/user"
        # An unrelated redirect is still set normally.
        assert os.environ["TORCH_HOME"] == os.path.join(str(tmp_path / "model_cache"), "torch")


class TestDataDir:
    """Step 80b: where an installed copy keeps library/, .env and models."""

    def _setup(self, monkeypatch, tmp_path, marker_text=None):
        marker = tmp_path / "app" / "INSTALLED"
        marker.parent.mkdir(parents=True, exist_ok=True)
        if marker_text is not None:
            marker.write_text(marker_text, encoding="utf-8-sig")
        monkeypatch.setattr(portable, "_INSTALLED_MARKER_PATH", str(marker))
        monkeypatch.setattr(portable, "APP_DIR", str(tmp_path / "app"))
        monkeypatch.delenv(portable.DATA_DIR_ENV, raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))

    def test_source_checkout_keeps_data_next_to_the_code(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path)
        assert portable.is_installed() is False
        assert portable.data_dir() == str(tmp_path / "app")

    def test_installed_marker_names_the_data_dir(self, monkeypatch, tmp_path):
        data = tmp_path / "My Data"
        self._setup(monkeypatch, tmp_path, f"# comment\n\n{data}\n# more\n")
        assert portable.is_installed() is True
        assert portable.data_dir() == str(data)

    # Setup always writes a full path, so anything else is a damaged marker: a
    # power cut leaves it empty or full of zero bytes.
    @pytest.mark.parametrize("content", [b"", b"\0" * 64, b"\xff\xfe\xfd", b"# only a comment\n", b"..\\somewhere\n"])
    def test_a_damaged_marker_is_refused_instead_of_opening_the_default_folder(self, monkeypatch, tmp_path, content):
        self._setup(monkeypatch, tmp_path, "")
        (tmp_path / "app" / "INSTALLED").write_bytes(content)
        message = portable.missing_data_dir_message()
        assert "can't tell where your library is" in message and "installer" in message
        with pytest.raises(portable.UnknownDataDirError):
            portable.data_dir()

    def test_a_marker_that_cannot_be_opened_is_refused_too(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path, str(tmp_path / "data"))
        monkeypatch.setattr(portable, "open", lambda *a, **k: (_ for _ in ()).throw(
            PermissionError(13, "Permission denied")), raising=False)
        assert "can't tell where your library is" in portable.missing_data_dir_message()

    @pytest.mark.parametrize("marker", ["marker-data", ""])
    def test_env_var_overrides_everything(self, monkeypatch, tmp_path, marker):
        self._setup(monkeypatch, tmp_path, marker and str(tmp_path / marker))
        monkeypatch.setenv(portable.DATA_DIR_ENV, str(tmp_path / "env-data"))
        assert portable.data_dir() == str(tmp_path / "env-data")

    def test_installed_copy_redirects_model_caches_into_the_data_dir(self, monkeypatch, tmp_path):
        data = tmp_path / "data"
        self._setup(monkeypatch, tmp_path, str(data))
        monkeypatch.setattr(portable, "_MARKER_PATH", str(tmp_path / "PORTABLE"))
        monkeypatch.setenv("BAIHE_PORTABLE", "0")
        monkeypatch.setattr(sys, "argv", ["api"])
        for var in portable._REDIRECTS:
            monkeypatch.delenv(var, raising=False)
        assert portable.activate_portable_mode() is True
        for var, subdir in portable._REDIRECTS.items():
            assert os.environ[var] == os.path.join(str(data), "model_cache", subdir)
        assert (data / "model_cache").is_dir()

    def test_nothing_is_missing_for_a_checkout_or_an_existing_folder(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path)
        assert portable.missing_data_dir_message() == ""
        data = tmp_path / "data"
        data.mkdir()
        self._setup(monkeypatch, tmp_path, str(data))
        assert portable.missing_data_dir_message() == ""

    def test_a_missing_folder_is_named_and_not_created(self, monkeypatch, tmp_path):
        data = tmp_path / "unplugged" / "My Data"
        self._setup(monkeypatch, tmp_path, f"{data}\n")   # named by the INSTALLED marker
        message = portable.missing_data_dir_message()
        # Only Setup can point an installed copy at the folder's new place.
        assert f"({data}) can't be found" in message and "installer again and enter the folder it is in now" in message
        monkeypatch.setenv(portable.DATA_DIR_ENV, str(tmp_path / "env-data"))
        assert str(tmp_path / "env-data") in portable.missing_data_dir_message()
        assert not data.parent.exists() and not (tmp_path / "env-data").exists()

    def test_a_folder_the_service_wrapper_brought_back_still_counts_as_missing(self, monkeypatch, tmp_path):
        # Set up before its log moved out of the data folder, the wrapper makes
        # this before it starts Baihe, also where the real folder was renamed.
        data = tmp_path / "data"
        log = data / "library" / "logs" / "service"
        log.mkdir(parents=True)
        (log / "BaiheStudio.out.log").write_text("x")
        self._setup(monkeypatch, tmp_path, str(data))
        message = portable.missing_data_dir_message()
        assert f"({data})" in message and "only the background service's log" in message
        assert "installer again and enter the folder it is in now" in message
        (data / "launcher").mkdir()     # Setup's own, in every folder it made or used
        assert portable.missing_data_dir_message() == ""

    def test_an_empty_folder_made_by_hand_is_not_missing(self, monkeypatch, tmp_path):
        (tmp_path / "data" / "library").mkdir(parents=True)
        self._setup(monkeypatch, tmp_path, str(tmp_path / "data"))
        assert portable.missing_data_dir_message() == ""

    def test_a_file_in_place_of_the_folder_counts_as_missing(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path)
        (tmp_path / "data").write_text("")
        monkeypatch.setenv(portable.DATA_DIR_ENV, str(tmp_path / "data"))
        message = portable.missing_data_dir_message()
        assert "can't be found" in message and "create the folder again" in message
        assert "installer" not in message   # a source checkout has none to run

    def test_the_server_refuses_a_missing_folder_and_creates_nothing(self, tmp_path):
        missing = tmp_path / "unplugged" / "data"
        # list-users: the refusal covers the PC-only commands too, which open the same library.
        done = subprocess.run([sys.executable, "-m", "api", "list-users"], cwd=portable.APP_DIR,
                              env={**os.environ, portable.DATA_DIR_ENV: str(missing), "BAIHE_PORTABLE": "0"},
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 1
        assert done.stderr.strip().startswith("ERROR: Baihe Studio's data folder (")
        assert "Traceback" not in done.stderr
        assert list(tmp_path.iterdir()) == []

    def test_the_server_refuses_before_an_installed_copy_makes_its_model_cache(self, tmp_path):
        marker = tmp_path / "INSTALLED"
        missing = tmp_path / "unplugged"
        marker.write_text(str(missing), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != portable.DATA_DIR_ENV}
        start = ("import runpy, sys, portable; portable._INSTALLED_MARKER_PATH = sys.argv.pop(); "
                 "sys.argv.append('list-users'); runpy.run_module('api', run_name='__main__')")
        done = subprocess.run([sys.executable, "-c", start, str(marker)], cwd=portable.APP_DIR, env=env,
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 1 and f"({missing}) can't be found" in done.stderr
        assert not missing.exists()
        marker.write_bytes(b"")   # damaged: the default folder must not be opened instead
        env.update(LOCALAPPDATA=str(tmp_path / "Local"), HOME=str(tmp_path / "home"))
        done = subprocess.run([sys.executable, "-c", start, str(marker)], cwd=portable.APP_DIR, env=env,
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 1 and done.stderr.strip().startswith("ERROR: Baihe Studio can't tell")
        assert [p.name for p in tmp_path.iterdir()] == ["INSTALLED"]

    def test_start_bat_asks_before_the_minimized_server_window(self):
        with open(os.path.join(portable.APP_DIR, "start.bat"), encoding="utf-8") as fh:
            bat = fh.read()
        ask = re.search(r'^%PY% -c "([^"]*missing_data_dir_message[^"]*)"$', bat, re.M)
        assert ask and ask.start() < bat.index("%PY% -m pending_install") < bat.index("%PY% -m api\n")
        for folder, code in ((portable.APP_DIR, 0), (os.path.join(portable.APP_DIR, "no-such-folder"), 1)):
            done = subprocess.run([sys.executable, "-c", ask.group(1)], cwd=portable.APP_DIR, capture_output=True,
                                  text=True, env={**os.environ, portable.DATA_DIR_ENV: folder}, timeout=60)
            assert done.returncode == code and ("can't be found" in done.stderr) == bool(code)

    def test_only_the_marker_makes_an_install(self, monkeypatch, tmp_path):
        # The installed layout without app\INSTALLED (an interrupted
        # upgrade) is not taken for an install; the launcher refuses to
        # start it instead (test_installer_runtime).
        self._setup(monkeypatch, tmp_path)
        (tmp_path / "python").mkdir()
        (tmp_path / "python" / "python312._pth").write_text("")
        (tmp_path / "manifest.json").write_text("{}")
        assert portable.is_installed() is False

    def test_a_checkout_next_to_a_portable_python_is_not_an_install(self, monkeypatch, tmp_path):
        # A source checkout (which tracks installer/launcher.py) beside a
        # portable ..\python\python.exe keeps its data next to the code.
        self._setup(monkeypatch, tmp_path)
        (tmp_path / "python").mkdir()
        (tmp_path / "python" / "python.exe").write_text("")
        (tmp_path / "app" / "installer").mkdir()
        (tmp_path / "app" / "installer" / "launcher.py").write_text("")
        assert portable.is_installed() is False
        assert portable.data_dir() == str(tmp_path / "app")
        # A ._pth alone (no installer manifest) isn't enough either.
        (tmp_path / "python" / "python312._pth").write_text("")
        assert portable.is_installed() is False
