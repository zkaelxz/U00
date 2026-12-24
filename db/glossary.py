"""Series and their shared glossaries (terms, their ignore list), and the
per-series translation memory of hand-approved translations."""

import contextlib
from lib import clock
import json

import db


def get_or_create_series(name: str, owner_user_id: int | None = None, is_private: bool = False) -> int:
    """`owner_user_id`/`is_private` only stamp a newly
    created row; an existing series is returned unchanged. Not
    visibility-aware: non-admin callers use
    ownership_service.get_or_create_series_for, which refuses a name taken
    by a series they can't see."""
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT id FROM series WHERE name = ?", (name,)).fetchone()
        if row:
            conn.close()
            return row["id"]
        cur = conn.execute("INSERT INTO series (name, created_at, owner_user_id, is_private) "
                           "VALUES (?, ?, ?, ?)",
                            (name, clock.utcnow().isoformat(), owner_user_id,
                             int(bool(is_private))))
        conn.commit()
        new_id = db.inserted_id(cur)
    return new_id


def create_series(name: str, owner_user_id: int | None = None, is_private: bool = False) -> int:
    """Insert-only. Raises sqlite3.IntegrityError when the
    name is taken (series.name is UNIQUE) -- never returns an existing id."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("INSERT INTO series (name, created_at, owner_user_id, is_private) "
                           "VALUES (?, ?, ?, ?)",
                           (name, clock.utcnow().isoformat(), owner_user_id,
                            int(bool(is_private))))
        conn.commit()
        return db.inserted_id(cur)


def get_series_id_by_name(name: str):
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute("SELECT id FROM series WHERE name = ?", (name,)).fetchone()
    return row["id"] if row else None


def list_series(visible_to: int | None = None):
    """`visible_to`: a non-admin user id; when set, only
    that user's own or non-private series. None = unfiltered."""
    with contextlib.closing(db.get_conn()) as conn:
        if visible_to is None:
            rows = conn.execute("SELECT * FROM series ORDER BY name").fetchall()
        else:
            rows = conn.execute("SELECT * FROM series WHERE owner_user_id = ? "
                                "OR COALESCE(is_private, 0) = 0 ORDER BY name",
                                (visible_to,)).fetchall()
    return [dict(r) for r in rows]


def upsert_glossary_term(series_id: int, term_original: str, term_translation: str, notes: str = "",
                          category: str | None = None, policy: str | None = None, enforce_exact: bool = False,
                          aliases: str | None = None, banned_translations: str | None = None):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("""
            INSERT INTO glossary_terms (series_id, term_original, term_translation, notes,
                                         category, policy, enforce_exact, aliases, banned_translations)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(series_id, term_original) DO UPDATE SET
                term_translation = excluded.term_translation,
                notes = excluded.notes,
                category = COALESCE(excluded.category, glossary_terms.category),
                policy = COALESCE(excluded.policy, glossary_terms.policy),
                enforce_exact = excluded.enforce_exact,
                aliases = COALESCE(excluded.aliases, glossary_terms.aliases),
                banned_translations = COALESCE(excluded.banned_translations,
                                                glossary_terms.banned_translations)
        """, (series_id, term_original, term_translation, notes, category, policy, int(enforce_exact),
              aliases, banned_translations))
        conn.commit()



