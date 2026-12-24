"""
sources/chapter_manifest.py -- which chapters sit where in a drama's
`raw_novel_context.txt`.

The raw-novel file is plain text: each imported chapter is appended as
`<title>\\n\\n<text>` after a blank line, with no marker that a later reader
could tell from the chapter's own paragraphs. So the import pipeline also
writes `raw_novel_chapters.json` beside it: per chapter the title, source
site and import time, plus the byte range its block occupies in the file.

The manifest is only a hint. It records the file's size after the last
chapter it knows about; a reader trusts it only while that still equals
the file's real size, so an upload, a paste or a hand edit (which change
the size, and also drop the manifest) can never make it point into the
wrong text. Old titles have no manifest and are read as one unsplit block.
Nothing here ever raises into the import: a manifest that can't be
written or read just then stays as it is, and the next chapter lists what
was added meanwhile as one unsplit entry.

The text helpers read byte ranges with the same decoding the other
raw-novel readers use (UTF-8, replacement characters, universal
newlines), in chunks, so a multi-megabyte file is never held whole.
"""

import bisect
import io
import json
import logging
import os
import stat
import time
from typing import Optional

import db
from engine_backends.shared import display_url
from lib.atomic_write import atomic_write
from sources.chapter_order import chapter_key

log = logging.getLogger(__name__)

MANIFEST_FILENAME = "raw_novel_chapters.json"
RAW_NOVEL_FILENAME = "raw_novel_context.txt"
_VERSION = 1
_CHUNK = 64 * 1024
_MAX_TITLE = 200
_MAX_URL = 2000
# A UTF-8 character is at most 4 bytes; this many bytes always hold the last
# `n` characters of a block for n up to _TAIL_CHARS.
_TAIL_CHARS = 400
# A checkpoint is taken at a line end at least this many bytes after the
# previous one; 64 KiB keeps a 10M-character block to a few hundred entries.
_CHECKPOINT_BYTES = 64 * 1024
# A block with no line break for this long gets no further checkpoints
# rather than being held in memory.
_MAX_PENDING_BYTES = 8 * 1024 * 1024


def _url(value) -> str:
    link = display_url(value)
    return link if len(link) <= _MAX_URL else ""


def manifest_path(drama_id: int) -> str:
    return os.path.join(db.DRAMAS_DIR, str(int(drama_id)), MANIFEST_FILENAME)


def raw_path(drama_id: int) -> str:
    return os.path.join(db.DRAMAS_DIR, str(int(drama_id)), RAW_NOVEL_FILENAME)


_REPARSE_POINT = 0x400   # FILE_ATTRIBUTE_REPARSE_POINT: Windows junctions and symlinks


def safe_file(drama_id: int, filename: str):
    """(real path, lstat result) for `filename` in the drama's folder, or
    None. A link anywhere on the way (or a link as the file itself) counts
    as not present, so readers that return file contents can't be pointed
    outside the folder."""
    base = os.path.realpath(os.path.join(db.DRAMAS_DIR, str(int(drama_id))))
    # normpath: on Windows realpath gives "pages\x.png" for a stored "pages/x.png".
    joined = os.path.normpath(os.path.join(base, filename))
    real = os.path.realpath(joined)
    try:
        inside = os.path.commonpath([base, real]) == base
    except ValueError:   # different Windows drives
        inside = False
    if not inside or real != joined:
        return None
    try:
        st = os.lstat(real)
    except OSError:
        return None
    if (stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode)
            or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT):
        return None
    return real, st


class _Range(io.RawIOBase):
    """Reads at most `length` bytes from the current position of `f`."""

    def __init__(self, f, length: int):
        self._f = f
        self._left = max(0, int(length))

    def readable(self):
        return True

    def readinto(self, buf):
        n = min(len(buf), self._left)
        if n <= 0:
            return 0
        data = self._f.read(n)
        buf[:len(data)] = data
        self._left -= len(data)
        return len(data)


def _open_text(f, start: int, length: int):
    f.seek(start)
    return io.TextIOWrapper(io.BufferedReader(_Range(f, length)), encoding="utf-8",
                            errors="replace", newline=None)


def slice_text(f, start: int, length: int, skip: int, take: int, checkpoints=None) -> str:
    """`take` characters after `skip` characters of the block at bytes
    [start, start+length) of the open binary file `f`. `checkpoints` (from
    index_block) lets the read begin near `skip` instead of at the block's
    start."""
    if checkpoints and skip > 0:
        at = bisect.bisect_right(checkpoints, (skip, float("inf"))) - 1
        if at >= 0:
            chars_before, bytes_before = checkpoints[at]
            start, length, skip = start + bytes_before, length - bytes_before, skip - chars_before
    text = _open_text(f, start, length)
    while skip > 0:
        got = text.read(min(skip, _CHUNK))
        if not got:
            return ""
        skip -= len(got)
    return text.read(max(0, take))


