"""
services/drama_restore_service.py -- copy one drama (and its series, media
and child rows) out of a backup file into the live library: the
single-drama restore from an automatic backup copy, and the row/media
copy that backup_import_service reuses for importing from a file.

The copy picker, the manifest and the SQLite extraction stay in
auto_backup_service, which this module imports (never the reverse).
No FastAPI import.
"""

import contextlib
import datetime
from lib import clock
import json
import logging
import os
import shutil
import sqlite3
import zipfile
import zlib

import db
import segment_splitting
import sensitivity_preset
import storage
from comic import cast_pictures
from db import fsync_dir as _fsync_dir
from db.dramas import EDIT_LOG_TABLES
from db.migrations import HARDSUB_INTERVAL_MARKER
from lib import gzip_text
from lib.atomic_write import atomic_write
from lib.safe_paths import stored_file_ref
from services import backup_novel_text, delete_service, word_replacement_service
from services import library_admin_service as las
from services import library_backup_restore_service as lbr
from services import library_restore_service as lrs
from services import library_restore_sql
from services.auto_backup_copies import _BAD_SNAPSHOT, _pick_copy, _read_manifest, _snapshot_lock
from services.auto_backup_files import extract_db, ro_uri
from services.auto_backup_service import RESTORE_CONFIRM_TEXT, job_running
from lib.errors import (ConflictError, InvalidInputError, NotFoundError,
                                     ServiceError)

log = logging.getLogger(__name__)

# What a single-drama restore extracts is capped per member (the whole-zip
# upload caps don't apply to the app's own snapshot; see _verify_snapshot).
_MAX_MEMBER_BYTES = lrs.MAX_RESTORE_MEMBER_BYTES


# Every table with a drama_id column, in insert order, except those in
# _SKIPPED_TABLES and title_glossary_series (relinked by _relink_own_glossary).
# tests/test_auto_backup_restore.py checks this against the live schema,
# foreign key or not (line_provenance has none), so a new child table fails
# a test until it is listed in one or the other.
CHILD_TABLES = ("lines", "pages", "characters", "translation_notes", "line_emotions",
                 "consistency_issues", "vocab_lookups", "line_history", "translation_versions",
                 "bug_reports", "wiki_entries", "edit_samples", "source_edits", "voice_suggestion_dismissals",
                 "misheard_keeps", "progress", "personal_notes", "reading_history", "chapter_marks", "watch_bookmarks", "metadata_field_provenance",
                 "line_provenance")
_SKIPPED_TABLES = {
    "usage_log": "ON DELETE SET NULL: the spending rows survive a delete, so restoring them "
                 "would count the cost twice",
    "speaker_merge_undos": "short-lived, single-use undo records; a restored one would "
                           "describe lines and rows that no longer match",
    "bulk_jobs": "provider batch jobs: a restored in-flight batch could be polled again and "
                 "write stale results over the restored lines",
    "capture_notes": "a log of past extension captures, not the title's content; a snapshot "
                     "from before the table existed would also have no such table to read",
    "metadata_research_results": "a short-lived research cache pruned by age, keyed by a "
                                 "research id a restored copy would collide with; the applied "
                                 "values and their sources (metadata_field_provenance) are "
                                 "restored",
}
_LINE_REF_TABLES = ("translation_notes", "line_emotions", "reading_history", "bug_reports",
                    "edit_samples", "source_edits", "line_provenance")
# Rows that mean nothing without their line; the other line refs keep the row with no line.
_LINE_OWNED_TABLES = ("line_emotions", "line_provenance")
_FIRST_SEEN_TABLES = ("vocab_lookups", "wiki_entries")
_PROFILE_TABLES = ("progress", "personal_notes", "reading_history")
_ACCOUNT_TABLES = ("chapter_marks", "watch_bookmarks")
_LINE_JSON = {"translation_versions": "lines_json", "line_history": "snapshot_json"}
_MAX_LINES_JSON = 64 * 1024 ** 2    # older line_history values are gzip (db.PLAIN_SNAPSHOTS)
# The pictures come after the characters they belong to, whose live ids they are filed under.
SERIES_CHILDREN = ("glossary_terms", "series_characters", "series_character_pictures",
                   "translation_memory", "word_replacements", "glossary_dismissals")


def columns(conn, table: str) -> list:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def has_table(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                        (table,)).fetchone() is not None


def _storable_words(value) -> bool:
    """Word timings stay within a transcription's size (a file may be
    hand-made); their content is rechecked on use."""
    return isinstance(value, str) and len(value) <= segment_splitting.MAX_STORED_WORD_BYTES


def _drop_unstorable_words(table: str, row: dict):
    if table == "lines" and not _storable_words(row.get("word_timings")):
        row.pop("word_timings", None)


def _insert(dst, table: str, row: dict, live_cols) -> int:
    cols = [c for c in row if c in live_cols]
    names = ", ".join(f'"{c}"' for c in cols)
    marks = ", ".join("?" for _ in cols)
    cur = dst.execute(f'INSERT INTO "{table}" ({names}) VALUES ({marks})',
                      [row[c] for c in cols])
    return cur.lastrowid


def _older_row(src, drama: dict) -> dict:
    """The snapshot's dramas row with the one-time default changes init_db made to the live library.
    The hard-sub interval: a snapshot that migration never ran on (an older backup) still holds the
    old 1.0 s default, and one from before the column holds none (the live column's own default is
    that same 1.0); both follow the current default instead."""
    row = sensitivity_preset.older_row(drama)
    value = row.get("hardsub_interval_sec")
    migrated = has_table(src, "app_settings") and src.execute(
        "SELECT 1 FROM app_settings WHERE key = ?", (HARDSUB_INTERVAL_MARKER,)).fetchone() is not None
    row["hardsub_interval_sec"] = 0.5 if value == 1.0 and not migrated else value
    return row


