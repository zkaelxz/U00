"""
sources/pipeline.py -- handing fetched content to the rest of the app.

The whole point of the adapter interface is that nothing downstream
needs to know where a page came from:

  * Comic pages are written exactly the way Scanlate's own "Upload page
    image(s)" does it -- `<drama>/pages/page_NNNN.<ext>` plus a
    db.create_page() row -- so OCR/translate/typeset treat them the same
    as a manual upload.
  * Novel text goes into the same `raw_novel_context.txt` Workspace's
    raw-novel upload writes, through the same novel.novel_text.load_novel_text_for_context()
    a pasted/uploaded .txt goes through.
  * Multi-chapter imports run as a background job: selected chapters only,
    one paced request at a time, live "Chapter 3 / 10 -- waiting before
    next request..." progress, Cancel honoured between requests.
"""

import contextlib
import hashlib
import io
import os
import re
import threading
import time

import background_jobs
from jobs import job_launch
from comic import comic_chapters
import db
from engine_backends.redaction import redact_secrets

from . import base, chapter_manifest, health, ladder, registry, store
from .cache import RawCache
from .http_transport import Cancelled
from .models import (ChallengeDetected, ChapterInfo, FailureReason, SourceError,
                     TermsProhibited)

# Scanlate's uploader accepts these as-is; anything else (webp, avif,
# gif...) is converted to PNG first so downstream code sees the same
# formats it always has.
_NATIVE_EXTS = {".png", ".jpg", ".jpeg"}

# A chapter's pages are all held in memory until they are written together
# (so a failure keeps none of them); each is capped at 20 MB, which alone
# would allow gigabytes for a long chapter.
_MAX_CHAPTER_BYTES = 500 * 1024 * 1024

RAW_NOVEL_FILENAME = "raw_novel_context.txt"

_PAGE_FILE = re.compile(r"^page_(\d+)\.[A-Za-z0-9]+$")
_page_locks = {}
_page_locks_guard = threading.Lock()


def _page_lock(drama_id: int) -> threading.Lock:
    with _page_locks_guard:
        return _page_locks.setdefault(int(drama_id), threading.Lock())


def _next_page_index(drama_id: int, pages_dir: str) -> int:
    """MAX(idx)+1 over every page row and every page_NNNN.* file already
    on disk (never the row count: a deleted page leaves a gap). Called
    under the per-drama page lock."""
    pages = db.list_pages(drama_id)
    idx = 0
    for p in pages:
        if isinstance(p.get("idx"), int):
            idx = max(idx, p["idx"] + 1)
    for name in os.listdir(pages_dir):
        m = _PAGE_FILE.match(name)
        if m:
            idx = max(idx, int(m.group(1)) + 1)
    return idx


def _claim_page_index(pages_dir: str, idx: int):
    """Claims page index `idx` whatever the image's extension (security
    review L-2): an exclusive `page_NNNN.claim` file, then no page_NNNN.*
    file may exist already (a page another writer finished). Returns the
    claim's path (the caller removes it once the file and row exist), or
    None when the index is taken."""
    claim = os.path.join(pages_dir, f"page_{idx:04d}.claim")
    try:
        os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return None
    prefix = f"page_{idx:04d}."
    if any(n.startswith(prefix) and n != os.path.basename(claim)
           for n in os.listdir(pages_dir)):
        os.remove(claim)
        return None
    return claim


