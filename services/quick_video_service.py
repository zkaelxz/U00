"""
services/quick_video_service.py -- Quick video translate: a link and a saved translation
profile in, one title out, run through the Queue (download, transcribe, translate, export).

The run is a chain of ordinary queue items for one new title, so GPU slots, the exclusive
hold, ownership and the spending caps apply exactly as for a click. The profile is the
saved preset (profile_service) plus its quick_* options: the source language the title is
created in, the export it ends with and the language packs.

A "watch once" title is recorded in `RUNS_KEY`. The person can delete it from the Add page
(`drama_service.delete_drama`); the startup sweep moves one they left to Trash. Nothing else is
ever removed here: the title must be the one that list recorded.
"""
import datetime
import logging
import threading
import time
import uuid
from typing import Optional

import db
from engine_backends import engine_registry, shared
from lib.errors import ForbiddenError, InvalidInputError, NotFoundError, ServiceError
from services import (drama_service, language_pack_service, paid_job_service, profile_service, title_trash_service,
                      url_media_service)
from services.translate_run_options import BULK_IN_FLIGHT_STATUSES

_log = logging.getLogger(__name__)

PROFILE_KEY = "quick_video.profile_id"
RUNS_KEY = "quick_video.runs"
MAX_RUNS = 30
# A watch-once title nobody removed (the person closed the page, the PC was off) goes to Trash after this.
TEMPORARY_MAX_AGE_SECONDS = 48 * 3600
_lock = threading.Lock()

_NO_PROFILE = "Choose a profile for One-click translate in Settings."
_NO_LANGUAGE = "This profile has no source language. Set one in the profile's One-click translate section."
_NOT_TEMPORARY = "This title was not made as a watch-once title, so it is not removed here."
_PAID = "This profile translates with a paid engine, which your account can't use."
# The queue refuses paid translation without a monthly cap; said here so the run doesn't stop after
# the download and transcription.
_NO_CAP = ("Set a monthly spending cap in Settings > Spending first: this profile translates with a "
           "paid engine, which the queue runs only under a cap.")
_NO_PRICE = ("This profile's engine runs on a server that sets its own prices, so no spending cap can stop "
             "it while nobody is watching. Choose a profile with another engine.")
_RUN_STEPS = ("download", "transcribe", "translate", "export")
# The From a URL picker's default (owner, 2026-11-22): a taller picture costs disk and download
# time and is not needed to watch with subtitles.
VIDEO_HEIGHT = 1080
# Made when no profile was ever chosen, so a pasted link works on first use. It sets only the source
# language (the Add box's file side starts on Chinese too); everything else is left unset, so a run
# uses the app's default recognizer, engine, model and export, as describe_profile shows.
DEFAULT_PROFILE_NAME = "Default"
_DEFAULT_OPTIONS = {"quick_source_language": "zh"}
_NEVER_CHOSEN = object()
LANGUAGES = ("zh", "ja", "ko")
# What the Add box's type choice makes of the new title. No test separates a stream from a drama, so
# the two share every setting and differ only in the label. "quiet" is for whispered or ASMR audio:
# Difficult audio heard it best by ear (owner, 2026-11-28; not a scored test) and the app cannot
# tell such audio apart on its own, so only the person's choice turns it on.
KIND_MEDIA_TYPES = {"drama": "video_drama", "video": "streamer_vod", "quiet": "asmr"}


def _presets() -> list:
    return db.list_presets()


def _preset(profile_id) -> Optional[dict]:
    return next((p for p in _presets() if p["id"] == profile_id), None)


def _run_engine(preset: dict) -> str:
    from services import engine_routing_service
    engine = preset.get("translation_engine")
    if engine not in engine_registry.ENGINES:
        engine = engine_routing_service.resolve_capability("translation.cheap")
    return engine


def cap_needed(preset: dict) -> bool:
    """Whether a run with this profile would stop at Translate for want of a monthly cap."""
    from services import settings_service
    engine = _run_engine(preset)
    return (not engine_registry.is_free_engine(engine) and not engine_registry.price_unknown(engine)
            and settings_service.get_monthly_cap_usd() <= 0)


