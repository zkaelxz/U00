"""Per-line annotations a translation run produces: translation notes (idioms,
wordplay, names, allusions), consistency-check results and emotion tags."""

import contextlib
import itertools
from lib import clock
import json

import db


def _line_exists(conn, drama_id: int, line_id: int) -> bool:
    return conn.execute("SELECT 1 FROM lines WHERE id = ? AND drama_id = ?",
                        (line_id, drama_id)).fetchone() is not None


def save_translation_notes(drama_id: int, notes, id_by_idx: dict | None = None,
                           typed: bool = False) -> int:
    """notes: list of {line_idx, term, note_type, note} (or with line_id).
    Stored against the line's permanent id. id_by_idx: {line_idx: line_id}
    as of when the notes were generated -- a background job passes its
    own copy's mapping, since the user may have merged lines since. Without
    it, line_idx is resolved against the drama's lines as they are now.
    Existing notes for the same (drama, line, term) are updated rather
    than duplicated, but a generated note never replaces a person's:
    `typed` says these are a person's. Returns how many generated notes were
    left out because a person's is there."""
    left_out = 0
    with contextlib.closing(db.get_conn()) as conn:
        # Taken before the existence checks below, so a replace of the lines
        # cannot commit between a check and its insert and leave an orphan.
        conn.execute("BEGIN IMMEDIATE")
        now = clock.utcnow().isoformat()
        for n in notes:
            line_idx = n.get("line_idx")
            line_id = n.get("line_id")
            if line_id is None:
                line_id = (id_by_idx.get(line_idx) if id_by_idx is not None
                           else db._line_id_for_idx(conn, drama_id, line_idx))
            if line_id is None or not _line_exists(conn, drama_id, line_id):
                # The line this note was about no longer exists (same case
                # save_emotions skips). Inserting it with line_id = NULL
                # would accumulate orphaned duplicates, since SQLite treats
                # every NULL as distinct for the (drama_id, line_id, term)
                # uniqueness this ON CONFLICT relies on, so it would never
                # match an earlier NULL row to update instead of insert.
                continue
            # typed is NULL on a note saved before it was recorded, which may be a person's.
            # One without a term can't be: a person's note always names its term.
            left_out += conn.execute("""
                INSERT INTO translation_notes
                    (drama_id, line_id, line_idx, term, note_type, note, created_at, typed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(drama_id, line_id, term) DO UPDATE SET
                    note_type = excluded.note_type,
                    note = excluded.note,
                    typed = excluded.typed
                WHERE excluded.typed = 1 OR translation_notes.typed = 0 OR translation_notes.term = ''
            """, (drama_id, line_id, line_idx, n.get("term", ""), n.get("note_type", "cultural"),
                  n.get("note", ""), now, int(typed))).rowcount == 0
        conn.commit()
    return left_out


