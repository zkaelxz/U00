"""services/title_trash_service.py -- a whole title in Trash: its rows are saved beside its files, its folder
moves to Trash and the title leaves the library. Restoring that folder brings the title back."""
import contextlib
import os
import sqlite3

import db
from lib.errors import ServiceError
from lib.safe_paths import plain_file_in
from services import disk_usage_guard as guard
from services import disk_usage_hold as hold
from services import disk_usage_service as dus
from services import disk_usage_trash_store as store
from services import drama_restore_service, drama_service
from services.auto_backup_files import ro_uri

# Not named like a database, or Trash would refuse the folder ("Holds database or key files").
ROWS_FILENAME = "title.rows"


def _save_rows(drama_id: int, path: str) -> None:
    wanted = [("dramas", "id = ?"), *((t, "drama_id = ?") for t in drama_restore_service.CHILD_TABLES)]
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("ATTACH DATABASE ? AS saved", (path,))
        for table, where in wanted:
            if drama_restore_service.has_table(conn, table):
                conn.execute(f'CREATE TABLE saved."{table}" AS SELECT * FROM main."{table}" WHERE {where}', (drama_id,))
        conn.commit()


def move_to_trash(drama_id: int) -> None:
    """Raises (and the title stays) while anything runs, or when its folder can't go to Trash: a file in it is
    open, or `dramas` is a link to another drive."""
    drama = db.get_drama(drama_id) or {}
    data_folder = os.path.dirname(os.path.abspath(db.LIBRARY_DIR))
    with hold._changing("Moving a title to Trash"):
        parts, real, item = dus._inspect_for_change(
            "/".join(guard.split_rel(os.path.relpath(db.drama_dir(drama_id), data_folder))), "moving it")
        item["title"] = drama.get("title_en") or drama.get("title_zh") or f"Title {drama_id}"
        item["private"] = bool(drama.get("is_private"))
        rows = os.path.join(real, ROWS_FILENAME)
        try:
            _save_rows(drama_id, rows)
            store._move_to_trash(parts, real, item)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(rows)
            raise
        drama_service.hard_delete_drama(drama_id)


def bring_back(parts) -> None:
    """The second half of restoring from Trash, once the folder is in its old place."""
    if len(parts) != 3 or parts[1].lower() != "dramas" or not parts[2].isdigit():
        return
    drama_id = int(parts[2])
    rows = plain_file_in(os.path.join(db.DRAMAS_DIR, parts[2]), ROWS_FILENAME)
    if not rows or not os.path.isfile(rows):
        return
    if db.get_drama(drama_id) is None:
        try:
            with contextlib.closing(sqlite3.connect(ro_uri(rows), uri=True)) as src, \
                    contextlib.closing(db.get_conn()) as dst:
                src.execute("PRAGMA trusted_schema = OFF")
                dst.execute("BEGIN IMMEDIATE")
                accounts = {r[0]: r[0] for r in dst.execute("SELECT id FROM users")}
                drama_restore_service.copy_drama(src, dst, drama_id, drama_id, None, owners=accounts)
                dst.commit()
        except sqlite3.Error:
            raise ServiceError("The files are back in the title's folder, but the title could not be put back in "
                               "the library.") from None
    os.remove(rows)
