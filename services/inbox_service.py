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
"move" on they are moved into a `Done` sub-folder once they are added, which for a video is when its audio
is out. A file refused for itself gets no other look until it changes; one that failed for something that
passes is tried again, less and less often. The title made for either is deleted, as is one whose file was
still being added when the app ended. The inbox never queues Translate itself: that can spend money, and only
a series' auto-run has a ceiling for it.
"""

import contextlib
import errno
import hashlib
import logging
import os
import threading
import time
from typing import NamedTuple, Optional

import background_jobs
import db
from engine_backends import shared as engine_shared
from jobs import job_launch, job_store
from lib import file_lock, folder_junk
from lib.errors import InvalidInputError, ServiceError
from lib.safe_paths import plain_file_in
from services import drama_service, media_upload_service, series_service, settings_service

KEY = "inbox"
# Windows can go on showing a network share's old size and time for 10 s, so keep this well above that.
STABLE_SECONDS = 20.0
# How long a file waits for its next try, doubled after each one that fails: a try can be a whole copy over a
# slow network share.
RETRY_SECONDS = 5 * 60.0
RETRY_MAX_SECONDS = 60 * 60.0
DONE_FOLDER = "Done"
SEEN_CAP = 5000
MAX_PATH = 1024
MEDIA_EXTENSIONS = media_upload_service.AUDIO_EXTENSIONS + media_upload_service.VIDEO_EXTENSIONS
LANGUAGES = ("zh", "ja", "ko")
_AGAIN = "It will be tried again."
_NOT_SAVED = "Baihe could not put it in the library."
# Endings of what an upload or extraction that was cut off can leave in a title's folder: never a whole file.
_PARTS = (".part", ".extract.flac")


class _Taken(NamedTuple):
    """A file taken from the folder and the title made for it."""
    name: str
    path: str
    mark: tuple[int, int]  # its (size, modified time) then
    title: dict  # what is needed of the row as it was created
    job_id: Optional[str] = None


class _Failed(NamedTuple):
    mark: tuple[int, int]
    text: str
    wait: float  # 0 for a file refused for itself
    next_try: float


_log = logging.getLogger(__name__)
_lock = threading.Lock()
_worker: Optional[threading.Thread] = None
# name -> (size, mtime_ns, first time seen with these values); a pass that sees different values restarts it.
_candidates: dict = {}
# Videos whose audio is still being extracted, and titles an earlier run had filled: drama_id -> _Taken.
_awaiting: dict = {}
# Titles of files that were not added which could not be deleted yet: drama_id -> _Taken.
_unwanted: dict = {}
# name -> _Failed, while the file stays in the folder as it is. Apart from the last event's message, so that the next
# file added doesn't take the word about this one off the card.
_failed: dict = {}
# "folder" (why the folder could not be read) and "in_use" (the file left because it could not be opened) are what the
# last pass saw. They are kept apart from the last event's message, so that they go when the cause does.
_status = {"message": "", "folder": "", "in_use": "", "last_title_id": None, "imported": 0}
_last_pass = 0.0  # when it began
_taken_over = False


def _clock() -> float:
    return time.monotonic()


def _log_text(exc: Exception) -> str:
    # An OSError's own text holds the path, and so the title's name, and app.log goes into Send logs.
    return engine_shared.redact_secrets((exc.strerror if isinstance(exc, OSError) else str(exc)) or type(exc).__name__)


def _empty() -> dict:
    return {"on": False, "path": "", "source_language": "ja", "series_id": None, "move": False, "seen": [],
            "open": {}}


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
    # A series deleted since then counts as none: its id would be refused with every file and every change made here.
    if type(raw.get("series_id")) is int and db.get_item_ownership("series", raw["series_id"]):
        cfg["series_id"] = raw["series_id"]
    cfg["move"] = raw.get("move") is True
    if isinstance(raw.get("seen"), list):
        cfg["seen"] = [s for s in raw["seen"] if isinstance(s, str)][-SEEN_CAP:]
    if isinstance(raw.get("open"), dict):
        cfg["open"] = raw["open"]
    return cfg


def _remember(fingerprint: str) -> None:
    def change(raw):
        cfg = raw if isinstance(raw, dict) else {}
        seen = [s for s in cfg.get("seen", []) if isinstance(s, str)]
        if fingerprint not in seen:
            seen.append(fingerprint)
        return {**cfg, "seen": seen[-SEEN_CAP:]}
    db.update_app_setting(KEY, change, {})


def _note_open(taken: _Taken) -> None:
    left = {**taken._asdict(), "owner_pid": os.getpid(), "owner_instance": job_store.INSTANCE_ID}
    db.update_app_setting(
        KEY, lambda cfg: {**cfg, "open": {**cfg.get("open", {}), str(taken.title["id"]): left}}, {})


def _close(drama_id: int) -> None:
    db.update_app_setting(KEY, lambda cfg: {
        **cfg, "open": {key: left for key, left in cfg.get("open", {}).items() if key != str(drama_id)}}, {})


def _take_over(cfg: dict) -> None:
    """Settles the titles an earlier run of the app was still filling when it ended. Their files are not remembered
    yet, so they are taken again, and each title would stay, empty, beside the whole one."""
    for left in cfg["open"].values():
        if not job_store.owner_gone(left):
            continue  # Baihe was started a second time, and the first one is still at it
        taken = _Taken(left["name"], left["path"], tuple(left["mark"]), left["title"])
        row = db.get_drama(taken.title["id"])
        if row and not _same_title(taken, row):
            _close(row["id"])   # the library was restored since: the file was never added to this one
        elif row and media_upload_service.has_media(row, row["id"]):
            _awaiting[row["id"]] = taken
        else:
            _drop_title(taken)


def _same_title(taken: _Taken, row: dict) -> bool:
    """Whether the row is still the title made for the file, and not another one that a restored or reset
    library has under its id. Not the edit time: adding the file itself changes that. An entry stored by an
    older version has no creation time, and is taken to be the same."""
    return taken.title.get("created_at", row["created_at"]) == row["created_at"]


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
    # Off, nothing is tried again, and a pass that was still running when it was turned off may write these last.
    folder, in_use = (_status["folder"], _status["in_use"]) if cfg["on"] else ("", "")
    message = (f"\"{in_use}\" is still open in another program or can't be read. {_AGAIN}"
               if in_use else _status["message"])
    failed = list(_failed.values())
    if failed:
        # One that waits goes first: what holds it up can be put right.
        shown = next((f for f in failed if f.wait), failed[0])
        message = " ".join(filter(None, (
            shown.text, _AGAIN if shown.wait and cfg["on"] else "",
            f"In all, {len(failed)} files were not added." if len(failed) > 1 else "", message)))
    return {"on": cfg["on"], "folder_set": bool(cfg["path"]),
            "folder_name": os.path.basename(cfg["path"].rstrip("\\/")), "source_language": cfg["source_language"],
            "series_id": cfg["series_id"], "move": cfg["move"], "message": folder or message,
            "imported": _status["imported"], "last_title_id": _status["last_title_id"]}


def configure(on, path, source_language, series_id, move) -> dict:
    """A blank `path` keeps the saved folder."""
    saved, path = _read(), (path or "").strip()
    if not isinstance(on, bool) or not isinstance(move, bool):
        raise InvalidInputError("on and move must be true or false.")
    if source_language not in LANGUAGES:
        raise InvalidInputError("Pick the language the audio is in: Chinese, Japanese or Korean.")
    if series_id is not None:
        if type(series_id) is not int or series_id not in {s["id"] for s in series_service.list_series(None)}:
            raise InvalidInputError("That series doesn't exist.")
    # Kept as it is, the saved folder isn't checked: out of reach, it must not keep the watch from being turned off.
    folder = _check_folder(path or saved["path"]) if path or (on and not saved["on"]) else saved["path"]

    def change(raw):
        cfg = raw if isinstance(raw, dict) else {}
        # A new folder starts a fresh seen list: files there were never imported.
        seen = cfg.get("seen", []) if cfg.get("path") == folder else []
        return {"on": on, "path": folder, "source_language": source_language,
                "series_id": series_id, "move": move, "seen": seen, "open": cfg.get("open", {})}
    db.update_app_setting(KEY, change, {})
    with _lock:
        _candidates.clear()
        _failed.clear()
        _status.update(message="", folder="", in_use="")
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
        _status.update(folder=f"The watch folder can't be read: {exc.strerror or 'error'}.", in_use="")
        return None
    stored = set(cfg["seen"])
    seen = set(stored)
    # A file whose title isn't settled yet, or whose next try isn't due, costs a pass no more than one already added.
    seen.update(_fingerprint(taken.name, taken.mark[0]) for taken in (*_awaiting.values(), *_unwanted.values()))
    seen.update(_fingerprint(name, *f.mark) for name, f in list(_failed.items()) if not f.wait or now < f.next_try)
    names, marks = set(), {}
    ready, in_use = None, ""
    for entry in entries:
        name = entry.name
        if folder_junk.is_junk(name) or os.path.splitext(name)[1].lower() not in MEDIA_EXTENSIONS:
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue
            info = entry.stat(follow_symlinks=False)
            marks[name] = (info.st_size, info.st_mtime_ns)
            if _dealt_with(seen, name, *marks[name]):
                continue
            path = plain_file_in(root, name)
            if path is None:
                continue
            marks[name] = mark = _mark(path)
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
    _status.update(folder="", in_use=in_use)
    for gone in set(_candidates) - names:
        del _candidates[gone]
    for name, failed in list(_failed.items()):
        if marks.get(name) != failed.mark:
            _failed.pop(name, None)
    for name, mark in marks.items():
        # Refused before a restart or a change of the settings: why is not known any more, but it still isn't added.
        if name not in _failed and _fingerprint(name, *mark) in stored:
            _failed[name] = _Failed(
                mark, f"\"{name}\" was not added when it was last tried, and it has not changed since.", 0.0, 0.0)
    return ready


def _move_to_done(root: str, name: str, path: str) -> None:
    folder = os.path.join(root, DONE_FOLDER)
    os.makedirs(folder, exist_ok=True)
    stem, ext = os.path.splitext(name)
    target, n = os.path.join(folder, name), 1
    while os.path.exists(target):
        n += 1
        target = os.path.join(folder, f"{stem}-{n}{ext}")
    # Not shutil.move, which copies the file when it can't be renamed: a video is moved on the queue runner's thread.
    os.rename(path, target)


def _import(cfg: dict, name: str, path: str, mark: tuple[int, int]) -> None:
    title = os.path.splitext(name)[0][:200] or "Dropped file"
    created = drama_service.create_drama(
        source_language=cfg["source_language"], title_en=title, series_id=cfg["series_id"],
        media_type="video_drama" if os.path.splitext(name)[1].lower()
        in media_upload_service.VIDEO_EXTENSIONS else "audio_drama")
    taken = _Taken(name, path, mark, {
        key: created[key] for key in ("id", "title_en", "series_id", "created_at", "updated_at")})
    try:
        _note_open(taken)
        with open(path, "rb") as fh:
            result = media_upload_service.upload_media(created["id"], name, _SettledFile(fh, path, mark))
    except BaseException:
        _drop_title(taken)
        raise
    if result.get("job_id"):
        # Its audio may turn out to be unreadable, so it isn't added, nor the original moved, before that job ends.
        _awaiting[created["id"]] = taken._replace(job_id=result["job_id"])
    else:
        _added(cfg, taken)


def _added(cfg: dict, taken: _Taken) -> None:
    drama_id, name = taken.title["id"], taken.name
    _remember(_fingerprint(name, taken.mark[0]))
    _close(drama_id)
    with _lock:
        _awaiting.pop(drama_id, None)
        _failed.pop(name, None)
        _status["imported"] += 1
        _status["last_title_id"] = drama_id
        _status["message"] = f"Added \"{taken.title['title_en']}\"."
    if taken.title["series_id"] is None:
        _queue_transcribe(drama_id)
    if cfg["move"]:
        try:
            if _mark(taken.path) == taken.mark:  # else it is another version by now, not the one that was added
                _move_to_done(os.path.dirname(taken.path), name, taken.path)
        except OSError as exc:
            with _lock:
                _status["message"] += f" Its file could not be moved to {DONE_FOLDER}."
            _log.warning("Inbox: could not move a %s file (%d bytes) to Done: %s",
                         os.path.splitext(name)[1] or "no-extension", taken.mark[0], _log_text(exc))


def _not_added(name: str, mark: tuple[int, int], why: str, can_pass: bool) -> None:
    last = _failed.get(name)
    wait = min(max(RETRY_SECONDS, 2 * last.wait if last else 0.0), RETRY_MAX_SECONDS) if can_pass else 0.0
    # Counted from the last pass, not from the one that started this try: the copy alone can take longer than the wait.
    _failed[name] = _Failed(mark, f"\"{name}\" was not added: {why}", wait, _last_pass + wait)
    if not can_pass:
        # Retrying a refused file every pass would repeat the same refusal.
        _remember(_fingerprint(name, *mark))


def _drop_title(taken: _Taken) -> None:
    """Deletes the title made for a file that was not added, since an empty one looks like a success, unless
    something would be lost with it."""
    drama_id = taken.title["id"]
    first_try = _unwanted.pop(drama_id, None) is None
    try:
        kept = ""
        if db.get_drama(drama_id) is not None:
            if _edited(taken):
                kept = "it has been edited"
            elif not _still_there(taken) and any(files for _dir, _dirs, files in os.walk(db.drama_dir(drama_id))):
                kept = "its folder has the only copy of the file"
            else:
                # Asked again once nothing else can use the title: something may have been put into it just now.
                drama_service.delete_drama(drama_id, confirm=True, confirm_text="DELETE",
                                           still_allowed=lambda: not _edited(taken))
        _close(drama_id)
        if kept:
            with _lock:
                _status["message"] = (f"\"{taken.name}\" was not added, but the title \"{taken.title['title_en']}\" "
                                      f"was kept: {kept}.")
    except Exception as exc:
        # A backup is reading the library, or Windows has one of its files open: the next pass tries again.
        _unwanted[drama_id] = taken
        if first_try:
            _log.warning("Inbox: title %d could not be deleted yet: %s", drama_id, _log_text(exc))


def _edited(taken: _Taken) -> bool:
    """Whether something was put into the title, which can be opened from the moment it is made. Lines, notes, a
    pasted novel text and an upload by hand that failed leave the title's own row as it was."""
    drama_id = taken.title["id"]
    row = db.get_drama(drama_id)
    # Also true of another title that a restored library has under this id.
    if row is None or row["updated_at"] != taken.title["updated_at"]:
        return True
    with contextlib.closing(db.get_conn()) as conn:
        for table, column in conn.execute(
                "SELECT t.name, k.\"from\" FROM sqlite_master t JOIN pragma_foreign_key_list(t.name) k "
                "WHERE t.type = 'table' AND k.\"table\" = 'dramas'").fetchall():
            if conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (drama_id,)).fetchone():
                return True
    sizes = [os.path.getsize(os.path.join(folder, name)) for folder, _dirs, names in os.walk(db.drama_dir(drama_id))
             for name in names if not name.endswith(_PARTS)]
    return sizes not in ([], [taken.mark[0]])  # a failed try leaves one copy of the dropped file at most


