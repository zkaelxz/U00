"""services/title_trash_service.py -- a whole title in Trash: its rows are saved inside its folder,
the folder moves to the data folder's Trash and the title leaves the library. Restoring that Trash
entry brings the title back."""
import contextlib
import logging
import os
import sqlite3

import db
from db.migrations import HARDSUB_INTERVAL_MARKER
from lib.errors import ConflictError, InvalidInputError, NotFoundError, ServiceError
from lib.safe_paths import plain_file_in
# Before the disk_usage modules: imported the other way round, they and the restore modules form a cycle.
from services import drama_restore_service as restore
from services import disk_usage_guard as guard
from services import disk_usage_hold as hold
from services import disk_usage_service as dus
from services import disk_usage_trash_store as store
from services import drama_service, keep_original_service, language_pack_service, library_restore_sql, vdb_names_service
from services.auto_backup_files import ro_uri

log = logging.getLogger(__name__)

# Not named like a database, or Trash would refuse the folder as holding one.
ROWS_FILENAME = "title.rows"
_MAX_TITLE_CHARS = 200      # the manifest that carries it is size-capped


def _title_setting_keys(drama_id: int) -> tuple:
    return (language_pack_service._TITLE_KEY.format(drama_id), vdb_names_service._TITLE_KEY.format(drama_id))


def _save_rows(drama_id: int, path: str) -> None:
    """Everything restore.copy_drama reads, plus the title's own settings."""
    series = ("(SELECT series_id FROM main.dramas WHERE id = :id "
              "UNION SELECT series_id FROM main.title_glossary_series WHERE drama_id = :id)")
    pack, vdb = _title_setting_keys(drama_id)
    wanted = [("dramas", "id = :id"), ("title_glossary_series", "drama_id = :id"),
              *((t, "drama_id = :id") for t in restore.CHILD_TABLES),
              ("bubbles", "page_id IN (SELECT id FROM main.pages WHERE drama_id = :id)"),
              ("series", f"id IN {series}"),
              *((t, f"series_id IN {series}") for t in restore.SERIES_CHILDREN),
              ("line_provenance", "drama_id = :id"),
              ("profiles", "user_id IS NOT NULL"),
              ("app_settings", "key IN (:pack, :vdb, :marker)")]
    values = {"id": drama_id, "pack": pack, "vdb": vdb, "marker": HARDSUB_INTERVAL_MARKER}
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("ATTACH DATABASE ? AS saved", (path,))
        try:
            for table, where in wanted:
                if restore.has_table(conn, table):
                    conn.execute(f'CREATE TABLE saved."{table}" AS SELECT * FROM main."{table}" WHERE {where}',
                                 values)
            # Ids alone can name another person after a whole-library restore; no other account field is kept.
            conn.execute("CREATE TABLE saved.users AS SELECT id, email, google_sub FROM main.users")
            conn.commit()
        finally:
            conn.rollback()
            conn.execute("DETACH DATABASE saved")


def _rel_parts(path: str) -> list:
    return guard.split_rel(os.path.relpath(path, os.path.dirname(os.path.abspath(db.LIBRARY_DIR))))


def _already_in_trash(drama: dict) -> bool:
    """Whether a stop between the folder move and the row delete left this title in Trash already.
    Moving what is left again would make a second entry with no media in it."""
    folder = os.path.join(db.DRAMAS_DIR, str(drama["id"]))
    trash = store._trash_root()
    if trash is None or (os.path.isdir(folder) and os.listdir(folder)):
        return False
    for _trash_id, entry in store._trash_entries(trash):
        manifest = store._read_manifest(entry)
        if not manifest or "title" not in manifest or manifest["parts"] != _rel_parts(folder):
            continue
        with _saved_rows(os.path.join(entry, store.TRASH_PAYLOAD)) as src:
            if src is not None and _saved_created_at(src, drama["id"]) == drama.get("created_at"):
                return True
    return False


