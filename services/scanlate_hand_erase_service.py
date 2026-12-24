"""Remove brush: saves the strokes a person brushed over a Scanlate page and re-renders it."""
import db
from services import scanlate_pages_service as pages_svc
from services import scanlate_render_service as render_svc
from scanlate import scanlate_hand_erase
from lib.errors import ConflictError, InvalidInputError


def add_strokes(drama_id: int, page_id: int, strokes: list[dict], expected_rev: int) -> dict:
    """Appends `strokes` (each {"r": radius, "p": [[x, y], ...]} in page pixels) to the page under
    the same rev check and undo list as the text-box edits, then starts a re-render. Points are
    pulled inside the page, since a brush near the edge runs off it. 409 when the page moved on;
    422 for a bad stroke or once the page holds too many. Returns the page detail."""
    pages_svc.require_drama(drama_id)
    page = pages_svc.require_page(drama_id, page_id)
    pages_svc._require_rev(page, expected_rev)
    width, height = int(page.get("width") or 0), int(page.get("height") or 0)
    if width < 1 or height < 1:
        raise InvalidInputError("This page has no size yet.")
    clamped = []
    for s in strokes:
        points = s.get("p") or []
        if not points or any(len(pt) != 2 for pt in points):
            raise InvalidInputError("A stroke needs points of x and y.")
        stroke = {"r": int(s["r"]),
                  "p": [[min(max(int(x), 0), width - 1), min(max(int(y), 0), height - 1)]
                        for x, y in points]}
        if s.get("m") == "restore":
            stroke["m"] = "restore"  # an erase stays unmarked so older saved strokes read the same
        clamped.append(stroke)
    status, rev = db.add_erase_marks(page_id, clamped, expected_rev,
                                     scanlate_hand_erase.MAX_STROKES_PER_PAGE)
    if status == "full":
        raise InvalidInputError(
            f"A page can hold at most {scanlate_hand_erase.MAX_STROKES_PER_PAGE} brush strokes. "
            "Undo some, or save and start from a fresh page.")
    pages_svc._raise_for_write(status, rev)
    started = True
    try:
        render_svc.start_render(drama_id, page_id)
    except ConflictError:
        # A job claimed the title after the check above; the strokes are saved but nothing will draw
        # them, so the editor must not count the page as drawn (render_started False).
        started = False
    return {**pages_svc.get_page_detail(drama_id, page_id), "render_started": started}
