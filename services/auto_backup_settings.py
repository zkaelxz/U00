"""
services/auto_backup_settings.py -- the automatic backup's saved settings, its
run bookkeeping and when the next run is due.

- Settings (app_settings): enabled (on by default, so a library nobody
  configured still has copies; the owner can turn it off), frequency
  (daily/weekly/monthly, daily by default), include_media (off: database
  only) and folder ("" = <library>/backups/auto, which every backup already
  skips because backups/ is an excluded top-level entry; a custom folder
  must be outside the library or inside its backups/ folder, not where a
  linked media folder of the library leads, and not inside another
  library's folder). A value the owner already saved is
  kept; the defaults only fill in what was never saved, so an install that
  never saved a choice starts backing up after the upgrade, while one whose
  owner turned it off stays off.
- State (STATE_KEY): when the last run was tried and succeeded and its
  last error or cancel. Runs with media have dates of their own: with
  include_media on, only those count for the schedule, since every app
  update writes a database-only copy first. The due-check reads the state;
  the backup job writes it (auto_backup_service).

Saving settings (and moving the copies with the folder) is
auto_backup_service.set_settings. No FastAPI import.
"""

import datetime
import os

import db
from services import library_admin_service as las
from services import library_restore_service as lrs
from lib.errors import InvalidInputError, ServiceError

SETTINGS_KEY = "auto_backup.settings"


STATE_KEY = "auto_backup.state"


FREQUENCIES = {"daily": 1, "weekly": 7, "monthly": 30}  # days between runs


DEFAULT_SETTINGS = {"enabled": True, "frequency": "daily", "include_media": False,
                    "folder": "", "keep_copies": 0}

# keep_copies is the owner's own limit on how many copies the rotation
# keeps; 0 = the standard rule (7 daily + 4 weekly). get_settings checks it
# by range because its type-matching load would take a bool for an int.
KEEP_COPIES_MIN, KEEP_COPIES_MAX = 2, 30


DEFAULT_SUBDIR = ("backups", "auto")


_MAX_FOLDER_LEN = 1024


# After a failed run the scheduled check waits this long before trying the
# (possibly large) backup again.
RETRY_AFTER_FAILURE = datetime.timedelta(days=1)


OFF_NOTICE_AFTER = datetime.timedelta(days=7)


def get_settings() -> dict:
    stored = db.get_app_setting(SETTINGS_KEY, None)
    out = dict(DEFAULT_SETTINGS)
    if isinstance(stored, dict):
        for key, default in DEFAULT_SETTINGS.items():
            if isinstance(stored.get(key), type(default)):
                out[key] = stored[key]
    if out["frequency"] not in FREQUENCIES:
        out["frequency"] = DEFAULT_SETTINGS["frequency"]
    keep = stored.get("keep_copies") if isinstance(stored, dict) else None
    out["keep_copies"] = (keep if type(keep) is int and KEEP_COPIES_MIN <= keep <= KEEP_COPIES_MAX
                          else 0)
    if out["folder"]:
        # A folder that breaks a rule (folder_refusal) or is missing (a drive
        # not plugged in) is kept: its backup fails visibly, rather than
        # landing on the library's own drive, and the next save of another
        # setting doesn't store the default in its place.
        try:
            out["folder"] = _folder_text(out["folder"])
        except InvalidInputError:
            out["folder"] = ""
    return out


def _folder_text(value) -> str:
    """`value` as a full folder path; InvalidInputError when it isn't one."""
    if not isinstance(value, str) or len(value) > _MAX_FOLDER_LEN or "\x00" in value:
        raise InvalidInputError("The backup folder must be a full folder path.")
    value = value.strip()
    if not os.path.isabs(value):
        raise InvalidInputError("The backup folder must be a full folder path, starting "
                                "with the drive letter.")
    return os.path.normpath(value)


