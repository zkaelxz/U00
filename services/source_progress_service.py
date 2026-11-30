"""services/source_progress_service.py -- reads a Manga or novel title's chapter count and publication status from its source link."""
import json
import re

import db
from lib.errors import InvalidInputError
from services import cover_art_service
from sources import registry
from sources.models import SourceError

_TYPES = ("manga", "manhwa", "manhua", "novel")
_COMIC_WALKER = re.compile(r"^https://(?:www\.)?comic-walker\.com/detail/([A-Za-z0-9_]+)")
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
# The sites' own words, mapped to the app's four statuses; anything else (cancelled, unknown) is left alone.
_STATUS = {"ongoing": "ongoing", "completed": "completed", "finished": "completed",
           "hiatus": "hiatus", "on_hiatus": "hiatus"}


def refresh(drama_id: int) -> dict:
    """Fills the chapter count and status the title's source page gives. A count never goes down
    and a status the page doesn't give is left as it is. Outcome: updated, unchanged,
    unsupported (no link, wrong type or no reader for the site) or unreachable."""
    drama = cover_art_service._require_drama(drama_id)
    if (drama.get("media_type") or "").lower() not in _TYPES:
        raise InvalidInputError("Only Manga and novel titles can read their progress from a link.")
    link = (drama.get("source_url_full") or drama.get("source_url") or "").strip()
    if not link.startswith(("http://", "https://")):
        return _result(drama, "unsupported")
    try:
        count, status = _read(link)
    except SourceError:
        return _result(drama, "unreachable")
    if count is None and status is None:
        return _result(drama, "unsupported")
    fields = {}
    if count and count > (drama.get("chapter_count") or 0):
        fields["chapter_count"] = count
    if status and status != drama.get("publication_status"):
        fields["publication_status"] = status
    if fields:
        db.update_drama(drama_id, **fields)
    return _result({**drama, **fields}, "updated" if fields else "unchanged")


def _result(drama: dict, outcome: str) -> dict:
    return {"drama_id": drama["id"], "outcome": outcome,
            "chapter_count": drama.get("chapter_count") or None,
            "publication_status": drama.get("publication_status") or None}


def _read(link: str):
    match = _COMIC_WALKER.match(link)
    if match:
        return None, _comic_walker_status(link)
    adapter = registry.find_for_url(link)
    parsed = adapter.parse_url(link) if adapter is not None else None
    if adapter is None or not parsed or parsed[0] != "series":
        return None, None
    info = adapter.get_series(parsed[1])
    return len(adapter.get_chapters(parsed[1])), _STATUS.get((info.status or "").lower())


def _comic_walker_status(link: str):
    """The series status in the page's own data. The episode total is not used as a chapter count:
    it counts the parts of a chapter (8-1, 8-2) as separate episodes."""
    client = cover_art_service.paced_client(link)
    found = _NEXT_DATA.search(client.get(link, classify_body=False).text)
    try:
        queries = json.loads(found.group(1))["props"]["pageProps"]["dehydratedState"]["queries"] if found else []
        for query in queries:
            work = ((query.get("state") or {}).get("data") or {}).get("work")
            if isinstance(work, dict):
                return _STATUS.get(str(work.get("serializationStatus") or "").lower())
    except (ValueError, KeyError, TypeError):
        return None
    return None
