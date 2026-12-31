"""sources/store_tracking.py -- Tracked series, known chapters, import retries, check cycles and notifications.

Moved out of sources/store.py to keep it under the size ceiling. Import these
names from `sources.store`, which re-exports them at its end; nothing imports
this module first, because it needs `sources.store` fully defined.
"""

import json
import math
import os
import time

from engine_backends.shared import redact_for_storage
from lib import pid as pid_lib
from sources import chapter_order
from sources.store import connect, stored_key_url, stored_text, stored_url


# ---------------------------------------------------------------------------
# Tracked series, known chapters, notifications
# ---------------------------------------------------------------------------

# The link owner follows the drama link: it changes only when drama_id does,
# so re-tracking the same link (by anyone) keeps whoever made it.
_KEEP_LINK_OWNER = ("linked_by_user_id=CASE WHEN tracked_series.drama_id IS excluded.drama_id "
                    "THEN tracked_series.linked_by_user_id ELSE excluded.linked_by_user_id END")


def track_series(source: str, series_id: str, title: str, url: str = "",
                 drama_id: int | None = None, known_chapters=(), linked_by_user_id: int | None = None,
                 follower_id: int | None = None):
    """Starts tracking a series. The chapters it already has are recorded
    as known, so the first check doesn't announce the whole back catalog
    as "new". `linked_by_user_id`: the user who set the drama link (None =
    auth off / the PC owner); the scheduled check imports only while that
    user can still edit the drama. `follower_id`: who tracks it (default the linker, 0 the PC)."""
    now = time.time()
    with connect() as conn:
        forget_earlier_arrivals(conn, source, series_id)
        conn.execute("INSERT INTO tracked_series(source, series_id, title, url, drama_id, "
                     "last_checked, linked_by_user_id) VALUES(?, ?, ?, ?, ?, ?, ?) "
                     "ON CONFLICT(source, series_id) DO UPDATE SET title=excluded.title, "
                     "url=excluded.url, " + _KEEP_LINK_OWNER + ", drama_id=excluded.drama_id",
                     (source, series_id, title, stored_url(url), drama_id, now, linked_by_user_id))
        conn.execute("INSERT OR IGNORE INTO tracked_series_followers(source, series_id, user_id) "
                     "VALUES(?, ?, ?)", (source, series_id,
                                         follower_id if follower_id is not None else linked_by_user_id or 0))
        conn.executemany("INSERT OR IGNORE INTO known_chapters(source, series_id, chapter_id, title, "
                         "first_seen) VALUES(?, ?, ?, ?, ?)",
                         [(source, series_id, c.chapter_id, c.title, now) for c in known_chapters])


