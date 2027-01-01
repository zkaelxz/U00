"""
services/queue_service.py -- the user-managed job queue on the Jobs page:
titles and steps lined up to run one at a time, now or once at a set time.

The queue is one JSON document in app_settings (`QUEUE_KEY`). An item names
only a title and a step; every option comes from the title's saved choices
when the item starts, through the same service entry points the stage
buttons use, so GPU slots, the exclusive hold, ownership and the spending
caps apply exactly as for a click. An item that cannot start is marked
skipped with the plain reason and the queue moves on.

The runner is one daemon thread (`start_runner` / `stop_runner`, started
with the server). It holds `_lock` only while it reads or writes the
document, never while a job runs, and reads job state through
`jobs_service.get_job`, the same call the Jobs page uses.

Nothing is resumed after a restart: a running item becomes interrupted and a
start time that passed while the app was off (or the PC slept through it)
becomes "missed", which only the owner can turn into a run, and a restored
library brings back no start time.
"""

import contextlib
import datetime
import json
import logging
import re
import threading
import time
import uuid
from typing import Optional

import db
from engine_backends import shared as engine_shared
from engine_backends import engine_registry
from engine_backends import local as local_engine
from lib import model_offline
from jobs import user_caps
from lib.errors import (ConflictError, ForbiddenError, InvalidInputError, NotFoundError,
                        RateLimitedError, ServiceError, UnsupportedOperationError)
from jobs import job_results
from services import (auth_service, export_service, inbox_service, jobs_service, series_auto_service, quick_video_service,
                      model_readiness_service, ownership_service, profile_service, queue_night, settings_service,
                      transcribe_service, transcribe_options_service, translate_run_service)
from services.queue_export_settings import (EXPORT_KEYS, changed_rows as _export_changed_rows,
                                            check_export_settings, export_fields, run_export)
from services.queue_translate_settings import (TRANSLATE_KEYS, _NO_CAP, _cap_left, _check_translate_spend, _queued_model_and_batch,  # noqa: F401  (_NO_CAP is read from here)
                                               _translate_cost, check_translate_settings, translate_changed_rows, translate_fields)
from services.queue_transcribe_settings import (_LANGUAGES, _changed_rows, _on, _row, _transcribe_fields,
                                                 _transcribe_rows)
from lib import acting

QUEUE_KEY = "job_queue"
QUEUE_VERSION = 1
MAX_ITEMS = 200
# One member can't fill the shared list and lock everyone else out.
MAX_ITEMS_PER_MEMBER = 100
# Members together can't either: the rest of the list is always the PC owner's (and admins' at the PC).
MAX_MEMBER_ITEMS = 150
STEPS = ("transcribe", "translate", "export")
# Added only by Quick video translate; never a step to pick.
DOWNLOAD = "download"
# The glossary scan of a title's lines (or, with source "novel", its novel text); added only by a
# title page's one-button start, as are a novel's link import, its text and its lines.
NAMES = "names"
IMPORT, TEXT, LINES = "import", "text", "lines"
# A phone save's later chapters added to the text of a novel that already has lines.
APPEND = "append"
# The Add box's run: follow the transcription its upload started, then translate with the box's choices.
FOLLOW, RUN_TRANSLATE, RUN_SCANLATE = "follow", "run_translate", "run_scanlate"
_PAGE_STEPS = (IMPORT, TEXT, APPEND, LINES, NAMES, FOLLOW, RUN_TRANSLATE, RUN_SCANLATE)
_ALL_STEPS = (DOWNLOAD,) + STEPS + _PAGE_STEPS
# A chain saved before items recorded the steps they wait for is a Quick video run, in this order.
_LEGACY_CHAIN = (DOWNLOAD,) + STEPS
_UNFINISHED = "An earlier step of this run did not finish."
_BEHIND_TONIGHT = "Waits for this title's earlier step, which runs tonight."
_BEHIND_PAUSED = "Waits for this title's earlier step, which is paused."
POLL_SECONDS = 5.0
# A start time first seen this late was slept through (the PC was asleep, so
# nothing ticked) and becomes "missed", like one that passed while Baihe was
# off. Far above any tick delay: an export the runner does itself, a slow disk.
SCHEDULE_LATE_SECONDS = 30 * 60

WAITING, RUNNING, DONE, FAILED, SKIPPED, INTERRUPTED, CANCELLED = (
    "waiting", "running", "done", "failed", "skipped", "interrupted", "cancelled")
FINISHED = (DONE, FAILED, SKIPPED, INTERRUPTED, CANCELLED)
RETRYABLE = (FAILED, SKIPPED, INTERRUPTED, CANCELLED)
IDLE, ACTIVE, PAUSED = "idle", "running", "paused"

_HHMM = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_MAX_REASON = 300
_STOPPED_AFTER_FAILURE = "Stopped because an item failed. Start the queue to go on."
_STOPPED_MESSAGE = "The queue stopped because an item failed. Start the queue to go on."
_INTERRUPTED = "Interrupted: Baihe stopped while this ran. Press Retry to run it again."
_NOT_STARTED = "Not started: Baihe stopped before it ran. Press Retry to run it."
_WAITING_FOR_CAP = ("Waiting for other jobs of the account that added it to finish; it "
                    "starts when one of them ends.")
_WAITING_FOR_DISK = "Waiting: this PC is almost out of disk space; it starts once space is freed."
_WAITING_FOR_TOMORROW = ("Waiting: today's job limit for the account that added it is used up; "
                         "it starts again tomorrow, or when the PC owner raises the limit.")
# How long an account's items rest after its daily limit refused one: the limit lasts until
# midnight, so trying every tick would only repeat the refusal, but the owner may raise it sooner.
DAILY_LIMIT_RETRY_SECONDS = 15 * 60
# The same for every member's items while the drive is nearly full: each refused try rewrites the
# queue document, and space comes back in minutes, not in one 5 s tick.
DISK_LOW_RETRY_SECONDS = 60
# Marks the document as this process's. A document without it came from an
# earlier run or a restored backup, and is settled before anything reads it,
# so neither can resume work on its own.
_INSTANCE = uuid.uuid4().hex

_lock = threading.Lock()
_log = logging.getLogger(__name__)
# Start results whose save failed, by item id. Only this process ran those
# starts, so they are written back by the next tick, not read as never started.
_unrecorded: dict = {}
# Job id of each item started here -> the first end of its run (a job snapshot),
# None while it runs. A job id is reused by the title page's own start, which
# replaces the run's record before the next poll can read it.
_runs: dict = {}
_runs_lock = threading.Lock()


def _clock() -> float:
    return time.time()


# --- the document -----------------------------------------------------------

def _empty() -> dict:
    return {"version": QUEUE_VERSION, "instance": _INSTANCE, "state": IDLE,
            "stop_on_failure": False, "overlap_online_translate": False, "schedule": None, "notice": None, "next_id": 1,
            "night": dict(queue_night.DEFAULT_NIGHT), "night_open": None, "items": []}


_SETTING_KEYS = {"transcribe": transcribe_options_service.QUEUE_SETTING_KEYS,
                 "translate": TRANSLATE_KEYS, "export": EXPORT_KEYS, DOWNLOAD: ("url", "lend_login", "keep_video_on_site"), NAMES: ("source", "engine", "model"),
                 IMPORT: ("url", "local"), TEXT: (), APPEND: ("from_chapter",),
                 LINES: ("engine", "model", "chapter_from", "chapter_to", "one_narrator", "cost_accepted", "append"),
                 FOLLOW: ("job_id",), RUN_TRANSLATE: ("engine", "locale", "model", "capped", "new_lines_only"),
                 RUN_SCANLATE: ("engine",)}


def _clean_settings(raw, step: str) -> dict:
    """A stored item's own settings, reduced to the keys and kinds its step's run accepts:
    the document is editable on disk, and these reach the step's start."""
    if not isinstance(raw, dict):
        return {}
    keep = {}
    for key in _SETTING_KEYS[step]:
        value = raw.get(key)
        if isinstance(value, (bool, int, str)):
            keep[key] = value
    return keep


