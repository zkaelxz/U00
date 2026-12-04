"""Profiles and what each one has read: resume points, reading history and
personal notes per drama."""

import contextlib
from lib import clock

import db


def _default_profile_id(conn) -> int | None:
    """The profile progress/history/notes falls back to when no profile_id
    is given -- the first profile ever created (lowest id), which is the
    one _migrate_step26e_profiles creates on every install (a fresh one or
    an upgrade alike). Lets every caller/test that predates profiles keep
    working completely unchanged, and is what a single-profile household
    transparently keeps using forever if it never adds a second one."""
    row = conn.execute("SELECT id FROM profiles ORDER BY id LIMIT 1").fetchone()
    return row["id"] if row else None


def _profile_id(conn, profile_id: int | None, user_id: int | None, create: bool = False) -> int | None:
    """The profile a read or write lands on: the one asked for, else the signed-in
    account's own (made on first write), else the default one. user_id 0 or None is the
    PC itself with no sign-in, which keeps the default profile. A read for an account
    that has no profile yet gets None, which matches no row."""
    if profile_id is not None:
        return profile_id
    if not user_id:
        return _default_profile_id(conn)
    if create:
        # The unique index on profiles.user_id makes two first writes at once settle on one row.
        conn.execute("INSERT OR IGNORE INTO profiles (name, created_at, user_id) VALUES (?, ?, ?)",
                     (f"Account {user_id}", clock.utcnow().isoformat(), user_id))
    row = conn.execute("SELECT id FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    return row["id"] if row else None


def create_profile(name: str, color: str | None = None) -> int:
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("INSERT INTO profiles (name, color, created_at) VALUES (?, ?, ?)",
                           (name, color, clock.utcnow().isoformat()))
        conn.commit()
        return db.inserted_id(cur)


def list_profiles():
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT * FROM profiles ORDER BY name COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def get_profile(profile_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
    return dict(row) if row else None


def delete_profile(profile_id: int):
    """Refuses to remove the last remaining profile -- the app always
    needs at least one to attach progress/history/notes to (and for
    _migrate_step26e_profiles's own "profiles is empty" check to stay a
    true one-time marker). progress and personal_notes cascade via their
    own FOREIGN KEY ... ON DELETE CASCADE; reading_history predates
    profiles and only gained the column via ALTER TABLE (which can't add
    a FK), so its rows for this profile are cleaned up explicitly here
    instead of being left orphaned."""
    with contextlib.closing(db.get_conn()) as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM profiles").fetchone()["n"]
        if count <= 1:
            raise ValueError("Can't delete the last remaining profile.")
        conn.execute("DELETE FROM reading_history WHERE profile_id = ?", (profile_id,))
        conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
        conn.commit()


def get_personal_notes(drama_id: int, profile_id: int | None = None, user_id: int = 0) -> str:
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=False)
        row = conn.execute("SELECT notes FROM personal_notes WHERE profile_id = ? AND drama_id = ?",
                           (profile_id, drama_id)).fetchone()
    return (row["notes"] or "") if row else ""


def save_personal_notes(drama_id: int, notes: str, profile_id: int | None = None, user_id: int = 0):
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=True)
        conn.execute("""
            INSERT INTO personal_notes (profile_id, drama_id, notes, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(profile_id, drama_id) DO UPDATE SET
                notes = excluded.notes, updated_at = excluded.updated_at
        """, (profile_id, drama_id, notes, clock.utcnow().isoformat()))
        conn.commit()


