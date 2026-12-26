"""
services/scanlate_render_service.py -- Scanlate typeset rendering and bulk
export for the API.

- render_page: typesets one page from its regions IN THE DATABASE (never
  from a request body) with scanlate.process_page: regions with blank text
  are left as the original, SFX is skipped unless its include_sfx override
  is set, speech/thought text is fitted to the bubble shape. The output is
  `pages/typeset_id<page id>.png` (unique per page, replaced atomically)
  and recorded as the page's rendered_filename.
- start_render: a job (`scanlate_<drama_id>`, the drama's one Scanlate job)
  that re-renders one page or every page with regions.
- start_export: a job that writes a ZIP, PDF and/or CBZ (with ComicInfo.xml) of the
  chapter to artifact_service's `scanlate_zip` / `scanlate_pdf` / `scanlate_cbz` kinds (downloaded with
  GET /api/artifacts/dramas/{id}/{kind}). A page with regions but no typeset
  image, or one edited since it was typeset, is rendered first; a page with no
  regions goes in as its original.
  One page failing does not stop the rest; it is recorded in that page's
  run notes.

Files are only ever read from inside the drama folder (the comic viewer's
resolver: no `..`, no symlinks, png/jpg only, size-capped). No path reaches
a response, a note or a job message. No FastAPI import.
"""
import os
import threading
import zipfile

import background_jobs
from comic import comic_chapters
import db
import storage
from lib import cancellable_lock
from services import artifact_service, comic_view_service, settings_service
from services import scanlate_pages_service as pages_svc
from lib.errors import InvalidInputError, NotFoundError, RateLimitedError, UnsupportedOperationError

EXPORT_FORMATS = ("zip", "pdf", "cbz")
_KIND = {"zip": "scanlate_zip", "pdf": "scanlate_pdf", "cbz": "scanlate_cbz"}
# A preview runs in a request thread and holds a few hundred MB at the pixel cap, so a burst of them is
# answered 429 at once instead of queueing; no comic page or strip slice comes near the cap.
_PREVIEW_SLOTS = threading.BoundedSemaphore(2)
_PREVIEW_MAX_PIXELS = 40_000_000
_FILENAME = {"zip": "typeset_pages.zip", "pdf": "typeset_pages.pdf", "cbz": "typeset_pages.cbz"}


def original_path(drama_id: int, page: dict) -> str:
    found = comic_view_service.safe_file(drama_id, page.get("filename"))
    if found is None:
        raise NotFoundError("This page's image is missing.")
    return found[0]


def _pages_dir(drama_id: int) -> str:
    base = os.path.realpath(db.drama_dir(drama_id))
    path = os.path.join(base, "pages")
    os.makedirs(path, exist_ok=True)
    if os.path.islink(path) or os.path.realpath(path) != path:
        raise NotFoundError("This title's pages folder is not usable.")
    return path


def _custom_fonts(drama_id: int) -> dict:
    """The drama's own saved fonts (`fonts/<category>.ttf`)."""
    from scanlate import scanlate_fonts
    folder = os.path.join(db.drama_dir(drama_id), "fonts")
    return {cat: os.path.join(folder, f"{cat}.ttf") for cat in scanlate_fonts.FONT_CATEGORIES
            if os.path.isfile(os.path.join(folder, f"{cat}.ttf"))
            and not os.path.islink(os.path.join(folder, f"{cat}.ttf"))}


