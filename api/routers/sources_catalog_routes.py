"""
api/routers/sources_catalog_routes.py -- the Sources registry and status.
Prefix /api/sources. Deliberately a different file
name from source_routes.py, which is the Workspace Source stage
(/api/source/dramas/{id}/config).

Fixed-path routes (settings, profiles, tracked, notifications) are declared
before /{name} so they are never read as a source name.
"""

from typing import List

from fastapi import APIRouter, Path, Query, Request

from api.auth import is_local_request, local_only, principal_user_id, require_permission
from api.schemas import (SourceAttempt, SourceCacheClearRequest,
                         SourceCacheStats, SourceDetail, SourceExtensionOnly,
                         SourceExtensionOnlyRequest, SourceHealth, SourceNotification,
                         SourceProfileDomain, SourceProfileRollbackRequest,
                         SourceProfileVersion, SourcesSettings, SourcesSettingsUpdate,
                         SourcePaceRequest, SourcesJobStarted, SourceSummary, SourceToggle,
                         SourceChapterMatch, SourceChapterMatchRequest, SourceMigrateSearchRequest,
                         SourceMigration, SourceMoveDone, SourceMovePreview, SourceSavedMoveRequest,
                         SourceTrackedDramaRequest, SourceTrackedMoveRequest,
                         SourceTrackedAutoImportRequest, SourceTrackedSaveRequest, SourceTrackRequest,
                         TrackedSeries, error_responses)
from services import sources_migrate_search_service as migrate_search
from services import sources_move_service as moves
from services import sources_registry_service as svc
from services import sources_stage_check_service as stage_check
from services import sources_tracking_service as tracking

router = APIRouter(prefix="/api/sources", tags=["sources"])

_NAME = Path(min_length=1, max_length=60)


@router.get("", dependencies=[require_permission("library.read")], response_model=List[SourceSummary], summary="List every source adapter")
def list_sources():
    return svc.list_sources()


@router.get("/settings", dependencies=[require_permission("admin.settings")], response_model=SourcesSettings,
            summary="Source pacing/cache settings (numbers and enums; proxy is a bool only)")
def get_settings():
    return svc.get_settings()


@router.get("/profiles", dependencies=[require_permission("admin.settings")], response_model=List[SourceProfileDomain],
            summary="Saved per-domain extraction profiles (version summaries only)")
def list_profiles():
    return svc.list_profiles()


@router.get("/tracked", dependencies=[require_permission("library.read")], response_model=List[TrackedSeries], summary="Tracked series")
def list_tracked(request: Request):
    return svc.list_tracked(principal=request.state.principal)


@router.get("/notifications", dependencies=[require_permission("library.read")], response_model=List[SourceNotification],
            summary="New-chapter notifications")
def list_notifications(request: Request, include_dismissed: bool = False):
    return svc.list_notifications(include_dismissed, principal_user_id(request) or 0,
                                  principal=request.state.principal)


@router.get("/{name}", dependencies=[require_permission("library.read")], response_model=SourceDetail,
            summary="One source's capability record, health and recorded terms (information only)",
            responses=error_responses(404))
def get_source(name: str = _NAME):
    return svc.get_source(name)


_ERR = error_responses(404, 422)
_MOVE_ERR = error_responses(404, 409, 422)


# PC-only like every settings write: pacing, retries and concurrency decide
# how often this PC requests from each site (docs/remote-access-decision.md).
@router.post("/settings", dependencies=[local_only()], response_model=SourcesSettings,
             summary="Update whitelisted source settings (no proxy URL; pacing floor enforced)",
             responses=_ERR)
def post_settings(payload: SourcesSettingsUpdate):
    return svc.update_settings(payload.model_dump(exclude_unset=True))


# PC-only: it makes one outbound request, like the settings write next to it.
@router.post("/settings/rotating-site-follow", dependencies=[local_only()], response_model=SourcesSettings,
             summary="Look for the rotating extension-only site's new address (at most once a day)",
             responses=_ERR)
def post_follow_rotating_site():
    return svc.follow_rotating_site()


@router.post("/cache/clear", dependencies=[require_permission("admin.settings")], response_model=SourceCacheStats,
             summary="Clear the raw-content cache (needs confirm=true)", responses=_ERR)
def post_cache_clear(payload: SourceCacheClearRequest):
    return svc.clear_cache(payload.confirm)


@router.post("/tracked", dependencies=[require_permission("sources.import")], response_model=List[TrackedSeries],
             summary="Track or untrack one series (fetches nothing)", responses=_ERR)