def record_imported(source: str, series_id: str, chapter_id: str, drama_id: int):
    """Records that one chapter was imported into one drama, so a later
    import of the same chapter into the same drama is skipped (the API's
    chapter import; pipeline.run_import_job calls this after each success).
    It leaves the failed-chapter manifest in the same write: a row left behind would
    be hidden from the person, and still count as an interrupted import."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO imported_chapters(source, series_id, chapter_id, "
                     "drama_id, imported_at) VALUES(?, ?, ?, ?, ?)",
                     (source, str(series_id), str(chapter_id), int(drama_id), time.time()))
        _drop_retry_rows(conn, source, series_id, drama_id, [chapter_id])


def imported_chapter_ids(source: str, series_id: str, drama_id: int) -> set:
    with connect() as conn:
        return {r["chapter_id"] for r in conn.execute(
            "SELECT chapter_id FROM imported_chapters WHERE source=? AND series_id=? "
            "AND drama_id=?", (source, str(series_id), int(drama_id)))}


def forget_imported(source: str, series_id: str, drama_id: int, chapter_ids) -> None:
    """Takes record_imported back for chapters whose text is no longer in the drama."""
    with connect() as conn:
        conn.executemany("DELETE FROM imported_chapters WHERE source=? AND series_id=? AND "
                         "drama_id=? AND chapter_id=?",
                         [(source, str(series_id), int(drama_id), str(c)) for c in chapter_ids])


RETRY_STATUSES = ("failed", "not_attempted")
# "partial": the chapter an unexpected error interrupted mid-write -- some of
# its pages or text may be in the drama already, so it is shown (check it
# first) but never part of the automatic retry.
# "needs_ai": the page loaded but the adapter's layout no longer matches; it
# waits for the person to confirm an AI recovery, so it is not retried either.
MANIFEST_STATUSES = RETRY_STATUSES + ("partial", "needs_ai")
# A chapter the site failed to give this many times in a row "keeps failing": it is no longer
# retried along with the others.
KEEPS_FAILING_AFTER = 3
# import_retry's drama_id for a chapter the CBZ auto-save owes, which belongs to no title (ids start at 1).
CBZ_SAVES = 0


def record_import_retry(source: str, series_id: str, drama_id: int, pending, done_ids=(), failures=None):
    """The failed-chapter manifest for one (series, drama). `pending`
    is (chapter_id, title, status, error) per chapter that failed or was not
    attempted (status in MANIFEST_STATUSES; title and error already redacted by
    the caller); `done_ids` are chapters this import imported or skipped,
    which leave the manifest. `failures` is {chapter_id: error kind (health.error_kind)} for the
    `pending` ones the site itself failed to give, each counted as one more try."""
    with connect() as conn:
        _drop_retry_rows(conn, source, series_id, drama_id, done_ids)
        # Only a person asks for a chapter that keeps failing to import.
        _put_retry_rows(conn, source, series_id, drama_id, pending, failures or {}, asked_for=True)


def _drop_retry_rows(conn, source: str, series_id: str, drama_id: int, chapter_ids) -> None:
    conn.executemany("DELETE FROM import_retry WHERE source=? AND series_id=? AND "
                     "drama_id=? AND chapter_id=?",
                     [(source, str(series_id), int(drama_id), str(c)) for c in chapter_ids])


def _put_retry_rows(conn, source: str, series_id: str, drama_id: int, pending, failures: dict,
                    asked_for: bool) -> None:
    """`asked_for`: a person asked for these chapters, so one that kept failing counts from one again.
    An empty title keeps the stored one: a chapter missing from a short list has no title to give."""
    now = time.time()
    key = (source, str(series_id), int(drama_id))
    conn.executemany(
        "INSERT INTO import_retry(source, series_id, drama_id, chapter_id, title, status, "
        "error, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source, series_id, "
        "drama_id, chapter_id) DO UPDATE SET title=COALESCE(NULLIF(excluded.title, ''), import_retry.title), "
        "status=excluded.status, error=excluded.error, updated_at=excluded.updated_at, error_kind=NULL",
        [(*key, str(cid), title or "", status, stored_text(error) or "", now)
         for cid, title, status, error in pending if status in MANIFEST_STATUSES])
    conn.executemany(
        "UPDATE import_retry SET attempts=CASE WHEN ? AND attempts >= ? THEN 1 ELSE attempts + 1 END, "
        "error_kind=?, last_attempt=? WHERE source=? AND series_id=? AND drama_id=? AND chapter_id=?",
        [(asked_for, KEEPS_FAILING_AFTER, kind, now, *key, str(cid)) for cid, kind in failures.items()])


def mark_text_in_flight(source: str, series_id: str, drama_id: int, chapter_id: str,
                        title: str, error: str, text_offset: int):
    """Marks a text chapter "failed" (retryable) before its text is appended,
    with the raw-novel file's length before the append (-1: no file), so a
    retry can find what an interrupted attempt wrote. Title and error
    already redacted by the caller."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO import_retry(source, series_id, drama_id, chapter_id, title, status, "
            "error, updated_at, text_offset) VALUES(?, ?, ?, ?, ?, 'failed', ?, ?, ?) "
            "ON CONFLICT(source, series_id, drama_id, chapter_id) DO UPDATE SET "
            "title=excluded.title, status=excluded.status, error=excluded.error, "
            "updated_at=excluded.updated_at, text_offset=excluded.text_offset",
            (source, str(series_id), int(drama_id), str(chapter_id), title or "", error or "",
             time.time(), int(text_offset)))


def import_text_offset(source: str, series_id: str, drama_id: int, chapter_id: str):
    """The offset mark_text_in_flight recorded for a chapter still in the
    manifest, or None (no row, or a row from a failure before any write)."""
    with connect() as conn:
        row = conn.execute(
            "SELECT text_offset FROM import_retry WHERE source=? AND series_id=? AND "
            "drama_id=? AND chapter_id=?",
            (source, str(series_id), int(drama_id), str(chapter_id))).fetchone()
    return None if row is None else row["text_offset"]


def text_retry_rows(drama_id: int) -> list:
    """{source, updated_at} of the title's text chapters with a retry offset that its import list still
    shows. The offset is a byte position in the raw-novel file, so a rewrite of that file that
    shifts bytes would leave it pointing into the wrong text."""
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT source, updated_at FROM import_retry r WHERE drama_id=? AND text_offset IS NOT NULL "
            f"AND {_LISTED}", (int(drama_id), _MOVED))]


# A status prefix rather than a column: the next attempt's upsert overwrites it, so a chapter that fails
# again is listed again without anything having to clear it.
_MOVED = "moved:"
# Whether a title's import list shows an import_retry row `r`: not once the chapter is imported, nor after its series
# moved to another source, unless it is tracked for the title again.
_LISTED = ("(status NOT LIKE ? || '%' OR EXISTS (SELECT 1 FROM tracked_series t WHERE t.source=r.source "
           "AND t.series_id=r.series_id AND t.drama_id=r.drama_id)) AND NOT EXISTS (SELECT 1 FROM "
           "imported_chapters i WHERE i.source=r.source AND i.series_id=r.series_id AND "
           "i.drama_id=r.drama_id AND i.chapter_id=r.chapter_id)")


def hide_retry_rows(conn, source: str, series_id: str, drama_id: int) -> None:
    """For a series moved to another source: its waiting chapters stay as history, off the title's list. A half-written
    text chapter stays listed: its offset still blocks chapter renames (text_retry_rows)."""
    conn.execute("UPDATE import_retry SET status=? || status WHERE source=? AND series_id=? AND drama_id=? "
                 "AND status NOT LIKE ? || '%' AND text_offset IS NULL", (_MOVED, source, str(series_id), drama_id, _MOVED))


def show_retry_rows(conn, source: str, series_id: str, drama_id: int) -> None:
    conn.execute("UPDATE import_retry SET status=substr(status, ?) WHERE source=? AND series_id=? AND drama_id=? "
                 "AND status LIKE ? || '%'", (len(_MOVED) + 1, source, str(series_id), drama_id, _MOVED))


