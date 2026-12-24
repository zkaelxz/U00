"""
api/routers/series_people_routes.py -- add and edit a series' people and
their reference pictures. Thin adapters over
`services.series_people_service` and `services.cast_picture_service`.

Adding, editing and setting a picture are `lines.edit`, the same
permission as the per-drama character edit
(`POST /api/characters/dramas/{drama_id}/character`); showing a picture is
`media.stream`, like the page it was cut from; removing one is PC-only,
like every delete the owner hasn't opened up. Listing stays in
characters_routes; deleting a person is in delete_routes. A person is
addressed by id within its series, never by name or position.
"""

from fastapi import APIRouter, Path, Request, Response

from api.auth import local_only, require_permission
from api.conditional_get import or_not_modified
from api.schemas import (CharactersSeriesEntry, SeriesPersonCreate,
                         SeriesPersonPicture, SeriesPersonUpdate, error_responses)
from lib.ids import MAX_ID
from services import cast_picture_service, series_people_service as svc

router = APIRouter(prefix="/api/characters/series", tags=["characters"])

_ERRS = error_responses(404, 409, 422)
_PICTURE = "/{series_id}/characters/{character_id}/picture"
_PICTURE_CACHE = "private, no-cache"


def _id():
    return Path(ge=1, le=MAX_ID)


@router.post("/{series_id}/characters", dependencies=[require_permission("lines.edit")],
             response_model=CharactersSeriesEntry, responses=_ERRS,
             summary="Add a person to a series (409 if the name is taken)")
def add_series_person(payload: SeriesPersonCreate, series_id: int = _id()):
    return svc.add_person(series_id, payload.character_name, pronouns=payload.pronouns,
                          aliases=payload.aliases, notes=payload.notes)


@router.post("/{series_id}/characters/{character_id}", dependencies=[require_permission("lines.edit")],
             response_model=CharactersSeriesEntry, responses=_ERRS,
             summary="Rename a series person or set their pronouns, aliases or notes")
def update_series_person(payload: SeriesPersonUpdate, series_id: int = _id(),
                         character_id: int = _id()):
    fields = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None}
    return svc.update_person(series_id, character_id, **fields)


@router.get(_PICTURE, dependencies=[require_permission("media.stream")], response_class=Response,
            summary="A series person's reference picture (404 when they have none)",
            responses={200: {"content": {"image/jpeg": {}}}, 304: {"description": "Not modified"},
                       **error_responses(404, 422)})
def get_series_person_picture(request: Request, series_id: int = _id(), character_id: int = _id()):
    image, version = cast_picture_service.read_picture(series_id, character_id)
    resp = Response(image, media_type="image/jpeg",
                    headers={"ETag": f'"{version}"', "Cache-Control": _PICTURE_CACHE,
                             "X-Content-Type-Options": "nosniff"})
    return or_not_modified(request, resp, _PICTURE_CACHE)


@router.post(_PICTURE, dependencies=[require_permission("lines.edit")],
             response_model=CharactersSeriesEntry, responses=error_responses(404, 422),
             summary="Cut a series person's reference picture from a comic page of the series")
def set_series_person_picture(payload: SeriesPersonPicture, request: Request,
                              series_id: int = _id(), character_id: int = _id()):
    return cast_picture_service.set_picture(
        request.state.principal, series_id, character_id, payload.drama_id, payload.page_id,
        (payload.x, payload.y, payload.w, payload.h))


@router.delete(_PICTURE, dependencies=[local_only()],
               response_model=CharactersSeriesEntry, responses=error_responses(404, 422),
               summary="Remove a series person's reference picture")
def remove_series_person_picture(series_id: int = _id(), character_id: int = _id()):
    return cast_picture_service.remove_picture(series_id, character_id)
