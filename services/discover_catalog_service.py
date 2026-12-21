"""
services/discover_catalog_service.py -- the Discover "Known titles" catalog.

UI-free, plain dicts, errors from `lib.errors`. No network and no LLM:
platform listing and search links are pure string building
(`known_sites`). Writes use whitelisted fields only, and the id is
verified to exist before every write or delete. Responses never carry a
path or a key.
"""

from lib import ids as lib_ids
import db
from core import SOURCE_LANGUAGES
from sources import known_sites
from sources import title_library
from engine_backends import shared
from services import drama_service, ownership_service
from lib.errors import ConflictError, ForbiddenError, InvalidInputError, NotFoundError

# The catalog also accepts "game" (schema comment) on top of the drama types.
TITLE_MEDIA_TYPES = tuple(drama_service.MEDIA_TYPE_OPTIONS) + ("game",)
SEARCH_LINK_FORMATS = ("audio_drama", "novel", "manhua", "manhwa", "manga")
MAX_QUERY_LEN = 200

# field -> max length. Anything else in a create is rejected.
_TITLE_CAPS = {"title_original": 300, "title_en": 300, "author": 300, "tags": 500,
               "summary_en": 5000, "summary_original": 5000, "source_name": 100,
               "source_url": 2000}
_TITLE_FIELDS = tuple(_TITLE_CAPS) + ("language", "media_type")


MAX_TAG_LEN = 40


def _check_query(name, value):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > MAX_QUERY_LEN:
        raise InvalidInputError(f"{name} must be text of at most {MAX_QUERY_LEN} characters.")
    return value.strip()


def _check_language(value, allow_blank=True):
    if (value == "" or value is None) and allow_blank:
        return ""
    if value not in SOURCE_LANGUAGES:
        raise InvalidInputError("language must be one of zh, ja, ko.",
                                details={"allowed": list(SOURCE_LANGUAGES)})
    return value


def _check_media_type(value, allow_blank=True):
    if (value == "" or value is None) and allow_blank:
        return ""
    if value not in TITLE_MEDIA_TYPES:
        raise InvalidInputError("Unknown media_type.", details={"allowed": list(TITLE_MEDIA_TYPES)})
    return value


def _public(row: dict) -> dict:
    out = {k: row.get(k) for k in ("id",) + _TITLE_FIELDS + ("created_at",)}
    # Every library.read member sees the catalogue, so a pasted link's query
    # string (often a share token) must not reach them.
    out["source_url"] = shared.display_url(out["source_url"])
    return out


def _find(title_id) -> dict:
    lib_ids.check_id(title_id, "title id is out of range.")
    for row in db.list_known_titles():
        if row["id"] == title_id:
            return row
    raise NotFoundError("No known title with that id.")


def list_titles(q="", language="", media_type="") -> dict:
    q = _check_query("q", q)
    language = _check_language(language)
    media_type = _check_media_type(media_type)
    total = len(db.list_known_titles())
    rows = db.list_known_titles(search=q, language=language, media_type=media_type)
    return {"titles": [_public(r) for r in rows], "total": total}


def _member_id(principal):
    """The id of a member account (None for the PC owner, auth off and admins, who aren't capped)."""
    uid = principal.get("user_id") if principal else None
    return uid if uid is not None and not principal.get("is_admin") else None


def check_catalogue_room(principal, adding=1) -> None:
    """409 when adding `adding` entries would take a member over `MEMBER_TITLE_LIMIT`."""
    uid = _member_id(principal)
    if uid is not None and db.count_known_titles_by(uid) + adding > drama_service.MEMBER_TITLE_LIMIT:
        raise ConflictError(f"You have added {drama_service.MEMBER_TITLE_LIMIT} titles to Discover, "
                            "the most a member account can add.")