def add_page_images(drama_id: int, images, ids_out: list | None = None, chapter: dict | None = None) -> int:
    """`images`: iterable of (bytes, ext). Returns how many pages were
    added (and appends each new page's id to `ids_out` when given). Same
    files and rows as Scanlate's own upload path. `chapter`
    (comic_chapters.chapter_ref) labels the new pages' chapter.

    Safe against a second writer (security review MED-2): a per-drama lock
    covers the index computation and the writes in this process, and each
    index is claimed across processes whatever the extension
    (_claim_page_index; another process may be writing page_0005.jpg while
    this one writes page_0005.png), moving to the next index if it is
    taken; the file itself is still created exclusively ("xb"), so an
    existing page is never overwritten and no index gets two rows."""
    pages_dir = os.path.join(db.drama_dir(drama_id), "pages")
    os.makedirs(pages_dir, exist_ok=True)
    added = 0
    written = []
    with _page_lock(drama_id):
        idx = _next_page_index(drama_id, pages_dir)
        for content, ext in images:
            content, ext = _as_stored_image(content, ext)
            idx = _write_next_page(drama_id, pages_dir, idx, content, ext, ids_out, written)
            idx += 1
            added += 1
    if chapter and written:
        try:
            comic_chapters.record_pages(drama_id, chapter, written)
        except OSError:
            # Unlabelled pages still read fine ("Chapter unknown"); losing
            # the chapter's pages to a full disk would be worse.
            _warn("Could not record a chapter's label")
    return added


def _as_stored_image(content: bytes, ext: str):
    """(content, ext) as stored: a format Scanlate does not read natively becomes PNG."""
    from PIL import Image
    ext = (ext or "").lower()
    if not ext.startswith("."):
        ext = "." + ext if ext else ".png"
    if ext not in _NATIVE_EXTS:
        with Image.open(io.BytesIO(content)) as im:
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "PNG")
            content, ext = buf.getvalue(), ".png"
    return content, ext


def _write_next_page(drama_id: int, pages_dir: str, idx: int, content: bytes, ext: str,
                     ids_out, written) -> int:
    """Writes the page at the first free index from `idx` on, adds its row,
    and returns the index used. The page is recorded in ids_out and written
    before the claim is released, so a failing release still leaves it where
    the caller's rollback can find it."""
    from PIL import Image
    while True:
        claim = _claim_page_index(pages_dir, idx)
        if claim is None:
            idx += 1
            continue
        try:
            fname = f"page_{idx:04d}{ext}"
            fpath = os.path.join(pages_dir, fname)
            try:
                out = open(fpath, "xb")
            except FileExistsError:  # a writer that doesn't claim (Scanlate upload)
                idx += 1
                continue
            try:
                with out:
                    out.write(content)
                with Image.open(fpath) as im:
                    w, h = im.size
                pid = db.create_page(drama_id, idx, f"pages/{fname}", w, h)
            except BaseException:
                os.remove(fpath)  # no page file without its row
                raise
            if ids_out is not None:
                ids_out.append(pid)
            written.append(f"pages/{fname}")
            return idx
        finally:
            os.remove(claim)


def _discard_pages(drama_id: int, page_ids):
    """Removes pages this import just added (rows, then files), so a
    chapter that could not be committed leaves nothing behind."""
    rows = [p for p in (db.get_page(pid, drama_id) for pid in page_ids) if p]
    with contextlib.closing(db.get_conn()) as conn:
        conn.executemany("DELETE FROM pages WHERE id = ? AND drama_id = ?",
                         [(p["id"], int(drama_id)) for p in rows])
        conn.commit()
    for p in rows:
        path = os.path.join(db.drama_dir(drama_id), p["filename"])
        if os.path.exists(path):
            os.remove(path)
    try:
        comic_chapters.forget_pages(drama_id, [p["filename"] for p in rows])
    except OSError:
        _warn("Could not drop a removed chapter's label")


_fsync = os.fsync   # module-level so a test can fail this call alone


def _as_written(text: str) -> bytes:
    """The bytes a text-mode write of `text` puts on disk."""
    return text.replace("\n", os.linesep).encode("utf-8")


# Earlier ways a chapter was saved, newest first, as chapter_body keywords: the same page
# captured or retried again must still match what is already in the file.
_SAVED_BEFORE = ({"keep_page_tail": True}, {"keep_edge_notices": True}, {"keep_repeated_heading": True})