def table_rows(src, table: str, where: str, args) -> list:
    if not has_table(src, table):
        return []
    cur = src.execute(f'SELECT * FROM "{table}" WHERE {where}', args)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _import_file_ref(folder, value, subdir):
    """`value` (normalised to "/") when it is a plain file name, or
    "<subdir>/<plain name>", that stays inside `folder`; None otherwise,
    and always None when `folder` is None (the drama's files weren't
    imported). A name that is a folder there (e.g. "pages") is None: a
    file column naming it would let a media replace move the folder."""
    ref = stored_file_ref(value, subdir)
    if folder is None or ref is None:
        return None
    sub, _, name = ref.rpartition("/")
    path = delete_service.file_in_folder(os.path.join(folder, sub) if sub else folder, name)
    if path is None or os.path.isdir(path):
        return None
    return ref


def _sanitise_file_refs(table: str, row: dict, import_as):
    if table == "pages":
        # The edit history names bubble ids, and restored bubbles get new ones: an undo
        # could land on a different box that happens to hold the same values.
        row["edit_history"] = None
    if import_as is None:
        return
    for col, subdir in library_restore_sql.FILE_COLUMNS.get(table, {}).items():
        if col in row:
            row[col] = _import_file_ref(import_as.get("media_dir"), row[col], subdir)
    if table == "dramas" and not (row.get("audio_filename") or row.get("source_video_filename")):
        row["media_hash"] = None  # a backup file must not make a title with no media block a file


def _new_id(ids: dict, old):
    return ids.get(old) if isinstance(old, int) else None


def _remap_attached(attached, new_ids: dict):
    """Points a history copy's notes and emotion tags (db.attached_by_line) at the copied
    rows. One that was gone by the time of the backup has no row: its old id may be
    another's here."""
    for table in ("translation_notes", "line_emotions"):
        rows = attached.get(table) if isinstance(attached, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict):
                row["id"] = _new_id(new_ids[table], row.get("id"))


def _remap_json_lines(value, new_ids: dict, import_as=None):
    """Points the saved lines' ids, and their notes' and emotion tags', at the
    new rows. import_as (see
    _copy_drama): each saved dub_filename is sanitised like lines'
    (restoring the version writes it back into lines), and a value that
    isn't a list of lines becomes an empty list."""
    try:
        items = json.loads(gzip_text.unpack(value, _MAX_LINES_JSON) or "") if value else None
    except (ValueError, RecursionError):
        return value if import_as is None else "[]"
    if not isinstance(items, list):
        return value if import_as is None else "[]"
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        if item.get("id") is not None:
            # An id no line has, for one that was gone by then: without any, core.adopt_ids takes
            # it for a copy from before lines had ids and gives it whichever line is at its place.
            item["id"] = _new_id(new_ids["lines"], item["id"]) or -n
        _remap_attached(item.get("attached"), new_ids)
        if import_as is not None and "dub_filename" in item:
            item["dub_filename"] = _import_file_ref(import_as.get("media_dir"),
                                                    item["dub_filename"], "dub_clips")
    return json.dumps(items, ensure_ascii=False)


_MAX_LINE_FILE_BYTES = 32 * 1024 ** 2


def _by_new_id(values: dict, line_map: dict) -> dict:
    return {str(line_map[int(k)]): v for k, v in values.items() if int(k) in line_map}


def _renumber_clip_list(data: dict, line_map: dict) -> dict:
    for entry in data.values():
        for clip in entry.get("candidates") or []:
            clip["line_id"] = line_map.get(clip.get("line_id"))
    return data


# The files in a title's folder that name its lines by id. Not ear_marks.json, which is worked
# out again when the ids it was made for differ, nor the raw transcripts, which stay as they were
# written and are matched to lines by time.
_LINE_FILES = {
    "audio_tags.json": _by_new_id,
    "voice_refs/candidates/manifest.json": _renumber_clip_list,
    "timing_check.json": lambda data, line_map: {
        **data, "dismissed": [line_map[i] for i in data.get("dismissed") or [] if i in line_map],
        "suggestions": _by_new_id(data.get("suggestions") or {}, line_map)},
    "reading_speed_dismissed.json": lambda data, line_map: {
        **data, "dismissed": [[line_map[i], h] for i, h in data.get("dismissed") or [] if i in line_map]},
}


def renumber_line_files(folder: str | None, line_map: dict) -> None:
    """Points a copied title folder's files at the copy's own lines ({old id: new id}): an old id
    can be another of its lines here. A file that can't be read that way is removed, since a sound
    tag or a dismissal on the wrong line is worse than none."""
    if folder is None:
        return
    line_map = {old: new for old, new in line_map.items() if old is not None}
    for rel, renumber in _LINE_FILES.items():
        path = os.path.join(folder, *rel.split("/"))
        if not os.path.isfile(path):
            continue
        try:
            if os.path.getsize(path) > _MAX_LINE_FILE_BYTES:
                raise ValueError("too large")
            with open(path, encoding="utf-8") as fh:
                data = json.dumps(renumber(json.load(fh), line_map), ensure_ascii=False).encode()
        except (ValueError, TypeError, AttributeError, RecursionError):
            os.remove(path)
            continue
        atomic_write(path, data, binary=True)


def _renumber_failed_lines(dst, live_id: int, value, line_map: dict) -> None:
    """Gives the record of lines a translation run failed on the lines' new ids: "Retry failed
    lines" translates exactly the ids it names."""
    if not value:
        return
    try:
        entries = json.loads(value)
        for entry in entries:
            if isinstance(entry, dict) and "line_ids" in entry:
                entry["line_ids"] = [line_map.get(i) for i in entry["line_ids"]]
        renumbered = json.dumps(entries)
    except (ValueError, TypeError, RecursionError):
        return   # not a record the readers can use
    dst.execute("UPDATE dramas SET last_translate_errors = ? WHERE id = ?", (renumbered, live_id))


