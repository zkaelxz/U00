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


def clean_address(url: str) -> str:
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
    return url.split("#", 1)[0]


def clean_site(name: str, popular_url: str, latest_url: str, lang: str) -> tuple[str, str, str, str]:
    name = re.sub(r"[\x00-\x1f\x7f]", " ", name).strip()
    if not name:
        raise InvalidInputError("Give the site a name.")
    if lang not in LANGUAGES:
        raise InvalidInputError("The language must be one of en, ko, ja, zh.")
    if not popular_url.strip() and not latest_url.strip():
        raise InvalidInputError("Give the address of its Popular list, its Latest list, or both.")
    popular = clean_address(popular_url) if popular_url.strip() else ""
    latest = clean_address(latest_url) if latest_url.strip() else ""
    # One page given as both lists would show two identical tabs.
    if latest == popular:
        latest = ""
    return name, popular, latest, lang


def address_taken(rows: list, popular: str, latest: str, skip_id=None) -> bool:
    mine = {u for u in (popular, latest) if u}
    return any(r["id"] != skip_id and mine & {r["popular_url"], r["latest_url"], r["url"]} - {""} for r in rows)


def list_sites() -> list:
    return phone_sites.rows()


def add_site(name: str, popular_url: str, latest_url: str, lang: str) -> dict:
    name, popular, latest, lang = clean_site(name, popular_url, latest_url, lang)
    rows = phone_sites.rows()
    if len(rows) >= MAX_SITES:
        raise InvalidInputError(f"At most {MAX_SITES} phone sites can be saved.")
    if address_taken(rows, popular, latest):
        raise InvalidInputError("That address is already saved.")
    return phone_sites.add(name, popular, latest, lang)


def update_site(site_id: int, name: str, popular_url: str, latest_url: str, lang: str) -> dict:
    name, popular, latest, lang = clean_site(name, popular_url, latest_url, lang)
    if address_taken(phone_sites.rows(), popular, latest, skip_id=site_id):
        raise InvalidInputError("That address is already saved.")
    if not phone_sites.update(site_id, name, popular, latest, lang):
        raise NotFoundError("That phone site is not saved.")
    return {"id": site_id, "name": name, "url": popular or latest, "popular_url": popular,
            "latest_url": latest, "lang": lang}


def remove_site(site_id: int) -> None:
    if not phone_sites.remove(site_id):
        raise NotFoundError("That phone site is not saved.")
