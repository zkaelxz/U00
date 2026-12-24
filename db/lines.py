"""Lines of a drama: the id-keyed save (full sync and field-scoped), the
compare-and-set edits, the per-line tables a sync carries along, and the
loaders."""

import collections
import contextlib
import json
import sqlite3
import threading

import db
# core has no db dependency, so importing it here can't cycle.
from core import LINE_FIELDS as _LINE_COLUMNS
from core import LINE_LANGUAGES as _LINE_LANGUAGES
from core import LINE_MARKS as _LINE_MARKS
from core import lines_from_rows
# The rule core applies when it loads a row: words are kept only for the text they spell.
from core import words_for_text
from lib.errors import ConflictError


# A background job names, at launch, the line columns it writes
# (job_launch.start_job(line_fields=...)), and its thread runs inside
# job_line_fields(). Every line write below then refuses any other column,
# so a job can't overwrite the user's edits or another job's work by
# accident. FULL_SYNC is the declaration of a job that replaces a title's
# lines (a transcription); only it may make a full-sync save.
FULL_SYNC = "full_sync"
_job_scope = threading.local()
# Not a core.LINE_FIELDS column: a Line comparison, a full sync's changed-field
# list and the compare-and-set edits must not treat word timings as an ordinary
# field. A field-scoped save writes them only alone and guarded (_check_save_args).
_WORDS = "word_timings"


class UndeclaredLineWrite(RuntimeError):
    """A job wrote a line column it did not declare at launch."""


def check_line_fields(declared):
    """The normalised declaration: None (undeclared), FULL_SYNC, or a
    frozenset of line columns. Raises ValueError for anything else, so a
    misspelt column fails when the job starts, not when it saves."""
    if declared is None or declared == db.FULL_SYNC:
        return declared
    if isinstance(declared, str):
        raise ValueError(f"line_fields must be a tuple of line columns or FULL_SYNC, "
                         f"not {declared!r}")
    unknown = sorted(set(declared) - set(_LINE_COLUMNS) - {_WORDS})
    if unknown:
        raise ValueError(f"Unknown line column(s) in line_fields: {', '.join(unknown)}")
    if "mark" in declared:
        # A mark is a person's judgement; a job only clears one by changing the English.
        # This covers jobs that declare a list of columns. A FULL_SYNC job replaces the
        # lines: it carries each line's existing mark onto its new Line (narration) but
        # sets none.
        raise ValueError("A job may not write a line's mark (line_fields names mark).")
    return frozenset(declared)


@contextlib.contextmanager
def job_line_fields(job_id, declared):
    """Line writes on this thread are limited to `declared` until exit.
    None (a job started without a declaration) leaves writes unchecked."""
    declared = db.check_line_fields(declared)
    previous = getattr(_job_scope, "value", None)
    _job_scope.value = None if declared is None else (job_id, declared)
    try:
        yield
    finally:
        _job_scope.value = previous


def current_job_scope():
    """This thread's line-write declaration, for a helper thread of the same job to adopt."""
    return getattr(_job_scope, "value", None)


@contextlib.contextmanager
def adopt_job_scope(scope):
    """Applies a declaration taken from current_job_scope() on another thread."""
    previous = getattr(_job_scope, "value", None)
    _job_scope.value = scope
    try:
        yield
    finally:
        _job_scope.value = previous


def _refuse_undeclared(columns):
    """columns: the line columns a write sets, or None for a full sync."""
    scope = getattr(_job_scope, "value", None)
    if scope is None or scope[1] == db.FULL_SYNC:
        return
    job_id, allowed = scope
    if columns is None:
        raise db.UndeclaredLineWrite(f"Job {job_id} did not declare a full sync of a title's "
                                  "lines (line_fields=FULL_SYNC), so it may not replace them.")
    extra = sorted(set(columns) - allowed)
    if extra:
        raise db.UndeclaredLineWrite(f"Job {job_id} did not declare the line field(s) "
                                  f"{', '.join(extra)} in its line_fields.")


def line_value(ln, f):
    v = getattr(ln, f, None)
    if f in ("speaker_manual", "sfx", "reviewed"):
        return int(bool(v))
    if f == "lang":
        # "" and None both mean "the title's language"; store one of them.
        return v or None
    if f == "mark":
        return _stored_mark(v)
    return "" if (f == "flag_note" and v is None) else v


def _stored_mark(value):
    """A mark as stored: NULL for none (never ""), else a core.LINE_MARKS value."""
    if not value:
        return None
    if value not in _LINE_MARKS:
        raise ValueError(f"Unknown line mark: {value!r}")
    return value


