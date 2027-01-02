"""
services/drama_service.py -- Create a drama and edit its metadata, for the
drama routes.

Create/update return the same drama detail dict
`library_service.get_library_drama` does, so a client sees one shape.

Whitelist rationale: `db.create_drama(**fields)` and `db.update_drama(id,
**fields)` interpolate their kwarg KEYS into SQL. The db layer rejects a key
that is not a real `dramas` column, but this module is the policy layer: it
never passes a client-supplied key through -- only the explicit sets below
reach the db layer, and anything else raises
InvalidInputError naming the field (never echoing its value). Not
accepted on update: `status`, `content_mode`, `source_language` (owned by
source_service), any *_filename, `translation_engine`, and
`personal_notes` (per-profile; the API has no profile header yet).

Preset handling: an older preset (no options_json) persists only its
`translation_engine`, plus the form's starting style, model and toggles in
dramas.translate_start_json. A profile (options_json set) also writes the
prompt toggles, translate-by-sentence and the transcribe options, minus what
doesn't suit the title's language (services/profile_service.py). Either way
the same values come back as `preset_defaults` (locale only from a preset that
stored one), and the owner's later choice is saved on the drama (a run's
toggles, or update_drama_metadata) and every run reads it from there.

No FastAPI import: plain dicts in, plain dicts out.
"""

import contextlib
import datetime
import json
from lib import clock
import logging
import os
import re
import shutil
import time
import unicodedata
import uuid
from urllib.parse import parse_qsl, urlsplit
from typing import Any

import background_jobs
from lib import ids as lib_ids
import db
import storage
from jobs import job_store
from core import SOURCE_LANGUAGES
from services import (artifact_service, language_pack_service, library_service, ownership_service, settings_service,
                      source_link_service, vdb_names_service)
from lib import file_manager
from lib.errors import (ConflictError, ForbiddenError, InvalidInputError, NotFoundError,
                                     ServiceError, UnsupportedOperationError)

log = logging.getLogger(__name__)

MEDIA_TYPE_OPTIONS = ("audio_drama", "video_drama", "anime", "novel", "manhwa", "manga",
                      "manhua", "asmr", "streamer_vod", "music", "other")
PUBLICATION_STATUSES = ("unknown", "ongoing", "completed", "hiatus")
# The routes that make a title; the series page shows one icon per value.
ADDED_VIA = ("grab", "browse", "extension", "manual_url")

_TEXT_FIELDS = ("title_en", "title_zh", "author", "studio", "director", "voice_actors",
                "summary", "genre", "custom_tags", "source_url", "episode_summary",
                "episode_brief", "project_instructions")
_INT_FIELDS = ("chapter_count", "episode_number")
# Stored 0/1: the Translate stage's two toggles (translate_run_service.save_style_toggles)
# and the Media stage's "Keep original files" pin (keep_original_service).
_BOOL_FIELDS = ("default_female_pronouns", "include_genre_notes", "keep_original",
                "translate_by_sentence")

# Hardening H1: sqlite ints are 64-bit and a Python int above that raises
# OverflowError (a 500), so every id/count the client sends is capped well
# below it; text fields get length caps so a client can't store megabytes.
MAX_NAME_LEN = 300
MAX_LONG_TEXT_LEN = 5000
MAX_URL_LEN = 2000
# The warning names a few titles; a library full of same-named rows needs no longer list.
MAX_SAME_TITLES = 5
_TEXT_CAPS = {"summary": MAX_LONG_TEXT_LEN, "episode_summary": MAX_LONG_TEXT_LEN,
              "episode_brief": MAX_LONG_TEXT_LEN,
              "project_instructions": MAX_LONG_TEXT_LEN, "source_url": MAX_URL_LEN,
              "custom_tags": MAX_URL_LEN}
_STRIPPED = ("title_en", "title_zh")
_RELEASE_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_UPDATABLE = frozenset(_TEXT_FIELDS + _INT_FIELDS + _BOOL_FIELDS
                       + ("media_type", "publication_status", "series_id",
                          "new_series_name", "release_date"))
_EXPECTABLE = _UPDATABLE - {"new_series_name"}


def _check_text(name, value):
    """Type, length cap and (source_url) scheme check; returns the value,
    stripped for titles. Messages name only the field, never the value."""
    if not isinstance(value, str):
        raise InvalidInputError(f"{name} must be text.")
    cap = _TEXT_CAPS.get(name, MAX_NAME_LEN)
    if len(value) > cap:
        raise InvalidInputError(f"{name} is too long (max {cap} characters).")
    if name == "source_url" and value and not value.startswith(("http://", "https://")):
        raise InvalidInputError("source_url must be empty or start with http:// or https://.")
    if name in _STRIPPED and "\x00" in value:
        raise InvalidInputError(f"{name} must not contain a NUL character.")
    return value.strip() if name in _STRIPPED else value