def render_page(drama_id: int, page_id: int, notes: list | None = None, cancel_check=None) -> dict:
    """Typesets one page now (call from a job). Returns {rendered, blank}:
    rendered False when the page has no region with text to place (nothing
    is written then); blank counts regions left as the original for having
    no translation. Warnings (blank regions, an inpaint fallback) are
    appended to `notes` as (level, message). `cancel_check` lets a cancel end the
    wait for the pipeline lock."""
    from scanlate import scanlate_render
    notes = notes if notes is not None else []
    page = pages_svc.require_page(drama_id, page_id)
    bubbles = db.load_bubbles(page_id)
    # Saved boxes keep no reading order; their place in the list is the number the page view draws on them,
    # so the render's notes name the same "Region N".
    for order, b in enumerate(bubbles):
        b["reading_order"] = order
    erase_marks = db.load_erase_marks(page)
    if not erase_marks and not has_something_to_place(bubbles):
        _drop_stale_typeset(drama_id, page)
        return {"rendered": False, "blank": 0}
    src = original_path(drama_id, page)
    name = f"typeset_id{page_id}.png"
    out = os.path.join(_pages_dir(drama_id), name)
    render_notes = []
    # A direct call outside a job has no cancel to honour, so the wait is unbounded as before.
    with cancellable_lock.hold(pages_svc.pipeline_lock(), cancel_check or (lambda: None)):
        _path, skipped_blank = scanlate_render.process_page(
            src, bubbles, out, notes=render_notes, gloss_art=bool(settings_service.get("scanlate_sfx_gloss")),
            erase_marks=erase_marks, **_lettering_options(drama_id))
    for n in render_notes:
        # Only an inpaint fallback needs saying what fell back; every other note is a complete sentence.
        notes.append((n[0], "Text cleanup fell back to OpenCV: " + n[-1] if len(n) > 2 and n[1] == "inpaint_fallback"
                      else n[-1]))
    if skipped_blank:
        notes.append(("warning", _blank_regions_note(skipped_blank, bubbles)))
    # The rev read before the regions: an edit saved while the page was drawn leaves it outdated.
    db.update_page(page_id, rendered_filename=f"pages/{name}", rendered_rev=int(page.get("rev") or 0))
    return {"rendered": True, "blank": len(skipped_blank)}


def _lettering_options(drama_id: int) -> dict:
    return {"custom_fonts": _custom_fonts(drama_id),
            "match_color": bool(settings_service.get("scanlate_match_text_color")),
            "rect_layout": bool(settings_service.get("scanlate_rect_layout"))}


def preview_layout(drama_id: int, page_id: int) -> dict:
    """Where typesetting would set each text box's lines, without erasing or saving anything. It answers in the
    request, so it does not wait for the pipeline lock a running job holds."""
    from scanlate import scanlate_render, scanlate_tuning
    from PIL import Image
    page = pages_svc.require_page(drama_id, page_id)
    src = original_path(drama_id, page)
    with Image.open(src) as opened:
        width, height = opened.size
    if width * height > _PREVIEW_MAX_PIXELS:
        raise UnsupportedOperationError("This page is too large to preview.")
    if not _PREVIEW_SLOTS.acquire(blocking=False):
        raise RateLimitedError("Other previews are being worked out. Try again in a moment.")
    try:
        found = scanlate_render.layout_preview(src, db.load_bubbles(page_id), erase_marks=db.load_erase_marks(page),
                                               **_lettering_options(drama_id))
    finally:
        _PREVIEW_SLOTS.release()
    for region in found["regions"]:
        region.setdefault("lines", [])      # a text of marks no font has is drawn as nothing
        region["tiny"] = region["size"] <= scanlate_tuning.TYPESET_MIN_READABLE_PX
    return {"page_id": page_id, **found}


def has_something_to_place(bubbles: list) -> bool:
    """Whether typesetting these regions draws anything: English to set, or
    a site stamp to paint out. render_page writes no image otherwise."""
    from scanlate import scanlate_watermark
    return bool(_placed_regions(bubbles)) or any(
        scanlate_watermark.is_site_mark_region(b) for b in bubbles)


def _placed_regions(bubbles: list) -> list:
    from scanlate import scanlate_regions
    from scanlate import scanlate_sfx
    return [b for b in bubbles if scanlate_sfx.is_glossed(b) or (
        not b.get("skip") and not scanlate_regions.region_excluded_from_auto(b)
        and (b.get("translated_text") or "").strip())]


def _pages_with_work(drama_id: int) -> set:
    """Pages a render has something to do on: those with text boxes or brushed strokes, and those
    still holding a typeset picture (a render drops it once its boxes are gone, B19)."""
    return ({b["page_id"] for b in db.list_bubbles_for_drama(drama_id)}
            | {p["id"] for p in db.list_pages(drama_id) if db.load_erase_marks(p) or p.get("rendered_filename")})


