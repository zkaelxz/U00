"""
api/server.py -- the FastAPI application: Baihe's HTTP API.

It serves the React app and the JSON routes over the `services/` layer, and
reads the same `library/` folder as the `python -m api` admin commands (the
two never call each other over HTTP).

Run it with `python -m api` (reads `BAIHE_API_*`, see
`api/api_config.py`). With `BAIHE_API_AUTH=off` (the default) every
non-loopback request is refused (`api.auth.LoopbackOnlyGate`), whatever
address uvicorn was told to bind. Interactive API docs are served at
`/api/docs` and the OpenAPI schema at `/api/openapi.json` with auth off
only.

`create_app(listener="household")` builds the second, household app that
`python -m api` serves on `BAIHE_API_HOUSEHOLD_PORT` in the same process
(see `api/api_config.py`): sign-in on, no background services, no docs,
never "the PC", only the `BAIHE_PUBLIC_URL` host, security headers on
every reply (`api.auth.HouseholdGate`).
"""

# Must run before any other app import (see portable.py's docstring).
import portable
portable.activate_portable_mode()
import app_tools
app_tools.activate()

import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

import env_reader
from api.api_config import ApiSettings, check_bind_safety, household_settings, load_settings
from api.auth import (ActingPrincipalMiddleware, EarlyAuthGate, HouseholdGate,
                      LocalOnlyCrossSiteGate, LoopbackOnlyGate, local_only_matchers,
                      public_api_paths)
from api.device_token_paths import device_token_paths
from api.error_handlers import install_error_handlers
from api.json_body_cap import JsonBodyCapGate, multipart_matchers
from api.remote_uploads import RemoteUploadGate, member_upload_matchers, upload_matchers
from api.routers import (
    admin_users_routes,
    android_app_routes,
    artifact_routes,
    developer_mode_routes,
    asr_options_routes,
    auth_routes,
    backup_routes,
    benchmark_routes,
    blocked_retry_routes,
    bug_report_routes,
    characters_routes,
    comic_routes,
    delete_routes,
    device_token_routes,
    member_key_routes,
    diagnostics_browser_routes, diagnostics_ffmpeg_routes,
    diagnostics_voice_engine_routes, voices_routes,
    diagnostics_gaps_routes,
    disk_usage_routes,
    diagnostics_installs_routes,
    pending_install_routes,
    diagnostics_routes,
    setup_routes,
    real_model_check_routes,
    diarization_routes,
    source_suspect_routes,
    misheard_routes,
    timing_check_routes,
    drama_routes,
    events_routes,
    watch_party_routes,
    listen_routes,
    engine_routing_routes,
    stronger_engine_routes,
    export_routes,
    extension_bridge_routes,
    extension_comic_options_routes,
    extension_routes,
    glossary_routes,
    language_pack_routes,
    job_stage_routes,
    activity_routes,
    usage_routes,
    cast_routes,
    jellyfin_routes,
    jobs_routes,
    queue_routes,
    quick_video_routes,
    library_admin_routes,
    library_routes,
    link_details_routes,
    line_ai_routes,
    lines_routes,
    live_follow_routes,
    live_routes,
    media_routes,
    metadata_research_routes,
    metadata_routes,
    model_reeval_routes,
    model_registry_routes,
    narration_routes,
    notification_center_routes,
    notification_routes,
    novel_files_routes,
    novel_routes,
    reader_routes,
    help_routes,
    resource_alert_routes,
    restructure_routes,
    saved_comics_routes,
    scanlate_routes,
    review_extras_routes,
    review_jobs_routes,
    review_lines_routes,
    review_records_routes,
    series_people_routes,
    series_routes,
    inbox_routes,
    shared_glossary_routes,
    loaded_models_routes,
    settings_routes,
    sharing_routes,
    phone_recipes_routes,
    phone_sites_routes,
    phone_setup_routes,
    phone_sync_routes,
    source_domains_routes,
    source_routes,
    source_update_routes,
    content_pack_routes,
    sources_catalog_routes,
    sources_extraction_routes,
    sources_import_routes,
    sources_local_routes,
    sources_search_routes,
    sources_tools_routes,
    subtitle_import_routes,
    system_routes,
    transcribe_routes,
    translate_routes,
    three_run_routes, private_pages_routes,
    translate_run_routes,
    translation_version_routes,
    spend_history_routes,
    update_routes,
    usage_recost_routes,
    vdb_names_routes,
    voice_bank_audio_routes,
    voice_clone_routes,
    web_search_routes,
    workflow_routes,
)
from api.schemas import API_VERSION
from api.static_frontend import install_frontend
from lib import features
from services import auth_service
# Imported for its side effect: it registers the monthly-cap check that
# engine_backends.paid_calls applies to paid calls made outside a job.
from services import paid_job_service  # noqa: F401


