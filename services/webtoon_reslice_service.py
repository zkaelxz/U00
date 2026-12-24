"""Re-cuts the stored pages of a title that a site sliced through a balloon, joining them and cutting again only in gutters."""
import contextlib
import io
import json
import os
import time

from comic import comic_chapters
import db
from services import comic_view_service, ownership_service, quick_read_stitch
from services import disk_usage_hold as hold
from services import disk_usage_service as disk_usage
from services import disk_usage_trash_store as trash
from services import scanlate_pages_service as pages_svc
from lib.errors import ConflictError, InvalidInputError

# A row is a gutter when it is nearly one flat grey; the strip slicer uses the same test.
GUTTER_ROW_STD = 6
CALM_ROW_STD = 20
# A vertical step this big between the rows either side of a row is an edge running along it.
ALONG_EDGE_STEP = 40
TARGET_PAGE_HEIGHT = 1600
SPECK_DEVIATION = quick_read_stitch.SEAM_SPECK_DEVIATION


def _read(drama_id: int, page: dict):
    found = comic_view_service.safe_file(drama_id, page.get("filename"))
    if found is None:
        return None
    try:
        with open(found[0], "rb") as handle:
            return handle.read()
    except OSError:
        return None


def _row_stats(content: bytes):
    """(empty, ink, calm) per row: empty when nearly one flat grey, ink the share of pixels off the row's grey plus the share on an edge running along it, calm when only loosely flat."""
    import numpy as np
    from PIL import Image
    with Image.open(io.BytesIO(content)) as image:
        gray = np.asarray(image.convert("L"), dtype=np.float32)
    off = np.abs(gray - np.median(gray, axis=1, keepdims=True)) > SPECK_DEVIATION
    spread = gray.std(axis=1)
    # A forced cut that runs along a balloon's arc or a panel line shows as a seam, so such rows cost as much as ink.
    along = np.zeros(len(gray), dtype=np.float32)
    if len(gray) > 2:
        along[1:-1] = (np.abs(gray[2:] - gray[:-2]) > ALONG_EDGE_STEP).mean(axis=1)
    return spread < GUTTER_ROW_STD, off.mean(axis=1) + along, spread < CALM_ROW_STD


def _joined_runs(drama_id: int, pages: list, skipped: set) -> list:
    """Runs of two or more neighbouring pages where the drawing carries on across every seam (the
    test Quick read uses). A page between two real pages, a clean cut, a hidden page or a cover
    ends a run, so nothing but a mid-drawing cut is touched."""
    runs, run, previous = [], [], None
    for page in pages:
        content = None if page["filename"] in skipped else _read(drama_id, page)
        if content is not None and previous is not None and (
                quick_read_stitch.drawing_runs_on(previous, content) or quick_read_stitch.dark_seam_runs_on(previous, content)):
            run.append(page)
        else:
            if len(run) > 1:
                runs.append(run)
            run = [page] if content is not None else []
        previous = content
    if len(run) > 1:
        runs.append(run)
    return runs


def _plan_run(drama_id: int, run: list):
    """The pieces the run is cut into, or None when they are the pages it already is."""
    from scanlate import scanlate_panels
    import numpy as np
    empty, ink, calm = [], [], []
    for page in run:
        content = _read(drama_id, page)
        if content is None:
            return None
        rows_empty, rows_ink, rows_calm = _row_stats(content)
        empty.append(rows_empty)
        ink.append(rows_ink)
        calm.append(rows_calm)
    heights = [len(rows) for rows in empty]
    cuts, forced = scanlate_panels.gutter_cuts(
        np.concatenate(empty), TARGET_PAGE_HEIGHT, ink=np.concatenate(ink), calm=np.concatenate(calm),
        avoid=_known_regions(run, heights))
    edges, total = [], 0
    for height in heights:
        total += height
        edges.append(total)
    if [end for _start, end in cuts] == edges:
        return None
    kept, trimmed = _carry_regions([db.load_bubbles(page["id"]) for page in run], heights, cuts)
    return {"cuts": cuts, "forced": forced, "heights": heights, "kept": sum(len(piece) for piece in kept),
            "trimmed": trimmed}


