"""
installer/launcher.py -- what the installed app's Start-menu shortcut runs
(the Windows installer).

The installed layout is `<install dir>\\python\\` (the bundled embeddable
Python), `<install dir>\\app\\` (the code, including the prebuilt React app
in `frontend\\dist`) and this file at `app\\installer\\launcher.py`. The
shortcut runs it with the bundled `pythonw.exe`, so there's no console
window of its own; errors are shown in a message box.

It does what start.bat does for a source checkout, minus the setup the
installer already did: if the app server already answers on
http://127.0.0.1:<port>/api/health, it just opens a window on it; otherwise
it starts `python -m api` (loopback only) in its own minimized console
window -- closing that window stops the app -- waits for /api/health, and
opens the app in its own window (Edge app mode, then Chrome, then the
default browser).

The port: when Baihe Studio's boot service is installed for this install,
the one it stores (installer/service.py, changed only with `service.py
set-port`), so the launcher finds the service rather than starting a second
server on the same data folder; otherwise (no service, or a service that
belongs to another install) BAIHE_API_PORT, or 8600 when that isn't set.

    launcher.py               start (if needed) and open a window
    launcher.py --no-browser  start (if needed), wait for /api/health, exit;
                              the server runs with no window and logs to
                              <data>\\launcher\\server.log (the CI smoke test)
    launcher.py --stop        stop the server this launcher started, and
                              everything it started (the uninstaller and the
                              upgrade path run this too): a clean shutdown
                              first (running jobs are cancelled), then, after
                              a grace period, a forced one; the server's Job
                              Object ends any child process left

Standard library only: it runs before anything else is known to work.
"""

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import portable  # noqa: E402 -- needs APP_DIR on sys.path first
import process_guard  # noqa: E402
from api.api_config import DEFAULT_PORT  # noqa: E402 -- standard library only, so safe this early
from lib import file_lock, storage_errors  # noqa: E402 -- standard library only
from lib.pid import pid_alive as _pid_alive  # noqa: E402

APPLY_PENDING_SECONDS = 3600 + 300     # pending_install's own overall limit plus margin
HEALTH_TRIES = 300         # seconds; a new version compiles every .pyc and first copies the library
PID_FILE_NAME = "server.pid"
TOKEN_FILE_NAME = "shutdown.token"
SHUTDOWN_TOKEN_ENV = "BAIHE_SHUTDOWN_TOKEN"   # services/shutdown_service.py
STOP_GRACE_SECONDS = 10.0  # the server gives jobs 6 s, uvicorn up to 3 s more
FORCE_WAIT_SECONDS = 10.0
START_LOCK_NAME = "starting.lock"
START_LOCK_STALE_SECONDS = HEALTH_TRIES + 30
SERVER_LOG_NAME = "server.log"
START_REFUSAL_NAME = "start_refused.txt"
START_REFUSAL_ENV = "BAIHE_START_REFUSAL_FILE"   # api/__main__.py
MAX_REFUSAL_CHARS = 2000

# pip settings from the user's own environment that would make the
# bundled interpreter's installs (Diagnostics' Install buttons run
# `python -m pip` inside the server) fail or land somewhere else.
_PIP_ENV_TO_DROP = ("PIP_USER", "PIP_REQUIRE_VIRTUALENV", "PIP_TARGET", "PIP_PREFIX")


class LaunchError(Exception):
    """A plain-words reason the app couldn't be started."""


def group_name() -> str:
    """This install's Job Object name (process_guard.py)."""
    return process_guard.group_name_for(APP_DIR.parent)


def launcher_dir() -> Path:
    """`<data>\\launcher`: the pid file, start lock and logs. Not user
    data; the uninstaller removes those files by name."""
    return Path(portable.data_dir()) / "launcher"


