"""
services/subtitle_import_service.py -- bring a timed subtitle or lyric file
(SRT, VTT, ASS/SSA, LRC) into a title.

Two ways in, chosen by the user (default "source"):
- "source": the cues become the title's lines, the file's times authoritative.
  Replacing lines that already exist needs `confirm_replace_lines`.
- "translation": cue text goes onto the existing lines whose time it overlaps
  by more than half; nothing is matched by position. Overwriting a
  translation that is already there needs `confirm_overwrite`.

`preview_import` and `import_subtitle` share one plan, so what the preview
counts is what the import writes. The whole file is parsed and checked before
anything is written, so a file with blocking problems changes nothing, and
every write takes a history snapshot first (undo via the returned handle).
Re-aligning the new lines against the audio is the existing Re-time job, which
the caller starts from the returned `line_ids`.
"""

import copy
import hashlib
import json
from typing import Optional

import core as core_module
import media_inspect
import db
import source_change
import subtitle_ass
import subtitle_parse
import subtitle_sidecar
from translate import translation_finish
from services import ownership_service, restructure_service
from services.lines_service import MAX_LINE_TEXT_CHARS
from lib.errors import InvalidInputError

MODES = ("source", "translation")
SAMPLE_CUES = 5
SNAPSHOT_LABEL = "before subtitle import"
# How far a cue's start may sit from a current line with the same text and
# still count as that line (a re-exported file's times drift by rounding).
KEEP_MATCH_SECONDS = 1.0
# As many imports' ASS headers as line history keeps snapshots, so undoing
# back to any of them finds its header.
KEPT_ASS_HEADERS = 10


def _parse(drama: dict, data: bytes, filename: str, encoding: Optional[str]):
    try:
        return subtitle_parse.parse_subtitle(
            data, filename or "", encoding=encoding or None,
            language=drama.get("source_language"))
    except subtitle_parse.SubtitleParseError as e:
        raise InvalidInputError(str(e)) from None