def index_block(f, start: int, length: int) -> tuple:
    """(total characters, checkpoints) of the block in one pass. A
    checkpoint is (characters before, bytes before) at a point just after a
    newline byte: there the decoder holds no half character and no pending
    carriage return, so decoding from it gives the same characters as
    decoding from the block's start."""
    checkpoints = []
    total = done = 0
    buf = bytearray()
    f.seek(start)
    while done + len(buf) < length:
        data = f.read(min(_CHUNK, length - done - len(buf)))
        if not data:
            break
        buf += data
        if len(buf) >= _CHECKPOINT_BYTES:
            cut = buf.rfind(b"\n") + 1
            if cut:
                total += chars_of(bytes(buf[:cut]).decode("utf-8", errors="replace"))
                done += cut
                del buf[:cut]
                checkpoints.append((total, done))
            elif len(buf) > _MAX_PENDING_BYTES:
                return total + count_chars(f, start + done, length - done), checkpoints
    total += chars_of(bytes(buf).decode("utf-8", errors="replace"))
    return total, checkpoints


def count_chars(f, start: int, length: int) -> int:
    text = _open_text(f, start, length)
    total = 0
    while True:
        got = text.read(_CHUNK)
        if not got:
            return total
        total += len(got)


def tail_text(f, start: int, length: int, n: int = _TAIL_CHARS) -> str:
    """The last `n` characters of the block (newlines normalised)."""
    back = min(length, n * 4 + 4)
    f.seek(start + length - back)
    data = f.read(back)
    text = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace",
                            newline=None).read()
    if back < length:
        text = text.lstrip("�")   # the cut may fall inside a character
    return text[-n:]


def load(drama_id: int) -> Optional[dict]:
    """The manifest as {"size": int, "chapters": [entry, ...]}, or None
    when it is missing, can't be read or isn't shaped as expected."""
    try:
        return _read(drama_id)
    except OSError:
        return None