def settle_copied_marks(conn, drama_id=None):
    """Makes line rows copied in as a file had them (a backup import, a library
    restore) obey what every save enforces: a mark that isn't a core.LINE_MARKS
    value becomes NULL, and a marked line is unchecked. drama_id: only that
    title's lines; None: every line. Runs on `conn`'s open transaction."""
    if "mark" not in {r[1] for r in conn.execute('PRAGMA main.table_info("lines")')}:
        return
    where, args = ("drama_id = ?", [drama_id]) if drama_id is not None else ("1", [])
    marks = ", ".join("?" for _ in _LINE_MARKS)
    conn.execute(f"UPDATE main.lines SET mark = NULL WHERE mark IS NOT NULL "
                 f"AND mark NOT IN ({marks}) AND {where}", [*_LINE_MARKS, *args])
    # The mark wins over the tick: it is the more specific judgement, and an unchecked
    # line is looked at again where a wrongly checked one is not. A row left both would
    # make the next save of it without a baseline refuse (_refuse_checked_and_marked).
    conn.execute(f"UPDATE main.lines SET reviewed = 0 WHERE mark IS NOT NULL "
                 f"AND COALESCE(reviewed, 0) != 0 AND {where}", args)


def update_line_fields_if(drama_id: int, line_id: int, values: dict, expected: dict) -> bool:
    """Compare-and-set for one line: ONE conditional UPDATE that writes
    `values` (column -> new value) only if every `expected` column still
    holds the value the caller saw (start/end within 1e-6, sfx as a bool,
    text/speaker/flag/flag_note with NULL equal to ""). Returns True if the row changed,
    False if it no longer matches (or no longer exists) -- nothing is
    written then. Never inserts or deletes."""
    _refuse_undeclared(values)
    sql, params = _line_cas_sql(drama_id, line_id, values, expected)
    conn = db.get_conn()
    try:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def update_lines_fields_if_many(drama_id: int, items) -> list:
    """Batch compare-and-set: `items` is [(line_id, values, expected), ...],
    each the same conditional UPDATE as update_line_fields_if, all inside
    ONE `BEGIN IMMEDIATE` transaction with one commit. Returns the line ids
    whose expected values no longer matched (or that no longer exist);
    those are skipped, the rest are written. On any error the whole batch
    is rolled back and nothing is written."""
    items = list(items)
    for _lid, values, _expected in items:
        _refuse_undeclared(values)
    stmts = [(lid, *_line_cas_sql(drama_id, lid, values, expected))
             for lid, values, expected in items]
    if not stmts:
        return []
    missed = []
    conn = db.get_conn()
    try:
        # IMMEDIATE, not a deferred BEGIN: see the WAL note in get_conn.
        conn.execute("BEGIN IMMEDIATE")
        for lid, sql, params in stmts:
            if conn.execute(sql, params).rowcount == 0:
                missed.append(lid)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return missed


# SET clause dropping a line's stored words when its text really changes (SQLite
# evaluates every SET against the old row, so `zh` here is the text before).
# The fingerprint in the payload already makes stale words unusable; this keeps
# them from lingering in the row.
_CLEAR_STALE_WORDS = "word_timings = CASE WHEN zh IS ? THEN word_timings ELSE NULL END"
# A reviewer checked the English as it was; any writer that changes it (an
# edit, find-and-replace, a translate job, a restore) leaves the line
# unchecked. Living here, no service can forget it.
# A person changing the source text has read the line, so Whisper's guess about the old
# text no longer applies.
_CLEAR_STALE_CONFIDENCE = "confidence = CASE WHEN zh IS ? THEN confidence ELSE NULL END"
_UNCHECK_ON_NEW_EN = "reviewed = CASE WHEN COALESCE(en, '') = COALESCE(?, '') THEN reviewed ELSE 0 END"
# A mark judged the English as it was, so it goes the same way as the Checked mark.
_UNMARK_ON_NEW_EN = "mark = CASE WHEN COALESCE(en, '') = COALESCE(?, '') THEN mark ELSE NULL END"
_SQL_ON_NEW_EN = {"reviewed": _UNCHECK_ON_NEW_EN, "mark": _UNMARK_ON_NEW_EN}
# _implied_writes' value for a column cleared only where the stored English differs.
_IF_NEW_EN = object()


def _refuse_checked_and_marked(written: dict):
    """written: {column: stored value} of one row's write."""
    if written.get("reviewed") and written.get("mark"):
        # Checked says the English is right and a mark says it isn't; picking one here would
        # hide the caller's bug.
        raise ValueError("A line can't be both checked and marked.")


def _implied_writes(written: dict, cols, full_sync: bool) -> dict:
    """What every line write adds to `written` ({column: stored value}), so no service can
    forget it: {column: value to store, or _IF_NEW_EN}. Setting a mark unchecks the line
    and checking it clears the mark; a new English unchecks and unmarks it unless the
    write sets that column itself (_unchecks)."""
    implied = {}
    for col, other, cleared in (("reviewed", "mark", 0), ("mark", "reviewed", None)):
        if col in written:
            continue
        if written.get(other):
            implied[col] = cleared
        elif "en" in written and _unchecks(cols, full_sync, False, col):
            implied[col] = _IF_NEW_EN
    return implied


def _implied_sql(implied: dict, new_en) -> tuple:
    sets, args = [], []
    for col, how in implied.items():
        if how is _IF_NEW_EN:
            sets.append(_SQL_ON_NEW_EN[col])
            args.append(new_en)
        else:
            sets.append(f"{col} = ?")
            args.append(how)
    return sets, args


