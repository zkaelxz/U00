"""Writes a native-crash stack to a per-process file; pythonw.exe has no stderr to catch one."""
import atexit
import faulthandler
import os
import time

from lib import pid

_EMPTY_KEEP_SECONDS = 24 * 3600
_FULL_KEEP_SECONDS = 30 * 24 * 3600
_open_file = None


def enable(folder: str, name: str):
    """Starts faulthandler for this process, dumping to <folder>/crash-<name>-<pid>.log.
    Returns the path, or None when the file cannot be opened: a diagnostic must never stop a start."""
    global _open_file
    if _open_file is not None:
        return _open_file.name
    try:
        os.makedirs(folder, exist_ok=True)
        _prune(folder)
        path = os.path.join(folder, f"crash-{name}-{os.getpid()}.log")
        _open_file = open(path, "w", encoding="utf-8")
        faulthandler.enable(file=_open_file, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        _open_file = None
        return None
    atexit.register(drop_if_empty)
    return path


def drop_if_empty():
    """A clean exit leaves nothing worth keeping, and every run would otherwise add a file.
    Spawned children leave through os._exit, which skips atexit: they call this themselves."""
    global _open_file
    handle, _open_file = _open_file, None
    if handle is None:
        return
    try:
        faulthandler.disable()
        empty = os.path.getsize(handle.name) == 0
        handle.close()
        if empty:
            os.remove(handle.name)
    except OSError:
        pass


def _prune(folder: str) -> None:
    now = time.time()
    for entry in os.scandir(folder):
        if not (entry.name.startswith("crash-") and entry.name.endswith(".log")):
            continue
        try:
            stat = entry.stat()
            if stat.st_size == 0 and pid.pid_alive(_pid_of(entry.name)):
                continue   # a process running for days still owns its empty file
            limit = _EMPTY_KEEP_SECONDS if stat.st_size == 0 else _FULL_KEEP_SECONDS
            if now - stat.st_mtime > limit:
                os.remove(entry.path)
        except OSError:
            pass


def _pid_of(name: str) -> int:
    try:
        return int(name[:-len(".log")].rsplit("-", 1)[1])
    except (ValueError, IndexError):
        return -1
