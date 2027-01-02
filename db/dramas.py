"""Dramas: create, update, delete and list a library title, the visibility
filter every drama query shares, the library-wide stats and line search, and
a title's custom tags."""

import contextlib
from lib import clock
import os
import re
import shutil

import db


_COLUMN_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_UPDATE_REFUSED = ("id", "created_at", "created_by_user_id")


def _check_columns(conn, keys, refused=()):
    """Raises ValueError naming the first key that is not a plain identifier
    or a real `dramas` column, so kwarg keys are safe to interpolate even if
    a caller forgot its whitelist. Columns are read per call so one added by
    an `init_db` migration is always seen."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(dramas)")}
    for key in keys:
        if (not _COLUMN_NAME.fullmatch(key) or key not in columns
                or key in refused):
            raise ValueError(f"not a drama column: {key!r}")


def create_drama(**fields) -> int:
    if fields.get("series_id") is not None:
        # User decision: only a whole series, or a drama
        # with no series, can be private.
        fields["is_private"] = 0
    with contextlib.closing(db.get_conn()) as conn:
        fields.setdefault("status", "not started")
        fields.setdefault("hallucination_silence_sec", 0)  # older databases' column default is 2
        # NULL means "never chosen" (transcribe_options_service.effective_separate_vocals); the
        # column's own default of 0 would read as an explicit Off.
        fields.setdefault("separate_vocals_first", None)
        # The column's own default is 300 in every library, which would pin each new title to the
        # old app default instead of letting it follow _DEFAULT_TUNING.
        fields.setdefault("min_silence_ms", None)
        # Likewise the column's own default of 1.0 s, the old hard-sub default; NULL follows the current one.
        fields.setdefault("hardsub_interval_sec", None)
        now = clock.utcnow().isoformat()
        fields["created_at"] = now
        fields["updated_at"] = now
        _check_columns(conn, fields)
        cols = ", ".join(fields.keys())
        placeholders = ", ".join("?" for _ in fields)
        cur = conn.execute(f"INSERT INTO dramas ({cols}) VALUES ({placeholders})",
                            list(fields.values()))
        new_id = db.inserted_id(cur)
        db.claim_new_drama_folder(new_id)   # raising here rolls the insert back
        conn.commit()
    return new_id


# Joining a series cleared a title's own private flag, so a title that leaves a private series
# takes the flag back: without it, leaving would show the title to everyone.
PRIVATE_ON_LEAVING_SQL = (
    "is_private = CASE WHEN EXISTS (SELECT 1 FROM series s WHERE s.id = dramas.series_id "
    "AND COALESCE(s.is_private, 0) = 1) THEN 1 ELSE COALESCE(is_private, 0) END")


def update_drama(drama_id: int, **fields):
    if fields:
        db.update_drama_if(drama_id, fields, {})


def update_drama_if(drama_id: int, fields: dict, was: dict, only_if: str = "", params=()) -> bool:
    """update_drama, only while every `was` column still holds the value the
    caller read, in one statement, so a change saved in between is never
    overwritten. `only_if` is a further condition on the row, SQL fixed by the
    caller, with its `params`. False when one of them fails, or the title is
    gone."""
    fields = dict(fields)
    if fields.get("series_id") is not None:
        fields["is_private"] = 0    # as in create_drama
    if "translation_engine" in fields:
        # Only creation stamps an engine nobody chose; callers write it later only to set one.
        fields.setdefault("translation_engine_chosen", 1)
    fields["updated_at"] = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        _check_columns(conn, fields, _UPDATE_REFUSED)
        _check_columns(conn, was)
        sets = [f"{k} = ?" for k in fields]
        if "series_id" in fields and "is_private" not in fields:
            sets.append(db.PRIVATE_ON_LEAVING_SQL)
        unchanged = "".join(f" AND {k} IS ?" for k in was)
        also = f" AND ({only_if})" if only_if else ""
        cur = conn.execute(f"UPDATE dramas SET {', '.join(sets)} WHERE id = ?{unchanged}{also}",
                           [*fields.values(), drama_id, *was.values(), *params])
        if cur.rowcount and "series_id" in fields:
            db.unlink_speakers_of_other_series(conn, drama_id)
        conn.commit()
        return cur.rowcount > 0


# Fixed literal columns: the names are interpolated into the statement.
BLANK_FILLABLE = ("title_zh", "title_en", "author", "release_date", "summary", "episode_number")


def fill_blank_fields(drama_id: int, values: dict) -> list:
    """Writes each BLANK_FILLABLE value only where that column is still
    blank, each in one conditional statement, so text typed between a read
    and this write is never overwritten. Returns the columns written."""
    filled = []
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        for col in BLANK_FILLABLE:
            value = values.get(col)
            if not value:
                continue
            cur = conn.execute(
                f"UPDATE dramas SET {col} = ?, updated_at = ? "
                f"WHERE id = ? AND TRIM(COALESCE({col}, '')) = ''", (value, now, drama_id))
            if cur.rowcount:
                filled.append(col)
        conn.commit()
    return filled


def set_media_hash_if_unchanged(drama_id: int, media_hash: str, audio, video) -> bool:
    """Records the hash of files read earlier, only while the title still names those files and has no hash, so a
    scan can't overwrite media installed while it was reading. Leaves updated_at alone: it orders the recent shelf."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE dramas SET media_hash = ? WHERE id = ? AND media_hash IS NULL "
                           "AND audio_filename IS ? AND source_video_filename IS ?",
                           (media_hash, drama_id, audio, video))
        conn.commit()
        return cur.rowcount > 0


