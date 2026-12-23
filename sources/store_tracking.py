"""sources/store_tracking.py -- Tracked series, known chapters, import retries, check cycles and notifications.

Moved out of sources/store.py to keep it under the size ceiling. Import these
names from `sources.store`, which re-exports them at its end; nothing imports
this module first, because it needs `sources.store` fully defined.
"""

import json
import time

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
    chapter import; pipeline.run_import_job calls this after each success)."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO imported_chapters(source, series_id, chapter_id, "
                     "drama_id, imported_at) VALUES(?, ?, ?, ?, ?)",
                     (source, str(series_id), str(chapter_id), int(drama_id), time.time()))


def imported_chapter_ids(source: str, series_id: str, drama_id: int) -> set:
    with connect() as conn:
        return {r["chapter_id"] for r in conn.execute(
            "SELECT chapter_id FROM imported_chapters WHERE source=? AND series_id=? "
            "AND drama_id=?", (source, str(series_id), int(drama_id)))}


RETRY_STATUSES = ("failed", "not_attempted")
# "partial": the chapter an unexpected error interrupted mid-write -- some of
# its pages or text may be in the drama already, so it is shown (check it
# first) but never part of the automatic retry.
# "needs_ai": the page loaded but the adapter's layout no longer matches; it
# waits for the person to confirm an AI recovery, so it is not retried either.
MANIFEST_STATUSES = RETRY_STATUSES + ("partial", "needs_ai")


def record_import_retry(source: str, series_id: str, drama_id: int, pending, done_ids=()):
    """The failed-chapter manifest for one (series, drama). `pending`
    is (chapter_id, title, status, error) per chapter that failed or was not
    attempted (status in MANIFEST_STATUSES; title and error already redacted by
    the caller); `done_ids` are chapters this import imported or skipped,
    which leave the manifest."""
    now = time.time()
    with connect() as conn:
        conn.executemany("DELETE FROM import_retry WHERE source=? AND series_id=? AND "
                         "drama_id=? AND chapter_id=?",
                         [(source, str(series_id), int(drama_id), str(c)) for c in done_ids])
        conn.executemany(
            "INSERT INTO import_retry(source, series_id, drama_id, chapter_id, title, status, "
            "error, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source, series_id, "
            "drama_id, chapter_id) DO UPDATE SET title=excluded.title, status=excluded.status, "
            "error=excluded.error, updated_at=excluded.updated_at",
            [(source, str(series_id), int(drama_id), str(cid), title or "", status, error or "",
              now) for cid, title, status, error in pending if status in MANIFEST_STATUSES])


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


def has_text_retry_marker(drama_id: int) -> bool:
    """True while any text chapter of this drama has a retry offset recorded: the
    offset is a byte position in the raw-novel file, so a rewrite of that file
    that shifts bytes would leave it pointing into the wrong text."""
    with connect() as conn:
        return conn.execute("SELECT 1 FROM import_retry WHERE drama_id=? AND text_offset IS NOT NULL "
                            "LIMIT 1", (int(drama_id),)).fetchone() is not None


def import_retry_rows(source: str, series_id: str, drama_id: int) -> list:
    """The manifest's chapters still waiting for a retry, oldest first. A
    chapter imported since (by any path, e.g. the auto-import) is left out."""
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT chapter_id, title, status, error, updated_at FROM import_retry r "
            "WHERE source=? AND series_id=? AND drama_id=? AND NOT EXISTS (SELECT 1 FROM "
            "imported_chapters i WHERE i.source=r.source AND i.series_id=r.series_id AND "
            "i.drama_id=r.drama_id AND i.chapter_id=r.chapter_id) ORDER BY updated_at, rowid",
            (source, str(series_id), int(drama_id)))]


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
    inside the library.db they came from; once that library is gone or
    replaced, a new title can be handed the same id, and the next chapter
    check would import into it."""
    conn.execute("UPDATE tracked_series SET drama_id=NULL, linked_by_user_id=NULL")
    conn.execute("DELETE FROM imported_chapters")
    conn.execute("DELETE FROM import_retry")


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


def set_save_pending(source: str, series_id: str, chapter_ids) -> None:
    """The chapters the next check retries saving (newest kept when capped)."""
    ids = list(dict.fromkeys(str(c) for c in chapter_ids))[-MAX_SAVE_PENDING:]
    with connect() as conn:
        conn.execute("UPDATE tracked_series SET save_pending=? WHERE source=? AND series_id=?",
                     (json.dumps(ids), source, series_id))


_SERIES_TABLES = ("tracked_series", "known_chapters", "chapter_poll_validators",
                  "tracked_series_followers")


def untrack_series(source: str, series_id: str):
    with connect() as conn:
        for table in _SERIES_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE source=? AND series_id=?", (source, series_id))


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
            for table in _SERIES_TABLES:
                conn.execute(f"DELETE FROM {table} WHERE source=? AND series_id=?", (source, series_id))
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


def chapters_waiting(conn, source: str, series_id: str, drama_id: int) -> tuple:
    """(imported ids, held ids) of a tracked series for one drama. Held chapters still owe a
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


