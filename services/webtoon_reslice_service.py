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
TARGET_PAGE_HEIGHT = 1600


def _read(drama_id: int, page: dict):
    found = comic_view_service.safe_file(drama_id, page.get("filename"))
    if found is None:
        return None
    try:
        with open(found[0], "rb") as handle:
            return handle.read()
    except OSError:
        return None


def _gutter_rows(content: bytes):
    import numpy as np
    from PIL import Image
    with Image.open(io.BytesIO(content)) as image:
        gray = np.asarray(image.convert("L"), dtype=np.float32)
    return gray.std(axis=1) < GUTTER_ROW_STD


def _joined_runs(drama_id: int, pages: list, skipped: set) -> list:
    """Runs of two or more neighbouring pages where the drawing carries on across every seam (the
    test Quick read uses). A page between two real pages, a clean cut, a hidden page or a cover
    ends a run, so nothing but a mid-drawing cut is touched."""
    runs, run, previous = [], [], None
    for page in pages:
        content = None if page["filename"] in skipped else _read(drama_id, page)
        if content is not None and previous is not None and quick_read_stitch.drawing_runs_on(previous, content):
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
    """The (y_start, y_end) pieces the run is cut into, or None when they are the pages it already is."""
    from scanlate import scanlate_panels
    import numpy as np
    empty = []
    for page in run:
        content = _read(drama_id, page)
        if content is None:
            return None
        empty.append(_gutter_rows(content))
    heights = [len(rows) for rows in empty]
    cuts, forced = scanlate_panels.gutter_cuts(np.concatenate(empty), TARGET_PAGE_HEIGHT)
    edges, total = [], 0
    for height in heights:
        total += height
        edges.append(total)
    if [end for _start, end in cuts] == edges:
        return None
    return {"cuts": cuts, "forced": forced, "heights": heights}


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
    texted = sum(1 for item in plan for p in item["pages"] if db.load_bubbles(p["id"]))
    return {"runs": len(plan),
            "pages_before": sum(len(i["pages"]) for i in plan),
            "pages_after": sum(len(i["cuts"]) for i in plan),
            "pages_with_text": texted,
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
        _commit_swap(drama_id, [p["id"] for p in run], new_ids)
    except BaseException:
        pipeline._discard_pages(drama_id, new_ids)
        raise
    fresh = [p["filename"] for p in (db.get_page(pid, drama_id) for pid in new_ids) if p]
    old_names = [p["filename"] for p in run]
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