def _read(drama_id: int) -> Optional[dict]:
    """`load`, but an OSError is raised: the list is there and must not be
    taken for a missing one."""
    try:
        found = safe_file(drama_id, MANIFEST_FILENAME)
        if found is None:
            return None
        with open(found[0], encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != _VERSION or not isinstance(data.get("size"), int):
            return None
        rows = data.get("chapters")
        if not isinstance(rows, list):
            return None
        chapters = []
        for row in rows:
            start, length, chars = row["start"], row["length"], row["chars"]
            if not all(isinstance(v, int) and v >= 0 for v in (start, length, chars)):
                return None
            chapters.append({
                "title": str(row.get("title") or "")[:_MAX_TITLE],
                "source": str(row.get("source") or "")[:60],
                "imported_at": str(row.get("imported_at") or "")[:20],
                "start": start, "length": length, "chars": chars,
                "url": _url(row.get("url")), "unsplit": bool(row.get("unsplit"))})
        return {"size": data["size"], "chapters": chapters}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def not_held(drama_id: int, chapters, links_are_places: bool = False) -> set:
    """Ids of the `chapters` [(id, title, link)] of one series that the raw
    novel lacks, going by the links and titles in the manifest. Empty while
    that doesn't split all of the text: a chapter wrongly taken for missing
    would be saved twice. `links_are_places`: see SourceAdapter.chapter_ids_are_places."""
    found, known = safe_file(drama_id, RAW_NOVEL_FILENAME), load(drama_id)
    if (found is None or known is None or known["size"] != found[1].st_size
            or any(r["unsplit"] for r in known["chapters"])):
        return set()
    links = {cid: _url(link) for cid, _title, link in chapters}
    saved = {r["url"] for r in known["chapters"] if r["url"]}
    # A row with a listed chapter's link is that chapter only: numbering can start again in each volume.
    # On a site that links by place it can be another one's by now.
    titles = {chapter_key(r["title"]) for r in known["chapters"]
              if links_are_places or r["url"] not in links.values()}
    return {cid for cid, title, _link in chapters
            if links[cid] not in saved and chapter_key(title) not in titles}


def drop(drama_id: int) -> bool:
    """Called when the raw novel is replaced or removed. False when the
    manifest is still there afterwards, so the caller can refuse to go on."""
    try:
        os.remove(manifest_path(drama_id))
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("Could not remove the chapter manifest for drama %s", drama_id)
        return False
    return True


def put_back(drama_id: int, known: Optional[dict]) -> None:
    """The list `load` gave before `drop`, for a raw novel that then could
    not be replaced or removed: it still describes the text."""
    try:
        if known:
            _save(drama_id, known["size"], known["chapters"])
    except OSError:
        log.warning("Could not put back the chapter manifest for drama %s", drama_id)


def serialise(size: int, chapters: list) -> str:
    """The manifest text for a raw-novel file of `size` bytes."""
    return json.dumps({"version": _VERSION, "size": size, "chapters": chapters},
                      ensure_ascii=False)


def _save(drama_id: int, size: int, chapters: list) -> None:
    atomic_write(manifest_path(drama_id), serialise(size, chapters), prefix=".chapters_", suffix=".part")


def chars_of(text: str) -> int:
    """How many characters `text` reads back as (universal newlines)."""
    return len(text.replace("\r\n", "\n").replace("\r", "\n"))


def record(drama_id: int, *, pre_size: int, post_size: int, content_start: int,
           content_length: int, content_chars: int, title: str = "", source: str = "",
           url: str = "") -> None:
    """Notes a chapter just written at bytes [content_start, +content_length)
    of the raw-novel file, which was `pre_size` bytes before the write and
    is `post_size` after it. Text already in the file that the manifest
    doesn't account for becomes one leading unsplit entry."""
    try:
        _record(drama_id, pre_size, post_size, content_start, content_length, content_chars,
                title, source, url)
    except Exception:
        log.warning("Could not update the chapter manifest for drama %s", drama_id,
                    exc_info=True)


def record_book(drama_id: int, text: str, starts: list) -> None:
    """Lists the chapters of a whole book just written as the raw-novel file
    (an upload or a paste of `text`), from `starts` [(char offset, title)]
    (novel_text.chapter_starts). Text before the first chapter (a title page,
    a blurb) is listed under its own first line. Writes nothing when `starts`
    is empty, so a text without headings stays one unsplit block."""
    if not starts:
        return
    try:
        bounds = [0] + [offset for offset, _title in starts] if text[:starts[0][0]].strip() \
            else [offset for offset, _title in starts]
        titles = [title for _offset, title in starts]
        if len(bounds) > len(titles):
            titles.insert(0, text[:starts[0][0]].strip().split("\n", 1)[0].strip()[:60])
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        chapters, written = [], 0
        for n, start in enumerate(bounds):
            end = bounds[n + 1] if n + 1 < len(bounds) else len(text)
            # Bytes as the text-mode write put them on disk (os.linesep newlines).
            written += len(_as_written(text[:start])) if n == 0 else 0
            block = text[start:end].rstrip()
            gap = text[start:end][len(block):]
            length = len(_as_written(block))
            chapters.append({"title": titles[n][:_MAX_TITLE], "source": "", "url": "",
                             "imported_at": now, "start": written, "length": length,
                             "chars": chars_of(block), "unsplit": False})
            written += length + len(_as_written(gap))
        _save(drama_id, written, chapters)
    except Exception:
        log.warning("Could not list the chapters of drama %s", drama_id, exc_info=True)


def _as_written(text: str) -> bytes:
    return text.replace("\n", os.linesep).encode("utf-8")


def _still_there(f, chapters: list) -> bool:
    """Whether the last titled chapter still starts with its title. A text made
    longer by hand can have a blank line where the list ends by chance."""
    last = next((c for c in reversed(chapters) if c["title"]), None)
    if last is None:
        return True
    title = "".join(last["title"].split())
    head = slice_text(f, last["start"], last["length"], 0, 2 * _MAX_TITLE)
    return "".join(head.split()).startswith(title)


def _record(drama_id, pre_size, post_size, content_start, content_length, content_chars,
            title, source, url):
    known = _read(drama_id)
    chapters, listed = (known["chapters"], known["size"]) if known else ([], 0)
    if listed != pre_size:
        # A retried chapter that an earlier attempt already recorded. Matched by
        # range alone: the pipeline's retry path can run after later writes
        # changed the file's size, and size-mismatch must not discard the list.
        if any(c["start"] == content_start and c["length"] == content_length for c in chapters):
            return
        gap = _as_written("\n\n")
        with open(raw_path(drama_id), "rb") as f:
            f.seek(listed)
            # The list is only behind when the text goes on where it ends, as an append writes it. That
            # happens when the list could not be saved for a chapter: another program had it open.
            if chapters and listed < pre_size and f.read(len(gap)) == gap and _still_there(f, chapters):
                start = listed + len(gap)
            else:
                chapters, start = [], 0
            if pre_size > start:
                chapters.append({"title": "", "source": "", "imported_at": "", "url": "", "start": start,
                                 "length": pre_size - start, "chars": count_chars(f, start, pre_size - start),
                                 "unsplit": True})
    chapters.append({
        "title": (title or "")[:_MAX_TITLE], "source": (source or "")[:60], "url": _url(url),
        "imported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "start": content_start, "length": content_length, "chars": content_chars, "unsplit": False})
    _save(drama_id, post_size, chapters)