def _clean_item(raw) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    try:
        item_id, drama_id = int(raw["id"]), int(raw["drama_id"])
    except (KeyError, TypeError, ValueError):
        return None
    if raw.get("step") not in _ALL_STEPS or raw.get("status") not in (WAITING, RUNNING) + FINISHED:
        return None
    uid = raw.get("user_id")
    chain = raw["chain"] if isinstance(raw.get("chain"), str) and raw["chain"] else None
    needs = raw.get("needs")
    if isinstance(needs, list):
        needs = [n for n in needs if n in _ALL_STEPS]
    elif chain and raw["step"] in _LEGACY_CHAIN:
        needs = list(_LEGACY_CHAIN[:_LEGACY_CHAIN.index(raw["step"])])
    else:
        needs = []
    return {"id": item_id, "drama_id": drama_id, "step": raw["step"], "status": raw["status"],
            "reason": _short(raw.get("reason")), "job_id": raw.get("job_id") or None,
            "user_id": uid if isinstance(uid, int) else None,
            "override": bool(raw.get("override")),
            # Added with an admin's own rights, not a device token's or scheduled work's member
            # rights. Items saved before it was recorded count as a member's for the disk hold.
            "by_admin": bool(raw.get("by_admin")),
            "chain": chain, "needs": needs if chain else [],
            # Started by a button, not by the queue's Start: runs without the queue running.
            "now": bool(raw.get("now")),
            # A waiting item its adder paused: the queue skips it until it is resumed.
            "held": bool(raw.get("held")),
            # Waits for the night window and an idle PC (services/queue_night.py).
            "tonight": bool(raw.get("tonight")),
            # Not tried again before this time: its account's daily job limit is used up.
            "not_before": raw["not_before"] if type(raw.get("not_before")) in (int, float) else None,
            "auto_series": raw["auto_series"] if type(raw.get("auto_series")) is int else None,
            "settings": _clean_settings(raw.get("settings"), raw["step"]),
            # Items saved before "at_pc" was recorded count as away from the PC:
            # "override" is also true for an admin on the admin listener who
            # was not at the PC.
            "at_pc": bool(raw.get("at_pc", False)),
            "added_at": raw.get("added_at"), "started_at": raw.get("started_at"),
            "finished_at": raw.get("finished_at")}


def _load(now: float | None = None, settle: bool = False) -> dict:
    """Caller holds _lock. A stored document from another version, or one
    that is not a queue at all, starts an empty queue rather than guessing."""
    raw = db.get_app_setting(QUEUE_KEY, None)
    if not isinstance(raw, dict) or raw.get("version") != QUEUE_VERSION:
        return _empty()
    doc = _empty()
    doc["state"] = raw.get("state") if raw.get("state") in (IDLE, ACTIVE, PAUSED) else IDLE
    doc["stop_on_failure"] = bool(raw.get("stop_on_failure"))
    doc["overlap_online_translate"] = bool(raw.get("overlap_online_translate"))
    sched = raw.get("schedule")
    if isinstance(sched, dict) and isinstance(sched.get("start_at"), (int, float)) \
            and _HHMM.match(str(sched.get("time") or "")):
        doc["schedule"] = {"time": sched["time"], "start_at": float(sched["start_at"]),
                           "missed": bool(sched.get("missed"))}
    doc["notice"] = _short(raw.get("notice")) or None
    doc["night"] = queue_night.clean_night(raw.get("night"))
    doc["night_open"] = raw["night_open"] if type(raw.get("night_open")) in (int, float) else None
    doc["items"] = [i for i in (_clean_item(r) for r in raw.get("items") or [])
                    if i is not None][:MAX_ITEMS]
    ids = [i["id"] for i in doc["items"]]
    doc["next_id"] = max([int(raw.get("next_id") or 1)] + [i + 1 for i in ids])
    if settle or raw.get("instance") != _INSTANCE:
        _settle(doc, _clock() if now is None else now)
    return doc


def _settle(doc: dict, now: float) -> None:
    """Nothing resumes in a new process: a running item is interrupted, the
    queue stops, and a start time already passed becomes "missed"."""
    for item in doc["items"]:
        if item["status"] == RUNNING:
            _finish(item, INTERRUPTED, _INTERRUPTED, now)
            _log_settled(item, f"was running (job {item['job_id'] or 'not recorded'})")
        elif item["status"] == WAITING and item["now"]:
            # It would otherwise start on its own in the new process, which the queue never does.
            _finish(item, INTERRUPTED, _NOT_STARTED, now)
            _log_settled(item, "was due to start, not started")
    doc["state"] = IDLE
    if doc["schedule"] and now >= doc["schedule"]["start_at"]:
        doc["schedule"]["missed"] = True
    doc["instance"] = _INSTANCE
    doc["settled"] = True


def _log_settled(item: dict, where: str) -> None:
    with contextlib.suppress(Exception):
        import applog
        applog.get_logger().warning(
            f"Interrupted queue item {item['id']} ({item['step']}, title #{item['drama_id']}): "
            f"{where} when Baihe stopped; marked interrupted, left for the person to press Retry.")


def _save(doc: dict) -> None:
    doc.pop("settled", None)
    db.set_app_setting(QUEUE_KEY, doc)


def _short(text) -> str:
    if not text:
        return ""
    return engine_shared.redact_secrets(str(text))[:_MAX_REASON]


def _find(doc: dict, item_id: int) -> dict:
    for item in doc["items"]:
        if item["id"] == item_id:
            return item
    raise NotFoundError("No such queue item.")


# --- who may see and change what ----------------------------------------------

def _overrides(principal) -> bool:
    """The local owner, auth off, or an admin at the PC: the queue's owner."""
    return principal is None or bool(principal.get("is_local_owner")) \
        or bool(principal.get("is_admin") and principal.get("admin_override"))


def _title_owner(drama_id: int):
    row = db.get_item_ownership("drama", drama_id)
    return row.get("owner_user_id") if row else None


def _owns_title(principal, drama_id: int) -> bool:
    if not ownership_service.can_edit_drama(principal, drama_id):
        return False
    if _overrides(principal):
        return True
    uid = ownership_service.user_id(principal)
    return uid is not None and _title_owner(drama_id) == uid


def _sees(principal, item: dict, owner_of=_title_owner) -> bool:
    if ownership_service.sees_every_job(principal):
        return True
    uid = ownership_service.user_id(principal)
    return uid is not None and owner_of(item["drama_id"]) == uid


def _may_change(principal, item: dict, owner_of=_title_owner) -> bool:
    if _overrides(principal):
        return True
    uid = ownership_service.user_id(principal)
    return uid is not None and item["user_id"] == uid and _sees(principal, item, owner_of)


def _controls(principal) -> bool:
    """Who may start, pause or schedule the queue: the queue's owner, or any admin (a phone has no admin_override)."""
    return _overrides(principal) or bool(principal.get("is_admin"))


def _require_controls(principal) -> None:
    # Starting the queue starts every account's items on the owner's PC and
    # keys, so only an admin (or the PC owner) may start, pause or schedule it.
    if not _controls(principal):
        raise ForbiddenError("Only an admin can start, pause or schedule the queue.")


# --- reading -----------------------------------------------------------------

def _title_name(drama: Optional[dict]) -> str:
    if not drama:
        return "Deleted title"
    return drama.get("title_en") or drama.get("title_zh") or f"Title {drama.get('id')}"


def _translate_engine(drama: dict) -> str:
    from services import engine_routing_service
    return engine_routing_service.title_translation_engine(drama)


def _item_changed_rows(item: dict, drama: Optional[dict]) -> list:
    if not item["settings"] or not drama or item["step"] in (DOWNLOAD,) + _PAGE_STEPS:
        return []   # the link is not shown, and a page's run changes nothing of the title's options
    step_rows = {"translate": translate_changed_rows, "export": _export_changed_rows}.get(item["step"])
    return step_rows(item["settings"]) if step_rows else _changed_rows(item, drama)


def _view_item(principal, item: dict, drama: Optional[dict], owner_of, night_wait: Optional[str] = None,
               behind: Optional[str] = None) -> dict:
    out = {k: item[k] for k in ("id", "drama_id", "step", "status", "job_id",
                                "added_at", "started_at", "finished_at")}
    out["reason"] = item["reason"] or None
    out["held"] = bool(item.get("held")) and item["status"] == WAITING
    out["tonight"] = bool(item.get("tonight"))
    out["page_run"] = bool(item.get("now"))
    if out["tonight"] and item["status"] == WAITING and not out["reason"]:
        out["reason"] = night_wait
    elif item["status"] == WAITING and not out["reason"] and behind == _BEHIND_PAUSED:
        out["reason"] = behind
    elif item["status"] == WAITING and not out["reason"] and behind and night_wait:
        out["reason"] = behind
    out["title"] = _title_name(drama)
    out["mine"] = _may_change(principal, item, owner_of)
    out["engine"] = None
    out["paid"] = False
    out["changed_settings"] = _item_changed_rows(item, drama)
    if item["step"] == "translate" and drama:
        engine = _translate_engine(drama)
        out["engine"] = engine
        out["paid"] = translate_run_service.engine_cap_applies(
            engine, settings_service.resolve_gemini_free_tier(None), None)
    return out


