"""
api/routers/drama_routes.py -- create a drama and edit its metadata.

Thin adapters over `services.drama_service`. POST for both writes,
matching every other mutation endpoint (no PATCH precedent). Update is a
partial update: only fields present in the JSON body are passed on
(`exclude_unset`), so an omitted field never means "set to None".
Delete needs confirm=true and confirm_text=DELETE as query
params, like translate history's confirm gate. Cover art:
upload is media.upload (an admin; from away only while the PC's
remote-uploads switch is on) and checked/re-encoded by
services/cover_art_service.py; reading it is library.read. The upload's
Content-Length is checked against the cap before any of the body is read
(chunked bodies are refused), and the body stream itself is counted, like
the bug-report upload. The metadata update also takes "+ New series"
(`new_series_name`) and `series_id: 0` to take a drama out of its series.
GET /{id}/source-link (local_only) is the one response that may carry the
link as imported, query included (services/source_link_service.py).
POST /{id}/folder/open (local_only) opens the title's folder in the PC's
file manager; the folder comes from the id, never from the client.
Merging a title into another and moving chapters between titles are PC-only
(local_only), like deleting one: they move files on disk
(services/title_restructure_service.py). GET /{id}/settings-sources compares a title's settings with its series defaults. Series rename and presets CRUD are
not in this router.
"""

from contextlib import nullcontext
import os
from typing import Literal

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from api.llm_slots import llm_slot
from api.auth import holds, holds_paid_engines, is_at_pc, local_only, require_engines_allowed, require_permission
from api.conditional_get import or_not_modified
from api.routers.library_routes import to_detail
from api.schemas import (CoverArtResult, SiteCoverResult, SourceProgressResult, DramaCreateRequest, DramaCreateResult,
                         DramaDeleteResult, DramaDetail, DramaFolderOpen, DramaFolderOpened, DramaMetadataUpdate,
                         DramaSeriesUpdate, NextEpisode, OwnTitleDelete, SameTitleList, SameTitleQuery, TitleSettingSources,
                         DramaSourceLink, DuplicateGroups, JobStarted, TitleRestructureApplyRequest, TitleRestructureInfo,
                         TitleRestructurePreview, TitleRestructureRequest, TitleRestructureResult,
                         ComicChapterDeleteRequest, ComicChapterDeleteResult, ComicChapterOrderRequest,
                         ComicChapterOrderResult,
                         error_responses)
from lib.capped_request import read_capped_form
from services import extension_bridge_service, extension_title_service, page_server
from services import cover_backfill_service, media_fingerprint_service, source_progress_service
from services import (series_defaults_service, cover_art_service, drama_service, link_details_service, source_link_service,
                      next_episode_service, ownership_service, title_copy_service, title_restructure_service)
from services import comic_chapter_edit_service
from lib.errors import ForbiddenError, InvalidInputError
from lib.storage_errors import require_readable

router = APIRouter(prefix="/api/dramas", tags=["dramas"])


@router.post("", dependencies=[require_permission("library.create")], response_model=DramaCreateResult, status_code=201,
             summary="Create a drama (optionally with a series and/or preset)",
             responses=error_responses(404, 409, 422))
def post_drama(payload: DramaCreateRequest, request: Request):
    fields = payload.model_dump()
    url = fields.pop("source_url").strip()
    translate_title = fields.pop("translate_title")
    if url:
        # A link typed or pasted into New title is the manual route; Browse says so itself.
        fields["added_via"] = fields["added_via"] or "manual_url"
        # Only a request at the PC reads the link; elsewhere a nameless
        # title is named after the link's host.
        result = link_details_service.create_with_link(
            fields, url, is_at_pc(request), principal=request.state.principal)
    else:
        result = drama_service.create_drama(**fields, principal=request.state.principal)
    if translate_title or result.get("title_from_link") == "link":
        result = _with_english_title(request, result)
    return DramaCreateResult(**to_detail(result).model_dump(),
                             preset_defaults=result.get("preset_defaults"),
                             profile_skipped=result.get("profile_skipped", []),
                             title_from_link=result.get("title_from_link"))


def _with_english_title(request: Request, result: dict) -> dict:
    """`result` with an English title beside a title named only in its original language, made by
    one small call on the engine the extension is set up with. Skipped, never refused, when no
    engine is ready or the caller may not use it: the title is already made and can be named by hand."""
    name = extension_bridge_service.engine_name_if_ready()
    if not name or (result.get("title_en") or "").strip():
        return result
    try:
        require_engines_allowed(request, name, model=page_server.get_translation_config().get("model"))
    except ForbiddenError:
        return result
    english = extension_title_service.name_in_english(result["id"])
    return {**result, "title_en": english} if english else result


