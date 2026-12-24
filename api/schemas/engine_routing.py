"""
api/schemas/engine_routing.py -- request/response models for the
"Which engine does what" routes (api/routers/engine_routing_routes.py).
No key, URL or path field exists on any model.
"""

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["CapabilityRoute", "EngineTestOutcome", "EngineRouteStatus", "EngineRouting", "CapabilityEngineRequest",
           "EngineTestRequest", "CompatibleModelList"]


class CapabilityRoute(BaseModel):
    id: str
    label: str
    help: str
    requires: str
    engine: str
    default_engine: str
    is_default: bool  # unset; with unset_label, the capability is off
    unset_label: Optional[str] = None  # label of the unset option when unset means "off"
    engine_supported: bool
    choices: List[str]


class EngineTestOutcome(BaseModel):
    ok: bool
    tested_at: str
    error: Optional[str] = None


class EngineRouteStatus(BaseModel):
    engine: str
    tags: List[str]
    test_blocked: Optional[str] = None  # why Test isn't offered for this engine
    needs_key: bool
    key_configured: bool
    status: str  # not_configured | untested | working | failed
    last_test: Optional[EngineTestOutcome] = None


class EngineRouting(BaseModel):
    capabilities: List[CapabilityRoute]
    engines: List[EngineRouteStatus]


class CapabilityEngineRequest(BaseModel):
    """engine null resets the capability to its default."""
    model_config = ConfigDict(extra="forbid")
    engine: Optional[str] = Field(None, max_length=40)


class EngineTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Optional[str] = Field(None, max_length=120)


class CompatibleModelList(BaseModel):
    """What the saved OpenAI-compatible server lists; `hidden` counts the names Baihe can't use."""
    models: List[str]
    hidden: int = 0