def _with_tries(row) -> dict:
    """The row, its tries as numbers: a restored backup file can hold anything in those columns."""
    out = dict(row)
    count, at = out["attempts"], out["last_attempt"]
    out["attempts"] = count if isinstance(count, int) else 0
    out["last_attempt"] = at if isinstance(at, (int, float)) and math.isfinite(at) else None
    return out


def import_retry_rows(source: str, series_id: str, drama_id: int) -> list:
    """The manifest's chapters still waiting for a retry, oldest first. A
    chapter imported since (by any path, e.g. the auto-import) is left out, and
    so are the rows of a series moved to another source unless it is tracked for
    the drama again."""
    with connect() as conn:
        return [_with_tries(r) for r in conn.execute(
            "SELECT chapter_id, title, replace(status, ?, '') AS status, error, updated_at, attempts, "
            "error_kind, last_attempt FROM import_retry r "
            f"WHERE source=? AND series_id=? AND drama_id=? AND {_LISTED} ORDER BY updated_at, rowid",
            (_MOVED, source, str(series_id), int(drama_id), _MOVED))]


def move_waiting(source: str, series_id: str, chapter_ids, drama_id: int, new_drama_id: int | None) -> None:
    """The chapters wait in another title's retry list instead, or in none: their series was linked elsewhere
    before any of them was imported. A half-written one stays, as its offset is into the old title's text."""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if new_drama_id is not None:
            conn.executemany(
                "INSERT OR IGNORE INTO import_retry(source, series_id, drama_id, chapter_id, title, status, error, "
                "updated_at) SELECT source, series_id, ?, chapter_id, title, status, error, ? "
                "FROM import_retry r WHERE source=? AND series_id=? AND drama_id=? AND chapter_id=? AND text_offset "
                "IS NULL AND NOT EXISTS (SELECT 1 FROM imported_chapters i WHERE i.source=r.source AND "
                "i.series_id=r.series_id AND i.chapter_id=r.chapter_id AND i.drama_id=?)",
                # A title's list leaves out what is older than the title.
                [(new_drama_id, time.time(), source, series_id, drama_id, c, new_drama_id) for c in chapter_ids])
        conn.executemany("DELETE FROM import_retry WHERE source=? AND series_id=? AND drama_id=? AND chapter_id=? "
                         "AND text_offset IS NULL", [(source, series_id, drama_id, c) for c in chapter_ids])


def set_tracked_drama(source: str, series_id: str, drama_id,
                      linked_by_user_id: int | None = None) -> bool:
    """Points a tracked series' auto-import at another drama (None = no
    auto-import target) and, if the drama changes, records who linked it.
    Touches nothing else; False if not tracked."""
    with connect() as conn:
        cur = conn.execute("UPDATE tracked_series SET linked_by_user_id=CASE WHEN drama_id IS ? "
                           "THEN linked_by_user_id ELSE ? END, drama_id=? "
                           "WHERE source=? AND series_id=?",
                           (drama_id, linked_by_user_id, drama_id, source, series_id))
        return cur.rowcount > 0


def forget_drama_links(conn) -> None:
    """Drops every link from a followed series to a title, and the records of
    which chapters went into which title. Title ids are only meaningful
    inside the library.db they came from; once that library is replaced,
    the same id can be another title's, and the next chapter check would
    import into it."""
    conn.execute("UPDATE tracked_series SET drama_id=NULL, linked_by_user_id=NULL")
    conn.execute("DELETE FROM imported_chapters")
    conn.execute("DELETE FROM import_retry WHERE drama_id != ?", (CBZ_SAVES,))
    from sources.store import forget_move_undo
    forget_move_undo(conn)


def unlink_all_dramas() -> None:
    with connect() as conn:
        forget_drama_links(conn)