def restore_source_video(drama_id: int, name: str) -> None:
    """Names a restored video again only while the title has none, so a video added meanwhile stays."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE dramas SET source_video_filename = ? WHERE id = ? AND source_video_filename IS NULL",
                     (name, drama_id))
        conn.commit()


def clear_media_hash(drama_id: int) -> None:
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE dramas SET media_hash = NULL WHERE id = ?", (drama_id,))
        conn.commit()


def clear_source_video(drama_id: int, name: str) -> None:
    """Forgets the source video only while it still names `name`, so a video uploaded meanwhile stays. The hash
    described that video, so it goes too; the next scan hashes what is left."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE dramas SET source_video_filename = NULL, media_hash = NULL "
                     "WHERE id = ? AND source_video_filename = ?",
                     (drama_id, name))
        conn.commit()


def save_run_summary(drama_id: int, summary: str, *, replacing: str | None) -> None:
    """Stores the episode summary a translation run wrote, only while the title still holds
    `replacing`, so one typed while the engine was answering stays. episode_summary_by_run
    keeps the same text: a stored summary that differs from it is the person's."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE dramas SET episode_summary = ?, episode_summary_by_run = ?, updated_at = ? "
                     "WHERE id = ? AND episode_summary IS ?",
                     (summary, summary, clock.utcnow().isoformat(), drama_id, replacing))
        conn.commit()


def assign_series_if_none(drama_id: int, series_id: int) -> bool:
    """Puts a drama in a series only while it is in none, in one statement,
    so a series chosen meanwhile elsewhere is never replaced. Nobody picked
    this series by hand, so it must have the drama's own owner and privacy:
    joining it then shows the drama to no one new and hides it from no one.
    Clears the drama's own private flag, as every series assignment does."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            "UPDATE dramas SET series_id = ?, is_private = 0, updated_at = ? "
            "WHERE id = ? AND series_id IS NULL AND EXISTS (SELECT 1 FROM series s "
            "WHERE s.id = ? AND s.owner_user_id IS dramas.owner_user_id "
            "AND COALESCE(s.is_private, 0) = COALESCE(dramas.is_private, 0))",
            (series_id, clock.utcnow().isoformat(), drama_id, series_id))
        conn.commit()
        return cur.rowcount > 0