# A POST so the typed link travels in the body, never in a URL or an access log.
@router.post("/same", dependencies=[require_permission("library.create")], response_model=SameTitleList,
             summary="Titles already in the library with this name or link (for the add forms' warning)",
             responses=error_responses(422))
def post_same_titles(payload: SameTitleQuery, request: Request):
    return SameTitleList(items=drama_service.find_same_titles(
        **payload.model_dump(), principal=request.state.principal))


@router.get("/duplicates", dependencies=[require_permission("library.read")], response_model=DuplicateGroups,
            summary="Titles that look like one title added twice (same file, link or name)")
def get_duplicate_titles(request: Request):
    return media_fingerprint_service.duplicate_groups(principal=request.state.principal)


@router.post("/duplicates/scan", dependencies=[require_permission("admin.library")], response_model=JobStarted,
             summary="Hash the files of titles added before duplicates were checked, in the background",
             responses=error_responses(409))
def post_duplicate_scan():
    return media_fingerprint_service.start_scan()


@router.post("/covers/backfill", dependencies=[require_permission("admin.library")], response_model=JobStarted,
             summary="Make covers, in the background, for titles that have none (a video frame or comic page one)")
def post_cover_backfill():
    return cover_backfill_service.start_backfill()


@router.post("/covers/from-site", dependencies=[require_permission("admin.library")], response_model=JobStarted,
             summary="Fetch the site's own cover for comics still showing page one (30 titles per press, paced per source)")
def post_cover_site_refresh():
    return cover_backfill_service.start_site_refresh()


@router.post("/{drama_id}/metadata", dependencies=[require_permission("lines.edit")], response_model=DramaDetail,
             summary="Update a drama's metadata (partial update)",
             responses=error_responses(404, 409, 422))
def post_drama_metadata(payload: DramaMetadataUpdate, request: Request,
                        drama_id: int = Path(ge=1)):
    return to_detail(drama_service.update_drama_metadata(
        drama_id, principal=request.state.principal,
        **payload.model_dump(exclude_unset=True)))


# Its own right (the one that creates a title) rather than admin.library, so
# a phone can file a title in a series without being able to edit the rest.
@router.post("/{drama_id}/series", dependencies=[require_permission("library.create")],
             response_model=DramaDetail,
             summary="Put a drama in a series, or take it out (series only)",
             responses=error_responses(404, 409, 422))
def post_drama_series(payload: DramaSeriesUpdate, request: Request,
                      drama_id: int = Path(ge=1)):
    return to_detail(drama_service.set_drama_series(
        drama_id, principal=request.state.principal,
        **payload.model_dump(exclude_unset=True)))


# library.create like making a title: the copy is a new title the caller owns,
# and the original is only read.
@router.get("/{drama_id}/settings-sources", dependencies=[require_permission("library.read")],
            response_model=TitleSettingSources, responses=error_responses(404, 422),
            summary="Where each of a title's settings gets its value: the title, its series default or the Settings default")
def get_settings_sources(request: Request, drama_id: int = Path(ge=1, le=2**31 - 1)):
    return series_defaults_service.title_sources(request.state.principal, drama_id)


@router.post("/{drama_id}/duplicate", dependencies=[require_permission("library.create")],
             response_model=DramaDetail, status_code=201,
             summary="Make an independent test copy of a title",
             responses=error_responses(404, 409))
def post_drama_duplicate(request: Request, drama_id: int = Path(ge=1, le=2**31 - 1)):
    return to_detail(title_copy_service.duplicate_title(
        drama_id, principal=request.state.principal))


# local_only: the stored link may carry a query or token, so only the PC
# owner's own browser may read it; everyone else gets the cleaned link in
# the drama detail.
@router.get("/{drama_id}/source-link", dependencies=[local_only()], response_model=DramaSourceLink,
            summary="The title's source link as imported or typed (PC only; may carry a query)",
            responses=error_responses(404, 422))
def get_source_link(drama_id: int = Path(ge=1, le=2**31 - 1)):
    return source_link_service.source_link(drama_id)


# local_only: the folder opens on the PC's own screen, so a request from
# anywhere else could do nothing useful with it.
@router.post("/{drama_id}/folder/open", dependencies=[local_only()],
             response_model=DramaFolderOpened,
             summary="PC only: open the title's folder, or an exported file's, in this PC's file manager",
             responses=error_responses(400, 404, 409, 422))
def post_open_folder(request: Request, drama_id: int = Path(ge=1, le=2**31 - 1),
                     payload: DramaFolderOpen | None = None):
    return drama_service.open_drama_folder(drama_id, request.state.principal,
                                           export=payload.export if payload else None)


_COVER_MULTIPART_OVERHEAD = 64 * 1024
_COVER_TOO_LARGE = "That image is too large (at most 10 MB)."
_COVER_BODY = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["file"],
    "properties": {"file": {"type": "string", "format": "binary"}}}}}}}