def _still_there(taken: _Taken) -> bool:
    try:
        # Opened, because Windows can go on showing a file on a network share for some seconds after it is gone.
        with open(taken.path, "rb"):
            return _mark(taken.path) == taken.mark
    except OSError:
        return False


def _queue_transcribe(drama_id: int) -> None:
    from services import queue_service   # queue_service imports this module
    try:
        queue_service.add_item(None, drama_id, "transcribe", True, at_pc=True)
    except ServiceError as exc:
        _status["message"] = f"Title {drama_id} was added but could not be queued: {exc.message}"
    except Exception as exc:
        # Not raised: the file is added by now, whatever becomes of its place in the queue.
        _log.warning("Inbox: title %d could not be queued: %s", drama_id, _log_text(exc))
        _status["message"] = f"Title {drama_id} was added but could not be queued: Baihe could not save the queue."


def _why_no_audio(job: dict) -> tuple[str, bool]:
    """(what the card says, whether a later try can work) for an extraction that failed. Not the job's own error:
    that speaks of a copy kept in the title's folder, and the title is deleted."""
    if job.get("status") == "cancelled" and not job.get("cancelled_by_stop"):
        return "Its audio extraction was cancelled.", False
    reason = (job.get("result") or {}).get("failed_reason")
    if reason == "not_audio":
        return media_upload_service.SOUND_UNREADABLE, False
    return (media_upload_service.FFMPEG_MISSING if reason == "dependency_missing" else _NOT_SAVED), True


