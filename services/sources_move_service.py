"""services/sources_move_service.py -- Moving a tracked or saved series to another source: the comparison, the move, the list of moves and undo.

Only this process's finished `sources_series_<new_source>` result is read for the new series
(the same "open the series first" rule as tracking) or what the search for another site
(sources_migrate_search_service) read of it, and stored chapters for the old one, so a dead old
site is never contacted and nothing is downloaded. The writes, one transaction each, are in
sources/store_moves.py. No file or import record is ever deleted or renamed.
"""

import background_jobs
import db
from engine_backends.shared import safe_url
from jobs import job_store
from lib.errors import ConflictError, InvalidInputError, NotFoundError, UnsupportedOperationError
from services import chapter_check_service, ownership_service, saved_comics_service
from services.auth_service import SlidingWindowRateLimiter
from services import sources_save_service as saves
from services import sources_search_service as search
from services.sources_extension_service import require_not_extension_only
from services.sources_registry_service import (follower_id, list_tracked, may_change_any_tracked,
                                               refuse_owner_sign_in, require_link_editable, require_source, scrub,
                                               scrub_any, tracked_row, visible_tracked_keys)
from services.sources_search_service import clean_series_id
from services.sources_tracking_service import CHECK_JOB_ID, check_media
from sources import chapter_order, registry, store

# A new source's own chapters are announced only when it is clearly the same series with a
# few newer chapters; a poor match or a long list is a back catalogue, not news.
ANNOUNCE_MIN_MATCH = 0.8
ANNOUNCE_MAX_NEW = 20

# The longest novel at ordinary title lengths, on both sides. Pairing costs up to a microsecond a
# character, so the request's own limits would allow seconds of it.
MATCH_MAX_CHARS = 300_000
_match_rate = SlidingWindowRateLimiter(20, 60)

_BUSY = "A check, an import or a save is running. Try again when it has finished."


def _refuse_while_busy(drama_id) -> None:
    jobs = {CHECK_JOB_ID, search.SAVE_JOB_ID}
    if drama_id is not None:
        jobs.add(f"{search.IMPORT_JOB_PREFIX}{drama_id}")
    # Also sees a job another server process wrote recently, which get_status cannot.
    if job_store.fresh_active(job_ids=jobs):
        raise ConflictError(_BUSY)


def _refuse_if_others_track(source: str, series_id: str, principal, what: str) -> None:
    if not may_change_any_tracked(principal) and store.followers().get((source, series_id), set()) - {
            follower_id(principal)}:
        raise ConflictError(f"Other people track this series too, so only an admin can {what}.")


def _refuse_with_owner_sign_in(row, principal, what: str) -> None:
    """Whoever moves a series picks what the next check downloads, so a member must not do it
    where that check is signed in as the PC owner. A series that follows the global switch counts
    even while that is off: turning it on later says nothing about this series."""
    drama_id = row.get("drama_id")
    imports = row.get("auto_import") != 0 and drama_id is not None and db.get_drama(drama_id) is not None
    if imports or (row.get("save_cbz") and row.get("save_cbz_by_user_id") is None):
        refuse_owner_sign_in(row, principal, what)


def movable_row(source: str, series_id: str, principal) -> dict:
    """The stored row of a tracked series the principal may move; refused otherwise."""
    row = tracked_row(source, series_id, principal)
    require_link_editable(source, series_id, principal)
    _refuse_if_others_track(source, series_id, principal, "move it")
    _refuse_with_owner_sign_in(row, principal, "move it")
    return row


def saved_series(source_dir: str, series_dir: str, principal) -> tuple:
    """(folder, chapters) of a saved series the principal may move; another member's is a 404."""
    if ownership_service.guest_view(principal):
        raise NotFoundError("No such saved series.")
    saved = saved_comics_service.list_chapters(principal, source_dir, series_dir)["chapters"]
    folder = saves.checked_folder(saves.save_root(), (source_dir, series_dir))
    if folder is None or not saved:
        raise NotFoundError("No such saved series.")
    return folder, saved


def as_saved_titles(chapters: list) -> list:
    """The titles the chapters' saved files would carry: saving cleans a title up."""
    return [saves.safe_name(c.get("title") or c["chapter_id"], "chapter") for c in chapters]