def save_progress(drama_id: int, profile_id: int | None = None, last_line_idx: int | None = None,
                   audio_position_seconds: float | None = None, last_page: int | None = None,
                   percent_complete: float | None = None, record_history: bool = True, user_id: int = 0):
    """Upserts the resume point for a drama, for one profile. Only the
    fields you pass are updated, so saving an audio position doesn't
    clobber the reading page. profile_id defaults to the household's
    first/only profile (_default_profile_id) -- every pre-profiles caller
    keeps working unchanged against that one profile."""
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=True)
        # Raw values (possibly NULL) go in deliberately: coalescing them here would
        # make excluded.<col> a real 0 and defeat the COALESCE in the conflict clause,
        # so a partial update would silently zero out the fields it didn't touch.
        conn.execute("""
            INSERT INTO progress (drama_id, profile_id, last_line_idx, audio_position_seconds,
                                   last_page, percent_complete, last_accessed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(drama_id, profile_id) DO UPDATE SET
                last_line_idx = COALESCE(excluded.last_line_idx, progress.last_line_idx),
                audio_position_seconds = COALESCE(excluded.audio_position_seconds, progress.audio_position_seconds),
                last_page = COALESCE(excluded.last_page, progress.last_page),
                percent_complete = COALESCE(excluded.percent_complete, progress.percent_complete),
                last_accessed_at = excluded.last_accessed_at
        """, (drama_id, profile_id, last_line_idx, audio_position_seconds, last_page,
             percent_complete, now))
        if record_history and (last_line_idx is not None or percent_complete is not None):
            conn.execute(
                "INSERT INTO reading_history (drama_id, profile_id, line_id, line_idx, "
                "percent_complete, accessed_at) VALUES (?, ?, ?, ?, ?, ?)",
                (drama_id, profile_id, db._line_id_for_idx(conn, drama_id, last_line_idx), last_line_idx,
                 percent_complete, now))
        conn.commit()


def get_chapter_marks(drama_id: int, user_id: int = 0) -> dict:
    """{chapter_id: {"read": bool, "bookmarked": bool}} for the chapters this account marked.
    user_id 0 is the PC itself (no sign-in)."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT chapter_id, read_at, bookmarked FROM chapter_marks WHERE drama_id = ? AND user_id = ?",
            (drama_id, user_id)).fetchall()
    return {r["chapter_id"]: {"read": r["read_at"] is not None, "bookmarked": bool(r["bookmarked"])}
            for r in rows}


def set_chapter_marks(drama_id: int, chapter_ids, read: bool | None = None,
                      bookmarked: bool | None = None, user_id: int = 0) -> None:
    """Sets read and/or bookmarked on these chapters; a None leaves that mark as it is.
    A chapter already read keeps its first read time."""
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        conn.executemany("""
            INSERT INTO chapter_marks (drama_id, user_id, chapter_id, read_at, bookmarked)
            VALUES (:drama, :user, :chapter, :read_at, :new_bookmarked)
            ON CONFLICT(drama_id, user_id, chapter_id) DO UPDATE SET
                read_at = CASE WHEN :read IS NULL THEN chapter_marks.read_at
                               WHEN :read = 0 THEN NULL
                               ELSE COALESCE(chapter_marks.read_at, excluded.read_at) END,
                bookmarked = COALESCE(:bookmarked, chapter_marks.bookmarked)
        """, [{"drama": drama_id, "user": user_id, "chapter": chapter_id,
               "read": None if read is None else int(read),
               "bookmarked": None if bookmarked is None else int(bookmarked),
               "read_at": now if read else None, "new_bookmarked": int(bool(bookmarked))}
              for chapter_id in chapter_ids])
        # A chapter with neither mark needs no row.
        conn.execute("DELETE FROM chapter_marks WHERE drama_id = ? AND user_id = ? "
                     "AND read_at IS NULL AND bookmarked = 0", (drama_id, user_id))
        conn.commit()


def list_watch_bookmarks(drama_id: int, user_id: int = 0) -> list[dict]:
    """This account's bookmarks on a title, in the order of the moment they mark (0: the PC itself)."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT id, at_seconds, note, created_at FROM watch_bookmarks "
            "WHERE drama_id = ? AND user_id = ? ORDER BY at_seconds, id", (drama_id, user_id)).fetchall()
    return [dict(r) for r in rows]


def add_watch_bookmark(drama_id: int, user_id: int, at_seconds: float, note: str, limit: int) -> dict | None:
    """Saves a bookmark, or returns None when the account already has `limit` on this title.
    The count and the insert share one statement, so two taps at once can't pass the limit."""
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            "INSERT INTO watch_bookmarks (drama_id, user_id, at_seconds, note, created_at) "
            "SELECT ?, ?, ?, ?, ? WHERE (SELECT COUNT(*) FROM watch_bookmarks "
            "WHERE drama_id = ? AND user_id = ?) < ?",
            (drama_id, user_id, at_seconds, note, now, drama_id, user_id, limit))
        conn.commit()
        if cur.rowcount == 0:
            return None
        return {"id": db.inserted_id(cur), "at_seconds": at_seconds, "note": note, "created_at": now}