def server_env(base=None) -> dict:
    """The environment the server runs with. Loopback only, whatever the
    caller's environment says (no LAN access until remote access is set
    up on purpose, docs/remote-access-decision.md); the PC-only API-key
    form on unless BAIHE_API_ALLOW_KEY_WRITES was set; the default port unless
    BAIHE_API_PORT was set. Same as start.bat."""
    env = dict(os.environ if base is None else base)
    env["BAIHE_API_HOST"] = "127.0.0.1"
    env.setdefault("BAIHE_API_ALLOW_KEY_WRITES", "1")
    env.setdefault("BAIHE_API_PORT", str(DEFAULT_PORT))
    env["PYTHONNOUSERSITE"] = "1"
    env[process_guard.GROUP_NAME_ENV] = group_name()
    process_guard.disable_fortran_ctrl_handler(env)
    for name in _PIP_ENV_TO_DROP:
        env.pop(name, None)
    return env


def port_from_env(env) -> int:
    try:
        port = int(str(env.get("BAIHE_API_PORT", DEFAULT_PORT)).strip())
    except ValueError:
        raise LaunchError(f"BAIHE_API_PORT must be a port number, like {DEFAULT_PORT}.")
    if not 1 <= port <= 65535:
        raise LaunchError("BAIHE_API_PORT must be between 1 and 65535.")
    return port


# installer/service.py's admin-only folder and its config.json, which users
# can read. The ports the service refuses besides being out of range
# (installer/service.api_port_problem): the extension bridge's
# and the default household port.
SERVICE_CONFIG_PATH = ("Baihe Studio Services", "helper", "config.json")
SERVICE_REFUSED_PORTS = (8756, 8610)


def service_config_file():
    """Where the boot service stores its port, or None off Windows."""
    if os.name != "nt":
        return None
    program_files = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles")
    return os.path.join(program_files, *SERVICE_CONFIG_PATH) if program_files else None


def _norm(path) -> str:
    # The same comparison service.py makes on its config's install_root.
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


def _same_folder(a, b) -> bool:
    """Whether two paths name the same folder: the same text after
    normalising, or the same folder on disk (short 8.3 names, junctions)."""
    if _norm(a) == _norm(b):
        return True
    try:
        return os.path.samefile(str(a), str(b))
    except (OSError, ValueError):
        return False


def service_port(config_file=None, install_root=None):
    """The installed boot service's port, or None when there is no service
    for this install: no config.json, one that can't be read, or one whose
    install_root is another install's (that service serves another data
    folder). For this install's service, the stored port parsed as strictly
    as service.stored_api_port, with the same fallback: the default when no
    port is stored (a service from before the port could be chosen) or the
    stored one is unusable."""
    path = service_config_file() if config_file is None else config_file
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    root = APP_DIR.parent if install_root is None else install_root
    if (not isinstance(data, dict) or not isinstance(data.get("install_root"), str)
            or not _same_folder(data["install_root"], root)):
        return None
    port = data.get("api_port", DEFAULT_PORT)
    if (not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535
            or port in SERVICE_REFUSED_PORTS):
        return DEFAULT_PORT
    return port


def app_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/"


# Loopback calls never go through a proxy: Windows' system proxy doesn't
# skip 127.0.0.1 by itself, and the shutdown token must only ever reach
# this PC's own server.
_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _local_open(req, timeout):
    return _LOOPBACK_OPENER.open(req, timeout=timeout)


def health_ok(port: int, timeout: float = 1.0) -> bool:
    try:
        with _local_open(f"{app_url(port)}api/health", timeout) as r:
            return r.status == 200
    except Exception:
        return False


# A server that is busy (a long page read, say) can take far longer than the
# 1 s probe to answer; only a port that is held earns the longer wait, so a
# stopped app still starts fast.
BUSY_HEALTH_SECONDS = 20.0


def app_answers(port: int) -> bool:
    if health_ok(port):
        return True
    return port_open(port) and health_ok(port, BUSY_HEALTH_SECONDS)


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def console_python() -> str:
    """The bundled python.exe (a console interpreter, so the server gets
    a window), even when this launcher itself runs under pythonw.exe."""
    exe = Path(sys.executable)
    candidate = exe.with_name("python.exe")
    return str(candidate if candidate.is_file() else exe)


