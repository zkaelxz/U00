"""Auth storage: users, permissions, sessions and the audit log, plus the
ownership and sharing fields of dramas and series and the Series page's
series writes (rename, delete, copying glossary terms). The tables are
created by db.init_db."""

import contextlib
import json
from lib import clock
import time

import db


# ---------------------------------------------------------------------------
# Auth storage (users, permissions, sessions, audit log).
# Plain data access only; policy lives in services/auth_service.py. Every
# writable column is whitelisted here because the UPDATE is built from keys.
# ---------------------------------------------------------------------------

_USER_WRITABLE = ("google_sub", "email", "display_name", "is_admin", "is_active",
                  "share_by_default", "monthly_paid_cap_usd")


def auth_create_user(email: str, display_name: str = "", is_admin: bool = False) -> int:
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            # share_by_default is explicit: a database from before new items
            # became private by default has the column with DEFAULT 1.
            "INSERT INTO users (email, display_name, is_admin, is_active, share_by_default, "
            "created_at) VALUES (?, ?, ?, 1, 0, ?)",
            (email, display_name or "", int(bool(is_admin)),
             time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
        conn.commit()
        return db.inserted_id(cur)


def auth_update_user(user_id: int, **fields) -> bool:
    bad = set(fields) - set(_USER_WRITABLE)
    if bad:
        raise ValueError(f"not a writable user field: {sorted(bad)}")
    if not fields:
        return False
    sets = ", ".join(f"{k} = ?" for k in fields)   # keys are whitelisted above
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(f"UPDATE users SET {sets} WHERE id = ?", (*fields.values(), user_id))
        conn.commit()
        return cur.rowcount > 0


def auth_bind_google_sub(user_id: int, google_sub: str) -> bool:
    """Sets the user's Google subject only while it is unset, in the UPDATE
    itself, so two first sign-ins racing for one account can't both bind.
    False when the user is already bound (or missing)."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE users SET google_sub = ? WHERE id = ? AND google_sub IS NULL",
                           (google_sub, user_id))
        conn.commit()
        return cur.rowcount > 0

def get_item_ownership(kind: str, item_id: int):
    """The ownership fields of one drama or series, or None
    if it doesn't exist. For a drama, `series_is_private` and
    `series_owner_user_id` are included."""
    with contextlib.closing(db.get_conn()) as conn:
        if kind == "drama":
            row = conn.execute(
                "SELECT d.id, d.owner_user_id, COALESCE(d.is_private, 0) AS is_private, d.series_id, "
                "COALESCE(s.is_private, 0) AS series_is_private, "
                "s.owner_user_id AS series_owner_user_id "
                "FROM dramas d LEFT JOIN series s ON s.id = d.series_id WHERE d.id = ?",
                (item_id,)).fetchone()
        elif kind == "series":
            row = conn.execute("SELECT id, owner_user_id, COALESCE(is_private, 0) AS is_private "
                               "FROM series WHERE id = ?", (item_id,)).fetchone()
        else:
            raise ValueError(f"unknown ownership kind: {kind!r}")
    return dict(row) if row else None


# A drama "owned by someone else" than series `s`. A PC-made drama (owner NULL) counts as someone
# else's in a member's series: hidden there, it would vanish for everyone else.
_OTHERS_DRAMA_SQL = "d.owner_user_id IS NOT s.owner_user_id"


def assign_drama_series(drama_id: int, series_id: int, allow_others_dramas: bool = False,
                        share_private: bool = False, fields: dict | None = None,
                        was: dict | None = None) -> bool:
    """Moves a drama into a series in one conditional write,
    so it can't race either of them being made private. Refused (False) when
    the series is private and the drama belongs to someone other than the
    series owner, and when a private drama would join a shared series, where
    everyone sees it. Also clears the drama's own private flag (user decision
    4). False also for an unknown drama or series. `allow_others_dramas` (an
    admin) skips the first refusal, `share_private` (the person agreed) the
    second. `fields` are saved with the move or not at all, and only while
    `was` holds (db.update_drama_if)."""
    refusals, params = ["EXISTS (SELECT 1 FROM series s WHERE s.id = ?)"], [series_id]
    if not allow_others_dramas:
        refusals.append("NOT EXISTS (SELECT 1 FROM series s, dramas d WHERE s.id = ? AND d.id = ? "
                        f"AND COALESCE(s.is_private, 0) = 1 AND {_OTHERS_DRAMA_SQL})")
        params += [series_id, drama_id]
    if not share_private:
        refusals.append("NOT (EXISTS (SELECT 1 FROM series s WHERE s.id = ? AND COALESCE(s.is_private, 0) = 0) "
                        "AND (COALESCE(is_private, 0) = 1 OR EXISTS (SELECT 1 FROM series s "
                        "WHERE s.id = dramas.series_id AND COALESCE(s.is_private, 0) = 1)))")
        params.append(series_id)
    return db.update_drama_if(drama_id, {**(fields or {}), "series_id": series_id}, was or {},
                              " AND ".join(refusals), params)


def unassign_drama_series(drama_id: int, fields: dict | None = None, was: dict | None = None) -> bool:
    """Parity P11: takes a drama out of its series in one write. A drama
    leaving a private series becomes private itself (assigning cleared its
    own flag, so otherwise it would turn visible to everyone). False for an
    unknown drama. `fields` and `was`: as in assign_drama_series."""
    return db.update_drama_if(drama_id, {**(fields or {}), "series_id": None}, was or {})


def set_item_private(kind: str, item_id: int, private: bool,
                     allow_others_dramas: bool = False) -> bool:
    """Field-scoped write of is_private only. Making private
    is one conditional write, so it can't race a drama being moved: a
    series is refused while it holds another user's drama, a drama while
    it is in a series. False when refused or the item doesn't exist.
    `allow_others_dramas` (an admin) lets a series go private anyway."""
    if kind == "series" and allow_others_dramas:
        guard, table = "1", "series"
    elif kind == "series":
        guard = ("NOT EXISTS (SELECT 1 FROM dramas d, series s WHERE s.id = series.id "
                 f"AND d.series_id = s.id AND {_OTHERS_DRAMA_SQL})")
        table = "series"
    elif kind == "drama":
        guard, table = "series_id IS NULL", "dramas"
    else:
        raise ValueError(f"unknown ownership kind: {kind!r}")
    sql = f"UPDATE {table} SET is_private = ? WHERE id = ?"
    if private:
        sql += f" AND {guard}"
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(sql, (int(bool(private)), item_id))
        conn.commit()
        return cur.rowcount > 0


def set_item_owner(kind: str, item_id: int, owner_user_id, expected_owner_user_id) -> dict | None:
    """Field-scoped write of owner_user_id only, applied only while the owner
    is still `expected_owner_user_id` (the one the caller's rule was checked
    on), so a change made in between is never overwritten. A drama is also
    never given to someone other than the owner of the private series it is
    in, checked in the same write so a series made private (or a move into
    one) in between can't slip past. A private series takes along the dramas
    its old owner has in it: only its owner sees what it holds, so a drama
    left behind would vanish for the person who still owns it. Other people's
    dramas, and those made at the PC, keep their owner. Returns
    {"titles_moved": those dramas' ids}, or None for an unknown item, an
    owner that changed, or that series."""
    table = {"series": "series", "drama": "dramas"}.get(kind)
    if table is None:
        raise ValueError(f"unknown ownership kind: {kind!r}")
    sql = f"UPDATE {table} SET owner_user_id = ? WHERE id = ? AND owner_user_id IS ?"
    params = [owner_user_id, item_id, expected_owner_user_id]
    if kind == "drama" and owner_user_id is not None:
        sql += (" AND NOT EXISTS (SELECT 1 FROM series s WHERE s.id = dramas.series_id "
                "AND COALESCE(s.is_private, 0) = 1 AND s.owner_user_id IS NOT ?)")
        params.append(owner_user_id)
    titles = []
    with contextlib.closing(db.get_conn()) as conn:
        if conn.execute(sql, params).rowcount == 0:
            return None
        if kind == "series" and expected_owner_user_id not in (None, owner_user_id):
            titles = [r["id"] for r in conn.execute(
                "SELECT d.id FROM dramas d JOIN series s ON s.id = d.series_id WHERE s.id = ? "
                "AND COALESCE(s.is_private, 0) = 1 AND d.owner_user_id = ? ORDER BY d.id",
                (item_id, expected_owner_user_id))]
            conn.executemany("UPDATE dramas SET owner_user_id = ? WHERE id = ?",
                             [(owner_user_id, t) for t in titles])
        conn.commit()
    return {"titles_moved": titles}


def series_has_unowned_drama(series_id: int) -> bool:
    """Whether a series holds a drama with no owner (made at the PC)."""
    with contextlib.closing(db.get_conn()) as conn:
        return conn.execute("SELECT 1 FROM dramas WHERE series_id = ? AND owner_user_id IS NULL "
                            "LIMIT 1", (series_id,)).fetchone() is not None


# ---------------------------------------------------------------------------
# Series page: rename, delete and copying glossary terms between series.
# Each write is one BEGIN IMMEDIATE transaction, so its checks and the write
# see the same rows.
# ---------------------------------------------------------------------------

def _immediate(conn):
    conn.isolation_level = None   # explicit BEGIN/COMMIT
    conn.execute("BEGIN IMMEDIATE")


def rename_series(series_id: int, name: str, key, visible_to=None):
    """Renames a series unless another series has the same `key(name)`
    (the caller's case/width-insensitive comparison). `visible_to` limits
    that comparison to the series a non-admin user sees (None = all), as
    db.list_series does. Returns {"renamed": bool, "clash": other series'
    name or None}; renamed False and no clash means an unknown series.
    Raises sqlite3.IntegrityError for an exact name held by a series outside
    the comparison (series.name is UNIQUE)."""
    sql, params = "SELECT id, name FROM series WHERE id != ?", [series_id]
    if visible_to is not None:
        sql += " AND (owner_user_id = ? OR COALESCE(is_private, 0) = 0)"
        params.append(visible_to)
    wanted = key(name)
    with contextlib.closing(db.get_conn()) as conn:
        _immediate(conn)
        try:
            clash = next((r["name"] for r in conn.execute(sql, params)
                          if key(r["name"]) == wanted), None)
            renamed = False
            if clash is None:
                renamed = conn.execute("UPDATE series SET name = ? WHERE id = ?",
                                       (name, series_id)).rowcount > 0
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return {"renamed": renamed, "clash": clash}


# What deleting a series takes with it or detaches; also what the Series
# page shows. `style_profiles` is the learned style profile, scoped
# 'series:<id>' (no foreign key).
_SERIES_COUNTS_SQL = (
    "SELECT (SELECT COUNT(*) FROM dramas WHERE series_id = s.id) AS titles, "
    "(SELECT COUNT(*) FROM glossary_terms WHERE series_id = s.id) AS glossary_terms, "
    "(SELECT COUNT(*) FROM series_characters WHERE series_id = s.id) AS characters, "
    "(SELECT COUNT(*) FROM translation_memory WHERE series_id = s.id) AS translation_memory, "
    "(SELECT COUNT(*) FROM glossary_dismissals WHERE series_id = s.id) AS dismissals, "
    "(SELECT COUNT(*) FROM word_replacements WHERE series_id = s.id) AS word_replacements, "
    "(SELECT COUNT(*) FROM style_profile WHERE scope = 'series:' || s.id) AS style_profiles, "
    "TRIM(COALESCE(s.instructions, '')) != '' AS has_instructions "
    "FROM series s WHERE s.id = ?")


def _counts(conn, series_id):
    row = conn.execute(_SERIES_COUNTS_SQL, (series_id,)).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["has_instructions"] = bool(out["has_instructions"])
    return out


def series_content_counts(series_id: int, visible_to=None):
    """Counts of what a series holds, plus `title_lines` ({drama_id: line
    count} for its titles) and `title_translated` (the same, lines with
    English), or None for an unknown series. `visible_to`: a
    non-admin user id; `title_lines` then holds only the titles that user
    may see (db.drama_visible_sql)."""
    vis_sql, vis_params = ("1", []) if visible_to is None \
        else db.drama_visible_sql("d", visible_to)
    with contextlib.closing(db.get_conn()) as conn:
        out = _counts(conn, series_id)
        if out is None:
            return None
        lines = conn.execute(
            "SELECT d.id, (SELECT COUNT(*) FROM lines l WHERE l.drama_id = d.id) AS n, "
            "(SELECT COUNT(*) FROM lines l WHERE l.drama_id = d.id AND TRIM(COALESCE(l.en, '')) != '') AS done "
            f"FROM dramas d WHERE d.series_id = ? AND {vis_sql}",
            (series_id, *vis_params)).fetchall()
    out["title_lines"] = {r["id"]: r["n"] for r in lines}
    out["title_translated"] = {r["id"]: r["done"] for r in lines}
    return out


def delete_series(series_id: int, expected=None):
    """Deletes a series in one transaction. Returns None for an unknown
    series; {"deleted": False, "counts": ...} without writing anything when
    `expected` (series_content_counts' counts, read by the caller) no longer
    matches, so nothing added since the caller decided is deleted unseen;
    else {"deleted": True, "counts": ...}.

    Its titles are kept and leave the series: dramas.series_id has no foreign
    key, so it is cleared here, and a title leaving a private series turns
    private itself (as unassign_drama_series does). Drama characters linked
    to its people keep their copied name. The child rows are deleted
    explicitly as well as by ON DELETE CASCADE, because a database created
    before those foreign keys existed doesn't have them, and the style
    profile has none. Touches no files."""
    sc_ids = "(SELECT id FROM series_characters WHERE series_id = ?)"
    with contextlib.closing(db.get_conn()) as conn:
        _immediate(conn)
        try:
            counts = _counts(conn, series_id)
            if counts is None or (expected is not None and any(
                    counts[k] != expected.get(k) for k in counts)):
                conn.execute("ROLLBACK")
                return None if counts is None else {"deleted": False, "counts": counts}
            conn.execute(
                f"UPDATE dramas SET {db.PRIVATE_ON_LEAVING_SQL}, series_id = NULL, "
                "updated_at = ? WHERE series_id = ?", (clock.utcnow().isoformat(), series_id))
            conn.execute(f"UPDATE characters SET series_character_id = NULL WHERE "
                         f"series_character_id IN {sc_ids}", (series_id,))
            conn.execute(f"DELETE FROM voice_suggestion_dismissals WHERE "
                         f"series_character_id IN {sc_ids}", (series_id,))
            for table in ("glossary_terms", "series_characters", "translation_memory",
                          "glossary_dismissals", "word_replacements"):
                conn.execute(f"DELETE FROM {table} WHERE series_id = ?", (series_id,))
            conn.execute("DELETE FROM style_profile WHERE scope = ?", (f"series:{series_id}",))
            conn.execute("DELETE FROM series WHERE id = ?", (series_id,))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return {"deleted": True, "counts": counts}


def update_series_instructions(series_id: int, instructions: str):
    """The series-level project instructions every drama in the
    series inherits (see _DRAMA_SELECT's series_instructions)."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE series SET instructions = ? WHERE id = ?", (instructions, series_id))
        conn.commit()


def set_series_defaults(series_id: int, settings_json) -> bool:
    """Stores a series' default title settings (series_defaults_service
    validates them; None clears). False for an unknown series."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE series SET default_settings = ? WHERE id = ?",
                           (settings_json, series_id))
        conn.commit()
        return cur.rowcount > 0


def get_series_auto_pipeline(series_id: int) -> str | None:
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT auto_pipeline FROM series WHERE id = ?", (series_id,)).fetchone()
    return row[0] if row else None


def set_series_auto_pipeline(series_id: int, state_json: str | None) -> bool:
    """Stores the auto-pipeline state (series_auto_service owns its shape).
    False for an unknown series."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE series SET auto_pipeline = ? WHERE id = ?", (state_json, series_id))
        conn.commit()
        return cur.rowcount > 0


def list_series_auto_pipelines() -> list:
    """[(series_id, state_json)] for every series that has ever stored a state."""
    with contextlib.closing(db.get_conn()) as conn:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT id, auto_pipeline FROM series WHERE auto_pipeline IS NOT NULL ORDER BY id")]


def set_series_speaker_mode(series_id: int, mode: str | None) -> bool:
    """Stores a series' speaker mode (series_service validates it; None means
    auto). False for an unknown series."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE series SET speaker_mode = ? WHERE id = ?", (mode, series_id))
        conn.commit()
        return cur.rowcount > 0


def set_series_streamer(series_id: int, streamer: str | None) -> bool:
    """Stores the streamer name a series is filed under (series_service
    cleans it; None clears). False for an unknown series."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE series SET streamer = ? WHERE id = ?", (streamer, series_id))
        conn.commit()
        return cur.rowcount > 0


def set_series_hidden(series_id: int, hidden: bool) -> bool:
    """Keeps a series' titles out of (or back in) the main Library lists. False for an unknown series."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE series SET hidden_from_library = ? WHERE id = ?", (int(hidden), series_id))
        conn.commit()
        return cur.rowcount > 0


def get_series_speaker_mode(series_id: int) -> str:
    """The series' stored speaker mode, "auto" when unset or unknown."""
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT speaker_mode FROM series WHERE id = ?", (series_id,)).fetchone()
    return (row[0] if row else None) or "auto"


def get_series_speaker_colours(series_id: int) -> dict:
    """{hard-sub colour group: person} stored for a series; {} for none or an unknown series."""
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT speaker_colours FROM series WHERE id = ?", (series_id,)).fetchone()
    try:
        got = json.loads(row["speaker_colours"]) if row and row["speaker_colours"] else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def set_series_speaker_colours(series_id: int, colours: dict) -> bool:
    """Replaces a series' colour-to-person map. False for an unknown series."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("UPDATE series SET speaker_colours = ? WHERE id = ?",
                           (json.dumps(colours, ensure_ascii=False) if colours else None, series_id))
        conn.commit()
        return cur.rowcount > 0


def apply_series_settings(series_id: int, plan: dict, allowed: frozenset) -> bool:
    """Writes {drama_id: {"old": {...}, "new": {...}}} in one transaction.
    Every column named must be in `allowed` (the caller's whitelist of
    title-settings columns: the keys become SQL, so anything else is a
    ValueError before any write). Refused (False, nothing written) when the
    titles in the series, or any planned column's value, differ from the
    plan's: what was previewed is what gets written."""
    for change in plan.values():
        bad = (set(change["old"]) | set(change["new"])) - set(allowed)
        if bad or not all(k.isidentifier() for k in change["new"]):
            raise ValueError(f"not a title setting: {sorted(bad)}")
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        _immediate(conn)
        try:
            ids = {r["id"] for r in conn.execute("SELECT id FROM dramas WHERE series_id = ?",
                                                 (series_id,))}
            if ids != set(plan):
                conn.execute("ROLLBACK")
                return False
            for drama_id, change in plan.items():
                if not change["new"]:
                    continue
                cols = list(change["old"])
                if not cols:
                    raise ValueError("a planned change must name the values it replaces")
                row = conn.execute(f"SELECT {', '.join(cols)} FROM dramas WHERE id = ?",
                                   (drama_id,)).fetchone()
                if any(row[c] != change["old"][c] for c in cols):
                    conn.execute("ROLLBACK")
                    return False
                sets = ", ".join(f"{k} = ?" for k in change["new"])
                if "translation_engine" in change["new"]:
                    sets += ", translation_engine_chosen = 1"   # as in db.update_drama_if
                conn.execute(f"UPDATE dramas SET {sets}, updated_at = ? WHERE id = ?",
                             (*change["new"].values(), now, drama_id))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return True


TERM_COLUMNS = ("term_original", "term_translation", "notes", "category", "policy",
                "enforce_exact", "aliases", "banned_translations")


def copy_series_terms(series_id: int, terms, key, replacements=()) -> dict:
    """Adds `terms` (glossary_terms rows) to a series in one transaction,
    with every column (aliases and banned translations included). A term is
    skipped when the series already has one with the same `key(original)`,
    read inside the transaction, or an earlier term in `terms` had it;
    nothing is overwritten. All or nothing: any error rolls back every
    insert. `replacements` are (find, replace) pairs added in the same
    transaction, ones the series already has (same find text) left as they are.
    Returns {"added": n, "skipped": n, "replacements_added": n}."""
    added = skipped = replacements_added = 0
    with contextlib.closing(db.get_conn()) as conn:
        _immediate(conn)
        try:
            taken = {key(r["term_original"]) for r in conn.execute(
                "SELECT term_original FROM glossary_terms WHERE series_id = ?", (series_id,))}
            for t in terms:
                k = key(t.get("term_original"))
                if not k or k in taken:
                    skipped += 1
                    continue
                taken.add(k)
                values = [t.get(c) for c in db.TERM_COLUMNS]
                values[1] = values[1] or ""
                values[2] = values[2] or ""
                values[5] = int(bool(values[5]))
                cur = conn.execute(
                    f"INSERT INTO glossary_terms (series_id, {', '.join(db.TERM_COLUMNS)}) "
                    f"VALUES (?{', ?' * len(db.TERM_COLUMNS)}) "
                    "ON CONFLICT(series_id, term_original) DO NOTHING", (series_id, *values))
                added += cur.rowcount
                skipped += 1 - cur.rowcount
            for find_text, replace_text in replacements:
                replacements_added += conn.execute(
                    "INSERT INTO word_replacements (series_id, find_text, replace_text) VALUES (?, ?, ?) "
                    "ON CONFLICT(series_id, find_text) DO NOTHING",
                    (series_id, find_text, replace_text)).rowcount
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return {"added": added, "skipped": skipped, "replacements_added": replacements_added}


def list_item_sharing(limit: int, offset: int, shared_only: bool = False):
    """Every series and drama with its sharing fields, for the admin
    Sharing screen: (total, rows). A series comes just before its dramas;
    groups are sorted by series name or solo drama title. Owner names come
    from users.display_name only (never the email). `shared_only` leaves out
    private items and dramas in a private series."""
    items = (
        "SELECT 'series' AS kind, 0 AS kind_order, s.id, s.name AS title, s.owner_user_id, "
        "COALESCE(s.is_private, 0) AS is_private, NULL AS series_id, NULL AS series_name, "
        "NULL AS series_is_private, s.name AS sort_key, s.id AS group_id FROM series s "
        "UNION ALL "
        "SELECT 'drama', 1, d.id, COALESCE(NULLIF(d.title_en, ''), NULLIF(d.title_zh, ''), ''), "
        "d.owner_user_id, COALESCE(d.is_private, 0), d.series_id, s.name, "
        "CASE WHEN s.id IS NULL THEN NULL ELSE COALESCE(s.is_private, 0) END, "
        "COALESCE(s.name, NULLIF(d.title_en, ''), d.title_zh, ''), d.series_id "
        "FROM dramas d LEFT JOIN series s ON s.id = d.series_id")
    if shared_only:
        items = f"SELECT * FROM ({items}) WHERE is_private = 0 AND COALESCE(series_is_private, 0) = 0"
    with contextlib.closing(db.get_conn()) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM ({items})").fetchone()[0]
        rows = conn.execute(
            f"SELECT i.*, u.id AS owner_found, u.display_name AS owner_display_name "
            f"FROM ({items}) i LEFT JOIN users u ON u.id = i.owner_user_id "
            "ORDER BY i.sort_key COLLATE NOCASE, i.sort_key, i.group_id IS NULL, i.group_id, "
            "i.kind_order, i.title COLLATE NOCASE, i.id LIMIT ? OFFSET ?",
            (limit, offset)).fetchall()
    return total, [dict(r) for r in rows]


def auth_get_user(user_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def auth_get_user_by_email(email: str):
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        return dict(row) if row else None


def auth_get_user_by_sub(google_sub: str):
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM users WHERE google_sub = ?", (google_sub,)).fetchone()
        return dict(row) if row else None


def auth_list_users():
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM users ORDER BY id").fetchall()]


def auth_get_permissions(user_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        return sorted(r[0] for r in conn.execute(
            "SELECT permission FROM user_permissions WHERE user_id = ?", (user_id,)).fetchall())


def auth_grant_permission(user_id: int, permission: str):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("INSERT OR IGNORE INTO user_permissions (user_id, permission) VALUES (?, ?)",
                     (user_id, permission))
        conn.commit()


def auth_revoke_permission(user_id: int, permission: str):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM user_permissions WHERE user_id = ? AND permission = ?",
                     (user_id, permission))
        conn.commit()


def auth_insert_session(id_hash: str, user_id: int, created_at: float, expires_at: float,
                        device_label: str, ip_prefix: str, csrf_hash: str,
                        signed_in_at: float | None = None) -> int:
    """The raw user agent is not stored: only the coarse `device_label`."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            "INSERT INTO auth_sessions (id_hash, user_id, created_at, expires_at, last_seen_at, "
            "user_agent_short, device_label, ip_prefix, csrf_hash, signed_in_at) "
            "VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?)",
            (id_hash, user_id, created_at, expires_at, created_at, device_label,
             ip_prefix, csrf_hash, signed_in_at))
        conn.commit()
        return db.inserted_id(cur)


def auth_rotate_session(session_id: int, user_id: int, id_hash: str, csrf_hash: str,
                        now: float, ip_prefix: str):
    """Replaces the user's session `session_id` with a new row under new
    hashes, in one transaction. The new row keeps the old one's sign-in time,
    expiry and device label, so rotating never extends a session. Returns the
    new id, or None if that session is already gone."""
    with contextlib.closing(db.get_conn()) as conn:
        with conn:
            old = conn.execute(
                "SELECT created_at, expires_at, device_label, signed_in_at FROM auth_sessions "
                "WHERE id = ? AND user_id = ?", (session_id, user_id)).fetchone()
            if old is None:
                return None
            # The SELECT runs before the write transaction opens, so a sign-out or a
            # second rotate of the same session can delete it in between; inserting
            # anyway would bring back a session that was ended, or make two out of one.
            if conn.execute("DELETE FROM auth_sessions WHERE id = ? AND user_id = ?",
                            (session_id, user_id)).rowcount == 0:
                return None
            cur = conn.execute(
                "INSERT INTO auth_sessions (id_hash, user_id, created_at, expires_at, "
                "last_seen_at, user_agent_short, device_label, ip_prefix, csrf_hash, "
                "signed_in_at) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?)",
                (id_hash, user_id, old["created_at"], old["expires_at"], now,
                 old["device_label"] or "", ip_prefix, csrf_hash, old["signed_in_at"]))
            return cur.lastrowid


def auth_get_session_by_hash(id_hash: str):
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM auth_sessions WHERE id_hash = ?", (id_hash,)).fetchone()
        return dict(row) if row else None


def auth_touch_session(session_id: int, now: float):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE auth_sessions SET last_seen_at = ? WHERE id = ?", (now, session_id))
        conn.commit()


def auth_delete_session(session_id: int, user_id: int | None = None, member_only: bool = False) -> bool:
    """`user_id`, when given, scopes the delete to that user's own session. `member_only`: nothing is
    deleted if that user is an admin by the time the delete runs (it needs `user_id`)."""
    sql, args = "DELETE FROM auth_sessions WHERE id = ?", [session_id]
    if user_id is not None:
        sql += " AND user_id = ?"
        args.append(user_id)
        if member_only:
            sql += _MEMBER_ONLY
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount > 0


# Appended to a statement keyed by user_id: the row must still belong to a
# non-admin when the statement runs (flag truthiness as auth_service reads it).
_MEMBER_ONLY = " AND user_id IN (SELECT id FROM users WHERE COALESCE(is_admin, 0) = 0)"


def auth_delete_user_sessions(user_id: int, except_id: int | None = None,
                              member_only: bool = False) -> int:
    """Every session of the user, or every one but `except_id` (the caller's own).
    `member_only`: none if the user is an admin by the time the delete runs."""
    sql, args = "DELETE FROM auth_sessions WHERE user_id = ?", [user_id]
    if except_id is not None:
        sql += " AND id != ?"
        args.append(except_id)
    if member_only:
        sql += _MEMBER_ONLY
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount


def auth_delete_stale_sessions(now: float, idle_cutoff: float) -> int:
    """Deletes every session a lookup would refuse anyway: past its absolute
    expiry, idle since `idle_cutoff` or earlier, or held by a deactivated or
    missing user. Returns how many rows went."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            "DELETE FROM auth_sessions WHERE expires_at <= ? OR last_seen_at <= ? "
            "OR user_id NOT IN (SELECT id FROM users WHERE is_active = 1)",
            (now, idle_cutoff))
        conn.commit()
        return cur.rowcount


def auth_list_sessions(user_id: int):
    """Never selects id_hash or csrf_hash."""
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, user_id, created_at, expires_at, last_seen_at, user_agent_short, "
            "device_label, ip_prefix, signed_in_at FROM auth_sessions WHERE user_id = ? "
            "ORDER BY id",
            (user_id,)).fetchall()]


def auth_insert_audit(user_id, action: str, detail_redacted: str):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("INSERT INTO audit_log (ts, user_id, action, detail_redacted) "
                     "VALUES (?, ?, ?, ?)",
                     (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), user_id, action,
                      detail_redacted))
        conn.commit()