def check_release_date(value):
    """"" clears (unknown); otherwise a real calendar date as YYYY-MM-DD.
    The regex is needed because fromisoformat also accepts other spellings
    (e.g. 20260101) that would sort wrongly as text."""
    if not isinstance(value, str):
        raise InvalidInputError("release_date must be text.")
    if value and not (_RELEASE_DATE_RE.fullmatch(value) and _is_real_date(value)):
        raise InvalidInputError("release_date must be empty or a date as YYYY-MM-DD.")
    return value


def _is_real_date(value):
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _check_media_type(value):
    if value not in MEDIA_TYPE_OPTIONS:
        raise InvalidInputError("Unknown media_type.",
                                details={"allowed": list(MEDIA_TYPE_OPTIONS)})


def _find_preset(preset_id):
    return next((p for p in db.list_presets() if p["id"] == preset_id), None)


SENTENCE_SPLIT_DEFAULT_LANGUAGES = ("zh", "ja")


# What a member account may own; an admin and the PC owner are not capped. Held
# here so every way of making a title (form, copy, import, One-click translate)
# counts against the same number.
MEMBER_TITLE_LIMIT = 200
TOO_MANY_TITLES = (f"You have {MEMBER_TITLE_LIMIT} titles, the most a member account can have. "
                   "Delete one you no longer need, then try again.")


def check_title_room(principal) -> None:
    """409 when a member already owns `MEMBER_TITLE_LIMIT` titles."""
    uid = principal.get("user_id") if principal else None
    if uid is not None and not principal.get("is_admin") \
            and db.count_dramas_owned_by(uid) >= MEMBER_TITLE_LIMIT:
        raise ConflictError(TOO_MANY_TITLES)


def _check_added_via(added_via) -> None:
    if added_via is not None and added_via not in ADDED_VIA:
        raise InvalidInputError("added_via must be one of " + ", ".join(ADDED_VIA) + ".")


def create_drama(*, source_language, title_en="", title_zh="", author="", studio="",
                 director="", voice_actors="", summary="", media_type="audio_drama", release_date="",
                 series_id=None, new_series_name=None, preset_id=None,
                 custom_tags="", added_via=None, principal=None) -> dict:
    """Creates a drama (and optionally assigns a series and applies a
    preset) in one call. `source_language` is required (zh/ja/ko).
    `series_id` (must exist) and `new_series_name` are mutually exclusive;
    a whitespace-only `new_series_name` is rejected. Returns the drama
    detail plus `preset_defaults` (dict or None). All validation happens
    before anything is written, so a rejected call creates nothing.
    `principal` (None = auth off) goes through ownership_service: a series
    the caller can't see is a 404, as is a name taken by one (409). The
    new drama is stamped with `new_item_defaults(principal)`: its
    creator (None = the PC owner) and private unless they share by default."""
    if source_language not in SOURCE_LANGUAGES:
        raise InvalidInputError("source_language is required and must be one of zh, ja, ko.",
                                details={"allowed": list(SOURCE_LANGUAGES)})
    texts = {"title_en": title_en, "title_zh": title_zh, "author": author, "studio": studio,
             "director": director, "voice_actors": voice_actors, "summary": summary, "custom_tags": custom_tags}
    for name, value in texts.items():
        texts[name] = _check_text(name, value)
    _check_media_type(media_type)
    _check_added_via(added_via)
    release_date = check_release_date(release_date)

    if series_id is not None and new_series_name is not None:
        raise InvalidInputError("Pass series_id or new_series_name, not both.")
    check_title_room(principal)
    owned = ownership_service.new_item_defaults(principal)
    if series_id is not None:
        lib_ids.check_id_field("series_id", series_id)
        ownership_service.check_series_assignment(principal, series_id, owned["owner_user_id"])
    if new_series_name is not None:
        new_series_name = _check_text("new_series_name", new_series_name).strip()
        if not new_series_name:
            raise InvalidInputError("new_series_name must not be blank.")
        taken = db.get_series_id_by_name(new_series_name)
        if taken is not None and not ownership_service.can_edit(principal, "series", taken):
            raise ConflictError("That series name is taken")

    preset = None
    if preset_id is not None:
        lib_ids.check_id_field("preset_id", preset_id)
        preset = _find_preset(preset_id)
        if preset is None:
            raise NotFoundError("No preset with that id.")

    fields: dict[str, Any] = dict(texts, media_type=media_type, source_language=source_language, added_via=added_via,
                                  created_by_user_id=owned["owner_user_id"], **owned)
    if media_type == "novel":
        # A novel is translated from text, so it starts in narration mode instead of
        # needing a set-up click on Media before the text can become lines.
        fields["content_mode"] = "novel_narration"
    if release_date:
        fields["release_date"] = release_date
    if series_id is not None:
        fields["series_id"] = series_id
    if source_language in SENTENCE_SPLIT_DEFAULT_LANGUAGES:
        # Chinese and Japanese speech runs long between pauses; without it a
        # Whisper or Whisper + Qwen title comes back as minute-long lines.
        # Existing titles keep their stored value.
        fields["split_by_sentences"] = 1
    # Speaker detection starts on: Nemotron runs without a Hugging Face token, so a new title
    # gets speakers without a setup step. Titles made before keep their own saved choice.
    fields["transcribe_start_json"] = json.dumps({"run_diarize": True})
    # Settings > Defaults for new dramas (the column's own default is
    # claude, so an unstamped drama would never see the setting); a profile's
    # settings replace it, except what doesn't suit the title's language.
    fields.update(translation_engine=settings_service.get("default_engine"), translation_engine_chosen=0)
    profile_plan = None
    if preset:
        from services import profile_service   # a top-level import would make a cycle (see library_service.list_presets)
        profile_plan = profile_service.plan(preset, {"source_language": source_language})
        fields.update(profile_plan["columns"], translation_engine_chosen=int("translation_engine" in profile_plan["columns"]))
    try:
        new_id = db.create_drama(**fields)
    except db.DramaFolderConflict as exc:
        raise ConflictError(str(exc)) from None
    # Hardening H1: a NEW series is created only after the drama row exists
    # so a failed create can't leave a stray
    # series behind (db has no delete_series to clean one up).
    # The series step can still be refused (a name taken or made private
    # between the pre-check and here); undo the new drama so a rejected call
    # creates nothing and a retry can't leave a duplicate.
    if new_series_name is not None:
        try:
            series_id = ownership_service.get_or_create_series_for(principal, new_series_name)
            ownership_service.assign_drama_series(principal, new_id, series_id, confirm_share=True)
        except Exception:
            db.delete_drama(new_id)
            raise
    if series_id is not None:
        # What the profile chose wins over the series' defaults.
        _inherit_series_defaults("inherit_new", new_id, series_id, skip=tuple(
            k for k in profile_plan["columns"] if k != "translate_start_json") if profile_plan else ())

    detail = library_service.get_library_drama(new_id)
    detail["preset_defaults"] = _preset_defaults(preset)
    detail["profile_skipped"] = profile_plan["skipped"] if profile_plan else []
    return detail


