"""services/inbox_service.py -- the watch folder: audio and video files dropped into one folder on the
PC become titles, and each title's Transcribe goes on the job queue (or, in a series with auto-run on,
the series' own pipeline takes over, inside its spending ceiling).

Off until the PC owner turns it on. The folder is read flat (no sub-folders, no links) and only
by polling: a file is taken when its size and modified time have stayed the same across two passes
at least STABLE_SECONDS apart, no program has it open for writing, and both still hold once it has been
copied, so a copy in progress or a file another program holds is left for a later pass. Only Windows can
tell that a file is open for writing, and not when the writer runs on the NAS itself: there a copy that
stalls for longer than STABLE_SECONDS looks finished. The folder may be a slow network share, so files
already dealt with are told from the folder listing alone. Originals are never changed or deleted; with
"move" on they are moved into a `Done` sub-folder after the title exists. The inbox never queues Translate
itself: that can spend money, and only a series' auto-run has a ceiling for it.
"""

import contextlib
import errno
import hashlib
import logging
import os
import shutil
import threading
import time
from typing import Optional

import background_jobs
import db
from engine_backends import shared as engine_shared
from lib import file_lock, folder_junk
from lib.errors import InvalidInputError, ServiceError
from lib.safe_paths import plain_file_in
from services import drama_service, media_upload_service, series_service, settings_service

KEY = "inbox"
# Windows can go on showing a network share's old size and time for 10 s, so keep this well above that.
STABLE_SECONDS = 20.0
DONE_FOLDER = "Done"
SEEN_CAP = 5000
MAX_PATH = 1024
MEDIA_EXTENSIONS = media_upload_service.AUDIO_EXTENSIONS + media_upload_service.VIDEO_EXTENSIONS
LANGUAGES = ("zh", "ja", "ko")

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_worker: Optional[threading.Thread] = None
# name -> (size, mtime_ns, first time seen with these values); a pass that sees different values restarts it.
_candidates: dict = {}
# Video titles whose audio is still being extracted: drama_id -> job_id. Lost on restart, which leaves a
# title with its media and no queue item; the Queue page adds it by hand.
_awaiting: dict = {}
# "in_use" names the file the last pass left because it could not be opened. It is kept apart from the last event's
# message, so neither overwrites the other and it goes when the file does.
_status = {"message": "", "in_use": "", "last_title_id": None, "imported": 0}


def _clock() -> float:
    return time.monotonic()


def _empty() -> dict:
    return {"on": False, "path": "", "source_language": "ja", "series_id": None, "move": False, "seen": []}


def _read() -> dict:
    cfg = _empty()
    raw = settings_service.get(KEY)
    if not isinstance(raw, dict):
        return cfg
    cfg["on"] = raw.get("on") is True
    if isinstance(raw.get("path"), str):
        cfg["path"] = raw["path"][:MAX_PATH]
    if raw.get("source_language") in LANGUAGES:
        cfg["source_language"] = raw["source_language"]
    if type(raw.get("series_id")) is int:
        cfg["series_id"] = raw["series_id"]
    cfg["move"] = raw.get("move") is True
    if isinstance(raw.get("seen"), list):
        cfg["seen"] = [s for s in raw["seen"] if isinstance(s, str)][-SEEN_CAP:]
    return cfg


def _remember(fingerprint: str) -> None:
    def change(raw):
        cfg = raw if isinstance(raw, dict) else {}
        seen = [s for s in cfg.get("seen", []) if isinstance(s, str)]
        if fingerprint not in seen:
            seen.append(fingerprint)
        return {**cfg, "seen": seen[-SEEN_CAP:]}
    db.update_app_setting(KEY, change, {})


def _fingerprint(name: str, size: int, mtime_ns: Optional[int] = None) -> str:
    # The modified time is left out on purpose: a file copied again (new time, same name and size) is
    # the same episode, not a new title. A refused file's is kept, because a half-written copy can
    # already have its full size: once the copy ends the file must get another look.
    key = f"{name.lower()}|{size}" if mtime_ns is None else f"{name.lower()}|{size}|{mtime_ns}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def _dealt_with(seen: set, name: str, size: int, mtime_ns: int) -> bool:
    return _fingerprint(name, size) in seen or _fingerprint(name, size, mtime_ns) in seen


def _check_folder(raw) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_PATH or "\x00" in raw:
        raise InvalidInputError("Give the full path of a folder on the Baihe PC.")
    path = os.path.realpath(raw.strip())
    if not os.path.isdir(path):
        raise InvalidInputError("That folder doesn't exist on the Baihe PC.")
    # The app's own library holds titles' files; reading it as an inbox would import them again.
    library = os.path.realpath(db.LIBRARY_DIR)
    if library and (path == library or path.startswith(library + os.sep)
                    or library.startswith(path + os.sep)):
        raise InvalidInputError("Pick a folder outside the Baihe library.")
    return path