def folder_refusal(folder: str):
    """Why copies can't be kept in `folder` ("" = the default, always fine),
    or None. Asked before every run, not only when the folder is chosen: a
    library.db put there later, or a setting saved on another PC, breaks the
    same rules."""
    if not folder:
        return None
    real = os.path.realpath(folder)
    lib = os.path.realpath(db.LIBRARY_DIR)
    backups = os.path.join(lib, "backups")
    if (real == lib or real.startswith(lib + os.sep)) and not (
            real == backups or real.startswith(backups + os.sep)):
        return ("The backup folder can't be inside the library (it would be copied into its own "
                "backups). Pick a folder outside it.")
    # A backup with media goes through a media folder that is a link.
    for name in lrs._RESTORE_MEDIA_DIRS:
        media = os.path.realpath(os.path.join(lib, name))
        if real == media or real.startswith(os.path.join(media, "")):
            return (f"The backup folder can't be inside the folder that the library's {name} folder is a "
                    "link to (it would be copied into its own backups). Pick a folder outside it.")
    if real in {os.path.join(lib, *sub) for sub in las.ARTIFACT_SUBDIRS.values()}:
        return ("That folder holds the manual backups and exports; pick a folder of its own (the "
                "default is fine).")
    # Another library's folder (or its backups/auto): its copies would
    # share the folder with ours, and its default folder adopts untagged
    # copies. Detected by a library.db in the folder or above it.
    path = real
    while path != lib:
        if os.path.isfile(os.path.join(path, "library.db")):
            return ("There is a library.db in the backup folder or in a folder above it, so it looks "
                    "like another library's folder. Pick another folder, or move that library.db out "
                    "of there.")
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return None


def _check_folder(value) -> str:
    if value is None or value == "":
        return ""
    folder = _folder_text(value)
    refusal = folder_refusal(folder)
    if refusal:
        raise InvalidInputError(refusal)
    if not os.path.isdir(folder):
        raise InvalidInputError("That backup folder doesn't exist. Create it first.")
    return folder


def folder_path(folder: str) -> str:
    return folder or os.path.join(db.LIBRARY_DIR, *DEFAULT_SUBDIR)


def _get_state() -> dict:
    stored = db.get_app_setting(STATE_KEY, None)
    return dict(stored) if isinstance(stored, dict) else {}


def _update_state(**fields):
    state = _get_state()
    state.update(fields)
    db.set_app_setting(STATE_KEY, state)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _iso(dt: datetime.datetime) -> str:
    try:
        return dt.astimezone(datetime.timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, ValueError):     # a date at the very edge of the range
        return dt.isoformat(timespec="seconds")


def _parse(value):
    """A UTC datetime from an ISO string, or None -- also for one that
    can't be moved to UTC (an offset at the edge of the date range)."""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.datetime.fromisoformat(value)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except (ValueError, OverflowError):
        return None


def _later(a: datetime.datetime, b: datetime.datetime, slack=datetime.timedelta(0)) -> bool:
    """a is more than `slack` after b; never raises at the edge of the date
    range (nothing is later than the latest date)."""
    try:
        return a > b + slack
    except OverflowError:
        return False


def last_media_at(state: dict):
    """When the last copy with media that counts for the schedule was made.
    A state saved before those had their own date only has the last copy's
    kind to go by."""
    if "last_media_success_at" in state:
        return _parse(state["last_media_success_at"])
    return None if state.get("last_copy_kind") == "db-only" else _parse(state.get("last_success_at"))


def _last_run(settings: dict, state: dict):
    """The last run that counts for the schedule (see the module docstring)."""
    return last_media_at(state) if settings["include_media"] else _parse(state.get("last_success_at"))


def next_run_at(settings=None, state=None):
    """When the next automatic backup is due (UTC datetime), or None when
    automatic backups are off. Never run yet = due now."""
    settings = settings or get_settings()
    if not settings["enabled"]:
        return None
    state = _get_state() if state is None else state
    last = _last_run(settings, state)
    now = _now()
    # Never run, or a last run dated in the future (the clock ran ahead and
    # was corrected): due at the next check.
    if last is None or last > now:
        return now
    return last + datetime.timedelta(days=FREQUENCIES[settings["frequency"]])