def _preset_defaults(preset) -> dict | None:
    """The preset values the New title form shows after creating (None without a preset)."""
    if preset is None:
        return None
    return {
        "style_preset": preset.get("style_preset"),
        "locale": preset.get("locale"),
        "default_female_pronouns": bool(preset.get("default_female_pronouns")),
        "include_genre_notes": bool(preset.get("include_genre_notes", True)),
        # The preset's model applies only to the preset's own engine, which
        # is the engine saved on the drama.
        "engine_model": (preset.get("engine_model") or None)
        if preset.get("translation_engine") else None,
    }


def _as_shown(name, value):
    """A stored value the way the title's page shows it, so one sent back
    unchanged always matches however it was stored: every kind of empty is
    the same, tags are a list and a link is its cleaned form."""
    if name in _INT_FIELDS or name in _BOOL_FIELDS or name == "series_id":
        return value or 0
    if name == "custom_tags" and isinstance(value, list):
        return value
    text = str(value or "").strip()
    if name == "custom_tags":
        return library_service.split_custom_tags({"custom_tags": text})
    if name == "source_url":
        return source_link_service.split_source_url(text)[0].strip()   # a space before the ? is left at the end
    return text or ("audio_drama" if name == "media_type" else "")


def _changed_since(drama: dict, expected: dict, wanted: dict) -> list:
    """The fields of `expected` that hold something else by now. One that
    already holds what is being saved isn't among them: that is the same save
    sent again after its answer was lost."""
    def differs(name, value):
        return _as_shown(name, drama.get(name)) != _as_shown(name, value)

    def holds(name, value):
        if name == "source_url":   # its ?query is never shown, but may be all that differs
            return source_link_service.split_source_url(value) == (
                drama["source_url"] or "", drama["source_url_full"] or "")
        return not differs(name, value)
    return sorted(k for k, seen in expected.items()
                  if differs(k, seen) and not (k in wanted and holds(k, wanted[k])))


def _refuse_stale(fields: list) -> None:
    if fields:
        raise ConflictError("This title's details changed since you opened them.",
                            details={"fields": fields})


