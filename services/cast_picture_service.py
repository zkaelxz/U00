"""A series character's reference picture: cut from a page of the series, shown, removed, and chosen to go with a comic page's translation."""

import logging
import threading

import db
from comic import cast_pictures
from engine_backends import pricing, vision
from lib.errors import InvalidInputError, NotFoundError
from scanlate import scanlate_cast, scanlate_translate
from services import (comic_view_service, ownership_service, series_people_service, settings_service,
                      translate_run_service)

log = logging.getLogger(__name__)

# What one page call can take in at most besides the cast's pictures: the page's own picture, the
# instructions, the glossary entries and notes for the page, and its text.
_PAGE_INPUT_TOKENS = 8000
# A cut decodes the whole page: about 800 MB at the import rules' pixel limit. People add pictures
# one by one, so a burst of requests waits its turn instead of filling the PC's memory.
_CUTTING = threading.Lock()
OVER_CAP_NOTE = ("This page was translated without the cast's pictures: with them it could have "
                 "passed this month's spending limit. The cast's names and notes were still used.")
REFUSED_NOTE = ("This page was translated without the cast's pictures: {model} doesn't take them. The "
                "cast's names and notes were still used.")


def set_picture(principal, series_id: int, character_id: int, drama_id: int, page_id: int,
                box: tuple) -> dict:
    """Keeps `box` ((x, y, w, h) in the page's own pixels) of a page of the series as the person's
    picture, replacing the one they had, and returns their entry. The picture is a copy, so it
    outlives the page. NotFoundError for a person outside the series or a title the caller can't
    see; InvalidInputError for a title of another series or a box that can't be cut."""
    series_people_service.get_person(series_id, character_id)
    # The title is named in the request's body, where the route's own ownership check doesn't look.
    ownership_service.require_visible(principal, "drama", drama_id)
    if ownership_service.require_drama(drama_id).get("series_id") != series_id:
        raise InvalidInputError("Pick a page from a title in this series.")
    page = comic_view_service.resolve_page_image(drama_id, page_id)
    try:
        with _CUTTING:
            image = cast_pictures.cut(page["path"], *box)
    except ValueError as exc:
        raise InvalidInputError(str(exc)) from None
    if not db.save_series_character_picture(series_id, character_id, image,
                                            cast_pictures.version_of(image)):
        raise NotFoundError("That person no longer exists.")
    return series_people_service.get_person(series_id, character_id)


def remove_picture(series_id: int, character_id: int) -> dict:
    series_people_service.get_person(series_id, character_id)
    db.delete_series_character_picture(series_id, character_id)
    return series_people_service.get_person(series_id, character_id)


def read_picture(series_id: int, character_id: int) -> tuple:
    """(JPEG bytes, version) of the person's picture; NotFoundError when they have none."""
    stored = db.get_series_character_picture(series_id, character_id, cast_pictures.MAX_BYTES)
    if stored is None or not cast_pictures.is_usable(stored["image"]):
        raise NotFoundError("This person has no picture.")
    # Worked out from the bytes: the stored one becomes a response header, and a restored
    # library can hold any text there.
    return stored["image"], cast_pictures.version_of(stored["image"])


def for_page(drama: dict | None, glossary_terms, engine, engine_name: str, texts, nearby: str = "",
             notes: list | None = None) -> list:
    """The cast's reference pictures to send to `engine` before a page that says `texts`, as
    translate_regions_with_image's cast_pictures: the characters most likely on it first
    (`nearby` is what the page before said), as many as the engine takes. [] when the person
    turned them off, and with a line in `notes` when the model refuses them or the page could pass
    this month's spending limit with them. Never raises: a page is worth more than its cast's
    pictures."""
    try:
        return _for_page(drama or {}, glossary_terms, engine, engine_name, list(texts), nearby, notes)
    except Exception as exc:
        log.warning("Cast pictures left out of a page: %s", type(exc).__name__)
        return []


def _for_page(drama, glossary_terms, engine, engine_name, texts, nearby, notes) -> list:
    series_id = drama.get("series_id")
    if not series_id or not settings_service.get("scanlate_cast_pictures"):
        return []
    versions = db.series_character_picture_versions(series_id)
    limit = min(len(versions), vision.reference_limit(engine))
    why_not = None
    if versions and vision.refuses_references(engine):
        why_not = REFUSED_NOTE.format(model=getattr(engine, "model", None) or "the chosen engine")
    elif limit and not _fits_the_month(engine, engine_name, len(texts), limit):
        why_not = OVER_CAP_NOTE
    if why_not and notes is not None and ("info", why_not) not in notes:
        notes.append(("info", why_not))
    if why_not or not limit:
        return []
    cast = scanlate_cast.people(
        [row for row in db.list_series_characters(series_id) if row["id"] in versions], glossary_terms)
    chosen = []
    for person in scanlate_cast.likeliest_first(cast, texts, nearby):
        stored = db.get_series_character_picture(series_id, person["row"]["id"], cast_pictures.MAX_BYTES)
        if stored is not None and cast_pictures.is_usable(stored["image"]):
            chosen.append({"name": person["name"], "written": ", ".join(person["written"]),
                           "pronouns": person["pronouns"], "data": stored["image"],
                           "mime": cast_pictures.MIME})
        if len(chosen) == limit:
            break
    return chosen


def _fits_the_month(engine, engine_name: str, regions: int, pictures: int) -> bool:
    """Whether about the most this page can cost with `pictures` cast pictures stays within the
    monthly cap and the member's own limit. A free model always does."""
    calls = max(1, -(-regions // scanlate_translate.REGIONS_PER_CALL))
    most = calls * pricing.estimate_cost_for_engine(
        engine, _PAGE_INPUT_TOKENS + pictures * vision.reference_tokens(engine),
        scanlate_translate.MAX_TOKENS_PER_CALL)
    if not most or not translate_run_service.engine_cap_applies(
            engine_name, bool(getattr(engine, "free_tier", False)), getattr(engine, "model", None)):
        return True
    cap = translate_run_service.month_cap_usd()
    left = translate_run_service.member_room_usd()
    return (not cap or db.get_month_spend() + most <= cap) and (left is None or most <= left)
