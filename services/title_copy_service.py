"""services/title_copy_service.py -- Copies a title (row, media files, lines, speakers, comic pages) into an independent test copy."""

import contextlib
import logging
import os
import shutil

import db
from novel import novel_text
from services import drama_service, ownership_service
from services.drama_restore_service import renumber_line_files
from lib.errors import ConflictError, ForbiddenError, ServiceError

log = logging.getLogger(__name__)

COPY_TAG = "Test copy"
# Not carried over: identity and timestamps are new; links back to the
# original would let the extension or a sync treat the copy as the same title.
_NOT_COPIED = ("id", "created_at", "updated_at", "notion_page_id", "source_url",
               "source_url_full", "episode_number", "last_translate_errors",
               "owner_user_id", "is_private", "series_id", "media_hash")
# Per-title tables copied row for row. Line ids are new, so tables that point
# at a line id (notes, emotions, reading history) are left out, except
# line_provenance, which _copy_provenance copies through the line id map.
_CHILD_TABLES = ("lines", "characters", "pages")
# Written only once the files and rows are in: a series title with media and
# no lines is what series auto-run queues paid runs on. The series itself is
# set at create, so a copy in a private series is never visible outside it.
_SET_WHEN_COMPLETE = ("audio_filename", "source_video_filename")


def _columns(conn, table: str) -> list:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _folder_bytes(folder: str) -> int:
    return sum(os.path.getsize(os.path.join(root, f)) for root, _, files in os.walk(folder)
               for f in files if os.path.isfile(os.path.join(root, f)))


def _copy_name(source: dict) -> str:
    return f"{source.get('title_en') or source.get('title_zh') or 'Untitled'} (copy)"


def _tags(source: dict) -> str:
    tags = [t.strip() for t in (source.get("custom_tags") or "").split(",") if t.strip()]
    if COPY_TAG.lower() not in (t.lower() for t in tags):
        tags.append(COPY_TAG)
    return ", ".join(tags)


def _series_for_copy(principal, source: dict, owner_user_id):
    """Keeps the original's series (so the glossary applies) unless the
    caller may not file a title there."""
    series_id = source.get("series_id")
    if series_id is None:
        return None
    try:
        ownership_service.check_series_assignment(principal, series_id, owner_user_id)
    except ServiceError:
        return None
    return series_id


def _copy_rows(conn, source_id: int, new_id: int) -> None:
    for table in _CHILD_TABLES:
        cols = [c for c in _columns(conn, table) if c not in ("id", "drama_id")]
        names = ", ".join(cols)
        conn.execute(f"INSERT INTO {table} (drama_id, {names}) "
                     f"SELECT ?, {names} FROM {table} WHERE drama_id = ? ORDER BY id",
                     (new_id, source_id))
    _copy_bubbles(conn, source_id, new_id)


def _copy_bubbles(conn, source_id: int, new_id: int) -> None:
    """Bubbles hang off page ids, which are new in the copy, so each old page
    is paired with its new one by position (both lists are ordered by id)."""
    old_pages = [r[0] for r in conn.execute("SELECT id FROM pages WHERE drama_id = ? ORDER BY id", (source_id,))]
    new_pages = [r[0] for r in conn.execute("SELECT id FROM pages WHERE drama_id = ? ORDER BY id", (new_id,))]
    cols = [c for c in _columns(conn, "bubbles") if c not in ("id", "page_id")]
    names = ", ".join(cols)
    for old, new in zip(old_pages, new_pages):
        conn.execute(f"INSERT INTO bubbles (page_id, {names}) "
                     f"SELECT ?, {names} FROM bubbles WHERE page_id = ? ORDER BY id", (new, old))


def _line_map(conn, source_id: int, new_id: int) -> dict:
    """{line id of the original: of the copy}; the copy's were inserted in id order."""
    old, new = ([r[0] for r in conn.execute("SELECT id FROM lines WHERE drama_id = ? ORDER BY id", (d,))]
                for d in (source_id, new_id))
    return dict(zip(old, new))


