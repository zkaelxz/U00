"""
services/novel_chapter_delete_service.py -- delete one saved novel chapter: its text in the
raw-novel file, its entry in the chapter list, and its lines (with their translations and notes).

Built on the chapter move (novel_chapter_move_service): the same lock, journal and recovery, and the
same refusals. It is refused unless every saved chapter is found in the lines in order from the first
line, each chapter's lines are exactly its saved text, the file has no unsplit text, the lines are
untimed, and no interrupted import still holds a retry offset into the file; anything less would have
to guess where the chapter's lines end. Every other line keeps its id, text, translation and notes;
only their positions move up.

Order: a copy of the chapter list and raw text (and the deleted lines) goes to
backups/deleted-chapters first, then the text and chapter list are swapped, and the lines are removed
last in one transaction. A stop between those two leaves a journal the next start finishes (the delete
was asked for), so a chapter's lines are never left pointing at text that is gone. A failure in the
process undoes the file swap. The translation text is re-copied only while it is a copy of the raw
text; otherwise it still holds the chapter and is reported stale.

No FastAPI import; answers carry counts and the snapshot's folder name, never a path.
"""
import contextlib
import filecmp
import json
import logging
import os
import shutil
import time

import db
from core import line_from_row
from lib import file_lock
from lib.errors import ConflictError, InvalidInputError, NotFoundError
from novel import novel_text
from services import (drama_service, media_upload_service, novel_chapter_edit_service as edit,
                      novel_chapter_move_service as mv, novel_line_chapters_service as mapping,
                      ownership_service, sources_import_service)
from sources import chapter_manifest as manifest
from sources import pipeline

log = logging.getLogger(__name__)

SNAPSHOT_SUBDIR = ("backups", "deleted-chapters")
_LAST = ("This is the title's only saved chapter. Delete the whole title instead.")


def _root() -> str:
    return os.path.join(db.LIBRARY_DIR, *SNAPSHOT_SUBDIR)


def delete_chapter(drama_id: int, number: int, expected_title: str = "", confirm: bool = False,
                   principal=None) -> dict:
    if confirm is not True:
        raise InvalidInputError("Deleting a chapter needs confirm=true.")
    ownership_service.require_drama(drama_id)
    ownership_service.require_editable(principal, "drama", drama_id)
    if not os.path.isdir(os.path.join(db.DRAMAS_DIR, str(int(drama_id)))):
        raise ConflictError(mv._NOT_SPLIT)
    with media_upload_service.folder_write(drama_id):
        if drama_service.job_running_for_drama(drama_id):
            raise ConflictError(edit._BUSY)
        with pipeline._page_lock(drama_id), contextlib.ExitStack() as held:
            try:
                held.enter_context(mv._move_lock(drama_id, timeout=mv._MOVE_WAIT_SECONDS))
            except file_lock.LockTimeout:
                raise ConflictError(mv._LOCK_BUSY) from None
            if not mv._recover(drama_id):
                raise ConflictError(mv._STUCK)
            return _delete_locked(drama_id, number, expected_title)


def _checked(drama_id: int, number: int, expected_title: str):
    found = manifest.safe_file(drama_id, manifest.RAW_NOVEL_FILENAME)
    known = manifest.load(drama_id)
    if found is None or known is None or known["size"] != found[1].st_size:
        raise ConflictError(mv._NOT_SPLIT)
    chapters = known["chapters"]
    if not 1 <= number <= len(chapters):
        raise NotFoundError("No such saved chapter.")
    if len(chapters) < 2:
        raise ConflictError(_LAST)
    if expected_title and (chapters[number - 1]["title"] or "") != expected_title:
        raise ConflictError("The chapters changed since this list was loaded. Reload and try again.")
    sep = pipeline._as_written("\n\n")
    if not mv._contiguous(chapters, len(sep)) or sum(
            c["length"] for c in chapters) + len(sep) * (len(chapters) - 1) != found[1].st_size:
        raise ConflictError("The saved text has parts outside the chapter list, so a chapter can't "
                            "be deleted without changing the rest of it.")
    if sources_import_service.text_retry_waiting(drama_id):
        raise ConflictError("A chapter import for this title was interrupted and still has a retry "
                            "waiting, which would point at the wrong text after a delete. Finish or "
                            "clear that retry first.")
    return found[0], chapters, sep