def begin_unlink_all_dramas():
    """Clears the links inside a transaction that stays open and holds sources.db's
    write lock until the caller commits or rolls back the returned connection, so
    the unlink can follow a library reset: both happen or neither does."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        forget_drama_links(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def set_tracked_save(source: str, series_id: str, on: bool, by_user_id: int | None = None) -> bool:
    """Whether the chapter check saves a tracked series' new chapters as
    CBZ files, saved as `by_user_id`'s. Turning it off drops the chapters
    waiting for a retry. Touches nothing else; False if not tracked."""
    with connect() as conn:
        cur = conn.execute("UPDATE tracked_series SET save_cbz=?, save_cbz_by_user_id=?, "
                           "save_pending=CASE WHEN ? THEN save_pending ELSE '[]' END "
                           "WHERE source=? AND series_id=?",
                           (1 if on else 0, by_user_id, 1 if on else 0, source, series_id))
        if not on:
            _forget_failed_saves(conn, source, series_id)
        return cur.rowcount > 0


def set_tracked_auto_import(source: str, series_id: str, on: bool | None) -> bool:
    """Whether the chapter check imports this series' new chapters into its
    linked title: True or False overrides the global switch, None follows it
    (what series tracked before this setting existed do). False if not tracked."""
    with connect() as conn:
        cur = conn.execute("UPDATE tracked_series SET auto_import=? WHERE source=? AND series_id=?",
                           (None if on is None else (1 if on else 0), source, series_id))
        return cur.rowcount > 0


MAX_SAVE_PENDING = 500


def save_pending_ids(row: dict) -> list:
    """Chapter ids a tracked series' auto-save still owes (a save that
    failed or was cut short), from a list_tracked_series() row."""
    try:
        ids = json.loads(row.get("save_pending") or "[]")
    except ValueError:
        return []
    return [str(i) for i in ids if isinstance(i, (str, int))] if isinstance(ids, list) else []


def put_save_pending(conn, source: str, series_id: str, chapter_ids) -> None:
    """The chapters the next check retries saving (newest kept when capped)."""
    ids = list(dict.fromkeys(str(c) for c in chapter_ids))[-MAX_SAVE_PENDING:]
    conn.execute("UPDATE tracked_series SET save_pending=? WHERE source=? AND series_id=?",
                 (json.dumps(ids), source, series_id))


def settle_saves(source: str, series_id: str, by_user_id: int | None, done_ids, failed,
                 asked_for: bool = False) -> None:
    """What saving some of a tracked series' chapters as CBZ files came to, for the ones its auto-save
    owes; any other leaves no record. `done_ids` are owed no longer, and `failed` is (chapter_id, error,
    error kind) per chapter the site failed to give, each one more try (`asked_for`: a person
    asked for it, not the check). When the series is saved for someone other than `by_user_id`, only
    the failures of the ones that are done are forgotten."""
    with connect() as conn:
        # The list is read and written back, and a check can be adding to it meanwhile.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT save_pending FROM tracked_series WHERE source=? AND series_id=? "
                           "AND save_cbz=1 AND save_cbz_by_user_id IS ?",
                           (source, series_id, by_user_id)).fetchone()
        if row is None:
            # The next check then tries them for the account that is owed them, and finds them saved.
            _drop_retry_rows(conn, source, series_id, CBZ_SAVES, done_ids)
            return
        done = {str(c) for c in done_ids}
        owed = [c for c in save_pending_ids(dict(row)) if c not in done]
        put_save_pending(conn, source, series_id, owed)
        failed = [f for f in failed if str(f[0]) in owed]
        _put_retry_rows(conn, source, series_id, CBZ_SAVES,
                        [(cid, "", "failed", error) for cid, error, _ in failed],
                        {str(cid): kind for cid, _, kind in failed}, asked_for)
        _drop_retry_rows(conn, source, series_id, CBZ_SAVES, [
            r["chapter_id"] for r in conn.execute(
                "SELECT chapter_id FROM import_retry WHERE source=? AND series_id=? AND drama_id=?",
                (source, series_id, CBZ_SAVES)).fetchall() if r["chapter_id"] not in owed])


def failing_saves() -> dict:
    """{(source, series_id): [row, ...]} of the chapters the CBZ auto-save keeps failing to get."""
    out: dict = {}
    with connect() as conn:
        for r in conn.execute("SELECT r.source, r.series_id, r.chapter_id, k.title, r.error, r.error_kind, "
                              "r.attempts, r.last_attempt FROM import_retry r LEFT JOIN known_chapters k "
                              "ON k.source=r.source AND k.series_id=r.series_id AND k.chapter_id=r.chapter_id "
                              "WHERE r.drama_id=? ORDER BY r.rowid", (CBZ_SAVES,)):
            row = _with_tries(r)
            if row["attempts"] >= KEEPS_FAILING_AFTER:
                out.setdefault((r["source"], r["series_id"]), []).append(row)
    return out


def _forget_failed_saves(conn, source: str, series_id: str) -> None:
    conn.execute("DELETE FROM import_retry WHERE source=? AND series_id=? AND drama_id=?",
                 (source, series_id, CBZ_SAVES))


_SERIES_TABLES = ("tracked_series", "known_chapters", "chapter_poll_validators",
                  "tracked_series_followers")


def delete_series_rows(conn, source: str, series_id: str) -> None:
    for table in _SERIES_TABLES:
        conn.execute(f"DELETE FROM {table} WHERE source=? AND series_id=?", (source, series_id))
    _forget_failed_saves(conn, source, series_id)


def forget_earlier_arrivals(conn, source: str, series_id: str) -> None:
    """Call before a series starts being tracked: a move that brought an earlier tracking of the same
    series here is not this one's, and undoing it would replace this one. Nor is a move away from here
    that was undone: whoever tracks the series next would see it."""
    conn.execute("DELETE FROM series_migrations WHERE kind='tracked' AND ((new_source=? AND new_series_id=?) "
                 "OR (undone_at IS NOT NULL AND old_source=? AND old_series_id=?)) "
                 "AND NOT EXISTS (SELECT 1 FROM tracked_series WHERE source=? AND series_id=?)",
                 (source, series_id) * 3)


def untrack_series(source: str, series_id: str):
    with connect() as conn:
        delete_series_rows(conn, source, series_id)


def follow_series(source: str, series_id: str, user_id: int) -> bool:
    """Adds a follower to a tracked series; False if it isn't tracked."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO tracked_series_followers(source, series_id, user_id) "
                     "SELECT source, series_id, ? FROM tracked_series WHERE source=? AND series_id=?",
                     (user_id, source, series_id))
        return conn.execute("SELECT 1 FROM tracked_series_followers WHERE source=? AND series_id=? "
                            "AND user_id=?", (source, series_id, user_id)).fetchone() is not None