def _finish_extractions(cfg: dict) -> None:
    for taken in list(_unwanted.values()):
        _drop_title(taken)
    for drama_id, taken in list(_awaiting.items()):
        job = background_jobs.get_status(taken.job_id) or {}
        if job.get("status") in ("queued", "running"):
            continue
        try:
            row = db.get_drama(drama_id)
            if row is not None and not _same_title(taken, row):
                # The library was restored or reset meanwhile, so the file is not in this one: it is taken again.
                _close(drama_id)
                _awaiting.pop(drama_id, None)
                continue
            # The audio can be there although the job failed on something after it, or its record was cleared.
            if job.get("status") == "done" or (row and media_upload_service.has_media(row, drama_id)):
                _added(cfg, taken)
                continue
            _not_added(taken.name, taken.mark, *_why_no_audio(job))
            _drop_title(taken)
            _awaiting.pop(drama_id, None)
        except Exception as exc:
            # The next pass tries this one again; the others and the folder don't wait for it.
            _log.warning("Inbox: a video could not be settled: %s", _log_text(exc))


def _can_pass(exc: ServiceError) -> bool:
    """Whether the same file may be accepted later. An invalid input is the file's own fault and any other refusal
    the moment's, with one exception each way."""
    reason = (exc.details or {}).get("reason")
    if isinstance(exc, InvalidInputError):
        return reason == "no_disk_room"
    return reason != "duplicate_media"


