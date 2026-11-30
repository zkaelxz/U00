"""/api/quick-read-cache: how much finished Quick read pages take on the PC, and clearing them (all, or older than N days)."""

from typing import Optional

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from api.auth import local_only
from services import extension_bridge_service as svc

router = APIRouter(prefix="/api/quick-read-cache", tags=["quick-read-cache"])


class QuickReadCacheClear(BaseModel):
    model_config = ConfigDict(extra="forbid")
    older_than_days: Optional[int] = Field(None, ge=0, le=3650, description="Only pages kept longer than this; all pages when left out.")


@router.get("", dependencies=[local_only()], summary="Size, page count and age in days of the oldest finished Quick read pages")
async def get_cache():
    return await run_in_threadpool(svc.quick_read_cache_stats)


@router.post("/clear", dependencies=[local_only()],
             summary="Forget the finished Quick read pages (all, or older_than_days); saved titles are not touched, no confirmation")
async def post_clear(body: QuickReadCacheClear):
    payload = {"all": True} if body.older_than_days is None else {"older_than_days": body.older_than_days}
    return await run_in_threadpool(svc.clear_quick_read_cache, payload)