def auth_delete_audit_before(cutoff_ts: str, batch: int) -> int:
    """Deletes at most `batch` of the oldest rows stamped before `cutoff_ts`
    (same `%Y-%m-%dT%H:%M:%SZ` form as `ts`, which sorts as text). Ids only
    grow, so oldest-first by id never touches a row newer than the cutoff."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            "DELETE FROM audit_log WHERE id IN "
            "(SELECT id FROM audit_log WHERE ts < ? ORDER BY id LIMIT ?)",
            (cutoff_ts, int(batch)))
        conn.commit()
        return cur.rowcount


def auth_list_audit(limit: int = 100, before_id: int | None = None, action: str | None = None,
                    user_id: int | None = None):
    """Newest first. `before_id` pages back (rows with a smaller id);
    `action` and `user_id` are exact-match filters."""
    where, args = [], []
    if before_id is not None:
        where.append("id < ?")
        args.append(int(before_id))
    if action is not None:
        where.append("action = ?")
        args.append(action)
    if user_id is not None:
        where.append("user_id = ?")
        args.append(int(user_id))
    sql = "SELECT id, ts, user_id, action, detail_redacted FROM audit_log"
    if where:
        sql += " WHERE " + " AND ".join(where)
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?",
                                              (*args, int(limit))).fetchall()]


def auth_list_audit_actions(limit: int = 200):
    with contextlib.closing(db.get_conn()) as conn:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT action FROM audit_log ORDER BY action LIMIT ?",
            (int(limit),)).fetchall()]


def auth_deactivate_user_keeping_an_admin(user_id: int, member_only: bool = False) -> bool:
    """Sets is_active=0 unless that would leave no active admin. One
    statement, so two admins deactivating each other at once can't both
    succeed. `member_only` also refuses an admin, in the same statement, so
    a `grant-admin` landing after the caller's check can't be overtaken.
    False when refused or the user doesn't exist."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            # Truthiness as auth_service reads the flags: NULL is off, any
            # non-zero value is on.
            "UPDATE users SET is_active = 0 WHERE id = ? AND (COALESCE(is_admin, 0) = 0 "
            "OR COALESCE(is_active, 0) = 0 OR EXISTS (SELECT 1 FROM users o WHERE o.id != ? "
            "AND COALESCE(o.is_admin, 0) != 0 AND COALESCE(o.is_active, 0) != 0))"
            + (" AND COALESCE(is_admin, 0) = 0" if member_only else ""),
            (user_id, user_id))
        conn.commit()
        return cur.rowcount > 0


