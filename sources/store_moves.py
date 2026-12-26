"""sources/store_moves.py -- Moving a series to another source: the move, its record and undo, and the folder a moved series saves into.

Import these names from `sources.store`, which re-exports them at its end, like
sources/store_tracking.py.
"""

import contextlib
import json
import time

from sources.store import (chapters_waiting, check_running, connect, delete_series_rows, forget_earlier_arrivals,
                           hide_retry_rows, show_retry_rows, stored_url)

MAX_MOVES = 50   # per account, so one person's moves can't push out another's undo
UNDO_SECONDS = 30 * 24 * 3600
_NO_UNDO = "{}"
_KEPT_BY_UNDO = ("linked_by_user_id", "save_cbz", "save_cbz_by_user_id", "auto_import")


@contextlib.contextmanager
def _write_transaction():
    """BEGIN IMMEDIATE, like claim_check_cycle: nothing can change what the checks read before
    the writes that follow them, and a failure leaves every row as it was."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _tracked(conn, source: str, series_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM tracked_series WHERE source=? AND series_id=?",
                       (source, series_id)).fetchone()
    return dict(row) if row else None


def _insert_tracked(conn, row: dict) -> None:
    """The whole row, whatever columns the table has: a fixed list would silently drop a column
    added after it was written."""
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(tracked_series)") if r["name"] in row]
    conn.execute(f"INSERT INTO tracked_series({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                 [row[c] for c in cols])


def _followers(conn, source: str, series_id: str) -> list:
    return [r["user_id"] for r in conn.execute(
        "SELECT user_id FROM tracked_series_followers WHERE source=? AND series_id=? ORDER BY user_id",
        (source, series_id))]


def _add_followers(conn, source: str, series_id: str, user_ids) -> None:
    conn.executemany("INSERT OR IGNORE INTO tracked_series_followers(source, series_id, user_id) "
                     "VALUES(?, ?, ?)", [(source, series_id, uid) for uid in user_ids])


def _add_known(conn, source: str, series_id: str, chapters) -> None:
    """`chapters` are (chapter_id, title, first_seen)."""
    conn.executemany("INSERT OR IGNORE INTO known_chapters(source, series_id, chapter_id, title, "
                     "first_seen) VALUES(?, ?, ?, ?, ?)", [(source, series_id, *c) for c in chapters])


def save_folder(source: str, series_id: str, user_id: int | None = None) -> tuple | None:
    """(source folder, series folder) names a moved series saves into for one account (None: the
    PC), or None for the series' own. The names come from the database, so check them before
    building a path."""
    with connect() as conn:
        return _save_folder(conn, source, str(series_id), user_id)


def _save_folder(conn, source: str, series_id: str, user_id: int | None) -> tuple | None:
    row = conn.execute("SELECT source_dir, series_dir FROM series_save_folders WHERE source=? "
                       "AND series_id=? AND user_id=?", (source, series_id, user_id or 0)).fetchone()
    return tuple(row) if row else None


def _set_save_folder(conn, source: str, series_id: str, user_id: int | None, folder: tuple) -> bool:
    """False when the account already has one for the series: it is never replaced."""
    return conn.execute("INSERT OR IGNORE INTO series_save_folders(source, series_id, user_id, source_dir, "
                        "series_dir) VALUES(?, ?, ?, ?, ?)",
                        (source, series_id, user_id or 0, *folder)).rowcount == 1


def _record(conn, kind: str, old: tuple, new: tuple, title: str, by_user_id, snapshot: dict) -> int:
    now = time.time()
    move_id = conn.execute(
        "INSERT INTO series_migrations(kind, old_source, old_series_id, new_source, new_series_id, title, "
        "moved_at, moved_by_user_id, snapshot) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, *old, *new, title, now, by_user_id, json.dumps(snapshot))).lastrowid
    conn.execute("DELETE FROM series_migrations WHERE moved_by_user_id IS ? AND id NOT IN "
                 "(SELECT id FROM series_migrations WHERE moved_by_user_id IS ? ORDER BY id DESC LIMIT ?)",
                 (by_user_id, by_user_id, MAX_MOVES))
    conn.execute("UPDATE series_migrations SET snapshot=? WHERE moved_at < ? AND undone_at IS NULL",
                 (_NO_UNDO, now - UNDO_SECONDS))
    return move_id


def move_tracked_series(source: str, series_id: str, new_source: str, new_series_id: str,
                        title: str, url: str, matched, expected_drama_id,
                        lease_seconds: float, keep_link: bool = True, seen=(),
                        folder: tuple | None = None, by_user_id: int | None = None) -> int | str:
    """Re-points one tracked series at a series on another source in a single write
    transaction. `matched` is (old_chapter_id, new_chapter_id, new_title)
    per chapter both sources list. The drama link, its owner, the followers and the series'
    settings carry over; the old series' import records stay (they are the history). Matched
    chapters the title already has are recorded as known and as imported into the drama; those
    still owed a retry or a CBZ save are left unknown so the next check announces them. `seen`
    is (new_chapter_id, title) of chapters only the new source lists that should count as
    known, not imported. `expected_drama_id` is the link as stored; with `keep_link` False (that
    drama was deleted) the new row is unlinked instead of inheriting the dead id. `folder` is
    the save folder (source, series names) the series keeps using.
    Returns the move's id, or why not: "missing", "taken", "changed" (the drama link is no
    longer the one the plan was made for) or "busy" (a chapter check holds its lease)."""
    now = time.time()
    old_key, new_key = (source, series_id), (new_source, new_series_id)
    with _write_transaction() as conn:
        old = _tracked(conn, *old_key)
        if old is None:
            return "missing"
        if _tracked(conn, *new_key) is not None:
            return "taken"
        if old["drama_id"] != expected_drama_id:
            return "changed"
        if check_running(conn, lease_seconds):
            return "busy"
        drama_id = old["drama_id"] if keep_link else None
        imported, held = chapters_waiting(conn, source, series_id, drama_id)
        done = [m for m in matched if m[0] not in held]
        known = [list(r) for r in conn.execute(
            "SELECT chapter_id, title, first_seen FROM known_chapters WHERE source=? AND series_id=? "
            "ORDER BY first_seen, rowid", old_key)]
        dismissed = [r["id"] for r in conn.execute(
            "SELECT id FROM chapter_notifications WHERE source=? AND series_id=? AND dismissed=0", old_key)]
        last_notice = conn.execute("SELECT COALESCE(MAX(id), 0) FROM chapter_notifications").fetchone()[0]

        forget_earlier_arrivals(conn, *new_key)
        # The check schedule and failure count describe the old site: a series moved off a dead
        # one would otherwise wait out its back-off before the new site is ever checked.
        _insert_tracked(conn, {**old, "source": new_source, "series_id": new_series_id, "title": title,
                               "url": stored_url(url), "drama_id": drama_id, "last_checked": now,
                               "last_check_error": None, "save_pending": "[]",
                               "next_check_at": None, "check_failures": 0})
        _add_followers(conn, *new_key, _followers(conn, *old_key))
        _add_known(conn, *new_key, [(str(n), t, now) for _, n, t in done] + [(str(n), t, now) for n, t in seen])
        # Only the rows this move writes: a chapter imported from the new site earlier has its
        # own record, which an undo must leave.
        new_imported = [str(n) for o, n, _ in done if o in imported and conn.execute(
            "INSERT OR IGNORE INTO imported_chapters(source, series_id, chapter_id, drama_id, imported_at) "
            "VALUES(?, ?, ?, ?, ?)", (*new_key, str(n), drama_id, now)).rowcount == 1]
        new_folder = folder if folder and _set_save_folder(conn, *new_key, by_user_id, folder) else None
        conn.execute("UPDATE chapter_notifications SET dismissed=1 WHERE source=? AND series_id=?", old_key)
        delete_series_rows(conn, *old_key)
        if drama_id is not None:
            hide_retry_rows(conn, *old_key, drama_id)
        return _record(conn, "tracked", old_key, new_key, title, by_user_id, {
            "row": old, "known": known, "dismissed": dismissed, "last_notice": last_notice,
            "drama_id": drama_id, "new_imported": new_imported, "new_folder": new_folder})


def record_saved_move(folder: tuple, new_source: str, new_series_id: str, title: str,
                      by_user_id: int | None = None) -> int | str:
    """Makes a series on a source save into an existing folder. Returns the move's id, or "taken"
    when that series already has a folder set."""
    with _write_transaction() as conn:
        if not _set_save_folder(conn, new_source, new_series_id, by_user_id, folder):
            return "taken"
        return _record(conn, "saved", folder, (new_source, new_series_id), title, by_user_id,
                       {"new_folder": folder})


# The snapshot itself can hold thousands of chapters, so a list reads only what decides an undo.
_MOVES = ("SELECT id, kind, old_source, old_series_id, new_source, new_series_id, title, moved_at, "
          "moved_by_user_id, undone_at, snapshot='{}' AS blank, "
          "json_extract(snapshot, '$.drama_id') AS drama_id FROM series_migrations")


def list_moves() -> list:
    """Every recorded move, newest first, with `undo_refused`: why it can't be undone, or None."""
    with connect() as conn:
        return [{**dict(m), "undo_refused": _undo_refused(conn, m)}
                for m in conn.execute(_MOVES + " ORDER BY id DESC").fetchall()]