def _line_cas_sql(drama_id: int, line_id: int, values: dict, expected: dict):
    """(sql, params) for one line's conditional UPDATE; validates columns."""
    written = {}
    for col, val in values.items():
        if col not in _LINE_COLUMNS:
            raise ValueError(f"Unknown line column: {col}")
        written[col] = _stored_mark(val) if col == "mark" else val
    _refuse_checked_and_marked(written)
    sets, args = [f"{col} = ?" for col in written], list(written.values())
    if "zh" in values:
        sets.append(_CLEAR_STALE_WORDS)
        args.append(values["zh"])
        if "confidence" not in values:
            sets.append(_CLEAR_STALE_CONFIDENCE)
            args.append(values["zh"])
    more_sets, more_args = _implied_sql(_implied_writes(written, values, False), values.get("en"))
    sets += more_sets
    args += more_args
    conds: list[str] = ["id = ?", "drama_id = ?"]
    cargs: list[object] = [line_id, drama_id]
    for col, val in (expected or {}).items():
        if col in ("start", "end"):
            conds.append(f"ABS({col} - ?) < 1e-6")
            cargs.append(float(val))
        elif col == "sfx":
            conds.append("COALESCE(sfx, 0) = ?")
            cargs.append(int(bool(val)))
        elif col == "lang":
            # Stored rows are read leniently (core._stored_line_lang): an
            # imported "KO" reads as "ko" and an unknown code as the title
            # default, so the check must see the same value or the line could
            # never be saved again.
            codes = ", ".join("?" for _ in _LINE_LANGUAGES)
            conds.append(f"CASE WHEN LOWER(lang) IN ({codes}) THEN LOWER(lang) ELSE '' END = ?")
            cargs.extend(_LINE_LANGUAGES)
            cargs.append(val or "")
        elif col in ("zh", "en", "speaker", "flag", "flag_note"):
            conds.append(f"COALESCE({col}, '') = ?")
            cargs.append(val or "")
        elif col == "mark":
            # Read leniently too (core._stored_line_mark): an unknown stored mark is no mark.
            marks = ", ".join("?" for _ in _LINE_MARKS)
            conds.append(f"CASE WHEN mark IN ({marks}) THEN mark ELSE '' END = ?")
            cargs.extend(_LINE_MARKS)
            cargs.append(val or "")
        else:
            raise ValueError(f"Unknown expected column: {col}")
    return f"UPDATE lines SET {', '.join(sets)} WHERE {' AND '.join(conds)}", args + cargs


def _check_save_args(fields, only_if_unchanged, guard_fields, guard_neighbours, full_sync_only):
    _refuse_undeclared(fields)
    if only_if_unchanged and fields is None:
        raise ValueError("only_if_unchanged needs field-scoped saving")
    if guard_fields and not only_if_unchanged:
        raise ValueError("guard_fields needs only_if_unchanged")
    if guard_neighbours and not guard_fields:
        raise ValueError("guard_neighbours needs guard_fields")
    if fields is not None and any(arg is not None for arg in full_sync_only):
        raise ValueError("expect_unchanged, known_note_ids and known_emotion_ids need a full sync")
    if fields is not None and _WORDS in fields:
        # Words describe one text heard in one stretch of audio: saved beside other columns,
        # a zh change in the same save would clear them, and saved unguarded they could land
        # on text the user has since edited.
        if set(fields) != {_WORDS}:
            raise ValueError("word_timings is saved on its own, not beside other line fields")
        if not only_if_unchanged or "zh" not in guard_fields:
            raise ValueError("word_timings needs only_if_unchanged and a zh guard")