def _run(cfg: dict, name: str, path: str, mark: tuple[int, int]) -> None:
    try:
        with job_launch.writing_library(media_upload_service.REPLACING_LIBRARY):
            _import(cfg, name, path, mark)
    except job_launch.LibraryReplacing:
        pass   # a restore or reset began after the pass checked: the file is taken once it ends
    except ServiceError as exc:
        # The upload's own words for this one speak of a copy kept in the title's folder, as in _why_no_audio.
        not_saved = (exc.details or {}).get("reason") == "save_failed"
        _not_added(name, mark, _NOT_SAVED if not_saved else exc.message, _can_pass(exc))
    except Exception as exc:
        _log.warning("Inbox import of a dropped file failed: %s", _log_text(exc))
        _not_added(name, mark, "It could not be read or saved.", True)


def scan(now: Optional[float] = None) -> None:
    """One pass, on the queue runner's thread. A file's copy into the library runs on its own
    thread so a large file doesn't hold up the queue. Never raises."""
    global _worker, _last_pass, _taken_over
    try:
        # Asked before the settings are read: an import that ends later may not be in this pass's "seen" list.
        importing = _worker is not None and _worker.is_alive()
        _last_pass = now = _clock() if now is None else now
        cfg = _read()
        # Also once it is turned off: a title made before that still has to end up added or gone.
        _finish_extractions(cfg)
        # A copy that starts during a stop is cut off by the end of the process, and its title stays.
        if importing or not cfg["on"] or not cfg["path"] or job_launch.is_stopping():
            return
        # Any exclusive hold pauses the folder: one may be a restore or reset about to move the library, whose
        # title ids may then name other titles, and the other holds would refuse an extraction anyway.
        if job_launch.exclusive_active():
            return
        if not os.path.isdir(cfg["path"]):
            _status.update(folder="The watch folder is missing.", in_use="")
            return
        # Not before the folder is there: a NAS can start later than the PC, and until then the copy in a title
        # looks like the only one.
        if not _taken_over:
            _taken_over = True
            _take_over(cfg)
        found = _eligible(os.path.realpath(cfg["path"]), cfg, now)
        if found is None:
            return
        # Whatever comes of this try, the file has to settle again before another one.
        _candidates.pop(found[0], None)
        _worker = threading.Thread(target=_run, args=(cfg, *found), daemon=True, name="api-inbox-import")
        _worker.start()
    except Exception as exc:
        _log.warning("Inbox scan failed: %s", _log_text(exc))