def _known_regions(run: list, heights: list):
    """A bool per row of the joined run: covered by a region already read on the old pages. A region
    the old seam split is two pieces touching it, so the pieces are joined into one span: a forced
    cut then keeps off the whole balloon, not just each half."""
    import numpy as np
    total = sum(heights)
    mask = np.zeros(total, dtype=bool)
    top, spans = 0, []
    for page, height in zip(run, heights):
        # Skipped regions count too: a skipped sign box or foreign-script line is still lettering a cut must not slice.
        for region in db.load_bubbles(page["id"]):
            first, last = top + region["y"], top + region["y"] + region["h"]
            spans.append((first, last, region["x"], region["x"] + region["w"], top, top + height))
            mask[max(first, 0):min(last, total)] = True
        top += height
    for first, last, left, right, _page_top, page_bottom in spans:
        if last < page_bottom - 3:
            continue
        for first2, last2, left2, right2, page_top2, _bottom2 in spans:
            if page_top2 == page_bottom and first2 <= page_bottom + 3 and left < right2 and left2 < right:
                mask[max(first, 0):min(last2, total)] = True
    return mask


def _carry_regions(regions: list, heights: list, cuts: list):
    """([regions for each piece], count trimmed) of `regions`, a list for each old page: every region
    moves to the new page's own coordinates. One a cut runs through goes, trimmed, to the page that holds
    most of it: a page with text is not read again, so a region left out would be text lost."""
    pieces, trimmed, top = [[] for _ in cuts], 0, 0
    for page_regions, height in zip(regions, heights):
        for region in page_regions:
            first, last = top + region["y"], top + region["y"] + region["h"]
            held = [min(last, end) - max(first, start) for start, end in cuts]
            home = held.index(max(held))
            start, end = cuts[home]
            y = max(first, start)
            trimmed += first < start or last > end
            pieces[home].append({**region, "y": y - start, "h": max(1, min(last, end) - y)})
        top += height
    return pieces, trimmed


def _carry_strokes(strokes: list, heights: list, cuts: list) -> list:
    """[Remove brush strokes for each piece] of `strokes`, a list for each old page, in the new page's own
    coordinates. A stroke goes whole to every page its brush reaches, since the part off the page paints
    nothing: split at the cut, a wide one would leave uncovered what it covered on the other side."""
    pieces: list = [[] for _ in cuts]
    top = 0
    for page_strokes, height in zip(strokes, heights):
        for stroke in page_strokes:
            rows = [top + y for _x, y in stroke["p"]]
            for piece, (start, end) in zip(pieces, cuts):
                if min(rows) - stroke["r"] < end and max(rows) + stroke["r"] >= start:
                    piece.append({**stroke, "p": [[x, top + y - start] for x, y in stroke["p"]]})
        top += height
    return pieces


def _plan(drama_id: int, chapter_id) -> list:
    pages = db.list_pages(drama_id)
    manifest = comic_chapters.load(drama_id)
    groups = comic_chapters.group_pages(pages, manifest)
    if chapter_id is not None and not any(g["id"] == chapter_id for g in groups):
        raise InvalidInputError("No such chapter in this title.")
    by_name = {p["filename"]: p for p in pages}
    skipped = set(manifest["hidden"]) | set(manifest["covers"])
    plan = []
    for group in groups:
        if chapter_id is not None and group["id"] != chapter_id:
            continue
        for run in _joined_runs(drama_id, [by_name[n] for n in group["filenames"]], skipped):
            cut = _plan_run(drama_id, run)
            if cut is not None:
                plan.append({"pages": run, **cut})
    return plan


def _piece(drama_id: int, run: list, heights: list, start: int, end: int) -> bytes:
    from PIL import Image
    width = run[0]["width"]
    canvas = Image.new("RGB", (width, end - start), (255, 255, 255))
    top = 0
    for page, height in zip(run, heights):
        lo, hi = max(start, top), min(end, top + height)
        if lo < hi:
            content = _read(drama_id, page)
            if content is None:
                raise InvalidInputError("A page picture went missing while re-cutting.")
            with Image.open(io.BytesIO(content)) as image:
                rgba = image.convert("RGBA").crop((0, lo - top, image.size[0], hi - top))
            canvas.paste(rgba, (0, lo - start), rgba)
        top += height
    out = io.BytesIO()
    canvas.save(out, "PNG")
    return out.getvalue()