def get_queue(principal) -> dict:
    with _lock:
        doc = _load()
    # Up to MAX_ITEMS rows often share a title: read each title once per call.
    dramas, owners = {}, {}

    def drama_of(did):
        if did not in dramas:
            dramas[did] = db.get_drama(did)
        return dramas[did]

    def owner_of(did):
        if did not in owners:
            owners[did] = _title_owner(did)
        return owners[did]
    monthly = settings_service.get_monthly_cap_usd()
    night_wait = None
    if any(i.get("tonight") and i["status"] == WAITING for i in doc["items"]):
        night_wait = (queue_night.waiting_text(doc["night"]) if not queue_night.in_window(doc["night"], _clock())
                      else None if queue_night.pc_idle() else queue_night.IDLE_WAIT_TEXT)
    behind_paused, behind_tonight = _behind_earlier_step(doc["items"])

    def behind(item_id):
        return (_BEHIND_PAUSED if item_id in behind_paused
                else _BEHIND_TONIGHT if item_id in behind_tonight else None)
    return {
        "version": QUEUE_VERSION,
        "state": doc["state"],
        "stop_on_failure": doc["stop_on_failure"],
        "overlap_online_translate": doc["overlap_online_translate"],
        "schedule": dict(doc["schedule"]) if doc["schedule"] else None,
        "night": dict(doc["night"]),
        "notice": doc["notice"],
        "max_items": MAX_ITEMS,
        "can_control": _controls(principal),
        "monthly_cap_usd": monthly,
        "items": [_view_item(principal, i, drama_of(i["drama_id"]), owner_of, night_wait, behind(i["id"]))
                  for i in doc["items"] if _sees(principal, i, owner_of)],
    }


# --- saved settings of a step -------------------------------------------------

def _translate_rows(drama: dict, settings: Optional[dict] = None) -> list:
    from translate import translation_guide
    from services import language_pack_service, vdb_names_service
    drama_id = drama["id"]
    args = _translate_run_args(drama)
    engine = args["engine"]
    # The queued run repeats the title's last run (start_translate_run reads the same values).
    last = profile_service.title_run_defaults(drama, engine, engine)
    saved_model, saved_batch = _queued_model_and_batch(drama, engine)
    # The item's own model and batch size, so the cost line prices what the run will spend.
    saved_model = (settings or {}).get("model", saved_model)
    saved_batch = (settings or {}).get("batch_size", saved_batch)
    model = saved_model or engine_registry.effective_default_model(engine)
    novel = drama.get("content_mode") == "novel_narration"
    preset = translation_guide.STYLE_PRESETS[last.get("style_preset") or ("novel" if novel else "audio_drama")]
    options = translate_run_service.get_translate_config_defaults(novel, engine, model)
    terms = len(db.list_run_glossary_terms(drama))
    packs = [p["name"] for p in language_pack_service.get_title_packs(drama_id)["packs"] if p["enabled"]]
    override = settings_service.reply_guard_override()
    guard = engine_registry.default_reply_guard(engine, model) if override is None else override
    return [
        _row("Engine and model", model or "", engine),
        _row("Tone and character voice", preset["label"]),
        _row("Source language", _LANGUAGES.get(drama.get("source_language") or "zh", "Chinese")),
        _row("English variant", args["locale"]),
        _row("Style note", "Set" if args["style_note"] else "None"),
        _row("Batch size", saved_batch or options["batch_size"]),
        _row("Glossary", f"On, {terms} terms" if terms else "Off, no glossary terms yet"),
        _row("Language packs", ", ".join(packs) if packs else "Off"),
        _row("VTuber names", _on(vdb_names_service.is_enabled(drama_id))),
        _row("Reply check", _on(guard)),
        # Only a bulk run waits for DeepSeek's off-peak hours; the queue starts a normal one.
        _row("Off-peak start", "Off: the queue runs it right away"),
        _row("Cost", _translate_cost(drama_id, engine, saved_model, saved_batch,
                                     (settings or {}).get("style_preset"))),
        _row("Monthly cap left", _cap_left()),
    ]


def step_settings(principal, drama_id: int, step: str, holds_paid: bool = False,
                  holds_edit: bool = True, settings: Optional[dict] = None) -> dict:
    """Read-only: the settings a queued `step` would use for this title,
    resolved by the same functions the queue's own run calls."""
    if step not in STEPS:
        raise InvalidInputError("Step must be transcribe, translate or export.")
    drama = db.get_drama(drama_id)
    if drama is None or not _owns_title(principal, drama_id):
        raise NotFoundError("Title not found.")
    if step == "translate":
        rows = _translate_rows(drama, check_translate_settings(drama, _translate_engine(drama), settings, holds_paid))
    elif step == "transcribe":
        rows = _transcribe_rows(drama)
    else:
        rows = [_row("Format", "SRT"), _row("Language", "English"),
                _row("Saved as", "The title's subtitle download")]
    if step == "transcribe":
        fields = _transcribe_fields(drama, holds_paid, holds_edit)
    elif step == "translate":
        fields = translate_fields(drama, _translate_run_args(drama), holds_paid, holds_edit)
    else:
        fields = export_fields(holds_edit)
    return {"drama_id": drama_id, "step": step, "title": _title_name(drama), "rows": rows,
            "fields": fields}


# --- changing items ----------------------------------------------------------

def _check_addable(principal, drama_id: int, step: str, holds_paid: bool, at_pc: bool,
                   settings: Optional[dict], holds_edit: bool) -> dict:
    """The checks every add shares; returns the validated per-item settings."""
    if step not in STEPS:
        raise InvalidInputError("Step must be transcribe, translate or export.")
    drama = db.get_drama(drama_id)
    if drama is None or not _owns_title(principal, drama_id):
        raise NotFoundError("Title not found.")
    if step == "translate" and not holds_paid \
            and not engine_registry.open_to_all_accounts(_translate_engine(drama)):
        raise ForbiddenError("This title translates with a paid engine, which your account "
                             "can't use. Ask the owner, or pick Ollama for the title.")
    if step == "translate":
        settings = check_translate_settings(drama, _translate_engine(drama), settings, holds_paid)
    elif step == "export":
        settings = check_export_settings(settings)
    else:
        settings = transcribe_options_service.check_run_overrides(drama, settings)
    # Saving these same options on the title takes lines.edit; a queued item must not be a way around it.
    if settings and not holds_edit:
        raise ForbiddenError("Changing a step's settings needs permission to edit lines.")
    if settings.get("use_groq") and not holds_paid:
        raise ForbiddenError("Groq is a paid engine, which your account can't use.")
    if step == "transcribe":
        model_readiness_service.require_ready(
            at_pc, model_readiness_service.for_transcribe, drama_id, overrides=settings,
            run_diarize=transcribe_options_service.run_start(drama)["run_diarize"])
    return settings


def _auto_start(doc: dict, uid) -> None:
    """A newly waiting item starts the queue by itself, unless someone paused it, a start time is
    set (a missed one stays missed), or it stopped after a failure (its notice says to start it).
    Another account's waiting items would start with it, so those must be left alone: only an
    idle queue holding nothing but the caller's own items is started here."""
    if doc["state"] != IDLE or doc["notice"] or doc["schedule"]:
        return
    if any(i["status"] == WAITING and not i["now"] and i["user_id"] != uid for i in doc["items"]):
        return
    doc["state"] = ACTIVE


