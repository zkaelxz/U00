"""
api/routers/usage_routes.py -- the private feature-use counter.

- `POST /api/usage/page` (`library.read`): the page the client just opened. Counted in memory only, merged
  into one total for everyone (no user, session, device or title is kept); an unknown name is dropped.
- `GET /api/diagnostics/usage` (`local_only()`): the aggregates for Diagnostics' Feature use pane. The counts
  describe the whole household's habits, so only the PC reads them.
"""

from fastapi import APIRouter, Response

from api.auth import local_only, require_permission
from api.schemas import UsageOverview, UsagePageRequest
from services import usage_counts_service

router = APIRouter(tags=["usage"])


@router.post("/api/usage/page", dependencies=[require_permission("library.read")], status_code=204,
             summary="Count one open of a page (kept only on this PC)")
def post_page(body: UsagePageRequest):
    usage_counts_service.record_page(body.page)
    return Response(status_code=204)


@router.get("/api/diagnostics/usage", dependencies=[local_only()], response_model=UsageOverview,
            summary="Which pages, jobs, AI features and settings are used (this PC only)")
def get_usage():
    return usage_counts_service.overview()
