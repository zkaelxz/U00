"""
api/routers/library_admin_routes.py -- the Library pages' admin actions
over services/library_admin_service.py: bulk status, tags,
delete and translate, export zip, backup, artifact info/download, restore
and storage scan/cleanup.

Thin adapter. Destructive actions need confirm=true plus the typed word
(DELETE, RESTORE, CLEAN); deletes, exports, backups, downloads, restore and
cleanup are local_only (the owner at the PC). No response, header or log
line carries a filesystem path: artifacts are addressed by kind only and
streamed from an already-open file handle.
"""

import os
from typing import Optional

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from api.auth import holds_paid_engines, local_only, require_engines_allowed, require_permission
from api.schemas import (
    LibraryArtifactInfo, LibraryArtifactKind, LibraryBackupRequest,
    LibraryBulkDeleteRequest, LibraryBulkDeleteResult, LibraryBulkResult,
    LibraryBulkSeriesRequest, LibraryBulkStatusRequest, LibraryBulkTagRequest,
    LibraryBulkTranslateRequest,
    LibraryBulkTranslateStarted, LibraryExportRequest, LibraryExportStarted, LibraryJobStarted,
    LibraryRestoreDone, LibraryStorageCleanRequest, LibraryStorageCleanResult,
    LibraryStoragePreset, LibraryStorageScan, LibraryUserBackupRequest, error_responses)
from lib.safe_paths import download_name
from services import library_admin_service as las
from services import scanlate_typeset_all_service
from services import library_backup_restore_service as lbr
from services import library_backup_service as lbs
from services import library_user_backup_service as lub
from services import media_upload_service
from lib.capped_request import read_capped_form
from lib.errors import InvalidInputError, NotFoundError
from lib import storage_errors

router = APIRouter(prefix="/api/library/admin", tags=["library-admin"])

_CHUNK = 1024 * 1024
_ERR = error_responses(422)
_ERR_409 = error_responses(409, 422)
_ERR_404 = error_responses(404, 422)
_MEDIA_TYPES = {"backup": "application/zip", "export": "application/zip",
                "database": "application/octet-stream", "user_backup": "application/zip"}
_NO_ARTIFACT = "No artifact available."


def _redacted(result: dict) -> dict:
    """Per-id messages come from service errors; strip anything key-like."""
    from engine_backends.shared import redact_secrets
    for item in result.get("results") or ():
        if item.get("message"):
            item["message"] = redact_secrets(item["message"])
    return result


@router.post("/bulk/status", dependencies=[require_permission("admin.library")],
             response_model=LibraryBulkResult, responses=_ERR,
             summary="Set the status of several dramas (per-id results)")
def post_bulk_status(body: LibraryBulkStatusRequest):
    return las.bulk_set_status(body.drama_ids, body.status)


@router.post("/bulk/tags", dependencies=[require_permission("admin.library")],
             response_model=LibraryBulkResult, responses=_ERR,
             summary="Add or remove one list tag on several dramas (per-id results)")
def post_bulk_tags(body: LibraryBulkTagRequest):
    return las.bulk_set_tags(body.drama_ids, body.tag, body.present)


@router.post("/bulk/series", dependencies=[require_permission("admin.library")],
             response_model=LibraryBulkResult, responses=_ERR,
             summary="Put several dramas in one series, or take them out (per-id results)")
def post_bulk_series(body: LibraryBulkSeriesRequest, request: Request):
    return las.bulk_set_series(body.drama_ids, principal=request.state.principal,
                               series_id=body.series_id, new_series_name=body.new_series_name,
                               confirm_share=body.confirm_share)


@router.post("/bulk/delete", dependencies=[local_only()], response_model=LibraryBulkDeleteResult,
             responses=_ERR_409,
             summary="Permanently delete several dramas (confirm=true, confirm_text=DELETE)")
def post_bulk_delete(body: LibraryBulkDeleteRequest):
    return _redacted(las.bulk_delete(body.drama_ids, confirm=body.confirm,
                                     confirm_text=body.confirm_text))


@router.post("/bulk/translate", dependencies=[require_permission("jobs.start")],
             response_model=LibraryBulkTranslateStarted,
             responses=error_responses(403, 409, 422),
             summary="Start the bulk translate job for the picked untranslated dramas")
def post_bulk_translate(body: LibraryBulkTranslateRequest, request: Request):
    principal = request.state.principal
    plan = las.bulk_translate_engines(body.drama_ids, principal=principal)
    require_engines_allowed(request, *plan["engines"])
    return las.start_bulk_translate(body.drama_ids, body.default_locale,
                                    expected_engines=plan["by_drama"],
                                    allow_paid_summary=holds_paid_engines(request),
                                    principal=principal,
                                    include_genre_notes=body.include_genre_notes,
                                    default_female_pronouns=body.default_female_pronouns)


@router.post("/export", dependencies=[local_only()], response_model=LibraryExportStarted,
             responses=_ERR_409, summary="Start the export-all zip job")
def post_export(body: LibraryExportRequest | None = None):
    return lbs.start_export_zip(body.drama_ids if body else None,
                                include_originals=bool(body and body.include_originals))


@router.post("/typeset-comics", dependencies=[local_only()], response_model=LibraryJobStarted,
             responses=error_responses(409, 422),
             summary="Job: typeset every comic again from its saved translations (free, keeps edits)")
def post_typeset_comics():
    return scanlate_typeset_all_service.start_typeset_all()


@router.post("/backup", dependencies=[local_only()], response_model=LibraryJobStarted,
             responses=_ERR_409, summary="Start a full (or database-only) library backup job")