def describe_profile(preset: dict) -> list:
    """The settings a run with this profile uses, as {label, value, engine} rows. Values the profile leaves
    unset show what the run falls back to, resolved by the same functions the run calls."""
    from services import queue_translate_settings
    from translate import translation_guide
    options = profile_service.stored_options(preset)
    engine = _run_engine(preset)
    model = preset.get("engine_model")
    # A run that was handed no model picks up an Ollama cloud tag (paid work its own gate cannot see) only when hosted defaults are allowed.
    if not model or engine_registry.hosted_default_blocked(engine, model) or preset.get("translation_engine") != engine:
        model = engine_registry.effective_default_model(engine)
    defaults = engine_registry.default_translate_options(engine, model)
    style_key = preset.get("style_preset")
    style = translation_guide.STYLE_PRESETS[style_key if style_key in translation_guide.STYLE_PRESETS else "audio_drama"]
    language = options.get("quick_source_language") or ""
    packs = options.get("quick_language_packs") or []
    spend = [name for key, name in (("reflect", "Reflect"), ("bulk", "Bulk")) if options.get(key)]
    recognizer = options.get("asr_backend_choice") or (f"Whisper {options['whisper_size']}" if options.get("whisper_size") else None)
    export = _export_settings(options)
    rows = [
        ("Source language", {"zh": "Chinese", "ja": "Japanese", "ko": "Korean"}.get(language, "Not set"), None),
        ("Speech recognizer", recognizer or "The app's default for this language", None),
        ("Engine and model", model or "", engine),
        ("Tone and character voice", style["label"], None),
        ("Batch size", options.get("batch_size") or defaults["batch_size"], None),
        ("Context lines (before, after)", f"{options.get('context_window', defaults['context_window'])}, "
                                          f"{options.get('context_window_ahead', defaults['context_window_ahead'])}", None),
        ("Glossary", "None: a new title starts without one", None),
        ("Language packs", ", ".join(packs) if packs else "Off", None),
        ("Paid modes", ", ".join(spend) if spend else "None", None),
        ("Cost", queue_translate_settings.cost_word(engine), None),
        ("Export", f"{export['format'].upper()}, {export['language']}", None),
    ]
    return [{"label": label, "value": str(value), "engine": eng} for label, value, eng in rows]


def _own_key(user_id) -> str:
    return f"{PROFILE_KEY}.{user_id}"


def chosen_profile_id(user_id=0):
    """The profile this account chose; an account that never chose, or whose choice was
    deleted, uses the PC's. user_id 0 is the PC itself."""
    with _lock:
        if user_id:
            own = db.get_app_setting(_own_key(user_id), _NEVER_CHOSEN)
            if own is None or (own is not _NEVER_CHOSEN and _preset(own) is not None):
                return own
        return _pc_profile_id()


def _pc_profile_id():
    """The PC's chosen profile's id, with _lock held. Never chosen, it becomes the Default
    profile (made when missing); the chosen one deleted, it becomes Default only if that
    profile still exists. Cleared on purpose in Settings (null), it stays None."""
    chosen = db.get_app_setting(PROFILE_KEY, _NEVER_CHOSEN)
    if chosen is None or (chosen is not _NEVER_CHOSEN and _preset(chosen) is not None):
        return chosen
    default = next((p for p in _presets() if p["name"] == DEFAULT_PROFILE_NAME), None)
    if default is None and chosen is not _NEVER_CHOSEN:
        # The chosen profile was deleted: making Default again would bring back a profile
        # the person may just have deleted, so the choice is left empty instead.
        return None
    if default is None:
        pid = db.save_preset(DEFAULT_PROFILE_NAME, options_json=profile_service.dump_options(_DEFAULT_OPTIONS))
    elif profile_service.stored_options(default).get("quick_source_language"):
        pid = default["id"]
    else:
        # Someone's own profile under that name: never overwritten, and without a language it can't run a link.
        return None
    db.set_app_setting(PROFILE_KEY, pid)
    return pid