def _undo_refused(conn, move) -> str | None:
    """"undone", "expired" (also: its snapshot was dropped), "again" (moved on since), "gone",
    "changed" (feeds another title now) or "taken" (the old series is tracked again)."""
    old, new = (move["old_source"], move["old_series_id"]), (move["new_source"], move["new_series_id"])
    if move["undone_at"] is not None:
        return "undone"
    if move["blank"] or time.time() - move["moved_at"] > UNDO_SECONDS:
        return "expired"
    # A tracked series moves on from its new ids; a saved folder is still the same folder, and
    # each account chooses for itself where it is used.
    if conn.execute("SELECT 1 FROM series_migrations WHERE id > ? AND kind=? AND undone_at IS NULL "
                    "AND old_source=? AND old_series_id=? AND (kind='tracked' OR moved_by_user_id IS ?)",
                    (move["id"], move["kind"], *(old if move["kind"] == "saved" else new),
                     move["moved_by_user_id"])).fetchone():
        return "again"
    if move["kind"] == "saved":
        return None if _save_folder(conn, *new, move["moved_by_user_id"]) == old else "gone"
    row = _tracked(conn, *new)
    if row is None:
        return "gone"
    if row["drama_id"] != move["drama_id"]:
        return "changed"
    return "taken" if _tracked(conn, *old) is not None else None


