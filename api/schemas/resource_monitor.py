"""Schemas for Diagnostics > "Resources" (GET /api/diagnostics/resources): the resource monitor's last readings and each alert rule's standing. Numbers, booleans and fixed labels, plus the heavy-job line's label and the listed services' names (no ports)."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

__all__ = ["ResourceMetric", "ResourceReadings", "HeavyJob", "HomeService", "HomeServiceEntry", "HomeServiceList",
           "HomeServicesRequest"]


class ResourceMetric(BaseModel):
    name: Literal["gpu_temp", "gpu_throttle", "ram", "disk_free", "gpu_memory_warn", "gpu_memory", "cpu"]
    label: str
    unit: str = Field(description="°C, %, GB, or empty for GPU throttling (1 = cutting clocks, 0 = not).")
    low: bool = Field(description="True when the alert is for a value under the limit (free disk space).")
    enabled: bool
    limit: Optional[float] = Field(None, description="None for GPU throttling, which has no number.")
    minutes: int = Field(description="How long the value must stay past the limit before an alert.")
    value: Optional[float] = Field(None, description="The last reading; None when this PC cannot read it.")
    alerting: bool
    past_seconds: Optional[int] = Field(
        None, description="How long the value has been past the limit, or None when it is not.")


class ResourceReadings(BaseModel):
    sampled_seconds_ago: Optional[int] = Field(
        None, description="None when the monitor has not sampled yet (it may be off with background services).")
    sample_seconds: int = Field(description="How often the monitor samples.")
    metrics: List[ResourceMetric]
    heavy_job: Optional["HeavyJob"] = Field(None, description="The job holding the heavy-job line, or None when it is free.")
    services: List["HomeService"] = Field(default_factory=list, description="The services listed on the status page, up or down.")


class HeavyJob(BaseModel):
    name: str
    need_gb: float = Field(description="The RAM the job said it needs.")
    running_seconds: Optional[int] = None


class HomeService(BaseModel):
    name: str
    up: bool = Field(description="True when something accepts a connection on its port on this PC. No port: this answer reaches phones.")


class HomeServiceEntry(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    port: int = Field(ge=1, le=65535)


class HomeServiceList(BaseModel):
    services: List[HomeServiceEntry]


class HomeServicesRequest(BaseModel):
    services: List[HomeServiceEntry] = Field(max_length=12)