def update_drama_metadata(drama_id, *, principal=None, expected=None, confirm_share=False,
                          **partial) -> dict:
    """Field-scoped partial update of the whitelisted metadata columns.
    Only fields passed (value not None) are validated and written; text
    fields may be cleared with "", and `chapter_count`/`episode_number`
    take a non-negative int where 0 clears it to NULL ("0 = not set";
    None can't mean both "not passed" and "clear"). Raises
    NotFoundError for an unknown drama or series, InvalidInputError for a
    non-whitelisted field or bad value, ConflictError for a move into a
    private series the drama's owner doesn't own (ownership_service; a
    series `principal` can't see is a 404). Returns the drama detail.

    Parity P11/X09: `series_id=0` takes the drama out of its series (0 =
    clear, as for the counts; a drama leaving a private series stays
    private). `new_series_name` ("+ New series") moves it into the series
    of that name, creating it for the principal if none exists; it can't be
    combined with `series_id`.

    `expected` maps a field to the value the caller was shown (`series_id` 0
    for none). When one of them holds something else by now the whole save is
    a ConflictError naming those fields, so a form opened before a change
    made elsewhere never saves over it. `confirm_share`: see
    ownership_service.require_share_confirmed."""
    if isinstance(drama_id, int) and not isinstance(drama_id, bool) and drama_id > lib_ids.MAX_ID:
        raise InvalidInputError("drama_id is out of range.")
    library_service.get_library_drama(drama_id)  # id check + existence
    drama = ownership_service.require_drama(drama_id)   # with the full link, which that one leaves out
    for key in partial:
        if key not in _UPDATABLE:
            raise InvalidInputError("That field cannot be updated here.")
    expected = {} if expected is None else expected
    if not isinstance(expected, dict) or set(expected) - _EXPECTABLE:
        raise InvalidInputError("expected may only name fields that can be updated here.")
    if partial.get("keep_original") is not None:
        # The pin decides what a backup carries, so only the title's maker or an admin may flip it.
        ownership_service.require_own_drama(principal, drama_id)
    new_series_name = partial.pop("new_series_name", None)
    if new_series_name is not None:
        if partial.get("series_id") is not None:
            raise InvalidInputError("Pass series_id or new_series_name, not both.")
        new_series_name = _check_text("new_series_name", new_series_name).strip()
        if not new_series_name:
            raise InvalidInputError("new_series_name must not be blank.")
        ownership_service.check_new_series_assignment(principal, new_series_name,
                                                      _drama_owner_id(drama_id))

    fields: dict[str, Any] = {key: _checked_metadata_value(key, value, drama_id, principal)
                              for key, value in partial.items() if value is not None}

    if "title_en" in fields or "title_zh" in fields:
        current = ownership_service.require_drama(drama_id)
        if not (fields.get("title_en", current.get("title_en") or "").strip()
                or fields.get("title_zh", current.get("title_zh") or "").strip()):
            raise InvalidInputError("A title needs an English or original name.")

    wanted = dict(fields)
    named = db.get_series_id_by_name(new_series_name) if new_series_name is not None else None
    if named is not None:
        wanted["series_id"] = named
    _refuse_stale(_changed_since(drama, expected, wanted))
    if "source_url" in fields:
        fields["source_url"], fields["source_url_full"] = \
            source_link_service.split_source_url(fields["source_url"])
        # The field shows the cleaned link, so saving it back unchanged must not drop the full one it was cut from.
        if not fields["source_url_full"] and fields["source_url"] == (drama.get("source_url") or ""):
            fields["source_url_full"] = drama.get("source_url_full") or ""
    # Compared again in the write itself, against the values just read.
    was = {k: drama.get(k) for k in expected}
    moved = None
    if "series_id" in fields or new_series_name is not None:
        written, moved = _move_series(principal, drama_id, fields, was, new_series_name, confirm_share)
    else:
        written = not fields or db.update_drama_if(drama_id, fields, was)
    if not written:
        now = ownership_service.require_drama(drama_id)   # 404 when it was deleted meanwhile
        _refuse_stale(_changed_since(now, expected, wanted) or sorted(was))
    fixed = {"names_fixed": 0}
    if moved is not None:
        _inherit_series_defaults("inherit_moved", drama_id, moved)
        # Lines transcribed before the title joined this series never met its spellings.
        from services import name_fix_service   # imported late: it reaches back through the glossary and translate services
        fixed = name_fix_service.after_series_change(drama_id)
    drama = library_service.get_library_drama(drama_id)
    return {**drama, "names_fixed": fixed["names_fixed"]} if fixed["names_fixed"] else drama


def set_drama_series(drama_id, *, principal=None, series_id=None, new_series_name=None,
                     expected=None, confirm_share=False) -> dict:
    """The series half of `update_drama_metadata`, with the same checks."""
    if (series_id is None) == (new_series_name is None):
        raise InvalidInputError("Pass series_id or new_series_name.")
    return update_drama_metadata(drama_id, principal=principal, series_id=series_id,
                                 new_series_name=new_series_name, expected=expected,
                                 confirm_share=confirm_share)


def _checked_metadata_value(key, value, drama_id, principal):
    """`value` as update_drama_metadata stores it, or InvalidInputError."""
    if key in _TEXT_FIELDS:
        return _check_text(key, value)
    if key in _INT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise InvalidInputError(f"{key} must be a non-negative whole number.")
        if value > lib_ids.MAX_ID:
            raise InvalidInputError(f"{key} is out of range.")
        return value or None  # 0 = "not set", stored NULL
    if key in _BOOL_FIELDS:
        if not isinstance(value, bool):
            raise InvalidInputError(f"{key} must be true or false.")
        return int(value)
    if key == "release_date":
        return check_release_date(value) or None  # "" clears to NULL
    if key == "media_type":
        _check_media_type(value)
    elif key == "publication_status":
        if value not in PUBLICATION_STATUSES:
            raise InvalidInputError("Unknown publication_status.",
                                    details={"allowed": list(PUBLICATION_STATUSES)})
    elif key == "series_id" and not (value == 0 and not isinstance(value, bool)):
        # 0 = take the drama out of its series; anything else must be a series
        # the drama's owner may move it into.
        lib_ids.check_id_field("series_id", value)
        ownership_service.check_series_assignment(principal, value, _drama_owner_id(drama_id))
    return value