def create_title(fields: dict, principal=None) -> dict:
    """Manual add. `title_original` is required; unknown keys are rejected."""
    if not isinstance(fields, dict):
        raise InvalidInputError("Expected an object of title fields.")
    unknown = sorted(set(fields) - set(_TITLE_FIELDS))
    if unknown:
        raise InvalidInputError("Unknown field(s): " + ", ".join(unknown[:5]) + ".",
                                details={"allowed": list(_TITLE_FIELDS)})
    clean = {}
    for name, cap in _TITLE_CAPS.items():
        value = fields.get(name, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise InvalidInputError(f"{name} must be text.")
        if len(value) > cap:
            raise InvalidInputError(f"{name} is too long (max {cap} characters).")
        clean[name] = value
    if not clean["title_original"].strip():
        raise InvalidInputError("title_original is required.")
    if clean["source_url"] and not clean["source_url"].startswith(("http://", "https://")):
        raise InvalidInputError("source_url must be empty or start with http:// or https://.")
    clean["source_name"] = clean["source_name"] or "manual"
    clean["language"] = _check_language(fields.get("language", ""), allow_blank=False)
    clean["media_type"] = _check_media_type(fields.get("media_type", ""), allow_blank=False)
    check_catalogue_room(principal)
    new_id = db.create_known_title(**clean, created_by_user_id=_member_id(principal))
    return _public(_find(new_id))


def delete_title(title_id, confirm=False) -> dict:
    if confirm is not True:
        raise InvalidInputError("Deleting a title needs confirm=true.")
    _find(title_id)
    db.delete_known_title(title_id)
    return {"deleted": True, "id": title_id}


def seed_titles() -> dict:
    """Idempotent: title_library skips starters already present."""
    return {"added": title_library.seed_known_titles(db), "total": len(db.list_known_titles())}


def _already_imported(t: dict, principal=None):
    """Id of an existing drama `principal` can see matching this title
    (same title_en, or same title_zh as the original), else None. Another
    member's private copy neither blocks the import nor leaks its id."""
    for d in db.list_dramas(search=t["title_en"] or t["title_original"],
                            visible_to=ownership_service.visible_to_filter(principal)):
        if (t["title_en"] and d.get("title_en") == t["title_en"]) or \
                (t["title_original"] and d.get("title_zh") == t["title_original"]):
            return d["id"]
    return None


def import_to_library(title_id, principal=None) -> dict:
    """Creates a drama from a known title, owned by `principal`."""
    t = _find(title_id)
    existing = _already_imported(t, principal)
    if existing is not None:
        raise ConflictError("This title is already in your Library.",
                            details={"drama_id": existing})
    media_type = t["media_type"] if t["media_type"] in drama_service.MEDIA_TYPE_OPTIONS else "other"
    return drama_service.create_drama(
        source_language=t["language"] or "",
        title_en=t["title_en"] or "",
        title_zh=(t["title_original"] or "") if t["language"] == "zh" else "",
        author=t["author"] or "", summary=t["summary_en"] or "",
        media_type=media_type, principal=principal)


def list_platforms(language="", content_type="") -> dict:
    language = _check_language(language)
    content_type = _check_query("content_type", content_type)
    sites = known_sites.list_sites(content_type=content_type or None, language=language or None)
    return {"platforms": [dict(s) for s in sites]}


def search_links(q, fmt="", genre="baihe", tag="", principal=None) -> dict:
    q = _check_query("q", q)
    if not q:
        raise InvalidInputError("q is required.")
    fmt = _check_query("format", fmt)
    if fmt and fmt not in SEARCH_LINK_FORMATS:
        raise InvalidInputError("Unknown format.", details={"allowed": list(SEARCH_LINK_FORMATS)})
    if genre not in ("baihe", "any"):
        raise InvalidInputError("Unknown genre.", details={"allowed": ["baihe", "any"]})
    # Members search the baihe genre only; the other-genre search is for admins and the PC owner.
    # No principal means sign-in is off, which is the PC owner's own app.
    if genre == "any" and principal is not None and not principal.get("is_admin"):
        raise ForbiddenError("Searching all genres is for admins.")
    tag = _check_query("tag", tag)
    if len(tag) > MAX_TAG_LEN:
        raise InvalidInputError(f"tag must be at most {MAX_TAG_LEN} characters.")
    return {"links": known_sites.build_search_links(
        q, content_type=fmt or None, baihe_only=genre == "baihe", tag=tag if genre == "any" else "")}