def save_lines(drama_id: int, lines, fields=None, only_if_unchanged=False, guard_fields=(),
               guard_neighbours=None, expect_unchanged=None, known_note_ids=None,
               known_emotion_ids=None):
    """Saves a drama's lines by their permanent id (Line.id).

    Full sync (fields=None) -- the list IS the drama's lines now:
      - a line whose id exists for this drama is updated in place;
      - a line with no id (or an id that isn't this drama's) is inserted, and
        its id written back onto it (one from a saved copy: see _insert_line);
      - an existing row whose id isn't in the list is deleted (its notes
        and emotions with it), except that a line's `merged_ids` are
        re-pointed onto that line first, so a note on a merged-away line
        stays with the line it was merged into.

    Field-scoped (fields=("en",) etc.) -- for background jobs: only those
    columns are updated, only on rows that still exist. Never inserts or
    deletes, so a job can't resurrect a line the user merged away or
    delete one the user just added.

    Either way, a line loaded through core.line_from_row carries `orig`,
    and a field whose value still equals `orig` isn't written -- it wasn't
    changed by this caller, so whatever is in the database now (another
    writer's newer value) is kept. After saving, `orig` is updated.

    only_if_unchanged (field-scoped only): a field is written only while
    the database still holds this caller's `orig` value, so an edit saved
    by someone else since the lines were loaded is kept, not overwritten.
    A line without `orig` is then not written at all.

    guard_fields (with only_if_unchanged): columns whose database value must still
    equal this Line's own value (`orig` when also written) -- the text the written
    fields were computed from (a flag from `en` and its timing).

    guard_neighbours (with guard_fields): {line id: [Line, ...]} -- other
    lines a written line's value was computed from (an overlap flag reads
    the next line's start). Each must still exist at its `idx` and hold its
    guard_fields values, or the line is left unwritten.

    expect_unchanged (full sync only): the Lines this write was computed
    from, as read. The drama's lines must still be exactly these (same ids,
    every field equal), checked inside this transaction, or ConflictError
    is raised and nothing is written. Line edits don't take the
    structural writers' drama lock, so only this makes their check and
    save one step.

    known_note_ids / known_emotion_ids (full sync only): translation note
    ids and emotion tag ids the caller has seen. A line this sync deletes that
    carries any other note or tag raises ConflictError, so one added since the
    caller looked isn't lost.

    Word timings are written by a full sync, or by fields=("word_timings",) alone with
    only_if_unchanged and a "zh" guard (_update_line), when they differ from `orig`; None leaves
    them alone. A save changing `zh` without new words clears them (they described the old text).

    Returns the ids only_if_unchanged left unwritten (an edit was kept);
    empty otherwise.

    Inside a job, `fields` (or a full sync) must be within the job's
    declaration (job_line_fields), or UndeclaredLineWrite is raised and
    nothing is written.

    One transaction: on any error nothing is written."""
    _check_save_args(fields, only_if_unchanged, guard_fields, guard_neighbours,
                     (expect_unchanged, known_note_ids, known_emotion_ids))
    full_sync = fields is None
    guard_cols = tuple(f for f in _LINE_COLUMNS if f in guard_fields)
    cols = _LINE_COLUMNS if fields is None else tuple(f for f in _LINE_COLUMNS if f in fields)
    conn = db.get_conn()
    try:
        # IMMEDIATE: a deferred BEGIN reads then upgrades to a write,
        # and in WAL mode a commit from another connection in between fails
        # that upgrade at once with "database is locked" (no busy wait).
        conn.execute("BEGIN IMMEDIATE")
        existing = {r["id"] for r in conn.execute(
            "SELECT id FROM lines WHERE drama_id = ?", (drama_id,)).fetchall()}
        if expect_unchanged is not None:
            _check_unchanged(conn, drama_id, expect_unchanged)
        # What each saved Line's word timings became: "written", "cleared" or None (untouched).
        kept, unwritten, words = set(), set(), {}
        for ln in lines:
            lid = getattr(ln, "id", None)
            if lid in existing and lid not in kept:
                written, words[id(ln)] = _update_line(conn, drama_id, ln, cols, full_sync,
                                                      not full_sync and _WORDS in fields,
                                                      only_if_unchanged, guard_cols, guard_neighbours)
                if not written:
                    unwritten.add(lid)
                kept.add(lid)
            elif full_sync:
                kept.add(_insert_line(conn, drama_id, ln))
                words[id(ln)] = "written"
            # A field-scoped save never inserts: a job's stale copy of a
            # line the user deleted or merged away must not resurrect it.
        if full_sync:
            _delete_dropped_lines(conn, drama_id, lines, existing, kept, known_note_ids,
                                  known_emotion_ids)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _rebase_saved_lines(lines, cols, full_sync, words)
    return unwritten


def _update_line(conn, drama_id: int, ln, cols, full_sync: bool, words_only: bool,
                 only_if_unchanged: bool, guard_cols, guard_neighbours) -> tuple:
    """Writes one existing row's changed fields (save_lines). Returns (written, words): written
    is False when only_if_unchanged left the row as another writer saved it; words is "written"
    or "cleared" for what happened to the row's word timings, else None.

    words_only (save_lines' fields=("word_timings",)): the row is written only while its stored
    words are still `orig`'s (so the Line must be loaded with_words) and its guard fields hold
    the Line's values. Words not computed against the Line's `zh` raise ValueError, rolling the
    whole save back; with the zh guard in the same UPDATE, stored words always spell the row's
    text. Any other field-scoped save never writes them."""
    lid = ln.id
    orig = getattr(ln, "orig", None)
    changed = [f for f in cols if orig is None or db.line_value(ln, f) != orig.get(f)]
    written = {f: db.line_value(ln, f) for f in changed}
    _refuse_checked_and_marked(written)
    sets = [f + " = ?" for f in changed]
    values = list(written.values())
    words = getattr(ln, "word_timings", None)
    outcome = None
    if ((full_sync or words_only) and words is not None
            and (orig is None or words != orig.get("word_timings"))):
        if words_only and words_for_text(words, ln.zh or "") is None:
            raise ValueError(f"Line {lid}'s word timings weren't computed against its text.")
        sets.append("word_timings = ?")
        values.append(words)
        outcome = "written"
    elif "zh" in changed:
        sets.append(_CLEAR_STALE_WORDS)
        values.append(db.line_value(ln, "zh"))
        outcome = "cleared"
    if "zh" in changed and "confidence" not in changed:
        sets.append(_CLEAR_STALE_CONFIDENCE)
        values.append(db.line_value(ln, "zh"))
        ln.confidence = None
        if orig is not None:
            orig["confidence"] = None
    more_sets, more_values = _implied_sql(_implied_writes(written, cols, full_sync), written.get("en"))
    sets += more_sets
    values += more_values
    words_written = words_only and outcome == "written"
    if (changed or words_written) and only_if_unchanged:
        if orig is None or (words_written and _WORDS not in orig):
            return False, None
        held = changed + [_WORDS] if words_written else changed
        where, args = _unchanged_where(drama_id, ln, held, orig, guard_cols, guard_neighbours)
        cur = conn.execute(
            f"UPDATE lines SET {', '.join(sets)} WHERE id = ? AND drama_id = ? AND {where}",
            values + [lid, drama_id] + args)
        if cur.rowcount == 0:
            return False, None
    elif sets:
        conn.execute(f"UPDATE lines SET {', '.join(sets)} WHERE id = ? AND drama_id = ?",
                     values + [lid, drama_id])
    return True, outcome


