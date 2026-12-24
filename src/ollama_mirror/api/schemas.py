"""Request/response schemas for the HTTP API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ModelOperationRequest(BaseModel):
    models: list[str] = Field(min_length=1, description="Model references, e.g. qwen3:4b")
    force: bool = False


class OllamaOperationRequest(ModelOperationRequest):
    targets: list[str] = Field(
        default_factory=list,
        description="Named Ollama deployments (default: ['default']).",
    )


class VerifyRequest(BaseModel):
    models: list[str] = Field(default_factory=list)
    full: bool = True


class RemoveResponse(BaseModel):
    removed: list[str]