def _copy_provenance(conn, source_id: int, new_id: int, line_map: dict) -> None:
    """The copy's English is the original's, so it keeps what made it: without it a novel
    started on the translator prompt would switch engine and prompt on its next run."""
    cols = [c for c in _columns(conn, "line_provenance") if c not in ("drama_id", "line_id")]
    names = ", ".join(cols)
    conn.executemany(f"INSERT INTO line_provenance (drama_id, line_id, {names}) "
                     f"SELECT ?, ?, {names} FROM line_provenance WHERE drama_id = ? AND line_id = ?",
                     [(new_id, new, source_id, old) for old, new in line_map.items()])


def _link_own_glossary(source_id: int, new_id: int, owner_user_id) -> None:
    """The copy translates with the terms the original keeps of its own, unless they are another
    person's: the link would show them everything added there later."""
    own = db.get_title_glossary_series(source_id)
    if own is not None and (db.get_item_ownership("series", own) or {}).get("owner_user_id", -1) == owner_user_id:
        db.link_title_glossary(new_id, own)


def _copy_folder(source_id: int, new_id: int) -> None:
    src = os.path.join(db.DRAMAS_DIR, str(source_id))
    if not os.path.isdir(src):
        return
    free = shutil.disk_usage(db.DRAMAS_DIR).free
    if _folder_bytes(src) * 1.1 > free:
        raise ConflictError("Not enough free disk space to copy this title's files.")
    # Real copies, never hard links: a tool that rewrites a file in place
    # would otherwise change the original through the copy.
    shutil.copytree(src, os.path.join(db.DRAMAS_DIR, str(new_id)), dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(novel_text.CHAPTER_MOVE_JOURNAL_FILENAME,
                                                  novel_text.CHAPTER_MOVE_LOCK_FILENAME))


def duplicate_title(source_id: int, principal=None) -> dict:
    """Makes "<name> (copy)" tagged "Test copy" with its own copy of the
    original's files, lines, speakers and pages, in the original's series.
    Refused while a job is running on the original. The copy starts with no
    jobs, and the original is only read. On any failure the copy is removed."""
    # Copies the whole folder inside the request and a member can't delete the copy
    # (it has no creator), so a member can't start one.
    if principal is not None and not principal.get("is_admin"):
        raise ForbiddenError("Copying a title is for admins.")
    ownership_service.require_visible(principal, "drama", source_id)
    if drama_service.job_running_for_drama(source_id):
        raise ConflictError("A job is running on this title. Wait for it to finish, "
                            "then copy it.")
    owned = ownership_service.new_item_defaults(principal)
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM dramas WHERE id = ?", (source_id,)).fetchone()
    source = dict(row)
    fields = {k: v for k, v in source.items() if k not in _NOT_COPIED}
    fields.update(owned, title_en=_copy_name(source), custom_tags=_tags(source))
    series_id = _series_for_copy(principal, source, owned["owner_user_id"])
    if series_id is not None:
        fields["series_id"] = series_id
    finish = {k: fields.pop(k, None) for k in _SET_WHEN_COMPLETE}
    try:
        new_id = db.create_drama(**fields)
    except db.DramaFolderConflict as exc:
        raise ConflictError(str(exc)) from None
    try:
        _copy_folder(source_id, new_id)
        with contextlib.closing(db.get_conn()) as conn:
            _copy_rows(conn, source_id, new_id)
            line_map = _line_map(conn, source_id, new_id)
            _copy_provenance(conn, source_id, new_id, line_map)
            conn.commit()
        renumber_line_files(os.path.join(db.DRAMAS_DIR, str(new_id)), line_map)
        _link_own_glossary(source_id, new_id, owned["owner_user_id"])
        db.update_drama(new_id, **finish)
    except Exception:
        db.delete_drama(new_id)
        raise
    from services import library_service
    return library_service.get_library_drama(new_id)