def _drama_owner_id(drama_id):
    drama = db.get_item_ownership("drama", drama_id)
    if drama is None:
        raise NotFoundError(f"No title with id {drama_id}.")
    return drama.get("owner_user_id")


def _move_series(principal, drama_id, fields, was, new_series_name, confirm_share) -> tuple:
    """Applies a series change together with the other `fields`, in one write
    that a change of `was` refuses. Returns (whether it was written, the
    series the drama moved into or None when it stayed put or left its series)."""
    fields = dict(fields)
    series_id = fields.pop("series_id", None)
    if new_series_name is not None:   # first: a refused move writes nothing
        # Checked before the series exists: assign_drama_series refuses later,
        # which would leave a freshly named series empty.
        ownership_service.require_editable(principal, "drama", drama_id)
        if not confirm_share and db.get_series_id_by_name(new_series_name) is None:
            ownership_service.require_share_confirmed(drama_id, ownership_service.new_item_defaults(principal))
        series_id = ownership_service.get_or_create_series_for(principal, new_series_name)
    if series_id == 0:
        return ownership_service.unassign_drama_series(principal, drama_id, fields, was), None
    moved = (series_id if ownership_service.require_drama(drama_id).get("series_id") != series_id
             else None)
    return ownership_service.assign_drama_series(principal, drama_id, series_id, confirm_share, fields, was), moved


def _inherit_series_defaults(how, drama_id, series_id, **kw) -> None:
    """Best-effort: a create or move has already happened, so a failure here
    (the series deleted meanwhile, a stored default no longer valid) must not
    fail it or lose its other edits; the defaults can be applied later from
    the Series page."""
    from services import series_defaults_service   # circular import via series_service
    try:
        getattr(series_defaults_service, how)(drama_id, series_id, **kw)
    except Exception:
        log.warning("Could not apply series defaults to title %s", drama_id, exc_info=True)


def inherit_series_defaults_on_join(drama_id, series_id) -> None:
    """For paths that put a title in a series without update_drama_metadata
    (a site-named series from link details or the extension): the same
    fill-only-blanks inheritance a move gets."""
    _inherit_series_defaults("inherit_moved", drama_id, series_id)


def _name_key(value) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def _link_key(url) -> str:
    return source_link_service.split_source_url(url)[0].rstrip("/").casefold()


# The only query keys that say which video or part a link is; any other (a token, a share tag) is left out
# so it can neither split one title in two nor leak into the comparison.
_IDENTIFYING_QUERY_KEYS = frozenset({"v", "id", "p"})


def _link_identity(row_or_url, full="") -> str:
    """What makes a saved link one page, for finding titles added twice. The cleaned link drops a
    query (a YouTube video id lives there) and any path that looks like a token, so on its own it
    can name just "/watch" or the host; the raw link kept beside it still has the id. A bare host
    or a path-less page names no title, so gives "". Only ever compared, never shown."""
    if isinstance(row_or_url, dict):
        full, url = row_or_url.get("source_url_full"), row_or_url.get("source_url")
    else:
        url = row_or_url
    raw = (full or url or "").strip()
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").casefold()
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""
    path = parts.path.split(";", 1)[0].rstrip("/")
    query = sorted((k, v) for k, v in parse_qsl(parts.query) if k in _IDENTIFYING_QUERY_KEYS)
    if not path and not query:
        return ""
    return host + path + ("?" + "&".join(f"{k}={v}" for k, v in query) if query else "")


def find_same_titles(*, title_en="", title_zh="", source_url="", principal=None) -> list:
    """Titles the caller can see that carry one of these names or this link, for the
    "already in your Library" warning on an add form: [{"id", "title", "same"}], where
    "same" is "link" or "name". Names match ignoring case, width and spacing; links
    match on their display-safe form, so the answer never depends on a stored query or token."""
    names = {key for key in (_name_key(title_en), _name_key(title_zh)) if key}
    link = _link_identity(source_url)
    if not names and not link:
        return []
    found = []
    for row in db.list_dramas(visible_to=ownership_service.visible_to_filter(principal)):
        if link and _link_identity(row) == link:
            same = "link"
        elif names & {_name_key(row.get("title_en")), _name_key(row.get("title_zh"))}:
            same = "name"
        else:
            continue
        found.append({"id": row["id"], "title": row.get("title_en") or row.get("title_zh") or "", "same": same})
    # The same link is the surer sign, so it must survive the cut when many titles share a name.
    found.sort(key=lambda t: t["same"] != "link")
    return found[:MAX_SAME_TITLES]


_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{6,20}")
_BILIBILI_VIDEO = re.compile(r"/video/(BV[0-9A-Za-z]{10}|av\d+)(?:/|$)", re.IGNORECASE)