@router.post("/{drama_id}/cover", dependencies=[require_permission("media.upload")], response_model=CoverArtResult,
             summary="Set or replace the cover art (PNG/JPEG/WebP, max 10 MB; metadata stripped)",
             openapi_extra=_COVER_BODY,
             responses=error_responses(404, 413, 422, 503))
async def post_cover(request: Request, drama_id: int = Path(ge=1)):
    form = await read_capped_form(
        request, cover_art_service.MAX_COVER_BYTES + _COVER_MULTIPART_OVERHEAD, "the image",
        _COVER_TOO_LARGE, "Send the image as multipart/form-data in a 'file' field.",
        max_files=1, max_fields=0)
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise InvalidInputError("Send the image as multipart/form-data in a 'file' field.")
        return await run_in_threadpool(cover_art_service.save_cover, drama_id, upload.file)
    finally:
        await form.close()


# lines.edit, not media.upload: nothing is uploaded (the frame comes from the title's own file), so the
# remote-uploads switch and its upload size limits do not apply.
@router.post("/{drama_id}/cover/from-video", dependencies=[require_permission("lines.edit")], response_model=CoverArtResult,
             summary="Make the cover from one frame of the title's own video",
             responses=error_responses(404, 422, 503))
async def post_cover_from_video(request: Request, drama_id: int = Path(ge=1)):
    # ffmpeg runs for up to 30 s, so a caller away from the PC takes a slot from the shared cap.
    with nullcontext() if is_at_pc(request) else llm_slot(request, _SITE_COVER_BUSY):
        return await run_in_threadpool(cover_art_service.make_cover_from_video, drama_id)


_SITE_COVER_BUSY = "Baihe is busy reading another link or running an AI tool. Try again in a moment."


@router.post("/{drama_id}/cover/from-site", dependencies=[require_permission("lines.edit")], response_model=SiteCoverResult,
             summary="Replace the cover with the picture the title's own link names for the series",
             responses=error_responses(404, 429))
async def post_cover_from_site(request: Request, drama_id: int = Path(ge=1)):
    # A video press runs a yt-dlp read (a worker and a child process for up to 45 s), so a caller
    # away from the PC takes a slot from the shared cap, as the pasted-link probe does.
    at_pc = is_at_pc(request)
    if not at_pc:
        # A site picture would replace the cover of a title others share, so away from the PC only
        # its maker (or an admin) may press it, as with media uploads.
        ownership_service.require_own_drama(request.state.principal, drama_id)
    with nullcontext() if at_pc else llm_slot(request, _SITE_COVER_BUSY):
        # The yt-dlp read of the stored link is what media.import_url guards, so away from the PC
        # without it only the page's own picture tag is read.
        outcome = await run_in_threadpool(
            cover_art_service.refresh_site_cover, drama_id,
            allow_video_read=at_pc or holds(request, "media.import_url"))
    return SiteCoverResult(drama_id=drama_id, outcome=outcome)


# sources.import as well: the read goes through the same site readers an import uses, which that
# right already covers from any device.
@router.post("/{drama_id}/source-progress", dependencies=[require_permission("lines.edit", "sources.import")],
             response_model=SourceProgressResult,
             summary="Fill a Manga or novel title's chapter count and publication status from its source link",
             responses=error_responses(404, 422, 429))
async def post_source_progress(request: Request, drama_id: int = Path(ge=1)):
    with nullcontext() if is_at_pc(request) else llm_slot(request, _SITE_COVER_BUSY):
        return await run_in_threadpool(source_progress_service.refresh, drama_id)


# Revalidated on every use (a new cover keeps the same address), answered with a 304
# when unchanged, so a Library visit no longer downloads every cover again.
_COVER_CACHE = "private, no-cache"


@router.get("/{drama_id}/cover", dependencies=[require_permission("library.read")],
            summary="The cover art image", responses={304: {"description": "Not modified"},
                                                      **error_responses(404)})
