"""services/series_auto_service.py -- a series' auto-pipeline: new episodes go through Transcribe,
Translate, Auto QC and Export on the job queue by themselves, one at a time, inside a spending
ceiling and with a stop for review after the first episode.

State is one JSON document on `series.auto_pipeline`. `scan()` runs on the queue runner's thread
after each tick, so only one thread decides what to queue next; the lock covers the API's changes
(switch on or off, ceiling, Continue) against it.
"""

import json
import logging
import threading
from typing import Optional

import db
from engine_backends import shared as engine_shared
from lib.errors import (ConflictError, ForbiddenError, InvalidInputError, NotFoundError, ServiceError,
                        UnsupportedOperationError)
from services import auth_service, ownership_service, title_copy_service

# Pre-filled when the series is switched on. It is stored on the series either way, so there is no
# global setting: a paid run always starts from a figure its owner saw and accepted.
DEFAULT_CEILING_USD = 1.0
MAX_CEILING_USD = 1000.0

REVIEW, STOPPED, CEILING, QUEUE = "review", "stopped", "ceiling", "queue"

_lock = threading.Lock()
_log = logging.getLogger(__name__)


def _empty() -> dict:
    return {"on": False, "ceiling_usd": DEFAULT_CEILING_USD, "reviewed": False, "hold": "",
            "hold_kind": "", "current": None, "queued": [], "by": {}}


def _read(series_id: int) -> dict:
    return _parse(db.get_series_auto_pipeline(series_id))


def _parse(text: str | None) -> dict:
    state = _empty()
    try:
        raw = json.loads(text or "{}")
    except (TypeError, ValueError, RecursionError):   # a restored row can hold anything
        raw = {}
    if not isinstance(raw, dict):
        return state
    state["on"] = raw.get("on") is True
    ceiling = raw.get("ceiling_usd")
    if isinstance(ceiling, (int, float)) and not isinstance(ceiling, bool) and 0 < ceiling <= MAX_CEILING_USD:
        state["ceiling_usd"] = float(ceiling)
    state["reviewed"] = raw.get("reviewed") is True
    if isinstance(raw.get("hold"), str) and raw.get("hold_kind") in (REVIEW, STOPPED, CEILING, QUEUE):
        state["hold"], state["hold_kind"] = raw["hold"][:300], raw["hold_kind"]
    if type(raw.get("current")) is int:
        state["current"] = raw["current"]
    state["queued"] = [i for i in raw.get("queued", []) if type(i) is int] \
        if isinstance(raw.get("queued"), list) else []
    raw_by = raw.get("by")
    by: dict = raw_by if isinstance(raw_by, dict) else {}
    uid = by.get("user_id")
    state["by"] = {"user_id": uid if type(uid) is int else None,
                   "override": by.get("override") is True, "at_pc": by.get("at_pc") is True}
    return state


def _write(series_id: int, state: dict) -> None:
    if not db.set_series_auto_pipeline(series_id, json.dumps(state)):
        raise NotFoundError("Series not found.")


def _spent(state: dict) -> float:
    return db.get_spend_for_dramas(state["queued"])


def _view(principal, series_id: int, state: dict) -> dict:
    spent = _spent(state)
    return {"series_id": series_id, "on": state["on"], "ceiling_usd": state["ceiling_usd"],
            "spent_usd": round(spent, 4), "left_usd": round(max(state["ceiling_usd"] - spent, 0.0), 4),
            "reviewed": state["reviewed"], "hold": state["hold"], "hold_kind": state["hold_kind"],
            "current_drama_id": state["current"], "episodes_run": len(state["queued"]),
            "can_steer": _may_steer(principal, state)}


_NOT_STARTER = ("Only the person who turned on auto-run for this series, or an admin at the PC, can "
                "change its spending ceiling or press Continue.")


def _may_steer(principal, state: dict) -> bool:
    """Episodes run as whoever switched auto-run on (their rights, keys and paid engines), so raising
    the ceiling or pressing Continue spends on their behalf: only they may, or the PC's owner, the
    same people who may Retry those episodes on the Jobs page. An admin away from the PC changes only
    what a member could."""
    if ownership_service.may_override(principal):
        return True
    uid = ownership_service.user_id(principal)
    return uid is not None and uid == state["by"]["user_id"]