def _drop_stale_typeset(drama_id: int, page: dict):
    """Forgets a typeset image whose text is gone, so the viewer and export
    fall back to the original instead of showing deleted English."""
    if not page.get("rendered_filename"):
        return
    found = comic_view_service.safe_file(drama_id, page["rendered_filename"])
    if found:
        try:
            os.remove(found[0])
        except OSError:
            pass
    db.update_page(page["id"], rendered_filename=None)


def _blank_regions_note(skipped: list, bubbles: list) -> str:
    """Names the regions by the numbers the page view draws on its boxes (position in reading order, from 1)."""
    numbers = [i + 1 for i, b in enumerate(bubbles) if any(b is s for s in skipped)]
    if len(numbers) == 1:
        return f"Region {numbers[0]} had no translation and was left as the original."
    named = ", ".join(str(n) for n in numbers[:-1]) + f" and {numbers[-1]}"
    return f"Regions {named} had no translation and were left as the original."


def append_notes(page_id: int, notes: list):
    """Adds render notes to the page's stored run notes (kept, not replaced)."""
    if not notes:
        return
    page = db.get_page(page_id) or {}
    existing = [(n["level"], n["message"]) for n in pages_svc.parse_notes(page.get("run_notes"))]
    combined = []
    for n in existing + [(n[0], pages_svc.clean_note(n[-1])) for n in notes]:
        if n not in combined:                    # a re-render repeats its notes
            combined.append(n)
    db.update_page(page_id, run_notes=pages_svc.notes_to_json(
        combined[-pages_svc.MAX_NOTES:]))       # newest kept when over the cap


def check_cancel(jid: str):
    if background_jobs.is_cancel_requested(jid):
        raise background_jobs.JobCancelled(jid)


def _render_job(jid: str, drama_id: int, page_ids: list):
    done = failed = 0
    total = len(page_ids)
    for n, pid in enumerate(page_ids, start=1):
        check_cancel(jid)
        background_jobs.update_progress(jid, (n - 1) / total, f"Rendering page {n} of {total}")
        notes = []
        try:
            if render_page(drama_id, pid, notes, lambda: check_cancel(jid))["rendered"]:
                done += 1
            append_notes(pid, notes)
        except background_jobs.JobCancelled:
            raise                                # a cancel is not a page failure
        except (NotFoundError, InvalidInputError) as exc:
            failed += 1
            append_notes(pid, [("error", f"Render failed: {exc}")])
        except Exception as exc:
            failed += 1
            append_notes(pid, [("error", f"Render failed: {type(exc).__name__}: {exc}")])
    msg = f"Rendered {done} page(s)" + (f", {failed} failed (see page notes)" if failed else "")
    problems = {}
    if failed and not done:
        problems = {"failed_reason": "render_failed", "detail": msg + "."}
    elif failed:
        problems = {"errors": [msg + "."]}
    background_jobs.set_result(jid, {"kind": "render", "rendered": done, "failed": failed, **problems})
    background_jobs.update_progress(jid, 1.0, msg + ".")


def start_render(drama_id: int, page_id: int | None = None,
                 page_ids: list | None = None) -> dict:
    """Re-renders one page, the pages in `page_ids` (those with regions), or every page that
    has regions. 409 while the drama's Scanlate job or an import runs."""
    pages_svc.require_drama(drama_id)
    if page_id is not None and page_ids is not None:
        raise InvalidInputError("Give page_id or page_ids, not both.")
    if page_ids is not None:
        owned = {p["id"] for p in db.list_pages(drama_id)}
        if not page_ids or any(pid not in owned for pid in page_ids):
            raise InvalidInputError("Pick pages that belong to this title.")
        with_regions = _pages_with_work(drama_id)
        ids = [p["id"] for p in db.list_pages(drama_id)
               if p["id"] in set(page_ids) and p["id"] in with_regions]
        if not ids:
            raise UnsupportedOperationError("None of those pages has text regions yet. "
                                            "Translate first.")
    elif page_id is not None:
        pages_svc.require_page(drama_id, page_id)
        ids = [page_id]
    else:
        with_regions = _pages_with_work(drama_id)
        ids = [p["id"] for p in db.list_pages(drama_id) if p["id"] in with_regions]
        if not ids:
            raise UnsupportedOperationError("No page has text regions yet. Translate first.")
    return pages_svc.start_drama_job(drama_id, _render_job, pages_svc.job_id(drama_id),
                                     drama_id, ids, description=f"Scanlate render (title {drama_id})")


