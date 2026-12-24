"""
api/schemas/notification.py -- request/response models for the
notification routes added after the first version (the category switches and
the in-app list). The channel models live in api/schemas/extension_access.py and the shared
NotificationStatus/NotificationTarget in api/schemas/common.py. No
model carries a webhook URL, host, topic or path.
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from api.schemas.common import NotificationStatus, NotificationTarget

__all__ = [
    "NotificationSettingsStatus",
    "NotificationCategoriesRequest",
    "NotificationEvent",
    "NotificationList",
]


class NotificationSettingsStatus(NotificationStatus):
    """Configured booleans plus which events go to Discord/ntfy."""
    send_jobs: bool
    send_chapters: bool
    send_remote: bool
    send_installs: bool
    show_private_titles: bool
    pc_name: str
    pc_name_default: str


class NotificationCategoriesRequest(BaseModel):
    """Omitted fields stay as they are."""
    model_config = ConfigDict(extra="forbid")
    jobs: Optional[StrictBool] = None
    chapters: Optional[StrictBool] = None
    remote: Optional[StrictBool] = None
    installs: Optional[StrictBool] = None
    private_titles: Optional[StrictBool] = None
    # "" clears the name, which then falls back to the Windows computer name.
    pc_name: Optional[StrictStr] = Field(default=None, max_length=40)


class NotificationEvent(BaseModel):
    id: int
    at: float
    kind: Literal["job_done", "job_failed", "chapters", "remote", "resource", "live", "waiting",
                  "device_token"]
    text: str
    # A followed Live channel's entry: which follow, a "Start Live" action
    # (POST /api/live/follows/{follow_id}/start) and a scheduled start (Unix
    # seconds, shown in the viewer's own time).
    follow_id: Optional[int] = None
    action: Optional[Literal["start_live", "retry_queue"]] = None
    starts_at: Optional[float] = None
    # A "waiting" entry: the page its Open link goes to.
    target: Optional[NotificationTarget] = None
    # A finished or failed job's entry, for a viewer who may see that job.
    job_id: Optional[str] = None


class NotificationList(BaseModel):
    items: List[NotificationEvent]