def set_watch_bookmark_note(drama_id: int, user_id: int, bookmark_id: int, note: str) -> bool:
    """False when this account has no such bookmark on this title."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE watch_bookmarks SET note = ? WHERE id = ? AND drama_id = ? AND user_id = ?",
                           (note, bookmark_id, drama_id, user_id))
        conn.commit()
        return cur.rowcount > 0


def delete_watch_bookmark(drama_id: int, user_id: int, bookmark_id: int) -> bool:
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("DELETE FROM watch_bookmarks WHERE id = ? AND drama_id = ? AND user_id = ?",
                           (bookmark_id, drama_id, user_id))
        conn.commit()
        return cur.rowcount > 0


def reading_marks_by_drama(user_id: int = 0) -> dict:
    """{drama_id: (percent_complete, {read chapter ids})} for every title with a resume point
    or a read chapter, in two queries, for the Library list's reading filter and unread count.
    Both are this account's."""
    with contextlib.closing(db.get_conn()) as conn:
        percents = conn.execute(
            "SELECT drama_id, percent_complete FROM progress WHERE profile_id = ?",
            (_profile_id(conn, None, user_id),)).fetchall()
        read = conn.execute(
            "SELECT drama_id, chapter_id FROM chapter_marks WHERE user_id = ? AND read_at IS NOT NULL",
            (user_id,)).fetchall()
    out = {r["drama_id"]: (r["percent_complete"] or 0.0, set()) for r in percents}
    for r in read:
        out.setdefault(r["drama_id"], (0.0, set()))[1].add(r["chapter_id"])
    return out