def _header_key(header) -> Optional[str]:
    if header is None:
        return None
    return hashlib.sha256(json.dumps(header, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _event_json(cue, header_key) -> Optional[str]:
    return json.dumps({**cue.ass, "header": header_key}, ensure_ascii=False) if cue.ass else None


def _kept_headers(stored, header) -> str:
    """The title's ass_styles with this import's header added (newest last)."""
    old = subtitle_ass.decode_ass_json(stored)
    headers = old.get("headers") if old else None
    headers = dict(headers) if isinstance(headers, dict) else {}
    key = _header_key(header)
    headers.pop(key, None)
    headers[key] = header
    return json.dumps({"headers": dict(list(headers.items())[-KEPT_ASS_HEADERS:])}, ensure_ascii=False)


# Largest old x new table the exact alignment builds for one cluster of
# near-in-time repeats; a bigger one (thousands of the same cue within a few
# seconds) falls back to the cheap in-order pairing so memory stays bounded.
MAX_ALIGN_CELLS = 1_000_000
# The same bound for a whole import: many clusters under the per-cluster cap
# could still add up to minutes of pure-Python table filling. Past it the rest
# fall back to the in-order pairing.
MAX_TOTAL_ALIGN_CELLS = 5_000_000


def _pair_greedy(old_starts: list, new_starts: list) -> list:
    pairs, o = [], 0
    for k, start in enumerate(new_starts):
        while o < len(old_starts) and old_starts[o] < start - KEEP_MATCH_SECONDS:
            o += 1
        if o < len(old_starts) and old_starts[o] <= start + KEEP_MATCH_SECONDS:
            pairs.append((o, k))
            o += 1
    return pairs


def _align_piece(old_starts: list, new_starts: list, budget: list) -> list:
    """`budget` is a one-item list holding the cells the whole import may still build."""
    n, m = len(old_starts), len(new_starts)
    if n * m > MAX_ALIGN_CELLS or n * m > budget[0]:
        return _pair_greedy(old_starts, new_starts)
    budget[0] -= n * m
    # best[i][j] = (pairs, -total gap) for old[i:] against new[j:]
    best = [[(0, 0.0)] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            top = max(best[i + 1][j], best[i][j + 1])
            gap = abs(old_starts[i] - new_starts[j])
            if gap <= KEEP_MATCH_SECONDS:
                take = best[i + 1][j + 1]
                top = max(top, (take[0] + 1, take[1] - gap))
            best[i][j] = top
    pairs, i, j = [], 0, 0
    while i < n and j < m:
        gap = abs(old_starts[i] - new_starts[j])
        if gap <= KEEP_MATCH_SECONDS and best[i][j] == (best[i + 1][j + 1][0] + 1, best[i + 1][j + 1][1] - gap):
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return pairs


def _align_in_order(old_starts: list, new_starts: list, budget: list | None = None) -> list:
    """Pairs (old position, new position) of two time-sorted lists of the same
    text: the most pairs whose starts are within KEEP_MATCH_SECONDS, then the
    least total time gap, never crossing. Either side may skip entries, so a
    repeat the file dropped doesn't shift every later pairing onto the wrong
    row (and its notes). Entries more than KEEP_MATCH_SECONDS from their
    neighbours can't pair across that gap, so each cluster is aligned alone."""
    if budget is None:
        budget = [MAX_TOTAL_ALIGN_CELLS]
    merged = sorted([(t, 0, i) for i, t in enumerate(old_starts)] + [(t, 1, j) for j, t in enumerate(new_starts)])
    pieces, current = [], []
    for item in merged:
        if current and item[0] - current[-1][0] > KEEP_MATCH_SECONDS:
            pieces.append(current)
            current = []
        current.append(item)
    if current:
        pieces.append(current)
    pairs = []
    for piece in pieces:
        olds = [(t, i) for t, side, i in piece if side == 0]
        news = [(t, j) for t, side, j in piece if side == 1]
        if not olds or not news:
            continue
        pairs.extend((olds[a][1], news[b][1])
                     for a, b in _align_piece([t for t, _ in olds], [t for t, _ in news], budget))
    return pairs


def _keep_matching_lines(new_lines: list, translations, lines: list) -> int:
    """Gives each new line the id of the current line that has the same text at
    about the same time, and its other fields (notes, emotion tags, speaker,
    flags, dub clip), so a full sync updates that row in place. Notes and
    emotion tags live on the row, not on the Line, so a line given a new id
    would lose them with no undo (the history snapshot holds line fields only).
    Returns how many were kept."""
    old_by_text, new_by_text = {}, {}
    for old in lines:
        old_by_text.setdefault((old.zh or "").strip(), []).append(old)
    for i, new in enumerate(new_lines):
        new_by_text.setdefault(new.zh.strip(), []).append(i)
    kept = 0
    budget = [MAX_TOTAL_ALIGN_CELLS]
    for text, indexes in new_by_text.items():
        olds = sorted(old_by_text.get(text, []), key=lambda o: o.start)
        indexes = sorted(indexes, key=lambda k: new_lines[k].start)
        for o, k in _align_in_order(
                [x.start for x in olds], [new_lines[i].start for i in indexes], budget):
            best, i = olds[o], indexes[k]
            new = new_lines[i]
            keeper = copy.copy(best)
            keeper.orig = dict(best.orig) if best.orig is not None else None
            keeper.merged_ids = []
            keeper.idx, keeper.start, keeper.end, keeper.ass_event = new.idx, new.start, new.end, new.ass_event
            if translations:
                keeper.en = new.en
            new_lines[i] = keeper
            kept += 1
    return kept


def _plan(drama_id: int, parsed, mode: str, split_bilingual: bool, translation_first: bool, lines: list) -> dict:
    """What an import would do, without writing. `lines` are the title's
    current Line objects."""
    if mode not in MODES:
        raise InvalidInputError(f"mode must be one of: {', '.join(MODES)}.")
    cues, translations, unsplit = parsed.cues, None, 0
    if split_bilingual:
        cues, translations, unsplit = subtitle_parse.split_bilingual(cues, translation_first)
    plan = {"mode": mode, "unsplit_cues": unsplit, "existing_line_count": len(lines)}
    if mode == "source":
        header_key = _header_key(parsed.ass_header)
        plan["new_lines"] = [
            core_module.Line(idx=i, start=c.start, end=c.end, zh=c.text,
                             en=translations[i].text if translations else "",
                             ass_event=_event_json(c, header_key))
            for i, c in enumerate(cues)]
        plan["replaces_lines"] = len(lines)
        plan["kept_lines"] = _keep_matching_lines(plan["new_lines"], translations, lines)
        kept_ids = {ln.id for ln in plan["new_lines"] if ln.id is not None}
        plan["notes_removed"] = len(db.line_ids_with_refs(drama_id, {ln.id for ln in lines} - kept_ids))
        return plan
    if not lines:
        raise InvalidInputError("This title has no lines yet. Import the file as source lines first.")
    texts = translations if translations is not None else cues
    texts = [c for c in texts if c.text.strip()]
    ordered = sorted(lines, key=lambda ln: ln.start)
    matched = subtitle_parse.match_cues_to_lines(texts, ordered)
    updates, overwrites = {}, 0
    for k, group in matched.items():
        line = ordered[k]
        # Lines hold single text; several cues over one line read as one sentence.
        new_en = " ".join(c.text.replace("\n", " ") for c in group)[:MAX_LINE_TEXT_CHARS]
        if new_en != (line.en or ""):
            updates[line.id] = new_en
            if (line.en or "").strip():
                overwrites += 1
    plan.update(updates=updates, matched_lines=len(matched), overwrites=overwrites,
                unmatched_cues=len(texts) - sum(len(g) for g in matched.values()))
    return plan


def _describe(parsed) -> dict:
    cues = parsed.cues
    return {
        "format": parsed.format,
        "encoding": parsed.encoding,
        "encoding_guessed": parsed.encoding_guessed,
        "cue_count": len(cues),
        "duration_seconds": round(max((c.end for c in cues), default=0.0), 3),
        "detected_language": subtitle_sidecar.detect_language("\n".join(c.text for c in cues)),
        "bilingual_suspected": subtitle_parse.looks_bilingual(cues),
        "problems": [{"code": p.code, "severity": p.severity, "message": p.message, "count": p.count}
                     for p in parsed.problems],
        "blocking": parsed.blocking,
        "sample": [{"start": c.start, "end": c.end, "text": c.text[:200]} for c in cues[:SAMPLE_CUES]],
    }


def preview_import(drama_id: int, data: bytes, filename: str = "", *, encoding: Optional[str] = None,
                   mode: str = "source", split_bilingual: bool = False,
                   translation_first: bool = False) -> dict:
    """Parse and check a file and say what importing it would do. Writes
    nothing. Raises InvalidInputError for an unusable file."""
    drama = ownership_service.require_drama(drama_id)
    parsed = _parse(drama, data, filename, encoding)
    out = _describe(parsed)
    out["mode"] = mode
    lines = db.load_line_objects(drama_id)
    try:
        plan = _plan(drama_id, parsed, mode, split_bilingual, translation_first, lines)
    except InvalidInputError as e:
        # "No lines to put a translation on" is an answer for the preview, not a failure.
        if mode != "translation" or lines:
            raise
        out.update(existing_line_count=0, replaces_lines=0, kept_lines=0, notes_removed=0, matched_lines=0, unmatched_cues=0,
                   overwrites=0, unsplit_cues=0, blocked_reason=e.message)
        return out
    out.update(existing_line_count=plan["existing_line_count"], unsplit_cues=plan["unsplit_cues"],
               replaces_lines=plan.get("replaces_lines", 0), kept_lines=plan.get("kept_lines", 0),
               notes_removed=plan.get("notes_removed", 0), matched_lines=plan.get("matched_lines", 0),
               unmatched_cues=plan.get("unmatched_cues", 0), overwrites=plan.get("overwrites", 0),
               blocked_reason=None)
    return out


def import_subtitle(drama_id: int, data: bytes, filename: str = "", *, encoding: Optional[str] = None,
                    mode: str = "source", split_bilingual: bool = False,
                    translation_first: bool = False, confirm_replace_lines: bool = False,
                    confirm_overwrite: bool = False, own_job_id: Optional[str] = None) -> dict:
    """Write the file into the title. Returns the counts, the ids of the
    lines written or changed and an undo handle. Raises InvalidInputError for
    an unusable file or a missing confirmation (details.reason names which),
    ConflictError while a job is changing the title's lines or when a line,
    note or emotion tag was saved after the import began (nothing is written)."""
    drama = ownership_service.require_drama(drama_id)
    parsed = _parse(drama, data, filename, encoding)
    if parsed.blocking:
        raise InvalidInputError("This file has problems that stop the import: "
                                + " ".join(p.message for p in parsed.problems if p.severity == "error"))
    with restructure_service.exclusive_write(drama_id, own_job_id):
        # Review autosave and the notes routes take no drama lock, so what they save from here on
        # is checked inside the sync's transaction. Read before the lines, so a note or tag
        # added after either read is unknown.
        known_notes = restructure_service.note_ids(drama_id)
        known_emotions = db.line_emotion_ids(drama_id)
        current = db.load_line_objects(drama_id)
        plan = _plan(drama_id, parsed, mode, split_bilingual, translation_first, current)
        if mode == "source":
            if current and not confirm_replace_lines:
                lost = plan["notes_removed"]
                warning = (f" {lost} line(s) that the file doesn't match have notes or emotion tags, "
                           "which are deleted and can't be restored by undo." if lost else "")
                raise InvalidInputError(
                    f"This title already has {len(current)} line(s); importing replaces them. "
                    "Lines with the same text at the same time keep their notes and emotion tags."
                    + warning + " Confirm to continue (the old lines are saved to history first).",
                    details={"reason": "confirm_replace_lines", "existing_line_count": len(current),
                             "notes_removed": lost})
            written = plan["new_lines"]
            history_id = db.save_line_history_snapshot(drama_id, current, SNAPSHOT_LABEL) if current else None
            if parsed.ass_header is not None:
                # Before the lines: a failure between the two writes then
                # leaves an unused header, never events without theirs.
                stored = (db.get_drama(drama_id) or {}).get("ass_styles")
                db.update_drama(drama_id, ass_styles=_kept_headers(stored, parsed.ass_header))
            db.save_lines(drama_id, written, expect_unchanged=current, known_note_ids=known_notes,
                          known_emotion_ids=known_emotions)
            db.update_drama(drama_id, status="aligned")
            # A bilingual file can fill every English line at once.
            translation_finish.mark_translated_if_complete(drama_id)
        else:
            if plan["overwrites"] and not confirm_overwrite:
                raise InvalidInputError(
                    f"{plan['overwrites']} line(s) already have a translation that this file would "
                    "replace. Confirm to continue (the old text is saved to history first).",
                    details={"reason": "confirm_overwrite", "overwrites": plan["overwrites"]})
            written = [ln for ln in current if ln.id in plan["updates"]]
            history_id = None
            if written:
                history_id = db.save_line_history_snapshot(drama_id, current, SNAPSHOT_LABEL)
                for ln in written:
                    ln.en = plan["updates"][ln.id]
                    source_change.clear_for_new_english(ln)
                # Field-limited and compare-and-set so a translation edited since the load is kept.
                kept = set(db.save_lines(drama_id, written, fields=("en", "flag", "flag_note"),
                                         only_if_unchanged=True))
                written = [ln for ln in written if ln.id not in kept]
                # The AI translate path syncs the status after its write; an imported
                # file that fills the last blank must move the title the same way.
                translation_finish.mark_translated_if_complete(drama_id)
        handle = restructure_service.undo_handle(drama_id, history_id) if history_id else None
    return {"mode": mode, "format": parsed.format, "encoding": parsed.encoding,
            "lines_written": len(written), "line_ids": [ln.id for ln in written],
            "replaced_lines": plan.get("replaces_lines", 0),
            "kept_lines": plan.get("kept_lines", 0),
            "matched_lines": plan.get("matched_lines", 0),
            "unmatched_cues": plan.get("unmatched_cues", 0),
            "undo": handle}


_EXTRACT_FAILED = {
    "not_subtitle": "That isn't a subtitle track of this file.",
    "image": "That track is made of pictures (PGS or DVD), which can't be imported as text yet.",
    "missing": "Importing a track needs ffmpeg, which isn't installed or isn't on PATH.",
    "timeout": "Reading the subtitle track took too long.",
    "failed": "ffmpeg couldn't read that subtitle track.",
    "too_large": f"That track is too large (at most {subtitle_parse.MAX_FILE_BYTES // (1024 * 1024)} MB).",
}


def _track_file(drama_id: int, track_index: int) -> tuple:
    # Imported here: metadata_service sits beside this module, not below it.
    from services import metadata_service
    drama = ownership_service.require_drama(drama_id)
    path = metadata_service.stored_media_path(drama_id, drama)
    if path is None:
        raise InvalidInputError("This title has no media file yet.")
    try:
        return media_inspect.extract_text_subtitle(path, track_index)
    except media_inspect.SubtitleExtractError as e:
        raise InvalidInputError(_EXTRACT_FAILED.get(e.reason, _EXTRACT_FAILED["failed"])) from None


def preview_track(drama_id: int, track_index: int, **options) -> dict:
    """preview_import for a subtitle track inside the title's own media file."""
    data, filename = _track_file(drama_id, track_index)
    return preview_import(drama_id, data, filename, **options)


def import_track(drama_id: int, track_index: int, **options) -> dict:
    """import_subtitle for a subtitle track inside the title's own media file."""
    data, filename = _track_file(drama_id, track_index)
    return import_subtitle(drama_id, data, filename, **options)