def _account_profile_accounts(src, owners: dict) -> dict:
    """{copy profile id: live account id or None} for the copy's reading profiles of sign-in accounts.
    Account ids differ between libraries, so an account's reading data goes to the live account
    matched by email (`owners`), and is dropped when none matches."""
    if "user_id" not in columns(src, "profiles"):
        return {}
    return {r["id"]: owners.get(r["user_id"])
            for r in table_rows(src, "profiles", "user_id IS NOT NULL", ())}


def _live_account_profile(dst, account: int) -> int:
    dst.execute("INSERT OR IGNORE INTO profiles (name, created_at, user_id) VALUES (?, ?, ?)",
                (f"Account {account}", clock.utcnow().isoformat(), account))
    return dst.execute("SELECT id FROM profiles WHERE user_id = ?", (account,)).fetchone()[0]


def _place_profile_row(dst, child: dict, profiles: set, account_profiles: dict) -> bool:
    """Points a restored progress, notes or history row at a live profile; False drops it (its profile
    is gone here, or belongs to an account with no live match)."""
    profile = child.get("profile_id")
    if profile in account_profiles:
        account = account_profiles[profile]
        if account is None:
            return False
        child["profile_id"] = _live_account_profile(dst, account)
        return True
    return profile is None or profile in profiles


def _live_ids(dst, table: str) -> set:
    return {r[0] for r in dst.execute(f'SELECT id FROM "{table}"')}


def _free_series_name(dst, name, label="restored") -> str:
    base = (str(name) if name else "Series").strip() or "Series"
    today = datetime.date.today().isoformat()
    candidate = f"{base} ({label} {today})"
    n = 2
    while dst.execute("SELECT 1 FROM series WHERE name = ?", (candidate,)).fetchone():
        candidate = f"{base} ({label} {today}, {n})"
        n += 1
    return candidate


def _import_series(src, dst, series: dict, import_as: dict, counts) -> tuple:
    """The file's series as a new one of the importer's, made once per import. One that was
    private in the file stays private, whatever the importer shares by default."""
    if series["id"] not in import_as["series"]:
        row = {**series, "owner_user_id": import_as["owner_user_id"],
               "is_private": int(bool(import_as["is_private"] or series.get("is_private"))),
               "name": _free_series_name(dst, series.get("name"), "imported")}
        row.pop("id")
        import_as["series"][series["id"]] = _insert_series(src, dst, series["id"], row, counts)
    return import_as["series"][series["id"]]


def _recreate_series(src, dst, series: dict, owners: dict, counts) -> tuple:
    """A series that is gone comes back from the snapshot. It keeps its id when that is free, so
    the next of its titles to be restored finds it instead of making another."""
    row = {**series, "owner_user_id": owners.get(series.get("owner_user_id"))}
    if dst.execute("SELECT 1 FROM series WHERE id = ?", (series["id"],)).fetchone():
        row.pop("id")
    if dst.execute("SELECT 1 FROM series WHERE name = ?", (row.get("name"),)).fetchone():
        row["name"] = _free_series_name(dst, row.get("name"))
    return _insert_series(src, dst, series["id"], row, counts)


def _live_characters(src, dst, series_id: int) -> dict:
    """{the snapshot's series_character id: the live one}: by id, else by name, since a series
    that was itself restored has new character ids."""
    live = dict(dst.execute("SELECT id, character_name FROM series_characters WHERE series_id = ?",
                            (series_id,)).fetchall())
    by_name = {name: cid for cid, name in live.items()}
    found = {c["id"]: c["id"] if c["id"] in live else by_name.get(c.get("character_name"))
             for c in table_rows(src, "series_characters", "series_id = ?", (series_id,))}
    return {old: new for old, new in found.items() if new is not None}


def _resolve_series(src, dst, series_id, drama_owner, owners, counts, import_as=None,
                    owner_unmatched=False) -> tuple:
    """(live series id or None, {old series_character id: live id},
    outcome "none" | "linked" | "recreated" | "dropped_private").
    A live series with the snapshot's id that is now someone else's
    private series (a private series takes only its owner's dramas, and here,
    a restore being the PC owner's own action, PC-made ones too) means the drama comes
    back with no series ("dropped_private") and nothing of it is copied --
    checked on the id alone, so a series its owner has since made private
    is never re-shared. Otherwise the drama is linked only when the live
    series has the same id AND the same name or creation time (a renamed
    series; the id alone is not enough, since after a whole-library restore
    of an older library a new series can have an id the snapshot used for a
    different one), and a name match alone never links. In every other case
    the series comes back from the snapshot (renamed
    "... (restored <date>)" if its name is taken) with its glossary,
    characters and memory, its owner matched by email (`owners`, see
    copy_drama); drama_owner is the already matched one, and
    owner_unmatched says it is None only because the copy's owner has no
    live match: that title is someone's, not the PC owner's, so it never
    joins another person's private series.
    import_as (see _copy_drama) skips all of that: the series is created
    new, owned by the importing user, once per source series, unless
    import_as["join"] names a live series of the same name the importer may
    use, which the snapshot series is merged into (_merge_into_series)."""
    if series_id is None:
        return None, {}, "none"
    srows = table_rows(src, "series", "id = ?", (series_id,))
    if not srows:
        return None, {}, "none"
    series = srows[0]
    if import_as is not None:
        join_id = import_as.get("join", {}).get(series.get("name"))
        if (series_id not in import_as["series"] and join_id is not None
                and _may_join(dst, join_id, import_as["owner_user_id"], bool(series.get("is_private")))):
            import_as["series"][series_id] = (join_id, _merge_into_series(
                src, dst, series_id, join_id, counts))
            import_as.setdefault("joined", set()).add(series_id)
        live_id, char_map = _import_series(src, dst, series, import_as, counts)
        return live_id, char_map, "recreated"
    live = dst.execute("SELECT id, owner_user_id, COALESCE(is_private, 0), name, created_at "
                       "FROM series WHERE id = ?", (series_id,)).fetchone()
    same = live is not None and (live[3] == series.get("name")
                                 or (live[4] and live[4] == series.get("created_at")))
    # The first of this person's titles to come back made the series the PC owner's, like itself.
    came_back = (live is not None and same and live[1] is None and series.get("owner_user_id") is not None
                 and owners.get(series["owner_user_id"]) is None)
    if live is not None and live[2] and not came_back and (
            owner_unmatched or (drama_owner is not None and drama_owner != live[1])):
        # Checked on the id alone, whatever the name: never copy or re-share
        # a series that is now someone else's private series.
        return None, {}, "dropped_private"
    if same:
        return series_id, _live_characters(src, dst, series_id), "linked"
    live_id, char_map = _recreate_series(src, dst, series, owners, counts)
    return live_id, char_map, "recreated"