def server_command(python_exe: str) -> list:
    # -s: never pick up packages from the user's own Python install.
    return [python_exe, "-s", "-m", "api"]


def _write_private(path: Path, text: str) -> None:
    path.write_text(text, encoding="ascii")
    if os.name != "nt":
        os.chmod(path, 0o600)


def start_server(python_exe: str, env: dict, headless: bool):
    """Starts `python -m api` detached from this launcher, with a fresh
    one-time shutdown token (kept in <data>\\launcher\\shutdown.token for
    --stop). Interactive: its own minimized console window. Headless: no
    window, output to <data>\\launcher\\server.log."""
    ldir = launcher_dir()
    ldir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    _write_private(ldir / TOKEN_FILE_NAME, token)
    refusal = ldir / START_REFUSAL_NAME
    refusal.unlink(missing_ok=True)   # an old one would explain this start wrongly
    env = dict(env, **{SHUTDOWN_TOKEN_ENV: token, START_REFUSAL_ENV: str(refusal)})
    kwargs = {"cwd": str(APP_DIR), "env": env, "close_fds": True}
    log = None
    if os.name == "nt":
        if headless:
            kwargs["creationflags"] = (subprocess.CREATE_NO_WINDOW
                                       | subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 7   # SW_SHOWMINNOACTIVE
            kwargs["startupinfo"] = si
            kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    else:
        kwargs["start_new_session"] = True
    if headless or os.name != "nt":
        log = open(ldir / SERVER_LOG_NAME, "ab")
        kwargs["stdout"] = log
        kwargs["stderr"] = subprocess.STDOUT
        kwargs["stdin"] = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(server_command(python_exe), **kwargs)
    finally:
        if log is not None:
            log.close()
    return proc


def pending_install_file() -> Path:
    return Path(portable.data_dir()) / "pending_install" / "pending.json"


def apply_lock_file() -> Path:
    return pending_install_file().with_name("apply.lock")


def _apply_running() -> bool:
    # A start whose apply already took pending.json away is still running pip.
    try:
        if time.time() - apply_lock_file().stat().st_mtime >= APPLY_PENDING_SECONDS + 120:
            return False
    except OSError:
        return False
    # Closing pip's console or a crash leaves a fresh lock behind for the next
    # hour; its pid says nobody holds it. A lock without a readable pid keeps
    # the age rule alone.
    try:
        pid = json.loads(apply_lock_file().read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return True
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        return _pid_alive(pid)
    return True


def _restore_owed() -> bool:
    # An apply killed mid-pip leaves no pending file and a dead lock, but the
    # next start must still run the apply step to put its packages back.
    try:
        import pending_install
        return pending_install.restore_owed()
    except Exception:       # noqa: BLE001 -- the server start comes first
        return False


def apply_pending_install(python_exe: str, env: dict, headless: bool) -> None:
    """Runs an install queued from Diagnostics before the server starts, while
    none of its files are loaded (Windows can't replace those). It has its own
    console window so the wait is visible, never raises, and is bounded by its
    own overall timeout, after which the server starts anyway. While another
    start's apply is running it waits for that one, so the server never loads
    numpy or cv2 under a pip that is replacing them."""
    queued = pending_install_file().is_file()
    owed = _restore_owed()
    if not queued and not _apply_running() and not owed:
        return
    if headless and owed:
        print("Putting back packages from an install that did not finish before starting the server.")
    elif headless and not queued:
        # No window shows the wait, and the server doesn't start until it ends.
        print("Waiting for an install from an earlier start to finish before starting the server.")
    kwargs = {"cwd": str(APP_DIR), "env": env}
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.CREATE_NO_WINDOW if headless
                                   else subprocess.CREATE_NEW_CONSOLE)
    try:
        subprocess.run([python_exe, "-s", "-m", "pending_install"],
                       timeout=APPLY_PENDING_SECONDS, **kwargs)
    except (OSError, subprocess.SubprocessError):
        pass


def server_running() -> bool:
    """Whether a server has this data folder: also one still updating the
    library, which holds no port yet (api/__main__.py takes the lock first)."""
    try:
        with file_lock.hold(portable.server_lock_path(), timeout=0):
            return False
    except file_lock.LockTimeout:
        return True
    except OSError:
        return False   # no launcher folder yet, or one this account can't write to


def record_pid(proc, port: int = DEFAULT_PORT) -> bool:
    """Records `proc`'s pid (and port) for --stop, but only while it's
    still running: if it already exited, the pid file keeps pointing at the
    server that was started before it."""
    if proc is None or proc.poll() is not None:
        return False
    ldir = launcher_dir()
    ldir.mkdir(parents=True, exist_ok=True)
    (ldir / PID_FILE_NAME).write_text(f"{proc.pid}\n{port}\n", encoding="ascii")
    return True


def acquire_start_lock(now=time.time) -> bool:
    """True if this launcher may start the server. A second click while a
    first start is still compiling gets False and just waits for health,
    rather than starting a second server that loses the port and leaves
    --stop pointing at the wrong pid. A lock older than the health wait is
    stale (a launcher that crashed) and is taken over."""
    ldir = launcher_dir()
    ldir.mkdir(parents=True, exist_ok=True)
    lock = ldir / START_LOCK_NAME
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if now() - lock.stat().st_mtime < START_LOCK_STALE_SECONDS:
                    return False
                lock.unlink()
            except FileNotFoundError:
                pass
    return False


def release_start_lock() -> None:
    try:
        (launcher_dir() / START_LOCK_NAME).unlink()
    except FileNotFoundError:
        pass


def wait_for_health(port: int, alive=None, tries: int = HEALTH_TRIES, sleep=time.sleep) -> bool:
    for _ in range(tries):
        if health_ok(port):
            return True
        if alive is not None and not alive():
            return False   # the server already exited; waiting longer won't help
        sleep(1)
    return health_ok(port)


def take_start_refusal():
    """The sentence the server left when it refused to start, or None. Read
    once: the file is removed so a later failure is not explained by it."""
    path = launcher_dir() / START_REFUSAL_NAME
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    try:
        path.unlink()
    except OSError:
        pass
    return text[:MAX_REFUSAL_CHARS] or None


def browser_candidates(env=None) -> list:
    env = os.environ if env is None else env
    pf = env.get("ProgramFiles", r"C:\Program Files")
    pf86 = env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = env.get("LOCALAPPDATA", "")
    edge = [rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
            rf"{pf}\Microsoft\Edge\Application\msedge.exe",
            rf"{local}\Microsoft\Edge\Application\msedge.exe"]
    chrome = [rf"{pf}\Google\Chrome\Application\chrome.exe",
              rf"{pf86}\Google\Chrome\Application\chrome.exe",
              rf"{local}\Google\Chrome\Application\chrome.exe"]
    return edge + chrome


def find_app_browser(candidates=None, exists=os.path.isfile):
    """The first Edge/Chrome that exists (Edge first, same order as
    start.bat), or None."""
    for path in (browser_candidates() if candidates is None else candidates):
        if path and exists(path):
            return path
    return None


def open_window(url: str) -> None:
    browser = find_app_browser()
    if browser:
        subprocess.Popen([browser, f"--app={url}"], close_fds=True)
        return
    import webbrowser
    webbrowser.open(url)


class _WinProcess:
    """One process, opened once by handle. Checking its image, waiting for
    it and ending it all go through that handle, so none of them can ever
    reach a different process that Windows later gives the same pid."""

    def __init__(self, handle, kernel32):
        self._h, self._k = handle, kernel32

    def image(self):
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not self._k.QueryFullProcessImageNameW(self._h, 0, buf, ctypes.byref(size)):
            return None
        return buf.value

    def wait(self, seconds: float) -> bool:
        """True once the process has exited (0 = just check)."""
        return self._k.WaitForSingleObject(self._h, max(0, int(seconds * 1000))) == 0

    def terminate(self) -> bool:
        return bool(self._k.TerminateProcess(self._h, 1))

    def close(self):
        self._k.CloseHandle(self._h)


def open_process(pid: int):
    """A _WinProcess for `pid`, or None (not running, not ours to open, or
    not Windows)."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                             ctypes.POINTER(wintypes.DWORD))
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE | PROCESS_TERMINATE
    handle = k.OpenProcess(0x1000 | 0x00100000 | 0x0001, False, int(pid))
    return _WinProcess(handle, k) if handle else None


def _same_file(a, b) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _read_pid_file():
    """(pid, port) from the pid file, or (None, None)."""
    try:
        lines = (launcher_dir() / PID_FILE_NAME).read_text(encoding="ascii").split()
        pid = int(lines[0])
        port = int(lines[1]) if len(lines) > 1 else DEFAULT_PORT
        return pid, port
    except (OSError, ValueError, IndexError):
        return None, None


def request_clean_shutdown(port: int, token: str, timeout: float = 5.0) -> bool:
    """Asks the server to cancel its jobs and exit (POST /api/system/shutdown
    with the token it was started with). False if it didn't accept."""
    req = urllib.request.Request(
        f"{app_url(port)}api/system/shutdown", data=b"{}", method="POST",
        headers={"Content-Type": "application/json", "X-Baihe-Local": "1",
                 "X-Baihe-Shutdown-Token": token})
    try:
        with _local_open(req, timeout) as r:
            return r.status == 202
    except Exception:
        return False


def stop_server(python_exe=None, open_proc=open_process, shutdown=request_clean_shutdown,
                end_group=process_guard.terminate_group, grace: float = STOP_GRACE_SECONDS,
                force_wait: float = FORCE_WAIT_SECONDS) -> str:
    """Stops the server this launcher started and everything it started.

    1. A clean shutdown: the server cancels its jobs (the normal cancel
       path) and exits, within `grace` seconds.
    2. If it's still running after that: end it.
    3. Always: end this install's Job Object (process_guard), which takes
       any leftover child process (ffmpeg, Chromium, pip...) with it.

    The recorded pid is opened once and used only through that handle, and
    only when the process really is this install's own python.exe: a stale
    pid file whose number Windows has reused for another program, before or
    during the stop, never leads to that program being signalled. Returns a
    plain-words result; never raises for "nothing to stop"."""
    python_exe = python_exe or console_python()
    try:
        ldir = launcher_dir()
    except portable.UnknownDataDirError as e:
        # No pid file to find, but Setup runs this just before it repairs the marker,
        # and it can't replace files a leftover process holds.
        end_group(group_name())
        return str(e)
    pid, port = _read_pid_file()
    proc = open_proc(pid) if pid is not None else None
    how = None
    try:
        image = proc.image() if proc is not None else None
        if image and _same_file(image, python_exe):
            try:
                token = (ldir / TOKEN_FILE_NAME).read_text(encoding="ascii").strip()
            except OSError:
                token = ""
            if (token and shutdown(port, token) and proc.wait(grace)) or proc.wait(0):
                how = "clean"
            else:
                proc.terminate()
                how = "forced" if proc.wait(force_wait) else "failed"
    finally:
        if proc is not None:
            proc.close()
    leftovers = end_group(group_name())
    for name in (PID_FILE_NAME, TOKEN_FILE_NAME):
        (ldir / name).unlink(missing_ok=True)
    if how == "clean":
        return "Stopped Baihe Studio's server (clean shutdown)."
    if how == "forced":
        return "Stopped Baihe Studio's server (it didn't stop in time, so it was ended)."
    if how == "failed":
        return ("Couldn't stop Baihe Studio's server. Close its window, or end python.exe "
                "in Task Manager.")
    if leftovers:
        return "Stopped processes Baihe Studio had left running."
    return "Baihe Studio's server isn't running."


def show_message(text: str, error: bool = True, headless: bool = False) -> None:
    """A message box under pythonw.exe (no console to print to); stderr
    otherwise, and always when headless (a box nobody can click would
    hang an unattended run)."""
    if headless or (sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)()):
        if sys.stderr is not None:
            print(text, file=sys.stderr)
        return
    if os.name == "nt":
        try:
            import ctypes
            flags = 0x10 if error else 0x40   # MB_ICONERROR / MB_ICONINFORMATION
            ctypes.windll.user32.MessageBoxW(None, text, "Baihe Studio", flags)
            return
        except Exception:
            pass
    if sys.stderr is not None:
        print(text, file=sys.stderr)