def _require_steer(principal, state: dict) -> None:
    if not _may_steer(principal, state):
        raise ForbiddenError(_NOT_STARTER)


def _check_ceiling(value) -> float:
    # Not bool: True would pass as 1.
    if type(value) not in (int, float) or not 0 < value <= MAX_CEILING_USD:
        raise InvalidInputError(f"The spending ceiling must be more than $0 and at most ${MAX_CEILING_USD:.0f}.")
    return round(float(value), 2)


def _audit(principal, series_id: int, what: str) -> None:
    auth_service.write_audit(ownership_service.user_id(principal), "series.auto_pipeline",
                             f"series {series_id}: {what}")


# --- the API's side ----------------------------------------------------------------

def get_state(principal, series_id: int) -> dict:
    ownership_service.require_visible(principal, "series", series_id)
    with _lock:
        return _view(principal, series_id, _read(series_id))


def switch_on(principal, series_id: int, ceiling_usd, at_pc: bool) -> dict:
    """Starts the auto-pipeline as the caller: their permissions and keys are used for each episode.
    Turning it on again after it was off starts a fresh spending count and a fresh first-episode
    review."""
    from services import queue_service
    ownership_service.require_editable(principal, "series", series_id)
    ceiling = _check_ceiling(ceiling_usd)
    with _lock:
        state = _read(series_id)
        if state["on"]:
            raise ConflictError("Auto-run is already on for this series.")
        state = {**_empty(), "on": True, "ceiling_usd": ceiling,
                 "by": {"user_id": ownership_service.user_id(principal),
                        "override": queue_service._overrides(principal), "at_pc": bool(at_pc)}}
        _write(series_id, state)
        _audit(principal, series_id, f"auto-run on, ceiling ${ceiling:.2f}")
        return _view(principal, series_id, state)


def switch_off(principal, series_id: int) -> dict:
    """Stops queueing new episodes and withdraws this series' items that have not started. A running
    one carries on (Cancel stops it on the Jobs page)."""
    from services import queue_service
    ownership_service.require_editable(principal, "series", series_id)
    with _lock:
        state = _read(series_id)
        state["on"] = False
        _write(series_id, state)
        _audit(principal, series_id, "auto-run off")
        view = _view(principal, series_id, state)
    queue_service.remove_waiting_auto_items(series_id)
    return view


def set_ceiling(principal, series_id: int, ceiling_usd) -> dict:
    """Lowering it below what was already spent is allowed; it just holds the series."""
    ownership_service.require_editable(principal, "series", series_id)
    ceiling = _check_ceiling(ceiling_usd)
    with _lock:
        state = _read(series_id)
        _require_steer(principal, state)
        state["ceiling_usd"] = ceiling
        if state["hold_kind"] == CEILING and ceiling > _spent(state):
            state["hold"], state["hold_kind"] = "", ""
        _write(series_id, state)
        _audit(principal, series_id, f"ceiling ${ceiling:.2f}")
        return _view(principal, series_id, state)


def resume(principal, series_id: int) -> dict:
    """The "Continue" button. After the first episode: it was reviewed, go on. After a stop: skip the
    episode that stopped, unless Retry has finished it since."""
    from services import queue_service
    ownership_service.require_editable(principal, "series", series_id)
    with _lock:
        state = _read(series_id)
        _require_steer(principal, state)
        if not state["on"] or not state["hold"]:
            raise ConflictError("This series is not waiting for you.")
        kind = state["hold_kind"]
        if kind == REVIEW:
            state["reviewed"] = True
        elif kind == STOPPED and state["current"] is not None:
            mine = [i for i in queue_service.auto_items(series_id) if i["drama_id"] == state["current"]]
            if not mine or any(i["status"] != queue_service.DONE for i in mine):
                state["current"] = None
        elif kind == CEILING and _spent(state) >= state["ceiling_usd"]:
            raise UnsupportedOperationError("The spending ceiling is used up. Raise it first.")
        state["hold"], state["hold_kind"] = "", ""
        _write(series_id, state)
        _audit(principal, series_id, f"continue after {kind}")
        return _view(principal, series_id, state)


