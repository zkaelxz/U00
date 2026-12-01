"""Outside check that the app's admin port still answers; it logs an outage (and posts it to the app's Discord webhook) with the Caddy and app service states and never restarts a service (an external self-repair watchdog owns restarts). Run once a minute by a scheduled task (installer/install_port_watchdog.ps1)."""

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass

SERVICE = "BaiheStudio"
CADDY_SERVICE = "BaiheCaddy"
LOG_NAME = "watchdog.log"
STATE_NAME = "watchdog-state.json"
LOG_KEEP_BYTES = 512 * 1024
PAUSE_FLAG_NAME = "watchdog-pause.flag"
# The flag is written by an update that stops services; one left behind by a
# crashed update must not silence outage reports for good.
PAUSE_EXPIRE_SECONDS = 1800
CLOCK_SKEW_SECONDS = 60
# A first start of a new version may compile its .pyc files for minutes
# (installer/service_update.py HEALTH_WAIT_SECONDS is 300 s), and the service
# reads RUNNING from the moment its process exists, so an outage reported in
# that window would be noise.
START_PROTECT_SECONDS = 360
ENV_NAME = "BAIHE_DISCORD_WEBHOOK_URL"
# Same shape the app accepts (services/notification_service.py): the .env is user-writable and
# this runs as SYSTEM, so only a Discord webhook address is ever posted to.
DISCORD_HOSTS = frozenset({"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"})
DISCORD_PATH = re.compile(r"^/api/(?:v\d{1,2}/)?webhooks/\d{5,25}/[A-Za-z0-9_-]{20,200}/?$")
ENV_MAX_BYTES = 64 * 1024
ALERT_TIMEOUT = 10
UPDATE_SERVICE = "BaiheUpdate"
CREATE_NO_WINDOW = 0x08000000


@dataclass
class Config:
    failures_needed: int = 3


@dataclass
class State:
    failures: int = 0
    outage_started: float | None = None
    total_failures: int = 0
    total_skips: int = 0
    # One alert per outage, not one a minute.
    alerted: bool = False


def pause_flag_active(folder: str, now: float) -> bool:
    """True while an update that stopped services holds the pause flag; an
    older flag than PAUSE_EXPIRE_SECONDS is ignored."""
    try:
        age = now - os.path.getmtime(os.path.join(folder, PAUSE_FLAG_NAME))
    except OSError:
        return False
    return -CLOCK_SKEW_SECONDS <= age < PAUSE_EXPIRE_SECONDS


def decide(state: State, now: float, cfg: Config, *, api_ok: bool, service_running: bool,
           updating: bool = False, started_ago: float | None = None, paused: bool = False) -> str:
    """One minute's decision, changing `state`: OK, WAIT, NOT_RUNNING,
    UPDATING, STARTING, PAUSED or DOWN (only reported, never acted on).
    `started_ago` is the seconds since the service process started, if known."""
    if api_ok:
        state.failures = 0
        return "OK"
    if not service_running:
        # A stop by the owner or by an update is not an outage.
        state.failures = 0
        state.outage_started = None
        return "NOT_RUNNING"
    if paused or updating or (started_ago is not None and started_ago < START_PROTECT_SECONDS):
        state.failures = 0
        state.outage_started = None
        state.total_skips += 1
        return "PAUSED" if paused else "UPDATING" if updating else "STARTING"
    state.failures += 1
    state.total_failures += 1
    if state.outage_started is None:
        state.outage_started = now
    return "DOWN" if state.failures >= cfg.failures_needed else "WAIT"


def _is_link(path: str) -> bool:
    """A junction or symbolic link. This file runs alone from the admin copy,
    so it can't import the installer's own check."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # unreadable attributes can't clear it
    return bool(getattr(st, "st_file_attributes", 0) & 0x400) or stat.S_ISLNK(st.st_mode)


def webhook_url(data_dir: str | None) -> str | None:
    """The Discord webhook address the app is set up with, or None. Read from
    the .env only when neither it nor its folder is a link, and used only when
    it is a Discord webhook address."""
    if not data_dir:
        return None
    path = os.path.join(data_dir, ".env")
    if _is_link(data_dir) or _is_link(path):
        return None
    try:
        with open(path, "rb") as fh:
            raw = fh.read(ENV_MAX_BYTES)
    except OSError:
        return None
    utf16 = raw[:2] in (b"\xff\xfe", b"\xfe\xff") and raw[:4] != b"\xff\xfe\x00\x00"
    for line in raw.decode("utf-16" if utf16 else "utf-8-sig", errors="replace").splitlines():
        name, _, value = line.strip().partition("=")
        if name.strip() == ENV_NAME:
            value = value.strip().strip('"').strip("'")
            try:
                parts = urllib.parse.urlsplit(value)
                port = parts.port
            except ValueError:
                return None  # the .env is user-writable; a bad line must not stop the run
            if (parts.scheme == "https" and (parts.hostname or "").lower() in DISCORD_HOSTS
                    and port in (None, 443) and not parts.username and not parts.password
                    and not parts.query and not parts.fragment and DISCORD_PATH.match(parts.path)):
                return value
    return None


def send_alert(url: str, text: str) -> bool:
    """Posts a fixed-shape message to the Discord webhook; False when it could not be delivered."""
    request = urllib.request.Request(
        url, data=json.dumps({"content": text}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "baihe-port-watchdog"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=ALERT_TIMEOUT) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def port_answers(port: int) -> bool:
    # No proxy: a machine-wide proxy setting must not answer for loopback.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def _sc(*args: str) -> str:
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    # By full path: this runs as SYSTEM.
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "sc.exe") if sys.platform == "win32" else "sc"
    out = subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, creationflags=flags)
    return out.stdout


def service_state(name: str = SERVICE) -> str:
    for word in ("RUNNING", "STOPPED", "START_PENDING", "STOP_PENDING"):
        if word in _sc("query", name):
            return word
    return "UNKNOWN"


def update_in_progress() -> bool:
    # BaiheUpdate runs only for an app update or a package install.
    out = _sc("query", UPDATE_SERVICE)
    # State words, not the "STATE" label, which sc translates.
    return any(word in out for word in ("RUNNING", "START_PENDING", "STOP_PENDING", "PAUSED", "CONTINUE_PENDING"))


def service_started_ago(now: float) -> float | None:
    """Seconds since the BaiheStudio service process started, or None when
    that can't be read (then only the BaiheUpdate check protects a start)."""
    if sys.platform != "win32":
        return None
    try:
        return _process_age(now)
    except Exception:
        return None


