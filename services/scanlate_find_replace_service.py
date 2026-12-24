"""Chapter-wide find and replace of the English in a comic title's text boxes, with a preview and an undo."""
import re

import db
from services import scanlate_pages_service as pages_svc
from services import scanlate_render_service as render_svc
from lib.errors import ConflictError, InvalidInputError

MAX_FIND_CHARS = 200
MAX_CHANGES = 500
MAX_TEXT_CHARS = 2000   # a box's English, as the editor enforces
SAMPLE_LIMIT = 100


def _pattern(find: str, case_sensitive: bool, whole_word: bool):
    if not find.strip():
        raise InvalidInputError("Type the text to find.")
    body = re.escape(find)
    if whole_word:
        # A word boundary is only meaningful where the search text itself starts or ends on a word character.
        body = (r"\b" if re.match(r"\w", find) else "") + body + (r"\b" if re.search(r"\w$", find) else "")
    return re.compile(body, 0 if case_sensitive else re.IGNORECASE)


def _matches(drama_id: int, find: str, replace: str, case_sensitive: bool, whole_word: bool) -> list[dict]:
    pattern = _pattern(find, case_sensitive, whole_word)
    ordinal = {p["id"]: n for n, p in enumerate(db.list_pages(drama_id), start=1)}
    found = []
    for box in db.list_bubbles_for_drama(drama_id):
        before = box.get("translated_text") or ""
        after = pattern.sub(lambda _m: replace, before)   # a function: the replacement is plain text, never \1 or \n
        if after != before and len(after) <= MAX_TEXT_CHARS:
            found.append({"page_id": box["page_id"], "ordinal": ordinal.get(box["page_id"], 0),
                          "region_id": box["id"], "before": before, "after": after})
    return found


def preview(drama_id: int, find: str, replace: str, case_sensitive: bool, whole_word: bool) -> dict:
    """What a replace would change, without writing: counts and the first SAMPLE_LIMIT changes."""
    pages_svc.require_drama(drama_id)
    found = _matches(drama_id, find, replace, case_sensitive, whole_word)
    return {"matches": len(found), "pages": len({m["page_id"] for m in found}),
            "samples": found[:SAMPLE_LIMIT], "too_many": len(found) > MAX_CHANGES}


def _write(page_id: int, region_id: int, fields: dict, expected: dict) -> str:
    """One compare-and-set write of a box's English; the page rev is read just before. 'saved',
    'unchanged' or 'skipped' (the box moved on since the caller saw it or went missing)."""
    for _try in range(2):
        page = db.get_page(page_id)
        if page is None:
            return "skipped"
        rev = int(page.get("rev") or 0)
        status, _rev = db.edit_region(page_id, region_id, fields, rev, expected=expected)
        now = db.get_page(page_id)
        if status == "stale" and now is not None and int(now.get("rev") or 0) != rev:
            continue   # another write moved the rev between the read and the write: look again
        return {"saved": "saved", "unchanged": "unchanged"}.get(status, "skipped")
    return "skipped"


def _render_changed(drama_id: int, page_ids: set) -> bool:
    if not page_ids:
        return False
    try:
        render_svc.start_render(drama_id, page_ids=sorted(page_ids))
    except ConflictError:
        return False   # a title job is running; the pages show the new text after their next render
    return True


def apply(drama_id: int, find: str, replace: str, case_sensitive: bool, whole_word: bool,
          expected_matches: int) -> dict:
    """Applies the replace the person previewed. 409 when the number of matches is no longer the
    previewed one (the text changed since), 422 over MAX_CHANGES. Returns the changes made (what
    `undo` takes back) and whether the pages were sent to be redrawn."""
    pages_svc.require_drama(drama_id)
    pages_svc.refuse_while_replaced(drama_id)
    found = _matches(drama_id, find, replace, case_sensitive, whole_word)
    if len(found) != expected_matches:
        raise ConflictError("The text changed since the preview. Preview again.",
                            details={"reason": "stale", "matches": len(found)})
    if len(found) > MAX_CHANGES:
        raise InvalidInputError(f"That would change {len(found)} boxes; the limit is {MAX_CHANGES} at once. Narrow the search.")
    done = [m for m in found if _write(m["page_id"], m["region_id"], {"translated_text": m["after"]},
                                       {"translated_text": m["before"]}) == "saved"]
    return {"changed": done, "skipped": len(found) - len(done),
            "render_started": _render_changed(drama_id, {m["page_id"] for m in done})}


def undo(drama_id: int, changes: list[dict]) -> dict:
    """Puts back the English of each change made by `apply`, except boxes edited since (their text is
    no longer what the replace wrote) or no longer on this title's pages."""
    pages_svc.require_drama(drama_id)
    pages_svc.refuse_while_replaced(drama_id)
    owned = {p["id"] for p in db.list_pages(drama_id)}
    restored, touched = 0, set()
    for c in changes[:MAX_CHANGES]:
        if c["page_id"] not in owned:
            continue
        if _write(c["page_id"], c["region_id"], {"translated_text": c["before"]}, {"translated_text": c["after"]}) == "saved":
            restored += 1
            touched.add(c["page_id"])
    return {"restored": restored, "skipped": min(len(changes), MAX_CHANGES) - restored,
            "render_started": _render_changed(drama_id, touched)}
