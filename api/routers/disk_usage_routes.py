"""
api/routers/disk_usage_routes.py -- /api/data-usage/*: what is taking space in
the app's data folder, move an item into Baihe's Trash folder, restore or
permanently delete from it, move the automatic-backup folder, and list unused
voice clips (GET /unused-voice-clips) and move them to Trash
(POST /unused-voice-clips/to-trash), and the previous library kept beside the
library folder (GET /previous-library, POST /previous-library/delete). Thin adapter over services/disk_usage_service.py
and services/disk_usage_clips_service.py.

Every route is local_only(): it reads and removes files on the PC. Paths in
requests and responses are relative to the data folder; the path guard
(drama/series ids) has nothing to check here, so the service validates every
path itself (no '..', drive letters, absolute paths or links). The scan walks
the disk, so it runs in the thread pool (a bounded, read-only walk: 2,000,000
entries or 30 s, then partial=true) rather than as a background job, which
would also block the clear and move it exists to serve.
"""

from typing import Optional

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from fastapi.concurrency import run_in_threadpool

from api.auth import local_only
from api.schemas import (
    DiskUsageClearDone, DiskUsageClearRequest, DiskUsageMoveDone, DiskUsageMoveRequest,
    DiskUsageScan, DiskUsageTrashEmptyDone, DiskUsageTrashEmptyRequest, DiskUsageTrashList,
    DiskUsageTrashPurgeDone, DiskUsageTrashPurgeRequest, DiskUsageTrashRestoreDone,
    DiskUsageTrashRestoreRequest, RawVideoList, RawVideoTrashDone, RawVideoTrashRequest, TempCleanRequest, UnusedVoiceClipList, UnusedVoiceClipTrashDone,
    UnusedVoiceClipTrashRequest)
from api.schemas import (PreviousLibrary, PreviousLibraryDeleted,
                         PreviousLibraryDeleteRequest, TempCleanResult, error_responses)
from services import disk_usage_clips_service as clips_svc
from services import raw_video_cleanup_service as raw_svc
from services import disk_usage_service as svc
from services import disk_usage_trash_service as trash_svc
from services import extension_bridge_service
from services import previous_library_service
from services import temp_cleanup_service

router = APIRouter(prefix="/api/data-usage", tags=["disk-usage"])

_ERR = error_responses(404, 409, 422)


@router.get("", dependencies=[local_only()], response_model=DiskUsageScan, responses=_ERR,
            summary="Size of each item in a data-folder folder (path=<relative>, default the "
                    "data folder), biggest first; partial=true when a walk limit was hit")
async def get_scan(path: Optional[str] = Query(None, max_length=1024)):
    return await run_in_threadpool(svc.scan, path or "")


@router.post("/to-trash", dependencies=[local_only()], response_model=DiskUsageClearDone,
             responses=_ERR,
             summary="Move one item into Baihe's Trash folder (confirm=true and the size and "
                     "file count shown; 409 when it changed or a job runs). Frees nothing.")
async def post_to_trash(body: DiskUsageClearRequest):
    return await run_in_threadpool(
        svc.clear, body.path, confirm=body.confirm,
        expected_size_bytes=body.expected_size_bytes,
        expected_file_count=body.expected_file_count,
        confirm_irreplaceable=body.confirm_irreplaceable)


@router.post("/move", dependencies=[local_only()], response_model=DiskUsageMoveDone,
             responses=_ERR,
             summary="Move a movable item (the automatic-backup folder) to another folder and "
                     "repoint Baihe at it (confirm=true)")
async def post_move(body: DiskUsageMoveRequest):
    return await run_in_threadpool(svc.move, body.path, body.destination, confirm=body.confirm)


@router.get("/trash", dependencies=[local_only()], response_model=DiskUsageTrashList,
            responses=_ERR,
            summary="What is in Baihe's Trash folder: where each item came from, its size and "
                    "whether it can be restored now")
async def get_trash():
    return await run_in_threadpool(trash_svc.trash_list)


@router.post("/trash/restore", dependencies=[local_only()],
             response_model=DiskUsageTrashRestoreDone, responses=_ERR,
             summary="Put a Trash item back where it came from (confirm=true; 409 with the "
                     "reason when the old place is gone, taken or protected, or a job runs)")
async def post_trash_restore(body: DiskUsageTrashRestoreRequest):
    return await run_in_threadpool(trash_svc.trash_restore, body.id, confirm=body.confirm)


@router.post("/trash/purge", dependencies=[local_only()],
             response_model=DiskUsageTrashPurgeDone, responses=_ERR,
             summary="PERMANENTLY delete one Trash item (confirm_text='DELETE' and the size "
                     "shown; 409 when it changed or a job runs)")
async def post_trash_purge(body: DiskUsageTrashPurgeRequest):
    return await run_in_threadpool(
        trash_svc.trash_purge, body.id, confirm_text=body.confirm_text,
        expected_size_bytes=body.expected_size_bytes)