def _on_site(host: str, site: str) -> bool:
    return host == site or host.endswith("." + site)


def _video_key(raw: str) -> str:
    """One key for every address of one YouTube or Bilibili video: a phone share (youtu.be), the
    mobile site, shorts and live links name the same video, and Bilibili's part 1 is also the page
    with no ?p. "" for any other page."""
    try:
        parts = urlsplit(raw.strip())
        host = (parts.hostname or "").casefold()
    except ValueError:
        return ""
    query = {}
    for name, value in parse_qsl(parts.query):
        # The first, as players and yt-dlp take it: the last would match another video's title.
        query.setdefault(name, value)
    segments = [s for s in parts.path.split("/") if s]
    video = ""
    if _on_site(host, "youtu.be"):
        video = segments[0] if segments else ""
    elif _on_site(host, "youtube.com"):
        if parts.path.rstrip("/") == "/watch":
            video = query.get("v", "")
        elif len(segments) >= 2 and segments[0] in ("shorts", "live", "embed"):
            video = segments[1]
    if video:
        return f"youtube:{video}" if _YOUTUBE_ID.fullmatch(video) else ""
    if _on_site(host, "bilibili.com"):
        found = _BILIBILI_VIDEO.match(parts.path)
        if found:
            aid = _bilibili_aid(found.group(1))
            part = query.get("p", "1")
            # isdigit alone passes "²", which int() refuses.
            part = int(part) if part.isascii() and part.isdecimal() else part
            return f"bilibili:av{aid}:{part}" if aid is not None else ""
    return ""


_BV_TABLE = "FcwAPNKTMug3GV5Lj7EJnHpWsx4tb8haYeviqBz6rkCy12mUSDQX9RdoZf"


def _bilibili_aid(name: str):
    """The av number of an av or BV id, so a title saved from an old av link matches the BV page
    bilibili.com now redirects to. Bilibili's public BV encoding; None if `name` isn't one."""
    if name[:2].lower() == "av":
        return int(name[2:]) if name[2:].isascii() and name[2:].isdecimal() else None
    chars = list(name)
    if len(chars) != 12 or name[:3].upper() != "BV1" or any(c not in _BV_TABLE for c in chars[3:]):
        return None
    chars[3], chars[9] = chars[9], chars[3]
    chars[4], chars[7] = chars[7], chars[4]
    value = 0
    for c in chars[3:]:
        value = value * 58 + _BV_TABLE.index(c)
    return (value & ((1 << 51) - 1)) ^ 23442827791579


def page_key(row_or_url) -> str:
    """What the extension's Show Baihe subs matches a page on: _video_key for a YouTube or Bilibili
    video, else _link_identity. Only for that lookup; the duplicate check keeps _link_identity."""
    raw = row_or_url if isinstance(row_or_url, str) else \
        (row_or_url.get("source_url_full") or row_or_url.get("source_url") or "")
    return _video_key(raw) or _link_identity(row_or_url)


def titles_with_page_link(url, principal=None) -> list:
    """Titles the caller can see whose saved link is this page (page_key), oldest first."""
    key = page_key(url)
    if not key:
        return []
    rows = [row for row in db.list_dramas(visible_to=ownership_service.visible_to_filter(principal))
            if page_key(row) == key]
    return sorted(rows, key=lambda r: r["id"])


def set_source_url_once(drama_id, url) -> bool:
    """Records where an import came from, only while the title has no link,
    so what the owner typed is never overwritten. Stores the display-safe
    form (no query, userinfo or token-like path), plus the raw link in
    source_url_full when cleaning changed it (source_link_service); a link
    that leaves nothing usable is ignored. Never raises: a link is a
    convenience and must not fail the import that called it."""
    safe, full = source_link_service.split_source_url(url)
    if not safe or len(safe) > MAX_URL_LEN:
        return False
    if len(full) > MAX_URL_LEN:
        full = ""
    try:
        # One conditional statement: a link the owner saves between a read
        # and a write would otherwise be overwritten by the import.
        with contextlib.closing(db.get_conn()) as conn:
            cur = conn.execute(
                "UPDATE dramas SET source_url = ?, source_url_full = ?, updated_at = ? "
                "WHERE id = ? AND TRIM(COALESCE(source_url, '')) = ''",
                (safe, full, clock.utcnow().isoformat(), drama_id))
            conn.commit()
            return cur.rowcount > 0
    except Exception:
        return False


_DELETE_CONFIRM_TEXT = "DELETE"
LEFTOVER_FILES_MESSAGE = ("The title was deleted from the library, but some of its files "
                           "could not be removed (a file may be in use). Close anything "
                           "using them and remove the leftover folder manually.")


def job_running_for_drama(drama_id, exclude_job_id=None) -> bool:
    """In-process jobs, plus fresh running/queued job_records rows written
    by another process (the in-memory tracker only sees its own). exclude_job_id:
    a running job asking whether any other job is on its drama."""
    if (background_jobs.any_job_running_for_drama(drama_id, exclude_job_id=exclude_job_id)
            if exclude_job_id else background_jobs.any_job_running_for_drama(drama_id)):
        return True
    return job_store.fresh_active(
        job_ids={f"{prefix}{drama_id}" for prefix in background_jobs.DRAMA_JOB_PREFIXES
                 if prefix not in background_jobs.SIDE_JOB_PREFIXES},
        exclude=exclude_job_id)