def chapter_body(text: str, *, keep_repeated_heading: bool = False, keep_edge_notices: bool = False,
                 keep_page_tail: bool = False) -> str:
    """A fetched chapter's text as it is saved: through the same loader an
    uploaded .txt goes through, without the site's navigation and address lines
    and without a title printed twice in a row. The keep_ flags give the text as it
    was saved before each of those steps (_SAVED_BEFORE)."""
    from novel import novel_text
    loaded = novel_text.load_novel_text_for_context(text.encode("utf-8"), "imported.txt")
    loaded = novel_text.drop_site_chrome(loaded)
    if not (keep_edge_notices or keep_repeated_heading):
        # The tail goes first so a notice just above it is at the end of what is left.
        if not keep_page_tail:
            loaded = novel_text.drop_page_tail(loaded)
        loaded = novel_text.drop_edge_notices(loaded)
    return loaded if keep_repeated_heading else novel_text.drop_repeated_heading(loaded)


def _novel_block(text: str, heading: str, **saved_before) -> str:
    loaded = chapter_body(text, **saved_before)
    # Some sites repeat the chapter title as the first line of the page text; a second
    # copy would show as two headings and add characters the importer never counted.
    first = loaded.lstrip().split("\n", 1)[0]
    if not heading or " ".join(first.split()) == " ".join(heading.split()):
        return loaded
    return f"{heading}\n\n{loaded}"


def save_novel_text(drama_id: int, text: str, append: bool = False, heading: str = "",
                    url: str = "", source: str = "") -> str:
    """Writes fetched novel text into the drama's raw-novel file, through
    the same loader an uploaded .txt goes through. `url` is the page the
    text came from and `source` its site, kept in the chapter manifest.
    Returns the path."""
    loaded = _novel_block(text, heading)
    path = os.path.join(db.drama_dir(drama_id), RAW_NOVEL_FILENAME)
    mode = "a" if append and os.path.exists(path) else "w"
    offset = os.path.getsize(path) if mode == "a" else -1
    try:
        with open(path, mode, encoding="utf-8") as f:
            if mode == "a":
                f.write("\n\n")
            f.write(loaded)
    except OSError:
        _cut_back(path, offset)
        raise
    _note_block(drama_id, offset, loaded, heading, source, url)
    return path


def _cut_back(path: str, offset: int) -> None:
    """Takes out what a failed write left in the file from `offset` on
    (-1: there was no file), so a retry doesn't add the chapter twice."""
    if offset >= 0:
        os.truncate(path, offset)
    elif os.path.exists(path):
        os.remove(path)


def _block_already_saved(drama_id: int, heading: str, block: bytes) -> bool:
    """A manifest chapter with this title and byte length whose bytes hash
    the same. The manifest is only a hint (see chapter_manifest), so the
    bytes on disk are compared rather than its offsets trusted."""
    known = chapter_manifest.load(drama_id)
    if not known:
        return False
    title = (heading or "")[:chapter_manifest._MAX_TITLE]
    digest = hashlib.sha256(block).digest()
    try:
        with open(chapter_manifest.raw_path(drama_id), "rb") as f:
            for ch in known["chapters"]:
                if ch["unsplit"] or ch["title"] != title or ch["length"] != len(block):
                    continue
                f.seek(ch["start"])
                if hashlib.sha256(f.read(ch["length"])).digest() == digest:
                    return True
    except OSError:
        return False
    return False


def append_novel_chapter_once(drama_id: int, text: str, heading: str, url: str = "",
                              source: str = "") -> bool:
    """Appends `text` as a new chapter unless the same chapter is already
    in the file, so capturing one page twice adds nothing. Returns whether
    it appended. Under the drama's page lock, like a chapter import's own
    append, so the check and the write see the same file."""
    with _page_lock(drama_id):
        # The older forms too: a chapter saved before repeated titles or edge notices
        # were dropped must not be appended again when the same page is captured once more.
        if any(_block_already_saved(drama_id, heading, _as_written(_novel_block(text, heading, **old)))
               for old in ({}, *_SAVED_BEFORE)):
            return False
        save_novel_text(drama_id, text, append=True, heading=heading, url=url, source=source)
        from novel import novel_text
        folder = db.drama_dir(drama_id)
        try:
            novel_text.write_phone_added(folder, novel_text.read_phone_added(folder) + 1)
        except OSError:
            # Only a cap on the phone's later ask; the saved chapter must not be reported as failed.
            _warn("Could not update the count of chapters saved from the phone")
        return True


