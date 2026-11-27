"""Response schemas for system endpoints (root, health, readiness)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class RootResponse(BaseModel):
    name: str
    description: str
    version: str
    environment: str
    docs_url: str | None = Field(description="Interactive API docs, if enabled.")
    health_url: str


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str
    timestamp: datetime


CheckStatus = Literal["ok", "unavailable"]


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, CheckStatus]
    timestamp: datetime
