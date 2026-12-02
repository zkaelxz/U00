"""services/private_sites_service.py -- the owner's private list of sites with no reader: labels for the Sources table and Grab list, and a stop for pasted links.

The list lives in sources.db and travels only in the setup file, so no site name or address is kept in the code.
"""

import re
from urllib.parse import urlsplit

from lib.errors import InvalidInputError
from services import phone_sites_service
from sources import store

SETTING = "private_sites"
MAX_ENTRIES = 50
CONTENT_TYPES = ("novel", "manga", "manhua", "manhwa", "webtoon", "video", "audio_drama")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def clean_entry(entry: dict) -> dict:
    """One entry, checked like a phone site's address plus the labels. Raises InvalidInputError."""
    name = _CONTROL.sub(" ", str(entry.get("name") or "")).strip()
    if not name or len(name) > 60:
        raise InvalidInputError("Give each extension site a name of up to 60 characters.")
    lang = entry.get("lang")
    if lang not in phone_sites_service.LANGUAGES:
        raise InvalidInputError("The language must be one of en, ko, ja, zh.")
    content_type = entry.get("content_type")
    if content_type not in CONTENT_TYPES:
        raise InvalidInputError("The type must be one of " + ", ".join(CONTENT_TYPES) + ".")
    url = phone_sites_service.clean_address(str(entry.get("url") or ""))
    # A bare "com" would make the stop refuse every pasted link under that suffix.
    if "." not in host_of(url):
        raise InvalidInputError("The address needs a full site name, such as www.example.test.")
    return {"name": name, "url": url, "lang": lang, "content_type": content_type,
            "screenshot_only": bool(entry.get("screenshot_only")), "extension_only": bool(entry.get("extension_only"))}


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def merge(current: list, new: list) -> list:
    """`new` entries whose host is not already listed are added; the first entry for a host wins."""
    out = list(current)
    seen = {host_of(e["url"]) for e in out}
    for e in new:
        h = host_of(e["url"])
        if h not in seen:
            seen.add(h)
            out.append(e)
    if len(out) > MAX_ENTRIES:
        raise InvalidInputError(f"At most {MAX_ENTRIES} extension sites can be saved.")
    return out


def clean_saved(raw) -> list:
    """Saved entries; anything that no longer passes the checks (an edited database) is left out."""
    out = []
    for e in raw if isinstance(raw, list) else []:
        try:
            out.append(clean_entry(e))
        except (InvalidInputError, AttributeError, TypeError):
            continue
    return out


def entries() -> list:
    return clean_saved(store.get_setting(SETTING))


def blocked_hosts() -> list:
    """Hosts of the entries marked extension-only: a pasted link to one is refused like a built-in one."""
    return [h for h in (host_of(e["url"]) for e in entries() if e["extension_only"]) if h]