# ---------------------------------------------------------------------------
# Multi-chapter import job
# ---------------------------------------------------------------------------

IMPORT_JOB_PREFIX = "sourceimport_"


def import_job_id(drama_id: int) -> str:
    """One import job per drama, the same id the API's import routes use
    (background_jobs.DRAMA_JOB_PREFIXES has the prefix), so the
    chapter-check auto-import and the API never write one drama at once."""
    return f"{IMPORT_JOB_PREFIX}{int(drama_id)}"


# Fixed texts (no exception detail: it may hold a path or a URL).
_IN_FLIGHT_TEXT = ("Interrupted while saving this chapter; retry it, then check the novel "
                   "text if other chapters were imported since.")
_IN_FLIGHT_PAGES = ("Interrupted while saving this chapter; some of its pages may be in the "
                    "drama -- check the drama before retrying it.")
_NO_BOOKKEEPING = "Could not update the import records; nothing was saved for this chapter."
_NOT_RECORDED = "The chapter could not be recorded as imported; retry it."
_NOT_SAVED = "Could not save the chapter text; retry it."
_ROLLED_BACK = "Could not save this chapter's pages; none were kept. Retry it."
NOT_ATTEMPTED_TEXT = "Not attempted: the import stopped before this chapter."
NEEDS_AI_TEXT = ("The page loaded but this source's layout has changed. "
                 "Needs AI help: confirm.")


def _warn(message: str):
    import applog
    applog.get_logger().warning(message, exc_info=True)


def _mark_in_flight(source: str, ch, drama_id: int):
    """Written before any of a comic chapter's pages: pages a crash leaves
    behind can't be told apart, so the chapter is "partial" (shown, never
    retried automatically) until it is recorded or its pages are removed."""
    store.record_import_retry(
        source, ch.series_id, drama_id,
        [(ch.chapter_id, redact_secrets(ch.title or ""), "partial", _IN_FLIGHT_PAGES)])


def _mark_retryable(source: str, ch, drama_id: int, error: str):
    """Best effort: stores why a chapter failed, as retryable (a comic one
    only once its pages were removed; a text one keeps its text_offset).
    If this fails, the in-flight marker stays."""
    try:
        store.record_import_retry(
            source, ch.series_id, drama_id,
            [(ch.chapter_id, redact_secrets(ch.title or ""), "failed", error)])
    except Exception:
        _warn("Could not mark a chapter retryable")


def _clear_in_flight(source: str, ch, drama_id: int):
    """Best effort: import_retry_rows already hides a recorded chapter."""
    try:
        store.record_import_retry(source, ch.series_id, drama_id, [],
                                  done_ids=[ch.chapter_id])
    except Exception:
        _warn("Could not clear an import retry marker")


def _record_imported(source: str, ch, drama_id: int) -> bool:
    """False (logged) when the record could not be written; the caller
    must then not report the chapter as imported."""
    try:
        store.record_imported(source, ch.series_id, ch.chapter_id, drama_id)
        return True
    except Exception:
        _warn("Could not record an imported chapter")
        return False


def _note_block(drama_id: int, offset: int, loaded: str, title: str, source: str,
                url: str = "") -> None:
    """Records the block `_append_chapter_text` / `save_novel_text` put at
    `offset` (-1: it started the file) in the chapter manifest."""
    sep = len(_as_written("\n\n")) if offset >= 0 else 0
    body = len(_as_written(loaded))
    pre = max(offset, 0)
    chapter_manifest.record(drama_id, pre_size=pre, post_size=pre + sep + body,
                            content_start=pre + sep, content_length=body,
                            content_chars=chapter_manifest.chars_of(loaded),
                            title=title, source=source, url=url)


