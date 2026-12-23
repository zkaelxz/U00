"""
api/routers/comic_routes.py -- the comic viewer's read API. Shares the
/api/scanlate prefix with scanlate_routes.py. Thin over
services/comic_view_service.py:

- GET  /dramas/{id}/pages                        library.read
- GET/HEAD /dramas/{id}/pages/{pid}/image        media.stream
- GET  /dramas/{id}/pages/{pid}/regions          lines.read
- GET  /dramas/{id}/pages/{pid}/panels           media.stream
- GET  /dramas/{id}/progress                     library.read
- POST /dramas/{id}/progress                     lines.edit
- GET  /dramas/{id}/view-prefs                   library.read
- POST /dramas/{id}/view-prefs                   lines.edit
- POST /dramas/{id}/pages/visibility             lines.edit
- POST /dramas/{id}/pages/start-chapter          lines.edit
- GET  /dramas/{id}/source-chapters              library.read

Images go through Starlette's FileResponse (Range, HEAD, ETag,
Last-Modified); api.conditional_get adds the If-None-Match 304 that
FileResponse does not do. Content type comes from the file's magic bytes, the
download name is generic, and every refusal is one generic 404.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import FileResponse

from api.auth import principal_user_id, require_permission
from api.conditional_get import or_not_modified
from api.schemas import (ComicChapterMarks, ComicChapterMarksRequest, ComicPageList, ComicPagePanels, ComicPageRegions, ComicProgress, ComicProgressRequest, ComicSourceChapters,
                              ComicResliceRequest, ComicResliceResult, ComicStartChapterRequest, ComicStartChapterResult,
                              ComicViewPrefs, ComicViewPrefsView, ComicVisibilityRequest, ComicVisibilityResult,
                              ComicCoverRequest, ComicCoverResult)
from api.schemas import error_responses
from services import (comic_chapters_service, comic_panels_service, comic_reader_copy_service, comic_source_chapters_service,
                      comic_view_service, webtoon_reslice_service)

router = APIRouter(prefix="/api/scanlate", tags=["comic"])

_ERRS = error_responses(404, 422)
_CACHE = "private, no-cache"
_EXT = {"image/png": "png", "image/jpeg": "jpg"}


@router.get("/dramas/{drama_id}/pages", dependencies=[require_permission("library.read")],
            response_model=ComicPageList,
            summary="A drama's page list for the comic viewer (no paths or file names)",
            responses=_ERRS)
def get_pages(request: Request, drama_id: int = Path(ge=1)):
    return comic_view_service.list_pages(drama_id, user_id=principal_user_id(request) or 0)


_STREAM = [require_permission("media.stream")]


@router.head("/dramas/{drama_id}/pages/{page_id}/image", dependencies=_STREAM,
             include_in_schema=False)
@router.get("/dramas/{drama_id}/pages/{page_id}/image", dependencies=_STREAM,
            summary="One page image (original or typeset), content type from its magic bytes",
            responses={200: {"content": {"image/png": {}, "image/jpeg": {}}},
                       304: {"description": "Not modified"}, **_ERRS})
def get_page_image(request: Request, drama_id: int = Path(ge=1), page_id: int = Path(ge=1),
                   variant: Literal["original", "rendered"] = Query("original"),
                   size: Literal["full", "reader", "low"] = Query(
                       "full", description="reader: a smaller JPEG copy of the same page for the viewer; "
                                           "low: a narrower, more compressed one for mobile data")):
    found = comic_view_service.resolve_page_image(drama_id, page_id, variant)
    if size != "full":
        found = comic_reader_copy_service.reader_copy(drama_id, found, low=size == "low")
    name = f"page_{found['ordinal']}.{_EXT[found['content_type']]}"
    resp = FileResponse(found["path"], media_type=found["content_type"], filename=name,
                        content_disposition_type="inline", stat_result=found["stat"],
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": _CACHE})
    return or_not_modified(request, resp, _CACHE)


@router.get("/dramas/{drama_id}/pages/{page_id}/regions",
            dependencies=[require_permission("lines.read")], response_model=ComicPageRegions,
            summary="A page's visible text regions in reading order (skipped and SFX dropped)",
            responses=_ERRS)
def get_page_regions(drama_id: int = Path(ge=1), page_id: int = Path(ge=1)):
    return comic_view_service.get_page_regions(drama_id, page_id)


# Panels come from the picture, so they need what the picture needs.
@router.get("/dramas/{drama_id}/pages/{page_id}/panels", dependencies=_STREAM,
            response_model=ComicPagePanels,
            summary="A page's panels in reading order, as fractions of the page (empty: show the whole page)",
            responses=_ERRS)
def get_page_panels(drama_id: int = Path(ge=1), page_id: int = Path(ge=1),
                    rtl: Optional[bool] = Query(None, description="Read rows from the right; "
                                                                  "left out, the title's language decides")):
    return comic_panels_service.page_panels(drama_id, page_id, right_to_left=rtl)


@router.get("/dramas/{drama_id}/progress", dependencies=[require_permission("library.read")],
            response_model=ComicProgress, summary="The comic resume page", responses=_ERRS)
def get_progress(request: Request, drama_id: int = Path(ge=1)):
    return comic_view_service.get_progress(drama_id, user_id=principal_user_id(request) or 0)


@router.post("/dramas/{drama_id}/progress", dependencies=[require_permission("lines.edit")],
             response_model=ComicProgress,
             summary="Record the page being read (last_page and percent only)", responses=_ERRS)
def post_progress(body: ComicProgressRequest, request: Request, drama_id: int = Path(ge=1)):
    return comic_view_service.save_progress(drama_id, body.page, user_id=principal_user_id(request) or 0,
                                            at_ms=body.server_at_ms())


@router.get("/dramas/{drama_id}/view-prefs", dependencies=[require_permission("library.read")],
            response_model=ComicViewPrefsView, summary="How this title was last shown in the viewer",
            responses=_ERRS)
def get_view_prefs(request: Request, drama_id: int = Path(ge=1)):
    return comic_view_service.get_view_prefs(drama_id, user_id=principal_user_id(request) or 0)


@router.post("/dramas/{drama_id}/view-prefs", dependencies=[require_permission("lines.edit")],
             response_model=ComicViewPrefs, summary="Remember how this title is shown in the viewer",
             responses=_ERRS)
def post_view_prefs(body: ComicViewPrefs, request: Request, drama_id: int = Path(ge=1)):
    return comic_view_service.save_view_prefs(drama_id, body.model_dump(), user_id=principal_user_id(request) or 0)


@router.post("/dramas/{drama_id}/pages/visibility", dependencies=[require_permission("lines.edit")],
             response_model=ComicVisibilityResult,
             summary="Hide or restore pages that are not part of the story (credits, promos)",
             responses=_ERRS)
def post_visibility(body: ComicVisibilityRequest, drama_id: int = Path(ge=1)):
    return comic_chapters_service.set_visibility(
        drama_id, body.hidden, page_ids=body.page_ids, chapter_id=body.chapter_id,
        edge=body.edge, count=body.count)


@router.post("/dramas/{drama_id}/pages/covers", dependencies=[require_permission("lines.edit")],
             response_model=ComicCoverResult,
             summary="Mark or unmark cover pages that automatic runs leave as drawn",
             responses=_ERRS)
def post_covers(body: ComicCoverRequest, drama_id: int = Path(ge=1)):
    return comic_chapters_service.set_covers(drama_id, body.page_ids, body.cover)


@router.post("/dramas/{drama_id}/pages/start-chapter", dependencies=[require_permission("lines.edit")],
             response_model=ComicStartChapterResult,
             summary="Start a new chapter at a page (for pages saved before chapters were recorded)",
             responses=error_responses(404, 409, 422))
def post_start_chapter(body: ComicStartChapterRequest, drama_id: int = Path(ge=1)):
    return comic_chapters_service.start_chapter(drama_id, body.page_id, body.title)


@router.post("/dramas/{drama_id}/pages/reslice", dependencies=[require_permission("lines.edit")],
             response_model=ComicResliceResult,
             summary="Re-cut pages a site sliced through a drawing, cutting only in gutters",
             responses=error_responses(404, 409, 422))
def post_reslice(body: ComicResliceRequest, drama_id: int = Path(ge=1)):
    return webtoon_reslice_service.reslice(drama_id, body.chapter_id, body.confirm)


# lines.edit, as saving the resume page is: both record where a reader is in a title.
@router.post("/dramas/{drama_id}/chapters/marks", dependencies=[require_permission("lines.edit")],
             response_model=ComicChapterMarks,
             summary="Mark chapters read or unread, or bookmark them",
             responses=error_responses(404, 422))
def post_chapter_marks(body: ComicChapterMarksRequest, request: Request, drama_id: int = Path(ge=1)):
    return comic_chapters_service.set_marks(drama_id, body.chapter_ids, read=body.read, bookmarked=body.bookmarked,
                                            user_id=principal_user_id(request) or 0)


@router.get("/dramas/{drama_id}/source-chapters", dependencies=[require_permission("library.read")],
            response_model=ComicSourceChapters,
            summary="The chapters a comic's source has (from the site, or the extension's saved links)",
            responses=error_responses(404, 422, 503))
def get_source_chapters(request: Request, drama_id: int = Path(ge=1)):
    return comic_source_chapters_service.list_source_chapters(drama_id, principal=request.state.principal)