def one_per_chapter(source: str, known: list, imported=()) -> list:
    """`known` without the extra copies of a site that gives a chapter a new id when it is uploaded
    again. Listed twice, such a chapter would match nothing. The imported copy is the one kept."""
    if not getattr(registry.adapter_classes().get(source), "chapter_ids_change", False):
        return known
    kept = {}
    for c in known:
        name = c["title"] or c["chapter_id"]
        if name not in kept or c["chapter_id"] in imported:
            kept[name] = c
    return list(kept.values())


def _done(status) -> dict:
    result = status.get("result") if status and status.get("status") == "done" else None
    return result if isinstance(result, dict) else {}


def _open_series(new_source: str, new_series_id: str, principal, whole: bool = False) -> tuple:
    """(info, chapters) of the new series: open on its source, or read by a search for another
    site whose result the principal may see. `whole`: refuse a list with chapters left out."""
    opened = [_done(background_jobs.get_status(search.SERIES_JOB_PREFIX + new_source))]
    found = background_jobs.get_status(search.MIGRATE_SEARCH_JOB_ID) or {}
    if ownership_service.can_see_job(principal, search.MIGRATE_SEARCH_JOB_ID, found.get("owner_user_id")):
        opened += _done(found).get("opened", [])
    for series in opened:
        if (series.get("source"), series.get("series_id")) == (new_source, new_series_id) and not series.get("error"):
            if whole:
                search.refuse_short_list(series, "Not moved yet")
            return series.get("info") or {}, series["chapters"]
    raise ConflictError("Open the series first, so its chapters can be compared.",
                        details={"reason": "SERIES_NOT_LOADED"})


# ---------------------------------------------------------------------------
# Save folders
# ---------------------------------------------------------------------------

def _refuse_without_save_folder() -> None:
    """The series' saved chapters can't be seen, so its next ones would start a second folder."""
    if saves.get_save_folder()["picked_missing"]:
        raise ConflictError("The save folder on the PC is missing (its drive may be unplugged), so the chapters "
                            "saved there can't be found. Plug it in or pick another folder, then move the series.")


def _own_folder(source: str, series_id: str, series: list, principal) -> tuple | None:
    """The folder among `series` (saved_comics_service.list_series rows) that holds this
    series' saves: the one it was moved into, else the latest one named after its id. The title
    in the name is the site's at the time, so only the id is compared."""
    names = {(s["source"], s["series"]) for s in series}
    moved = saves.moved_folder(saves.save_root(), source, series_id, ownership_service.user_id(principal))
    if moved:
        return moved if moved in names else None
    cls = registry.adapter_classes().get(source)
    if cls is None:
        return None
    source_dir = saves.safe_name(cls().display_name or source, "source")
    suffix = f" [{saves.safe_name(series_id, 'id')}]"
    own = [s for s in series if s["source"] == source_dir and s["series"].endswith(suffix)]
    latest = max(own, key=lambda s: s["updated_at"] or 0, default=None)
    return (latest["source"], latest["series"]) if latest else None


def _current_folder(source: str, series_id: str, principal) -> tuple | None:
    """Where a series saves already: a folder it has, whoever saved it, is never swapped for another."""
    return store.save_folder(source, series_id, ownership_service.user_id(principal)) or _own_folder(
        source, series_id, saved_comics_service.list_series(None), principal)


def _folder_plan(source: str, series_id: str, new_source: str, new_series_id: str, principal) -> tuple:
    """("adopt" | "separate" | "none", the folder to adopt)."""
    if not require_source(new_source)().supports("get_pages"):
        return "none", None
    _refuse_without_save_folder()
    folder = _own_folder(source, series_id, saved_comics_service.list_series(principal), principal)
    if folder is None:
        return "none", None
    if _current_folder(new_source, new_series_id, principal) not in (None, folder):
        return "separate", None
    return "adopt", folder


# ---------------------------------------------------------------------------
# Comparing
# ---------------------------------------------------------------------------

def _compare(old_titles: list, new_titles: list) -> dict:
    pairs, old_only, new_only = chapter_order.match_chapters(old_titles, new_titles)
    ratio = len(pairs) / len(old_titles) if old_titles else 0.0
    return {"pairs": pairs, "old_only": old_only, "new_only": new_only, "ratio": ratio,
            "ambiguous": chapter_order.ambiguous_count(old_titles, new_titles)}