# --- a restored library ------------------------------------------------------------

RESTORED = "The library was restored from a backup, so auto-run waits until you press Continue."


def hold_restored(conn) -> None:
    """On a library a restore is preparing: auto-run stays on but starts nothing. The backup says it
    was on when the backup was made, not that anyone wants paid work now. The caller commits."""
    for series_id, text in conn.execute(
            "SELECT id, auto_pipeline FROM series WHERE auto_pipeline IS NOT NULL").fetchall():
        state = _parse(text)
        if state["on"] and not state["hold"]:
            state["hold"], state["hold_kind"] = RESTORED, QUEUE
            conn.execute("UPDATE series SET auto_pipeline = ? WHERE id = ?", (json.dumps(state), series_id))


def match_accounts(conn, owners: dict) -> None:
    """On a library a restore is preparing for a PC that keeps its own accounts: whoever switched
    auto-run on becomes the account `owners` names ({id in the backup: id here}). It is switched off
    for someone with none here, as without an account it would run as the PC's owner. The caller commits."""
    for series_id, text in conn.execute(
            "SELECT id, auto_pipeline FROM series WHERE auto_pipeline IS NOT NULL").fetchall():
        state = _parse(text)
        uid = state["by"].get("user_id")
        if uid is not None:
            state["by"]["user_id"] = owners.get(uid)
            state["on"] = state["on"] and uid in owners
            conn.execute("UPDATE series SET auto_pipeline = ? WHERE id = ?", (json.dumps(state), series_id))


# --- the queue's side --------------------------------------------------------------

def require_on(series_id: int) -> None:
    if not _read(series_id)["on"]:
        raise UnsupportedOperationError("Auto-run was switched off for this series.")


def ceiling_left(series_id: int) -> float:
    """What the series may still spend, always above 0: the translate run takes it as its own cost cap,
    and a cap of 0 would mean "no cap" to the resolver."""
    state = _read(series_id)
    if not state["on"]:
        raise UnsupportedOperationError("Auto-run was switched off for this series.")
    left = state["ceiling_usd"] - _spent(state)
    if left <= 0.005:
        raise UnsupportedOperationError(
            f"This series' spending ceiling (${state['ceiling_usd']:.2f}) is used up.")
    return left


def _title(drama: dict) -> str:
    return drama.get("title_en") or drama.get("title_zh") or f"Title {drama['id']}"


def _series_name(series_id: int) -> Optional[str]:
    return next((s["name"] for s in db.list_series() if s["id"] == series_id), None)


def _announce(series_id: int, state: dict, kind: str, text: str, named) -> None:
    """One "Waiting for you" entry for a new hold, for whoever switched auto-run on. The bell gets
    the hold text (it is filtered per viewer). The push is read by the whole household, so it is
    built from fixed parts only, never from the hold text: a stopped item's reason is job error
    text that can quote a file name holding a private title, or an address. `named`: (drama id,
    name, the push's words after the name); the name is "An episode" there unless every household
    member could see that title. The bell entry follows that title's visibility too, even where
    it points at the series."""
    from services import notification_service as ns
    if named is not None:
        drama_id, name, push_tail = named
        push = (name if ns.household_sees("drama", drama_id) else "An episode") + push_tail
    else:
        push = text     # the ceiling hold: fixed text that names nothing
    if kind == CEILING:
        # The ceiling text names nothing, so on a phone it would not say which series.
        series = _series_name(series_id)
        if series:
            text = f"{text} - {series}"
            if ns.household_sees("series", series_id):
                push = f"{push} - {series}"
    target = ({"page": "review", "drama_id": named[0]} if kind == REVIEW and named is not None
              else {"page": "series", "series_id": series_id})
    ns.notify_waiting(text, push_text=push, owner_user_id=state["by"].get("user_id"), target=target,
                      names_drama_id=named[0] if named is not None else None)