def _port_busy_message(port: int, url: str, stored) -> str:
    fix = ("move Baihe Studio's service to another port with \"Baihe Studio "
           "service\" in the Start menu" if stored is not None else
           "set BAIHE_API_PORT to another port (for example 8601) and try again")
    return (f"Something else is already using port {port}, and it isn't Baihe Studio "
            f"({url}api/health doesn't answer). Close that program, or {fix}.")


def start_failed_message(exc: OSError) -> str:
    # Not storage_errors' other sentences: they point at the app log, which
    # nothing here writes to.
    if storage_errors.classify(exc) is storage_errors.DISK_FULL:
        reason, where = storage_errors.DISK_FULL.message, ""
    else:
        reason = exc.strerror or type(exc).__name__
        where = f" ({exc.filename})" if exc.filename else ""
    return f"Baihe Studio couldn't start: {reason.rstrip('.')}{where}."


def spawn_app_update(root) -> None:
    """Starts the copied swap helper detached; it stops nothing (no server is
    up yet), switches, starts the new version and opens its window."""
    import shutil
    from installer import app_swap
    helper = app_swap.work_dir(root) / app_swap.HELPER_NAME
    if not helper.is_file():
        # Its copy was lost (cleaned up, or never finished copying); app\
        # is still the version that shipped one, and the copy runs from
        # outside the folder it renames.
        shutil.copyfile(APP_DIR / "installer" / app_swap.HELPER_NAME, helper)
    kwargs = {"cwd": str(app_swap.work_dir(root)), "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(app_swap.helper_command(root, "apply"), **kwargs)


def finish_app_update(headless: bool, stop=None) -> bool:
    """An app-only update left unfinished (docs/windows-installer-design.md,
    "App-only updates") is rolled back or completed before anything starts
    from app\\. True when a queued switch was handed to the helper, which
    starts the app itself."""
    from installer import app_swap
    root = APP_DIR.parent
    defer = os.environ.pop(app_swap.DEFER_ENV, "") == "1"
    if app_swap.read_journal(root) is None:
        return False
    # Windows won't rename the folder that is this process's current one
    # (the shortcut starts it in app\).
    os.chdir(root)
    outcome = app_swap.recover(root, stop=stop or stop_server)
    if outcome == "broken":
        raise LaunchError(app_swap.BROKEN_MESSAGE)
    if outcome == "busy" and (app_swap.read_journal(root) or {}).get("state") == app_swap.SWITCHING:
        # The helper is renaming app\ or replacing the Python packages (which
        # can take minutes): a server started now would load half of them.
        # From "checking" on, the start is the helper's own.
        raise LaunchError(app_swap.SWITCHING_MESSAGE)
    if outcome == "queued" and not defer and not headless:
        # The helper renames app\, which an open Setup is replacing; the switch
        # stays queued and the next start after Setup finds the journal gone.
        from installer.setup_lock import setup_is_open
        if setup_is_open():
            return False
        # Neither version can start without it, so the helper would undo a good
        # update and call both broken. Left queued, it switches once it is back.
        missing = portable.missing_data_dir_message()
        if missing:
            raise LaunchError(missing)
        spawn_app_update(root)
        return True
    return False


STILL_STARTING_MESSAGE = (
    "Baihe Studio is still starting. The first start of a new version can take a while with a large library, "
    "so try again in a few minutes. If it never opens, choose \"Stop Baihe Studio\" in the Start menu and start "
    "it again.")


def launch(headless: bool = False) -> int:
    if finish_app_update(headless):
        return 0
    env = server_env()
    stored = service_port()
    if stored is not None:
        # The service's port wins over BAIHE_API_PORT, also when the launcher
        # starts the server itself (the service is stopped).
        env["BAIHE_API_PORT"] = str(stored)
    port = port_from_env(env)
    url = app_url(port)
    if not app_answers(port):
        if not portable.is_installed() and not os.environ.get(portable.DATA_DIR_ENV, "").strip():
            # Without app\INSTALLED (an interrupted upgrade) the server would
            # keep the library in the program folder, which Setup replaces.
            raise LaunchError("Baihe Studio's install is incomplete. Run the installer again to "
                              "repair it; your data is kept.")
        # Before anything below makes its own file in the data folder.
        missing = portable.missing_data_dir_message()
        if missing:
            raise LaunchError(missing)
        # A server that has the library but doesn't answer is still opening it, or was
        # stopped a moment ago and is ending its jobs: then this click starts the app.
        if server_running() and not wait_for_health(port, server_running) and server_running():
            raise LaunchError(STILL_STARTING_MESSAGE)
        # Before the start lock: a long install must not outlast the lock's
        # staleness window and let a second click start a second server.
        # Never while something holds the port, or a server is still opening the
        # library: a server that is up but not yet healthy has numpy and cv2
        # loaded, the files pip would replace.
        if not port_open(port) and not server_running():
            apply_pending_install(console_python(), env, headless)
        if server_running() or not acquire_start_lock():
            # Another click or the boot service is already starting it; wait for
            # that one. A second server would overwrite its shutdown token.
            print("Baihe Studio is already starting; waiting for it.", flush=True)
            healthy = wait_for_health(port)
        else:
            try:
                if port_open(port):
                    raise LaunchError(_port_busy_message(port, url, stored))
                proc = start_server(console_python(), env, headless)
                # Before the wait: --stop must reach a server too slow for it.
                record_pid(proc, port)
                healthy = wait_for_health(port, lambda: proc.poll() is None)
            finally:
                release_start_lock()
        if not healthy:
            refusal = take_start_refusal()
            if refusal:
                raise LaunchError(refusal)
            if server_running():
                raise LaunchError(STILL_STARTING_MESSAGE)
            where = (launcher_dir() / SERVER_LOG_NAME) if headless else "the minimized server window"
            raise LaunchError(
                f"Baihe Studio's server didn't answer at {url}api/health. "
                f"Check {where} for the error. If the install looks incomplete, "
                "run the installer again to repair it.")
    if headless:
        print(f"/api/health is answering at {url}")
        return 0
    open_window(url)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Start Baihe Studio and open its window.")
    parser.add_argument("--no-browser", action="store_true",
                        help="start the server if needed and wait for it, but open no window")
    parser.add_argument("--stop", action="store_true",
                        help="stop the server this launcher started")
    args = parser.parse_args(argv)
    if args.stop:
        print(stop_server())
        return 0
    try:
        return launch(headless=args.no_browser)
    except LaunchError as e:
        show_message(str(e), headless=args.no_browser)
        return 1
    except OSError as e:
        # Under pythonw.exe an uncaught error goes nowhere: the shortcut
        # would just do nothing. A full disk or a data-folder file held by
        # an antivirus scan are the usual causes.
        show_message(start_failed_message(e), headless=args.no_browser)
        return 1


if __name__ == "__main__":
    sys.exit(main())