def undo_move(move_id: int, lease_seconds: float) -> str | None:
    """Puts a move back in one transaction: the old rows as they were, and only what the move
    itself wrote taken away. Chapters imported or saved from the new site since stay, and so do
    all files. None when undone, else "missing", "busy" or a reason from _undo_refused."""
    with _write_transaction() as conn:
        move = conn.execute(_MOVES + " WHERE id=?", (move_id,)).fetchone()
        if move is None:
            return "missing"
        refused = _undo_refused(conn, move) or ("busy" if check_running(conn, lease_seconds) else None)
        if refused:
            return refused
        snapshot = json.loads(conn.execute("SELECT snapshot FROM series_migrations WHERE id=?",
                                           (move_id,)).fetchone()[0])
        left = {}
        if move["kind"] == "tracked":
            # The old site gives these chapters its own ids, so only their titles can tell a later
            # check that the title already has them.
            left = {"drama_id": snapshot["drama_id"], "imported": _imported_since(conn, move, snapshot)}
            _restore_tracked(conn, move, snapshot)
        if snapshot["new_folder"]:
            conn.execute("DELETE FROM series_save_folders WHERE source=? AND series_id=? AND user_id=? "
                         "AND source_dir=? AND series_dir=?",
                         (move["new_source"], move["new_series_id"], move["moved_by_user_id"] or 0,
                          *snapshot["new_folder"]))
        conn.execute("UPDATE series_migrations SET undone_at=?, snapshot=? WHERE id=?",
                     (time.time(), json.dumps(left), move_id))
        return None