def _append_chapter_text(source: str, ch, drama_id: int, text: str) -> str:
    """Appends one chapter the way save_novel_text(append=True,
    heading=title) does, writing only the new block. The file's length
    before the append (-1: no file) goes into the chapter's retry marker
    first. A later attempt at a chapter with a marker looks at that offset:
    its whole block is not written again, a torn prefix of it (a crash
    mid-write) is cut off and written again. A chapter without a marker
    always appends, even when another chapter's identical text is there.
    Returns "" once the text is in the file, else the error to report
    (none of the chapter's text left in the file). Raises only if a failed
    write could not be cut off again, so nothing is appended after it."""
    loaded = _novel_block(text, ch.title)
    path = os.path.join(db.drama_dir(drama_id), RAW_NOVEL_FILENAME)
    key = (source, ch.series_id, drama_id, ch.chapter_id)

    def payload_of(offset, block):
        return (_as_written("\n\n") if offset >= 0 else b"") + _as_written(block)

    def payload(offset):
        return payload_of(offset, loaded)

    with _page_lock(drama_id):
        try:
            earlier = store.import_text_offset(*key)
        except Exception:
            _warn("Could not read a chapter's retry marker")
            return _NO_BOOKKEEPING
        try:
            size = os.path.getsize(path) if os.path.exists(path) else -1
            offset = size
            if earlier is not None and size >= max(earlier, 0):
                # An attempt that wrote its block before repeated titles or edge notices
                # were dropped left another form. Longest first: the new form can be a byte
                # prefix of an older one, and matching it would record a short length.
                forms = sorted(((block, payload(earlier) if block == loaded else payload_of(earlier, block))
                                for block in dict.fromkeys(
                                    [loaded, *(_novel_block(text, ch.title, **old) for old in _SAVED_BEFORE)])),
                               key=lambda form: len(form[1]), reverse=True)
                with open(path, "rb") as f:
                    f.seek(max(earlier, 0))
                    tail = f.read(len(forms[0][1]) + 1)
                gap = _as_written("\n\n")
                for block, want in forms:
                    # A shorter form only ends the block when the file stops there or the next
                    # chapter's separator follows; otherwise it is the start of a torn longer one.
                    rest = tail[len(want):]
                    if tail[:len(want)] == want and (gap.startswith(rest) or rest.startswith(gap)):
                        _note_block(drama_id, earlier, block, ch.title, source, ch.url)
                        return ""   # the interrupted attempt wrote all of it
                for _, want in forms:
                    if len(tail) < len(want) and want.startswith(tail):
                        os.truncate(path, max(earlier, 0))
                        offset = earlier
                        break
        except OSError:
            _warn("Could not check a chapter's text")
            return _NOT_SAVED
        if offset != earlier:
            try:
                store.mark_text_in_flight(*key, redact_secrets(ch.title or ""),
                                          _IN_FLIGHT_TEXT, offset)
            except Exception:
                _warn("Could not mark a chapter in flight")
                return _NO_BOOKKEEPING
        try:
            with open(path, "ab") as f:
                f.write(payload(offset))
                f.flush()
                _fsync(f.fileno())
        except OSError:
            _warn("Could not save a chapter's text")
            _cut_back(path, offset)
            return _NOT_SAVED
        _note_block(drama_id, offset, loaded, ch.title, source, ch.url)
    return ""


def append_recovered_chapter(source: str, ch, drama_id: int, text: str) -> str:
    """Writes a chapter the adapter could not read (text an AI-assisted
    extraction recovered, confirmed by the person) the way run_import_job
    writes one: appended, recorded as imported, then its retry marker
    cleared. Returns "" on success, else the error (the chapter is marked
    retryable)."""
    error = _append_chapter_text(source, ch, drama_id, text)
    if not error and not _record_imported(source, ch, drama_id):
        error = _NOT_RECORDED
    if error:
        _mark_retryable(source, ch, drama_id, error)
        return error
    _clear_in_flight(source, ch, drama_id)
    return ""