def is_due(now=None, settings=None, state=None) -> bool:
    settings = settings or get_settings()
    if not settings["enabled"]:
        return False
    state = _get_state() if state is None else state
    now = now or _now()
    last = _last_run(settings, state)
    attempt = _parse(state.get("last_attempt_at"))
    cancelled = state.get("last_cancelled_at")
    stopped = state.get("last_error") or (cancelled is not None
                                          and cancelled == state.get("last_attempt_at"))
    if settings["include_media"] and not stopped:
        # A run that found a media folder out of reach wrote a copy without it, which
        # doesn't count: tried again like a failed run.
        attempt = _parse(state.get("last_media_attempt_at"))
        stopped = attempt is not None and (last is None or attempt > last)
    if (stopped and attempt is not None and attempt <= now
            and now - attempt < RETRY_AFTER_FAILURE):
        return False
    if last is None or last > now:     # a future date: the clock was wrong then
        return True
    return now - last >= datetime.timedelta(days=FREQUENCIES[settings["frequency"]])


# A run is "stale" only after this many missed intervals plus a day, so a PC
# that was off over a weekend doesn't raise an alarm that the next hourly
# check would clear.
STALE_AFTER_INTERVALS = 2
STALE_GRACE = datetime.timedelta(days=1)


def same_drive_as_library(folder: str = "") -> bool:
    """True when the backup folder is on the same drive as the library, so
    one drive failure takes the copies with it. The default folder always is."""
    def volume(path):
        # The folder may not exist yet (or the drive may be unplugged):
        # judge by the nearest ancestor that does.
        probe = os.path.abspath(path)
        while not os.path.exists(probe):
            parent = os.path.dirname(probe)
            if parent == probe:
                break
            probe = parent
        try:
            return os.stat(probe).st_dev
        except OSError:
            return os.path.splitdrive(probe)[0].upper()
    return volume(folder_path(folder)) == volume(db.LIBRARY_DIR)


# A brand-new library has little to lose; the note waits until there is.
SAME_DRIVE_NOTE_MIN_TITLES = 5
SAME_DRIVE_DISMISSED_KEY = "auto_backup.same_drive_note_dismissed"


def same_drive_note_due(settings: dict) -> bool:
    """The one-time note that the copies sit on the library's own drive (the
    default folder always does): until the owner dismisses it. The titles are
    counted last because the settings page asks on every load."""
    return bool(settings["enabled"]
                and not db.get_app_setting(SAME_DRIVE_DISMISSED_KEY, False)
                and same_drive_as_library(settings["folder"])
                and db.has_at_least_dramas(SAME_DRIVE_NOTE_MIN_TITLES))


def dismiss_same_drive_note() -> None:
    db.set_app_setting(SAME_DRIVE_DISMISSED_KEY, True)


def problem(settings: dict, state: dict, now=None):
    """Why the owner should look at the backups, or None: "folder" (the
    chosen folder breaks a rule, so no copy can be made), "failing" (the last
    run failed), "stale" (no run that counts for a long while) or
    "files_missing" (a folder of the library was out of reach in the last
    run, or the last copy with media lacks much of the media). Backups
    turned off are the owner's choice, so they are reported ("off") only
    once the newest copy is over 7 days old, or there is none."""
    if not settings["enabled"]:
        # Off is the owner's choice, but nothing on screen said so when it went
        # unnoticed for weeks, and any copy (an update's too) counts as recent.
        last = _parse(state.get("last_success_at"))
        now = now or _now()
        return "off" if last is None or last > now or now - last > OFF_NOTICE_AFTER else None
    if folder_refusal(settings["folder"]):
        return "folder"
    if state.get("last_error"):
        return "failing"
    last = _last_run(settings, state)
    now = now or _now()
    if last is not None and last <= now:
        limit = datetime.timedelta(days=FREQUENCIES[settings["frequency"]]
                                   * STALE_AFTER_INTERVALS) + STALE_GRACE
        if now - last > limit:
            return "stale"
    if state.get("last_out_of_reach") or (
            settings["include_media"] and state.get("last_media_whole") is False):
        return "files_missing"
    return None


def _target_dir(create: bool) -> str:
    path = folder_path(get_settings()["folder"])
    if create:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            raise ServiceError("The backup folder could not be created.") from None
    return path