def insert_glossary_term_if_absent(series_id: int, term_original: str, term_translation: str,
                                   notes: str = "", category: str | None = None, policy: str | None = None,
                                   enforce_exact: bool = False, aliases: str | None = None,
                                   banned_translations: str | None = None) -> bool:
    """Adds a term only if the series has none with this original text (a
    term added meanwhile is left alone). Returns True when it was added."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("""
            INSERT INTO glossary_terms (series_id, term_original, term_translation, notes,
                                         category, policy, enforce_exact, aliases, banned_translations)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(series_id, term_original) DO NOTHING
        """, (series_id, term_original, term_translation, notes, category, policy,
              int(enforce_exact), aliases, banned_translations))
        conn.commit()
        return cur.rowcount == 1


def record_translation_memory(series_id: int, source_text: str, translation: str):
    """Stores a translation the translator approved by hand. The same pair
    again counts as another use; a different translation for the same
    source replaces the old one and restarts its count."""
    source_text, translation = (source_text or "").strip(), (translation or "").strip()
    if not series_id or not source_text or not translation:
        return
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("""
            INSERT INTO translation_memory (series_id, source_text, translation, use_count, updated_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(series_id, source_text) DO UPDATE SET
                use_count = CASE WHEN translation_memory.translation = excluded.translation
                                 THEN translation_memory.use_count + 1 ELSE 1 END,
                translation = excluded.translation,
                updated_at = excluded.updated_at
        """, (series_id, source_text, translation, clock.utcnow().isoformat()))
        conn.commit()


def list_translation_memory(series_id: int, limit: int | None = None):
    """limit: only the most used (then newest) entries, for a caller whose
    matching cost grows with the number of entries."""
    order = "ORDER BY id" if limit is None else "ORDER BY use_count DESC, id DESC LIMIT ?"
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(f"SELECT * FROM translation_memory WHERE series_id = ? {order}",
                            (series_id,) if limit is None else (series_id, limit)).fetchall()
    return [dict(r) for r in rows]


def translation_memory_stamp(series_id: int) -> str:
    """A cheap fingerprint that changes when any entry of the series is added, edited or used,
    for a cache key that must not outlive the fixes a page was translated with."""
    with contextlib.closing(db.get_conn()) as conn:
        row = conn.execute(
            "SELECT COUNT(*), MAX(id), MAX(updated_at), SUM(use_count), SUM(LENGTH(translation)) "
            "FROM translation_memory WHERE series_id = ?", (series_id,)).fetchone()
    return "|".join(str(v) for v in tuple(row))


def list_translation_memory_for_sources(series_id: int, sources) -> list:
    """The entries whose stored source is exactly one of `sources`, so an exact
    match is found however many entries the series holds."""
    wanted = sorted({s for s in sources if s})
    rows = []
    with contextlib.closing(db.get_conn()) as conn:
        for i in range(0, len(wanted), 500):  # under SQLite's bound-parameter limit
            chunk = wanted[i:i + 500]
            marks = ", ".join("?" for _ in chunk)
            rows += conn.execute(
                f"SELECT * FROM translation_memory WHERE series_id = ? AND source_text IN ({marks})",
                [series_id, *chunk]).fetchall()
    return [dict(r) for r in rows]


def import_translation_memory(series_id: int, pairs) -> dict:
    """Adds (source, translation, use_count) pairs in one transaction. A source the series
    already has keeps its stored translation (that one was approved by hand); when the
    translations agree the larger use_count wins. Returns {"added", "skipped"}."""
    added = skipped = 0
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        # The write lock is taken before the read, so a concurrent record_translation_memory
        # cannot add a source between the SELECT and the INSERT below.
        conn.execute("BEGIN IMMEDIATE")
        have = {r["source_text"]: r["translation"] for r in conn.execute(
            "SELECT source_text, translation FROM translation_memory WHERE series_id = ?", (series_id,))}
        for source, translation, uses in pairs:
            if source in have:
                skipped += 1
                conn.execute(
                    "UPDATE translation_memory SET use_count = MAX(use_count, ?) "
                    "WHERE series_id = ? AND source_text = ? AND translation = ?",
                    (uses, series_id, source, translation))
                continue
            conn.execute(
                "INSERT INTO translation_memory (series_id, source_text, translation, use_count, updated_at) "
                "VALUES (?, ?, ?, ?, ?)", (series_id, source, translation, uses, now))
            have[source] = translation
            added += 1
        conn.commit()
    return {"added": added, "skipped": skipped}


def bump_translation_memory_use(entry_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("UPDATE translation_memory SET use_count = use_count + 1, updated_at = ? WHERE id = ?",
                     (clock.utcnow().isoformat(), entry_id))
        conn.commit()


def replace_in_translation_memory(series_id: int, pairs, history_id: int | None) -> int:
    """Find-and-replace just changed lines' translations, one (old, new) pair
    each: any stored entry still holding an old text is corrected to match (or
    dropped, if the replacement emptied it), so memory doesn't keep suggesting
    the mistake that was just fixed. What it changed is kept with the history
    snapshot taken before the replace, for memory_changes_since. Returns rows
    touched."""
    after = {old.strip(): new.strip() for old, new in pairs if old.strip()}
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        changed = [
            [series_id, r["source_text"], r["translation"], after[r["translation"]], r["use_count"]]
            for r in conn.execute("SELECT source_text, translation, use_count FROM translation_memory "
                                  "WHERE series_id = ?", (series_id,)).fetchall()
            if after.get(r["translation"], r["translation"]) != r["translation"]]
        for _series, source, _old, new, _uses in changed:
            if new:
                conn.execute("UPDATE translation_memory SET translation = ?, updated_at = ? "
                             "WHERE series_id = ? AND source_text = ?",
                             (new, clock.utcnow().isoformat(), series_id, source))
            else:
                conn.execute("DELETE FROM translation_memory WHERE series_id = ? AND source_text = ?",
                             (series_id, source))
        if changed:
            stored = conn.execute("SELECT memory_changes FROM line_history WHERE id = ?",
                                  (history_id,)).fetchone()
            earlier = json.loads(stored[0]) if stored and stored[0] else []
            conn.execute("UPDATE line_history SET memory_changes = ? WHERE id = ?",
                         (json.dumps(earlier + changed, ensure_ascii=False), history_id))
        conn.commit()
    return len(changed)


def memory_changes_since(drama_id: int, history_id: int) -> list:
    """What find-and-replace changed in the memory of the title's series since
    that snapshot was taken, newest first. A series the title has left is
    left out."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT h.memory_changes, d.series_id FROM line_history h JOIN dramas d ON d.id = h.drama_id "
            "WHERE h.drama_id = ? AND h.id >= ? AND h.memory_changes IS NOT NULL ORDER BY h.id DESC",
            (drama_id, history_id)).fetchall()
    return [change for r in rows for change in reversed(json.loads(r["memory_changes"]))
            if change[0] == r["series_id"]]


