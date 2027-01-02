"""
services/library_service.py -- read-only Library queries for the
`/api/library` routes. Every caller of `list_library_dramas` gets the same
answer for the same filters; no filtering lives in a UI.

Deliberately thin: it composes existing `db` functions and keeps
their semantics exactly -- the Quick filter is case-insensitive (via
`db.has_custom_tag`, so a hand-typed "favorite" still counts), the
Custom-tags filter is an exact match on each comma-separated tag, and
every tag picked must be present. No HTTP types:
it takes plain values and returns plain dicts, so any caller can use it.
"""

from core import LINE_LANGUAGES
from comic import comic_chapters
import os
import sqlite3

from lib import ids as lib_ids
import db
from lib.errors import ConflictError, InvalidInputError, NotFoundError
from services import ownership_service
from sources import store as sources_store


def split_custom_tags(drama: dict) -> list:
    """A drama's `custom_tags` column (comma-separated text) as a list of
    trimmed, non-empty tags, in stored order."""
    return [t.strip() for t in (drama.get("custom_tags") or "").split(",") if t.strip()]


def list_library_dramas(search: str = "", studio: str = "", author: str = "",
                        voice_actor: str = "", status: str = "", source_language: str = "",
                        media_type: str = "", quick_filter: str | None = None, custom_tags=(),
                        principal=None, with_progress: bool = True, reading_state: str = "",
                        view: str = ""):
    """Every drama matching all the given filters, newest first -- the
    Library page's "All dramas" list.

    Empty-string filters mean "any" (same as `db.list_dramas`).
    `quick_filter` must be one of `db.ORGANIZATIONAL_TAGS` or None;
    anything else raises `InvalidInputError` rather than silently
    matching nothing, since those tags are a fixed set the UI offers.
    `custom_tags` is free-form: a drama must carry every one listed.
    `principal` (None = auth off): only dramas it may see.
    `with_progress` False skips the whole-table line count; the counts read 0.
    `reading_state` is one of READING_STATES or empty, judged from this account's
    reading percent.
    `view`: "" every title (what pickers want); "main" leaves out titles of series hidden from the
    Library, unless a search is typed (a hidden title is still found by name); "hidden" only those."""
    if view not in VIEWS:
        raise InvalidInputError(f"Unknown view {view!r}.", details={"allowed": list(VIEWS)})
    if reading_state and reading_state not in READING_STATES:
        raise InvalidInputError(
            f"Unknown reading state {reading_state!r}.", details={"allowed": list(READING_STATES)})
    if quick_filter and quick_filter not in db.ORGANIZATIONAL_TAGS:
        raise InvalidInputError(
            f"Unknown quick filter {quick_filter!r}.",
            details={"allowed": list(db.ORGANIZATIONAL_TAGS)})
    dramas = db.list_dramas(search=search, studio=studio, author=author,
                            voice_actor=voice_actor, status=status,
                            source_language=source_language, media_type=media_type,
                            visible_to=ownership_service.visible_to_filter(principal),
                            hidden_series=_hidden_mode(view, search))
    if quick_filter:
        dramas = [d for d in dramas if db.has_custom_tag(d, quick_filter)]
    if custom_tags:
        dramas = [d for d in dramas
                  if all(t in [x.strip() for x in (d.get("custom_tags") or "").split(",")]
                         for t in custom_tags)]
    if reading_state:
        marks = db.reading_marks_by_drama(ownership_service.user_id(principal) or 0)
        dramas = [d for d in dramas if _reading_state(marks.get(d["id"], (0.0, ()))[0]) == reading_state]
    dramas = _with_sharing(dramas, principal)
    return _with_progress(dramas, principal) if with_progress else dramas


READING_STATES = ("not_started", "reading", "finished")
VIEWS = ("", "main", "hidden")


def _hidden_mode(view: str, search: str = "") -> str:
    if view == "hidden":
        return "only"
    return "exclude" if view == "main" and not search.strip() else "include"


def count_hidden_titles(principal=None) -> int:
    """How many titles the Library's main view leaves out, for the "Hidden" chip."""
    return db.get_library_stats(visible_to=ownership_service.visible_to_filter(principal),
                                hidden_series="only")["total_dramas"]