def _summary(plan: list) -> dict:
    return {"runs": len(plan),
            "pages_before": sum(len(i["pages"]) for i in plan),
            "pages_after": sum(len(i["cuts"]) for i in plan),
            "pages_with_text": sum(1 for item in plan for p in item["pages"] if db.load_bubbles(p["id"])),
            "regions_kept": sum(i["kept"] for i in plan),
            "regions_trimmed": sum(i["trimmed"] for i in plan),
            "forced_cuts": sum(i["forced"] for i in plan)}


def reslice(drama_id: int, chapter_id=None, confirm: bool = False) -> dict:
    """Without `confirm`, what a re-cut would change (nothing is written). With it, joins each run
    of pages whose seams cut through one drawing and cuts it again in gutters; the new pages take the
    old ones' place, chapter, regions and brushed strokes, and the old pictures go to the Trash."""
    from sources import pipeline
    ownership_service.require_drama(drama_id)
    with pages_svc.upload_claim(drama_id, replacing=confirm):
        plan = _plan(drama_id, chapter_id)
        summary = _summary(plan)
        if not confirm or not plan:
            return {**summary, "applied": False}
        before = [p["id"] for p in db.list_pages(drama_id)]
        try:
            for item in reversed(plan):
                _swap(drama_id, item)
        finally:
            # A run that fails stops the re-cut, and the runs already swapped stay swapped. Their pages
            # are saved by now, so a step that fails here must not make the answer "try again".
            done = [item for item in plan if "new_ids" in item]
            if done:
                try:
                    _keep_reading_place(drama_id, before, done)
                except Exception:
                    pipeline._warn("Could not move the reading place after a re-cut")
                _trash_scans(drama_id, [name for item in done for name in item["scans"]])
    return {**summary, "applied": True}