def _unchanged_where(drama_id: int, ln, changed, orig: dict, guard_cols, guard_neighbours) -> tuple:
    """(WHERE clause, args) holding a row to the caller's `orig` values, its guard fields and its
    guard neighbours (save_lines' only_if_unchanged)."""
    expected = [(f, orig.get(f)) for f in changed]
    # A guard field this save writes is already held to its `orig` value above.
    expected += _guard_values(ln, [f for f in guard_cols if f not in changed])
    where, args = _guard_sql(expected), [v for _f, v in expected]
    for other in (guard_neighbours or {}).get(ln.id, ()):
        theirs = [("idx", other.idx)] + _guard_values(other, guard_cols)
        where += (" AND EXISTS (SELECT 1 FROM lines WHERE id = ? "
                  f"AND drama_id = ? AND {_guard_sql(theirs)})")
        args += [other.id, drama_id] + [v for _f, v in theirs]
    return where, args


def _insert_line(conn, drama_id: int, ln) -> int:
    """Inserts a full sync's new line and writes its id back onto it. A line from a saved
    copy (`restored_from`) gets its old id back while that is free: the title's saved
    translation versions and other records name lines by it."""
    _refuse_checked_and_marked({f: db.line_value(ln, f) for f in ("reviewed", "mark")})
    recorded = (getattr(ln, "restored_from", None) or {}).get("id")
    cur = conn.execute(
        f"INSERT INTO lines (id, drama_id, {', '.join(_LINE_COLUMNS)}, word_timings) "
        f"VALUES (?, ?, {', '.join('?' for _ in _LINE_COLUMNS)}, ?)",
        [db.id_if_free(conn, "lines", recorded), drama_id]
        + [db.line_value(ln, f) for f in _LINE_COLUMNS] + [getattr(ln, "word_timings", None)])
    ln.id = cur.lastrowid
    return ln.id


def _delete_dropped_lines(conn, drama_id: int, lines, existing: set, kept: set, known_note_ids,
                          known_emotion_ids):
    """A full sync's deletes: rows not in the list go, after their merged-away lines' notes and
    emotions are moved onto the line they were merged into, and what a restore of a saved copy
    puts back is on its line (a merge may have moved it to a line that goes now)."""
    db.put_back_attached(conn, drama_id, lines, kept - existing)
    for ln in lines:
        for mid in getattr(ln, "merged_ids", None) or []:
            if mid in existing and mid not in kept:
                _repoint_line_refs(conn, drama_id, mid, ln.id)
    removed = existing - kept
    if known_note_ids is not None:
        _check_no_new_refs(conn, drama_id, removed, "translation_notes", known_note_ids)
    if known_emotion_ids is not None:
        _check_no_new_refs(conn, drama_id, removed, "line_emotions", known_emotion_ids)
    for lid in removed:
        _delete_line_refs(conn, lid)
    conn.executemany("DELETE FROM lines WHERE id = ?", [(lid,) for lid in removed])


def _unchecks(cols, full_sync: bool, col_changed: bool, col: str = "reviewed") -> bool:
    """Whether a save that changes `en` also clears the Checked mark (or, with
    col="mark", the line's mark): yes unless the writer set that column itself
    (a field-scoped save naming it, or a full sync whose Line carries a new value)."""
    if col_changed:
        return False
    return full_sync or col not in cols


