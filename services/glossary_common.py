"""
services/glossary_common.py -- helpers shared by glossary_service and
glossary_extract_service.

They live below both so the two modules never import each other: a
cycle there made the import order matter. No FastAPI import.
"""
import secrets
import sqlite3
from typing import Literal, Optional, overload

import db
import db.dramas

from lib.errors import ConflictError, InvalidInputError
from services.ownership_service import require_drama as _drama  # noqa: F401  (the glossary services import it from here)

MAX_TERM_LEN = 200
MAX_NOTES_LEN = 1000
MAX_LIST_ITEMS = 50   # aliases or banned renderings per term
MAX_ITEM_LEN = 200

# Term conventions live as a trailing section of the project instructions text,
# so the translate prompt carries them with no second channel, and backup and
# import already copy them. frontend/.../NovelInstructionsTab.tsx splits on the same heading.
TERM_CONVENTIONS_HEADING = "Term conventions:"


def split_term_conventions(instructions: str | None) -> tuple:
    """(prose, conventions) from a project instructions text; the last heading wins
    so prose that quotes the heading earlier isn't cut."""
    text = instructions or ""
    marker = "\n" + TERM_CONVENTIONS_HEADING + "\n"
    at = ("\n" + text).rfind(marker)
    if at < 0:
        return text.strip(), ""
    return text[:max(at - 1, 0)].strip(), text[at + len(marker) - 1:].strip()


@overload
def _series_id(drama: dict, *, required: Literal[True]) -> int: ...
@overload
def _series_id(drama: dict, *, required: bool) -> Optional[int]: ...
def _series_id(drama: dict, *, required: bool) -> Optional[int]:
    sid = drama.get("series_id")
    if sid or not required:
        return sid or None
    return _own_series(drama)


def _own_series(drama: dict) -> int:
    """A title with no series gets one of its own on its first glossary write, so
    a single novel can have a glossary. The title id in the name keeps it from
    colliding with another person's series; it carries the title's owner and
    privacy, and the title's own privacy flag moves to it like on any series
    assignment."""
    linked = db.get_title_glossary_series(drama["id"])
    # The title left its series: it takes its own glossary back rather than starting a
    # second one beside it. Only while owner and privacy still match, though: nobody picks
    # this series by hand, so going back must not share a title made private since, nor
    # hide one given to someone else.
    if linked is not None and db.dramas.assign_series_if_none(drama["id"], linked):
        sid = linked
    else:
        sid = _new_own_series(drama)
    drama["series_id"], drama["is_private"] = sid, 0
    return sid


def _new_own_series(drama: dict) -> int:
    title = (drama.get("title_en") or drama.get("title_zh") or "").strip()[:100]
    name = f"{title} (title {drama['id']})" if title else f"Title {drama['id']}"
    # A series someone else already named this is never joined: retry with a random
    # suffix, which a person can't pre-create to block the title.
    for attempt in range(5):
        try:
            sid = db.make_title_series(drama["id"], name if attempt == 0 else f"{name} {secrets.token_hex(3)}")
        except sqlite3.IntegrityError:
            continue
        if sid:
            return sid
        break   # the title is gone
    raise ConflictError("Could not create a series for this title; try again.")


def _text(value, field: str, max_len: int, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise InvalidInputError(f"{field} must be text.")
    value = value.strip()
    if required and not value:
        raise InvalidInputError(f"{field} is required.")
    if len(value) > max_len:
        raise InvalidInputError(f"{field} is too long (max {max_len} characters).")
    return value