def get_state() -> dict:
    cfg = _read()
    # Off, nothing is tried again, and a pass that was still running when it was turned off may name a file last.
    in_use = _status["in_use"] if cfg["on"] else ""
    message = (f"\"{in_use}\" is still open in another program or can't be read. It will be tried again."
               if in_use else _status["message"])
    return {"on": cfg["on"], "folder_set": bool(cfg["path"]),
            "folder_name": os.path.basename(cfg["path"].rstrip("\\/")), "source_language": cfg["source_language"],
            "series_id": cfg["series_id"], "move": cfg["move"], "message": message,
            "imported": _status["imported"], "last_title_id": _status["last_title_id"]}


def configure(on, path, source_language, series_id, move) -> dict:
    """A blank `path` keeps the saved folder."""
    path = (path or "").strip() or _read()["path"]
    if not isinstance(on, bool) or not isinstance(move, bool):
        raise InvalidInputError("on and move must be true or false.")
    if source_language not in LANGUAGES:
        raise InvalidInputError("Pick the language the audio is in: Chinese, Japanese or Korean.")
    if series_id is not None:
        if type(series_id) is not int or series_id not in {s["id"] for s in series_service.list_series(None)}:
            raise InvalidInputError("That series doesn't exist.")
    folder = _check_folder(path) if (on or (path or "").strip()) else ""

    def change(raw):
        cfg = raw if isinstance(raw, dict) else {}
        # A new folder starts a fresh seen list: files there were never imported.
        seen = cfg.get("seen", []) if cfg.get("path") == folder else []
        return {"on": on, "path": folder, "source_language": source_language,
                "series_id": series_id, "move": move, "seen": seen}
    db.update_app_setting(KEY, change, {})
    with _lock:
        _candidates.clear()
        _status["message"] = _status["in_use"] = ""
    return get_state()


def _stable(name: str, size: int, mtime_ns: int, now: float) -> bool:
    seen = _candidates.get(name)
    if seen is None or seen[0] != size or seen[1] != mtime_ns:
        _candidates[name] = (size, mtime_ns, now)
        return False
    return now - seen[2] >= STABLE_SECONDS


def _mark(path: str) -> tuple[int, int]:
    """(size, modified time) from the file itself: a Windows folder listing keeps a file's old values
    until the program writing it closes it, so a growing file can look settled there."""
    info = os.lstat(path)
    return info.st_size, info.st_mtime_ns


def _openable(path: str) -> bool:
    # Neither the size nor the time has to move while a file is copied: some tools set the full size
    # first, and Windows may update the time only at the end.
    try:
        with file_lock.open_without_writers(path) as fh:
            fh.read(1)
        return True
    except OSError:
        return False


class _SettledFile:
    """A dropped file as upload_media reads it. Reaching the end raises if the file is being written again or
    has changed since the scan found it settled, so a copy that had only stalled is dropped instead of
    stored half-written. Writers are not kept out meanwhile: that would make the stalled copy fail."""

    def __init__(self, fh, path: str, mark: tuple[int, int]):
        self._fh, self._path, self._settled = fh, path, mark
        self.seek, self.tell = fh.seek, fh.tell  # upload_media sizes the file before it copies it

    def read(self, size: int = -1) -> bytes:
        chunk = self._fh.read(size)
        # In this order: a writer that finishes in between has changed the time by the second look.
        if not chunk and (not _openable(self._path) or _mark(self._path) != self._settled):
            raise OSError(errno.EBUSY, "it changed while it was being added")
        return chunk


def _eligible(root: str, cfg: dict, now: float) -> Optional[tuple]:
    """The first dropped file that is ready: (name, path, (size, modified time)), or None."""
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
    except OSError as exc:
        _status.update(message=f"The watch folder can't be read: {exc.strerror or 'error'}.", in_use="")
        return None
    seen = set(cfg["seen"])
    names = set()
    ready, in_use = None, ""
    for entry in entries:
        name = entry.name
        if folder_junk.is_junk(name) or os.path.splitext(name)[1].lower() not in MEDIA_EXTENSIONS:
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue
            info = entry.stat(follow_symlinks=False)
            if _dealt_with(seen, name, info.st_size, info.st_mtime_ns):
                continue
            path = plain_file_in(root, name)
            if path is None:
                continue
            mark = _mark(path)
        except OSError:
            continue
        if mark[0] <= 0 or _dealt_with(seen, name, *mark):
            continue
        names.add(name)
        if _stable(name, *mark, now) and ready is None:
            if _openable(path):
                ready = (name, path, mark)
            else:
                in_use = in_use or name
    # Only now: a pass over a slow share takes a while, and the card would lose the name for that long.
    _status["in_use"] = in_use
    for gone in set(_candidates) - names:
        del _candidates[gone]
    return ready