def _append_items(principal, drama_id: int, entries: list, at_pc: bool, chain: Optional[str] = None,
                  auto_series: Optional[int] = None, now: bool = False, tonight: bool = False) -> None:
    """Appends `entries` (step, settings) in order, all or none, under one lock. In a `chain` each
    item waits for the steps before it. `now` items start without the queue's Start."""
    with _lock:
        doc = _load()
        if len(doc["items"]) + len(entries) > MAX_ITEMS:
            raise ConflictError(f"The queue holds at most {MAX_ITEMS} items. "
                                "Clear finished items first.")
        uid = ownership_service.user_id(principal)
        if not _overrides(principal) and sum(
                1 for i in doc["items"] if i["user_id"] == uid) + len(entries) > MAX_ITEMS_PER_MEMBER:
            raise ConflictError(f"You can have at most {MAX_ITEMS_PER_MEMBER} items in the "
                                "queue. Clear your finished items first.")
        if not _overrides(principal) and sum(
                1 for i in doc["items"] if not i["override"]) + len(entries) > MAX_MEMBER_ITEMS:
            raise ConflictError(f"Members can have at most {MAX_MEMBER_ITEMS} items in the queue "
                                "together. Clear your finished items, or ask the PC owner to clear some.")
        for n, (step, settings) in enumerate(entries):
            doc["items"].append({
                "id": doc["next_id"], "drama_id": drama_id, "step": step, "status": WAITING,
                "reason": "", "job_id": None, "user_id": uid,
                "override": _overrides(principal), "at_pc": at_pc, "added_at": _clock(),
                "by_admin": bool(principal and principal.get("is_admin")),
                "chain": chain, "auto_series": auto_series, "settings": settings,
                "needs": [s for s, _ in entries[:n]] if chain else [], "now": now,
                "tonight": bool(tonight) and not now, "started_at": None, "finished_at": None})
            doc["next_id"] += 1
        if not now:
            _auto_start(doc, uid)
        _save(doc)
    _wake.set()


def add_item(principal, drama_id: int, step: str, holds_paid: bool, *, at_pc: bool,
             settings: Optional[dict] = None, holds_edit: bool = True, tonight: bool = False) -> dict:
    """Validates and appends one item. `settings` are this item's own
    changes to the title's saved options; the title is not changed. The title must exist and be the
    caller's; a Translate item on a paid engine needs `engines.paid`, as the
    Translate stage's run does; a Transcribe item added away from the PC
    needs its models on disk (model_readiness_service)."""
    settings = _check_addable(principal, drama_id, step, holds_paid, at_pc, settings, holds_edit)
    _append_items(principal, drama_id, [(step, settings)], at_pc, tonight=tonight)
    return get_queue(principal)


def _add_steps(principal, drama_id: int, steps: tuple, holds_paid: bool, at_pc: bool, tonight: bool = False) -> None:
    """Every step passes the single-step checks first, so a title the caller can't run
    all of adds nothing; then the steps go in, in order, with the title's saved options."""
    for step in steps:
        _check_addable(principal, drama_id, step, holds_paid, at_pc, None, True)
    _append_items(principal, drama_id, [(step, {}) for step in steps], at_pc, tonight=tonight)


def add_all_steps(principal, drama_id: int, holds_paid: bool, *, at_pc: bool, tonight: bool = False) -> dict:
    """Appends Transcribe, Translate and Export for one title, in that order. The queue starts by itself, as for any added item."""
    _add_steps(principal, drama_id, STEPS, holds_paid, at_pc, tonight)
    return get_queue(principal)


def add_auto_episode(series_id: int, drama_id: int, by: dict) -> None:
    """Appends the four-stage run of one episode for the series auto-pipeline,
    as the account that switched it on (`by`: user_id, override, at_pc). The
    adder's permissions are checked as for a click, so an episode they could
    not run themselves (a paid engine they may not use) is refused here."""
    principal = _run_principal({"user_id": by.get("user_id"), "override": bool(by.get("override"))})
    at_pc = bool(by.get("at_pc"))
    holds_paid = _holds(principal, "engines.paid")
    for step in STEPS:
        _check_addable(principal, drama_id, step, holds_paid, at_pc, None, True)
    _append_items(principal, drama_id, [(step, {}) for step in STEPS], at_pc, auto_series=series_id)


def auto_items(series_id: int) -> list:
    """The queue items the series auto-pipeline added, oldest first (read-only)."""
    with _lock:
        return [dict(i) for i in _load()["items"] if i.get("auto_series") == series_id]


def remove_waiting_auto_items(series_id: int) -> int:
    """Drops the series auto-pipeline's items that have not started; returns how many."""
    with _lock:
        doc = _load()
        keep = [i for i in doc["items"] if not (i.get("auto_series") == series_id and i["status"] == WAITING)]
        removed = len(doc["items"]) - len(keep)
        if removed:
            doc["items"] = keep
            _save(doc)
    return removed


def add_bulk(principal, drama_ids: list, step: str, holds_paid: bool, *, at_pc: bool, tonight: bool = False) -> dict:
    """Adds `step` ("all" = the chain) for each title. A title failing the add checks is
    skipped with its reason; the rest go in. The queue starts by itself, as for any added item."""
    if step != "all" and step not in STEPS:
        raise InvalidInputError("Step must be transcribe, translate, export or all.")
    steps = STEPS if step == "all" else (step,)
    added, skipped = [], []
    full = None
    for drama_id in dict.fromkeys(drama_ids):
        if full:
            skipped.append({"drama_id": drama_id, "reason": full})
            continue
        try:
            _add_steps(principal, drama_id, steps, holds_paid, at_pc, tonight)
            added.append(drama_id)
        except ServiceError as e:
            reason = _short(e.message)
            # A full queue or member cap refuses every later title the same way.
            full = reason if isinstance(e, ConflictError) else None
            skipped.append({"drama_id": drama_id, "reason": reason})
    return {"queue": get_queue(principal), "added": added, "skipped": skipped}


def _mutate_item(principal, item_id: int, change) -> dict:
    with _lock:
        doc = _load()
        item = _find(doc, item_id)
        if not _sees(principal, item):
            raise NotFoundError("No such queue item.")
        if not _may_change(principal, item):
            raise ForbiddenError("Only the account that added this item can change it.")
        change(doc, item)
        _save(doc)
    _wake.set()
    return get_queue(principal)


def move_item(principal, item_id: int, direction: str) -> dict:
    """Swaps with the nearest item the caller can see, so a member's move
    never depends on, or reveals, items they can't see."""
    if direction not in ("up", "down"):
        raise InvalidInputError("Direction must be up or down.")

    def change(doc, item):
        items = doc["items"]
        here = items.index(item)
        visible = [n for n, i in enumerate(items) if _sees(principal, i)]
        pos = visible.index(here)
        other = pos - 1 if direction == "up" else pos + 1
        if 0 <= other < len(visible):
            there = visible[other]
            items[here], items[there] = items[there], items[here]
    return _mutate_item(principal, item_id, change)


def _drop_items(doc: dict, dropped: list) -> None:
    """Takes items off the list. A done one's step also leaves the `needs` of the rest of its chain:
    its row was the only record that the step had finished (see _require_chain_finished)."""
    ids = {i["id"] for i in dropped}
    finished = {(i["chain"], i["step"]) for i in dropped if i["chain"] and i["status"] == DONE}
    doc["items"] = [i for i in doc["items"] if i["id"] not in ids]
    for item in doc["items"]:
        item["needs"] = [step for step in item["needs"] if (item["chain"], step) not in finished]


def remove_item(principal, item_id: int) -> dict:
    def change(doc, item):
        if item["status"] == RUNNING:
            raise ConflictError("This item is running. Cancel it first.")
        _drop_items(doc, [item])
    return _mutate_item(principal, item_id, change)


def hold_item(principal, item_id: int, held: bool) -> dict:
    """Pauses (or resumes) one waiting item; the rest of the queue, but for its title's later steps, goes on."""
    def change(doc, item):
        if item["status"] != WAITING:
            raise ConflictError("Only a waiting item can be paused or resumed.")
        item["held"] = held
        if not held:
            _auto_start(doc, item["user_id"])
    return _mutate_item(principal, item_id, change)


def set_item_tonight(principal, item_id: int, tonight: bool) -> dict:
    """Marks a waiting item to run in the night window, or clears the mark (Run now)."""
    def change(doc, item):
        if item["status"] != WAITING or item["now"]:
            raise ConflictError("Only an item waiting for the queue can wait for tonight.")
        if not tonight and item["id"] in _behind_earlier_step(doc["items"])[1]:
            # Running it now would start it before the earlier step it needs; that step may be
            # another account's, or a transcription the adder wanted kept off the PC by day.
            raise ConflictError("An earlier step of this title waits for tonight, and this one runs "
                                "after it. Press Run now on that step first.")
        item["tonight"] = tonight
        if not tonight:
            _auto_start(doc, item["user_id"])
    return _mutate_item(principal, item_id, change)