def _imported_since(conn, move, snapshot: dict) -> list:
    """Titles of the chapters the linked title got from the new site after the move."""
    own = set(snapshot["new_imported"])
    return [r["title"] for r in conn.execute(
        "SELECT chapter_id, k.title FROM known_chapters k JOIN imported_chapters i "
        "USING(source, series_id, chapter_id) WHERE k.source=? AND k.series_id=? AND i.drama_id=?",
        (move["new_source"], move["new_series_id"], snapshot["drama_id"]))
        if r["title"] and r["chapter_id"] not in own]


def imported_elsewhere(source: str, series_id: str, drama_id: int) -> list:
    """Titles of the chapters a title got from another site: the one this series was moved from, or
    one it was moved to before that move was undone."""
    with connect() as conn:
        moved = conn.execute(
            "SELECT snapshot, old_source, old_series_id FROM series_migrations WHERE kind='tracked' "
            "AND undone_at IS NULL AND new_source=? AND new_series_id=? AND json_extract(snapshot, '$.drama_id')=?",
            (source, series_id, drama_id)).fetchall()
        titles = []
        for m in moved:
            imported, _ = chapters_waiting(conn, m["old_source"], m["old_series_id"], drama_id)
            titles += [title for chapter_id, title, _ in json.loads(m["snapshot"])["known"] if chapter_id in imported]
        undone = conn.execute(
            "SELECT snapshot FROM series_migrations WHERE kind='tracked' AND undone_at IS NOT NULL "
            "AND old_source=? AND old_series_id=? AND json_extract(snapshot, '$.drama_id')=?",
            (source, series_id, drama_id)).fetchall()
    titles += [t for r in undone for t in json.loads(r["snapshot"]).get("imported", [])]
    return list(dict.fromkeys(filter(None, titles)))


def _restore_tracked(conn, move, snapshot: dict) -> None:
    old, new = (move["old_source"], move["old_series_id"]), (move["new_source"], move["new_series_id"])
    # What people chose since the move stays: who tracks the series, its two download switches and
    # whose sign-in and rights they run with. Mixing the old account with today's switches would let
    # a member turn on downloads that run with the PC owner's browser sign-in.
    now_row = _tracked(conn, *new) or {}
    row = {**snapshot["row"], **{c: now_row[c] for c in _KEPT_BY_UNDO}}
    if not row["save_cbz"]:
        row["save_pending"] = "[]"
    followers = _followers(conn, *new)
    delete_series_rows(conn, *new)
    # Only notices since the move: a series moved back to where it was has older ones under the
    # same ids, which undoing the earlier move still needs.
    since = (*new, snapshot["last_notice"])
    conn.execute("DELETE FROM chapter_notification_dismissals WHERE notification_id IN "
                 "(SELECT id FROM chapter_notifications WHERE source=? AND series_id=? AND id > ?)", since)
    conn.execute("DELETE FROM chapter_notifications WHERE source=? AND series_id=? AND id > ?", since)
    conn.executemany("DELETE FROM imported_chapters WHERE source=? AND series_id=? AND chapter_id=? "
                     "AND drama_id=?", [(*new, c, snapshot["drama_id"]) for c in snapshot["new_imported"]])
    _insert_tracked(conn, row)
    if snapshot["drama_id"] is not None:
        show_retry_rows(conn, *old, snapshot["drama_id"])
    _add_followers(conn, *old, followers)
    _add_known(conn, *old, snapshot["known"])
    conn.executemany("UPDATE chapter_notifications SET dismissed=0 WHERE id=? AND source=? AND series_id=?",
                     [(n, *old) for n in snapshot["dismissed"]])


def forget_move_undo(conn) -> None:
    """No recorded move can be undone any more. A snapshot holds title and account ids and the
    series' settings, which mean nothing (or something else) in another library. Rows no move
    could have written (an uploaded backup can hold any) are dropped."""
    conn.execute("DELETE FROM series_migrations WHERE kind NOT IN ('tracked', 'saved') "
                 "OR typeof(moved_at) NOT IN ('real', 'integer')")
    conn.execute("UPDATE series_migrations SET snapshot=?", (_NO_UNDO,))