def _reading_state(percent: float) -> str:
    # 99 matches the Continue shelf, so a title is on exactly one of "reading" and "finished".
    if percent >= 99:
        return "finished"
    return "reading" if percent > 0 else "not_started"


def _with_progress(dramas: list, principal=None) -> list:
    """Add `line_count`, `translated_count`, `page_count`, `pages_translated`,
    `new_chapters`, `followed`, `read_percent` and `unread_chapters` so a card can show where a
    title stands without opening it."""
    counts = db.line_progress_by_drama() if dramas else {}
    pages = db.page_progress_by_drama() if dramas else {}
    new = _new_chapter_counts(principal) if dramas else {}
    followed = _followed_dramas(principal) if dramas else set()
    reading = db.reading_marks_by_drama(ownership_service.user_id(principal) or 0) if dramas else {}
    filenames = db.page_filenames_by_drama() if dramas else {}
    return [{**d, "read_percent": reading.get(d["id"], (0.0, ()))[0],
             "unread_chapters": _unread_chapters(d["id"], filenames.get(d["id"], ()),
                                                 reading.get(d["id"], (0.0, ()))[1]),
             "line_count": counts.get(d["id"], (0, 0))[0],
             "translated_count": counts.get(d["id"], (0, 0))[1],
             "page_count": pages.get(d["id"], (0, 0))[0],
             "pages_translated": pages.get(d["id"], (0, 0))[1],
             "new_chapters": new.get(d["id"], 0),
             "followed": d["id"] in followed} for d in dramas]


def _unread_chapters(drama_id: int, filenames, read_ids) -> int:
    """A comic's chapters with no read mark, grouped as the reader groups them: marks are kept
    under the reader's group ids, and a chapter whose pages are gone has no row there to tick.
    Pages that belong to no chapter are not counted."""
    if not filenames:
        return 0
    groups = comic_chapters.group_pages([{"filename": f} for f in filenames], comic_chapters.load(drama_id))
    return sum(1 for g in groups if g["known"] and g["id"] not in read_ids)


def _new_chapter_counts(principal) -> dict:
    from services.sources_registry_service import notice_follower_filter
    # sources.db is a separate file that can be locked or unreadable (e.g.
    # during a restore); the Library list must still load without the badge.
    try:
        return sources_store.new_chapter_counts_by_drama(ownership_service.user_id(principal) or 0,
                                                         follower_id=notice_follower_filter(principal))
    except sqlite3.Error:
        return {}


def _followed_dramas(principal) -> set:
    from services.sources_registry_service import notice_follower_filter
    try:
        return sources_store.followed_dramas(notice_follower_filter(principal))
    except sqlite3.Error:
        return set()


def _with_sharing(dramas: list, principal) -> list:
    """Add `sharing_private` (what the household sees: a drama in a series
    follows the series) and `sharing_owned` (the signed-in viewer may change
    its sharing: they created it, or an admin and it was made at the PC;
    False with sign-in off) and `sharing_made` (they made it and still own
    it, so they may delete it from any device) to each row."""
    uid = None if principal is None else principal.get("user_id")
    series = {s["id"]: s for s in db.list_series()} if any(d.get("series_id") for d in dramas) else {}
    out = []
    for d in dramas:
        parent = series.get(d.get("series_id"))
        private = parent.get("is_private") if parent else d.get("is_private")
        out.append({**d, "sharing_private": bool(private),
                    "sharing_owned": uid is not None and ownership_service.may_set_private(
                        principal, d.get("owner_user_id")),
                    "sharing_made": uid is not None and d.get("owner_user_id") == uid
                    and d.get("created_by_user_id") == uid})
    return out