def _startup_sweeps() -> list:
    """The clean-ups the server runs once at start; each failure is logged and skipped. Returns the job
    records a previous run left cut off."""
    from jobs import gpu_slots
    from services import jobs_service, usage_counts_service
    log = logging.getLogger(__name__)
    # First: the older app folder that still holds the faces is pruned at the next update.
    try:
        from scanlate import scanlate_fonts
        scanlate_fonts.adopt_older_fonts_at_startup()
    except Exception:
        log.warning("Carrying the comic lettering faces over failed", exc_info=True)
    cut_off = []
    try:
        cut_off = jobs_service.sweep_at_startup()
    except Exception:
        log.warning("Stale job-record sweep failed", exc_info=True)
    try:
        gpu_slots.reap()
    except Exception:
        log.warning("Orphaned GPU slot release failed", exc_info=True)
    try:
        env_reader.remove_cut_off_saves(env_reader.default_env_path())
    except Exception:
        log.warning("Clearing half-written copies of .env failed", exc_info=True)
    try:
        auth_service.sweep_stale_sessions()
    except Exception:
        log.warning("Stale session sweep failed", exc_info=True)
    try:
        auth_service.prune_audit_log()
    except Exception:
        log.warning("Activity log pruning failed", exc_info=True)
    usage_counts_service.prune()
    return cut_off


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Starts the background pieces (chapter-check
    scheduler, extension endpoint when enabled, the GPU-queue re-check),
    only when `settings.background_services` is on -- never in tests.
    Idempotent. The GPU-queue re-check is stopped at shutdown, any
    running lightnovel-crawler import is cancelled and its program killed,
    and job records left running by a dead process are closed, as
    are stale sign-in sessions (expired, idle or of a deactivated user),
    and chapter moves a hard kill stopped are finished or undone;
    the exit flush of this server's own job rows is registered here, not
    at import, so tests and GPU workers never run it.
    The household listener's app does none of this, at start or stop: it
    shares the process with the admin listener, whose lifespan owns it."""
    if getattr(app.state.settings, "is_household", False):
        yield
        return
    from engine_backends import echo
    from services import developer_mode_service, lncrawl_service
    echo.set_enabled(developer_mode_service.developer_mode_enabled())
    from services import page_server
    page_server.set_app_port(app.state.settings.port)
    from services import usage_counts_service
    # Dev mode (uvicorn reload) has no clean shutdown, so the exit hook is what saves the last minute of counts.
    usage_counts_service.register_exit_flush()
    try:
        from services import sources_registry_service
        sources_registry_service.move_proxy_signin_to_env()
    except Exception:
        logging.getLogger(__name__).warning("The source proxy's sign-in was not moved to .env",
                                            exc_info=True)
    if not getattr(app.state.settings, "background_services", False):
        try:
            yield
        finally:
            lncrawl_service.shutdown()
            usage_counts_service.flush()
        return
    from jobs import job_store
    job_store.register_exit_flush()
    import applog
    applog.enable_crash_dump("app")
    # An app-only update leaves the install manifest on the old version until its first start has passed.
    running = portable.app_update_version() or portable.installed_app_version() or portable.SOURCE_VERSION
    applog.get_logger().info(f"Baihe {running} started, pid {os.getpid()}")
    started_at = time.time()
    # Before anything below writes: followed series, the watch folder and the extension
    # save things with no window open, which a step back would take out again.
    import db
    db.confirm_upgrade(tries=5)
    cut_off = _startup_sweeps()
    from services import cover_backfill_service
    cover_backfill_service.start_backfill_once()
    from services import novel_chapter_move_service
    try:
        novel_chapter_move_service.recover_interrupted_moves()
    except Exception:
        logging.getLogger(__name__).warning("Interrupted chapter move check failed", exc_info=True)
    from api.background import (start_background_services, start_gpu_queue_poller,
                                start_keep_awake, start_reeval_scheduler,
                                start_remote_health_monitor, start_resource_monitor, start_usage_flusher,
                                stop_usage_flusher, stop_gpu_queue_poller, stop_keep_awake, stop_reeval_scheduler,
                                stop_remote_health_monitor, stop_resource_monitor)
    # First, so fetches made by the services below wait for the home's
    # own addresses (url_guard) instead of going out before they are known.
    start_remote_health_monitor(app.state.settings)
    start_background_services(app.state.settings.features_off)
    start_gpu_queue_poller()
    start_reeval_scheduler()
    start_resource_monitor(app.state.settings)
    start_keep_awake(app.state.settings)
    start_usage_flusher()
    from services import live_follow_poller, notification_service, queue_service
    queue_service.start_runner()
    try:
        stopped = queue_service.interrupted_since(started_at)
        # A running queue item's job was cut off too; it is told once, as the queue item.
        queued_jobs = {job_id for job_id in stopped if job_id}
        notification_service.notify_restart(
            [rec for rec in cut_off if rec.get("job_id") not in queued_jobs], len(stopped))
    except Exception:
        logging.getLogger(__name__).warning("Restart notice failed", exc_info=True)
    try:
        live_follow_poller.start_if_needed()
    except Exception:
        logging.getLogger(__name__).warning("Followed-channel checks did not start", exc_info=True)
    try:
        yield
    finally:
        live_follow_poller.stop()
        queue_service.stop_runner()
        stop_gpu_queue_poller()
        lncrawl_service.shutdown()

        stop_reeval_scheduler()
        stop_remote_health_monitor()
        stop_resource_monitor()
        stop_keep_awake()
        stop_usage_flusher()


_ROUTER_MODULES = (
    system_routes, update_routes, content_pack_routes, source_update_routes, library_routes, reader_routes, help_routes, diagnostics_routes, setup_routes,
    jobs_routes, queue_routes, quick_video_routes, events_routes, watch_party_routes, job_stage_routes, activity_routes, usage_routes, loaded_models_routes,
    settings_routes, translate_routes, export_routes, diarization_routes, source_suspect_routes, misheard_routes,
    timing_check_routes, source_routes, transcribe_routes, subtitle_import_routes, listen_routes,
    drama_routes, translate_run_routes, characters_routes, glossary_routes, language_pack_routes,
    vdb_names_routes, review_lines_routes, review_records_routes, lines_routes, artifact_routes,
    media_routes, cast_routes, link_details_routes, narration_routes, metadata_routes, metadata_research_routes,
    jellyfin_routes, novel_routes, review_jobs_routes, review_extras_routes, line_ai_routes,
    restructure_routes, web_search_routes, phone_sites_routes, phone_setup_routes, phone_recipes_routes, phone_sync_routes, sources_catalog_routes,
    source_domains_routes, workflow_routes, live_routes, live_follow_routes,
    sources_search_routes, sources_import_routes, saved_comics_routes, sources_extraction_routes,
    sources_local_routes, diagnostics_gaps_routes, extension_routes, extension_bridge_routes, extension_comic_options_routes,
    library_admin_routes,
    backup_routes, disk_usage_routes, delete_routes, translation_version_routes,
    blocked_retry_routes, notification_routes, notification_center_routes, resource_alert_routes, asr_options_routes,
    usage_recost_routes, spend_history_routes, comic_routes, scanlate_routes, engine_routing_routes,
    stronger_engine_routes, series_people_routes, series_routes, inbox_routes, shared_glossary_routes,
    auth_routes, admin_users_routes,
    device_token_routes, member_key_routes, voice_clone_routes, bug_report_routes,
    novel_files_routes, benchmark_routes, model_registry_routes, model_reeval_routes,
    diagnostics_installs_routes, pending_install_routes, diagnostics_browser_routes, diagnostics_ffmpeg_routes,
    diagnostics_voice_engine_routes, voices_routes,
    real_model_check_routes, voice_bank_audio_routes, sources_tools_routes, developer_mode_routes,
    sharing_routes, android_app_routes, three_run_routes, private_pages_routes,
)


# Routers a feature switch takes out when it is off (lib/features.py). Anything
# the other areas call into stays mounted so an off switch never breaks them:
# sources_tools_routes holds the novel URL import, and the comic source-chapter routes live with the comic routes.
_FEATURE_ROUTERS = {
    "jellyfin": (jellyfin_routes,),
    "sources": (sources_catalog_routes, phone_sites_routes, phone_setup_routes, phone_recipes_routes, phone_sync_routes, source_domains_routes, sources_search_routes,
                sources_import_routes, sources_extraction_routes, sources_local_routes),
    "extension": (extension_routes, extension_bridge_routes, extension_comic_options_routes),
}


def _active_router_modules(features_off) -> tuple:
    off = {m for name in features_off for m in _FEATURE_ROUTERS[name]}
    return tuple(m for m in _ROUTER_MODULES if m not in off)


# Phones on the LAN reach the app directly, not through Caddy (which does its
# own `encode` for remote traffic), so JSON, HTML and JS go out uncompressed
# unless the app does it. Starlette's default skip list already covers SSE,
# images, audio, video and 206 range replies; these are the downloads and
# the NDJSON stream it doesn't know are already compressed or need to flush
# line by line. Level 5 because the built JS is compressed on every request.
_GZIP_MIN_BYTES = 1024
_GZIP_LEVEL = 5
_GZIP_SKIP_TYPES = (*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/octet-stream",
                    "application/x-ndjson", "application/epub+zip",
                    "application/vnd.android.package-archive")


class _ConfirmUpgradeOnFirstAnswer:
    """Ends the chance of an automatic step back to the pre-upgrade library
    copy just before the first answer goes out (normally /api/health, to
    the launcher): from then on somebody may be working in this library. Any
    answer counts, since a copy started without the launcher may never be
    asked for its health."""

    def __init__(self, app):
        self.app = app
        self.confirmed = False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.confirmed:
            return await self.app(scope, receive, send)

        async def confirm_then_send(message):
            if message["type"] == "http.response.start" and message["status"] < 500 and not self.confirmed:
                # On the event loop: one small file, once per process.
                import db
                self.confirmed = db.confirm_upgrade()
            await send(message)
        return await self.app(scope, receive, confirm_then_send)


def _install_middleware(app: FastAPI, settings: ApiSettings) -> None:
    """Each add_middleware wraps the ones added before it, so the last one
    added runs first on a request."""
    # Inside every gate: a refusal does no work in the library.
    app.add_middleware(_ConfirmUpgradeOnFirstAnswer)
    # Inside the gates too, so only the app's own replies are compressed.
    app.add_middleware(GZipMiddleware, minimum_size=_GZIP_MIN_BYTES, compresslevel=_GZIP_LEVEL,
                       exclude_content_types=_GZIP_SKIP_TYPES)
    # Next in, so a sign-in or cross-site refusal comes before a size one.
    app.add_middleware(JsonBodyCapGate, multipart_routes_fn=lambda: multipart_matchers(app))
    if settings.auth_enabled:
        # Innermost: gives each request a holder for "who started this job"
        # (api.auth.ActingPrincipalMiddleware).
        app.add_middleware(ActingPrincipalMiddleware)
        # Inside EarlyAuthGate: needs its session and CSRF checks done first.
        app.add_middleware(RemoteUploadGate, upload_fn=lambda: upload_matchers(app),
                           member_upload_fn=lambda: member_upload_matchers(app))
        # Added before CORS so CORS stays the outermost layer (dev preflight).
        app.add_middleware(EarlyAuthGate, public_paths_fn=lambda: (public_api_paths(app)
                                                    | device_token_paths(app)),
                           local_only_fn=lambda: local_only_matchers(app),
                           never_local=settings.is_household)
    else:
        app.add_middleware(LoopbackOnlyGate,
                           exempt_fn=lambda: public_api_paths(app) | device_token_paths(app))
    # Refuse a simple (no-preflight) POST before its body is read (see
    # api.auth._cross_site_safe): local_only routes in both modes, and every
    # /api POST/PUT/PATCH with auth off (no CSRF token there).
    app.add_middleware(LocalOnlyCrossSiteGate, local_only_fn=lambda: local_only_matchers(app),
                       all_api=not settings.auth_enabled)
    if settings.is_development and settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET"],
            allow_headers=["Content-Type"],
            allow_credentials=False,
        )
    if settings.is_household:
        # Outermost: checks the Host before anything else runs and adds the
        # security headers to every reply, the other gates' refusals included.
        app.add_middleware(HouseholdGate, public_url=settings.public_url)


def create_app(settings: ApiSettings | None = None, frontend_dist=None,
               listener: str = "admin") -> FastAPI:
    """Builds the app. Touches no database or optional package, so it's
    safe to call at import time and in tests; the library is opened
    lazily by the first request that needs it (`db._ensure_ready`).
    `listener="household"` builds the household app from the admin
    listener's settings (`api_config.household_settings`, which refuses an
    unsafe household port or host)."""
    settings = settings or load_settings()
    if listener == "household":
        settings = household_settings(settings)
    elif listener != "admin" or settings.is_household:
        raise ValueError("listener must be 'admin' or 'household'.")
    app = FastAPI(
        title="Baihe Studio API",
        version=API_VERSION,
        description="HTTP API for Baihe Studio. "
                    "Authentication is off by default (local use); "
                    "set BAIHE_API_AUTH=on to enforce sessions and permissions.",
        # With auth on, the interactive docs/schema would publish every route
        # to anyone who can reach the port, so they are not served.
        docs_url=None if settings.auth_enabled else "/api/docs",
        redoc_url=None,
        openapi_url=None if settings.auth_enabled else "/api/openapi.json",
        lifespan=_lifespan,
    )
    app.state.settings = settings
    if settings.features_unknown and not settings.is_household:
        logging.getLogger(__name__).warning("%s names no feature switch: %s", features.ENV_VAR,
                                            ", ".join(settings.features_unknown))
    # Refuses a non-loopback BAIHE_API_HOST while auth is off (same check as
    # `python -m api`); a bind given straight to uvicorn (--host) isn't
    # visible here, which is why LoopbackOnlyGate refuses remote requests too.
    check_bind_safety(settings)
    # Process-wide: both listeners are built from the same settings.
    auth_service.configure_timeouts(settings.session_idle_days * 86400,
                                    settings.session_max_days * 86400)
    _install_middleware(app, settings)
    install_error_handlers(app)
    # Order matters: the first route that matches a path wins.
    for module in _active_router_modules(settings.features_off):
        app.include_router(module.router)
    if settings.serve_frontend:
        install_frontend(app, frontend_dist)  # last: /api routes match first
    return app


app = create_app()
