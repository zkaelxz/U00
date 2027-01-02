"""Debug copy of a Live session's caption text, English, times and settings, for finding real mistakes on the owner's own streams."""

import json
import os
import queue
import threading
import time

import db
import stored_settings
from applog import get_logger

DIRNAME = "live_keep"
MAX_SESSIONS = 40
MAX_AGE_SECONDS = 7 * 24 * 3600
# One session's file stops growing here (about 40 h of captions at the logged rates), and the folder as
# a whole stays under the second figure, oldest session first.
MAX_SESSION_BYTES = 3 * 1024 * 1024
MAX_TOTAL_BYTES = 60 * 1024 * 1024
_ENABLED_CACHE_SECONDS = 30

_lines: "queue.Queue[tuple]" = queue.Queue(maxsize=500)
_writer_lock = threading.Lock()
_writer_started = False
_enabled_at = 0.0
_enabled_value = False


def enabled() -> bool:
    """Developer Mode and the keep switch, both off by default; remembered for a few seconds."""
    global _enabled_at, _enabled_value
    now = time.monotonic()
    if now - _enabled_at < _ENABLED_CACHE_SECONDS:
        return _enabled_value
    try:
        # Read here rather than through the service: this layer sits below services.
        _enabled_value = (stored_settings.read("developer_mode") is True
                          and stored_settings.read("live_keep_captions") is True)
    except Exception:
        _enabled_value = False
    _enabled_at = now
    return _enabled_value


def forget_cached_switch() -> None:
    """A switch just turned on or off applies at once, not after the cache."""
    global _enabled_at
    _enabled_at = 0.0


def wanted_for(principal) -> bool:
    """Only a session the PC owner started is kept. A member's captions are theirs: the switch is the
    owner's debugging tool, and nothing here would let the member see or delete their own copy."""
    if not enabled():
        return False
    return principal is None or bool(principal.get("is_local_owner"))


def _folder() -> str:
    path = os.path.join(db.LIBRARY_DIR, DIRNAME)
    os.makedirs(path, exist_ok=True)
    return path


class KeptSession:
    """One session's file: a start line with the settings, a line per captioned chunk, an end line.
    Writes happen on a background thread; a full queue drops the line rather than slow a chunk."""

    def __init__(self, session_id: str, setup: dict):
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        self._path = os.path.join(_folder(), f"{stamp}-{session_id[:13]}.jsonl")
        self._written = 0
        self._put({"kind": "start", "at": time.time(), "session": session_id[:13], "setup": setup})
        _sweep(keep=self._path)

    def chunk(self, index: int, cues: list, timing: dict) -> None:
        self._put({"kind": "chunk", "at": time.time(), "chunk": index, **timing,
                   "cues": [{"start": round(c.get("start", 0.0), 2), "end": round(c.get("end", 0.0), 2),
                             "text": c.get("text"), "english": c.get("translated"),
                             "state": c.get("translation"), **({"lang": c["lang"]} if c.get("lang") else {})}
                            for c in cues]})

    def ended(self, reason: str) -> None:
        self._put({"kind": "end", "at": time.time(), "reason": reason})

    def _put(self, line: dict) -> None:
        global _writer_started
        with _writer_lock:
            if not _writer_started:
                threading.Thread(target=_write_loop, daemon=True, name="live-keep").start()
                _writer_started = True
        try:
            _lines.put_nowait((self, line))
        except queue.Full:
            pass


def _write_loop() -> None:
    while True:
        session, line = _lines.get()
        try:
            text = json.dumps(line, ensure_ascii=False, default=str) + "\n"
            if session._written + len(text.encode("utf-8")) > MAX_SESSION_BYTES and line["kind"] != "end":
                continue
            with open(session._path, "a", encoding="utf-8") as fh:
                fh.write(text)
            session._written += len(text.encode("utf-8"))
        except Exception:
            get_logger().warning("Could not keep a Live caption line", exc_info=True)


def _files() -> list:
    folder = os.path.join(db.LIBRARY_DIR, DIRNAME)
    try:
        names = [n for n in os.listdir(folder) if n.endswith(".jsonl")]
    except OSError:
        return []
    found = []
    for name in names:
        path = os.path.join(folder, name)
        try:
            found.append((os.path.getmtime(path), os.path.getsize(path), path))
        except OSError:
            pass
    return sorted(found, reverse=True)


def _sweep(keep: str = "") -> None:
    """Drops what is older than a week, beyond the newest MAX_SESSIONS, or past the size cap (oldest first)."""
    now, total = time.time(), 0
    for index, (mtime, size, path) in enumerate(_files()):
        total += size
        if path == keep:
            continue
        if index >= MAX_SESSIONS or now - mtime > MAX_AGE_SECONDS or total > MAX_TOTAL_BYTES:
            try:
                os.remove(path)
            except OSError:
                pass


def usage() -> dict:
    files = _files()
    return {"sessions": len(files), "bytes": sum(size for _, size, _ in files)}


def clear() -> int:
    """Deletes every kept session; returns how many."""
    removed = 0
    for _, _, path in _files():
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return removed