def cancel_item(principal, item_id: int) -> dict:
    """Cancels a waiting item (it stays listed as cancelled, with Retry) or the job of a running one."""
    with _lock:
        doc = _load()
        item = _find(doc, item_id)
        if not _sees(principal, item):
            raise NotFoundError("No such queue item.")
        if not _may_change(principal, item):
            raise ForbiddenError("Only the account that added this item can change it.")
        if item["status"] == WAITING:
            _finish(item, CANCELLED, "Cancelled.", _clock())
            item["held"] = False
            _save(doc)
            job_id = None
        elif item["status"] == RUNNING and item["job_id"]:
            job_id = item["job_id"]
        elif item["status"] == RUNNING and item["step"] == "export":
            # The export runs inside the runner thread with no job: it stops at its next stage.
            _cancel_requested.add(item["id"])
            job_id = None
        else:
            raise ConflictError("Only a waiting or running item can be cancelled.")
    if job_id:
        jobs_service.cancel_job(job_id, principal)
        _wake.set()
    return get_queue(principal)


def _back_to_waiting(item: dict, at_pc: bool) -> None:
    item.update(status=WAITING, reason="", job_id=None, started_at=None, finished_at=None,
                held=False, not_before=None, at_pc=item["at_pc"] and at_pc)


def retry_item(principal, item_id: int, *, at_pc: bool) -> dict:
    def change(doc, item):
        if item["status"] not in RETRYABLE:
            raise ConflictError("Only a failed, skipped, cancelled or interrupted item can be retried.")
        _back_to_waiting(item, at_pc)
        _auto_start(doc, item["user_id"])
    return _mutate_item(principal, item_id, change)


def interrupted_since(since: float) -> list:
    """The job id of each item a restart stopped at or after `since` (None for
    one whose job had not started): what the restart notice counts, and the
    cut-off jobs it must not count a second time."""
    with _lock:
        doc = _load()
    return [i["job_id"] for i in doc["items"] if i["status"] == INTERRUPTED
            and i["reason"] in (_INTERRUPTED, _NOT_STARTED) and (i["finished_at"] or 0) >= since]


def _needs_paid(engine, model) -> bool:
    """The rule the start routes apply (api.auth.require_engines_allowed): an
    engine not open to every account, or an Ollama hosted tag outside the
    members' ones."""
    return not engine_registry.open_to_all_accounts(engine) or (
        engine == "ollama" and local_engine.cloud_model_needs_paid(model))


# Steps that translate or name with an engine of their own choosing, the title's otherwise.
_ENGINE_STEPS = ("translate", NAMES, LINES, RUN_TRANSLATE, RUN_SCANLATE)


def _may_use_paid(item: dict) -> bool:
    """Could this item run on an engine the caller may not use? Advisory, on
    what the item would run with now (its own engine, else the title's): the
    real gate is still the start, with the adder's rights. Raises a
    ServiceError for transcribe settings that no longer apply."""
    settings = item.get("settings") or {}
    if settings.get("use_groq"):
        return True
    drama = db.get_drama(item["drama_id"])
    if item["step"] in _ENGINE_STEPS:
        engine = settings.get("engine") or (_translate_engine(drama) if drama else None)
        if engine is None:
            return False
        model = settings.get("model")
        if model is None and drama and not settings.get("engine"):
            model = _queued_model_and_batch(drama, engine)[0]
        return _needs_paid(engine, model or engine_registry.effective_default_model(engine))
    if item["step"] == "transcribe" and drama:
        effective = transcribe_options_service.apply_run_overrides(drama, settings)
        return bool(effective.get("use_groq")) or transcribe_options_service.uses_claude_read(effective)
    return False


def retry_interrupted(principal, *, holds_paid: bool, at_pc: bool) -> dict:
    """The restart notice's "Run them again": every interrupted item the
    caller may change goes back to waiting, as Retry does, and the queue
    starts when the caller may start it. An item that could run on a paid
    engine is left as it is unless the caller holds engines.paid, even
    though it would run with its adder's rights: the press is what starts it.
    For such a caller an item whose saved settings no longer apply is left
    too, for its own Retry to explain; a caller with engines.paid skips that
    check, so the item goes back and fails at its start."""
    retried = skipped_paid = skipped_stale = 0
    with _lock:
        doc = _load()
        for item in doc["items"]:
            if item["status"] != INTERRUPTED or not _sees(principal, item) \
                    or not _may_change(principal, item):
                continue
            if not holds_paid:
                try:
                    paid = _may_use_paid(item)
                except ServiceError:
                    skipped_stale += 1
                    continue
                if paid:
                    skipped_paid += 1
                    continue
            _back_to_waiting(item, at_pc)
            retried += 1
        if retried and _controls(principal):
            doc["state"], doc["notice"] = ACTIVE, None
            if doc["schedule"] and doc["schedule"]["missed"]:
                doc["schedule"] = None
        elif retried:
            _auto_start(doc, ownership_service.user_id(principal))
        started = doc["state"] == ACTIVE
        _save(doc)
    _wake.set()
    return {"retried": retried, "skipped_paid": skipped_paid, "skipped_stale": skipped_stale,
            "started": bool(retried) and started}


def clear_finished(principal) -> dict:
    with _lock:
        doc = _load()
        _drop_items(doc, [i for i in doc["items"]
                          if i["status"] in FINISHED and _sees(principal, i) and _may_change(principal, i)])
        _save(doc)
    return get_queue(principal)


# --- run controls --------------------------------------------------------------

def start(principal) -> dict:
    _require_controls(principal)
    with _lock:
        doc = _load()
        doc["state"] = ACTIVE
        doc["notice"] = None
        if doc["schedule"] and doc["schedule"]["missed"]:
            doc["schedule"] = None
        _save(doc)
    _wake.set()
    return get_queue(principal)


def pause(principal) -> dict:
    """Stops new starts; a running item's job carries on (Cancel stops it)."""
    _require_controls(principal)
    with _lock:
        doc = _load()
        if doc["state"] == ACTIVE:
            doc["state"] = PAUSED
        _save(doc)
    return get_queue(principal)


def next_occurrence(hhmm: str, now: float) -> float:
    """The next time the PC's clock reads hhmm, strictly after now."""
    m = _HHMM.match(hhmm or "")
    if not m:
        raise InvalidInputError("Pick a start time as HH:MM.")
    here = datetime.datetime.fromtimestamp(now)
    at = here.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    if at.timestamp() <= now:
        at = at + datetime.timedelta(days=1)
    return at.timestamp()


def set_schedule(principal, hhmm: Optional[str], now: float | None = None) -> dict:
    """hhmm None clears the schedule (also a missed one)."""
    _require_controls(principal)
    now = _clock() if now is None else now
    sched = None if hhmm is None else {"time": hhmm, "start_at": next_occurrence(hhmm, now),
                                       "missed": False}
    with _lock:
        doc = _load()
        doc["schedule"] = sched
        _save(doc)
    _wake.set()
    return get_queue(principal)


def set_night(principal, start: str, end: str, self_check: bool) -> dict:
    """The night window Tonight items wait for (HH:MM on the PC's clock), and the nightly self-check switch."""
    _require_controls(principal)
    queue_night.check_night(start, end)
    with _lock:
        doc = _load()
        doc["night"] = {"start": start, "end": end, "self_check": bool(self_check)}
        _save(doc)
    _wake.set()
    return get_queue(principal)


def set_policy(principal, stop_on_failure: Optional[bool] = None,
               overlap_online_translate: Optional[bool] = None) -> dict:
    _require_controls(principal)
    with _lock:
        doc = _load()
        if stop_on_failure is not None:
            doc["stop_on_failure"] = bool(stop_on_failure)
        if overlap_online_translate is not None:
            doc["overlap_online_translate"] = bool(overlap_online_translate)
        _save(doc)
    return get_queue(principal)


# --- starting one item -------------------------------------------------------

def _run_principal(item: dict):
    """The adder as they are now: permissions are re-read, so a revoked grant
    or a deactivated account stops their waiting items."""
    if item["user_id"] is None:
        return None
    row = db.auth_get_user(item["user_id"])
    if not row or not row["is_active"]:
        raise ForbiddenError("The account that added this item can no longer start jobs.")
    return {"user_id": row["id"], "email": row["email"], "is_admin": bool(row["is_admin"]),
            "admin_override": bool(row["is_admin"]) and item["override"],
            "permissions": auth_service.working_permissions(row["id"])}


def _holds(principal, permission: str) -> bool:
    return principal is None or permission in principal.get("permissions", ())