def _process_age(now: float) -> float | None:
    import ctypes
    from ctypes import wintypes
    m = re.search(r"PID\s*:\s*(\d+)", _sc("queryex", SERVICE))
    if not m or int(m.group(1)) == 0:
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Without these, a handle is passed as a 32-bit int and breaks on 64-bit Windows.
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenProcess(0x1000, False, int(m.group(1)))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in (created, ended, kernel, user))):
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return now - (ticks / 1e7 - 11644473600)  # FILETIME is 100 ns since 1601
    finally:
        k32.CloseHandle(handle)


def load_state(path: str) -> State:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return State(**{k: v for k, v in data.items() if k in State.__dataclass_fields__})
    except (OSError, ValueError, TypeError):
        return State()


def save_state(path: str, state: State) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(asdict(state), fh)
    os.replace(tmp, path)


def write_log(folder: str, line: str) -> None:
    path = os.path.join(folder, LOG_NAME)
    try:
        if os.path.getsize(path) > LOG_KEEP_BYTES:
            os.replace(path, path + ".old")
    except OSError:
        pass
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + line + "\n")


def run_once(args, now: float | None = None) -> str:
    now = time.time() if now is None else now
    state_path = os.path.join(args.state_dir, STATE_NAME)
    state = load_state(state_path)
    cfg = Config(args.failures)
    api_ok = port_answers(args.api_port)
    running = service_state() == "RUNNING"
    was_down_since = state.outage_started
    updating = False if api_ok else update_in_progress()
    started_ago = None if api_ok or not running else service_started_ago(now)
    action = decide(state, now, cfg, api_ok=api_ok, service_running=running, updating=updating,
                    started_ago=started_ago, paused=not api_ok and pause_flag_active(args.state_dir, now))
    counts = f"failures_seen={state.total_failures} skips={state.total_skips} api_port={args.api_port}"
    if action == "OK":
        if was_down_since is not None:
            write_log(args.state_dir, f"RECOVERED {int(now - was_down_since)}s after the first failed check; {counts}")
        state.alerted = False
        state.outage_started = None
    elif action == "DOWN":
        states = f"{SERVICE} is {service_state()} and {CADDY_SERVICE} is {service_state(CADDY_SERVICE)}"
        write_log(args.state_dir, f"DOWN: {states}; nothing is restarted here; {counts}")
        if not state.alerted:
            url = webhook_url(args.data_dir)
            # Retried next minute when it could not be delivered.
            state.alerted = bool(url) and send_alert(
                url, f"Baihe Studio is not answering on its admin port ({states}). Nothing was restarted by the port watchdog.")
            write_log(args.state_dir, "ALERT sent to Discord" if state.alerted else "ALERT not sent (no webhook or no delivery)")
    elif action in ("UPDATING", "STARTING", "PAUSED"):
        write_log(args.state_dir, f"{action}: outage report skipped; {counts}")
    elif state.failures >= 1:
        write_log(args.state_dir, f"{action} (check {state.failures} of {cfg.failures_needed}); {counts}")
    save_state(state_path, state)
    return action


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    # Kept so a task registered by an earlier Setup, which passes them, still starts.
    p.add_argument("--data-dir", help="the folder that holds .env, for the Discord alert")
    p.add_argument("--dry-run", action="store_true", help="ignored")
    p.add_argument("--state-dir", required=True, help="admin-only folder for the log, state and pause flag")
    p.add_argument("--api-port", type=int, default=8600)
    p.add_argument("--failures", type=int, default=3)
    args = p.parse_args(argv)
    os.makedirs(args.state_dir, exist_ok=True)
    run_once(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