def run_import_job(job_id: str, source: str, chapters, drama_id: int, adapter=None,
                   skip_ids=None, on_layout_changed=None, series_url: str = "",
                   allow_browser: bool = False):
    """Job body for an import with no caller to report its outcomes, the chapter check's
    auto-import: what it didn't bring in goes to the retry list here (the check already
    knows those chapters, so nothing else would offer them again)."""
    chapters = [c if isinstance(c, ChapterInfo) else ChapterInfo(**c) for c in chapters]
    skip_ids = {str(i) for i in (skip_ids or ())}
    results: list = []
    try:
        outcome = import_chapters(
            job_id, source, chapters, drama_id, adapter=adapter, skip_ids=skip_ids,
            on_layout_changed=on_layout_changed, series_url=series_url,
            allow_browser=allow_browser, results=results)
    finally:
        _record_unfinished(source, drama_id, chapters, results, skip_ids)
    failed = [r for r in results if not r["ok"]]
    background_jobs.set_result(job_id, {
        **outcome, "partial": bool(failed) or len(results) < len(chapters),
        "errors": [f"{r['title']}: {r['error']}" for r in failed]})
    if outcome["cancelled"]:
        raise background_jobs.JobCancelled(job_id)


def _record_unfinished(source: str, drama_id: int, chapters, results, skip_ids):
    """Best effort. A chapter with no outcome keeps any marker the import already wrote for
    it: an interrupted one may be mid-write, and its marker says how to retry it."""
    rows = {str(r["chapter_id"]): r for r in results}
    try:
        if db.get_drama(drama_id) is None:
            return
        for ch in chapters:
            row = rows.get(str(ch.chapter_id))
            if row is None:
                if str(ch.chapter_id) in skip_ids or str(ch.chapter_id) in {
                        r["chapter_id"] for r in
                        store.import_retry_rows(source, ch.series_id, drama_id)}:
                    continue
                status, error = "not_attempted", NOT_ATTEMPTED_TEXT
            elif row["ok"] or row.get("needs_ai"):
                continue
            else:
                status, error = "failed", redact_secrets(row.get("error") or "")
            store.record_import_retry(
                source, ch.series_id, drama_id,
                [(ch.chapter_id, redact_secrets(ch.title or ""), status, error)],
                failures=site_failures([row] if row else []))
    except Exception:
        _warn("Could not record the chapters an import left out")


def site_failures(rows) -> dict:
    """{chapter_id: error kind} of the import outcomes where the site itself failed to give the chapter."""
    return {str(r["chapter_id"]): r["error_kind"] for r in rows if r.get("error_kind")}


