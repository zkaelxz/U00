"""UI-free workflow/pipeline-progress helpers (the UI-free invariant).
Never imports fastapi.
"""
import os

from novel import novel_text


def compute_workspace_stage_index(drama, lines, ddir):
    """Maps a drama's real pipeline progress onto the 7 stage-tab indices
    the header's stepper uses (Source=0, Transcript=1, Diarize=2,
    Translate=3, Review=4, Dub=5, Export=6). The pipeline is linear, so one
    index is enough -- a stepper reads everything before it as done, it as
    current, everything after as not started.

    Review and Dub have no reliable automatic "done" signal of their own
    (review is manual QC with no completion flag; dubbing is optional), so
    once translation is complete this reports Review as current until
    either a dub track exists or the drama is marked exported, at which
    point it jumps straight to Export -- Dub only ever shows as done or
    not-started, never uniquely current.

    No lines yet doesn't by itself mean Transcript is current -- a
    brand-new drama with no audio/video (or, for novel narration, no
    saved novel text) hasn't finished Source either, so that case checks
    for real source content before advancing past it.

    Export/dub are checked before Diarize/Translate: a drama
    that's genuinely marked exported or has a dub track has clearly moved
    well past those earlier stages, regardless of whether an earlier
    stage's own signal (e.g. a line's `speaker` field) ever got
    backfilled -- otherwise a drama with no persisted speaker data
    reports Diarize as current forever, no matter how far translation and
    export actually got.
    """
    content_mode = (drama or {}).get("content_mode") or "audio_drama"
    has_audio_pipeline = content_mode in ("audio_drama", "streamer_vod")
    if not lines:
        if has_audio_pipeline:
            _has_source = bool((drama or {}).get("audio_filename")
                                or (drama or {}).get("source_video_filename"))
        else:
            _has_source = bool(ddir and os.path.exists(
                os.path.join(ddir, "novel_narration_source.txt")))
        return 1 if _has_source else 0
    if (drama or {}).get("status") == "exported":
        return 6
    if ddir and os.path.exists(os.path.join(ddir, "dub_track.wav")):
        return 6
    _untranslated = any(not (ln.en or "").strip() for ln in lines)
    if has_audio_pipeline and not any(getattr(ln, "speaker", None) for ln in lines) and _untranslated:
        return 2
    if _untranslated:
        return 3
    return 4


# Stage keys of the React stage bar (four stages) and the 7-tab index each
# one covers.
STAGE_KEYS = ("source", "translate", "review", "export")
_STAGE_FOR_INDEX = {0: "source", 1: "source", 2: "source", 3: "translate",
                    4: "review", 5: "review", 6: "export"}


def get_drama_progress(drama_id: int) -> dict:
    """The drama's pipeline progress for the React stage bar: the 7-tab
    `stage_index` from compute_workspace_stage_index, the five-stage key it
    maps to, whole-drama counts, booleans, and one state per stage
    ("done", "current", "pending", "optional" or "blocked"). NotFoundError
    for an unknown drama. Reads only; never creates the drama folder, and
    returns no path or file name."""
    import db
    from services import ownership_service
    drama = ownership_service.require_drama(drama_id)
    lines = db.load_line_texts(drama_id)
    ddir = os.path.join(db.DRAMAS_DIR, str(drama_id))
    index = compute_workspace_stage_index(drama, lines, ddir)
    line_count = len(lines)
    # Same definitions as the Review stage's counts (review_lines_service).
    untranslated = sum(1 for ln in lines if (ln.zh or "").strip() and not (ln.en or "").strip())
    flagged = sum(1 for ln in lines if ln.flag)
    has_audio = bool(drama.get("audio_filename") or drama.get("source_video_filename"))
    has_dub_track = os.path.isfile(os.path.join(ddir, "dub_track.wav"))
    has_narration_track = novel_text.find_narration_track(ddir) is not None
    exported = drama.get("status") == "exported"
    current = _STAGE_FOR_INDEX[index]
    no_lines = line_count == 0

    def state(key):
        if key == "source":
            return "current" if current == "source" else "done"
        if no_lines:
            return "blocked"
        if key == current and not (key == "export" and exported):
            return "current"
        if key == "translate":
            return "done" if index > 3 and untranslated == 0 else "pending"
        if key == "review":
            return "done" if index >= 6 else "pending"
        return "done" if exported else "pending"  # export

    return {"drama_id": drama_id, "stage_index": index, "stage": current,
            "line_count": line_count, "untranslated_count": untranslated,
            "flagged_count": flagged, "has_audio": has_audio,
            "has_dub_track": has_dub_track, "has_narration_track": has_narration_track,
            "exported": exported,
            "stages": [{"key": k, "state": state(k)} for k in STAGE_KEYS]}


# Usage-log operations by what the title page's Cost row calls them; anything else counts only in the total.
# A batch run logs the same name with "_bulk" added, and the Reflect stages all start "reflect_".
_TRANSLATION_OPERATIONS = frozenset({"translate", "translate_offpeak", "retry_blocked_line", "stronger_line",
                                     "fix_flagged_line"})
_CHECK_OPERATIONS = frozenset({"flag_review", "consistency_check", "translation_notes", "emotion_detect"})


def _cost_part(operation: str) -> str | None:
    base = operation.removesuffix("_bulk")
    if base in _TRANSLATION_OPERATIONS or base.startswith("reflect_"):
        return "translation"
    if base in _CHECK_OPERATIONS:
        return "checks"
    return None


def get_title_overview(drama_id: int) -> dict:
    """The facts the title page's Overview shows beside its steps: what the
    title has cost (from the usage log), what made its lines, how long its
    lines run, its owner's display name and whether the household sees it.
    NotFoundError for an unknown drama. No path, file name or email."""
    import datetime

    import db
    import raw_transcript
    from services import ownership_service
    ownership_service.require_drama(drama_id)
    spend = db.get_drama_spend_by_operation(drama_id)
    translation = sum(v for op, v in spend.items() if _cost_part(op) == "translation")
    checks = sum(v for op, v in spend.items() if _cost_part(op) == "checks")
    try:
        raw = raw_transcript.load_latest(os.path.join(db.DRAMAS_DIR, str(drama_id))) or {}
    except (OSError, ValueError):
        # An unreadable transcript only leaves the speech engine out.
        raw = {}
    translated = db.latest_line_provenance(drama_id) or {}
    translated_at = (datetime.datetime.fromtimestamp(translated["created_at"], datetime.timezone.utc).isoformat()
                     if translated.get("created_at") else None)
    made_at = max((t for t in (raw.get("created_at"), translated_at) if t), default=None)
    _count, last_end, _words = db.line_reading_stats(drama_id)
    owner = db.get_item_ownership("drama", drama_id) or {}
    user = db.auth_get_user(owner["owner_user_id"]) if owner.get("owner_user_id") is not None else None
    return {
        "drama_id": drama_id,
        "cost": {"total_usd": sum(spend.values()), "translation_usd": translation, "checks_usd": checks},
        "made": {"made_at": made_at,
                 "speech_engine": raw.get("backend") or None, "speech_model": raw.get("model") or None,
                 "translation_engine": translated.get("engine") or None,
                 "translation_model": translated.get("model") or None},
        "length_seconds": float(last_end or 0.0),
        "owner_name": ((user or {}).get("display_name") or None),
        "private": bool(owner.get("is_private") or owner.get("series_is_private")),
    }
