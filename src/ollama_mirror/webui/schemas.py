"""Request and response schemas for the authenticated WebUI API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from ..models import MirrorStats, OllamaDeploymentStatus


class ConfigRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class ConfigField(BaseModel):
    name: str
    label: str
    type: str
    value: str


class WebUIConfigResponse(BaseModel):
    path: str
    fields: list[ConfigField]
    env_overrides: list[str] = Field(default_factory=list)
    restart_required: bool = True


class ConfigCheckResponse(BaseModel):
    name: str
    ok: bool
    message: str
    warning: bool = False


class ConfigValidationResponse(BaseModel):
    valid: bool
    path: str
    checks: list[ConfigCheckResponse]


class ConfigSaveResponse(BaseModel):
    path: str
    restart_required: bool = True
    message: str


class BackupRequest(BaseModel):
    models: list[str] = Field(
        default_factory=list,
        description="Tags to back up; empty means the whole mirror",
    )
    verify: bool = True


class LoginRequest(BaseModel):
    username: str = Field(default="admin", min_length=1, max_length=64)
    key: str = Field(min_length=1, max_length=256)


class SessionResponse(BaseModel):
    username: str
    csrf_token: str
    expires_at: float


class WebUITag(BaseModel):
    name: str
    tag: str
    online: bool = False
    mirrored: bool = False
    deployments: dict[str, bool] = Field(default_factory=dict)
    size_bytes: int | None = None
    size_display: str | None = None
    context_display: str | None = None
    quantization: str | None = None
    updated_text: str | None = None


class WebUIModel(BaseModel):
    name: str
    description: str = ""
    capabilities: list[str] = Field(default_factory=list)
    online: bool = False
    tags_loaded: bool = False
    tags: list[WebUITag] = Field(default_factory=list)


class WebUITreeResponse(BaseModel):
    generated_at: datetime
    models: list[WebUIModel]
    deployments: list[OllamaDeploymentStatus]
    stats: MirrorStats
    warnings: list[str] = Field(default_factory=list)


class AuditEntry(BaseModel):
    id: int
    timestamp: str
    username: str
    action: str
    detail: str
    success: bool
    ip: str
    user_agent: str


class WebUILogoutResponse(BaseModel):
    ok: bool