def import_chapters(job_id: str, source: str, chapters, drama_id: int, adapter=None,
                    skip_ids=None, on_layout_changed=None, series_url: str = "",
                    allow_browser: bool = False, results=None) -> dict:
    """The import both jobs run. `results` collects outcomes a caller keeps if it raises.
    `chapters` are ChapterInfo (or their dicts) -- only the ones the person
    ticked. Stores and returns a result dict with per-chapter outcomes, the final Source Access stats, and a hand-off record if a
    verification page stopped it.

    `skip_ids`: chapter ids (matched by id, never by position) not to fetch
    -- e.g. already imported into this drama; each gets a
    {"skipped": True} outcome. Every chapter imported is recorded in
    store.imported_chapters.

    A text chapter whose page loaded but no longer matches the adapter
    (LAYOUT_CHANGED) is recorded as "needs_ai" and ends the run: the rest
    are not attempted. `on_layout_changed(ch, url, html)` is told the page
    the adapter read (both None when it is not known). This job never
    holds an engine.

    `series_url` is the series' page; it becomes the title's source link
    only while the title has none."""
    if db.get_drama(drama_id) is None:
        raise SourceError("The drama to import into no longer exists.")
    if series_url:
        from services import drama_service
        drama_service.set_source_url_once(drama_id, series_url)
    skip_ids = {str(i) for i in (skip_ids or ())}
    chapters = [c if isinstance(c, ChapterInfo) else ChapterInfo(**c) for c in chapters]
    total = len(chapters)
    cache = RawCache()
    state = {"chapter": 0, "page": 0, "pages": 0, "stats": {}}
    results = [] if results is None else results

    def publish(stats=None):
        if stats is not None:
            state["stats"] = stats
        s = state["stats"]
        where = f"Chapter {state['chapter']} / {total}"
        if state["pages"]:
            where += f" -- page {state['page']} / {state['pages']}"
        action = s.get("current_action", "")
        frac = ((state["chapter"] - 1) + (state["page"] / state["pages"] if state["pages"] else 0)) \
            / total if total and state["chapter"] else 0.0
        background_jobs.update_progress(job_id, max(0.0, min(frac, 0.999)),
                                        f"{where} -- {action}" if action else where)
        background_jobs.set_result(job_id, {"stats": dict(s), "partial": True,
                                            "chapters": results})

    if adapter is None:
        adapter = registry.get_adapter(
            source, cache=cache, status_cb=publish,
            cancel_check=lambda: background_jobs.is_cancel_requested(job_id))
        adapter.allow_browser = allow_browser
    else:
        adapter.client.cache = cache
        adapter.client.status_cb = publish
        adapter.client.cancel_check = lambda: background_jobs.is_cancel_requested(job_id)

    handoff = None
    cancelled = False
    try:
        for i, ch in enumerate(chapters, start=1):
            state.update(chapter=i, page=0, pages=0)
            publish(adapter.client.snapshot())
            if str(ch.chapter_id) in skip_ids:
                results.append(_chapter_result(ch, True, skipped=True))
                continue
            try:
                ladder.check_terms(source, adapter.capabilities())
                if adapter.supports("get_pages"):
                    stop = _import_page_chapter(adapter, source, ch, drama_id, state, publish,
                                                results)
                else:
                    stop = _import_text_chapter(adapter, source, ch, drama_id,
                                                on_layout_changed, results)
                if stop:
                    break
            except ChallengeDetected as e:
                handoff = {"url": e.url, "reason": e.reason.value, "chapter": ch.title,
                           "chapter_id": ch.chapter_id}
                results.append(_fetch_failed(adapter, ch, e, str(e)))
                break
            except TermsProhibited as e:
                results.append(_fetch_failed(adapter, ch, e, f"{e.reason.value}: {e}"))
                break
            except SourceError as e:
                results.append(_fetch_failed(adapter, ch, e, f"{e.reason.value}: {e}"))
    except Cancelled:
        cancelled = True
    finally:
        cache.release()
        try:
            cache.enforce_ceiling()
        except Exception:   # a cache trim must never lose the import's result
            import applog
            applog.get_logger().warning("Could not trim the source cache", exc_info=True)
        outcome = {"stats": adapter.client.snapshot(), "chapters": results, "handoff": handoff,
                   "cancelled": cancelled, "partial": False, "finished_at": time.time()}
        background_jobs.set_result(job_id, outcome)
    return outcome


def _chapter_result(ch, ok: bool, **extra) -> dict:
    return {"chapter_id": ch.chapter_id, "title": ch.title, "ok": ok, **extra}


def _fetch_failed(adapter, ch, exc, error: str) -> dict:
    # Optional: a passed-in adapter needn't subclass SourceAdapter.
    kind = health.error_kind(exc, getattr(adapter, "allow_browser", False))
    return _chapter_result(ch, False, error=error, error_kind=kind)


def _finish_chapter(source: str, ch, drama_id: int, recorded: bool, outcome: dict) -> dict:
    if not recorded:
        _mark_retryable(source, ch, drama_id, _NOT_RECORDED)
        return _chapter_result(ch, False, error=_NOT_RECORDED)
    _clear_in_flight(source, ch, drama_id)
    return _chapter_result(ch, True, **outcome)