def _rebase_saved_lines(lines, cols, full_sync: bool, words: dict):
    for ln in lines:
        if getattr(ln, "id", None) is None or not hasattr(ln, "orig"):
            continue
        # What this caller last wrote/saw is now the baseline, so its next
        # save only writes what changes after this point.
        new_en = ("en" in cols and ln.orig is not None and ln.orig.get("en") != db.line_value(ln, "en")
                  and _unchecks(cols, full_sync, db.line_value(ln, "reviewed") != ln.orig.get("reviewed")))
        # What _implied_writes added to the row's write; without a baseline the save
        # can't tell whether the English changed, as for new_en.
        written = {f: db.line_value(ln, f) for f in cols
                   if ln.orig is None or db.line_value(ln, f) != ln.orig.get(f)}
        implied = _implied_writes(written, cols, full_sync)
        unchecked = "reviewed" in implied and implied["reviewed"] is not _IF_NEW_EN
        unmarked = "mark" in implied and (implied["mark"] is not _IF_NEW_EN or ln.orig is not None)
        ln.orig = {**(ln.orig or {}), **{f: db.line_value(ln, f) for f in cols}}
        if (new_en or unchecked) and getattr(ln, "reviewed", False):
            # The row was just unchecked (_UNCHECK_ON_NEW_EN, or a mark set); keep the object in step.
            ln.reviewed = False
            ln.orig["reviewed"] = False
        if unmarked:
            ln.mark = None
            ln.orig["mark"] = None
        if words.get(id(ln)) == "written":
            ln.orig["word_timings"] = ln.word_timings
        elif words.get(id(ln)) == "cleared":
            # The row's words were for the old text; a later save mustn't put them back.
            ln.word_timings = None
            ln.orig.pop("word_timings", None)
        if full_sync:
            ln.merged_ids = []
            ln.restored_from = None


def _guard_values(ln, cols) -> list:
    # A guard with no value is empty text, as NULL is to a Line.
    return [(f, "" if db.line_value(ln, f) is None else db.line_value(ln, f)) for f in cols]


def _guard_sql(expected) -> str:
    # NULL and "" are the same empty text to a Line, so a text field compares
    # through COALESCE.
    return " AND ".join(f"COALESCE({f}, '') = ?" if isinstance(v, str) else f"{f} IS ?"
                        for f, v in expected)


_CHANGED_WHILE_SAVING = ("This title's lines changed while saving -- nothing was changed; "
                         "reload and try again.")


def _check_unchanged(conn, drama_id, expected):
    now = lines_from_rows(dict(r) for r in conn.execute(
        f"SELECT {_LOAD_COLUMNS} FROM lines WHERE drama_id = ? ORDER BY idx, id", (drama_id,)))
    if [ln.id for ln in now] != [ln.id for ln in expected] or now != list(expected):
        raise ConflictError(_CHANGED_WHILE_SAVING)


def _check_no_new_refs(conn, drama_id, removed, table, known_ids):
    if any(r["line_id"] in removed and r["id"] not in known_ids for r in conn.execute(
            f"SELECT id, line_id FROM {table} WHERE drama_id = ?", (drama_id,))):
        raise ConflictError(_CHANGED_WHILE_SAVING)


# Every per-line table a full sync touches, and what it does to a removed
# line's rows there: notes and emotions are deleted with the line; a reading
# position only loses its line_id (its line_idx still shows where it was), and
# so does a recorded edit (English or source), which learned style and the
# corrections report still read.
# _repoint_line_refs and _delete_line_refs both read this, so a new per-line
# table is handled by both or neither.
_LINE_REF_TABLES = {"translation_notes": "delete", "line_emotions": "delete",
                    "reading_history": "unlink", "edit_samples": "unlink",
                    "source_edits": "unlink"}


def _repoint_line_refs(conn, drama_id, from_id, to_id):
    """Moves notes/emotions/reading history from a merged-away line onto
    the line it was merged into. Where the target already has an emotion
    (one per line), its own wins; where it has a note on the same term, both
    are kept (db.move_clashing_notes)."""
    for table in _LINE_REF_TABLES:
        conn.execute(f"UPDATE OR IGNORE {table} SET line_id = ? WHERE line_id = ? AND drama_id = ?",
                     (to_id, from_id, drama_id))
    db.move_clashing_notes(conn, drama_id, from_id, to_id)


def line_ids_with_refs(drama_id: int, line_ids) -> set:
    """Which of `line_ids` have a row that a full sync removing them would
    delete (a note or emotion tag; a reading position is only unlinked)."""
    ids = set(line_ids)
    if not ids:
        return set()
    # Read per drama and intersect here: a restore can remove thousands of
    # lines, past SQLite's bound-parameter limit for an IN list.
    tables = [t for t, how in _LINE_REF_TABLES.items() if how == "delete"]
    query = " UNION ".join(f"SELECT line_id FROM {t} WHERE drama_id = ?" for t in tables)
    with contextlib.closing(db.get_conn()) as conn:
        return {r[0] for r in conn.execute(query, [drama_id] * len(tables))} & ids


def _delete_line_refs(conn, line_id):
    for table, how in _LINE_REF_TABLES.items():
        if how == "delete":
            conn.execute(f"DELETE FROM {table} WHERE line_id = ?", (line_id,))
        else:
            conn.execute(f"UPDATE {table} SET line_id = NULL WHERE line_id = ?", (line_id,))


_LOAD_COLUMNS = ("id, idx, start, end, zh, en, speaker, dub_filename, flag, flag_note, "
                 "speaker_manual, sfx, lang, reviewed, ass_event, confidence, mark")