def post_tracked(payload: SourceTrackRequest, request: Request):
    return svc.set_tracked(payload.source, payload.series_id, payload.tracked, payload.title,
                           payload.url, payload.drama_id, principal=request.state.principal)


@router.post("/tracked/drama", dependencies=[require_permission("sources.import")], response_model=List[TrackedSeries],
             summary="Which drama a tracked series auto-imports into (null = none; fetches nothing)",
             responses=_ERR)
def post_tracked_drama(payload: SourceTrackedDramaRequest, request: Request):
    return tracking.set_tracked_drama(payload.source, payload.series_id, payload.drama_id,
                                      principal=request.state.principal)


@router.post("/tracked/move/preview", dependencies=[require_permission("sources.import")],
             response_model=SourceMovePreview,
             summary="Which chapters of a tracked series match the open series on another source (fetches nothing)",
             responses=_MOVE_ERR)
def post_tracked_move_preview(payload: SourceTrackedMoveRequest, request: Request):
    return moves.preview_move(payload.source, payload.series_id, payload.new_source,
                              payload.new_series_id, principal=request.state.principal)


@router.post("/tracked/move", dependencies=[require_permission("sources.import")],
             response_model=SourceMoveDone,
             summary="Move a tracked series to the open series on another source, keeping the title's chapters and history",
             responses=_MOVE_ERR)
def post_tracked_move(payload: SourceTrackedMoveRequest, request: Request):
    return moves.move_tracked(payload.source, payload.series_id, payload.new_source, payload.new_series_id,
                              principal=request.state.principal, mark_new_seen=payload.mark_new_seen)


@router.get("/tracked/migrations", dependencies=[require_permission("library.read")],
            response_model=List[SourceMigration], summary="Series moved to another source, newest first")
def list_tracked_migrations(request: Request):
    return moves.list_migrations(principal=request.state.principal)


@router.post("/tracked/migrations/{migration_id}/undo", dependencies=[require_permission("sources.import")],
             response_model=List[TrackedSeries],
             summary="Undo a move: the old series is tracked again as it was (409 when it can't be)",
             responses=_MOVE_ERR)
def post_undo_migration(request: Request, migration_id: int = Path(ge=1)):
    return moves.undo_move(migration_id, principal=request.state.principal)


@router.post("/saved/move/preview", dependencies=[require_permission("sources.import")],
             response_model=SourceMovePreview,
             summary="Which chapters of a saved series match the open series on a source (fetches nothing)",
             responses=_MOVE_ERR)
def post_saved_move_preview(payload: SourceSavedMoveRequest, request: Request):
    return moves.preview_saved_move(payload.source_dir, payload.series_dir, payload.new_source,
                                    payload.new_series_id, principal=request.state.principal)


@router.post("/saved/move", dependencies=[require_permission("sources.import")],
             response_model=SourceMoveDone,
             summary="Save the open series' chapters into an existing saved folder from now on (downloads nothing)",
             responses=_MOVE_ERR)
def post_saved_move(payload: SourceSavedMoveRequest, request: Request):
    return moves.move_saved(payload.source_dir, payload.series_dir, payload.new_source,
                            payload.new_series_id, principal=request.state.principal)


@router.post("/tracked/migrate/search", dependencies=[require_permission("sources.import")],
             response_model=SourcesJobStarted,
             summary="Job: find a tracked or saved series on the other sources, best match first (409 if one is running)",
             responses=error_responses(400, 404, 409, 422))
def post_migrate_search(payload: SourceMigrateSearchRequest, request: Request):
    return migrate_search.start_migrate_search(payload.kind, payload.source, payload.series_id, payload.query,
                                               payload.sources, principal=request.state.principal)


@router.post("/chapters/match", dependencies=[require_permission("library.read")], response_model=SourceChapterMatch,
             summary="Pair two lists of chapter titles by chapter number (stores and fetches nothing)",
             responses=error_responses(422, 429))
def post_chapter_match(payload: SourceChapterMatchRequest, request: Request):
    return moves.match_titles(payload.old, payload.new, principal=request.state.principal)


@router.post("/tracked/save-cbz", dependencies=[require_permission("sources.import")],
             response_model=List[TrackedSeries],
             summary="Whether a tracked comic series' new chapters are saved as CBZ files",
             responses=_ERR)
def post_tracked_save(payload: SourceTrackedSaveRequest, request: Request):
    return tracking.set_tracked_save(payload.source, payload.series_id, payload.save_cbz,
                                     principal=request.state.principal)


@router.post("/tracked/auto-import", dependencies=[require_permission("sources.import")],
             response_model=List[TrackedSeries],
             summary="Whether one tracked series imports its new chapters automatically (null = follow the global switch)",
             responses=_ERR)