def set_status_if(drama_id: int, expected: str, new: str) -> bool:
    """Changes the status only while it is still `expected`, in one statement,
    so a concurrent dub or export that set a later status is never undone."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            "UPDATE dramas SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
            (new, clock.utcnow().isoformat(), drama_id, expected))
        conn.commit()
        return cur.rowcount > 0


def set_status_unless(drama_id: int, new: str, unless: tuple) -> bool:
    """Changes the status unless it is one of `unless`, in one statement, so a
    later stage that lands after the caller's own check is never undone."""
    marks = ",".join("?" * len(unless))
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            f"UPDATE dramas SET status = ?, updated_at = ? "
            f"WHERE id = ? AND COALESCE(status, '') NOT IN ({marks})",
            (new, clock.utcnow().isoformat(), drama_id, *unless))
        conn.commit()
        return cur.rowcount > 0


LATER_THAN_TRANSLATED = ("dubbed", "exported")


def promote_to_translated(drama_id: int, expected: str | None = None) -> bool:
    """Sets "translated" in one statement, only while every line with source
    text has a translation and the status is `expected` (when None: anything
    before "dubbed"). A blanking edit, dub or export that lands after the
    caller's own checks then wins instead of being overwritten."""
    if expected is None:
        status_ok, args = "COALESCE(status, '') NOT IN (?, ?)", db.LATER_THAN_TRANSLATED
    else:
        status_ok, args = "status = ?", (expected,)
    with contextlib.closing(db.get_conn()) as conn:
        # The same blank rule as translation_finish.untranslated_line_count
        # (str.strip), which SQLite's TRIM does not match for CJK spaces.
        conn.create_function("has_text", 1, lambda s: int(bool((s or "").strip())),
                             deterministic=True)
        cur = conn.execute(
            f"UPDATE dramas SET status = 'translated', updated_at = ? WHERE id = ? AND {status_ok} "
            "AND NOT EXISTS (SELECT 1 FROM lines WHERE lines.drama_id = dramas.id "
            "AND has_text(lines.zh) AND NOT has_text(lines.en))",
            (clock.utcnow().isoformat(), drama_id, *args))
        conn.commit()
        return cur.rowcount > 0


# The edit log outlives its title so the corrections report keeps counting it: the
# rows are detached (drama_id NULL, which the cascade leaves alone) and keep the
# old id and name, which a restore of the title uses to take them back.
EDIT_LOG_TABLES = ("edit_samples", "source_edits")