def _move_to_done(root: str, name: str, path: str) -> None:
    folder = os.path.join(root, DONE_FOLDER)
    os.makedirs(folder, exist_ok=True)
    stem, ext = os.path.splitext(name)
    target, n = os.path.join(folder, name), 1
    while os.path.exists(target):
        n += 1
        target = os.path.join(folder, f"{stem}-{n}{ext}")
    shutil.move(path, target)


def _import(root: str, cfg: dict, name: str, path: str, mark: tuple[int, int]) -> None:
    title = os.path.splitext(name)[0][:200] or "Dropped file"
    created = drama_service.create_drama(
        source_language=cfg["source_language"], title_en=title, series_id=cfg["series_id"],
        media_type="video_drama" if os.path.splitext(name)[1].lower()
        in media_upload_service.VIDEO_EXTENSIONS else "audio_drama")
    drama_id = created["id"]
    try:
        with open(path, "rb") as fh:
            result = media_upload_service.upload_media(drama_id, name, _SettledFile(fh, path, mark))
    except BaseException:
        # Nothing was stored for it, so an empty title would only clutter the library.
        with contextlib.suppress(Exception):
            drama_service.delete_drama(drama_id, confirm=True, confirm_text="DELETE")
        raise
    _remember(_fingerprint(name, mark[0]))
    with _lock:
        _status["imported"] += 1
        _status["last_title_id"] = drama_id
        _status["message"] = f"Added \"{title}\"."
        if result.get("job_id"):
            _awaiting[drama_id] = result["job_id"]
    if cfg["series_id"] is None and not result.get("job_id"):
        _queue_transcribe(drama_id)
    if cfg["move"]:
        try:
            _move_to_done(root, name, path)
        except OSError as exc:
            # Not the name or str(exc), which holds the path: the file name is
            # the title's name, and app.log goes into Send logs.
            _log.warning("Inbox: could not move a %s file (%d bytes) to Done: %s",
                         os.path.splitext(name)[1] or "no-extension", mark[0],
                         exc.strerror or type(exc).__name__)


def _queue_transcribe(drama_id: int) -> None:
    from services import queue_service   # queue_service imports this module
    try:
        queue_service.add_item(None, drama_id, "transcribe", True, at_pc=True)
    except ServiceError as exc:
        _status["message"] = f"Title {drama_id} was added but could not be queued: {exc.message}"


def _finish_extractions(cfg: dict) -> None:
    for drama_id, job_id in list(_awaiting.items()):
        job = background_jobs.get_status(job_id)
        if job is not None and job.get("status") == "running":
            continue
        del _awaiting[drama_id]
        if job is not None and job.get("status") == "done" and cfg["series_id"] is None:
            _queue_transcribe(drama_id)


def _run(cfg: dict, root: str, name: str, path: str, mark: tuple[int, int]) -> None:
    global _worker
    try:
        _import(root, cfg, name, path, mark)
    except ServiceError as exc:
        with _lock:
            _status["message"] = f"\"{name}\" was not added: {exc.message}"
        # Retrying a refused file every pass would repeat the same refusal.
        _remember(_fingerprint(name, *mark))
    except Exception as exc:
        # An OSError's own text holds the path, and so the title's name, as in _import.
        reason = (exc.strerror if isinstance(exc, OSError) else str(exc)) or type(exc).__name__
        _log.warning("Inbox import of a dropped file failed: %s", engine_shared.redact_secrets(reason))
        with _lock:
            _status["message"] = f"\"{name}\" could not be read. It will be tried again."
        _candidates.pop(name, None)


def scan(now: Optional[float] = None) -> None:
    """One pass, on the queue runner's thread. A file's copy into the library runs on its own
    thread so a large file doesn't hold up the queue. Never raises."""
    global _worker
    try:
        # Asked before the settings are read: an import that ends later may not be in this pass's "seen" list.
        importing = _worker is not None and _worker.is_alive()
        cfg = _read()
        if not cfg["on"] or not cfg["path"]:
            return
        _finish_extractions(cfg)
        if importing:
            return
        if not os.path.isdir(cfg["path"]):
            _status.update(message="The watch folder is missing.", in_use="")
            return
        root = os.path.realpath(cfg["path"])
        found = _eligible(root, cfg, _clock() if now is None else now)
        if found is None:
            return
        name, path, mark = found
        _worker = threading.Thread(target=_run, args=(cfg, root, name, path, mark),
                                   daemon=True, name="api-inbox-import")
        _worker.start()
    except Exception as exc:
        _log.warning("Inbox scan failed: %s", engine_shared.redact_secrets(str(exc)))