def list_marked_lines(visible_to: int | None = None) -> list:
    """Every line with a mark, across titles, with its title, in title then
    line order. `visible_to`: a user id; when set, only titles that user may
    see (db.drama_visible_sql)."""
    query = ("SELECT d.id AS drama_id, d.title_en, d.title_zh, d.source_language, l.id AS line_id,"
             " l.idx, l.start, l.end, l.speaker, l.mark, l.zh, l.en"
             " FROM lines l JOIN dramas d ON d.id = l.drama_id WHERE l.mark IS NOT NULL")
    params: list = []
    if visible_to is not None:
        clause, params = db.drama_visible_sql("d", visible_to)
        query += f" AND {clause}"
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute(query + " ORDER BY d.id, l.idx, l.id", params).fetchall()
    return [dict(r) for r in rows]


_REAL_COLUMNS = ("start", "end", "confidence")


def _refuse_real(text):
    raise ValueError("a REAL in a column that is not REAL")


def _read_in_one_step(conn, columns, params):
    """`columns` of the title's lines as tuples in line order, or None when a
    stored value can't make the trip exactly: the caller then reads row by row.
    `params`: the values for any placeholder in `columns`, then the title's id."""
    # sqlite3 releases the GIL at every step, which is once per fetched row. When
    # several requests read a long title at once, every row then hands the GIL to
    # another thread and a read of milliseconds takes many seconds. So the whole
    # result comes back as one row: a JSON array per column.
    selected, sent, inexact = [], [], []
    for i, column in enumerate(columns):
        if column in _REAL_COLUMNS:
            # How SQLite prints a REAL differs between builds and can lose its last
            # digits, so it travels as integers: the whole part and two 62-bit
            # pieces of the fraction. A value with digits beyond those is counted.
            # -0.0 comes back as 0.0, which compares equal everywhere.
            rest = f"(f{i} - CAST(f{i} AS INTEGER)) * {2 ** 62}"
            selected += [f"CAST({column} AS INTEGER) AS c{i}",
                         f"({column} - CAST({column} AS INTEGER)) * {2 ** 62} AS f{i}",
                         f"typeof({column}) NOT IN ('real', 'null') AS t{i}"]
            sent += [f"c{i}", f"CAST(f{i} AS INTEGER)", f"CAST({rest} AS INTEGER)"]
            inexact.append(f"t{i} OR {rest} != CAST({rest} AS INTEGER)")
        else:
            selected.append(f"{column} AS c{i}")
            sent.append(f"c{i}")
            # True for a BLOB only, as every other value sorts below x''. typeof()
            # would say so more plainly, but it slows the read of a long title.
            inexact.append(f"c{i} >= x''")
    try:
        count, *arrays = conn.execute(
            f"SELECT SUM({' OR '.join(inexact)}), {', '.join(f'json_group_array({v})' for v in sent)}"
            f" FROM (SELECT {', '.join(selected)} FROM lines WHERE drama_id = ? ORDER BY idx, id)",
            params).fetchone()
        if count:
            return None
        # No column sends a REAL as a number, so one found here was stored where
        # none belongs.
        decoded = iter([json.loads(a, parse_float=_refuse_real) for a in arrays])
    except (sqlite3.Error, ValueError):
        return None
    values = []
    for column in columns:
        array = next(decoded)
        if column in _REAL_COLUMNS:
            array = [None if whole is None else whole + (high + low * 2.0 ** -62) * 2.0 ** -62
                     for whole, high, low in zip(array, next(decoded), next(decoded))]
        values.append(array)
    return list(zip(*values))


def load_lines(drama_id: int, with_words: bool = False, ids=None):
    """with_words adds word_timings, which only the re-split paths need.
    ids: only these lines (a page of them; the list must stay well under
    SQLite's bound-parameter limit)."""
    columns = f"{_LOAD_COLUMNS}{', word_timings' if with_words else ''}"
    query = f"SELECT {columns} FROM lines WHERE drama_id = ?"
    params = [drama_id]
    if ids is not None:
        ids = list(ids)
        if not ids:
            return []
        query += f" AND id IN ({', '.join('?' for _ in ids)})"
        params += ids
    with contextlib.closing(db.get_conn()) as conn:
        if ids is None:
            names = columns.split(", ")
            whole = _read_in_one_step(conn, names, params)
            if whole is not None:
                return [dict(zip(names, r)) for r in whole]
        rows = conn.execute(query + " ORDER BY idx, id", params).fetchall()
    return [dict(r) for r in rows]


def drama_ids_with_lines() -> list:
    with contextlib.closing(db.get_conn()) as conn:
        return [r[0] for r in conn.execute("SELECT DISTINCT drama_id FROM lines ORDER BY drama_id")]


def set_line_confidences(scores: dict) -> None:
    """Sets `confidence` on lines named by id, as {id: (new, expected current)}; a line whose
    score changed since it was read (a re-run of its transcription) is left alone."""
    with contextlib.closing(db.get_conn()) as conn:
        conn.executemany("UPDATE lines SET confidence = ? WHERE id = ? AND confidence IS ?",
                         [(new, line_id, old) for line_id, (new, old) in scores.items()])
        conn.commit()