def unfollow_series(source: str, series_id: str, user_id: int) -> bool:
    """Removes one follower; the series itself goes with its last follower. True when it went."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM tracked_series_followers WHERE source=? AND series_id=? AND user_id=?",
                     (source, series_id, user_id))
        gone = conn.execute("SELECT 1 FROM tracked_series_followers WHERE source=? AND series_id=?",
                            (source, series_id)).fetchone() is None
        if gone:
            delete_series_rows(conn, source, series_id)
        conn.commit()
        return gone
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def followers() -> dict:
    """{(source, series_id): {user_id, ...}} for every tracked series (0 is the PC)."""
    out: dict = {}
    with connect() as conn:
        for r in conn.execute("SELECT source, series_id, user_id FROM tracked_series_followers"):
            out.setdefault((r["source"], r["series_id"]), set()).add(r["user_id"])
    return out


def known_chapters(source: str, series_id: str) -> list:
    """A tracked series' known chapters as {chapter_id, title}, in the order they were first seen."""
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT chapter_id, title FROM known_chapters WHERE source=? AND series_id=? "
            "ORDER BY first_seen, rowid", (source, series_id))]


def chapters_waiting(conn, source: str, series_id: str, drama_id: int | None) -> tuple:
    """(imported ids, held ids) of a tracked series for one drama (None: only CBZ saves can be owed). Held chapters still owe a
    retry or a CBZ save under the old series' ids, so a move must not count them as done."""
    imported = {r[0] for r in conn.execute(
        "SELECT chapter_id FROM imported_chapters WHERE source=? AND series_id=? AND drama_id=?",
        (source, series_id, drama_id))}
    held = {r[0] for r in conn.execute(
        "SELECT chapter_id FROM import_retry WHERE source=? AND series_id=? AND drama_id=?",
        (source, series_id, drama_id))}
    row = conn.execute("SELECT save_pending FROM tracked_series WHERE source=? AND series_id=?",
                       (source, series_id)).fetchone()
    held |= set(save_pending_ids(dict(row) if row else {}))
    return imported, held - imported


def poll_validators(source: str, series_id: str, max_age: float | None = None) -> dict:
    """The ETag / Last-Modified the last chapter-list poll of this series
    got for its one URL, as conditional_poll() kwargs; {} if
    none, or if they were saved more than `max_age` seconds ago (a 304
    doesn't refresh them, so the list is fetched in full now and then)."""
    with connect() as conn:
        row = conn.execute("SELECT url, etag, last_modified, updated_at FROM "
                           "chapter_poll_validators WHERE source=? AND series_id=?",
                           (source, series_id)).fetchone()
    if not row or (max_age is not None and time.time() - float(row["updated_at"]) > max_age):
        return {}
    return {"url": row["url"], "etag": row["etag"], "last_modified": row["last_modified"]}


def save_poll_validators(source: str, series_id: str, validators) -> None:
    """Stores (url, etag, last_modified) for the next poll; None forgets
    them, so the next poll is an ordinary full fetch."""
    with connect() as conn:
        if not validators:
            conn.execute("DELETE FROM chapter_poll_validators WHERE source=? AND series_id=?",
                         (source, series_id))
            return
        url, etag, last_modified = validators
        conn.execute("INSERT INTO chapter_poll_validators(source, series_id, url, etag, "
                     "last_modified, updated_at) VALUES(?, ?, ?, ?, ?, ?) "
                     "ON CONFLICT(source, series_id) DO UPDATE SET url=excluded.url, "
                     "etag=excluded.etag, last_modified=excluded.last_modified, "
                     "updated_at=excluded.updated_at",
                     (source, series_id, stored_key_url(url), etag or "", last_modified or "",
                      time.time()))


def list_tracked_series() -> list:
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM tracked_series ORDER BY title COLLATE NOCASE")]


