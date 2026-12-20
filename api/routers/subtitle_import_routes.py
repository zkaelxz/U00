"""
api/routers/subtitle_import_routes.py -- import a timed subtitle or lyric file
(SRT, VTT, ASS/SSA, LRC) into one drama. The logic is in services/subtitle_import_service.py.

Both routes take multipart/form-data: a 'file' part plus small text
fields. The upload is refused past the file cap before it is read; the file
itself is parsed in memory and never stored.

Preview and apply are media.upload: an admin, and from away only while the
PC's remote-uploads switch is on (docs/remote-access-decision.md).
"""

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

import subtitle_parse
from api.auth import require_permission
from api.schemas import PictureSubtitleStarted, SubtitleImportPreview, SubtitleImportResult, error_responses
from lib.capped_request import read_capped_form
from services import picture_subtitle_service, subtitle_import_service as svc
from lib.errors import InvalidInputError

router = APIRouter(prefix="/api/subtitle-import", tags=["subtitle-import"])

_MULTIPART_OVERHEAD = 64 * 1024
_FORM_HELP = ("Send the subtitle file as multipart/form-data in a 'file' field; options "
              "(mode, split_bilingual, translation_first, encoding) are text fields.")
_FORM_BODY = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["file"],
    "properties": {"file": {"type": "string", "format": "binary"},
                   "mode": {"type": "string", "enum": list(svc.MODES)},
                   "encoding": {"type": "string"},
                   "split_bilingual": {"type": "string"},
                   "translation_first": {"type": "string"},
                   "confirm_replace_lines": {"type": "string"},
                   "confirm_overwrite": {"type": "string"}}}}}}}
_ERRORS = error_responses(404, 409, 413, 422)


async def _read_form(request: Request):
    too_large = f"That file is too large (at most {subtitle_parse.MAX_FILE_BYTES // (1024 * 1024)} MB)."
    return await read_capped_form(
        request, subtitle_parse.MAX_FILE_BYTES + _MULTIPART_OVERHEAD, "the file", too_large,
        _FORM_HELP, max_files=1, max_fields=8, max_part_size=1024)


def _flag(form, name: str) -> bool:
    return form.get(name) == "true"


def _text(form, name: str, default: str = "") -> str:
    value = form.get(name, default)
    return value if isinstance(value, str) else default


async def _file_and_options(request: Request):
    form = await _read_form(request)
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise InvalidInputError(_FORM_HELP)
        # One byte over the cap is enough for the parser to refuse it by size.
        data = await upload.read(subtitle_parse.MAX_FILE_BYTES + 1)
        return data, upload.filename or "", {
            "encoding": _text(form, "encoding") or None,
            "mode": _text(form, "mode", "source"),
            "split_bilingual": _flag(form, "split_bilingual"),
            "translation_first": _flag(form, "translation_first"),
            "confirm_replace_lines": _flag(form, "confirm_replace_lines"),
            "confirm_overwrite": _flag(form, "confirm_overwrite"),
        }
    finally:
        await form.close()


@router.post("/dramas/{drama_id}/preview", dependencies=[require_permission("media.upload")],
             response_model=SubtitleImportPreview, openapi_extra=_FORM_BODY, responses=_ERRORS,
             summary="Parse and check an uploaded subtitle file; says what importing it would do, changes nothing")
async def post_preview(request: Request, drama_id: int = Path(ge=1)):
    data, filename, opts = await _file_and_options(request)
    return await run_in_threadpool(
        svc.preview_import, drama_id, data, filename, encoding=opts["encoding"], mode=opts["mode"],
        split_bilingual=opts["split_bilingual"], translation_first=opts["translation_first"])


@router.post("/dramas/{drama_id}/apply", dependencies=[require_permission("media.upload")],
             response_model=SubtitleImportResult, openapi_extra=_FORM_BODY, responses=_ERRORS,
             summary="Import an uploaded subtitle file as source lines or as translation text",
             description="Replacing existing lines needs confirm_replace_lines=true and overwriting "
                         "existing translations needs confirm_overwrite=true (422 with "
                         "details.reason otherwise). The old lines are saved to history first; "
                         "the result carries an undo handle for POST /api/restructure/.../history/.../restore.")
async def post_apply(request: Request, drama_id: int = Path(ge=1)):
    data, filename, opts = await _file_and_options(request)
    return await run_in_threadpool(
        svc.import_subtitle, drama_id, data, filename, encoding=opts["encoding"], mode=opts["mode"],
        split_bilingual=opts["split_bilingual"], translation_first=opts["translation_first"],
        confirm_replace_lines=opts["confirm_replace_lines"], confirm_overwrite=opts["confirm_overwrite"])


class TrackImportRequest(BaseModel):
    track_index: int = Field(ge=0, description="The track's index from analyze-media.")
    mode: str = "source"
    split_bilingual: bool = False
    translation_first: bool = False
    confirm_replace_lines: bool = False
    confirm_overwrite: bool = False


@router.post("/dramas/{drama_id}/track/preview", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=SubtitleImportPreview, responses=_ERRORS,
             summary="Read a text subtitle track inside the title's media file; says what importing it would do, changes nothing")
async def post_track_preview(body: TrackImportRequest, drama_id: int = Path(ge=1)):
    return await run_in_threadpool(
        svc.preview_track, drama_id, body.track_index, mode=body.mode,
        split_bilingual=body.split_bilingual, translation_first=body.translation_first)


@router.post("/dramas/{drama_id}/track/apply", dependencies=[require_permission("lines.edit")],
             response_model=SubtitleImportResult, responses=_ERRORS,
             summary="Import a text subtitle track inside the title's media file instead of transcribing",
             description="Same confirmations and undo handle as the file import. Picture tracks "
                         "(PGS, DVD) are refused with 422.")
async def post_track_apply(body: TrackImportRequest, drama_id: int = Path(ge=1)):
    return await run_in_threadpool(
        svc.import_track, drama_id, body.track_index, mode=body.mode,
        split_bilingual=body.split_bilingual, translation_first=body.translation_first,
        confirm_replace_lines=body.confirm_replace_lines, confirm_overwrite=body.confirm_overwrite)


class PictureTrackRequest(BaseModel):
    track_index: int = Field(ge=0, description="The track's index from analyze-media.")
    confirm_replace_lines: bool = False


@router.post("/dramas/{drama_id}/picture-track/read", dependencies=[require_permission("lines.edit", "jobs.start")],
             response_model=PictureSubtitleStarted, responses=error_responses(404, 409, 422),
             summary="Start reading a picture subtitle track (PGS, DVD) inside the title's media file as lines",
             description="Runs the picsub_<id> job (poll GET /api/jobs/{job_id}). Replacing existing lines "
                         "needs confirm_replace_lines=true (422 with details.reason otherwise); the old "
                         "lines are saved to history first.")
async def post_picture_track_read(body: PictureTrackRequest, drama_id: int = Path(ge=1)):
    return await run_in_threadpool(
        picture_subtitle_service.start_read, drama_id, body.track_index,
        confirm_replace_lines=body.confirm_replace_lines)