def load_line_page(drama_id: int, offset: int, limit: int):
    """(line count, rows of lines offset..offset+limit in line order), as
    load_lines would give them: a Reader page turn on a long title must not
    read every line."""
    with contextlib.closing(db.get_conn()) as conn:
        total = conn.execute("SELECT COUNT(*) FROM lines WHERE drama_id = ?", (drama_id,)).fetchone()[0]
        rows = conn.execute(
            f"SELECT {_LOAD_COLUMNS} FROM lines WHERE drama_id = ? ORDER BY idx, id LIMIT ? OFFSET ?",
            (drama_id, limit, offset)).fetchall()
    return total, [dict(r) for r in rows]


def line_reading_stats(drama_id: int) -> tuple:
    """(line count, latest line end, word count of the English) for the
    Reader's overview, streamed from the cursor rather than built into Lines."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.cursor()
        cur.row_factory = None
        count, last_end = cur.execute(
            "SELECT COUNT(*), MAX(end) FROM lines WHERE drama_id = ?", (drama_id,)).fetchone()
        words = sum(len(en.split()) for (en,) in cur.execute(
            "SELECT en FROM lines WHERE drama_id = ? AND en IS NOT NULL AND en != ''", (drama_id,)))
    return count, last_end or 0.0, words


def line_text_stamp(drama_id: int) -> tuple:
    """A value that changes when a title's lines are added, removed, re-split
    or their source text changes length, read without fetching the text: the
    key for caches built from every line's source text. The length weighted by
    position changes when text moves from one line to the next."""
    with contextlib.closing(db.get_conn()) as conn:
        return tuple(conn.execute(
            "SELECT COUNT(*), MAX(id), MAX(idx), TOTAL(LENGTH(zh)), TOTAL(LENGTH(zh) * (idx + 1))"
            " FROM lines WHERE drama_id = ?",
            (drama_id,)).fetchone())


def load_line_objects(drama_id: int, with_words: bool = False, ids=None):
    """db.load_lines as core.Line objects (id and `orig` set) -- the shared
    loader every caller that edits and re-saves lines should use."""
    return lines_from_rows(db.load_lines(drama_id, with_words, ids))


LineText = collections.namedtuple(
    "LineText", "id idx zh en speaker speaker_manual sfx flag flag_note reviewed confidence mark")


def load_line_texts(drama_id: int) -> list:
    """Every line's id, position, text, speaker and flag, in line order, as
    read-only tuples: for counts and filters, which on a long title would
    spend most of their time building full Line objects they never edit."""
    with contextlib.closing(db.get_conn()) as conn:
        cur = conn.cursor()
        cur.row_factory = None
        # Counts read the mark as load_lines' callers do (core._stored_line_mark).
        marks = ", ".join("?" for _ in _LINE_MARKS)
        columns = [f"CASE WHEN mark IN ({marks}) THEN mark END" if f == "mark" else f
                   for f in db.LineText._fields]
        params = (*_LINE_MARKS, drama_id)
        rows = _read_in_one_step(conn, columns, params)
        if rows is None:
            rows = cur.execute(
                f"SELECT {', '.join(columns)} FROM lines WHERE drama_id = ? ORDER BY idx, id",
                params).fetchall()
    return [db.LineText._make(r) for r in rows]


def load_line_index(drama_id: int) -> list:
    """(id, idx, start, end) of every line, in line order, from one SELECT:
    for callers that need positions and ids, not text."""
    with contextlib.closing(db.get_conn()) as conn:
        rows = _read_in_one_step(conn, ("id", "idx", "start", "end"), (drama_id,))
        if rows is None:
            rows = conn.execute(
                "SELECT id, idx, start, end FROM lines WHERE drama_id = ? ORDER BY idx, id",
                (drama_id,)).fetchall()
    return [{"id": r[0], "idx": r[1], "start": r[2], "end": r[3]} for r in rows]


def load_line_ids(drama_id: int) -> set:
    """Just the current set of line ids for this drama -- a cheap "does it
    have lines" check. A full sync computed from an earlier read checks
    staleness with save_lines(expect_unchanged=...) instead."""
    with contextlib.closing(db.get_conn()) as conn:
        ids = {r["id"] for r in conn.execute(
            "SELECT id FROM lines WHERE drama_id = ?", (drama_id,)).fetchall()}
    return ids


def has_lines(drama_id: int) -> bool:
    with contextlib.closing(db.get_conn()) as conn:
        return conn.execute(
            "SELECT 1 FROM lines WHERE drama_id = ? LIMIT 1", (drama_id,)).fetchone() is not None


def line_ids_exist(drama_id: int, line_ids) -> int:
    """How many of line_ids are still lines of this drama."""
    ids = [i for i in line_ids if i is not None]
    if not ids:
        return 0
    with contextlib.closing(db.get_conn()) as conn:
        n = conn.execute(
            f"SELECT COUNT(*) FROM lines WHERE drama_id = ? AND id IN ({', '.join('?' for _ in ids)})",
            [drama_id] + ids).fetchone()[0]
    return n