# --- S8: export -------------------------------------------------------------

MAX_PDF_EXPORT_PAGES = 200      # PIL builds a PDF with every page in memory
_PDF_TOO_MANY = (f"A PDF export holds every page in memory, so it is limited to "
                 f"{MAX_PDF_EXPORT_PAGES} pages. Export a ZIP instead.")


def _rendered_path(drama_id: int, page: dict):
    found = comic_view_service.safe_file(drama_id, page.get("rendered_filename"))
    return found[0] if found else None


def _tmp_beside(dest: str) -> str:
    """A partial file in the library temp folder, so an unfinished export
    can never be served as the artifact and a crash's leftover is swept."""
    return storage.new_partial_file("export")


def _write_zip(dest: str, files: list):
    tmp = _tmp_beside(dest)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
            for ordinal, path in files:
                zf.write(path, f"page_{ordinal:04d}{os.path.splitext(path)[1].lower()}")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _comic_series_and_title(drama_id: int):
    drama = db.get_drama(drama_id) or {}
    title = (drama.get("title_en") or drama.get("title_zh") or "").strip()
    series = next((s["name"] for s in db.list_series() if s["id"] == drama.get("series_id")), "")
    number = drama.get("episode_number")
    return (series or title), title, number if isinstance(number, int) else None, drama


def _write_cbz(dest: str, files: list, drama_id: int, typeset: bool):
    # Readers sort members by name, so the zero-padded names keep page order.
    from services import sources_save_service
    series, title, number, drama = _comic_series_and_title(drama_id)
    language = "en" if typeset else (drama.get("source_language") or "")
    tmp = _tmp_beside(dest)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
            for ordinal, path in files:
                zf.write(path, f"{ordinal:04d}{os.path.splitext(path)[1].lower()}")
            zf.writestr("ComicInfo.xml",
                        sources_save_service.comic_info(series, title, number, language),
                        compress_type=zipfile.ZIP_DEFLATED)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _write_pdf(dest: str, files: list):
    if len(files) > MAX_PDF_EXPORT_PAGES:
        raise InvalidInputError(_PDF_TOO_MANY)
    from PIL import Image
    tmp = _tmp_beside(dest)
    images = []
    try:
        for _ordinal, path in files:
            im = Image.open(path)
            images.append(im if im.mode in ("RGB", "L") else im.convert("RGB"))
        images[0].save(tmp, "PDF", save_all=True, append_images=images[1:])
        os.replace(tmp, dest)
    finally:
        for im in images:
            im.close()
        if os.path.exists(tmp):
            os.remove(tmp)


def _typeset_for_export(drama_id: int, page: dict, cancel_check) -> tuple:
    """(typeset picture, the rev of the page it shows), drawn again when the page was edited since. The
    picture is None when nothing is typeset on the page. A page that can't be drawn goes in as its picture
    from before the edit, with None for the rev, because a missing page is worse; with no such picture the
    error is raised."""
    rev = int(page.get("rev") or 0)
    last = _rendered_path(drama_id, page)
    if last and page["rendered_rev"] == rev:
        return last, rev
    if not (db.load_bubbles(page["id"]) or db.load_erase_marks(page)):
        return None, rev
    notes = []
    try:
        drawn = render_page(drama_id, page["id"], notes, cancel_check)["rendered"]
    except background_jobs.JobCancelled:
        raise                                    # a cancel is not a failed drawing
    except Exception as exc:
        if last is None:
            raise
        append_notes(page["id"], [("warning", "Export used an older picture of this page, because typesetting it "
                                              f"again failed: {type(exc).__name__}: {exc}")])
        return last, None
    append_notes(page["id"], notes)
    if not drawn:
        return None, rev
    page = pages_svc.require_page(drama_id, page["id"])
    return _rendered_path(drama_id, page), page["rendered_rev"]