def _hold(series_id: int, state: dict, kind: str, text: str, named=None) -> None:
    """_scan_series returns early while a hold stands, so each hold is announced once."""
    state["hold"], state["hold_kind"] = text[:300], kind
    _write(series_id, state)
    try:
        _announce(series_id, state, kind, state["hold"], named)
    except Exception as exc:
        # The hold is written; a lost message must not read as a failed scan.
        _log.warning("Series auto-run %s: hold not announced: %s", series_id, type(exc).__name__)


def _next_episode(series_id: int, state: dict) -> Optional[dict]:
    """The first title in reading order that has media, no lines and was not queued by this
    pipeline already. A title queued once is never queued again on its own, so a failed one is
    left for Retry rather than looping. A test copy is never an episode: paying to run it was
    not asked for."""
    for drama in db.list_dramas_by_series(series_id):
        if drama["id"] in state["queued"]:
            continue
        if db.has_custom_tag(drama, title_copy_service.COPY_TAG):
            continue
        if not (drama.get("audio_filename") or drama.get("source_video_filename")):
            continue
        if (drama.get("transcript_mode") or "") == "have_transcript":
            continue
        if db.has_lines(drama["id"]):
            continue
        return drama
    return None


def _scan_series(series_id: int) -> None:
    from services import queue_service as q
    state = _read(series_id)
    if not state["on"] or state["hold"]:
        return
    items = q.auto_items(series_id)
    if any(i["status"] in (q.WAITING, q.RUNNING) for i in items):
        return     # one episode at a time, so the ceiling is checked between episodes
    cur = state["current"]
    if cur is not None:
        drama = db.get_drama(cur)
        name = _title(drama) if drama else f"Title {cur}"
        mine = [i for i in items if i["drama_id"] == cur]
        bad = next((i for i in mine if i["status"] in q.RETRYABLE), None)
        if bad is not None:
            why = bad.get("reason") or bad["status"]
            return _hold(series_id, state, STOPPED,
                         f"{name} stopped at {bad['step']}: {why} Retry it on the Jobs page, "
                         "or press Continue to skip it.",
                         (cur, name, f" stopped at {bad['step']}. Retry it on the Jobs page, "
                                     "or press Continue to skip it."))
        if not mine:
            # Clearing finished items removes the evidence; trust only a title that has English.
            if not any((ln.get("en") or "").strip() for ln in db.load_lines(cur)):
                return _hold(series_id, state, STOPPED,
                             f"{name}'s queue items were removed before they finished.",
                             (cur, name, "'s queue items were removed before they finished."))
        state["current"] = None
        if not state["reviewed"]:
            return _hold(series_id, state, REVIEW,
                         f"{name} is done. Check its subtitles; press Continue to run the rest.",
                         (cur, name, " is done. Check its subtitles; press Continue to run the rest."))
        _write(series_id, state)
    spent = _spent(state)
    if spent >= state["ceiling_usd"] - 0.005:
        return _hold(series_id, state, CEILING,
                     f"Spending ceiling reached (${spent:.2f} of ${state['ceiling_usd']:.2f}).")
    nxt = _next_episode(series_id, state)
    if nxt is None:
        return
    try:
        q.add_auto_episode(series_id, nxt["id"], state["by"])
    except ServiceError as exc:
        return _hold(series_id, state, QUEUE, f"{_title(nxt)} could not be queued: {exc.message}",
                     (nxt["id"], _title(nxt), " could not be queued. Open the series page to see why."))
    state["queued"].append(nxt["id"])
    state["current"] = nxt["id"]
    _write(series_id, state)


def scan() -> None:
    """One pass over every series with auto-run on. Never raises: a broken series is logged and the
    others carry on."""
    for series_id, _raw in db.list_series_auto_pipelines():
        try:
            with _lock:
                _scan_series(series_id)
        except Exception as exc:
            _log.warning("Series auto-run %s failed: %s", series_id,
                         engine_shared.redact_secrets(str(exc)))