def _snapshot(drama_id: int, number: int, raw: str, lines: list) -> str:
    os.makedirs(_root(), exist_ok=True)
    now_ns = time.time_ns()
    name = (f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime(now_ns // 10**9))}-{now_ns % 10**9:09d}-"
            f"delete-novel-{drama_id}-chapter-{number}")
    folder = os.path.join(_root(), name)
    os.makedirs(folder)
    shutil.copy2(raw, os.path.join(folder, manifest.RAW_NOVEL_FILENAME))
    shutil.copy2(manifest.manifest_path(drama_id), os.path.join(folder, manifest.MANIFEST_FILENAME))
    with open(os.path.join(folder, "deleted-lines.json"), "w", encoding="utf-8") as f:
        json.dump([{k: r.get(k) for k in ("id", "idx", "zh", "en")} for r in lines], f,
                  ensure_ascii=False)
    return name


def _delete_locked(drama_id: int, number: int, expected_title: str) -> dict:
    raw, chapters, sep = _checked(drama_id, number, expected_title)
    rows = db.load_lines(drama_id)
    starts = mapping.starts_from_manifest(drama_id, [mapping.norm(r.get("zh")) for r in rows])
    if ([n for n, _t, _p in starts] != list(range(1, len(chapters) + 1)) or starts[0][2] != 0):
        raise ConflictError(mv._NOT_ALIGNED)
    if not mv._untimed(rows):
        raise ConflictError("These lines have their own times, so deleting a chapter would put the "
                            "lines after it out of step with the audio. Only untimed novel lines "
                            "can be deleted this way.")
    if not mv._lines_match_text(raw, chapters, rows, starts):
        raise ConflictError(mv._NOT_ALIGNED)
    first = starts[number - 1][2]
    end = starts[number][2] if number < len(starts) else len(rows)
    doomed = rows[first:end]
    deleted_ids = [r["id"] for r in doomed]
    kept = mv.remaining_lines(rows, deleted_ids)
    folder = os.path.dirname(raw)
    order = [n for n in range(1, len(chapters) + 1) if n != number]
    originals = [line_from_row(r) for r in rows]
    # The notes and emotion tags seen now: one added to a deleted line before the save raises a
    # conflict (and the rollback below) instead of being deleted unseen.
    known_notes = {n["id"] for n in db.list_translation_notes(drama_id)}
    known_emotions = db.line_emotion_ids(drama_id)
    narration = os.path.join(folder, novel_text.NOVEL_SOURCE_FILENAME)
    narration_is_copy = os.path.isfile(narration) and filecmp.cmp(raw, narration, shallow=False)
    title = chapters[number - 1]["title"] or f"Chapter {number}"

    tmp_raw, tmp_man = mv._write_moved(raw, folder, chapters, order, sep)
    snapshot = None
    raw_swapped = manifest_removed = False
    try:
        snapshot = _snapshot(drama_id, number, raw, doomed)
        mv._write_journal(drama_id, raw, rows, kept, tmp_raw, tmp_man, narration_is_copy)
        _add_deleted_ids(drama_id, deleted_ids)
        db.save_line_history_snapshot(drama_id, originals, "before deleting a chapter")
        for path in (raw, manifest.manifest_path(drama_id)):
            shutil.copyfile(path, path + edit.BACKUP_SUFFIX)
        # Dropped first, as a move does: a stop between the swaps reads as unsplit text, never as
        # the old chapter list over the new text.
        os.remove(manifest.manifest_path(drama_id))
        manifest_removed = True
        edit._swap_in(tmp_raw, raw)
        raw_swapped = True
        edit._swap_in(tmp_man, manifest.manifest_path(drama_id))
        db.save_lines(drama_id, kept, expect_unchanged=originals, known_note_ids=known_notes,
                      known_emotion_ids=known_emotions)
    except BaseException as e:
        for tmp in (tmp_raw, tmp_man):
            if os.path.exists(tmp):
                os.remove(tmp)
        # A save that committed and then raised leaves the lines already deleted: the text is
        # then not rolled back (it would lose the chapter's text while its lines are gone).
        saved = isinstance(e, Exception) and raw_swapped and [
            r["id"] for r in db.load_lines(drama_id)] == [ln.id for ln in kept]
        if not saved:
            # The journal stays when the undo is only partial, so recovery can still finish it.
            mv._roll_back(drama_id, raw, folder, raw_swapped, manifest_removed, False, [], rows)
            mv._remove_journal(drama_id)
            if snapshot:
                shutil.rmtree(os.path.join(_root(), snapshot), ignore_errors=True)
            raise
    warnings = []
    try:
        db.shift_last_lines(drama_id, first, len(doomed), len(kept))
    except Exception:
        log.warning("Could not move readers' places after deleting a chapter of title %s", drama_id,
                    exc_info=True)
        warnings.append("Someone's place in the text may be a few lines off.")
    translation_updated = narration_is_copy and edit._copy_to_translation_text(raw, narration, folder)
    mv._remove_journal(drama_id)
    return {"drama_id": drama_id, "number": number, "title": title, "lines_deleted": len(doomed),
            "snapshot": snapshot, "translation_text_updated": bool(translation_updated),
            "translation_text_stale": os.path.isfile(narration) and not translation_updated,
            "warnings": warnings}


def _add_deleted_ids(drama_id: int, deleted_ids: list) -> None:
    """Marks the journal just written as a delete's, so recovery finishes it."""
    path = mv._journal_path(drama_id)
    journal = mv._read_journal(path)
    if journal is None:
        raise ConflictError(mv._STUCK)
    journal["deleted_ids"] = list(deleted_ids)
    mv._write_durably(path, json.dumps(journal))