def move_tracked_series(source: str, series_id: str, new_source: str, new_series_id: str,
                        title: str, url: str, matched, expected_drama_id,
                        lease_seconds: float, keep_link: bool = True) -> str | None:
    """Re-points one tracked series at a series on another source in a single write
    transaction (BEGIN IMMEDIATE, like claim_check_cycle), so a failure leaves the old link
    exactly as it was and nothing can change the link or the import records between the
    checks below and the writes. `matched` is (old_chapter_id, new_chapter_id, new_title)
    per chapter both sources list. The drama link, its owner and the CBZ setting carry over;
    the old series' import records stay (they are the history). Matched chapters the title
    already has are recorded as known and as imported into the drama; those still owed a
    retry or a CBZ save are left unknown so the next check announces them. `expected_drama_id`
    is the link as stored; with `keep_link` False (that drama was deleted) the new row is
    unlinked instead of inheriting the dead id. Returns None when
    moved, else why not: "missing", "taken", "changed" (the drama link is no longer the one
    the plan was made for) or "busy" (a chapter check holds its lease)."""
    now = time.time()
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM tracked_series WHERE source=? AND series_id=?",
                           (source, series_id)).fetchone()
        if old is None:
            conn.rollback()
            return "missing"
        if conn.execute("SELECT 1 FROM tracked_series WHERE source=? AND series_id=?",
                        (new_source, new_series_id)).fetchone() is not None:
            conn.rollback()
            return "taken"
        if old["drama_id"] != expected_drama_id:
            conn.rollback()
            return "changed"
        started = _setting_float(conn, CHECK_CYCLE_LEASE_KEY)
        if started and now - started < lease_seconds:
            conn.rollback()
            return "busy"
        drama_id = old["drama_id"] if keep_link else None
        imported, held = (chapters_waiting(conn, source, series_id, drama_id)
                          if drama_id is not None else (set(), set()))
        done = [m for m in matched if m[0] not in held]
        conn.execute("INSERT INTO tracked_series(source, series_id, title, url, drama_id, "
                     "last_checked, linked_by_user_id, save_cbz, save_cbz_by_user_id, auto_import) "
                     "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (new_source, new_series_id, title, stored_url(url), drama_id, now,
                      old["linked_by_user_id"], old["save_cbz"], old["save_cbz_by_user_id"],
                      old["auto_import"]))
        conn.executemany("INSERT OR IGNORE INTO known_chapters(source, series_id, chapter_id, "
                         "title, first_seen) VALUES(?, ?, ?, ?, ?)",
                         [(new_source, new_series_id, str(n), t, now) for _, n, t in done])
        conn.executemany("INSERT OR IGNORE INTO imported_chapters(source, series_id, "
                         "chapter_id, drama_id, imported_at) VALUES(?, ?, ?, ?, ?)",
                         [(new_source, new_series_id, str(n), drama_id, now)
                          for o, n, _ in done if o in imported])
        conn.execute("INSERT OR IGNORE INTO tracked_series_followers(source, series_id, user_id) "
                     "SELECT ?, ?, user_id FROM tracked_series_followers WHERE source=? AND series_id=?",
                     (new_source, new_series_id, source, series_id))
        conn.execute("UPDATE chapter_notifications SET dismissed=1 WHERE source=? AND series_id=?",
                     (source, series_id))
        for table in _SERIES_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE source=? AND series_id=?", (source, series_id))
        conn.commit()
        return None
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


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


def known_chapter_ids(source: str, series_id: str) -> set:
    with connect() as conn:
        return {r["chapter_id"] for r in conn.execute(
            "SELECT chapter_id FROM known_chapters WHERE source=? AND series_id=?",
            (source, series_id))}


def record_new_chapters(source: str, series_id: str, chapters) -> list:
    """Records chapters as known and adds one notification for each chapter
    that was not known yet. Returns the chapters actually recorded.

    Idempotent, including across processes (two processes can both
    run a check): the known_chapters primary key decides, and each
    notification is inserted in the same write transaction as the
    known_chapters row it depends on, so a chapter two checks find at once
    is notified (and returned, e.g. for auto-import) exactly once."""
    now = time.time()
    recorded = []
    with connect() as conn:
        for c in chapters:
            cur = conn.execute("INSERT OR IGNORE INTO known_chapters(source, series_id, "
                               "chapter_id, title, first_seen) VALUES(?, ?, ?, ?, ?)",
                               (source, series_id, c.chapter_id, c.title, now))
            if cur.rowcount == 1:
                conn.execute("INSERT INTO chapter_notifications(source, series_id, chapter_id, "
                             "title, created_at) VALUES(?, ?, ?, ?, ?)",
                             (source, series_id, c.chapter_id, c.title, now))
                recorded.append(c)
    return recorded


CHECK_CYCLE_LEASE_KEY = "check_cycle_started_at"


def _setting_float(conn, key: str) -> float:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    try:
        return float(json.loads(row["value"])) if row else 0.0
    except (TypeError, ValueError):
        return 0.0


def claim_check_cycle(now: float, lease_seconds: float):
    """Claims the next chapter-check cycle for the caller, atomically across
    processes (BEGIN IMMEDIATE: one writer at a time). Refused (None) while
    another cycle's claim is younger than `lease_seconds`. Returns the claim
    token to pass to release_check_cycle."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        started = _setting_float(conn, CHECK_CYCLE_LEASE_KEY)
        if started and now - started < lease_seconds:
            conn.rollback()
            return None
        token = json.dumps(now)
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (CHECK_CYCLE_LEASE_KEY, token))
        conn.commit()
        return token
    finally:
        conn.close()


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