def get_settings(user_id=0) -> dict:
    """The chosen profile (see chosen_profile_id) and the profiles to pick from."""
    chosen = chosen_profile_id(user_id)
    preset = _preset(chosen) if chosen is not None else None
    return {"profile_id": chosen if preset else None,
            "summary": describe_profile(preset) if preset else [],
            "cap_needed": cap_needed(preset) if preset else False,
            "profiles": [{"id": p["id"], "name": p["name"],
                          "ready": bool(profile_service.stored_options(p).get("quick_source_language"))}
                         for p in _presets()]}


def set_profile(profile_id, user_id=0) -> dict:
    if profile_id is not None and _preset(profile_id) is None:
        raise NotFoundError("No profile with that id.")
    db.set_app_setting(_own_key(user_id) if user_id else PROFILE_KEY, profile_id)
    return get_settings(user_id)


def _read_runs() -> list:
    raw = db.get_app_setting(RUNS_KEY, [])
    return [r for r in raw if isinstance(r, dict) and isinstance(r.get("drama_id"), int)] \
        if isinstance(raw, list) else []


def _write_runs(runs: list) -> None:
    # The newest MAX_RUNS runs stay; a watch-once title is kept until it is removed or swept.
    keep = [r for r in runs if r.get("watch_once")] + [r for r in runs if not r.get("watch_once")][-MAX_RUNS:]
    db.set_app_setting(RUNS_KEY, sorted(keep, key=lambda r: r.get("created_at") or 0))


def _remember(run: dict) -> None:
    with _lock:
        _write_runs(_read_runs() + [run])


def _forget(drama_id: int) -> None:
    with _lock:
        _write_runs([r for r in _read_runs() if r["drama_id"] != drama_id])


def _is_recorded(run: dict, drama: dict) -> bool:
    """Whether `drama` is the title the run made. Ids repeat after a whole-library restore."""
    if run.get("title_created"):
        return drama.get("created_at") == run["title_created"]
    # A run saved without the title's creation time: it was recorded moments after the title was made.
    try:
        made = datetime.datetime.fromisoformat(drama["created_at"]).replace(tzinfo=datetime.timezone.utc)
        return -60 <= float(run["created_at"]) - made.timestamp() <= 600
    except (KeyError, TypeError, ValueError):
        return False


def start_download(drama: dict, url, at_pc: bool, principal=None, lend_login: bool = False,
                   keep_video_on_site: bool = False) -> str:
    """Starts the chain's download item as the video download of the title (the video is kept for watching).
    A run added at the PC uses the PC owner's saved yt-dlp login; one added away from it tries that login only for a public YouTube video, after a bot check. The adder's principal
    puts a member's own size limits on the download, as on the link box. keep_video_on_site downloads
    only the sound of a YouTube video, whose picture the Watch page then plays from YouTube."""
    if not isinstance(url, str) or not url:
        raise InvalidInputError("This item has no link.")
    return url_media_service.start_url_download(drama["id"], url, False, max_height=VIDEO_HEIGHT,
                                                use_saved_cookies=at_pc is True, principal=principal,
                                                login_after_bot_check=lend_login and url_media_service.is_signed_in_account(principal),
                                                **({"keep_video_on_site": True} if keep_video_on_site is True else {}))["job_id"]


def _export_settings(options: dict) -> dict:
    return {"format": options.get("quick_export_format", "srt"),
            "language": options.get("quick_export_language", "en")}


def _check_choice(language, kind) -> None:
    if language is not None and language not in LANGUAGES:
        raise InvalidInputError("language is zh, ja or ko.")
    if kind is not None and kind not in KIND_MEDIA_TYPES:
        raise InvalidInputError("kind is video, drama or quiet.")