def match_titles(old: list, new: list, principal=None) -> dict:
    """Two lists of chapter titles paired like a move pairs them, for a list only the caller has."""
    if sum(map(len, old + new)) > MATCH_MAX_CHARS:
        raise InvalidInputError("These chapter lists are too long to compare.")
    _match_rate.hit(str(ownership_service.user_id(principal)))
    pairs, old_only, new_only = chapter_order.match_chapters(old, new)
    return {"pairs": pairs, "old_only": old_only, "new_only": new_only}


def _warnings(match: dict, old_count: int, save_folder: str, waiting: int = 0) -> list:
    out = []
    if old_count and match["ratio"] < ANNOUNCE_MIN_MATCH:
        out.append(f"Only {len(match['pairs'])} of {old_count} chapters match. Check that this is the same series.")
    if match["ambiguous"]:
        out.append(f"{match['ambiguous']} chapters share their number with another chapter, "
                   "so they were not matched.")
    if waiting:
        out.append(f"{waiting} matched chapters were not imported or saved yet, "
                   "so the next check announces them.")
    if save_folder == "separate":
        out.append("The new source already has a folder of saved chapters, so the saved chapters "
                   "stay in two folders.")
    return out


def _move_plan(source: str, series_id: str, new_source: str, new_series_id: str, principal) -> dict:
    """Validates a move and works out what it would do."""
    row = movable_row(source, series_id, principal)
    require_source(new_source)
    require_not_extension_only(new_source)
    if (source, series_id) == (new_source, new_series_id):
        raise InvalidInputError("Pick a different series to move to.")
    if any(r["source"] == new_source and r["series_id"] == new_series_id
           for r in store.list_tracked_series()):
        raise ConflictError("That series is already tracked.", details={"reason": "ALREADY_TRACKED"})
    drama_id = row.get("drama_id")
    drama = db.get_drama(drama_id) if drama_id is not None else None
    if drama is not None:
        check_media(new_source, drama)
    info, new_chapters = _open_series(new_source, new_series_id, principal, whole=True)
    with store.connect() as conn:
        imported, held = store.chapters_waiting(conn, source, series_id, drama_id if drama else None)
    # Chapters imported before the series was tracked may have no stored title; they
    # can't be matched, so they stay listed as only on the old source.
    known = store.known_chapters(source, series_id)
    old = one_per_chapter(source, known, imported)
    old += [{"chapter_id": cid, "title": ""} for cid in sorted(imported - {c["chapter_id"] for c in known})]
    match = _compare([c["title"] or "" for c in old], [c.get("title") or "" for c in new_chapters])
    # A matched chapter still owed a retry or CBZ save is not done: the next check announces it.
    done = [(i, j) for i, j in match["pairs"] if old[i]["chapter_id"] not in held]
    waiting = [j for i, j in match["pairs"] if old[i]["chapter_id"] in held]
    save_folder, folder = _folder_plan(source, series_id, new_source, new_series_id, principal)
    saved = lambda i: old[i]["chapter_id"] in imported  # noqa: E731
    title_of = lambda j: new_chapters[j].get("title") or ""  # noqa: E731
    return {
        "drama_id": drama_id if drama else None, "stored_drama_id": drama_id,
        "title": row["title"] if row["title"] and row["title"] != series_id
        else info.get("title") or new_series_id,
        "url": safe_url(info.get("url")), "folder": folder,
        "matched": [(old[i]["chapter_id"], str(new_chapters[j]["chapter_id"]), title_of(j))
                    for i, j in match["pairs"]],
        "new_only": [(str(new_chapters[j]["chapter_id"]), title_of(j)) for j in match["new_only"]],
        "preview": {
            "source": new_source, "series_id": new_series_id, "drama_id": drama_id if drama else None,
            "matched": [{"title": title_of(j), "saved": saved(i)} for i, j in done],
            "only_old": [{"title": old[i]["title"] or old[i]["chapter_id"], "saved": saved(i)}
                         for i in match["old_only"]],
            "new": [{"title": title_of(j)} for j in sorted(match["new_only"] + waiting)],
            "match_ratio": match["ratio"], "ambiguous": match["ambiguous"],
            "mark_new_seen_default": (match["ratio"] < ANNOUNCE_MIN_MATCH
                                      or len(match["new_only"]) > ANNOUNCE_MAX_NEW),
            "save_folder": save_folder, "warnings": _warnings(match, len(old), save_folder, len(waiting)),
        },
    }


# ---------------------------------------------------------------------------
# A tracked series
# ---------------------------------------------------------------------------