def auth_delete_inactive_member(user_id: int) -> bool:
    """Deletes a deactivated non-admin account; its permissions, sessions,
    extension device tokens and saved keys go with it (ON DELETE CASCADE),
    and so do its chapter read marks and reading data.
    One statement, so an activate or grant-admin landing after the caller's
    check makes it refuse instead of deleting a live account. Ids are never
    reused (AUTOINCREMENT), so titles and audit rows that still name this id
    can't pass to a later account. False when refused or already gone."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            # Flag truthiness as in auth_deactivate_user_keeping_an_admin.
            "DELETE FROM users WHERE id = ? AND COALESCE(is_active, 0) = 0 "
            "AND COALESCE(is_admin, 0) = 0", (user_id,))
        if cur.rowcount > 0:
            # No foreign key reaches these: user_id 0 there means the PC, which has no users row.
            conn.execute("DELETE FROM chapter_marks WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM watch_bookmarks WHERE user_id = ?", (user_id,))
            # The profile's progress and notes go with it (foreign keys); reading_history has none.
            conn.execute("DELETE FROM reading_history WHERE profile_id IN "
                         "(SELECT id FROM profiles WHERE user_id = ?)", (user_id,))
            conn.execute("DELETE FROM profiles WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM app_settings WHERE key IN (?, ?)",
                         (f"quick_video.profile_id.{user_id}", f"account_prefs.{user_id}"))
        conn.commit()
        return cur.rowcount > 0


def auth_revoke_admin_keeping_an_admin(user_id: int) -> bool:
    """Sets is_admin=0 on an admin unless that would leave no active admin.
    One statement, so two admins demoting each other at once can't both
    succeed. False when refused, not an admin, or the user doesn't exist."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute(
            # Flag truthiness as in auth_deactivate_user_keeping_an_admin.
            "UPDATE users SET is_admin = 0 WHERE id = ? AND COALESCE(is_admin, 0) != 0 "
            "AND (COALESCE(is_active, 0) = 0 OR EXISTS (SELECT 1 FROM users o WHERE o.id != ? "
            "AND COALESCE(o.is_admin, 0) != 0 AND COALESCE(o.is_active, 0) != 0))",
            (user_id, user_id))
        conn.commit()
        return cur.rowcount > 0