def get_library_drama(drama_id: int) -> dict:
    """One drama's full row. Raises `InvalidInputError` for a
    non-positive id and `NotFoundError` if no such drama exists, instead
    of `db.get_drama`'s bare None, so every caller reports the same
    thing the same way."""
    if not isinstance(drama_id, int) or isinstance(drama_id, bool) or drama_id < 1:
        raise InvalidInputError("A title id is a positive whole number.")
    drama = ownership_service.require_drama(drama_id)
    # The raw source link may carry a token; only source_link_service reads
    # it, so a route that returns this dict untyped can't leak it.
    drama.pop("source_url_full", None)
    return drama


def list_capture_notes(drama_id: int, principal=None) -> list:
    """Closing lines of the title's latest extension captures, newest first;
    a title the principal can't see is a 404 like the rest of the detail."""
    ownership_service.require_visible(principal, "drama", drama_id)
    return db.list_capture_notes(drama_id)


# ---------------------------------------------------------------------------
# Migration E0: the Library pages' remaining read views plus preset /
# voice-bank rename. Plain dicts; no file paths or clip filenames leave here.
# ---------------------------------------------------------------------------


def _clean_name(name) -> str:
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > 100:
        raise InvalidInputError("A name is 1-100 characters.")
    return name


def get_library_dashboard(principal=None) -> dict:
    """The Dashboard's counts and spend (whole library, or what `principal`
    may see)."""
    visible_to = ownership_service.visible_to_filter(principal)
    stats = db.get_library_stats(visible_to=visible_to, hidden_series="exclude")
    usage = db.get_usage_summary(visible_to=visible_to)
    return {**stats, "usage": {k: usage[k] for k in (
        "input_tokens", "output_tokens", "cache_read_tokens",
        "estimated_cost_usd", "call_count", "unpriced_calls")}}


def list_recently_active(limit: int = 8, principal=None) -> list:
    limit = max(1, min(int(limit), 50))
    visible_to = ownership_service.visible_to_filter(principal)
    return [{k: d.get(k) for k in ("id", "title_en", "title_zh", "status", "updated_at")}
            for d in db.list_dramas_recently_active(limit, visible_to=visible_to, hidden_series="exclude")]


def list_cost_by_drama(principal=None) -> list:
    """Dramas with at least one logged call (free-engine runs included)."""
    return [{k: d.get(k) for k in (
        "id", "title_en", "title_zh", "translation_engine", "input_tokens",
        "output_tokens", "cache_read_tokens", "estimated_cost_usd", "call_count",
        "unpriced_calls", "cloud_call_count")}
        for d in db.get_usage_by_drama(visible_to=ownership_service.visible_to_filter(principal))
        if d["call_count"] > 0]


def list_series_with_dramas(principal=None, include_single: bool = False) -> list:
    """Series holding two or more dramas (what the Series expander shows), or
    with `include_single` every series with a title (what a series picker
    needs: a one-title series still has a glossary). Only series `principal`
    may see, and in them only the dramas it may see."""
    out = []
    uid = None if principal is None else principal.get("user_id")
    visible_to = ownership_service.visible_to_filter(principal)
    # A private title left in a shared series from before titles lost their
    # own flag on joining one stays hidden from others (one query for all).
    seen = None if visible_to is None else {
        d["id"] for d in db.list_dramas(visible_to=visible_to)}
    own_glossaries = db.glossary_only_series_ids()
    series = [s for s in db.list_series(visible_to=visible_to) if s["id"] not in own_glossaries]
    # Grouped queries: the cost must not grow with the number of series.
    dramas_by_series = db.list_dramas_by_series_ids([s["id"] for s in series])
    character_counts = db.count_series_characters_by_series()
    term_counts = db.count_glossary_terms_by_series()
    for s in series:
        dramas = dramas_by_series.get(s["id"], [])
        if seen is not None:
            dramas = [d for d in dramas if d["id"] in seen]
        if len(dramas) < (1 if include_single else 2):
            continue
        out.append({
            "id": s["id"], "name": s["name"],
            "is_private": bool(s.get("is_private")),
            "owned_by_me": uid is not None and ownership_service.may_set_private(
                principal, s.get("owner_user_id")),
            "character_count": character_counts.get(s["id"], 0),
            "glossary_term_count": term_counts.get(s["id"], 0),
            "hidden_from_library": bool(s.get("hidden_from_library")),
            "dramas": [{k: d.get(k) for k in ("id", "title_en", "title_zh", "status", "media_type")}
                       for d in dramas]})
    return out