def tracked_series_row(source: str, series_id: str) -> dict | None:
    """One tracked series as it is now, None when nobody tracks it."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM tracked_series WHERE source=? AND series_id=?",
                           (source, series_id)).fetchone()
    return dict(row) if row else None


def known_chapter_ids(source: str, series_id: str) -> set:
    with connect() as conn:
        return {r["chapter_id"] for r in conn.execute(
            "SELECT chapter_id FROM known_chapters WHERE source=? AND series_id=?",
            (source, series_id))}


# Shown with a chapter that may be one the title already has under another name.
CHECK_FIRST_TEXT = ("This chapter isn't simply the next one in the site's list. Check that the title doesn't "
                    "have it already, then import it.")


def record_new_chapters(source: str, series_id: str, chapters, ids_are_places: bool = False,
                        import_into=None) -> list | None:
    """Records the listed chapters not known yet and adds one notification for each. Returns the
    chapters actually recorded, None when nobody tracks the series (any more): then nothing is.

    A known chapter is never offered again, so what is still to be done with a new one is
    written with it, for an app that closes before it is done: a CBZ save it owes, and its place in the
    retry list of the title `import_into(tracked row)` names (None: no import). One that may be a
    chapter the title has already is listed there as "partial", to be looked at first.

    `ids_are_places`: see SourceAdapter.chapter_ids_are_places.

    Idempotent, including across processes (two processes can both
    run a check): the known_chapters primary key decides, and each
    notification is inserted in the same write transaction as the
    known_chapters row it depends on, so a chapter two checks find at once
    is notified (and returned, e.g. for auto-import) exactly once."""
    now = time.time()
    key = (source, series_id)
    recorded: list = []
    with connect() as conn:
        # The row is read and then acted on, and the person can be changing it meanwhile.
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM tracked_series WHERE source=? AND series_id=?", key).fetchone() is None:
            return None
        unsure = _follow_places(conn, source, series_id, chapters) if ids_are_places else set()
        for c in chapters:
            cur = conn.execute("INSERT OR IGNORE INTO known_chapters(source, series_id, "
                               "chapter_id, title, first_seen) VALUES(?, ?, ?, ?, ?)",
                               (*key, c.chapter_id, c.title, now))
            if cur.rowcount == 1:
                conn.execute("INSERT INTO chapter_notifications(source, series_id, chapter_id, "
                             "title, created_at) VALUES(?, ?, ?, ?, ?)",
                             (*key, c.chapter_id, c.title, now))
                recorded.append(c)
        if not recorded:
            return []
        row = dict(conn.execute("SELECT * FROM tracked_series WHERE source=? AND series_id=?", key).fetchone())
        if row["save_cbz"]:
            put_save_pending(conn, *key, save_pending_ids(row) + [c.chapter_id for c in recorded])
        if row["drama_id"] is not None:
            _mark_imported_elsewhere(conn, row, chapters, recorded)
        drama_id = import_into(row) if import_into else None
        if drama_id is not None:
            # One the title has, or that was tried by hand before the check saw it, says how it went.
            told = _told(conn, *key, drama_id)
            _put_retry_rows(conn, *key, drama_id, [
                (c.chapter_id, redact_for_storage(c.title or ""),
                 *(("partial", CHECK_FIRST_TEXT) if c.chapter_id in unsure else ("not_attempted", "")))
                for c in recorded if c.chapter_id not in told], {}, asked_for=False)
    return recorded


def record_other_copies(source: str, series_id: str, chapters) -> None:
    """Records as known, with no notice, the listed chapters whose title the series already has
    under another id."""
    titles = {c["title"] for c in known_chapters(source, series_id) if c["title"]}
    now = time.time()
    with connect() as conn:
        conn.executemany("INSERT OR IGNORE INTO known_chapters(source, series_id, chapter_id, title, "
                         "first_seen) VALUES(?, ?, ?, ?, ?)",
                         [(source, series_id, c.chapter_id, c.title, now) for c in chapters if c.title in titles])


def _mark_imported_elsewhere(conn, row: dict, listed, new) -> None:
    """Records as imported the new chapters the title already got from another site, before or after
    a move. They are still announced and saved like any new one."""
    from sources.store_moves import imported_elsewhere
    source, series_id, drama_id = row["source"], row["series_id"], row["drama_id"]
    ids = {c.chapter_id for c in new}
    pairs, _, _ = chapter_order.match_chapters(imported_elsewhere(source, series_id, drama_id),
                                               [c.title or "" for c in listed])
    conn.executemany("INSERT OR IGNORE INTO imported_chapters(source, series_id, chapter_id, drama_id, imported_at) "
                     "VALUES(?, ?, ?, ?, ?)", [(source, series_id, listed[j].chapter_id, drama_id, time.time())
                                               for _, j in pairs if listed[j].chapter_id in ids])


def follow_places(source: str, series_id: str, chapters) -> None:
    """For an import by hand on a site whose ids are places: brings what is recorded of the series' chapters
    in line with the list the import goes by. Its marks would otherwise be taken for the earlier list's.
    What may be a chapter the linked title has waits there to be looked at: the next check compares with
    this list, and could no longer tell."""
    key = (source, series_id)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT drama_id FROM tracked_series WHERE source=? AND series_id=?", key).fetchone()
        if row is None:
            return
        unsure = _follow_places(conn, source, series_id, chapters)
        if row["drama_id"] is not None:
            told = _told(conn, *key, row["drama_id"])
            _put_retry_rows(conn, *key, row["drama_id"], [
                (c.chapter_id, redact_for_storage(c.title or ""), "partial", CHECK_FIRST_TEXT)
                for c in chapters if c.chapter_id in unsure and c.chapter_id not in told], {}, asked_for=False)


def _told(conn, source: str, series_id: str, drama_id: int) -> set:
    """The chapters a title has, or that were tried for it: it is recorded how those went."""
    return {r["chapter_id"] for r in conn.execute(
        "SELECT chapter_id FROM imported_chapters WHERE source=? AND series_id=? AND drama_id=? UNION "
        "SELECT chapter_id FROM import_retry WHERE source=? AND series_id=? AND drama_id=?",
        (source, series_id, drama_id) * 2)}


def _follow_places(conn, source: str, series_id: str, chapters) -> set:
    """Carries what is recorded of a series' chapters over to the ids they have in this list, by title.
    Left alone, a chapter added in the middle would hide behind a known id, and the last one be taken for
    new. Returns the ids of the new ones that may be a chapter the title has already."""
    key = (source, series_id)
    known = sorted(conn.execute("SELECT chapter_id, title FROM known_chapters WHERE source=? AND series_id=?",
                                key).fetchall(), key=lambda k: (len(k["chapter_id"]), k["chapter_id"]))
    listed = sorted(chapters, key=lambda c: (len(c.chapter_id), c.chapter_id))
    at = {k["chapter_id"]: i for i, k in enumerate(known)}
    was, unsure = (chapter_order.follow_renumbering([k["title"] for k in known], [c.title for c in listed])
                   or ([at.get(c.chapter_id) for c in listed], set()))
    now_id = {i: c.chapter_id for i, c in zip(was, listed) if i is not None}
    moved = {known[i]["chapter_id"]: new for i, new in now_id.items() if known[i]["chapter_id"] != new}
    # Gone from the site: a later chapter moved, or another one has its id. One only missing from the
    # end of the list stays known, since a list can come cut short.
    last_moved = max((i for i in now_id if known[i]["chapter_id"] in moved), default=-1)
    taken = {c.chapter_id for c in listed}
    gone = {k["chapter_id"] for i, k in enumerate(known)
            if i not in now_id and (i < last_moved or k["chapter_id"] in taken)}
    if moved or gone:
        # Imported by hand since the last check: no title was recorded to follow it by, so any of the
        # new ones can be it.
        stray = {r["chapter_id"] for r in conn.execute(
            "SELECT chapter_id FROM imported_chapters WHERE source=? AND series_id=? UNION "
            "SELECT chapter_id FROM import_retry WHERE source=? AND series_id=?", key * 2)} - set(at)
        if stray:
            unsure = {j for j, i in enumerate(was) if i is None}
        _renumber(conn, source, series_id, moved, gone | stray)
    conn.executemany("UPDATE known_chapters SET title=? WHERE source=? AND series_id=? AND chapter_id=?",
                     [(c.title, *key, c.chapter_id) for i, c in zip(was, listed)
                      if i is not None and known[i]["title"] != c.title])
    return {listed[j].chapter_id for j in unsure}


def _renumber(conn, source: str, series_id: str, moved: dict, gone: set) -> None:
    """Gives every record of a series' chapters their new ids (`moved`: {old: new}) and drops those of `gone`."""
    key = (source, series_id)
    conn.executemany("DELETE FROM chapter_notification_dismissals WHERE notification_id IN (SELECT id FROM "
                     "chapter_notifications WHERE source=? AND series_id=? AND chapter_id=?)",
                     [(*key, c) for c in gone])
    for table in ("known_chapters", "imported_chapters", "import_retry", "chapter_notifications"):
        conn.executemany(f"DELETE FROM {table} WHERE source=? AND series_id=? AND chapter_id=?",
                         [(*key, c) for c in gone])
        # In two steps: a chapter's new id can still be another one's old id.
        conn.executemany(f"UPDATE {table} SET chapter_id=? WHERE source=? AND series_id=? AND chapter_id=?",
                         [("\n" + new, *key, old) for old, new in moved.items()])
        conn.executemany(f"UPDATE {table} SET chapter_id=? WHERE source=? AND series_id=? AND chapter_id=?",
                         [(new, *key, "\n" + new) for new in moved.values()])