def move_to_trash(drama_id: int) -> None:
    """Raises, and the title stays, while anything runs or when its folder can't go to Trash: a file
    in it is open, it holds a link, or `dramas` is on another drive."""
    with hold._changing("Moving a title to Trash"), drama_service.uploads_held(drama_id):
        drama = db.get_drama(drama_id)
        if drama is None:
            raise NotFoundError("Title not found.")
        if _already_in_trash(drama):
            drama_service.hard_delete_drama(drama_id)
            return
        parts, real, item = dus._inspect_for_change("/".join(_rel_parts(db.drama_dir(drama_id))), "moving it")
        if item["contains_link"]:
            # Restore refuses an entry with a link in it.
            raise InvalidInputError(dus.LINK_INSIDE)
        item["title"] = (drama.get("title_en") or drama.get("title_zh") or f"Title {drama_id}")[:_MAX_TITLE_CHARS]
        owner = db.get_item_ownership("drama", drama_id) or {}
        item["private"] = bool(owner.get("is_private") or owner.get("series_is_private"))
        item["kept"] = keep_original_service.is_pinned(drama)
        rows = os.path.join(real, ROWS_FILENAME)
        try:
            _save_rows(drama_id, rows)
            trash_id = store._move_to_trash(parts, real, item)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(rows)
            raise
        try:
            drama_service.hard_delete_drama(drama_id)
        except BaseException:
            # With the row already gone, the Trash entry is the only copy and stays as it is.
            if db.get_drama(drama_id) is not None:
                entry = store._entry_path(trash_id, store._trash_root() or "")
                store._rename_no_overwrite(os.path.join(entry, store.TRASH_PAYLOAD), real, "folder")
                store._drop_entry_shell(entry)
                with contextlib.suppress(OSError):
                    os.remove(rows)
            raise


def _drama_id(parts) -> int | None:
    return int(parts[2]) if len(parts) == 3 and parts[1].lower() == "dramas" and parts[2].isdigit() else None


@contextlib.contextmanager
def _saved_rows(folder: str):
    rows = plain_file_in(folder, ROWS_FILENAME)
    if not rows or not os.path.isfile(rows):
        yield None
        return
    with contextlib.closing(sqlite3.connect(ro_uri(rows), uri=True)) as src:
        src.execute("PRAGMA trusted_schema = OFF")
        yield src


def _saved_created_at(src, drama_id: int):
    saved = src.execute("SELECT created_at FROM dramas WHERE id = ?", (drama_id,)).fetchone()
    return saved[0] if saved else None


def restore_refusal(folder: str, parts) -> str | None:
    """Why the title saved in `folder` can't come back, or None. Ids repeat after a whole-library
    restore, so another title may now have this one's."""
    drama_id = _drama_id(parts)
    if drama_id is None:
        return None
    try:
        with _saved_rows(folder) as src:
            live = db.get_drama(drama_id)
            if src is not None and live is not None and _saved_created_at(src, drama_id) != live.get("created_at"):
                return "Another title now uses this title's place in the library, so it can't be restored."
    except sqlite3.Error:
        return "The saved record of this title can't be read, so it can't be restored."
    return None


def put_rows_back(folder: str, parts, line_map: dict) -> bool:
    """Restore's first half, while the folder is still in Trash, so a stop at any point leaves an
    entry that can be restored again. True when the rows were added here."""
    drama_id = _drama_id(parts)
    if drama_id is None:
        return False
    try:
        with _saved_rows(folder) as src:
            if src is None or db.get_drama(drama_id) is not None:
                return False
            _insert_rows(src, drama_id, line_map)
            return True
    except (sqlite3.Error, ServiceError, OSError):
        raise ConflictError("The title could not be put back in the library, so it stays in Trash.",
                            details={"reason": "cannot_restore"}) from None


def take_rows_out(parts, folder: str) -> None:
    """Undoes put_rows_back when the folder could not be moved. A folder that has since gained
    content keeps its row: deleting the title would take that content with it."""
    drama_id = _drama_id(parts)
    if drama_id is not None and not (os.path.lexists(folder) and os.listdir(folder)):
        db.delete_drama(drama_id)


def finish_restore(folder: str, line_map: dict) -> None:
    """Restore's last half, once the folder is in its old place. The title is back by now, so a
    file that can't be tidied is logged, not an error."""
    try:
        if line_map:
            # Lines come back with new ids, which some of the title's own files name.
            restore.renumber_line_files(folder, line_map)
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(folder, ROWS_FILENAME))
    except OSError:
        log.warning("A restored title's files could not all be updated")


def _insert_rows(src, drama_id: int, line_map: dict) -> None:
    with contextlib.closing(db.get_conn()) as dst:
        dst.execute("BEGIN IMMEDIATE")
        owners = library_restore_sql.owner_map_between(dst, src)
        restore.copy_drama(src, dst, drama_id, drama_id, None, owners=owners, line_map=line_map)
        restore._take_back_edit_log(dst, drama_id, drama_id)
        for row in restore.table_rows(src, "line_provenance", "drama_id = ?", (drama_id,)):
            if row["line_id"] in line_map:
                row["line_id"] = line_map[row["line_id"]]
                restore._insert(dst, "line_provenance", row, restore.columns(dst, "line_provenance"))
        for key in _title_setting_keys(drama_id):
            for row in restore.table_rows(src, "app_settings", "key = ?", (key,)):
                dst.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)", (key, row["value"]))
        dst.commit()