def delete_drama(drama_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        for table in EDIT_LOG_TABLES:
            conn.execute(
                f"UPDATE {table} SET drama_id = NULL, line_id = NULL, deleted_drama_id = ?, "
                "deleted_title = (SELECT COALESCE(NULLIF(title_en, ''), title_zh) FROM dramas "
                "WHERE id = ?) WHERE drama_id = ?", (drama_id, drama_id, drama_id))
        conn.execute("DELETE FROM dramas WHERE id = ?", (drama_id,))
        # The checkpoint/cache/provenance tables are keyed by drama (no foreign key): a checkpoint scope
        # is "<kind>:<drama_id>:<digest>".
        conn.execute("DELETE FROM line_provenance WHERE drama_id = ?", (drama_id,))
        conn.execute("DELETE FROM title_glossary_series WHERE drama_id = ?", (drama_id,))
        conn.execute("DELETE FROM job_checkpoints WHERE scope LIKE ?", (f"%:{int(drama_id)}:%",))
        conn.commit()
    d = os.path.join(db.DRAMAS_DIR, str(drama_id))
    if os.path.isdir(d):
        shutil.rmtree(d)


# Every drama row also carries its series' instructions as
# series_instructions, so any drama_meta handed to the translation prompt
# already has both levels -- Workspace, CLI and bulk translate all build
# drama_meta from get_drama()/list_dramas(), and nothing else has to thread
# the series lookup through. A subquery rather than a JOIN keeps every
# existing unqualified column name in list_dramas' filters unambiguous.
#
# Same trick for previous_episode_summary -- the immediately
# preceding episode's stored running summary (the sibling row in the same
# series whose episode_number is the largest one strictly less than this
# row's own). Only resolves when BOTH this row and a sibling have
# episode_number set -- a drama with no ordering has no reliable
# "previous" to feed forward, so it gets NULL/"" here rather than guessing.
_DRAMA_SELECT = ("SELECT dramas.*, (SELECT series.instructions FROM series "
                 "WHERE series.id = dramas.series_id) AS series_instructions, "
                 "(SELECT d2.episode_summary FROM dramas d2 "
                 "WHERE d2.series_id = dramas.series_id AND d2.episode_number IS NOT NULL "
                 "AND dramas.episode_number IS NOT NULL AND d2.episode_number < dramas.episode_number "
                 "ORDER BY d2.episode_number DESC LIMIT 1) AS previous_episode_summary "
                 "FROM dramas")


def get_drama(drama_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute(f"{_DRAMA_SELECT} WHERE id = ?", (drama_id,)).fetchone()
    return dict(row) if row else None


def count_dramas_owned_by(user_id: int) -> int:
    with contextlib.closing(db.get_conn()) as conn:
        return conn.execute("SELECT COUNT(*) FROM dramas WHERE owner_user_id = ?", (user_id,)).fetchone()[0]


def has_at_least_dramas(n: int) -> bool:
    """Stops counting at n, so a large library costs no more than a small one."""
    with contextlib.closing(db.get_conn()) as conn:
        return conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM dramas LIMIT ?)", (n,)).fetchone()[0] >= n


def earlier_episode_summaries(drama_id: int) -> list:
    """[(episode_number, summary)] of the episodes of this drama's series that come
    before it, oldest first, leaving out the one just before it (that one reaches
    the prompt as previous_episode_summary). Strictly lower episode numbers only,
    so a later episode's summary can never reach this episode's translation.
    Empty when the drama has no series or no episode number."""
    drama = db.get_drama(drama_id)
    if not drama or drama.get("series_id") is None or drama.get("episode_number") is None:
        return []
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT episode_number, episode_summary FROM dramas WHERE series_id = ? "
            "AND episode_number IS NOT NULL AND episode_number < ? ORDER BY episode_number",
            (drama["series_id"], drama["episode_number"])).fetchall()
    # The previous episode is the highest-numbered row, whether or not it has a summary.
    previous_number = rows[-1][0] if rows else None
    return [(r[0], r[1].strip()) for r in rows
            if (r[1] or "").strip() and r[0] != previous_number]


def hidden_series_sql(alias: str, mode: str) -> str:
    """WHERE fragment for the Library's hidden-series view. "exclude": titles of a series switched
    to hidden are left out; "only": just those; anything else: no filter.
    `alias` is a trusted literal, never user input."""
    hidden = (f"COALESCE((SELECT s.hidden_from_library FROM series s WHERE s.id = {alias}.series_id), 0)")
    return {"exclude": f"{hidden} = 0", "only": f"{hidden} = 1"}.get(mode, "1")


def drama_visible_sql(alias: str, visible_to: int):
    """(sql, params): a WHERE fragment true when the drama row `alias` is
    visible to user `visible_to`. Same rule as
    ownership_service._visible: the series owner sees every drama in their
    series; a private series hides its dramas from everyone else (drama
    ownership doesn't override it); otherwise the drama's owner, or anyone
    when it isn't private. `alias` is a trusted literal, never user input."""
    return ((f"(EXISTS (SELECT 1 FROM series s WHERE s.id = {alias}.series_id"
             " AND s.owner_user_id = ?)"
             f" OR (NOT EXISTS (SELECT 1 FROM series s WHERE s.id = {alias}.series_id"
             " AND COALESCE(s.is_private, 0) = 1)"
             f" AND ({alias}.owner_user_id = ? OR COALESCE({alias}.is_private, 0) = 0)))"),
            [visible_to, visible_to])