def is_own_glossary_series(series_id) -> bool:
    """The series is one the app made to hold a single title's terms, which the lists hide."""
    return bool(series_id) and bool(db.glossary_only_series_ids(series_id))


def search_lines(query: str, limit: int = 50, principal=None) -> dict:
    """Global line search across every drama (Chinese or English text). `more`:
    matches beyond `limit` exist, so the page can't call the count the total."""
    query = query.strip() if isinstance(query, str) else ""
    if not query or len(query) > 200:
        raise InvalidInputError("A search is 1-200 characters.")
    limit = max(1, min(int(limit), 100))
    rows = db.search_lines_globally(query, limit=limit + 1,
                                    visible_to=ownership_service.visible_to_filter(principal))
    more, rows = len(rows) > limit, rows[:limit]
    return {"count": len(rows), "more": more, "items": [
        {k: r.get(k) for k in ("drama_id", "idx", "zh", "en", "title_en", "title_zh")}
        for r in rows]}


def list_history(limit: int = 25, principal=None) -> list:
    """The signed-in account's own reading history (the PC with no sign-in has its own)."""
    limit = max(1, min(int(limit), 100))
    return [{k: h.get(k) for k in ("drama_id", "line_idx", "percent_complete",
                                   "accessed_at", "title_en", "title_zh")}
            for h in db.list_reading_history(
                limit=limit, visible_to=ownership_service.visible_to_filter(principal),
                user_id=ownership_service.user_id(principal) or 0)]


_CONTINUE_FIELDS = ("percent_complete", "last_page", "audio_position_seconds", "last_accessed_at", "title_en", "title_zh")


def list_continue_reading(limit: int = 8, principal=None) -> list:
    """The "Continue reading" shelf of the signed-in account: dramas with
    partial progress (above 0%, below 99%), most recently read first, that
    the principal may see. No file names: `has_cover_art` says whether a
    cover is set."""
    limit = max(1, min(int(limit), 50))
    return [{"drama_id": d["id"], **{k: d.get(k) for k in _CONTINUE_FIELDS},
             "has_cover_art": bool(d.get("cover_art_filename"))}
            for d in db.list_continue_reading(
                limit, visible_to=ownership_service.visible_to_filter(principal),
                user_id=ownership_service.user_id(principal) or 0, hidden_series="exclude")]


def get_filter_options(principal=None) -> dict:
    """The choices behind the "All dramas" filters that come from the data
    (Studio, Author, Voice actor and Custom tags), each sorted and de-duplicated, taken only from dramas the
    principal may see (so a private drama's credits and tags don't show)."""
    dramas = db.list_dramas(visible_to=ownership_service.visible_to_filter(principal), hidden_series="exclude")

    def split(col):
        return {v.strip() for d in dramas for v in (d.get(col) or "").split(",") if v.strip()}
    return {"studios": sorted({(d.get("studio") or "") for d in dramas} - {""}),
            "authors": sorted({(d.get("author") or "") for d in dramas} - {""}),
            "voice_actors": sorted(split("voice_actors")),
            "custom_tags": sorted(split("custom_tags"))}


def list_presets() -> list:
    # Imported here: profile_service loads series_defaults_service, which needs
    # transcribe_options_service fully loaded, and that module reaches this one while loading.
    from services import profile_service
    return [profile_service.view(p) for p in db.list_presets()]


def rename_preset(preset_id: int, name: str) -> dict:
    """Changes only the name; a duplicate name is a ConflictError."""
    preset_id = lib_ids.check_id_of("preset", preset_id)
    name = _clean_name(name)
    if not any(p["id"] == preset_id for p in db.list_presets()):
        raise NotFoundError(f"No preset with id {preset_id}.")
    try:
        db.rename_preset(preset_id, name)
    except sqlite3.IntegrityError:
        raise ConflictError(f"A preset named {name!r} already exists.")
    return next(p for p in list_presets() if p["id"] == preset_id)


