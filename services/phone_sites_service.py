"""services/phone_sites_service.py -- the owner's list of sites only a phone's web view can open.

The addresses are the owner's own input, kept in sources.db and handed to phones so nothing is
typed there. The server never fetches them; the phone's own checks (a web address that is not
Baihe's) decide what it opens.
"""

import re
from urllib.parse import urlsplit

from lib.errors import InvalidInputError, NotFoundError
from sources import phone_sites

MAX_SITES = 30
LANGUAGES = ("en", "ko", "ja", "zh")
_CONTROL = re.compile(r"[\x00-\x20\x7f]")


def _clean(name: str, url: str, lang: str) -> tuple[str, str, str]:
    name = re.sub(r"[\x00-\x1f\x7f]", " ", name).strip()
    if not name:
        raise InvalidInputError("Give the site a name.")
    if lang not in LANGUAGES:
        raise InvalidInputError("The language must be one of en, ko, ja, zh.")
    url = url.strip()
    # A space or control character would not survive as one address on the phone.
    if _CONTROL.search(url):
        raise InvalidInputError("That address is not a web address.")
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise InvalidInputError("That address is not a web address.") from None
    if parts.scheme not in ("http", "https") or not host:
        raise InvalidInputError("The address must start with http:// or https://.")
    # An address with a sign-in in it would be shown to every viewer of the list.
    if parts.username is not None or parts.password is not None:
        raise InvalidInputError("The address must not contain a user name or password.")
    # A fragment never reaches a site, and the phone matches pages by address.
    return name, url.split("#", 1)[0], lang


def list_sites() -> list:
    return phone_sites.rows()


def add_site(name: str, url: str, lang: str) -> dict:
    name, url, lang = _clean(name, url, lang)
    if phone_sites.count() >= MAX_SITES:
        raise InvalidInputError(f"At most {MAX_SITES} phone sites can be saved.")
    if any(r["url"] == url for r in phone_sites.rows()):
        raise InvalidInputError("That address is already saved.")
    return phone_sites.add(name, url, lang)


def update_site(site_id: int, name: str, url: str, lang: str) -> dict:
    name, url, lang = _clean(name, url, lang)
    if any(r["url"] == url and r["id"] != site_id for r in phone_sites.rows()):
        raise InvalidInputError("That address is already saved.")
    if not phone_sites.update(site_id, name, url, lang):
        raise NotFoundError("That phone site is not saved.")
    return {"id": site_id, "name": name, "url": url, "lang": lang}


def remove_site(site_id: int) -> None:
    if not phone_sites.remove(site_id):
        raise NotFoundError("That phone site is not saved.")
