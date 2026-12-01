"""
api/routers/sources_search_routes.py -- Sources search and series/chapter
listing. Thin: see services/sources_search_service.py.

Same /api/sources prefix as sources_catalog_routes.py; the paths here have
a different shape from its /{name}, /{name}/<action> routes, so neither
shadows the other. Both starts are paced background jobs; poll
GET /jobs/{job_id}/result, cancel with POST /api/jobs/{job_id}/cancel.

The search, series and cover routes are `library.read` (the remote-access
decision's "read and search allowed"): they write nothing the person keeps.
chapter-pages is `library.read` too (it lists, like series); page-image is
`media.stream`, as comic page pictures are, because it makes the PC download
and keep a chapter's pictures.
Importing chapters is `sources.import`, in
sources_import_routes.py. The result route also serves the check-now job
and, only to a request from this PC, the sign-in and tier-test jobs
(sources_local_routes.py).
"""

import os

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import FileResponse

from api.auth import is_local_request, principal_user_id, require_permission
from api.schemas import (SourcesBrowseRequest, SourcesChapterPages, SourcesJobResult, SourcesJobStarted,
                         SourcesSearchRequest, SourcesSeriesRequest, error_responses)
from api.conditional_get import or_not_modified
from lib.errors import NotFoundError
from services import sources_cover_service, sources_reader_service, sources_search_service as svc

router = APIRouter(prefix="/api/sources", tags=["sources"])

_ERRS = error_responses(400, 404, 409, 422, 503)


@router.post("/search", dependencies=[require_permission("library.read")],
             response_model=SourcesJobStarted,
             summary="Job: search the enabled sources (409 if one is running)", responses=_ERRS)
def post_search(body: SourcesSearchRequest):
    return svc.start_search(body.query, body.sources)


@router.post("/{name}/browse", dependencies=[require_permission("library.read")],
             response_model=SourcesJobStarted,
             summary="Job: one page of a source's Popular or Latest list (409 if one is running)", responses=_ERRS)
def post_browse(body: SourcesBrowseRequest, name: str = Path(min_length=1, max_length=60)):
    return svc.start_browse(name, body.kind, body.page, body.filters)


@router.post("/{name}/series", dependencies=[require_permission("library.read")],
             response_model=SourcesJobStarted,
             summary="Job: one series' info and chapter list from a source", responses=_ERRS)
def post_series(request: Request, body: SourcesSeriesRequest,
                name: str = Path(min_length=1, max_length=60)):
    return svc.start_series(name, body.series_id, local=is_local_request(request))


@router.get("/jobs/{job_id}/result", dependencies=[require_permission("library.read")],
            response_model=SourcesJobResult,
            summary="A Sources job's status and result (this process only; idle when it has not run)",
            responses=_ERRS)
def get_job_result(request: Request, job_id: str = Path(min_length=1, max_length=100)):
    # Sign-in and tier-test jobs (PC-only) answer 404 to other devices.
    return svc.get_job_result(job_id, local=is_local_request(request),
                              principal=request.state.principal)


@router.get("/{name}/cover", dependencies=[require_permission("library.read")],
            summary="A search result's cover picture, kept on the PC (fetched on first use at the site's pace)",
            responses={304: {"description": "Not modified"}, **error_responses(404)})
def get_search_cover(request: Request, name: str = Path(min_length=1, max_length=60),
                     series_id: str = Query(min_length=1, max_length=300)):
    path, media_type = sources_cover_service.cover_file(
        sources_cover_service.owner_key(principal_user_id(request)), name, series_id)
    cache = "private, max-age=86400"
    try:
        stat = os.stat(path)
    except FileNotFoundError:  # trimmed to make room just now
        raise NotFoundError("No cover.") from None
    resp = FileResponse(path, media_type=media_type, content_disposition_type="inline",
                        stat_result=stat,
                        headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'none'; sandbox"})
    return or_not_modified(request, resp, cache)


@router.get("/{name}/chapter-pages", dependencies=[require_permission("library.read")],
            response_model=SourcesChapterPages,
            summary="How many pages a chapter has, for reading it in the app without importing it",
            responses=_ERRS)
def get_chapter_pages(request: Request, name: str = Path(min_length=1, max_length=60),
                      series_id: str = Query(min_length=1, max_length=300),
                      chapter_id: str = Query(min_length=1, max_length=300)):
    owner = sources_cover_service.owner_key(principal_user_id(request))
    return {"page_count": sources_reader_service.chapter_pages(owner, name, series_id, chapter_id)}


@router.get("/{name}/page-image", dependencies=[require_permission("media.stream")],
            summary="One page of a chapter opened with chapter-pages, kept on the PC (fetched on first use at the reader's pace)",
            responses=error_responses(400, 404, 409, 422, 503))
def get_page_image(request: Request, name: str = Path(min_length=1, max_length=60),
                   series_id: str = Query(min_length=1, max_length=300),
                   chapter_id: str = Query(min_length=1, max_length=300),
                   index: int = Query(ge=0, lt=sources_reader_service.MAX_PAGES_PER_CHAPTER)):
    owner = sources_cover_service.owner_key(principal_user_id(request))
    path, media_type = sources_reader_service.page_file(owner, name, series_id, chapter_id, index)
    try:
        stat = os.stat(path)
    except FileNotFoundError:  # trimmed to make room just now
        raise NotFoundError("No such page.") from None
    return FileResponse(path, media_type=media_type, content_disposition_type="inline", stat_result=stat,
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'none'; sandbox"})