_VOICE_FIELDS = ("id", "name", "language", "clone_engine", "source_drama", "source_speaker",
                 "notes", "ref_text", "created_at", "is_private")


def _voice_source_shown(principal):
    """Whether a voice bank entry's source title and transcript may be shown
    to `principal`. The bank is household-wide by design, but an admin may
    have saved the voice from a member's private title, so its name and a line
    from it show only to someone who can see that title. Entries keep the
    title as text (voice_clone_service), so it is matched by name, and any
    match the caller can't see hides it: a duplicate or a deleted title fails
    closed."""
    visible_to = ownership_service.visible_to_filter(principal)
    if visible_to is None:
        return lambda source: True

    def names(d):
        return {d.get("title_en"), d.get("title_zh"), f"title #{d['id']}"} - {None, ""}

    seen = {d["id"] for d in db.list_dramas(visible_to=visible_to)}
    by_name = {}
    for d in db.list_dramas():
        for name in names(d):
            by_name.setdefault(name, set()).add(d["id"])
    return lambda source: not source or (source in by_name and by_name[source] <= seen)


def list_voice_bank(principal=None) -> list:
    """Entries without the clip filename/path; `clip_available` says
    whether the clip file still exists. The source title and transcript
    the principal may not see are left out (`source_hidden`)."""
    shown = _voice_source_shown(principal)
    out = []
    for e in ownership_service.visible_voice_entries(principal, db.list_voice_bank_entries()):
        entry = {**{k: e.get(k) for k in _VOICE_FIELDS if k != "is_private"},
                 "is_private": bool(e.get("is_private")),
                 "clip_available": os.path.exists(os.path.join(db.VOICE_BANK_DIR, e["clip_filename"])),
                 "source_hidden": False}
        if not shown(e.get("source_drama")):
            entry.update(source_drama=None, ref_text=None, source_hidden=True)
        out.append(entry)
    return out


def voice_bank_entry_view(entry_id: int, principal=None) -> dict:
    """The entry as `principal` sees it; a private one it can't see is a 404, so a write
    that already happened doesn't end in an unhandled error."""
    for e in list_voice_bank(principal):
        if e["id"] == entry_id:
            return e
    raise NotFoundError(f"No voice bank entry with id {entry_id}.")


def rename_voice_bank_entry(entry_id: int, name: str, principal=None) -> dict:
    entry_id = lib_ids.check_id_of("voice bank entry", entry_id)
    name = _clean_name(name)
    if db.get_voice_bank_entry(entry_id) is None:
        raise NotFoundError(f"No voice bank entry with id {entry_id}.")
    db.rename_voice_bank_entry(entry_id, name)
    return voice_bank_entry_view(entry_id, principal)


def set_voice_bank_private(entry_id: int, private: bool, principal=None) -> dict:
    """Hides a voice from members (or shows it again). Admin-only by its route."""
    entry_id = lib_ids.check_id_of("voice bank entry", entry_id)
    if db.get_voice_bank_entry(entry_id) is None:
        raise NotFoundError(f"No voice bank entry with id {entry_id}.")
    db.set_voice_bank_private(entry_id, private)
    return voice_bank_entry_view(entry_id, principal)


def update_voice_bank_details(entry_id: int, notes: str, ref_text: str, language, principal=None) -> dict:
    """Edits what an entry says about its clip: notes, what the clip says
    (the transcript the clone matches against), and its language."""
    entry_id = lib_ids.check_id_of("voice bank entry", entry_id)
    if db.get_voice_bank_entry(entry_id) is None:
        raise NotFoundError(f"No voice bank entry with id {entry_id}.")
    if len(notes) > 1000 or len(ref_text) > 5000:
        raise InvalidInputError("Notes are up to 1000 characters and the transcript up to 5000.")
    if language and language not in LINE_LANGUAGES:
        raise InvalidInputError(f"Language must be one of {', '.join(LINE_LANGUAGES)}.")
    db.update_voice_bank_details(entry_id, notes.strip(), ref_text.strip(), language or None)
    return voice_bank_entry_view(entry_id, principal)