def _contains_pattern(term: str) -> str:
    """LIKE pattern for "contains term" where % and _ in the term are literal;
    pair with ESCAPE '\\' in the query."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _fold_if_needed(conn, term: str) -> tuple:
    """(term, SQL column wrapper). SQLite's LIKE only ignores ASCII case, so
    a term with a cased non-ASCII letter (é, Ä, Ж) compares casefolded
    text; anything else, CJK included, keeps the plain fast LIKE."""
    if not any(not c.isascii() and c.lower() != c.upper() for c in term):
        return term, "{}"
    conn.create_function("baihe_casefold", 1,
                         lambda s: s.casefold() if isinstance(s, str) else s,
                         deterministic=True)
    return term.casefold(), "baihe_casefold({})"


# Only what every viewer of a title already sees on it: never personal_notes (old private
# notes, moved per profile but left in the column) or anything kept per account.
_TITLE_SEARCH_COLUMNS = (
    "title_zh", "title_en", "summary", "author", "author_romanized", "studio",
    "studio_romanized", "voice_actors", "voice_actors_romanized", "custom_tags",
    "(SELECT series.name FROM series WHERE series.id = dramas.series_id)")


def list_dramas(search: str = "", studio: str = "", author: str = "",
                 voice_actor: str = "", status: str = "", source_language: str = "",
                 media_type: str = "", visible_to: int | None = None, hidden_series: str = "include"):
    """`hidden_series`: "exclude" or "only" applies the Library's hidden-series view
    (`hidden_series_sql`); the default leaves every title in, for internal callers.
    `visible_to`: a non-admin user id; when set, only
    dramas that user may see are returned (any drama in a series they own;
    otherwise, outside a private series, their own or non-private ones).
    None = unfiltered. The rule itself lives in
    services/ownership_service.py; admins/local owner pass None."""
    with contextlib.closing(db.get_conn()) as conn:
        query = f"{_DRAMA_SELECT} WHERE 1=1 AND {db.hidden_series_sql('dramas', hidden_series)}"
        params = []
        if visible_to is not None:
            clause, extra = db.drama_visible_sql("dramas", visible_to)
            query += " AND " + clause
            params.extend(extra)
        if search:
            search, col = _fold_if_needed(conn, search)
            query += " AND (" + " OR ".join(
                f"{col.format(c)} LIKE ? ESCAPE '\\'" for c in _TITLE_SEARCH_COLUMNS) + ")"
            params += [_contains_pattern(search)] * len(_TITLE_SEARCH_COLUMNS)
        if studio:
            query += " AND studio = ?"
            params.append(studio)
        if author:
            query += " AND author = ?"
            params.append(author)
        if voice_actor:
            # A narrowing pass only: the exact entry is matched below.
            query += " AND voice_actors LIKE ? ESCAPE '\\'"
            params.append(_contains_pattern(voice_actor))
        if status:
            query += " AND status = ?"
            params.append(status)
        if source_language:
            query += " AND source_language = ?"
            params.append(source_language)
        if media_type:
            query += " AND media_type = ?"
            params.append(media_type)
        query += " ORDER BY created_at DESC"
        rows = conn.execute(query, params).fetchall()
    dramas = [dict(r) for r in rows]
    if voice_actor:
        # The filter is picked from the comma-separated names, so "Li" must
        # not also match "Lin Yu".
        dramas = [d for d in dramas
                  if voice_actor in {v.strip() for v in (d.get("voice_actors") or "").split(",")}]
    return dramas


def list_dramas_by_series(series_id: int):
    """Every drama in a series, across every media_type -- the
    series-level view: a manga project and a video project already share
    one glossary/character list under the hood (series_characters and
    glossary_terms are keyed by series_id, not drama_id/media_type); this
    is the query that surfaces that sharing as one grouped list instead
    of unrelated Library rows. Uses _DRAMA_SELECT like every other
    drama-list function, so a row from here carries series_instructions
    too if it's ever used to build a drama_meta, same guarantee
    list_dramas()/get_drama() already give.

    Order: newest first (created_at DESC), same as list_dramas() -- UNLESS
    the episode_number is actually in use somewhere in this series,
    in which case it's the real ordering signal and takes over (ascending,
    reading order), with any not-yet-numbered sibling sorted after the
    numbered ones rather than crashing or getting silently interleaved.
    An existing series with no episode numbers set at all keeps its old
    created_at order exactly -- this never reorders a series that hasn't
    opted in."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            f"{_DRAMA_SELECT} WHERE series_id = ? ORDER BY created_at DESC", (series_id,)).fetchall()
    return _order_series_dramas([dict(r) for r in rows])