def _export_job(jid: str, drama_id: int, formats: list, typeset: bool = True):
    pages = db.list_pages(drama_id)
    hidden = set(comic_chapters.load(drama_id)["hidden"])
    pages = [p for p in pages if p["filename"] not in hidden]
    if not pages:
        raise RuntimeError("No page could be exported: they are all hidden.")
    files, originals, failed = [], 0, []
    shown: dict = {}            # page id -> the rev its picture in the export shows
    total = len(pages)
    for n, page in enumerate(pages, start=1):
        check_cancel(jid)
        background_jobs.update_progress(jid, 0.8 * (n - 1) / total,
                                        f"Preparing page {n} of {total}")
        try:
            # Read again: an edit may have been saved while the pages before this one were drawn.
            page = pages_svc.require_page(drama_id, page["id"])
            path = None
            if typeset:
                path, shown[page["id"]] = _typeset_for_export(drama_id, page, lambda: check_cancel(jid))
            if path is None:
                path = original_path(drama_id, page)
                originals += 1
            files.append((n, path))
        except background_jobs.JobCancelled:
            raise                                # a cancel is not a skipped page
        except Exception as exc:
            failed.append(page["id"])
            append_notes(page["id"], [("error", f"Export skipped this page: "
                                                 f"{type(exc).__name__}: {exc}")])
    if not files:
        raise RuntimeError("No page could be exported.")
    for fmt in formats:
        check_cancel(jid)
        background_jobs.update_progress(jid, 0.9, f"Writing the {fmt.upper()}")
        dest = artifact_service.output_path(drama_id, _KIND[fmt], _FILENAME[fmt])
        if fmt == "cbz":
            _write_cbz(dest, files, drama_id, typeset)
        else:
            (_write_zip if fmt == "zip" else _write_pdf)(dest, files)
        artifact_service.set_download_language(drama_id, _KIND[fmt], _FILENAME[fmt],
                                              "translated en" if typeset else "original")
    msg = f"Exported {len(files)} page(s)"
    if not typeset:
        msg += " as the original images"
    elif originals:
        msg += f" ({originals} page(s) have no translated text and are the original)"
    outdated = sum(rev is None for rev in shown.values())
    if outdated:
        msg += f"; {outdated} page(s) could not be typeset again and may show older text (see page notes)"
    edited = sum(int(p.get("rev") or 0) != shown[p["id"]] for p in db.list_pages(drama_id)
                 if shown.get(p["id"]) is not None)
    if edited:
        msg += f"; {edited} page(s) were edited meanwhile and show the text from before: export again to include it"
    if failed:
        msg += f"; {len(failed)} failed (see page notes)"
        background_jobs.set_result(jid, pages_svc.left_out_fields(drama_id, failed))
    background_jobs.update_progress(jid, 1.0, msg + ".")


def start_export(drama_id: int, formats=EXPORT_FORMATS, typeset: bool = True) -> dict:
    """Bulk export job. formats: any of "zip", "pdf", "cbz" (zip and pdf by default).
    typeset=False exports the original page images instead of the translated ones."""
    pages_svc.require_drama(drama_id)
    formats = list(dict.fromkeys(formats or ()))
    if not formats or any(f not in EXPORT_FORMATS for f in formats):
        raise InvalidInputError("formats must be 'zip', 'pdf' and/or 'cbz'.")
    page_count = len(db.list_pages(drama_id))
    if not page_count:
        raise UnsupportedOperationError("This title has no pages to export.")
    if "pdf" in formats and page_count > MAX_PDF_EXPORT_PAGES:
        raise InvalidInputError(_PDF_TOO_MANY)
    return pages_svc.start_drama_job(drama_id, _export_job, pages_svc.job_id(drama_id),
                                     drama_id, formats, typeset,
                                     description=f"Scanlate export (title {drama_id})")
