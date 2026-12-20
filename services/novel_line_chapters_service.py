"""
services/novel_line_chapters_service.py -- which lines of a novel title belong to which
saved chapter, derived from the lines and the raw-novel chapter manifest.

Lines are cut paragraph by paragraph from the text that was built from the saved
chapters, and each chapter is saved with its title as its first paragraph, so a
chapter starts at the line whose text is that title. Nothing is stored: the mapping is
recomputed from the current lines, so editing, merging or re-splitting lines can never
leave a stale chapter mark behind. When the manifest is missing or does not cover the
text (an upload or an old title), chapter headings in the lines are used instead.

Read-only; returns counts and titles, never text or paths. No FastAPI import.
"""
import bisect
import os
import re

import db
from novel import novel_text
from services import novel_chapters_service, ownership_service
from sources import chapter_manifest as manifest


def norm(text) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def starts_from_manifest(drama_id: int, norm_lines: list) -> list:
    """[(chapter number, title, first line position)] for each saved chapter whose
    title line was found, in order. A chapter whose title line is not found (an
    untitled one, or its title line was edited) is skipped without moving the scan, so
    one missing title does not lose the chapters after it."""
    raw = novel_chapters_service._raw_file(drama_id)
    if raw is None:
        return []
    blocks, split = novel_chapters_service.file_blocks(drama_id, raw[2])
    if not split:
        return []
    positions = {}
    for pos, text in enumerate(norm_lines):
        positions.setdefault(text, []).append(pos)
    starts, cursor = [], 0
    for number, block in enumerate(blocks, 1):
        title = norm(block["title"])
        found = positions.get(title) if title else None
        if not found:
            continue
        at = bisect.bisect_left(found, cursor)
        if at == len(found):
            continue
        starts.append((number, block["title"], found[at]))
        cursor = found[at] + 1
    return starts


def _starts_from_headings(rows: list) -> list:
    """A heading line starts a chapter only when prose follows it before the next
    heading, so a contents page does not become one chapter per title."""
    starts, number, pending = [], 0, None
    for pos, row in enumerate(rows):
        text = (row.get("zh") or "").strip()
        if novel_text.is_heading_text(text):
            if pending is None:
                pending = (pos, text)
        elif text and pending is not None:
            number += 1
            starts.append((number, pending[1], pending[0]))
            pending = None
    return starts


def chapters_stamp(drama_id: int) -> tuple:
    """A value that changes when the saved chapters (the manifest or the raw novel it
    describes) change, read from the files' size and time only: for caches built on
    start_positions."""
    out = []
    for path in (manifest.manifest_path(drama_id), manifest.raw_path(drama_id)):
        try:
            st = os.stat(path)
            out.append((st.st_size, st.st_mtime_ns))
        except OSError:
            out.append(None)
    return tuple(out)


def start_positions(drama_id: int, texts: list) -> list:
    """The line positions where chapters start, from each line's source text in order,
    found as line_chapters finds them."""
    starts = starts_from_manifest(drama_id, [norm(t) for t in texts]) \
        or _starts_from_headings([{"zh": t} for t in texts])
    return [first for _number, _title, first in starts]


def _split(drama_id: int) -> tuple:
    """(lines, chapter starts, source): the lines and where each chapter begins."""
    rows = db.load_lines(drama_id)
    starts = starts_from_manifest(drama_id, [norm(r.get("zh")) for r in rows])
    source = "saved"
    if not starts:
        starts, source = _starts_from_headings(rows), "headings"
    return rows, starts, source


def chapter_lines(drama_id: int, number: int) -> list:
    """The lines of chapter `number` as the title page counts them; empty
    when there is no such chapter."""
    rows, starts, _source = _split(drama_id)
    for n, (num, _title, first) in enumerate(starts):
        if num == number:
            return rows[first:starts[n + 1][2] if n + 1 < len(starts) else len(rows)]
    return []


def line_chapters(drama_id: int) -> dict:
    ownership_service.require_drama(drama_id)
    rows, starts, source = _split(drama_id)
    chapters = []
    volume, scanned = "", 0
    for n, (number, title, first) in enumerate(starts):
        end = starts[n + 1][2] if n + 1 < len(starts) else len(rows)
        # A volume heading sits just before the first chapter it covers, so the
        # scan runs through this chapter's title line and carries the last one
        # seen forward to the chapters after it.
        for r in rows[scanned:first + 1]:
            if novel_text.is_volume_heading_text(r.get("zh")):
                volume = (r.get("zh") or "").strip()
        scanned = first + 1
        part = rows[first:end]
        chapters.append({
            "number": number, "title": title, "first_idx": rows[first]["idx"],
            "title_en": (rows[first].get("en") or "").strip(), "part": volume,
            "line_count": len(part),
            "translated": sum(1 for r in part if (r.get("en") or "").strip()),
            "reviewed": sum(1 for r in part if r.get("reviewed"))})
    return {"drama_id": drama_id, "total_lines": len(rows),
            "source": source if chapters else "", "chapters": chapters}