def put_back_translation_memory(changes: list) -> None:
    """Undoes changes from memory_changes_since. An entry edited since stays
    as it is."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = clock.utcnow().isoformat()
        for series_id, source, old, new, uses in changes:
            if new:
                conn.execute("UPDATE translation_memory SET translation = ?, updated_at = ? "
                             "WHERE series_id = ? AND source_text = ? AND translation = ?",
                             (old, now, series_id, source, new))
            else:
                conn.execute("INSERT INTO translation_memory "
                             "(series_id, source_text, translation, use_count, updated_at) "
                             "VALUES (?, ?, ?, ?, ?) ON CONFLICT(series_id, source_text) DO NOTHING",
                             (series_id, source, old, uses, now))
        conn.commit()


def update_glossary_term(term_id: int, term_original: str, term_translation: str,
                          notes: str = "", category: str | None = None, policy: str | None = None,
                          enforce_exact: bool = False, aliases: str | None = None,
                          banned_translations: str | None = None):
    """Updates an existing glossary term by its own id -- unlike
    upsert_glossary_term (keyed on term_original, for the extract-and-add
    flow), this lets a term's original text itself be corrected without
    orphaning the old row as a stale duplicate entry."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("""
            UPDATE glossary_terms
            SET term_original = ?, term_translation = ?, notes = ?, category = ?,
                policy = ?, enforce_exact = ?, aliases = ?, banned_translations = ?
            WHERE id = ?
        """, (term_original, term_translation, notes, category, policy, int(enforce_exact),
              aliases, banned_translations, term_id))
        conn.commit()


def list_glossary_terms(series_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT * FROM glossary_terms WHERE series_id = ? ORDER BY term_original",
                             (series_id,)).fetchall()
    return [dict(r) for r in rows]


def count_glossary_terms_by_series() -> dict:
    """{series_id: term count} for every series that has terms."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT series_id, COUNT(*) FROM glossary_terms GROUP BY series_id").fetchall()
    return {r[0]: r[1] for r in rows}


def list_glossary_dismissals(series_id: int) -> list:
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT term_original, created_at FROM glossary_dismissals "
                            "WHERE series_id = ? ORDER BY term_original", (series_id,)).fetchall()
    return [dict(r) for r in rows]


def list_dismissed_glossary_terms(series_id: int, terms) -> set:
    """Which of `terms` are on the series' ignore list (chunked to stay under
    SQLite's bound-variable limit)."""
    terms = list(dict.fromkeys(terms))
    found = set()
    with contextlib.closing(db.get_conn()) as conn:
        for i in range(0, len(terms), 500):
            chunk = terms[i:i + 500]
            rows = conn.execute(
                "SELECT term_original FROM glossary_dismissals WHERE series_id = ? "
                f"AND term_original IN ({','.join('?' * len(chunk))})", (series_id, *chunk))
            found.update(r["term_original"] for r in rows)
    return found


def add_glossary_dismissals(series_id: int, terms) -> None:
    now = clock.utcnow().isoformat()
    with contextlib.closing(db.get_conn()) as conn:
        conn.executemany("INSERT OR IGNORE INTO glossary_dismissals "
                         "(series_id, term_original, created_at) VALUES (?, ?, ?)",
                         [(series_id, t, now) for t in terms])
        conn.commit()


def remove_glossary_dismissals(series_id: int, terms) -> int:
    with contextlib.closing(db.get_conn()) as conn:
        n = sum(conn.execute("DELETE FROM glossary_dismissals WHERE series_id = ? "
                             "AND term_original = ?", (series_id, t)).rowcount for t in terms)
        conn.commit()
    return n


def delete_glossary_term(term_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM glossary_terms WHERE id = ?", (term_id,))
        conn.commit()


def list_word_replacements(series_id: int) -> list:
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT id, find_text, replace_text FROM word_replacements "
                            "WHERE series_id = ? ORDER BY id", (series_id,)).fetchall()
    return [dict(r) for r in rows]


def save_word_replacement(series_id: int, find_text: str, replace_text: str) -> dict:
    """Adds a replacement, or changes the text an existing one for the same find
    text swaps in."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("""
            INSERT INTO word_replacements (series_id, find_text, replace_text) VALUES (?, ?, ?)
            ON CONFLICT(series_id, find_text) DO UPDATE SET replace_text = excluded.replace_text
        """, (series_id, find_text, replace_text))
        conn.commit()
        row = conn.execute("SELECT id, find_text, replace_text FROM word_replacements "
                           "WHERE series_id = ? AND find_text = ?", (series_id, find_text)).fetchone()
    return dict(row)


def delete_word_replacement(series_id: int, replacement_id: int) -> bool:
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.execute("DELETE FROM word_replacements WHERE id = ? AND series_id = ?",
                           (replacement_id, series_id))
        conn.commit()
        return cur.rowcount == 1