@router.post("/trash/empty", dependencies=[local_only()],
             response_model=DiskUsageTrashEmptyDone, responses=_ERR,
             summary="PERMANENTLY delete everything in Trash (confirm_text='DELETE' and "
                     "the item count and size shown; 409 when it changed or a job runs)")
async def post_trash_empty(body: DiskUsageTrashEmptyRequest):
    return await run_in_threadpool(
        trash_svc.trash_empty, confirm_text=body.confirm_text,
        expected_item_count=body.expected_item_count,
        expected_size_bytes=body.expected_size_bytes)


@router.get("/unused-voice-clips", dependencies=[local_only()],
            response_model=UnusedVoiceClipList, responses=_ERR,
            summary="Voice clips no speaker uses, per title: type, size and date only (no "
                    "file names or paths), with an opaque id for each")
async def get_unused_voice_clips():
    return await run_in_threadpool(clips_svc.unused_voice_clips)


@router.post("/unused-voice-clips/to-trash", dependencies=[local_only()],
             response_model=UnusedVoiceClipTrashDone, responses=_ERR,
             summary="Move listed unused clips into Baihe's Trash folder (confirm=true and the "
                     "size shown for each). A clip that is used or changed meanwhile is skipped.")
async def post_unused_voice_clips_to_trash(body: UnusedVoiceClipTrashRequest):
    return await run_in_threadpool(
        clips_svc.trash_unused_voice_clips,
        [{"id": c.id, "expected_size_bytes": c.expected_size_bytes} for c in body.clips],
        confirm=body.confirm)


@router.post("/clean-temp", dependencies=[local_only()], response_model=TempCleanResult,
             responses=_ERR,
             summary="Delete everything in Baihe's own temp folder (confirm=true; 409 while a job "
                     "runs); returns how many entries and how many MB, never a path")
async def post_clean_temp(body: TempCleanRequest):
    return await run_in_threadpool(temp_cleanup_service.clean_now)


@router.get("/previous-library", dependencies=[local_only()], response_model=PreviousLibrary,
            summary="Size of the library copies kept beside the library folder after a restore "
                    "or before a reset (one entry; never a path)")
async def get_previous_library():
    return await run_in_threadpool(previous_library_service.summary)


@router.post("/previous-library/delete", dependencies=[local_only()],
             response_model=PreviousLibraryDeleted, responses=_ERR,
             summary="Permanently delete the library copies kept beside the library folder "
                     "(the word DELETE and the size shown; 409 while busy or when it changed)")
async def post_previous_library_delete(body: PreviousLibraryDeleteRequest):
    return await run_in_threadpool(previous_library_service.delete, body.confirm_text,
                                   body.expected_size_bytes)


@router.get("/raw-videos", dependencies=[local_only()], response_model=RawVideoList, responses=_ERR,
            summary="Old source videos of finished titles (subtitles kept), with an opaque id each; no paths")
async def get_raw_videos(min_age_days: int = Query(raw_svc.DEFAULT_MIN_AGE_DAYS, ge=0, le=3650)):
    return await run_in_threadpool(raw_svc.list_raw_videos, min_age_days)


@router.post("/raw-videos/to-trash", dependencies=[local_only()], response_model=RawVideoTrashDone, responses=_ERR,
             summary="Move listed source videos into Baihe's Trash folder (confirm=true and the size shown for "
                     "each). One that changed, was pinned or got a job meanwhile is skipped.")
async def post_raw_videos_to_trash(body: RawVideoTrashRequest):
    return await run_in_threadpool(
        raw_svc.trash_raw_videos, [{"id": v.id, "expected_size_bytes": v.expected_size_bytes} for v in body.videos],
        min_age_days=body.min_age_days, confirm=body.confirm)


class QuickReadCacheClear(BaseModel):
    model_config = ConfigDict(extra="forbid")
    older_than_days: Optional[int] = Field(None, ge=0, le=3650, description="Only pages kept longer than this; all pages when left out.")


@router.get("/quick-read-cache", dependencies=[local_only()],
            summary="Size, page count and age in days of the oldest finished Quick read pages")
async def get_quick_read_cache(request: Request):
    return await run_in_threadpool(extension_bridge_service.quick_read_cache_stats,
                                   principal=request.state.principal)


@router.post("/quick-read-cache/clear", dependencies=[local_only()],
             summary="Forget the finished Quick read pages (all, or older_than_days); saved titles are not touched, no confirmation")
async def post_quick_read_cache_clear(body: QuickReadCacheClear, request: Request):
    payload = {"all": True} if body.older_than_days is None else {"older_than_days": body.older_than_days}
    return await run_in_threadpool(extension_bridge_service.clear_quick_read_cache, payload,
                                   principal=request.state.principal)