def _import_page_chapter(adapter, source: str, ch, drama_id: int, state: dict, publish,
                         results: list) -> bool:
    """Downloads and adds one comic chapter's pages, appending its outcome
    to `results`. True when the run must stop."""
    from engine_backends.shared import redact_secrets
    with base.parse_errors_as_layout_change():
        pages = adapter.get_pages(ch)
    if not pages:
        raise SourceError("The site returned no pages for this chapter.",
                          FailureReason.LAYOUT_CHANGED)
    # Optional: a passed-in adapter needn't subclass SourceAdapter.
    report = getattr(adapter, "skipped_pages", None)
    skipped = [redact_secrets(r) for r in (report(ch) if report else ())]
    state["pages"] = len(pages)
    images = []
    held = 0
    for j, page in enumerate(pages, start=1):
        state["page"] = j
        publish(adapter.client.snapshot())
        image = adapter.download_page(page)
        held += len(image[0])
        if held > _MAX_CHAPTER_BYTES:
            raise SourceError("This chapter's pages add up to more than "
                              f"{_MAX_CHAPTER_BYTES // (1024 * 1024)} MB; nothing was saved for it.",
                              FailureReason.HTTP_ERROR)
        images.append(image)
    try:
        _mark_in_flight(source, ch, drama_id)
    except Exception:
        _warn("Could not mark a chapter in flight")
        results.append(_chapter_result(ch, False, error=_NO_BOOKKEEPING))
        return False
    page_ids = []
    try:
        outcome: dict = {"pages": add_page_images(
            drama_id, images, ids_out=page_ids,
            chapter=comic_chapters.chapter_ref(ch.chapter_id, ch.title, source, ch.url))}
        if skipped:
            outcome["skipped_pages"] = skipped
    except Exception:
        _warn("Could not add a chapter's pages")
        # If this raises, pages may remain: the chapter stays "partial".
        _discard_pages(drama_id, page_ids)
        _mark_retryable(source, ch, drama_id, _ROLLED_BACK)
        results.append(_chapter_result(ch, False, error=_ROLLED_BACK))
        return True
    except BaseException:
        try:
            _discard_pages(drama_id, page_ids)
        except Exception:
            _warn("Could not remove a failed chapter's pages")
        raise
    recorded = _record_imported(source, ch, drama_id)
    if not recorded:
        # Unrecorded pages would be imported again by a retry.
        _discard_pages(drama_id, page_ids)
    results.append(_finish_chapter(source, ch, drama_id, recorded, outcome))
    return False


def _import_text_chapter(adapter, source: str, ch, drama_id: int, on_layout_changed,
                         results: list) -> bool:
    """Fetches and appends one novel chapter's text, appending its outcome
    to `results`. True when the run must stop."""
    from engine_backends.shared import redact_secrets
    adapter.client.last_page = None
    try:
        with base.parse_errors_as_layout_change():
            text = adapter.get_chapter_text(ch)
    except SourceError as e:
        if e.reason != FailureReason.LAYOUT_CHANGED:
            raise
        try:
            store.record_import_retry(
                source, ch.series_id, drama_id,
                [(ch.chapter_id, redact_secrets(ch.title or ""), "needs_ai", NEEDS_AI_TEXT)])
        except Exception:
            _warn("Could not record a chapter that needs AI help")
        results.append(_chapter_result(ch, False, needs_ai=True, error=NEEDS_AI_TEXT))
        if on_layout_changed is not None:
            url, html = adapter.client.last_page or (None, None)
            on_layout_changed(ch, url, html)
        return True
    error = _append_chapter_text(source, ch, drama_id, text)
    if error:
        _mark_retryable(source, ch, drama_id, error)
        results.append(_chapter_result(ch, False, error=error))
        return False
    recorded = _record_imported(source, ch, drama_id)
    results.append(_finish_chapter(source, ch, drama_id, recorded, {"chars": len(text)}))
    return False


def start_import(source: str, series_id: str, chapters, drama_id: int, skip_ids=None,
                 series_url: str = "", allow_browser: bool = False) -> bool:
    """Claims `sourceimport_<drama_id>`. False, starting nothing, while any
    job for the drama runs here or (per job_records) in the other process.
    Chapters already imported into the drama are skipped unless `skip_ids`
    is given."""
    from services import drama_service
    chapters = list(chapters)
    if db.get_drama(drama_id) is None:
        return False
    if drama_service.job_running_for_drama(drama_id):
        return False
    if skip_ids is None:
        skip_ids = store.imported_chapter_ids(source, series_id, drama_id)
    job_id = import_job_id(drama_id)
    return job_launch.start_job(
        job_id, run_import_job, job_id, source, chapters, drama_id, skip_ids=skip_ids,
        series_url=series_url, allow_browser=allow_browser,
        description=f"Import {len(chapters)} chapter(s) from {source}", line_fields=())