def post_backup(body: LibraryBackupRequest | None = None):
    if body is not None and body.database_only:
        return lbs.start_database_backup()
    return lbs.start_backup()


@router.post("/backup/user", dependencies=[local_only()], response_model=LibraryJobStarted,
             responses=error_responses(404, 409, 422),
             summary="Start a backup of one person's dramas and series (no user: the PC's)")
def post_user_backup(body: LibraryUserBackupRequest | None = None):
    return lub.start_user_backup(body.user_id if body else None)


@router.get("/artifacts/{kind}/info", dependencies=[require_permission("admin.library")],
            response_model=Optional[LibraryArtifactInfo], responses=_ERR_404,
            summary="Name and size of the newest backup/export/database file (no path); null when there is none yet")
def get_artifact_info(kind: LibraryArtifactKind = Path()):
    return las.latest_admin_artifact(kind.value)


@router.get("/artifacts/{kind}", dependencies=[local_only()], responses=_ERR_404,
            summary="Download the newest backup/export/database file")
def get_artifact(kind: LibraryArtifactKind = Path()):
    info = las.admin_artifact_path(kind.value)
    try:
        fd = os.open(info["path"], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0))
    except OSError as e:
        # A refused or locked file is there; saying "none available" would send
        # the reader to make a new one.
        if storage_errors.classify(e) is not None:
            raise
        raise NotFoundError(_NO_ARTIFACT) from None
    fh = os.fdopen(fd, "rb")
    size = os.fstat(fh.fileno()).st_size

    def stream():
        with fh:
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    return
                yield chunk

    return StreamingResponse(stream(), media_type=_MEDIA_TYPES[kind.value], headers={
        "Content-Disposition": f'attachment; filename="{download_name(info["name"])}"',
        "Content-Length": str(size), "X-Content-Type-Options": "nosniff"})


def _restore_too_large(limit: int) -> str:
    return (f"A restore can load at most {limit // (1024 * 1024)} MB. For a larger library "
            f"copy the backup folder back by hand.")


def _restore_limit() -> int:
    return min(media_upload_service.max_upload_bytes(), lbr.RESTORE_MAX_UPLOAD_BYTES)


# Room for the multipart boundaries and the two small confirm fields.
_MULTIPART_OVERHEAD = 64 * 1024
_RESTORE_FORM_HELP = ("Send the backup as multipart/form-data: a 'file' part, plus confirm "
                      "and confirm_text.")
_RESTORE_BODY = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["file", "confirm", "confirm_text"],
    "properties": {"file": {"type": "string", "format": "binary"},
                   "confirm": {"type": "string"}, "confirm_text": {"type": "string"}}}}}}}


def _read_capped(upload: UploadFile) -> bytes:
    """The upload as one bytes object, refused (422) past the upload limit
    or the smaller restore cap. One read of limit+1 bytes, so the peak is
    the upload itself, not a copy."""
    limit = _restore_limit()
    size = getattr(upload, "size", None)
    if size is not None and size > limit:
        raise InvalidInputError(_restore_too_large(limit))
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise InvalidInputError(_restore_too_large(limit))
    return data


@router.post("/restore", dependencies=[local_only()], response_model=LibraryRestoreDone,
             openapi_extra=_RESTORE_BODY, responses=_ERR_409,
             summary="Replace the whole library with an uploaded backup "
                     "(confirm=true, confirm_text=RESTORE)",
             description="Multipart: file, confirm (the string \"true\"), confirm_text. Every "
                         "sign-in session is revoked afterwards.")
async def post_restore(request: Request):
    # Read by hand, not with File(): FastAPI spools a File() body to the temp
    # folder before the handler runs, so a body of any size would land there
    # first. The Content-Length is checked before any of it is read.
    limit = _restore_limit()
    form = await read_capped_form(request, limit + _MULTIPART_OVERHEAD, "the backup file",
                                  _restore_too_large(limit), _RESTORE_FORM_HELP,
                                  max_files=1, max_fields=2, max_part_size=1024)
    try:
        confirm, confirm_text, upload = (form.get("confirm"), form.get("confirm_text"),
                                         form.get("file"))
        # Checked before the upload is read or validated.
        if confirm != "true" or confirm_text != las.RESTORE_CONFIRM_TEXT:
            raise InvalidInputError(f"Restoring a backup needs confirm=true and confirm_text "
                                    f"set to the word {las.RESTORE_CONFIRM_TEXT}, in capitals.")
        if not isinstance(upload, UploadFile):
            raise InvalidInputError(_RESTORE_FORM_HELP)
        data = await run_in_threadpool(_read_capped, upload)
    finally:
        await form.close()
    principal = getattr(request.state, "principal", None) or {}
    return await run_in_threadpool(lbr.restore_backup, data, confirm=True,
                                   confirm_text=las.RESTORE_CONFIRM_TEXT,
                                   actor_id=principal.get("user_id"))


@router.get("/storage", dependencies=[require_permission("admin.library")],
            response_model=LibraryStorageScan, responses=_ERR,
            summary="Dry run: what a storage cleanup preset would free")
def get_storage(preset: LibraryStoragePreset = Query("balanced")):
    return las.storage_scan(preset)


@router.post("/storage/clean", dependencies=[local_only()], response_model=LibraryStorageCleanResult,
             responses=_ERR_409,
             summary="Apply a storage cleanup preset (confirm=true, confirm_text=CLEAN)")
def post_storage_clean(body: LibraryStorageCleanRequest):
    return las.storage_cleanup(body.preset, confirm=body.confirm, confirm_text=body.confirm_text)
