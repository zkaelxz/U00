"""The glossary a title keeps of its own: the series made for it, the link to that series, and the terms a run uses once the title joins another series."""

import contextlib
import sqlite3

import db
from lib import clock


def make_title_series(drama_id: int, name: str) -> int | None:
    """Makes a series for a title that is in none, moves the title into it and
    records it as the one holding the title's own terms, in one transaction.
    The title's owner and privacy are read there, because the caller may have
    read the title long before. The terms of the series it had of its own
    before come along, so an edit made here isn't outvoted by the old copy.
    Returns the series the title is in, which is one chosen meanwhile if there
    was one, or None for an unknown title. Raises sqlite3.IntegrityError when
    the name is taken."""
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        title = conn.execute("SELECT series_id, owner_user_id, COALESCE(is_private, 0) AS is_private "
                             "FROM dramas WHERE id = ?", (drama_id,)).fetchone()
        if title is None or title["series_id"] is not None:
            return title and title["series_id"]
        new = db.inserted_id(conn.execute(
            "INSERT INTO series (name, created_at, owner_user_id, is_private) VALUES (?, ?, ?, ?)",
            (name, now, title["owner_user_id"], title["is_private"])))
        old = conn.execute("SELECT s.id, COALESCE(s.is_private, 0) AS is_private FROM title_glossary_series t "
                           "JOIN series s ON s.id = t.series_id WHERE t.drama_id = ?", (drama_id,)).fetchone()
        if old:
            copied: dict[str, tuple[str, ...]] = {
                "glossary_terms": db.TERM_COLUMNS, "word_replacements": ("find_text", "replace_text"),
                "glossary_dismissals": ("term_original", "created_at")}
            if old["is_private"]:
                # The title is shared, or someone else's, by now, and outside that series it only
                # showed what its terms are and how they translate. The notes, the other spellings
                # and whatever else the series holds stay there.
                copied = {"glossary_terms": ("term_original", "term_translation", "category", "policy",
                                             "enforce_exact")}
            for table, columns in copied.items():
                cols = ", ".join(columns)
                conn.execute(f"INSERT INTO {table} (series_id, {cols}) SELECT ?, {cols} FROM {table} "
                             "WHERE series_id = ? ORDER BY id", (new, old["id"]))
        conn.execute("UPDATE dramas SET series_id = ?, is_private = 0, updated_at = ? WHERE id = ?",
                     (new, now, drama_id))
        conn.execute("INSERT INTO title_glossary_series (drama_id, series_id) VALUES (?, ?) "
                     "ON CONFLICT(drama_id) DO UPDATE SET series_id = excluded.series_id", (drama_id, new))
        conn.commit()
    return new


def glossary_only_series_ids(series_id: int | None = None) -> set[int]:
    """Series the app made by itself to hold one title's terms (named for the title, linked as
    its own glossary, with no other title in it). Lists hide them so an import that saved a
    term doesn't fill the series list. A series the owner renamed no longer matches the app's
    naming and stays visible, as does one a second title has joined. `series_id` limits the
    check to one series."""
    query = ("SELECT s.id FROM series s JOIN title_glossary_series t ON t.series_id = s.id "
             "WHERE (s.name = 'Title ' || t.drama_id OR s.name LIKE '% (title ' || t.drama_id || ')') "
             "AND NOT EXISTS (SELECT 1 FROM dramas d WHERE d.series_id = s.id AND d.id != t.drama_id)")
    args: tuple = ()
    if series_id is not None:
        query += " AND s.id = ?"
        args = (series_id,)
    with contextlib.closing(db.get_conn()) as conn:
        return {r["id"] for r in conn.execute(query, args)}

def adopt_as_title_glossary(series_id: int, drama_id: int, names: list[str]) -> str | None:
    """Turns a series that holds only this title into the title's own glossary series: it is
    renamed to the first free name in `names` (the app's own "... (title N)" pattern, which the
    lists hide) and linked. The series id stays, so every term, character and setting keeps
    working. Nothing is written, and None returned, when the title is no longer the series' only
    one or already has a different own glossary linked. Returns the new name."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        others = conn.execute("SELECT 1 FROM dramas WHERE series_id = ? AND id != ?", (series_id, drama_id)).fetchone()
        mine = conn.execute("SELECT 1 FROM dramas WHERE series_id = ? AND id = ?", (series_id, drama_id)).fetchone()
        link = conn.execute("SELECT series_id FROM title_glossary_series WHERE drama_id = ?", (drama_id,)).fetchone()
        if others or not mine or (link and link["series_id"] != series_id):
            conn.rollback()
            return None
        for name in names:
            try:
                conn.execute("UPDATE series SET name = ? WHERE id = ?", (name, series_id))
            except sqlite3.IntegrityError:
                continue
            conn.execute("INSERT OR REPLACE INTO title_glossary_series (drama_id, series_id) VALUES (?, ?)",
                         (drama_id, series_id))
            conn.commit()
            return name
        conn.rollback()
    return None


def link_title_glossary(drama_id: int, series_id: int) -> None:
    """Gives a new copy of a title the same own terms as the title it was copied from."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("INSERT OR IGNORE INTO title_glossary_series (drama_id, series_id) VALUES (?, ?)",
                     (drama_id, series_id))
        conn.commit()


def get_title_glossary_series(drama_id: int) -> int | None:
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT series_id FROM title_glossary_series WHERE drama_id = ?",
                           (drama_id,)).fetchone()
    return row["series_id"] if row else None


def title_only_terms(drama: dict) -> list:
    """The title's own terms while the title uses a different series' glossary (or none).
    Each carries origin "title"; the id is negated so it is never taken for a term of the
    series being read, as with shared-group rows."""
    own = db.get_title_glossary_series(drama["id"]) if drama.get("id") else None
    if own is None or own == drama.get("series_id"):
        return []
    return [{**t, "id": -t["id"], "series_id": own, "origin": "title", "origin_name": None}
            for t in db.list_glossary_terms(own)]


def list_run_glossary_terms(drama: dict) -> list:
    """What a run translates with: the series' effective glossary overlaid by the title's own
    terms, the title's winning on the same source text. A series with no title terms gives
    exactly db.list_effective_glossary_terms."""
    series_id = drama.get("series_id")
    base = db.list_effective_glossary_terms(series_id) if series_id else []
    mine = db.title_only_terms(drama)
    if not mine:
        return base
    taken = {db.glossary_term_key(t["term_original"]) for t in mine}
    kept = [t for t in base if db.glossary_term_key(t["term_original"]) not in taken]
    return sorted(kept + mine, key=lambda t: t["term_original"] or "")


def link_existing_private_series(conn) -> None:
    """Links titles that already sit in the private series made for them (named by
    their id), so their terms survive a later move into another series. Idempotent."""
    conn.execute(
        "INSERT OR IGNORE INTO title_glossary_series (drama_id, series_id) "
        "SELECT d.id, s.id FROM dramas d JOIN series s ON s.id = d.series_id "
        "WHERE s.name = 'Title ' || d.id OR s.name LIKE '% (title ' || d.id || ')'")
