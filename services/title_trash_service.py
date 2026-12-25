"""services/title_trash_service.py -- a whole title in Trash: its rows are saved inside its folder,
the folder moves to the data folder's Trash and the title leaves the library. Restoring that Trash
entry brings the title back."""
import contextlib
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
from services import drama_service, keep_original_service, language_pack_service, vdb_names_service
from services.auto_backup_files import ro_uri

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
            conn.commit()
        finally:
            conn.rollback()
            conn.execute("DETACH DATABASE saved")


def move_to_trash(drama_id: int) -> None:
    """Raises, and the title stays, while anything runs or when its folder can't go to Trash: a file
    in it is open, it holds a link, or `dramas` is on another drive."""
    with hold._changing("Moving a title to Trash"), drama_service.uploads_held(drama_id):
        drama = db.get_drama(drama_id)
        if drama is None:
            raise NotFoundError("Title not found.")
        data_folder = os.path.dirname(os.path.abspath(db.LIBRARY_DIR))
        parts, real, item = dus._inspect_for_change(
            "/".join(guard.split_rel(os.path.relpath(db.drama_dir(drama_id), data_folder))), "moving it")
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


def _live_is_another(src, drama_id: int) -> bool:
    live = db.get_drama(drama_id)
    if live is None:
        return False
    saved = src.execute("SELECT created_at FROM dramas WHERE id = ?", (drama_id,)).fetchone()
    return saved is None or saved[0] != live.get("created_at")


def restore_refusal(folder: str, parts) -> str | None:
    """Why the title saved in `folder` can't come back, or None. Ids repeat after a whole-library
    restore, so another title may now have this one's."""
    drama_id = _drama_id(parts)
    if drama_id is None:
        return None
    try:
        with _saved_rows(folder) as src:
            if src is not None and _live_is_another(src, drama_id):
                return "Another title now uses this title's place in the library, so it can't be restored."
    except sqlite3.Error:
        return "The saved record of this title can't be read, so it can't be restored."
    return None


def bring_back(folder: str, parts) -> None:
    """The second half of restoring from Trash, once the folder is in its old place."""
    drama_id = _drama_id(parts)
    if drama_id is None:
        return
    try:
        with _saved_rows(folder) as src:
            if src is None:
                return
            if db.get_drama(drama_id) is None:
                _insert_rows(src, drama_id, folder)
    except (sqlite3.Error, ServiceError, OSError):
        raise ConflictError("The title could not be put back in the library, so it stays in Trash.",
                            details={"reason": "cannot_restore"}) from None
    with contextlib.suppress(OSError):
        os.remove(os.path.join(folder, ROWS_FILENAME))


def _insert_rows(src, drama_id: int, folder: str) -> None:
    with contextlib.closing(db.get_conn()) as dst:
        dst.execute("BEGIN IMMEDIATE")
        accounts = {r[0]: r[0] for r in dst.execute("SELECT id FROM users")}
        # media_dir: lines come back with new ids, which the title's own files name.
        restore.copy_drama(src, dst, drama_id, drama_id, None, owners=accounts, media_dir=folder)
        restore._take_back_edit_log(dst, drama_id, drama_id)
        for key in _title_setting_keys(drama_id):
            for row in restore.table_rows(src, "app_settings", "key = ?", (key,)):
                dst.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)", (key, row["value"]))
        dst.commit()