def start(principal, url, profile_id, watch_once, *, holds_paid: bool, at_pc: bool,
          language=None, kind=None, lend_login: bool = True, keep_video_on_site: bool = False) -> dict:
    """Creates the title and queues Download, Transcribe, Translate and Export for it, then starts the
    queue. A refused request creates nothing. `language` and `kind` are the Add box's choices: they
    replace the profile's source language and set the title's type; every other setting still comes from
    the profile. keep_video_on_site (a YouTube video link) queues a sound-only download.
    Returns {"drama_id", "watch_once"}."""
    from services import ownership_service, queue_service
    if not isinstance(watch_once, bool) or not isinstance(keep_video_on_site, bool):
        raise InvalidInputError("watch_once and keep_video_on_site must be true or false.")
    url = url_media_service.check_link(url)
    if keep_video_on_site and not url_media_service.is_youtube_video_link(url):
        raise InvalidInputError("Keeping the video on YouTube needs a link to one YouTube video.")
    if profile_id is None:
        profile_id = get_settings(ownership_service.user_id(principal) or 0)["profile_id"]
    preset = _preset(profile_id) if profile_id is not None else None
    if preset is None:
        raise InvalidInputError(_NO_PROFILE)
    _check_choice(language, kind)
    options = profile_service.stored_options(preset)
    language = language or options.get("quick_source_language")
    if not language:
        raise InvalidInputError(_NO_LANGUAGE)
    engine = preset.get("translation_engine")
    if engine and not engine_registry.open_to_all_accounts(engine) and not holds_paid:
        raise ForbiddenError(_PAID)
    if cap_needed(preset):
        raise InvalidInputError(_NO_CAP)
    paid_job_service.refuse_unknown_price(_run_engine(preset), InvalidInputError(_NO_PRICE))
    drama_service.check_title_room(principal)

    created = drama_service.create_drama(source_language=language, media_type=KIND_MEDIA_TYPES[kind or "drama"],
                                         preset_id=preset["id"], principal=principal)
    drama_id = created["id"]
    chain = uuid.uuid4().hex
    try:
        # The new title has no transcript to paste, so it transcribes the downloaded audio.
        drama = db.get_drama(drama_id)
        if drama is None:
            raise NotFoundError("Title not found.")
        if not drama.get("transcript_mode"):
            db.update_drama(drama_id, transcript_mode="whisper")
        if kind == "quiet":
            db.update_drama(drama_id, difficult_audio=1)
        packs = options.get("quick_language_packs") or []
        if packs:
            language_pack_service.set_title_packs(drama_id, {"packs": {p: None for p in packs}}, principal)
        steps = [("download", {"url": url, "lend_login": lend_login is True,
                                **({"keep_video_on_site": True} if keep_video_on_site else {})}), ("transcribe", {}), ("translate", {}),
                 ("export", _export_settings(options))]
        for step, settings in steps[1:]:   # the download item is checked by check_link and at its start
            queue_service._check_addable(principal, drama_id, step, holds_paid, at_pc,
                                         settings or None, queue_service._holds(principal, "lines.edit"))
        # Only the queue's owner may start the whole queue; anyone else's run starts on its own,
        # like a one-button run on a page, so it never starts other people's waiting items.
        owner = queue_service._overrides(principal)
        queue_service._append_items(principal, drama_id, steps, at_pc, chain=chain, now=not owner)
    except BaseException:
        drama_service.hard_delete_drama(drama_id)
        raise
    _remember({"drama_id": drama_id, "chain": chain, "watch_once": watch_once, "created_at": time.time(),
               "title_created": drama["created_at"]})
    if owner:
        queue_service.start(principal)
    return {"drama_id": drama_id, "watch_once": watch_once}