# The column that names a row within its series, per series child table
# (each is UNIQUE with series_id): a row whose key the joined series already
# has is left as it is there.
_SERIES_CHILD_KEYS = {"glossary_terms": "term_original", "series_characters": "character_name",
                      "series_character_pictures": "series_character_id",
                      "translation_memory": "source_text", "word_replacements": "find_text",
                      "glossary_dismissals": "term_original"}


def _may_join(dst, live_series_id, owner_user_id, private_in_file: bool) -> bool:
    """A series private in the file never joins a shared one, which would show its titles to
    everyone. The rest is re-checked inside the import's transaction: the series may have gone
    private since the caller's ownership check (_resolve_series's rule)."""
    row = dst.execute("SELECT owner_user_id, COALESCE(is_private, 0) FROM series WHERE id = ?",
                      (live_series_id,)).fetchone()
    if row is None or (private_in_file and not row[1]):
        return False
    return not (row[1] and owner_user_id is not None and owner_user_id != row[0])


def _fingerprint(value):
    """A stored voice print as a list of numbers, or None for anything else."""
    try:
        vec = json.loads(value) if isinstance(value, str) else None
    except (ValueError, RecursionError):
        return None
    if not isinstance(vec, list) or not vec or not all(
            isinstance(x, (int, float)) and not isinstance(x, bool) for x in vec):
        return None
    return vec


