"""lib/heavy_line.py -- the one-at-a-time line for heavy jobs, kept in a small folder on the PC.

Not in library.db on purpose: test tools and older or newer checkouts must be
able to join without opening the live library or running its upgrades, and the
line must work while the app is down. A job takes the line by atomically
creating `heavy-line.json` in the shared folder; it holds it for as long as
the command it started still runs, even if the wrapper that started it is
killed, so two heavy jobs never run at once because a place in line looked free.
Standard library plus lib.pid only.
"""

import json
import os
import time

from lib import pid as pid_lib

LINE_FILE = "heavy-line.json"
# A file another process is still writing is not an owner's death; this long without content is.
_PARTIAL_WRITE_GRACE_SECONDS = 5


def _path(folder: str) -> str:
    return os.path.join(folder, LINE_FILE)


def _read(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        return record if isinstance(record, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}  # present but unreadable: a writer is mid-way, or it is junk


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


def _held(record, path: str) -> bool:
    """True while the holder's wrapper or its command still runs."""
    if record is None:
        return False
    processes = record.get("processes")
    if not isinstance(processes, list) or not processes:
        try:
            return time.time() - os.path.getmtime(path) < _PARTIAL_WRITE_GRACE_SECONDS
        except OSError:
            return False
    return any(_process_alive(p) for p in processes)


def read(folder: str) -> dict | None:
    """The job holding the line right now, or None: {name, need_mb, since, description}."""
    path = _path(folder)
    record = _read(path)
    if not _held(record, path) or not record.get("name"):
        return None
    return {key: record.get(key) for key in ("name", "need_mb", "since", "description")}


def _write_new(path: str, record: dict) -> bool:
    """Creates `path` with `record` all at once, or returns False when it already exists."""
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    try:
        os.link(temp, path)
        return True
    except FileExistsError:
        return False
    finally:
        os.unlink(temp)


def try_take(folder: str, name: str, need_mb: float, *, floor_mb: float = 0.0,
             free_mb: float | None = None, description: str | None = None):
    """Claims the line for this process. None when taken, else the plain-words
    reason it must wait. `free_mb` is the RAM free now (None = unreadable, which
    never blocks: a guess must not stop a job that would have worked)."""
    os.makedirs(folder, exist_ok=True)
    path = _path(folder)
    record = _read(path)
    if _held(record, path):
        return f"waiting for '{(record or {}).get('name') or 'another job'}' to finish"
    if free_mb is not None and free_mb - need_mb < floor_mb:
        return (f"waiting for RAM: {free_mb / 1024:.1f} GB free, need {need_mb / 1024:.1f} GB "
                f"and {floor_mb / 1024:.1f} GB left over")
    if record is not None:
        # Renaming first lets only one of several waiters clear the dead holder's file.
        gone = f"{path}.{os.getpid()}.dead"
        try:
            os.replace(path, gone)
            os.unlink(gone)
        except FileNotFoundError:
            pass
    mine = {"name": name, "need_mb": need_mb, "description": description, "since": time.time(),
            "processes": [_process(os.getpid())]}
    if _write_new(path, mine):
        return None
    return "waiting for another job to finish"


def attach_command(folder: str, name: str, pid: int) -> None:
    """Records the started command's pid so the line stays held while it runs even if this process dies."""
    path = _path(folder)
    record = _read(path)
    if not record or record.get("name") != name:
        return
    record["processes"] = [_process(os.getpid()), _process(pid)]
    temp = f"{path}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    os.replace(temp, path)


def release(folder: str, name: str) -> None:
    """Frees the line if this process holds it under `name`."""
    path = _path(folder)
    record = _read(path)
    if record and record.get("name") == name and any(
            p.get("pid") == os.getpid() for p in record.get("processes", []) if isinstance(p, dict)):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