def _start_transcribe(principal, drama: dict, settings: dict) -> str:
    # Checked on the title as this item will run it, at start: the adder's permission and the
    # title's own choices may both have changed since it was added.
    if settings and not _holds(principal, "lines.edit"):
        raise ForbiddenError("This item changes the step's settings, which needs permission to edit lines.")
    effective = transcribe_options_service.apply_run_overrides(drama, settings)
    if effective.get("use_groq") and not _holds(principal, "engines.paid"):
        raise ForbiddenError("This item transcribes with Groq, which needs paid-engine permission.")
    if transcribe_options_service.uses_claude_read(effective) and not _holds(principal, "engines.paid"):
        raise ForbiddenError("This item reads captions with Claude, which needs paid-engine permission.")
    if (effective.get("transcript_mode") or "have_transcript") == "have_transcript":
        raise UnsupportedOperationError("This title transcribes from a transcript you paste, "
                                        "so it can't run from the queue.")
    # The form's saved run choices (speaker detection, names, prompt), as pressing Transcribe there sends them.
    args = transcribe_options_service.run_start_args(drama)
    if settings:
        args["overrides"] = settings
    return transcribe_service.start_transcribe_run(drama["id"], **args)["job_id"]


def _translate_run_args(drama: dict) -> dict:
    """What a queued translate run is started with beyond the title's own
    saved options; "Saved settings" on the Jobs page reads the same values."""
    default_locale = settings_service.get("default_locale")
    locale, style_note = profile_service.locale_and_note(
        drama, default_locale if default_locale in settings_service.LOCALE_CHOICES else "en-US",
        str(settings_service.get("default_style_note") or ""))
    return {"engine": _translate_engine(drama), "style_note": style_note, "locale": locale}


def _start_translate(principal, drama: dict, settings: Optional[dict] = None,
                     auto_series: Optional[int] = None) -> str:
    args = _translate_run_args(drama)
    holds_paid = _holds(principal, "engines.paid")
    if not engine_registry.open_to_all_accounts(args["engine"]) and not holds_paid:
        raise ForbiddenError("This title translates with a paid engine, which the account "
                             "that added it can't use.")
    # Checked again at start: the adder's permission and the title's engine may have changed since.
    settings = check_translate_settings(drama, args["engine"], settings, holds_paid)
    if settings and not _holds(principal, "lines.edit"):
        raise ForbiddenError("This item changes the step's settings, which needs permission to edit lines.")
    saved = _queued_model_and_batch(drama, args["engine"])
    paid = not engine_registry.is_free_engine(args["engine"])
    # Raises when the series switch is off or its ceiling is spent. The run gets what is left as its own
    # per-job cap: 0 would mean "no cap" to the cost resolver, which ceiling_left never returns.
    left = series_auto_service.ceiling_left(auto_series) if auto_series is not None and paid else None
    _check_translate_spend(drama["id"], settings.get("model", saved[0]), settings.get("batch_size", saved[1]),
                           series_left=left, style_preset=settings.get("style_preset"))
    own = {k: settings[k] for k in ("style_preset", "batch_size") if k in settings}
    return translate_run_service.start_translate_run(
        drama["id"], model=settings.get("model"), style_note=args["style_note"],
        locale=settings.get("locale", args["locale"]), record_run=not settings, **own,
        allow_paid_summary=holds_paid and settings_service.get_monthly_cap_usd() > 0,
        job_cost_cap_usd=left)["job_id"]


def _require_chain_finished(item: dict, items: list) -> None:
    """Raises unless every step this item waits for has a done item in its chain, whatever their
    positions in the queue: moving or removing an item must not run a step on a title that did not get
    its media or lines."""
    done = {other["step"] for other in items if other.get("chain") == item["chain"] and other["status"] == DONE}
    if not set(item.get("needs") or ()) <= done:
        raise ConflictError(_UNFINISHED)


def _start_item(item: dict) -> Optional[str]:
    """Starts the item as its adder; returns the job id, or None for a step
    that finished inline. Raises ServiceError with the reason to skip it."""
    drama = db.get_drama(item["drama_id"])
    if drama is None:
        raise NotFoundError("The title was deleted.")
    if item.get("chain"):
        with _lock:
            items = _load()["items"]
        _require_chain_finished(item, items)
    principal = _run_principal(item)
    if not _owns_title(principal, item["drama_id"]):
        raise ForbiddenError("The account that added this item no longer owns the title.")
    needed = {"export": ("lines.read",), DOWNLOAD: ("jobs.start", "media.import_url"),
              APPEND: ("jobs.start", "lines.edit")}.get(item["step"], ("jobs.start",))
    if item["step"] == LINES and (item.get("settings") or {}).get("append"):
        # Appending a phone save's chapters edits the title's text and lines, as the Source stage's add does.
        needed = ("jobs.start", "lines.edit")
    if not all(_holds(principal, p) for p in needed):
        raise ForbiddenError("The account that added this item can no longer do this step.")
    if item.get("auto_series") is not None:
        series_auto_service.require_on(item["auto_series"])
    token = acting.bind_request()
    # The runner thread outlives this item: the adder's offline mark is set
    # for this start only.
    offline = model_offline.set_offline(not item["at_pc"])
    try:
        # Records the job as the adder's, as if they had pressed the button. _run_principal reads
        # is_admin from the account, so an item an admin's device token added keeps member rules
        # for the disk hold here.
        acting.note_acting_principal(
            principal if principal is None or item.get("by_admin") else dict(principal, held_for_disk=True))
        if item["step"] == DOWNLOAD:
            return quick_video_service.start_download(
                drama, (item.get("settings") or {}).get("url"), item["at_pc"], principal,
                lend_login=(item.get("settings") or {}).get("lend_login") is True,
                keep_video_on_site=(item.get("settings") or {}).get("keep_video_on_site") is True)
        if item["step"] == "transcribe":
            # Again at start: the title's model choice may have changed since it was added.
            model_readiness_service.require_ready(
                item["at_pc"], model_readiness_service.for_transcribe, drama["id"],
                overrides=item.get("settings") or None,
                run_diarize=transcribe_options_service.run_start(drama)["run_diarize"])
            return _start_transcribe(principal, drama, item.get("settings") or {})
        if item["step"] == "translate":
            return _start_translate(principal, drama, item.get("settings") or {}, item.get("auto_series"))
        if item["step"] in _PAGE_STEPS:
            from services import page_run_service
            return page_run_service.start_step(principal, drama, item["step"], item.get("settings") or {})
        _check_not_cancelled(item["id"])
        if item.get("auto_series") is not None:
            export_service.run_auto_qc_flagging(drama["id"])
        _check_not_cancelled(item["id"])
        run_export(drama, item.get("settings") or {})
        return None
    finally:
        model_offline.reset(offline)
        acting.unbind_request(token)


# --- the runner --------------------------------------------------------------

def _watch_run(job_id: str) -> None:
    from jobs import job_table
    job_table.add_change_listener(_note_run_change)
    with _runs_lock:
        _runs[job_id] = None
    _note_run_change(job_id)     # it may have ended already


def _note_run_change(job_id) -> None:
    """Job table listener, called under the job table's lock: it may take the
    GPU guard's lock and _runs_lock after it, never _lock."""
    if job_id not in _runs:
        return
    import background_jobs
    from jobs import gpu_guard
    job = background_jobs.get_status(job_id)
    # A run the GPU guard stopped reads cancelled, but the guard starts it again for the same item.
    if not job or job.get("status") not in ("done", "error", "cancelled") or gpu_guard.restart_pending(job_id):
        return
    with _runs_lock:
        ended = _runs.get(job_id, job)
        # Refreshed only while it is still the same run (same started_at).
        if job_id in _runs and (ended is None or ended.get("started_at") == job.get("started_at")):
            _runs[job_id] = job


def _forget_runs(keep) -> None:
    with _runs_lock:
        for job_id in [j for j in _runs if j not in keep]:
            del _runs[job_id]


def _ended_run_outcome(job_id: str, ended: dict):
    error = job_results.scrub_text(ended.get("error") or "") or None
    outcome, message = job_results.derive_outcome(
        ended.get("status"), error, job_results.project_result(ended.get("result")),
        ended.get("detail_state"), job_id=job_id)
    return _settled({"outcome": outcome, "error": error,
                     "outcome_message": job_results.scrub_text(message)[:job_results.MAX_STR] if message else None})