def preview_move(source: str, series_id: str, new_source: str, new_series_id: str,
                 principal=None) -> dict:
    """Which chapters of a tracked series match the open series on another
    source: `matched` (kept as they are), `only_old` (stay saved, no longer
    listed by the site) and `new` (what the next check would announce unless they are marked
    as seen)."""
    return scrub_any(_move_plan(source, clean_series_id(series_id), new_source,
                                clean_series_id(new_series_id), principal)["preview"])


def move_tracked(source: str, series_id: str, new_source: str, new_series_id: str,
                 principal=None, mark_new_seen: bool = False) -> dict:
    """Points a tracked series at the open series on another source, keeping its
    title, saved chapters and translated pages: no chapter, page or import record
    is deleted or overwritten. `mark_new_seen`: chapters only the new source lists count as
    already seen instead of being announced. Refused (409) while a check, a save or the title's
    import is running. A failure changes nothing (one transaction)."""
    series_id, new_series_id = clean_series_id(series_id), clean_series_id(new_series_id)
    # Before planning too: a check or save ending in between would leave the plan out of date.
    _refuse_while_busy(None)
    plan = _move_plan(source, series_id, new_source, new_series_id, principal)
    _refuse_while_busy(plan["drama_id"])
    moved = store.move_tracked_series(
        source, series_id, new_source, new_series_id, plan["title"], plan["url"], plan["matched"],
        plan["stored_drama_id"], chapter_check_service.CYCLE_LEASE_SECONDS,
        keep_link=plan["drama_id"] is not None, seen=plan["new_only"] if mark_new_seen else (),
        folder=plan["folder"], by_user_id=ownership_service.user_id(principal))
    if moved == "busy":
        raise ConflictError(_BUSY)
    if moved == "changed":
        raise ConflictError("The title this series feeds changed. Compare the chapters again.")
    if moved == "taken":
        raise ConflictError("That series is already tracked.", details={"reason": "ALREADY_TRACKED"})
    if isinstance(moved, str):
        raise NotFoundError("That series isn't tracked.")
    return {"tracked": list_tracked(principal), "migration_id": moved,
            "pairs": [{"old_chapter_id": o, "new_chapter_id": n} for o, n, _ in plan["matched"]]}


# ---------------------------------------------------------------------------
# A saved series
# ---------------------------------------------------------------------------

def _saved_plan(source_dir: str, series_dir: str, new_source: str, new_series_id: str,
                principal) -> dict:
    _refuse_without_save_folder()
    folder, saved = saved_series(source_dir, series_dir, principal)
    if not require_source(new_source)().supports("get_pages"):
        raise UnsupportedOperationError("Only comic sources can save chapters as CBZ files.",
                                        details={"reason": "NOT_SUPPORTED"})
    require_not_extension_only(new_source)
    current = _current_folder(new_source, new_series_id, principal)
    if current == folder:
        raise InvalidInputError("That series already saves into this folder.")
    info, new_chapters = _open_series(new_source, new_series_id, principal)
    old = [c["title"] for c in saved]
    match = _compare(old, as_saved_titles(new_chapters))
    save_folder = "separate" if current else "adopt"
    title_of = lambda j: new_chapters[j].get("title") or ""  # noqa: E731
    return {
        "folder": folder, "title": info.get("title") or new_series_id,
        "preview": {
            "source": new_source, "series_id": new_series_id, "drama_id": None,
            "matched": [{"title": title_of(j), "saved": True} for _, j in match["pairs"]],
            "only_old": [{"title": old[i], "saved": True} for i in match["old_only"]],
            "new": [{"title": title_of(j)} for j in match["new_only"]],
            "match_ratio": match["ratio"], "ambiguous": match["ambiguous"],
            # Nothing is announced for a folder: only a tracked series has notices.
            "mark_new_seen_default": False,
            "save_folder": save_folder, "warnings": _warnings(match, len(old), save_folder),
        },
    }


def preview_saved_move(source_dir: str, series_dir: str, new_source: str, new_series_id: str,
                       principal=None) -> dict:
    """Which chapters of a saved folder the open series on a source also lists."""
    return scrub_any(_saved_plan(source_dir, series_dir, new_source, clean_series_id(new_series_id),
                                 principal)["preview"])