def get_cover(request: Request, drama_id: int = Path(ge=1),
              size: Literal["full", "thumb"] = Query(
                  "full", description="thumb: a small JPEG copy for lists")):
    path, media_type = cover_art_service.cover_file(drama_id)
    stat = None
    if size == "thumb":
        thumb, thumb_type = cover_art_service.cover_thumb(drama_id)
        # A cover replaced meanwhile removes the older thumb; the full cover still answers.
        try:
            stat, path, media_type = os.stat(thumb), thumb, thumb_type
        except FileNotFoundError:
            pass
    require_readable(path)
    resp = FileResponse(path, media_type=media_type, content_disposition_type="inline",
                        filename=f"cover_{drama_id}{os.path.splitext(path)[1]}",
                        stat_result=stat or os.stat(path),
                        headers={"Cache-Control": _COVER_CACHE,
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'none'; sandbox"})
    return or_not_modified(request, resp, _COVER_CACHE)


@router.delete("/{drama_id}", dependencies=[local_only()], response_model=DramaDeleteResult, response_model_exclude_none=True,
               summary="Permanently delete a drama (requires confirm=true and confirm_text=DELETE)",
               responses=error_responses(404, 409, 422))
def delete_drama(drama_id: int = Path(ge=1), confirm: bool = Query(False),
                 confirm_text: str = Query("")):
    return drama_service.delete_drama(drama_id, confirm=confirm, confirm_text=confirm_text)


@router.post("/{drama_id}/delete-mine", dependencies=[require_permission("lines.edit")],
             response_model=DramaDeleteResult, response_model_exclude_none=True,
             summary="Permanently delete a title you made, from any device (confirm=true and confirm_text=DELETE)",
             description="403 for a title made at the PC or by someone else; those are deleted at the PC.",
             responses=error_responses(403, 404, 409, 422))
def delete_own_drama(body: OwnTitleDelete, request: Request, drama_id: int = Path(ge=1)):
    return drama_service.delete_own_drama(request.state.principal, drama_id,
                                          confirm=body.confirm, confirm_text=body.confirm_text)


@router.get("/{drama_id}/restructure", dependencies=[local_only()], response_model=TitleRestructureInfo,
            summary="The title's chapters and the titles they could move to (PC only)",
            responses=error_responses(404, 422))
def get_restructure(request: Request, drama_id: int = Path(ge=1, le=2**31 - 1)):
    return title_restructure_service.list_chapters(drama_id, principal=request.state.principal)


@router.post("/{drama_id}/restructure/preview", dependencies=[local_only()],
             response_model=TitleRestructurePreview,
             summary="Preview merging this title or moving its chapters (writes nothing; PC only)",
             responses=error_responses(400, 404, 422))
def post_restructure_preview(payload: TitleRestructureRequest, request: Request,
                             drama_id: int = Path(ge=1, le=2**31 - 1)):
    return title_restructure_service.preview(
        drama_id, payload.target_id, payload.kind, chapter_ids=payload.chapter_ids,
        move_duplicates=payload.move_duplicates, principal=request.state.principal)


@router.post("/{drama_id}/restructure", dependencies=[local_only()],
             response_model=TitleRestructureResult,
             summary="Merge this title into another or move its chapters, as previewed (PC only)",
             responses=error_responses(400, 404, 409, 422))
def post_restructure(payload: TitleRestructureApplyRequest, request: Request,
                     drama_id: int = Path(ge=1, le=2**31 - 1)):
    return title_restructure_service.apply(
        drama_id, payload.target_id, payload.kind, chapter_ids=payload.chapter_ids,
        move_duplicates=payload.move_duplicates, fingerprint=payload.fingerprint,
        confirm=payload.confirm, principal=request.state.principal)


@router.post("/{drama_id}/chapters/reorder", dependencies=[local_only()],
             response_model=ComicChapterOrderResult,
             summary="Put a comic title's chapters in a new order (PC only)",
             responses=error_responses(404, 409, 422))
def post_chapters_reorder(payload: ComicChapterOrderRequest, request: Request,
                          drama_id: int = Path(ge=1, le=2**31 - 1)):
    return comic_chapter_edit_service.reorder(drama_id, payload.order,
                                              principal=request.state.principal)


@router.post("/{drama_id}/chapters/delete", dependencies=[local_only()],
             response_model=ComicChapterDeleteResult,
             summary="Delete single chapters of a comic title, keeping a saved copy (PC only)",
             responses=error_responses(404, 409, 422))
def post_chapters_delete(payload: ComicChapterDeleteRequest, request: Request,
                         drama_id: int = Path(ge=1, le=2**31 - 1)):
    return comic_chapter_edit_service.delete(drama_id, payload.chapter_ids, confirm=payload.confirm,
                                             principal=request.state.principal)


@router.get("/{drama_id}/next", dependencies=[require_permission("library.read")], response_model=NextEpisode,
            summary="The title after this one in its series, and whether it is translated yet",
            responses=error_responses(404))
def get_next_episode(request: Request, drama_id: int = Path(ge=1, lt=2**63)):
    return next_episode_service.get_next(request.state.principal, drama_id)


@router.post("/{drama_id}/next/prepare", dependencies=[require_permission("jobs.start")], response_model=NextEpisode,
             summary="Queue the next title's steps now, as the caller", responses=error_responses(403, 404, 409, 422))
def post_prepare_next_episode(request: Request, drama_id: int = Path(ge=1, lt=2**63)):
    return next_episode_service.prepare_next(request.state.principal, drama_id, holds_paid_engines(request),
                                             at_pc=is_at_pc(request))