def _job_outcome(job_id: str):
    """(finished, status, reason) for an item's job, read like the Jobs page.
    The in-memory state is checked first: it is the authority while the job
    runs here, and the record can lag when a status write failed."""
    import background_jobs
    from jobs import gpu_guard
    if gpu_guard.restart_pending(job_id):
        # Stopped by the GPU guard, which starts it again under the same id once the GPU is clear.
        return False, RUNNING, ""
    live = background_jobs.get_status(job_id)
    with _runs_lock:
        ended = _runs.get(job_id)
    if ended is not None and live is not None and (
            live.get("status") in ("queued", "running") or live.get("started_at") != ended.get("started_at")):
        return _ended_run_outcome(job_id, ended)
    if live and live.get("status") in ("queued", "running"):
        return False, RUNNING, ""
    try:
        job = jobs_service.get_job(job_id)
    except NotFoundError:
        return True, FAILED, "The job's record was removed before its result could be read."
    if job["status"] in ("queued", "running"):
        if not live:
            return False, RUNNING, ""
        # The raw in-memory error: scrub it the way get_job scrubs a record's.
        job = {"status": live["status"],
               "error": job_results.scrub_text(live.get("error") or ""),
               "outcome": {"done": "ok", "error": "failed",
                           "cancelled": "cancelled"}.get(live["status"])}
    return _settled(job)


def _settled(job: dict):
    outcome = job.get("outcome")
    if outcome == "failed":
        return True, FAILED, job.get("outcome_message") or job.get("error") or "The job failed."
    if outcome in ("cancelled", "interrupted"):
        return True, CANCELLED, job.get("outcome_message") or "The job was cancelled."
    note = job.get("outcome_message") if outcome in ("partial", "kept_existing") else ""
    return True, DONE, note or ""


def _finish(item: dict, status: str, reason: str, now: float) -> None:
    item.update(status=status, reason=_short(reason), finished_at=now)


def tick(now: float | None = None) -> None:
    """One pass: fire a due schedule, settle the running item, start the next.
    Safe to call from tests with an injected clock."""
    from jobs import job_launch
    if job_launch.is_stopping():
        return     # the stop cancels jobs; the next start marks the item interrupted
    now = _clock() if now is None else now
    with _lock:
        doc = _load(now)
        changed = doc.get("settled", False)
        sched = doc["schedule"]
        if sched and not sched["missed"] and now >= sched["start_at"] + SCHEDULE_LATE_SECONDS:
            sched["missed"] = True
            changed = True
        elif sched and not sched["missed"] and now >= sched["start_at"]:
            doc["schedule"] = None
            doc["state"] = ACTIVE
            doc["notice"] = None
            changed = True
        unrecorded = dict(_unrecorded)
        for result in unrecorded.values():
            _apply_start(doc, *result)
            changed = True
        for claimed in [i for i in doc["items"] if i["status"] == RUNNING and i["job_id"] is None]:
            # Only this thread starts items, and a start finishes before the
            # next tick, so this claim never got as far as a start result.
            _finish(claimed, INTERRUPTED, "Interrupted: its start could not be recorded. "
                    "Check the jobs list, then press Retry if needed.", now)
            changed = True
        running = [(i["id"], i["job_id"]) for i in doc["items"] if i["status"] == RUNNING]
        if changed:
            _save(doc)
        for item_id in unrecorded:
            _unrecorded.pop(item_id, None)
    _forget_runs({job_id for _, job_id in running})
    for item_id, job_id in running:
        finished, status, reason = _job_outcome(job_id)
        if not finished:
            continue
        stopped_for = None
        with _lock:
            doc = _load()
            item = next((i for i in doc["items"] if i["id"] == item_id), None)
            if item is not None and item["status"] == RUNNING:
                _finish(item, status, reason, now)
                with _runs_lock:
                    _runs.pop(job_id, None)
                # A button's start failing is that title's business, not a reason to stop everyone's queue.
                if status == FAILED and doc["stop_on_failure"] and not item["now"]:
                    doc["state"] = IDLE
                    doc["notice"] = _STOPPED_AFTER_FAILURE
                    stopped_for = item
            _save(doc)
        if stopped_for is not None:
            _announce_stop(stopped_for)
    _start_next(now)


def _announce_stop(item: dict) -> None:
    """Once per stop: only the tick that moves the item off RUNNING gets here. The Jobs page's
    notice has no subject, which a phone message needs. It names no title, so the push may say
    the same; the bell entry is the adder's (and the PC owner's and admins')."""
    from services import notification_service
    notification_service.notify_waiting(_STOPPED_MESSAGE, push_text=_STOPPED_MESSAGE,
                                        owner_user_id=item.get("user_id"),
                                        target={"page": "jobs"})


def _overlap_pick(items: list, running: list, ordered: list) -> Optional[dict]:
    """The first of `ordered` that may start beside the running items, or None. Only a
    transcription (the PC's GPU and CPU) beside one translation, which runs on a hosted engine and
    never touches this PC's GPU, and never two runs of one title. It may pass waiting items of other
    titles (the running title's Export, say), but never a waiting step of its own title: All steps
    adds a title's steps unchained, so only queue order keeps its Translate after its Transcribe."""
    if len(running) != 1:
        return None
    other = running[0]
    if other["step"] != "translate" or other["job_id"] is None or db.get_drama(other["drama_id"]) is None:
        return None
    first_of_title = {}
    for i in items:
        if i["status"] == WAITING:
            first_of_title.setdefault(i["drama_id"], i["id"])
    return next((i for i in ordered if i["step"] == "transcribe" and i["drama_id"] != other["drama_id"]
                 and first_of_title[i["drama_id"]] == i["id"]), None)


def _behind_earlier_step(items: list) -> tuple:
    """(paused, tonight): ids of waiting queue items placed after a waiting step of their own title
    that is paused, or that waits for tonight. All steps adds a title's steps unchained, so only
    queue order keeps its Translate after its Transcribe: started first, it is skipped for want of
    lines, or pays to translate lines the later transcription then replaces. A page's start (`now`)
    is the owner's press and is not held."""
    paused_titles, tonight_titles = set(), set()
    paused, tonight = set(), set()
    for i in items:
        if i["status"] != WAITING:
            continue
        if not i["now"]:
            if i["drama_id"] in paused_titles:
                paused.add(i["id"])
            elif i["drama_id"] in tonight_titles:
                tonight.add(i["id"])
        if i.get("held"):
            paused_titles.add(i["drama_id"])
        elif i.get("tonight"):
            tonight_titles.add(i["drama_id"])
    return paused, tonight


def _held_for_disk(item: dict) -> bool:
    """Fails closed: this runs under _lock after an item was claimed, and an error escaping
    there would leave that item RUNNING with no job."""
    if item["user_id"] is None:
        return False
    try:
        return not item.get("by_admin") or user_caps.held_back_by_low_disk(item["user_id"])
    except Exception as exc:
        _log.warning("Could not read an account for the low-disk hold: %s",
                     engine_shared.redact_secrets(str(exc)))
        return True