def move_saved(source_dir: str, series_dir: str, new_source: str, new_series_id: str,
               principal=None) -> dict:
    """From now on the open series saves into this folder, so only the chapters it lacks are
    downloaded. Downloads and renames nothing. 409 when that series already has its own folder."""
    new_series_id = clean_series_id(new_series_id)
    _refuse_while_busy(None)
    plan = _saved_plan(source_dir, series_dir, new_source, new_series_id, principal)
    _refuse_while_busy(None)
    moved = "taken" if plan["preview"]["save_folder"] == "separate" else store.record_saved_move(
        plan["folder"], new_source, new_series_id, plan["title"], ownership_service.user_id(principal))
    if isinstance(moved, str):
        raise ConflictError("The new source already has its own folder of saved chapters.",
                            details={"reason": "ALREADY_SAVED"})
    return {"tracked": list_tracked(principal), "migration_id": moved, "pairs": []}


# ---------------------------------------------------------------------------
# The list of moves, and undo
# ---------------------------------------------------------------------------

def _seen_by(principal, writing: bool):
    """A test for the recorded moves the principal may see (`writing`: may undo). A tracked
    move goes with the series as it is tracked now. A saved one is its maker's (or the PC owner's):
    it sets only where the maker's own chapters go, even when others can read the folder."""
    keys = visible_tracked_keys(principal, writing)
    folders = set() if ownership_service.guest_view(principal) else {
        (s["source"], s["series"]) for s in saved_comics_service.list_series(principal)}
    anyones, me = ownership_service.may_override(principal), ownership_service.user_id(principal)

    def test(move) -> bool:
        old, new = (move["old_source"], move["old_series_id"]), (move["new_source"], move["new_series_id"])
        if move["kind"] == "saved":
            return old in folders and (anyones or move["moved_by_user_id"] == me)
        return keys is None or (old if move["undone_at"] is not None else new) in keys
    return test


def _refuse_undo(move, principal) -> None:
    """The refusals an undo shares with a move. The store checks the rest in its transaction."""
    if move["kind"] == "tracked":
        key = (move["new_source"], move["new_series_id"])
        require_link_editable(*key, principal)
        _refuse_if_others_track(*key, principal, "undo its move")
        # The undone series keeps today's link and switches, so today's row decides.
        row = next((r for r in store.list_tracked_series() if (r["source"], r["series_id"]) == key), None)
        if row is not None:
            _refuse_with_owner_sign_in(row, principal, "undo its move")
    if move["undo_refused"]:
        raise ConflictError(_UNDO_REFUSED[move["undo_refused"]],
                            details={"reason": move["undo_refused"].upper()})


_UNDO_REFUSED = {
    "undone": "This move was already undone.",
    "expired": "This move can't be undone any more.",
    "again": "This series was moved again since. Undo the later move first.",
    "gone": "This series isn't tracked or saved there any more, so its move can't be undone.",
    "changed": "This series feeds another title now, so its move can't be undone.",
    "taken": "The old series is tracked again, so its move can't be undone.",
    "busy": _BUSY,
}


def list_migrations(principal=None) -> list:
    """The moves the principal may see, newest first."""
    seen, writable = _seen_by(principal, False), _seen_by(principal, True)

    def can_undo(move) -> bool:
        try:
            _refuse_undo(move, principal)
        except (ConflictError, NotFoundError):
            return False
        return writable(move)
    return [{"id": m["id"], "kind": m["kind"], "title": scrub(m["title"]), "old_source": scrub(m["old_source"]),
             "old_series_id": m["old_series_id"], "new_source": scrub(m["new_source"]),
             "new_series_id": m["new_series_id"], "moved_at": m["moved_at"], "can_undo": can_undo(m)}
            for m in store.list_moves() if seen(m)]


def undo_move(migration_id: int, principal=None) -> list:
    """Puts a move back: the old series is tracked again as it was, or the folder is let go.
    Chapters saved or imported from the new source since stay. 404 for a move the principal may
    not undo; 409 when it can't be undone or something is running."""
    move = next((m for m in store.list_moves() if m["id"] == migration_id), None)
    if move is None or not _seen_by(principal, True)(move):
        raise NotFoundError("No such move.")
    _refuse_undo(move, principal)
    _refuse_while_busy(move["drama_id"])
    refused = store.undo_move(migration_id, chapter_check_service.CYCLE_LEASE_SECONDS)
    if refused == "missing":
        raise NotFoundError("No such move.")
    if refused:
        raise ConflictError(_UNDO_REFUSED[refused], details={"reason": refused.upper()})
    return list_tracked(principal)