def _keep_reading_place(drama_id: int, before: list, plan: list) -> None:
    """Resume pages are ordinals, so a re-cut moves them: a page that was replaced maps to the same
    share of the way through the pages that replaced it."""
    after = [p["id"] for p in db.list_pages(drama_id)]
    ordinal = {pid: n for n, pid in enumerate(after, start=1)}
    replaced = {}
    for item in plan:
        old, new = [p["id"] for p in item["pages"]], item["new_ids"]
        for offset, pid in enumerate(old):
            replaced[pid] = ordinal[new[min(len(new) - 1, offset * len(new) // len(old))]]

    def new_page(old_ordinal: int):
        if not 1 <= old_ordinal <= len(before):
            return min(max(old_ordinal, 1), len(after)), len(after)
        pid = before[old_ordinal - 1]
        return replaced.get(pid) or ordinal.get(pid, 1), len(after)
    db.remap_last_pages(drama_id, new_page)


def _swap(drama_id: int, item: dict) -> None:
    """Puts the run's new pages in its place, as item["new_ids"]; item["scans"] is the old pictures
    nothing shows any more."""
    from sources import pipeline
    run, heights = item["pages"], item["heights"]
    new_ids: list = []
    try:
        pipeline.add_page_images(
            drama_id,
            ((_piece(drama_id, run, heights, start, end), ".png") for start, end in item["cuts"]),
            ids_out=new_ids)
        _commit_swap(drama_id, item, new_ids)
    except BaseException:
        pipeline._discard_pages(drama_id, new_ids)
        raise
    item["new_ids"], item["scans"] = new_ids, []
    fresh = [p["filename"] for p in (db.get_page(pid, drama_id) for pid in new_ids) if p]
    scans = [p["filename"] for p in run]
    # The old rendered pictures belong to the old cuts and are unreachable once the rows go.
    rendered = [p["rendered_filename"] for p in run if p.get("rendered_filename")]
    try:
        comic_chapters.replace_pages(drama_id, scans + rendered, fresh)
    except Exception:
        # The old pictures stay on disk: without them the new pages would have no chapter and
        # nothing to say where they came from.
        pipeline._warn("Could not move a re-cut chapter's label")
        return
    item["scans"] = scans
    originals = {p["filename"] for p in db.list_pages(drama_id)}.union(scans)
    for name in rendered:
        # The name can come from an imported library, so it is checked before anything is deleted by it.
        found = comic_view_service.safe_file(drama_id, name)
        if found and name not in originals:
            with contextlib.suppress(OSError):
                os.remove(found[0])


def _trash_scans(drama_id: int, names: list) -> None:
    """Moves the pictures the new pages were cut from to the Trash as one folder, in reading order: they
    are the only copy of the pages as downloaded. When the Trash can't take it (another job is running,
    say), the folder stays with the title, where Disk usage lists it."""
    if not names:
        return
    from sources import pipeline
    title_dir = os.path.abspath(db.drama_dir(drama_id))
    folder = os.path.join(title_dir, time.strftime("pages_before_recut_%Y%m%d-%H%M%S"))
    try:
        os.mkdir(folder)
        for n, name in enumerate(names, start=1):
            found = comic_view_service.safe_file(drama_id, name)
            if found is None:
                continue
            # Windows refuses to move a picture someone has open: it stays where it is, unused.
            with contextlib.suppress(OSError):
                os.rename(found[0], os.path.join(folder, f"{n:04d}{os.path.splitext(name)[1]}"))
        with hold._changing("Comic re-cut"):
            data_dir = os.path.dirname(os.path.abspath(db.LIBRARY_DIR))
            parts, real, described = disk_usage._inspect_for_change(os.path.relpath(folder, data_dir), "moving it")
            trash._move_to_trash(parts, real, described)
    except Exception:
        pipeline._warn("The pictures from before a re-cut stay in the title's folder")


def _commit_swap(drama_id: int, item: dict, new_ids: list) -> None:
    """One transaction: the new pages take the old run's place in reading order (the pages after
    move down to make room), the regions and brushed strokes move onto them and the old rows go. Both are
    read here and not with the plan, so one saved while the pictures were being cut moves as it is now."""
    old_ids = [p["id"] for p in item["pages"]]
    conn = db.get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        marks = ",".join("?" * len(old_ids))
        first, last, still_here = conn.execute(
            f"SELECT MIN(idx), MAX(idx), COUNT(*) FROM pages WHERE drama_id = ? AND id IN ({marks})",
            [drama_id, *old_ids]).fetchone()
        if still_here != len(old_ids):
            raise ConflictError("These pages were moved while they were being re-cut. Check the chapter again.")
        shift = max(0, len(new_ids) - (last - first + 1))
        if shift:
            exclude = ",".join("?" * len(new_ids))
            conn.execute(
                f"UPDATE pages SET idx = idx + ? WHERE drama_id = ? AND idx > ? AND id NOT IN ({exclude})",
                [shift, drama_id, last, *new_ids])
        for offset, pid in enumerate(new_ids):
            conn.execute("UPDATE pages SET idx = ? WHERE id = ?", (first + offset, pid))
        regions = [[dict(row) for row in conn.execute(
            "SELECT id, y, h FROM bubbles WHERE page_id = ? ORDER BY idx", (pid,))] for pid in old_ids]
        kept, _trimmed = _carry_regions(regions, item["heights"], item["cuts"])
        for pid, page_regions in zip(new_ids, kept):
            # Panels are numbered within a page, so the old page's number means nothing on the new one.
            conn.executemany(
                "UPDATE bubbles SET page_id = ?, idx = ?, y = ?, h = ?, panel_id = NULL WHERE id = ?",
                [(pid, n, r["y"], r["h"], r["id"]) for n, r in enumerate(page_regions)])
        strokes = [db.load_erase_marks(dict(conn.execute(
            "SELECT erase_marks FROM pages WHERE id = ?", (pid,)).fetchone())) for pid in old_ids]
        for pid, page_strokes in zip(new_ids, _carry_strokes(strokes, item["heights"], item["cuts"])):
            if page_strokes:
                conn.execute("UPDATE pages SET erase_marks = ? WHERE id = ?",
                             (json.dumps(page_strokes, separators=(",", ":")), pid))
        conn.execute(f"DELETE FROM pages WHERE drama_id = ? AND id IN ({marks})", [drama_id, *old_ids])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