CHECK_CYCLE_LEASE_KEY = "check_cycle_started_at"
CHECK_CYCLE_OWNER_KEY = "check_cycle_owner"


def _setting_float(conn, key: str) -> float:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    try:
        return float(json.loads(row["value"])) if row else 0.0
    except (TypeError, ValueError):
        return 0.0


def _claimer_gone(conn) -> bool:
    """Whether the process that claimed the check cycle was killed. Anything unknown says it still runs."""
    row = conn.execute("SELECT value FROM settings WHERE key=?", (CHECK_CYCLE_OWNER_KEY,)).fetchone()
    try:
        owner = json.loads(row["value"]) if row else {}
        pid, started = int(owner["pid"]), owner["started"]
    except (TypeError, ValueError, KeyError):
        return False
    if not pid_lib.pid_alive(pid):
        return True
    # The id of a killed process can belong to another program by now, or to this one.
    now = pid_lib.process_start_token(pid)
    return bool(started and now) and now != started


def _claim_held(conn, now: float, lease_seconds: float) -> bool:
    started = _setting_float(conn, CHECK_CYCLE_LEASE_KEY)
    return bool(started) and now - started < lease_seconds and not _claimer_gone(conn)


def claim_check_cycle(now: float, lease_seconds: float):
    """Claims the next chapter-check cycle for the caller, atomically across
    processes (BEGIN IMMEDIATE: one writer at a time). Refused (None) while
    another cycle's claim is younger than `lease_seconds` and its process runs.
    Returns the claim token to pass to release_check_cycle."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if _claim_held(conn, now, lease_seconds):
            conn.rollback()
            return None
        token = json.dumps(now)
        owner = {"pid": os.getpid(), "started": pid_lib.process_start_token(os.getpid())}
        conn.executemany("INSERT INTO settings(key, value) VALUES(?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         [(CHECK_CYCLE_LEASE_KEY, token), (CHECK_CYCLE_OWNER_KEY, json.dumps(owner))])
        conn.commit()
        return token
    finally:
        conn.close()


def check_running(conn, lease_seconds: float) -> bool:
    return _claim_held(conn, time.time(), lease_seconds)


def release_check_cycle(token) -> None:
    """Ends a claim, only if it is still this caller's (an expired claim
    another process took over is left alone)."""
    with connect() as conn:
        conn.execute("UPDATE settings SET value=? WHERE key=? AND value=?",
                     (json.dumps(0), CHECK_CYCLE_LEASE_KEY, token))


def mark_checked(source: str, series_id: str, error: str | None = None, failed: bool = False):
    """`failed`: the site could not be read, which spaces the next checks out; an `error` alone (an
    import that was skipped) doesn't. The next check is left unscheduled for the scheduler to work out."""
    with connect() as conn:
        conn.execute("UPDATE tracked_series SET last_checked=?, last_check_error=?, next_check_at=NULL, "
                     "check_failures=CASE WHEN ? THEN check_failures + 1 ELSE 0 END "
                     "WHERE source=? AND series_id=?",
                     (time.time(), stored_text(error), failed, source, series_id))


