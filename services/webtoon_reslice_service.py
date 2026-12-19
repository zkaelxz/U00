"""Re-cuts the stored pages of a title that a site sliced through a balloon, joining them and cutting again only in gutters."""
import contextlib
import io
import os

import comic_chapters
import db
from services import comic_view_service, ownership_service, quick_read_stitch
from services import scanlate_pages_service as pages_svc
from lib.errors import InvalidInputError

# A row is a gutter when it is nearly one flat grey; the strip slicer uses the same test.
GUTTER_ROW_STD = 6
CALM_ROW_STD = 20
# A vertical step this big between the rows either side of a row is an edge running along it.
ALONG_EDGE_STEP = 40
TARGET_PAGE_HEIGHT = 1600
# Two pages that meet in the same dark flat colour with drawing (a caption's glow on black, at the
# very edge or a few rows in) this close on both sides are one picture: the edge test calls a plain or
# glowing black seam a clean cut, but a cut between a caption's lines is not.
DARK_SEAM_MAX_GREY = 80
DARK_SEAM_DRAWING_WITHIN_PX = 80
SPECK_DEVIATION = 12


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


def _dark_seam_runs_on(upper: bytes, lower: bytes) -> bool:
    """Whether two pages meet in the same dark flat colour with drawing close on both sides."""
    import numpy as np
    from PIL import Image

    def band(content, top):
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            box = (0, 0, width, min(DARK_SEAM_DRAWING_WITHIN_PX, height)) if top else (
                0, max(0, height - DARK_SEAM_DRAWING_WITHIN_PX), width, height)
            return np.asarray(image.crop(box).convert("L"), dtype=np.int16)
    above, below = band(upper, False), band(lower, True)
    if abs(above.shape[1] - below.shape[1]) > quick_read_stitch.PAGE_PAIR_WIDTH_TOLERANCE:
        return False

    def specks(rows):
        return (np.abs(rows - np.median(rows, axis=1, keepdims=True)) > SPECK_DEVIATION).sum(axis=1)
    edge_up, edge_down = above[-1], below[0]
    grey_up, grey_down = float(np.median(edge_up)), float(np.median(edge_down))
    return bool(
        max(grey_up, grey_down) < DARK_SEAM_MAX_GREY
        and abs(grey_up - grey_down) <= SPECK_DEVIATION
        and (specks(above) > quick_read_stitch.QUIET_EDGE_SPECK_PX).any()
        and (specks(below) > quick_read_stitch.QUIET_EDGE_SPECK_PX).any())


def _joined_runs(drama_id: int, pages: list, skipped: set) -> list:
    """Runs of two or more neighbouring pages where the drawing carries on across every seam (the
    test Quick read uses). A page between two real pages, a clean cut, a hidden page or a cover
    ends a run, so nothing but a mid-drawing cut is touched."""
    runs, run, previous = [], [], None
    for page in pages:
        content = None if page["filename"] in skipped else _read(drama_id, page)
        if content is not None and previous is not None and (
                quick_read_stitch.drawing_runs_on(previous, content) or _dark_seam_runs_on(previous, content)):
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
    """The pieces the run is cut into (and the regions each keeps), or None when they are the pages it already is."""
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
    kept, lost = _carry_regions(run, heights, cuts)
    return {"cuts": cuts, "forced": forced, "heights": heights, "kept": kept, "lost": lost}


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


def _carry_regions(run: list, heights: list, cuts: list):
    """([regions for each piece], count lost): a region lying wholly inside one new page keeps its
    text and settings, moved to the page's own coordinates; one a cut runs through was a fragment
    of a split balloon and is read again from the joined picture."""
    pieces, lost, top = [[] for _ in cuts], 0, 0
    for page, height in zip(run, heights):
        for region in db.load_bubbles(page["id"]):
            first, last = top + region["y"], top + region["y"] + region["h"]
            home = next((n for n, (start, end) in enumerate(cuts) if start <= first and last <= end), None)
            if home is None:
                lost += 1
                continue
            carried = {k: v for k, v in region.items() if k not in ("id", "page_id", "idx", "panel_id")}
            carried["y"] = first - cuts[home][0]
            pieces[home].append(carried)
        top += height
    return pieces, lost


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
            "regions_kept": sum(len(r) for item in plan for r in item["kept"]),
            "regions_lost": sum(i["lost"] for i in plan),
            "forced_cuts": sum(i["forced"] for i in plan)}


def reslice(drama_id: int, chapter_id=None, confirm: bool = False) -> dict:
    """Without `confirm`, what a re-cut would change (nothing is written). With it, joins each run
    of pages whose seams cut through one drawing and cuts it again in gutters; the new pages take the
    old ones' place and chapter, with no translation yet."""
    ownership_service.require_drama(drama_id)
    with pages_svc.upload_claim(drama_id):
        plan = _plan(drama_id, chapter_id)
        summary = _summary(plan)
        if not confirm or not plan:
            return {**summary, "applied": False}
        before = [p["id"] for p in db.list_pages(drama_id)]
        for item in reversed(plan):
            item["new_ids"] = _swap(drama_id, item)
        _keep_reading_place(drama_id, before, plan)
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


def _swap(drama_id: int, item: dict) -> list:
    from sources import pipeline
    run, heights = item["pages"], item["heights"]
    new_ids: list = []
    try:
        pipeline.add_page_images(
            drama_id,
            ((_piece(drama_id, run, heights, start, end), ".png") for start, end in item["cuts"]),
            ids_out=new_ids)
        for pid, regions in zip(new_ids, item["kept"]):
            if regions:
                db.save_bubbles(pid, regions)
        _commit_swap(drama_id, [p["id"] for p in run], new_ids)
    except BaseException:
        pipeline._discard_pages(drama_id, new_ids)
        raise
    fresh = [p["filename"] for p in (db.get_page(pid, drama_id) for pid in new_ids) if p]
    # The old rendered pictures belong to the old cuts and are unreachable once the rows go.
    old_names = [n for p in run for n in (p["filename"], p.get("rendered_filename")) if n]
    try:
        comic_chapters.replace_pages(drama_id, old_names, fresh)
    except Exception:
        # The old pictures stay on disk: without them the new pages would have no chapter and
        # nothing to say where they came from.
        pipeline._warn("Could not move a re-cut chapter's label")
        return new_ids
    for name in old_names:
        with contextlib.suppress(OSError):
            os.remove(os.path.join(db.drama_dir(drama_id), name))
    return new_ids


def _commit_swap(drama_id: int, old_ids: list, new_ids: list) -> None:
    """One transaction: the new pages take the old run's place in reading order (the pages after
    move down to make room) and the old rows, with their regions, go."""
    conn = db.get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        marks = ",".join("?" * len(old_ids))
        first, last = conn.execute(
            f"SELECT MIN(idx), MAX(idx) FROM pages WHERE id IN ({marks})", old_ids).fetchone()
        shift = max(0, len(new_ids) - (last - first + 1))
        if shift:
            exclude = ",".join("?" * len(new_ids))
            conn.execute(
                f"UPDATE pages SET idx = idx + ? WHERE drama_id = ? AND idx > ? AND id NOT IN ({exclude})",
                [shift, drama_id, last, *new_ids])
        for offset, pid in enumerate(new_ids):
            conn.execute("UPDATE pages SET idx = ? WHERE id = ?", (first + offset, pid))
        conn.execute(f"DELETE FROM pages WHERE drama_id = ? AND id IN ({marks})", [drama_id, *old_ids])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