def post_tracked_auto_import(payload: SourceTrackedAutoImportRequest, request: Request):
    return tracking.set_tracked_auto_import(payload.source, payload.series_id, payload.auto_import,
                                            principal=request.state.principal)


@router.post("/check-now", dependencies=[require_permission("sources.import")], response_model=SourcesJobStarted,
             summary="Job: check every tracked series for new chapters now (409 if one is running)",
             responses=error_responses(404, 422, 409))
def post_check_now(request: Request):
    return tracking.start_check_now(local=is_local_request(request), principal=request.state.principal)


@router.post("/notifications/{notification_id}/dismiss", dependencies=[require_permission("sources.import")], response_model=SourceNotification,
             summary="Dismiss one new-chapter notification", responses=_ERR)
def post_dismiss(request: Request, notification_id: int = Path(ge=1)):
    return svc.dismiss_notification(notification_id, principal_user_id(request) or 0,
                                    principal=request.state.principal)


@router.post("/notifications/{notification_id}/restore", dependencies=[require_permission("sources.import")], response_model=SourceNotification,
             summary="Undo dismissing one new-chapter notification", responses=_ERR)
def post_restore(request: Request, notification_id: int = Path(ge=1)):
    return svc.restore_notification(notification_id, principal_user_id(request) or 0,
                                    principal=request.state.principal)


@router.post("/profiles/{domain}/{kind}/rollback", dependencies=[require_permission("admin.settings")], response_model=List[SourceProfileVersion],
             summary="Make an earlier saved profile version active again", responses=_ERR)
def post_profile_rollback(payload: SourceProfileRollbackRequest,
                          domain: str = Path(min_length=1, max_length=200),
                          kind: str = Path(min_length=1, max_length=40)):
    return svc.rollback_profile(domain, kind, payload.version)


@router.post("/{name}/enabled", dependencies=[require_permission("admin.settings")], response_model=SourceSummary,
             summary="Switch one source on or off", responses=_ERR)
def post_enabled(payload: SourceToggle, name: str = _NAME):
    return svc.set_source_enabled(name, payload.enabled)


@router.post("/{name}/adult", dependencies=[require_permission("admin.settings")], response_model=SourceSummary,
             summary="Adult-flagged works toggle (only sources that support it)",
             responses=error_responses(404, 422, 400))
def post_adult(payload: SourceToggle, name: str = _NAME):
    return svc.set_adult_enabled(name, payload.enabled)


@router.post("/{name}/watermark", dependencies=[require_permission("admin.settings")],
             response_model=SourceSummary,
             summary="Whether this source's saved chapters get the site watermark removed where one is proven (on by default)",
             responses=_ERR)
def post_watermark(payload: SourceToggle, name: str = _NAME):
    return svc.set_watermark_auto(name, payload.enabled)


@router.post("/{name}/pace", dependencies=[local_only()], response_model=SourceSummary,
             summary="How careful requests to one source are (fast only where the source allows it)",
             responses=_ERR)
def post_pace(payload: SourcePaceRequest, name: str = _NAME):
    return svc.set_source_pace(name, payload.pace)


@router.post("/{name}/extension-only", dependencies=[require_permission("admin.settings")],
             response_model=SourceExtensionOnly,
             summary="Mark or unmark a source as working only through the browser extension",
             responses=_ERR)
def post_extension_only(payload: SourceExtensionOnlyRequest, request: Request, name: str = _NAME):
    return svc.set_extension_only(name, payload.extension_only, payload.note,
                                  principal=request.state.principal)


@router.post("/{name}/health/reset", dependencies=[require_permission("admin.settings")], response_model=SourceHealth,
             summary="Clear a source's backoff window (an explicit user action)", responses=_ERR)
def post_health_reset(name: str = _NAME):
    return svc.reset_health(name)


@router.post("/{name}/health/check", dependencies=[require_permission("admin.settings")], response_model=SourcesJobStarted,
             summary="Job: try each stage of a source with at most one paced request, never a browser (409 if one is running)",
             responses=error_responses(400, 404, 409, 422, 503))
def post_health_check(request: Request, name: str = _NAME):
    return stage_check.start_stage_check(name, principal=request.state.principal)


@router.get("/{name}/attempts", dependencies=[require_permission("admin.settings")], response_model=List[SourceAttempt],
            summary="Recent access attempts (URLs without query strings, text scrubbed)",
            responses=error_responses(404))
def list_attempts(name: str = _NAME, limit: int = Query(20, ge=1, le=100)):
    return svc.list_attempts(name, limit)