def _start_next(now: float, deferred=frozenset()) -> None:
    """Starts the first waiting item not in `deferred`. An item whose adder
    is at their running cap (jobs/user_caps.py), or that a nearly full drive
    holds back, goes back to waiting with a reason and the next one is tried,
    so one member's own jobs never hold up the line; the next tick tries it
    again. An adder past their daily job limit has all their waiting items
    rest for DAILY_LIMIT_RETRY_SECONDS, and a nearly full drive rests every
    member's waiting items for DISK_LOW_RETRY_SECONDS."""
    from jobs import job_launch
    if job_launch.exclusive_active() or job_launch.maintenance_active():
        return     # a restore or cleanup holds the library: wait rather than skip everything
    with _lock:
        doc = _load(now)
        running = [i for i in doc["items"] if i["status"] == RUNNING]
        # A paused item holds back its own chain too: a later step would only be skipped for the missing earlier one.
        held_chains = {i["chain"] for i in doc["items"] if i["status"] == WAITING and i.get("held") and i["chain"]}
        behind_paused, behind_tonight = _behind_earlier_step(doc["items"])
        waiting = [i for i in doc["items"] if i["status"] == WAITING and i["id"] not in deferred
                   and not i.get("held") and i["chain"] not in held_chains]
        # Resting and Tonight items still count as waiting below, so the queue doesn't go idle and forget them.
        night_ok = any(i.get("tonight") for i in waiting) and queue_night.in_window(doc["night"], now) \
            and queue_night.pc_idle()
        # A Tonight step holds back its whole run: a later step started now would only be skipped for it.
        tonight_chains = {i["chain"] for i in waiting if i.get("tonight") and i["chain"]}
        # Behind a paused step, but still waiting: the queue must not go idle, as Resume can't restart it
        # while another account's items wait.
        ready = [i for i in waiting if (i.get("not_before") or 0) <= now and i["id"] not in behind_paused
                 and (night_ok or not (i.get("tonight") or i["chain"] in tonight_chains or i["id"] in behind_tonight))]
        # A start pressed on a page goes ahead of the items waiting for the queue's Start.
        ordered = [i for i in ready if i["now"]]
        if doc["state"] == ACTIVE:
            ordered += [i for i in ready if not i["now"]]
        if not ordered:
            if not running and not deferred and doc["state"] == ACTIVE and not waiting:
                doc["state"] = IDLE
                _save(doc)
            return
        item = ordered[0]
        if running:
            # A page's start must not wait behind a queue item that overtook it.
            pressed = [i for i in ordered if i["now"]] or ordered
            item = _overlap_pick(doc["items"], running, pressed) if doc["overlap_online_translate"] else None
            if item is None:
                return
        item.update(status=RUNNING, started_at=now, reason="", job_id=None)
        claimed = dict(item)
        _save(doc)
    status, reason, job_id = RUNNING, "", None
    # (whose waiting items share the refusal, for how many seconds), or None
    wait_reason, rest = _WAITING_FOR_CAP, None
    try:
        with user_caps.refuse_at_cap():
            job_id = _start_item(claimed)
        if job_id is None:
            status = DONE
    except _ItemCancelled:
        status = CANCELLED
    except user_caps.DailyLimitError:
        status, wait_reason = WAITING, _WAITING_FOR_TOMORROW
        rest = (lambda other: other["user_id"] == claimed["user_id"], DAILY_LIMIT_RETRY_SECONDS)
    except user_caps.DiskLowError:
        status, wait_reason = WAITING, _WAITING_FOR_DISK
        rest = (_held_for_disk, DISK_LOW_RETRY_SECONDS)
    except RateLimitedError:
        status = WAITING
    except ServiceError as exc:
        status, reason = SKIPPED, str(exc)
        if job_launch.is_stopping():
            status, reason = INTERRUPTED, ""
    except Exception as exc:     # a bug in a start path must not stop the queue
        _log.warning("Queue item %s did not start: %s", claimed["id"],
                     engine_shared.redact_secrets(str(exc)))
        status, reason = SKIPPED, "It could not start because of an unexpected error."
    if status == RUNNING and job_id is not None:
        _watch_run(job_id)
    result = (claimed["id"], status, reason, job_id, wait_reason, rest, now)
    with _lock:
        _cancel_requested.discard(claimed["id"])    # first, so a failing load or save can't leave it
        try:
            doc = _load()
            _apply_start(doc, *result)
            _save(doc)
        except Exception:
            _unrecorded[claimed["id"]] = result
            raise
    if status == WAITING:
        _start_next(now, deferred | {claimed["id"]})
    elif status != RUNNING:
        _wake.set()     # straight on to the next item


def _apply_start(doc: dict, item_id: int, status: str, reason: str, job_id, wait_reason: str, rest,
                 now: float) -> None:
    """Writes a start's result to the claimed item, which is still RUNNING with no job id."""
    item = next((i for i in doc["items"] if i["id"] == item_id), None)
    if item is None or item["status"] != RUNNING or item["job_id"] is not None:
        return
    if status == RUNNING:
        item["job_id"] = job_id
    elif status == WAITING:
        item.update(status=WAITING, reason=wait_reason, started_at=None)
        if rest is not None:
            shares, seconds = rest
            for other in doc["items"]:
                # A shorter disk rest must not cut short (or relabel) a daily-limit rest.
                if (other["status"] == WAITING and shares(other)
                        and (other.get("not_before") or 0) < now + seconds):
                    other.update(reason=wait_reason, not_before=now + seconds)
    elif status in (INTERRUPTED, CANCELLED):
        _finish(item, status, _INTERRUPTED if status == INTERRUPTED else "Cancelled.", _clock())
    else:
        _finish(item, status, reason and f"Skipped: {reason}", _clock())
        item["job_id"] = job_id


def night_tick(now: float | None = None) -> None:
    """The morning summary once the night window closes, and the nightly self-check inside it. The
    runner calls it apart from tick(), so a test's tick never starts a real model check."""
    now = _clock() if now is None else now
    summary = None
    with _lock:
        doc = _load(now)
        inside = queue_night.in_window(doc["night"], now)
        if inside and doc["night_open"] is None:
            # The window's start, not now: tick() may already have started a Tonight item this poll.
            doc["night_open"] = queue_night.window_start(doc["night"], now)
            _save(doc)
        elif not inside and doc["night_open"] is not None:
            summary = queue_night.summary_text(doc["items"], doc["night_open"])
            doc["night_open"] = None
            _save(doc)
        # Tonight's own items go first; the check gets the night only once they are through.
        pending = doc["state"] == ACTIVE and any(
            i["status"] in (WAITING, RUNNING) and i.get("tonight") and not i.get("held") for i in doc["items"])
        night = dict(doc["night"])
    if summary:
        from services import notification_service
        notification_service.notify_resource_alert(summary, recovered=True)
    if inside and not pending:
        queue_night.maybe_start_self_check(night, now)


def clear_schedule(conn) -> None:
    """Drops the start time from the document on `conn` (a restored library:
    its start time is from the moment the backup was taken, and one still
    ahead would start the queue on its own), and its instance, so the next
    read settles it even when this same server wrote the backup (a running
    queue would otherwise go on starting items). The caller commits."""
    conn.execute("UPDATE app_settings SET value = json_remove(json_set(value, '$.schedule', "
                 "json('null')), '$.instance') WHERE key = ? AND json_valid(value)", (QUEUE_KEY,))


def match_accounts(conn, owners: dict) -> None:
    """On a restored library whose PC keeps its own accounts: each item goes to
    the account `owners` names ({id in the backup: id here}) for whoever added it.
    One added by someone with none here is dropped: without an account it would
    run as the PC's owner. The caller commits."""
    row = conn.execute("SELECT value FROM app_settings WHERE key = ? AND json_valid(value)", (QUEUE_KEY,)).fetchone()
    doc = json.loads(row[0]) if row else None
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        return
    doc["items"] = [{**i, "user_id": owners.get(i.get("user_id"))} for i in doc["items"]
                    if isinstance(i, dict) and (i.get("user_id") is None or i["user_id"] in owners)]
    conn.execute("UPDATE app_settings SET value = ? WHERE key = ?", (json.dumps(doc), QUEUE_KEY))


def restore_at_startup(now: float | None = None) -> None:
    """The queue as this process finds it: nothing resumes on its own. Every
    read settles a document from another process anyway (`_load`), so a
    failure here can't let old work resume; this only saves the result."""
    with _lock:
        _save(_load(now, settle=True))


# Items whose inline step (export) is running in the runner thread, with Cancel pressed: it has
# no job to cancel, so the step checks this before its next stage.
_cancel_requested: set = set()


class _ItemCancelled(Exception):
    pass


def _check_not_cancelled(item_id: int) -> None:
    with _lock:
        if item_id in _cancel_requested:
            raise _ItemCancelled()


_wake = threading.Event()
_stop = threading.Event()
_runner: Optional[threading.Thread] = None


def _loop() -> None:
    while not _stop.is_set():
        try:
            tick()
        except Exception as exc:
            _log.warning("Job queue tick failed: %s", engine_shared.redact_secrets(str(exc)))
        try:
            night_tick()
        except Exception as exc:
            _log.warning("Job queue night check failed: %s", engine_shared.redact_secrets(str(exc)))
        # A database error in a scan must not end this thread: nothing restarts it.
        for scan in (series_auto_service.scan, inbox_service.scan):
            try:
                scan()
            except Exception as exc:
                _log.warning("Job queue scan failed: %s", engine_shared.redact_secrets(str(exc)))
        _wake.wait(POLL_SECONDS)
        _wake.clear()


def start_runner() -> bool:
    """Restores the queue, then starts the runner; False if one already runs."""
    global _runner
    if _runner is not None and _runner.is_alive():
        return False
    try:
        restore_at_startup()
    except Exception as exc:     # _load settles the document on every read regardless
        _log.warning("Job queue restore failed: %s", engine_shared.redact_secrets(str(exc)))
    _stop.clear()
    _runner = threading.Thread(target=_loop, daemon=True, name="api-job-queue")
    _runner.start()
    return True


def stop_runner(timeout: float = 5.0) -> None:
    global _runner
    runner, _runner = _runner, None
    _stop.set()
    _wake.set()
    if runner is not None:
        runner.join(timeout)
