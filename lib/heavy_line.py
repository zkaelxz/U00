"""lib/heavy_line.py -- the one-at-a-time line for heavy jobs, kept in a small folder on the PC.

Not in library.db on purpose: test tools and older or newer checkouts must be
able to join without opening the live library or running its upgrades, and the
line must work while the app is down. A job takes the line by writing
`heavy-line.json` in the shared folder under a short guard file (every change
happens there, so waiters never clear each other's claims); it holds it for as
long as the command it started still runs, even if the wrapper that started it is
killed, so two heavy jobs never run at once because a place in line looked free.
Standard library plus lib.pid only.
"""

import contextlib
import json
import os
import time

from lib import pid as pid_lib

LINE_FILE = "heavy-line.json"
# A file another process is still writing is not an owner's death; this long without content is.
_PARTIAL_WRITE_GRACE_SECONDS = 5


_GUARD_FILE = "heavy-line.guard"
_GUARD_STALE_SECONDS = 10
_GUARD_WAIT_SECONDS = 5


FOLDER_ENV = "BAIHE_HEAVY_LINE_DIR"


def default_folder() -> str:
    """Where every job and the app meet with no setup: one fixed folder per PC, not under any
    checkout, so a test run from another copy of the code joins the same line."""
    override = os.environ.get(FOLDER_ENV, "").strip()
    if override:
        return os.path.abspath(override)
    if os.name == "nt" and os.environ.get("PROGRAMDATA"):
        return os.path.join(os.environ["PROGRAMDATA"], "Baihe Studio", "heavy-line")
    return os.path.join(os.path.expanduser("~"), ".baihe", "heavy-line")


def _path(folder: str) -> str:
    return os.path.join(folder, LINE_FILE)


def _retry(action, tries: int = 10):
    """Windows refuses to replace or delete a file another process has open for a moment (a waiter's
    read, a virus scan); that passes, so retry before giving up."""
    for attempt in range(tries):
        try:
            return action()
        except FileNotFoundError:
            raise
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.1)


@contextlib.contextmanager
def _guard(folder: str):
    """The only way to change the line file. A guard older than _GUARD_STALE_SECONDS belongs to a
    process that died inside it (the work under it takes milliseconds)."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, _GUARD_FILE)
    deadline = time.monotonic() + _GUARD_WAIT_SECONDS
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > _GUARD_STALE_SECONDS:
                    os.unlink(path)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("the heavy-job line is busy")
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)


def _read(path: str):
    """The record; None when there is no file; {} when it is not valid JSON (junk). Any other read
    problem raises, so a live holder's file is never mistaken for junk."""
    try:
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        return record if isinstance(record, dict) else {}
    except FileNotFoundError:
        return None
    except ValueError:
        return {}


def _process(pid: int) -> dict:
    return {"pid": pid, "token": pid_lib.process_start_token(pid)}


def _process_alive(entry) -> bool:
    try:
        pid = int(entry["pid"])
    except (KeyError, TypeError, ValueError):
        return False
    if not pid_lib.pid_alive(pid):
        return False
    token = entry.get("token")
    # The start token tells a reused pid from the original process.
    return token is None or pid_lib.process_start_token(pid) in (None, token)


def _held(record) -> bool:
    """True while the holder's wrapper or its command still runs."""
    processes = (record or {}).get("processes")
    return isinstance(processes, list) and any(_process_alive(p) for p in processes)


def _store(path: str, record: dict) -> None:
    temp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(temp, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        _retry(lambda: os.replace(temp, path))
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp)


def read(folder: str) -> dict | None:
    """The job holding the line right now, or None: {name, need_mb, since, description}."""
    try:
        record = _read(_path(folder))
    except OSError:
        return None
    if record is None or not _held(record) or not record.get("name"):
        return None
    return {key: record.get(key) for key in ("name", "need_mb", "since", "description")}


def try_take(folder: str, name: str, need_mb: float, *, floor_mb: float = 0.0,
             free_mb: float | None = None, description: str | None = None):
    """Claims the line for this process. None when taken, else the plain-words
    reason it must wait. `free_mb` is the RAM free now (None = unreadable, which
    never blocks: a guess must not stop a job that would have worked)."""
    path = _path(folder)
    try:
        with _guard(folder):
            record = _read(path)
            if record is not None and _held(record):
                return f"waiting for '{record.get('name') or 'another job'}' to finish"
            if free_mb is not None and free_mb - need_mb < floor_mb:
                return (f"waiting for RAM: {free_mb / 1024:.1f} GB free, need {need_mb / 1024:.1f} GB "
                        f"and {floor_mb / 1024:.1f} GB left over")
            _store(path, {"name": name, "need_mb": need_mb, "description": description,
                          "since": time.time(), "processes": [_process(os.getpid())]})
            return None
    except (TimeoutError, OSError):
        return "waiting: the line could not be read or written just now"


def attach_command(folder: str, name: str, pid: int) -> None:
    """Records the started command's pid so the line stays held while it runs even if this process
    dies. Raises when it cannot, so the caller never runs a command the line does not know about."""
    path = _path(folder)
    with _guard(folder):
        record = _read(path)
        if not record or record.get("name") != name or not _mine(record):
            raise RuntimeError("the heavy-job line is no longer held by this job")
        record["processes"] = [_process(os.getpid()), _process(pid)]
        _store(path, record)


def _mine(record) -> bool:
    return any(p.get("pid") == os.getpid() and _process_alive(p)
               for p in record.get("processes", []) if isinstance(p, dict))


def release(folder: str, name: str) -> None:
    """Frees the line if this process holds it under `name`."""
    path = _path(folder)
    try:
        with _guard(folder):
            record = _read(path)
            if record and record.get("name") == name and _mine(record):
                _retry(lambda: os.unlink(path))
    except (TimeoutError, OSError):
        pass  # a stuck file frees itself once this process and its command are gone