def _order_series_dramas(dramas: list) -> list:
    if any(d.get("episode_number") is not None for d in dramas):
        dramas.sort(key=lambda d: (d.get("episode_number") is None, d.get("episode_number")))
    return dramas


def list_dramas_by_series_ids(series_ids) -> dict:
    """`list_dramas_by_series` for many series in one query (and the same
    per-series order): {series_id: [drama, ...]}. A series with no dramas has
    no key."""
    series_ids = list(dict.fromkeys(series_ids))
    grouped = {}
    # Chunked to stay under SQLite's bound-variable limit.
    with contextlib.closing(db.get_conn()) as conn:
        for i in range(0, len(series_ids), 500):
            chunk = series_ids[i:i + 500]
            rows = conn.execute(
                f"{_DRAMA_SELECT} WHERE series_id IN ({','.join('?' * len(chunk))}) "
                "ORDER BY created_at DESC", chunk).fetchall()
            for r in rows:
                grouped.setdefault(r["series_id"], []).append(dict(r))
    return {sid: _order_series_dramas(ds) for sid, ds in grouped.items()}


def get_library_stats(visible_to: int | None = None, hidden_series: str = "include"):
    """`visible_to` (auth B2): count only the dramas (and their lines) that
    user may see; None = the whole library. `hidden_series`: see `list_dramas`."""
    clauses, params = [], []
    if visible_to is not None:
        clause, params = db.drama_visible_sql("d", visible_to)
        clauses.append(clause)
    if hidden_series in ("exclude", "only"):
        clauses.append(db.hidden_series_sql("d", hidden_series))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    lines_from = ("FROM lines JOIN dramas d ON d.id = lines.drama_id" + where) if where \
        else "FROM lines"
    lines_where = " AND " if where else " WHERE "
    with contextlib.closing(db.get_conn()) as conn:
        total_dramas = conn.execute(f"SELECT COUNT(*) FROM dramas d{where}", params).fetchone()[0]
        by_status = conn.execute(f"SELECT status, COUNT(*) as n FROM dramas d{where} GROUP BY status",
                                 params).fetchall()
        by_media_type = conn.execute(f"SELECT media_type, COUNT(*) as n FROM dramas d{where} "
                                     "GROUP BY media_type", params).fetchall()
        total_lines = conn.execute(f"SELECT COUNT(*) {lines_from}", params).fetchone()[0]
        translated_lines = conn.execute(
            f"SELECT COUNT(*) {lines_from}{lines_where}lines.en IS NOT NULL AND lines.en != ''",
            params).fetchone()[0]
    return {
        "total_dramas": total_dramas,
        "by_status": {r["status"]: r["n"] for r in by_status},
        "by_media_type": {r["media_type"]: r["n"] for r in by_media_type},
        "total_lines": total_lines,
        "translated_lines": translated_lines,
    }


def list_dramas_recently_active(n: int = 10, visible_to: int | None = None, hidden_series: str = "include"):
    clauses, params = [], []
    if visible_to is not None:
        clause, params = db.drama_visible_sql("dramas", visible_to)
        clauses.append(clause)
    if hidden_series in ("exclude", "only"):
        clauses.append(db.hidden_series_sql("dramas", hidden_series))
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(f"SELECT * FROM dramas{where} ORDER BY updated_at DESC LIMIT ?",
                            params + [n]).fetchall()
    return [dict(r) for r in rows]


# Answered from idx_lines_drama_en (db/schema.py) alone, without reading the line rows.
LINE_PROGRESS_SQL = ("SELECT drama_id, COUNT(*) AS n, "
                     "SUM(CASE WHEN TRIM(COALESCE(en, '')) != '' THEN 1 ELSE 0 END) AS done "
                     "FROM lines GROUP BY drama_id")