def open_drama_folder(drama_id: int, principal, export: str | None = None) -> dict:
    """Opens the title's own folder in the PC's file manager, creating it
    when nothing has been stored yet. The folder comes from the id alone; one
    whose real path leaves the library's dramas folder (a link someone put
    there) is refused rather than opened. With `export` (an artifact kind) it
    is the folder that export's file is in, NotFoundError when there is none."""
    ownership_service.require_visible(principal, "drama", drama_id)
    root = os.path.realpath(db.DRAMAS_DIR)
    folder = os.path.realpath(os.path.join(root, str(int(drama_id))))
    if os.path.dirname(folder) != root:
        raise InvalidInputError("This title's folder is not inside the library.")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as e:
        raise ConflictError("The title's folder could not be made: something else has its name, "
                            "or the library folder can't be written to.") from e
    # get_artifact refuses an unknown kind and a file or folder that is a link out of the title.
    shown = (os.path.realpath(os.path.dirname(artifact_service.get_artifact(drama_id, export)["path"]))
             if export else folder)
    try:
        file_manager.open_folder(shown)
    except file_manager.NoDesktopError:
        # An error sentence is capped and path-filtered by the UI, so the folder rides in the body
        # for the PC owner to copy. Comics keep their pages in this same per-title folder.
        return {"opened": False, "folder": folder}
    except OSError:
        raise UnsupportedOperationError("This PC has no file manager the app can open.") from None
    return {"opened": True}


UPLOAD_BUSY_MESSAGE = ("A file is still being uploaded to this title -- wait for it to finish "
                       "before deleting.")


class UploadBusy(ConflictError):
    """uploads_held found an upload or page import writing into the title."""


@contextlib.contextmanager
def uploads_held(drama_id: int):
    """Refuses (ConflictError) while an upload streams into the title's
    folder, and keeps new ones out while held. Uploads are not jobs, so the
    job checks miss them; a delete would move the folder out from under a
    half-written upload, which then fails, or on Windows (where the open file
    keeps the folder) lands in a title that no longer exists."""
    from jobs import job_launch
    from services import media_upload_service, scanlate_pages_service
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(media_upload_service.upload_claim(drama_id, UPLOAD_BUSY_MESSAGE))
            held.enter_context(scanlate_pages_service.upload_claim(drama_id))
        except ConflictError as exc:
            # The page-import claim also refuses while a Scanlate job runs:
            # that is a busy job, not an upload, and callers report it so.
            if scanlate_pages_service.job_busy(drama_id):
                raise job_launch.TitleBusy(str(exc)) from None
            raise UploadBusy(str(exc)) from None
        yield


def hard_delete_drama(drama_id) -> bool:
    """The single place a drama is actually removed, so a
    soft-delete can replace just this function. Order: rename the
    drama folder to a tombstone name, drop the DB row (db.delete_drama's own
    rmtree then finds nothing), then rmtree the tombstone. If the DB delete
    fails the folder name is restored, so nothing is half-deleted. If the
    final folder removal fails the row is already gone; that is logged (with
    the path, server-side only) and reported as a warning, not an error.
    Returns True when a leftover folder could not be removed."""
    folder = os.path.join(db.DRAMAS_DIR, str(drama_id))
    tomb = None
    if os.path.isdir(folder):
        tomb = f"{folder}.deleting-{uuid.uuid4().hex[:8]}"
        try:
            os.rename(folder, tomb)
        except OSError as e:
            # Nothing changed yet (row and folder intact); no paths in the message.
            raise ConflictError("The title's files are in use, so it was not deleted. "
                               "Close anything using them and try again.") from e
        # A rename keeps the folder's old mtime; stamp it now so the startup
        # sweep (cleanup_stale_tombstones) never mistakes an in-flight delete
        # for a leftover.
        with contextlib.suppress(OSError):
            os.utime(tomb, None)
    try:
        db.delete_drama(drama_id)
    except Exception as e:
        if tomb is not None:
            try:
                os.rename(tomb, folder)
            except OSError:
                log.exception("Could not restore drama folder %s after a failed delete", folder)
        raise ServiceError("The title could not be deleted.") from e
    if db.get_drama(drama_id) is not None:
        if tomb is not None:
            try:
                os.rename(tomb, folder)
            except OSError:
                log.exception("Could not restore drama folder %s after a failed delete", folder)
        raise ServiceError("The title could not be deleted.")
    language_pack_service.forget_title(drama_id)
    vdb_names_service.forget_title(drama_id)
    if tomb is None:
        return False
    try:
        shutil.rmtree(tomb)
    except OSError:
        log.exception("Drama %s deleted but leftover folder %s could not be removed",
                      drama_id, tomb)
        return True
    return False