def list_translation_notes(drama_id: int):
    """line_idx is the note's line's CURRENT position (it follows the line
    through merges/splits); the stored position is only a fallback for a
    note whose line couldn't be matched when it was migrated."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("""
            SELECT n.id, n.drama_id, n.line_id, COALESCE(l.idx, n.line_idx) AS line_idx,
                   n.term, n.note_type, n.note, n.created_at
            FROM translation_notes n LEFT JOIN lines l ON l.id = n.line_id
            WHERE n.drama_id = ? ORDER BY 4, n.id
        """, (drama_id,)).fetchall()
    return [dict(r) for r in rows]


def delete_translation_note(note_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM translation_notes WHERE id = ?", (note_id,))
        conn.commit()


def move_clashing_notes(conn, drama_id: int, from_id: int, to_id: int):
    """A merge's notes on a term the line merged into has a note on too. A line keeps one
    note per term, so they move as "term (2)" and so on. One that says the same, or a
    generated one without a term, is left to go with its line."""
    def notes_on(line_id):
        return conn.execute("SELECT id, term, note, typed FROM translation_notes "
                            "WHERE drama_id = ? AND line_id = ? ORDER BY id", (drama_id, line_id)).fetchall()
    taken = {r["term"]: r["note"] for r in notes_on(to_id)}
    for r in notes_on(from_id):
        if not r["term"]:
            continue
        if taken.get(r["term"]) == r["note"]:
            # The one that stays is a person's if either was.
            conn.execute("UPDATE translation_notes SET typed = ? WHERE drama_id = ? AND line_id = ? "
                         "AND term = ? AND typed = 0", (r["typed"], drama_id, to_id, r["term"]))
            continue
        term = next(t for t in (f"{r['term']} ({n})" for n in itertools.count(2)) if t not in taken)
        conn.execute("UPDATE translation_notes SET line_id = ?, term = ? WHERE id = ?",
                     (to_id, term, r["id"]))
        taken[term] = r["note"]


# ---------------------------------------------------------------------------
# Notes and emotion tags in a history copy of the lines
# ---------------------------------------------------------------------------

# What a copy records of each, besides its id. A line holds one note per term and one emotion tag.
_ATTACHED_COLUMNS = {
    "translation_notes": {"term": str, "note_type": str, "note": str, "created_at": str, "typed": int},
    "line_emotions": {"emotion": str, "intensity": float, "note": str, "created_at": str},
}


def attached_by_line(conn, drama_id: int) -> dict:
    """{line id: {table: [rows]}} for the lines that have a note or an emotion tag, in the
    shape a history copy keeps under a line's "attached" and put_back_attached reads."""
    out: dict = {}
    for table, columns in _ATTACHED_COLUMNS.items():
        for r in conn.execute(f"SELECT line_id, id, {', '.join(columns)} FROM {table} "
                              "WHERE drama_id = ? AND line_id IS NOT NULL ORDER BY id", (drama_id,)):
            rows = out.setdefault(r["line_id"], {}).setdefault(table, [])
            rows.append({c: r[c] for c in ("id", *columns)})
    return out


def _storable(value, kind) -> bool:
    if value is None:
        return True
    if kind is str:
        return isinstance(value, str)
    # SQLite's integers end at 2 ** 63.
    return isinstance(value, (int, float)) and abs(value) < 2 ** 63


def _recorded_rows(ln, table: str) -> list:
    """What the copy `ln` was rebuilt from recorded in `table`. The copy may come from an
    imported backup, so anything attached_by_line can't have written is dropped."""
    attached = (getattr(ln, "restored_from", None) or {}).get("attached")
    rows = attached.get(table) if isinstance(attached, dict) else None
    kinds, out = _ATTACHED_COLUMNS[table], []
    for r in rows if isinstance(rows, list) else []:
        row = {c: r.get(c) for c in kinds} if isinstance(r, dict) else {}
        if any(v is not None for v in row.values()) and all(_storable(v, kinds[c]) for c, v in row.items()):
            out.append({"id": r.get("id") if isinstance(r.get("id"), int) else None, **row})
    return out


def put_back_attached(conn, drama_id: int, lines, inserted: set):
    """Gives lines rebuilt from a history copy the notes and emotion tag it recorded, where
    the line has none on that term (or no tag) now. One a merge moved to another line comes
    back as it reads today. One that is gone is written again, but only on a line this save
    inserted: from a line that was here all along, a person deleted it."""
    for table in _ATTACHED_COLUMNS:
        wanted = [(ln, row) for ln in lines for row in _recorded_rows(ln, table)]
        if not wanted:
            continue
        now = {r["id"]: dict(r) for r in conn.execute(
            f"SELECT * FROM {table} WHERE drama_id = ?", (drama_id,))}
        # (line, term); an emotion tag has no term.
        taken = {(r["line_id"], r.get("term")) for r in now.values()}
        for ln, row in wanted:
            place = (ln.id, row.get("term"))
            if place in taken:
                continue
            held = now.get(row["id"])
            # created_at too: restoring the whole library lets a deleted note's id be given out again.
            if held is not None and held["created_at"] == row["created_at"]:
                values = {"line_id": ln.id, **({"term": row["term"]} if "term" in row else {})}
                conn.execute(f"UPDATE {table} SET {', '.join(c + ' = ?' for c in values)} WHERE id = ?",
                             [*values.values(), held["id"]])
            elif ln.id in inserted:
                values = {**row, "id": db.id_if_free(conn, table, row["id"]), "drama_id": drama_id,
                          "line_id": ln.id, "line_idx": ln.idx}
                conn.execute(f"INSERT INTO {table} ({', '.join(values)}) "
                             f"VALUES ({', '.join('?' for _ in values)})", list(values.values()))
            else:
                continue
            taken.add(place)