def remap_last_pages(drama_id: int, new_page) -> None:
    """Rewrites every reader's resume page of a drama with `new_page(old_ordinal)`, for pages that
    were renumbered; the percent follows. `new_page` returns (ordinal, page_count)."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT profile_id, last_page FROM progress WHERE drama_id = ? AND last_page IS NOT NULL",
                            (drama_id,)).fetchall()
        for row in rows:
            ordinal, count = new_page(row["last_page"])
            conn.execute("UPDATE progress SET last_page = ?, percent_complete = ? WHERE drama_id = ? AND profile_id = ?",
                         (ordinal, round(ordinal / count * 100, 2) if count else 0.0, drama_id, row["profile_id"]))
        conn.commit()


def get_progress(drama_id: int, profile_id: int | None = None, user_id: int = 0):
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=False)
        row = conn.execute("SELECT * FROM progress WHERE drama_id = ? AND profile_id = ?",
                           (drama_id, profile_id)).fetchone()
    if not row:
        return None
    d = dict(row)
    # Normalize NULLs (from partial first writes) to sensible defaults here,
    # rather than at write time where it would break partial updates.
    d["last_line_idx"] = d["last_line_idx"] or 0
    d["audio_position_seconds"] = d["audio_position_seconds"] or 0.0
    d["last_page"] = d["last_page"] or 1
    d["percent_complete"] = d["percent_complete"] or 0.0
    return d


def list_continue_reading(limit: int = 8, profile_id: int | None = None, visible_to: int | None = None, user_id: int = 0):
    """Dramas with partial progress, most recently touched first -- the
    'Continue' shelf. Excludes anything finished (>=99%) or untouched.
    `limit` stays the first positional parameter (profile_id was added
    later) so `list_continue_reading(8)` keeps meaning "limit=8".
    `visible_to` (auth B2): only dramas that user may see."""
    visible, vparams = "", []
    if visible_to is not None:
        clause, vparams = db.drama_visible_sql("d", visible_to)
        visible = " AND " + clause
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=False)
        rows = conn.execute("""
            SELECT d.*, p.last_line_idx, p.audio_position_seconds, p.last_page,
                   p.percent_complete, p.last_accessed_at
            FROM progress p JOIN dramas d ON d.id = p.drama_id
            WHERE p.profile_id = ? AND p.percent_complete > 0 AND p.percent_complete < 99""" + visible + """
            ORDER BY p.last_accessed_at DESC LIMIT ?
        """, [profile_id] + vparams + [limit]).fetchall()
    return [dict(r) for r in rows]


def list_reading_history(drama_id: int | None = None, limit: int = 50, profile_id: int | None = None,
                         visible_to: int | None = None, user_id: int = 0):
    """`visible_to` (auth B2, all-dramas listing only): only dramas that
    user may see."""
    visible, vparams = "", []
    if visible_to is not None:
        clause, vparams = db.drama_visible_sql("d", visible_to)
        visible = " AND " + clause
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=False)
        if drama_id:
            rows = conn.execute(
                "SELECT h.id, h.drama_id, h.line_id, COALESCE(l.idx, h.line_idx) AS line_idx, "
                "h.percent_complete, h.accessed_at, d.title_en, d.title_zh FROM reading_history h "
                "JOIN dramas d ON d.id = h.drama_id LEFT JOIN lines l ON l.id = h.line_id "
                "WHERE h.drama_id = ? AND h.profile_id = ? "
                "ORDER BY h.accessed_at DESC LIMIT ?", (drama_id, profile_id, limit)).fetchall()
        else:
            rows = conn.execute(
                "SELECT h.id, h.drama_id, h.line_id, COALESCE(l.idx, h.line_idx) AS line_idx, "
                "h.percent_complete, h.accessed_at, d.title_en, d.title_zh FROM reading_history h "
                "JOIN dramas d ON d.id = h.drama_id LEFT JOIN lines l ON l.id = h.line_id "
                "WHERE h.profile_id = ?" + visible + " "
                "ORDER BY h.accessed_at DESC LIMIT ?",
                [profile_id] + vparams + [limit]).fetchall()
    return [dict(r) for r in rows]


def clear_reading_history(drama_id: int | None = None, profile_id: int | None = None, user_id: int = 0):
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=False)
        if drama_id:
            conn.execute("DELETE FROM reading_history WHERE drama_id = ? AND profile_id = ?",
                         (drama_id, profile_id))
        else:
            conn.execute("DELETE FROM reading_history WHERE profile_id = ?", (profile_id,))
        conn.commit()


def get_view_prefs(drama_id: int, profile_id: int | None = None, user_id: int = 0) -> str | None:
    """The stored reader view preferences (a JSON string the service validated), or None."""
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=False)
        row = conn.execute("SELECT view_prefs FROM progress WHERE drama_id = ? AND profile_id = ?",
                           (drama_id, profile_id)).fetchone()
    return row["view_prefs"] if row else None


def save_view_prefs(drama_id: int, view_prefs: str, profile_id: int | None = None, user_id: int = 0):
    """Stores the view preferences without touching the resume point, and without
    giving a never-read title a progress above 0 (the Continue shelf needs > 0)."""
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, profile_id, user_id, create=True)
        conn.execute("""
            INSERT INTO progress (drama_id, profile_id, view_prefs) VALUES (?, ?, ?)
            ON CONFLICT(drama_id, profile_id) DO UPDATE SET view_prefs = excluded.view_prefs
        """, (drama_id, profile_id, view_prefs))
        conn.commit()


def month_recap(user_id: int, start: str, end: str, visible_to: int | None = None) -> dict:
    """This account's reading history, read chapters and saved moments from `start` up to `end`
    (naive UTC ISO strings), on titles `visible_to` may see (None: every title). `titles` has one
    row per title in the reading history: the days it was opened on, and whether it reached the
    end then for the first time (a row at 99% or more before `start` means it was finished before)."""
    visible, vparams = "", []
    if visible_to is not None:
        clause, vparams = db.drama_visible_sql("d", visible_to)
        visible = " AND " + clause
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, None, user_id)
        titles = conn.execute(
            "SELECT h.drama_id, d.title_en, d.title_zh, COUNT(DISTINCT substr(h.accessed_at, 1, 10)) AS days, "
            "MAX(h.accessed_at) AS last_at, MAX(COALESCE(h.percent_complete, 0) >= 99) AS reached_end, "
            "EXISTS (SELECT 1 FROM reading_history e WHERE e.profile_id = h.profile_id "
            "AND e.drama_id = h.drama_id AND e.accessed_at < ? AND e.percent_complete >= 99) AS ended_before "
            "FROM reading_history h JOIN dramas d ON d.id = h.drama_id "
            "WHERE h.profile_id = ? AND h.accessed_at >= ? AND h.accessed_at < ?" + visible +
            " GROUP BY h.drama_id", [start, profile_id, start, end] + vparams).fetchall()
        history_days = conn.execute(
            "SELECT DISTINCT substr(h.accessed_at, 1, 10) AS day FROM reading_history h "
            "JOIN dramas d ON d.id = h.drama_id "
            "WHERE h.profile_id = ? AND h.accessed_at >= ? AND h.accessed_at < ?" + visible,
            [profile_id, start, end] + vparams).fetchall()
        chapters = conn.execute(
            "SELECT substr(m.read_at, 1, 10) AS day FROM chapter_marks m JOIN dramas d ON d.id = m.drama_id "
            "WHERE m.user_id = ? AND m.read_at >= ? AND m.read_at < ?" + visible,
            [user_id, start, end] + vparams).fetchall()
        moments = conn.execute(
            "SELECT substr(b.created_at, 1, 10) AS day FROM watch_bookmarks b JOIN dramas d ON d.id = b.drama_id "
            "WHERE b.user_id = ? AND b.created_at >= ? AND b.created_at < ?" + visible,
            [user_id, start, end] + vparams).fetchall()
    days = {r["day"] for r in history_days} | {r["day"] for r in chapters} | {r["day"] for r in moments}
    return {"titles": [{**dict(r), "first_finished": bool(r["reached_end"]) and not r["ended_before"]}
                       for r in titles],
            "chapters_read": len(chapters), "moments_saved": len(moments), "active_days": len(days)}


def reading_heatmap(user_id: int, days: int = 91, visible_to: int | None = None) -> dict:
    """Per-day reading and chapter activity for the last `days` days, plus summary counts."""
    visible, vparams = "", []
    if visible_to is not None:
        clause, vparams = db.drama_visible_sql("d", visible_to)
        visible = " AND " + clause
    with contextlib.closing(db.get_conn()) as conn:
        profile_id = _profile_id(conn, None, user_id)
        end = clock.utcnow().strftime("%Y-%m-%dT23:59:59")
        start_dt = clock.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        import datetime as _dt
        start_dt = start_dt - _dt.timedelta(days=days - 1)
        start = start_dt.strftime("%Y-%m-%dT00:00:00")
        history = conn.execute(
            "SELECT substr(h.accessed_at, 1, 10) AS day, COUNT(*) AS cnt "
            "FROM reading_history h JOIN dramas d ON d.id = h.drama_id "
            "WHERE h.profile_id = ? AND h.accessed_at >= ? AND h.accessed_at <= ?" + visible +
            " GROUP BY day", [profile_id, start, end] + vparams).fetchall() if profile_id else []
        chapter_days = conn.execute(
            "SELECT substr(m.read_at, 1, 10) AS day, COUNT(*) AS cnt "
            "FROM chapter_marks m JOIN dramas d ON d.id = m.drama_id "
            "WHERE m.user_id = ? AND m.read_at >= ? AND m.read_at <= ?" + visible +
            " GROUP BY day", [user_id, start, end] + vparams).fetchall()
        titles_q = conn.execute(
            "SELECT COUNT(DISTINCT h.drama_id) AS n FROM reading_history h "
            "JOIN dramas d ON d.id = h.drama_id "
            "WHERE h.profile_id = ? AND h.accessed_at >= ? AND h.accessed_at <= ?" + visible,
            [profile_id, start, end] + vparams).fetchone() if profile_id else None
    # Combine history and chapter counts by day.
    by_day: dict[str, int] = {}
    for r in history:
        by_day[r["day"]] = by_day.get(r["day"], 0) + r["cnt"]
    for r in chapter_days:
        by_day[r["day"]] = by_day.get(r["day"], 0) + r["cnt"]
    heatmap = [{"day": d, "count": c} for d, c in sorted(by_day.items())]
    return {
        "days": days,
        "heatmap": heatmap,
        "active_days": len(by_day),
        "titles_read": titles_q["n"] if titles_q else 0,
        "chapters_read": sum(r["cnt"] for r in chapter_days),
    }