def runs(principal) -> list:
    """The recent runs the caller can see, newest first, with how far each got. The link is never
    included."""
    from services import queue_service
    items = queue_service.get_queue(principal)["items"]
    out = []
    for run in reversed(_read_runs()):
        drama = db.get_drama(run["drama_id"])
        mine = [i for i in items if i["drama_id"] == run["drama_id"] and i["step"] in _RUN_STEPS]
        if drama is None or not mine or not _is_recorded(run, drama):
            continue
        mine.sort(key=lambda i: _RUN_STEPS.index(i["step"]))
        bad = next((i for i in mine if i["status"] in ("failed", "skipped", "interrupted", "cancelled")), None)
        active = next((i for i in mine if i["status"] in ("running", "waiting")), None)
        if bad is not None:
            state, step, reason = "stopped", bad["step"], bad["reason"]
        elif active is not None:
            state, step, reason = "running", active["step"], None
        else:
            state, step, reason = "done", mine[-1]["step"], None
        out.append({"drama_id": run["drama_id"], "title": mine[0]["title"], "watch_once": bool(run.get("watch_once")),
                    "state": state, "step": step, "reason": reason})
    return out


def delete_temporary(principal, drama_id: int, confirm=False) -> dict:
    """Removes a watch-once title: only one recorded as such, and only the caller's own."""
    from services import ownership_service
    if confirm is not True:
        raise InvalidInputError("Confirm removing the title first.")
    drama = db.get_drama(drama_id)
    if drama is None or not any(r["drama_id"] == drama_id and r.get("watch_once") and _is_recorded(r, drama)
                                for r in _read_runs()):
        raise InvalidInputError(_NOT_TEMPORARY)
    ownership_service.require_editable(principal, "drama", drama_id)
    result = drama_service.delete_drama(drama_id, confirm=True, confirm_text="DELETE")
    _forget(drama_id)
    return result


def _remove_old(drama_id: int) -> None:
    """To Trash when the folder can go there, else deleted. Only a refusal that repeats on every try
    (another drive, a path too long for Trash, a link or protected file inside, too large to check,
    no folder left) falls back to the delete, as it would otherwise keep the title forever; anything
    that may pass (a busy title, a file briefly in use, a failed database delete) raises, so the next
    sweep tries again."""
    try:
        title_trash_service.move_to_trash(drama_id)
    except (InvalidInputError, NotFoundError):
        pass
    except ServiceError as exc:
        if (exc.details or {}).get("reason") not in ("too_large", "cannot_trash"):
            raise
    else:
        return
    _log.info("Watch-once title %d can't go to Trash, so it is deleted", drama_id)
    drama_service.delete_drama(drama_id, confirm=True, confirm_text="DELETE")


SWEEP_EVERY_SECONDS = 3600.0
_last_sweep = 0.0


def periodic_tick(now: float | None = None) -> None:
    """From the API's background poller: the PC is never restarted, so the startup sweep alone would
    leave a watch-once title far past its 48 hours. At most hourly."""
    global _last_sweep
    now = time.time() if now is None else now
    if now - _last_sweep < SWEEP_EVERY_SECONDS:
        return
    _last_sweep = now
    sweep_temporary(now)


def sweep_temporary(now: float | None = None) -> int:
    """Moves watch-once titles older than TEMPORARY_MAX_AGE_SECONDS to Trash, or deletes those that
    can't go there; returns how many. A title whose Bulk batch is still pending waits: removing it
    would drop the batch and its share of the monthly cap. A run whose title is gone, or whose id is
    now another title's, is just forgotten. Never raises."""
    now = time.time() if now is None else now
    removed = 0
    for run in _read_runs():
        try:
            drama = db.get_drama(run["drama_id"])
            if drama is None or not _is_recorded(run, drama):
                _forget(run["drama_id"])
            elif (run.get("watch_once") and now - float(run.get("created_at") or now) > TEMPORARY_MAX_AGE_SECONDS
                  and not db.list_bulk_jobs(run["drama_id"], statuses=BULK_IN_FLIGHT_STATUSES)):
                _remove_old(run["drama_id"])
                _forget(run["drama_id"])
                removed += 1
        except Exception as exc:
            _log.warning("A leftover watch-once title was not removed: %s",
                         shared.redact_secrets(str(exc)))
    return removed