_TOMBSTONE_RE = re.compile(r"^\d+\.deleting-[0-9a-f]{8}$")
TOMBSTONE_MAX_AGE_SECONDS = 24 * 3600


def cleanup_stale_tombstones(max_age: float = TOMBSTONE_MAX_AGE_SECONDS, now: float | None = None) -> int:
    """Leftover cleanup: removes `<id>.deleting-<hex>` folders in DRAMAS_DIR
    that a delete renamed aside but could not remove, once they are older
    than max_age (a day), so an in-flight delete is never touched. Symlinks,
    anything else, and a tombstone whose drama row still exists (a failed
    delete whose rename-back also failed) are left alone. Returns how many were removed; never
    raises."""
    now = time.time() if now is None else now

    def stale_tombstone(name, path):
        if not _TOMBSTONE_RE.match(name) or not os.path.isdir(path):
            return False
        try:
            # A delete whose row delete failed AND whose rename-back also failed
            # leaves a live drama's files here: keep them for manual recovery.
            if db.get_drama(int(name.split(".", 1)[0])) is not None:
                log.warning("A leftover deleted-drama folder belongs to a drama that still "
                            "exists; it was kept")
                return False
        except (ValueError, OverflowError):
            # An absurdly long all-digit name can't be looked up; skip it and keep sweeping.
            log.warning("Could not check a leftover deleted-drama folder")
            return False
        return True

    # realpath: a dramas folder moved to another drive behind a link is still swept.
    return storage._sweep_folder(os.path.realpath(db.DRAMAS_DIR), stale_tombstone, max_age, now,
                                 set(), False)["removed"]


_NOT_YOURS = ("Away from the PC you can delete only titles you made yourself and still own. "
              "Other titles are deleted at the PC.")


_BULK_PENDING = ("This title has a bulk translation still waiting for its results. Let it finish, or "
                 "delete the title at the PC.")


def _made_and_owned_by(drama, uid) -> bool:
    return (uid is not None and drama is not None and drama.get("created_by_user_id") == uid
            and drama.get("owner_user_id") == uid)


def delete_own_drama(principal, drama_id, confirm=False, confirm_text="") -> dict:
    """delete_drama for a title the caller both made and still owns (owner decision 2026-11-23:
    members delete their own titles from any device). The creator is checked because an owner can
    be changed from away (Settings > Sharing), which would otherwise turn any PC-made title into a
    deletable one. Re-checked inside the delete's hold so an owner change at the same moment wins.
    Audited."""
    from services import auth_service, ownership_service
    ownership_service.require_visible(principal, "drama", drama_id)
    uid = ownership_service.user_id(principal)
    if not _made_and_owned_by(db.get_drama(drama_id), uid):
        raise ForbiddenError(_NOT_YOURS)
    from services.translate_run_options import BULK_IN_FLIGHT_STATUSES
    # A pending batch's row holds its share of the monthly cap and the member's paid limit; the
    # delete would drop it. At the PC the owner decides that themselves.
    if db.list_bulk_jobs(drama_id, statuses=BULK_IN_FLIGHT_STATUSES):
        raise ConflictError(_BULK_PENDING)
    result = delete_drama(drama_id, confirm=confirm, confirm_text=confirm_text,
                          still_allowed=lambda: _made_and_owned_by(db.get_drama(drama_id), uid))
    auth_service.write_audit(uid, "title.delete", f"title {drama_id}")
    return result


def delete_drama(drama_id, confirm=False, confirm_text="", still_allowed=None) -> dict:
    """Permanently deletes a drama and its folder. Order: unknown id ->
    NotFoundError (always, even without confirmation); then
    InvalidInputError unless `confirm is True` and `confirm_text` is
    exactly "DELETE"; then ConflictError
    if a job is running for the drama. Returns {"deleted": True,
    "drama_id": id}, plus a non-secret "warning" when the row is gone but
    leftover files could not be removed. `still_allowed` is asked again
    under the hold, just before the delete (ForbiddenError when it says no)."""
    library_service.get_library_drama(drama_id)  # id check + existence
    if confirm is not True or confirm_text != _DELETE_CONFIRM_TEXT:
        raise InvalidInputError("Deleting a title needs confirm=true and confirm_text set to "
                                "the word DELETE, in capitals.")
    from jobs import job_launch
    from services import library_admin_service
    busy = ("A background job is still running for this title -- wait for it to finish or "
            "cancel it before deleting.")
    with job_launch.hold_title(drama_id, busy):
        if job_running_for_drama(drama_id):
            raise ConflictError(busy)
        # A backup reading the library would list the title's files and then
        # miss them; the restore and bulk delete are held off the same way.
        with uploads_held(drama_id), library_admin_service.maintenance("deleting a title"):
            if still_allowed is not None and not still_allowed():
                raise ForbiddenError(_NOT_YOURS)
            leftover = hard_delete_drama(drama_id)
    result = {"deleted": True, "drama_id": drama_id}
    if leftover:
        result["warning"] = LEFTOVER_FILES_MESSAGE
    return result