def chapter_arrivals(source: str, series_id: str, limit: int = 10) -> list:
    """[(first_seen, count)] of the newest `limit` chapters that appeared after tracking began,
    oldest first, led by the group before them, which only dates the first gap. The very first
    group is what the series already had when it was tracked, so it says nothing about how often
    chapters come out."""
    with connect() as conn:
        groups = conn.execute("SELECT first_seen, COUNT(*) AS n FROM known_chapters WHERE source=? "
                              "AND series_id=? GROUP BY first_seen ORDER BY first_seen",
                              (source, series_id)).fetchall()[1:]
    out = []
    for row in reversed(groups):
        if limit <= 0:
            out.append((row["first_seen"], row["n"]))
            break
        out.append((row["first_seen"], min(row["n"], limit)))
        limit -= out[-1][1]
    return out[::-1]


def set_next_check(source: str, series_id: str, when: float, last_checked: float | None):
    """Schedules one series, unless it has been checked since `last_checked` was read."""
    with connect() as conn:
        conn.execute("UPDATE tracked_series SET next_check_at=? WHERE source=? AND series_id=? "
                     "AND last_checked IS ?", (when, source, series_id, last_checked))


def clear_check_schedule():
    with connect() as conn:
        conn.execute("UPDATE tracked_series SET next_check_at=NULL")


_OWN_DISMISSAL = ("EXISTS (SELECT 1 FROM chapter_notification_dismissals d "
                  "WHERE d.notification_id = n.id AND d.user_id = ?)")


_FOLLOWED = ("EXISTS (SELECT 1 FROM tracked_series_followers f WHERE f.source = {t}.source "
             "AND f.series_id = {t}.series_id AND f.user_id = ?)")


def list_notifications(include_dismissed: bool = False, user_id: int = 0,
                       follower_id: int | None = None) -> list:
    """The new-chapter notices as `user_id` (0: the PC itself) sees them: `dismissed` is true when
    the notice was dismissed for everyone or by this account. `follower_id`: only the series that
    account tracks (None: every series)."""
    q = ("SELECT n.id, n.source, n.series_id, n.chapter_id, n.title, n.created_at, "
         f"(n.dismissed != 0 OR {_OWN_DISMISSAL}) AS dismissed FROM chapter_notifications n WHERE 1")
    args = [user_id]
    if not include_dismissed:
        q += f" AND n.dismissed = 0 AND NOT {_OWN_DISMISSAL}"
        args.append(user_id)
    if follower_id is not None:
        q += " AND " + _FOLLOWED.format(t="n")
        args.append(follower_id)
    q += " ORDER BY n.id DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(q, args)]


def new_chapter_counts_by_drama(user_id: int = 0, follower_id: int | None = None) -> dict:
    """{drama_id: new-chapter notifications this account has not dismissed} for tracked series
    linked to a title, in one query, for the Library's unread badge. `follower_id` as in
    list_notifications."""
    q = ("SELECT t.drama_id AS drama_id, COUNT(*) AS n FROM chapter_notifications n "
         "JOIN tracked_series t ON t.source=n.source AND t.series_id=n.series_id "
         f"WHERE n.dismissed=0 AND NOT {_OWN_DISMISSAL} AND t.drama_id IS NOT NULL")
    args = [user_id]
    if follower_id is not None:
        q += " AND " + _FOLLOWED.format(t="t")
        args.append(follower_id)
    with connect() as conn:
        rows = conn.execute(q + " GROUP BY t.drama_id", args)
        return {r["drama_id"]: r["n"] for r in rows}


def followed_dramas(follower_id: int | None = None) -> set:
    """Ids of titles a tracked series is linked to, for the Library's "Following" chip. `follower_id` as in
    list_notifications."""
    q = "SELECT DISTINCT t.drama_id AS drama_id FROM tracked_series t WHERE t.drama_id IS NOT NULL"
    args = []
    if follower_id is not None:
        q += " AND " + _FOLLOWED.format(t="t")
        args.append(follower_id)
    with connect() as conn:
        return {r["drama_id"] for r in conn.execute(q, args)}


def dismiss_notification(notification_id: int, user_id: int = 0):
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO chapter_notification_dismissals (notification_id, user_id) "
                     "VALUES (?, ?)", (notification_id, user_id))


def restore_notification(notification_id: int, user_id: int = 0):
    """Undoes this account's own dismissal; a notice dismissed for everyone (`dismissed=1`,
    set when its series is untracked) stays dismissed."""
    with connect() as conn:
        conn.execute("DELETE FROM chapter_notification_dismissals WHERE notification_id = ? AND user_id = ?",
                     (notification_id, user_id))
