"""
api/routers/live_routes.py -- Live capture sessions (status also
pushed over GET /api/events, api/routers/events_routes.py).
Thin: see services/live_service.py.

Start fetches a public URL through yt-dlp from this PC, so it needs
`media.import_url`, and a paid translation engine (anything outside
`engine_backends.engine_registry.open_to_all_accounts`) also needs `engines.paid`. An omitted
engine runs the default (Ollama), so it is gated as that, but an Ollama `-cloud` tag
outside `MEMBER_CLOUD_MODELS` also needs `engines.paid`. Reading a session is `library.read`; stopping one is
`jobs.cancel`. Fixing a name mid-stream is `media.import_url` (as Start) and
the session's owner only; saving that fix to the glossary also needs `lines.edit`. Giving a running
session more time is `media.import_url` (as Start) and its owner only. Sessions live in this process only (404 after a restart).
"""

from typing import List

from fastapi import APIRouter, Path, Query, Request

from api.auth import (is_at_pc, is_local_request, require_cloud_model_allowed,
                      require_engines_allowed, require_permission)
from api.schemas import (LiveChatPage, LiveFormOptions, LiveNameFixAdd, LiveNameFixes, LiveOllamaCheck,
                         LiveSessionExtended, LiveSessionStart, LiveSessionStarted, LiveSessionStatus,
                         LiveSessionStopped,
                         LiveSessionSummary, error_responses)
from api.routers.media_routes import _CappedFileResponse
from lib.errors import ForbiddenError
from lib.storage_errors import require_readable
from services import live_service, model_readiness_service

router = APIRouter(prefix="/api/live", tags=["live"])

_SID = Path(pattern=r"^live_[0-9a-f]{32}$")
_ERRS = error_responses(404, 422, 503)


@router.post("/sessions", dependencies=[require_permission("media.import_url")],
             response_model=LiveSessionStarted,
             summary="Start a live capture session (yt-dlp + local Whisper + engine)",
             responses=_ERRS)
def post_session(body: LiveSessionStart, request: Request):
    require_engines_allowed(request, body.engine or live_service.default_engine())
    require_cloud_model_allowed(request, (body.engine, body.model))
    # The recorder downloads video for the whole session; from away it needs the Delayed Live player right.
    if body.delayed_player and not is_at_pc(request) and DELAYED_PLAYER_PERMISSION not in request.state.principal["permissions"]:
        raise ForbiddenError("The delayed player can only be started at the PC or with the Delayed Live player right.")
    model_readiness_service.require_ready(
        is_at_pc(request), model_readiness_service.for_whisper_size, body.whisper_size)
    return live_service.start_session(
        body.url, source_language=body.source_language, whisper_size=body.whisper_size,
        segment_seconds=body.segment_seconds, overlap_seconds=body.overlap_seconds,
        engine=body.engine, model=body.model, max_minutes=body.max_minutes,
        use_gpu=body.use_gpu, use_saved_cookies=is_local_request(request),
        reply_without_thinking=body.reply_without_thinking, delayed_player=body.delayed_player, player_height=body.player_height,
        read_chat=body.read_chat, spend_limit_usd=body.spend_limit_usd,
        glossary_drama_id=body.glossary_drama_id, series_id=body.series_id,
        principal=request.state.principal)


@router.get("/sessions", dependencies=[require_permission("library.read")],
            response_model=List[LiveSessionSummary],
            summary="Live sessions started in this process: your own, or with everyone=true (admins) every account's")
def list_sessions(request: Request, everyone: bool = Query(False)):
    return live_service.list_sessions(principal=request.state.principal, everyone=everyone)


@router.get("/options", dependencies=[require_permission("library.read")],
            response_model=LiveFormOptions,
            summary="What the Live form offers and starts on (the values Start checks)")
def get_options():
    return live_service.form_options()


@router.get("/ollama-check", dependencies=[require_permission("library.read")],
            response_model=LiveOllamaCheck,
            summary="Whether Ollama answers and has the model (no address in the reply)",
            responses=_ERRS)
def get_ollama_check(model: str = Query(None, max_length=100)):
    return live_service.check_ollama(model)


@router.get("/sessions/{session_id}", dependencies=[require_permission("library.read")],
            response_model=LiveSessionStatus,
            summary="Session status and cues[after:] (poll from the oldest still-pending cue id)",
            responses=_ERRS)
def get_session(request: Request, session_id: str = _SID,
                after: int = Query(0, ge=0, le=10**9)):
    return live_service.get_session(session_id, after, principal=request.state.principal)


@router.get("/sessions/{session_id}/chat", dependencies=[require_permission("library.read")],
            response_model=LiveChatPage,
            summary="The session's chat messages after an id (poll from before the oldest pending one)",
            responses=_ERRS)
def get_chat(request: Request, session_id: str = _SID, after: int = Query(0, ge=0, le=10**9)):
    return live_service.get_chat(session_id, after, principal=request.state.principal)


@router.post("/sessions/{session_id}/stop", dependencies=[require_permission("jobs.cancel")],
             response_model=LiveSessionStopped,
             summary="Stop a session (idempotent on a finished one)", responses=_ERRS)
def post_stop(request: Request, session_id: str = _SID):
    return live_service.stop_session(session_id, principal=request.state.principal)


@router.post("/sessions/{session_id}/extend", dependencies=[require_permission("media.import_url")],
             response_model=LiveSessionExtended,
             summary="Give a running session 60 more minutes before its time limit (its starter only)",
             responses=error_responses(403, 404, 409, 422))
def post_extend(request: Request, session_id: str = _SID):
    return live_service.extend_session(session_id, principal=request.state.principal)


@router.post("/sessions/{session_id}/names", dependencies=[require_permission("media.import_url")],
             response_model=LiveNameFixes,
             summary="Fix a name for the rest of the session (its owner only); optionally save it to its glossary",
             responses=error_responses(403, 404, 409, 422))
def post_name_fix(body: LiveNameFixAdd, request: Request, session_id: str = _SID):
    principal = request.state.principal
    # Saving to the glossary is a glossary edit, which the glossary routes gate as lines.edit.
    if body.save_to_glossary and principal is not None and "lines.edit" not in (principal.get("permissions") or ()):
        raise ForbiddenError("You can't change glossaries.")
    return live_service.add_name_fix(session_id, body.source, body.english,
                                     save_to_glossary=body.save_to_glossary, principal=principal)


# Admins hold every right; a member holds it only when ticked in People.
DELAYED_PLAYER_PERMISSION = "live.delayed_player"


class _PlayerResponse(_CappedFileResponse):
    """Playlists and segments are short requests, but a player holds several open at once."""
    open_streams = {}
    max_streams = 8


_PLAYER_FILE = Path(pattern=r"^(?:(?:master|video|audio)\.m3u8|[va]_\d{6}\.ts)$")


@router.get("/player/{session_id}/{name}", dependencies=[require_permission(DELAYED_PLAYER_PERMISSION)],
            summary="One file of the session's delayed player (a playlist or a segment)",
            responses=_ERRS)
def get_player_file(request: Request, session_id: str = _SID, name: str = _PLAYER_FILE):
    principal = request.state.principal
    path = live_service.player_file(session_id, name, principal=principal)
    kind = "application/vnd.apple.mpegurl" if name.endswith(".m3u8") else "video/mp2t"
    # A segment ffmpeg is still writing can be locked; without this the refusal comes after the 200 headers, as a 500.
    require_readable(path)
    # No store: the segments are deleted as the window moves on.
    return _PlayerResponse(path, media_type=kind, headers={"Cache-Control": "no-store"}, user_id=principal.get("user_id"))