def line_progress_by_drama() -> dict:
    """{drama_id: (line_count, translated_count)} for every drama with lines,
    in one query, for the Library list's per-title progress."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(LINE_PROGRESS_SQL).fetchall()
    return {r["drama_id"]: (r["n"], r["done"] or 0) for r in rows}


def drama_has_translated_lines(drama_id: int) -> bool:
    with contextlib.closing(db.get_conn()) as conn:
        return conn.execute("SELECT 1 FROM lines WHERE drama_id = ? AND en IS NOT NULL AND en != '' "
                            "LIMIT 1", (drama_id,)).fetchone() is not None


def search_lines_globally(query: str, limit: int = 100, visible_to: int | None = None):
    """Searches zh/en text across every drama's lines, returns results
    with the parent drama's title attached, for the Library tab's
    global search -- not scoped to one drama like the Reader tab is.
    Newest titles first, so a capped answer isn't filled by the oldest. CROSS JOIN keeps
    dramas the outer loop whatever the planner's statistics say, so the newest-first order
    comes from walking titles and the LIMIT stops the scan instead of sorting every match.
    `visible_to` (auth B2): only dramas that user may see."""
    visible, vparams = "", []
    if visible_to is not None:
        clause, vparams = db.drama_visible_sql("d", visible_to)
        visible = " AND " + clause
    with contextlib.closing(db.get_conn()) as conn:
        query, col = _fold_if_needed(conn, query)
        like = _contains_pattern(query)
        rows = conn.execute(f"""
            SELECT l.drama_id, l.idx, l.zh, l.en, d.title_en, d.title_zh
            FROM dramas d CROSS JOIN lines l
            WHERE l.drama_id = d.id
              AND ({col.format("l.zh")} LIKE ? ESCAPE '\\'
                   OR {col.format("l.en")} LIKE ? ESCAPE '\\'){visible}
            ORDER BY d.id DESC, l.idx
            LIMIT ?
        """, [like, like] + vparams + [limit]).fetchall()
    return [dict(r) for r in rows]


# Personal organizational tags, kept in custom_tags alongside any
# user-defined ones -- deliberately separate from dramas.status, which
# tracks pipeline progress, not how the person is organizing their list.
ORGANIZATIONAL_TAGS = ("Favorite", "On Hold", "Plan to Translate")
# Set on a title whose chapters were all merged into another, so the Library
# shows which empty titles are left to delete and the extension's automatic
# title match stops sending new chapters to it.
MERGED_TAG = "Merged"


def has_custom_tag(drama: dict, tag: str) -> bool:
    """Case-insensitive, so a hand-typed "favorite" counts as Favorite."""
    return tag.lower() in (t.strip().lower() for t in (drama.get("custom_tags") or "").split(","))


def set_custom_tag(drama_id: int, tag: str, present: bool):
    """Adds or removes one tag from a drama's custom_tags, leaving every
    other tag (and every other column) untouched."""
    drama = db.get_drama(drama_id)
    if not drama:
        return
    tags = [t.strip() for t in (drama.get("custom_tags") or "").split(",")
            if t.strip() and t.strip().lower() != tag.lower()]
    if present:
        tags.append(tag)
    db.update_drama(drama_id, custom_tags=", ".join(tags))


def series_title_stats(visible_to=None) -> dict:
    """{series_id: (number of its titles `visible_to` may see, id of the oldest of those with cover
    art or None)}, for every series that has such a title."""
    vis_sql, vis_params = ("1", []) if visible_to is None \
        else db.drama_visible_sql("d", visible_to)
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT d.series_id, COUNT(*), "
            "MIN(CASE WHEN COALESCE(d.cover_art_filename, '') != '' THEN d.id END) "
            f"FROM dramas d WHERE d.series_id IS NOT NULL AND {vis_sql} GROUP BY d.series_id",
            vis_params).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}