def _samples(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _merge_character(dst, live: dict, incoming: dict):
    """Blends the incoming voice print into the live one, weighted by sample
    count (the same running mean db.speakers keeps), and fills blank aliases,
    notes and remembered voice description. Prints of different lengths come from different embedding
    models, so the live one is kept rather than averaging them."""
    updates = {}
    for col in ("aliases", "notes", "voice_design"):
        if not (live.get(col) or "").strip() and (incoming.get(col) or "").strip():
            updates[col] = incoming[col]
    new_fp = _fingerprint(incoming.get("voice_fingerprint"))
    if new_fp is not None:
        old_fp = _fingerprint(live.get("voice_fingerprint"))
        n_new = _samples(incoming.get("voice_fingerprint_samples")) or 1
        n_old = _samples(live.get("voice_fingerprint_samples"))
        if old_fp is None:
            updates["voice_fingerprint"], updates["voice_fingerprint_samples"] = (
                json.dumps(new_fp), n_new)
        elif len(old_fp) == len(new_fp):
            n_old = n_old or 1
            blended = [(a * n_old + b * n_new) / (n_old + n_new) for a, b in zip(old_fp, new_fp)]
            updates["voice_fingerprint"], updates["voice_fingerprint_samples"] = (
                json.dumps(blended), n_old + n_new)
    if updates:
        sets = ", ".join(f'"{c}" = ?' for c in updates)
        dst.execute(f"UPDATE series_characters SET {sets} WHERE id = ?",
                    [*updates.values(), live["id"]])


def _take_picture(child, char_map) -> bool:
    """Files a copied reference picture under its character's live id. False for a row to skip:
    its character wasn't copied, or its bytes aren't a picture (an imported file may be
    hand-made, and these bytes are shown and sent to engines)."""
    child["series_character_id"] = char_map.get(child.get("series_character_id"))
    if child["series_character_id"] is None or not cast_pictures.is_usable(child.get("image")):
        return False
    child["version"] = cast_pictures.version_of(child["image"])
    return True


def _merge_into_series(src, dst, series_id, live_id, counts) -> dict:
    """Adds the snapshot series' glossary, characters (with their pictures),
    memory, replacements and dismissals to an existing series;
    {old series_character id: live id}.
    What the live series already has wins: a character with the same name is
    the same character (its voice print blended), any other row with the
    same key is skipped."""
    counts["series_joined"] = 1
    char_map = {}
    for table in SERIES_CHILDREN:
        if not has_table(dst, table):
            continue
        live_cols = columns(dst, table)
        key = _SERIES_CHILD_KEYS[table]
        cur = dst.execute(f'SELECT * FROM "{table}" WHERE series_id = ?', (live_id,))
        names = [c[0] for c in cur.description]
        live_rows = {r[key]: r for r in (dict(zip(names, x)) for x in cur.fetchall())}
        n = 0
        for child in table_rows(src, table, "series_id = ? ORDER BY id", (series_id,)):
            old = child.pop("id", None)
            if table == "series_character_pictures" and not _take_picture(child, char_map):
                continue
            existing = live_rows.get(child.get(key))
            if existing is not None:
                if table == "series_characters":
                    _merge_character(dst, existing, child)
                    char_map[old] = existing["id"]
                continue
            if (table == "word_replacements"
                    and len(live_rows) >= word_replacement_service.MAX_REPLACEMENTS):
                continue  # the editor refuses more, as for a new series
            child["series_id"] = live_id
            if table == "series_characters":
                child["voice_bank_id"] = None  # bank ids are per library; this id may name another voice here
            new = _insert(dst, table, child, live_cols)
            live_rows[child.get(key)] = {**child, "id": new}
            if table == "series_characters":
                char_map[old] = new
            n += 1
        counts[table] = n
    return char_map


def _insert_series(src, dst, series_id, row, counts) -> tuple:
    """Inserts the series row and its glossary, characters and memory;
    (live series id, {old series_character id: live id})."""
    # The group's id belongs to the library the snapshot came from. Auto-run spends money as the
    # person who switched it on, so a series never comes back with it running.
    live_id = _insert(dst, "series", {**row, "shared_group_id": None, "auto_pipeline": None},
                      columns(dst, "series"))
    counts["series"] = counts.get("series", 0) + 1
    char_map = {}
    for table in SERIES_CHILDREN:
        live_cols = columns(dst, table)
        n = 0
        for child in table_rows(src, table, "series_id = ? ORDER BY id", (series_id,)):
            if table == "word_replacements" and n >= word_replacement_service.MAX_REPLACEMENTS:
                break  # the editor refuses more, so a crafted file can't push a series past it
            old = child.pop("id", None)
            if table == "series_character_pictures" and not _take_picture(child, char_map):
                continue
            child["series_id"] = live_id
            if table == "series_characters":
                child["voice_bank_id"] = None  # bank ids are per library; this id may name another voice here
            new = _insert(dst, table, child, live_cols)
            if table == "series_characters":
                char_map[old] = new
            n += 1
        counts[table] = counts.get(table, 0) + n
    return live_id, char_map


def _note_copied_line(line_map, line_by_idx, line, old, new):
    line_map[old] = new
    if old is not None:
        # The first line at a position, as the line-id migration picks it.
        line_by_idx[line.get("idx")] = min(old, line_by_idx.get(line.get("idx"), old))


def _remap_line_ref(table, child, line_map, line_by_idx) -> bool:
    """Points a copied row at its line's new id. False when the row must be
    skipped (an emotion tag or provenance row whose line wasn't copied)."""
    if "line_id" not in child:
        # A copy from before lines had ids points at a line by position.
        child["line_id"] = line_by_idx.get(child.get("line_idx"))
    if child.get("line_id") is not None:
        child["line_id"] = line_map.get(child["line_id"])
        if child["line_id"] is None and table in _LINE_OWNED_TABLES:
            return False
    return True


def _remap_first_seen(table, child, line_map):
    if table in _FIRST_SEEN_TABLES and child.get("first_seen_line_id") is not None:
        child["first_seen_line_id"] = line_map.get(child["first_seen_line_id"])
    if table == "wiki_entries" and child.get("known_through_line_id") is not None:
        child["known_through_line_id"] = line_map.get(child["known_through_line_id"])


def refuse_newer_copy(src):
    """A copy last opened by a newer Baihe may hold values this version would
    misread, the same reason a whole-library restore refuses it."""
    from lib.errors import NewerDatabaseError
    running = db._running_app_version()
    if not running:
        return
    try:
        db._refuse_newer_database(db.stored_app_version(src), running)
    except NewerDatabaseError:
        raise InvalidInputError(lrs.BACKUP_FROM_NEWER_APP) from None


def _account_marks(rows: list, owners: dict) -> list:
    """A copy's chapter marks as rows of live accounts, one per account and chapter. 0 is
    the PC itself in every library; a mark of an account with no live match is dropped. A
    copy from before marks were kept per account names none: every profile's marks fold
    into the PC's (read if any read it, as the upgrade does)."""
    merged = {}
    for row in rows:
        account = row.get("user_id", 0)
        if account != 0:
            account = owners.get(account)
        if account is None:
            continue
        kept = merged.setdefault((account, row.get("chapter_id")), {
            "drama_id": row.get("drama_id"), "user_id": account, "chapter_id": row.get("chapter_id"),
            "read_at": None, "bookmarked": 0})
        times = [t for t in (kept["read_at"], row.get("read_at")) if isinstance(t, str) and t]
        kept["read_at"] = min(times) if times else None
        kept["bookmarked"] = int(bool(kept["bookmarked"] or row.get("bookmarked")))
    return list(merged.values())


def _account_rows(rows: list, owners: dict) -> list:
    """A copy's rows as rows of live accounts: 0 is the PC itself in every library, and a row
    of an account with no live match is dropped."""
    kept = []
    for row in rows:
        account = row.get("user_id", 0)
        if account != 0:
            account = owners.get(account)
        if account is not None:
            kept.append({**row, "user_id": account})
    return kept


def _as_live_accounts(table: str, rows: list, owners: dict) -> list:
    """The rows of a per-account table as rows of live accounts; any other table's rows as they are."""
    if table == "chapter_marks":
        return _account_marks(rows, owners)
    return _account_rows(rows, owners) if table == "watch_bookmarks" else rows


def _set_accounts(row, drama, import_as, owners) -> None:
    """The copy's owner, creator and privacy (see copy_drama)."""
    if import_as is not None:
        row["owner_user_id"] = import_as["owner_user_id"]
        row["is_private"] = int(bool(import_as["is_private"] or drama.get("is_private")))
        row["notion_page_id"] = None
        # Creator ids name another library's accounts; delete-mine must not trust them.
        row["created_by_user_id"] = None
        _sanitise_file_refs("dramas", row, import_as)
    else:
        row["owner_user_id"] = owners.get(drama.get("owner_user_id"))
        row["created_by_user_id"] = owners.get(drama.get("created_by_user_id"))


def _relink_own_glossary(src, dst, old_id: int, live_id: int, owner, owners, counts,
                         import_as=None) -> None:
    """The private series holding a title's own terms outlives the title, so a restored title finds
    it again: only while it is still there under the same id and owner and the same name or creation
    time, since an id can mean another series after a whole-library restore. One that is gone comes back from the snapshot,
    and an import brings its own copy."""
    # One link per title: a crafted file's table need not have the key that says so.
    for link in table_rows(src, "title_glossary_series", "drama_id = ? LIMIT 1", (old_id,)):
        for series in table_rows(src, "series", "id = ?", (link["series_id"],)):
            if import_as is not None:
                # Merged into a series that was already here: that one isn't the title's own.
                if series["id"] not in import_as.get("joined", ()):
                    dst.execute("INSERT OR IGNORE INTO title_glossary_series (drama_id, series_id) "
                                "VALUES (?, ?)",
                                (live_id, _import_series(src, dst, series, import_as, counts)[0]))
                continue
            if not dst.execute("SELECT 1 FROM series WHERE id = ?", (series["id"],)).fetchone():
                _recreate_series(src, dst, series, owners, counts)
            dst.execute("INSERT OR IGNORE INTO title_glossary_series (drama_id, series_id) "
                        "SELECT ?, id FROM series WHERE id = ? AND (name = ? OR created_at = ?) "
                        "AND owner_user_id IS ?",
                        (live_id, series["id"], series["name"], series["created_at"], owner))


def _copy_bubbles(src, dst, page_ids: dict) -> int:
    live_cols = columns(dst, "bubbles")
    n = 0
    for old_page, new_page in page_ids.items():
        for bubble in table_rows(src, "bubbles", "page_id = ?", (old_page,)):
            bubble.pop("id", None)
            bubble["page_id"] = new_page
            _insert(dst, "bubbles", bubble, live_cols)
            n += 1
    return n


def copy_drama(src, dst, old_id: int, new_id, title_suffix, import_as=None, owners=None,
               media_dir=None, line_map=None) -> tuple:
    """Inserts the drama and its children into dst (inside the caller's
    transaction). new_id None = a fresh id. Returns (live id, counts,
    series outcome -- see _resolve_series).
    owners ({copy account id: live account id}, library_restore_sql's
    owner_map) names the live owner of the drama and a recreated series;
    an id it lacks becomes the PC owner (NULL). Account ids repeat across
    libraries, so keeping the copy's id could hand a private title to
    whoever has that id now.
    import_as (a backup from another library, see backup_import_service) =
    {"owner_user_id", "is_private", "series": {}, "media_dir"}: the owner
    comes from it and never from the file, so does the privacy (but what was
    private in the file stays private), the series is new
    unless it joins one named in import_as["join"] (see _resolve_series), old `notion_page_id` is dropped, per-profile tables (profile ids
    mean something else here) are not copied, and each file
    reference (library_restore_sql.FILE_COLUMNS) is kept only when it names a file inside
    media_dir (None = no files imported, so all are cleared).
    media_dir: a restore's staged folder of the title, whose files are pointed at the new lines; line_map: filled {old line id: new}."""
    drama = table_rows(src, "dramas", "id = ?", (old_id,))
    if not drama:
        raise NotFoundError("That title isn't in the snapshot.")
    drama = drama[0]
    counts = {}
    profiles = _live_ids(dst, "profiles")
    row = _older_row(src, drama)
    owners = owners or {}
    account_profiles = _account_profile_accounts(src, owners)
    _set_accounts(row, drama, import_as, owners)
    # db.auth.assign_drama_series lets only the PC owner's titles (owner NULL)
    # join another account's private series; an unmatched owner only looks
    # like one after the remap.
    owner_unmatched = (import_as is None and drama.get("owner_user_id") is not None
                       and row["owner_user_id"] is None)
    series_id, char_map, series_outcome = _resolve_series(
        src, dst, drama.get("series_id"), row["owner_user_id"], owners, counts, import_as,
        owner_unmatched)
    row["series_id"] = series_id
    if series_id is not None:
        row["is_private"] = 0   # a drama in a series follows the series (decision 4)
    elif series_outcome == "dropped_private":
        row["is_private"] = 1   # it was hidden by the series it lost
    if new_id is None:
        row.pop("id", None)
    else:
        row["id"] = new_id
    if title_suffix:
        key = "title_en" if (row.get("title_en") or "").strip() else "title_zh"
        row[key] = f"{(row.get(key) or '').strip()} {title_suffix}".strip()
    row["updated_at"] = clock.utcnow().isoformat()
    live_id = _insert(dst, "dramas", row, columns(dst, "dramas"))
    counts["dramas"] = 1
    if not owner_unmatched:
        _relink_own_glossary(src, dst, old_id, live_id, row["owner_user_id"], owners, counts, import_as)

    line_by_idx, new_ids = {}, {t: {} for t in ("lines", "pages", "translation_notes", "line_emotions")}
    new_ids["lines"] = line_map = {} if line_map is None else line_map
    for table in CHILD_TABLES:
        if table == "bug_reports" and not has_table(dst, table) and has_table(src, table):
            db.ensure_legacy_bug_reports(dst)
        if not has_table(dst, table):
            continue
        if import_as is not None and (table in _PROFILE_TABLES or table in _ACCOUNT_TABLES):
            counts[table] = 0
            continue
        live_cols = columns(dst, table)
        n = 0
        rows = table_rows(src, table, "drama_id = ?", (old_id,))
        rows = _as_live_accounts(table, rows, owners)
        for child in rows:
            old = child.pop("id", None)
            child["drama_id"] = live_id
            _sanitise_file_refs(table, child, import_as)
            if table in _PROFILE_TABLES and not _place_profile_row(dst, child, profiles, account_profiles):
                continue
            if table in _LINE_REF_TABLES and not _remap_line_ref(table, child, line_map,
                                                                 line_by_idx):
                continue
            _remap_first_seen(table, child, line_map)
            if "series_character_id" in child and child["series_character_id"] is not None:
                child["series_character_id"] = char_map.get(child["series_character_id"])
                if child["series_character_id"] is None and table == "voice_suggestion_dismissals":
                    continue
            if table in _LINE_JSON:
                col = _LINE_JSON[table]
                child[col] = _remap_json_lines(child.get(col), new_ids, import_as)
            _drop_unstorable_words(table, child)
            new = _insert(dst, table, child, live_cols)
            if table == "lines":
                _note_copied_line(line_map, line_by_idx, child, old, new)
            elif table in new_ids:
                new_ids[table][old] = new
            n += 1
        counts[table] = n
    db.settle_copied_marks(dst, live_id)
    _renumber_failed_lines(dst, live_id, row.get("last_translate_errors"), line_map)
    renumber_line_files(media_dir if import_as is None else import_as.get("media_dir"), line_map)
    if new_ids["pages"] and has_table(src, "bubbles"):
        counts["bubbles"] = _copy_bubbles(src, dst, new_ids["pages"])
    return live_id, counts, series_outcome


def stage_novel_text(zf: zipfile.ZipFile, old_id: int, staging: str):
    """stage_media for the text a database-only backup keeps apart from the media."""
    return stage_media(zf, old_id, staging, backup_novel_text.ZIP_DIR, backup_novel_text.FILES)


def stage_media(zf: zipfile.ZipFile, old_id: int, staging: str, top: str = "dramas", only=None):
    """Extracts dramas/<old_id>/... into a new folder inside `staging` (an
    import's db.new_media_staging folder); returns its path, or None when
    the snapshot has no files for this drama. Member names were already
    checked by validate_backup_file; each target is re-checked to stay
    inside. `top` and `only`: see stage_novel_text."""
    prefix = f"{top}/{old_id}/"
    members = [i for i in zf.infolist()
               if (name := i.filename.replace("\\", "/")).startswith(prefix) and not i.is_dir()
               and (only is None or name[len(prefix):] in only)]
    if not members:
        return None
    if len(members) > lbr.RESTORE_MAX_MEMBERS or any(
            i.file_size > _MAX_MEMBER_BYTES for i in members):
        raise InvalidInputError("The title's files in the snapshot look corrupted or unsafe "
                                "to extract.")
    if not las.has_disk_room(db.DRAMAS_DIR, sum(i.file_size for i in members)):
        raise InvalidInputError("Not enough free disk space to restore this title's files.")
    folder = os.path.join(staging, f"drama-{int(old_id)}")
    os.makedirs(folder)
    base = os.path.realpath(folder)
    try:
        for info in members:
            rel = info.filename.replace("\\", "/")[len(prefix):]
            dest = os.path.realpath(os.path.join(folder, *rel.split("/")))
            if not dest.startswith(base + os.sep):
                raise InvalidInputError("The backup contains an unsafe file path.")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zf.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder


def claim_folder(drama_id: int, conflict: str):
    """dramas/<drama_id> must not exist for a drama being added: a leftover
    of an import that never committed is cleared, anything else is renamed
    aside (db.claim_new_drama_folder); 409 when that fails."""
    try:
        db.claim_new_drama_folder(drama_id)
    except db.DramaFolderConflict:
        raise ConflictError(conflict) from None


def move_media_in(staging: str, folders: dict, conflict: str):
    """Call inside the transaction, with the new drama rows inserted:
    {new drama id: staged folder}. Refuses before moving anything when a
    new id's folder already exists, records the journal (db's media
    journal), then renames each staged folder to dramas/<id>. The caller
    commits next; on any failure it calls _end_media_staging."""
    for did in folders:
        claim_folder(did, conflict)
    db.write_media_journal(staging, folders)
    for did, path in folders.items():
        if not db.move_staged_folder(staging, did, path):
            raise ConflictError(conflict)
    _fsync_dir(db.DRAMAS_DIR)


def end_media_staging(staging: str) -> bool:
    """Ends an import's staging (see db.finish_media_staging): after a
    commit only the markers, journal and staging folder go; otherwise the
    folders it moved into place go too. False when something was left in
    place (logged by id; the journal stays, so the next start retries)."""
    try:
        return db.finish_media_staging(staging)
    except (OSError, sqlite3.Error):
        log.warning("An import's staging folder could not be removed")
        return False


def restore_drama(drama_id, confirm=False, confirm_text="", actor_id=None,
                  snapshot=None) -> dict:
    """Restores one drama from a copy: the one named `snapshot` (matched
    against the backup folder's listing), else the newest readable one.
    Needs confirm=True and
    confirm_text "RESTORE". Refused while a restore, bulk delete, storage
    cleanup, backup or export holds the library. The drama keeps its id
    when that id (and its folder) are free, else it becomes a new drama
    titled "... (restored <date>)". Returns {drama_id, restored_as_new,
    title, media_restored, snapshot (the copy's name), snapshot_kind,
    series, owners_reassigned (how many of the title and a recreated series
    went to another account id: the live one with the same email, or the
    PC owner), copy_has_accounts (False: the copy has no usable account, so
    every owner became the PC owner), counts, skipped_tables}."""
    if isinstance(drama_id, bool) or not isinstance(drama_id, int) or drama_id < 1:
        raise InvalidInputError("A title id is a positive whole number.")
    las.require_confirm(confirm, confirm_text, RESTORE_CONFIRM_TEXT, "Restoring a title")
    if job_running():
        raise ConflictError("A backup is running -- wait for it to finish.")
    with las.maintenance("restoring a title"), storage.job_workdir() as tmp:
        db.recover_media_imports()
        staging = staged = None
        with _snapshot_lock:
            copy = _pick_copy(snapshot)[0]
            path = copy["path"]
            lbr.validate_backup_file(path, check_disk=False, check_limits=False)
            try:
                with zipfile.ZipFile(path) as zf:
                    manifest = _read_manifest(zf)
                    if drama_id not in [d.get("id") for d in manifest["dramas"]
                                        if isinstance(d, dict)]:
                        raise NotFoundError("That title isn't in the snapshot.")
                    snap_db = extract_db(zf, tmp)
                    if manifest["kind"] == "full":
                        staging = db.new_media_staging()
                        staged = stage_media(zf, drama_id, staging)
                    elif drama_id in backup_novel_text.titles_in(zf):
                        staging = db.new_media_staging()
                        staged = stage_novel_text(zf, drama_id, staging)
            except (OSError, zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error):
                if staging is not None:
                    end_media_staging(staging)
                raise InvalidInputError(_BAD_SNAPSHOT) from None
            except BaseException:
                if staging is not None:
                    end_media_staging(staging)
                raise
        try:
            return _restore_from(snap_db, drama_id, staging, staged, manifest, actor_id,
                                 copy["name"])
        finally:
            if staging is not None:
                end_media_staging(staging)


def _owners_reassigned(src, drama_id, series_outcome, owners) -> int:
    drama = table_rows(src, "dramas", "id = ?", (drama_id,))[0]
    old = [drama.get("owner_user_id")]
    if series_outcome == "recreated":
        old += [r.get("owner_user_id") for r in
                table_rows(src, "series", "id = ?", (drama.get("series_id"),))]
    return sum(1 for o in old if o is not None and owners.get(o) != o)


# What makes two edit-log rows the same edit: the snapshot's copy and the copy kept
# when the title was deleted.
_SAME_EDIT_COLUMNS = {"edit_samples": ("created_at", "zh", "ai_version", "user_version"),
                      "source_edits": ("created_at", "path", "before_zh", "after_zh")}


def _take_back_edit_log(dst, old_id: int, live_id: int):
    """The rows kept when this title was deleted rejoin it. One the snapshot also held
    was just copied with its line links, so the kept copy is dropped rather than
    counted twice; edits made after the snapshot rejoin without a line."""
    for table in EDIT_LOG_TABLES:
        same = " AND ".join(f"k.{c} IS {table}.{c}" for c in _SAME_EDIT_COLUMNS[table])
        dst.execute(f"DELETE FROM {table} WHERE deleted_drama_id = ? AND EXISTS "
                    f"(SELECT 1 FROM {table} k WHERE k.drama_id = ? AND {same})",
                    (old_id, live_id))
        dst.execute(f"UPDATE {table} SET drama_id = ?, deleted_drama_id = NULL, "
                    "deleted_title = NULL WHERE deleted_drama_id = ?", (live_id, old_id))


def _restore_from(snap_db, drama_id, staging, staged, manifest, actor_id, copy_name) -> dict:
    folder_free = not os.path.lexists(os.path.join(db.DRAMAS_DIR, str(drama_id)))
    keep_id = db.get_drama(drama_id) is None and folder_free
    suffix = None if keep_id else f"(restored {datetime.date.today().isoformat()})"
    conflict = ("A folder for the restored title is already in the library's dramas folder "
                "and could not be moved aside; nothing was restored.")
    with contextlib.closing(sqlite3.connect(ro_uri(snap_db), uri=True)) as src, \
            contextlib.closing(db.get_conn()) as dst:
        src.execute("PRAGMA trusted_schema = OFF")
        try:
            dst.execute("BEGIN IMMEDIATE")
            refuse_newer_copy(src)
            copy_has_accounts = library_restore_sql.has_usable_accounts(src)
            owners = library_restore_sql.owner_map_between(dst, src)
            live_id, counts, series_outcome = copy_drama(src, dst, drama_id, drama_id if keep_id else None,
                                          suffix, owners=owners, media_dir=staged)
            _take_back_edit_log(dst, drama_id, live_id)
            reassigned = _owners_reassigned(src, drama_id, series_outcome, owners)
            claim_folder(live_id, conflict)   # never inherit a stray dramas/<new id>
            if staged is not None:
                move_media_in(staging, {live_id: staged}, conflict)
            dst.commit()
        except BaseException as exc:
            dst.rollback()
            if staging is not None and not end_media_staging(staging):
                raise ServiceError("The title was not restored, but some of its files could not "
                                   "be cleaned up and are still in the library's dramas folder; "
                                   "the app tries again at the next start.") from None
            if isinstance(exc, (ServiceError, KeyboardInterrupt, SystemExit)):
                raise
            log.warning("Single-drama restore failed: %s", type(exc).__name__)
            raise ServiceError("The title could not be restored; nothing was changed.") \
                from None
        title = dst.execute("SELECT COALESCE(NULLIF(title_en, ''), title_zh) FROM dramas "
                            "WHERE id = ?", (live_id,)).fetchone()[0]
    try:
        from services import auth_service
        auth_service.write_audit(actor_id, "library.restore_drama",
                                 f"drama {drama_id} restored from backup copy {copy_name} "
                                 f"as title {live_id}; {reassigned} owner"
                                 f"{'' if reassigned == 1 else 's'} matched by email or given "
                                 f"to the PC owner"
                                 f"{'' if copy_has_accounts else ' (the copy has no accounts)'}")
    except Exception:
        log.warning("Could not write the audit entry for a drama restore")
    return {"drama_id": live_id, "restored_as_new": not keep_id, "title": title or "",
            "media_restored": staged is not None and manifest["kind"] == "full", "snapshot": copy_name,
            "snapshot_kind": manifest["kind"],
            "series": series_outcome,
            "owners_reassigned": reassigned, "copy_has_accounts": copy_has_accounts,
            "counts": counts, "skipped_tables": sorted(_SKIPPED_TABLES)}