def id_if_free(conn, table: str, row_id):
    """`row_id`, for writing a deleted row of `table` again under its old id; None (a new id)
    when another row has it by now. An id the table never gave out can only come from an edited
    copy, and a huge one would use up the ids that are left."""
    if isinstance(row_id, bool) or not isinstance(row_id, int):
        return None
    given_out = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
    if given_out is None or not 0 < row_id <= given_out[0]:
        return None
    return None if conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (row_id,)).fetchone() else row_id


def save_consistency_issues(drama_id: int, issues):
    """Replaces the drama's consistency-check results wholesale -- each
    run is a fresh full check of the current translation, not something
    to accumulate across runs the way translation notes do. Persisted so
    an LLM call that already cost real money survives a page refresh
    instead of only living in session state."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("DELETE FROM consistency_issues WHERE drama_id = ?", (drama_id,))
        now = clock.utcnow().isoformat()
        for issue in issues:
            conn.execute("""
                INSERT INTO consistency_issues (drama_id, term, variants, note, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (drama_id, issue.get("term", ""),
                  json.dumps(issue.get("variants", []), ensure_ascii=False),
                  issue.get("note", ""), now))
        conn.commit()


def load_consistency_issues(drama_id: int):
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(
            "SELECT * FROM consistency_issues WHERE drama_id = ?", (drama_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["variants"] = json.loads(d["variants"]) if d["variants"] else []
        except (json.JSONDecodeError, TypeError):
            d["variants"] = []
        out.append(d)
    return out


def save_emotions(drama_id: int, emotion_map: dict, id_by_idx: dict | None = None):
    """emotion_map: {line_idx: {"emotion", "intensity", "note"}}, the shape
    emotion.detect_emotions() returns. Persisted so a whole-drama emotion
    detection run (a real LLM batch job, same cost scale as translation)
    survives a page refresh and an app restart, rather than needing a
    re-run (and re-paying for) the whole thing.

    Stored against each line's permanent id; id_by_idx works as in
    save_translation_notes."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")  # see save_translation_notes
        now = clock.utcnow().isoformat()
        for line_idx, tag in emotion_map.items():
            line_idx = int(line_idx)
            line_id = (id_by_idx.get(line_idx) if id_by_idx is not None
                       else db._line_id_for_idx(conn, drama_id, line_idx))
            if line_id is None or not _line_exists(conn, drama_id, line_id):
                continue  # the line it was about no longer exists
            conn.execute("""
                INSERT INTO line_emotions (drama_id, line_id, line_idx, emotion, intensity, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(drama_id, line_id) DO UPDATE SET
                    emotion = excluded.emotion,
                    intensity = excluded.intensity,
                    note = excluded.note
            """, (drama_id, line_id, line_idx, tag.get("emotion", "neutral"),
                  tag.get("intensity", 0.5), tag.get("note", ""), now))
        conn.commit()


def line_emotion_ids(drama_id: int) -> set:
    """Row ids of the drama's emotion tags, for save_lines(known_emotion_ids=)."""
    with contextlib.closing(db.get_conn()) as conn:
        return {r["id"] for r in conn.execute(
            "SELECT id FROM line_emotions WHERE drama_id = ?", (drama_id,))}


def load_emotions(drama_id: int) -> dict:
    """Returns the same {line_idx: {"emotion", "intensity", "note"}} shape
    save_emotions() takes, keyed by each line's CURRENT position, so it
    drops straight back into emotion.emotion_summary()/
    build_emotion_guidance() unchanged."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("""
            SELECT COALESCE(l.idx, e.line_idx) AS line_idx, e.emotion, e.intensity, e.note
            FROM line_emotions e LEFT JOIN lines l ON l.id = e.line_id
            WHERE e.drama_id = ?
        """, (drama_id,)).fetchall()
    return {r["line_idx"]: {"emotion": r["emotion"], "intensity": r["intensity"],
                             "note": r["note"] or ""} for r in rows if r["line_idx"] is not None}
