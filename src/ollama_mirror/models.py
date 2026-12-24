"""Pydantic models shared by the mirror engine, API, TUI and MCP layer."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


def is_cloud_tag_name(value: str) -> bool:
    """Return True for Ollama cloud tags such as ``cloud`` or ``20b-cloud``."""
    tag = value.rsplit(":", 1)[-1].strip().lower()
    return tag == "cloud" or tag.endswith("-cloud")


class ModelTag(BaseModel):
    """A single tag of a model in the Ollama library."""

    name: str
    model: str
    tag: str
    digest: str | None = None
    size_bytes: int | None = None
    size_display: str | None = None
    parameter_size: str | None = None
    quantization: str | None = None
    context_length: int | None = None
    context_display: str | None = None
    input_types: list[str] = Field(default_factory=list)
    updated_at: datetime | None = None
    updated_text: str | None = None

    @property
    def is_cloud(self) -> bool:
        return is_cloud_tag_name(self.tag)


class CatalogModel(BaseModel):
    """A model family from https://ollama.com/library."""

    name: str
    description: str = ""
    capabilities: list[str] = Field(default_factory=list)
    parameter_sizes: list[str] = Field(default_factory=list)
    tags: list[ModelTag] = Field(default_factory=list)
    pulls: int | None = None
    tags_count: int | None = None
    updated_at: datetime | None = None
    updated_text: str | None = None
    url: str | None = None
    is_cloud: bool = False

    @property
    def size_bytes(self) -> int | None:
        sizes = [tag.size_bytes for tag in self.tags if tag.size_bytes]
        return max(sizes) if sizes else None

    @property
    def min_size_bytes(self) -> int | None:
        sizes = [tag.size_bytes for tag in self.tags if tag.size_bytes]
        return min(sizes) if sizes else None

    @property
    def size_range_bytes(self) -> tuple[int, int] | None:
        sizes = [tag.size_bytes for tag in self.tags if tag.size_bytes]
        return (min(sizes), max(sizes)) if sizes else None


class OllamaDeployment(BaseModel):
    """A named Ollama daemon that can load models from the mirror."""

    name: str
    host: str
    is_default: bool = False


class OllamaDeploymentStatus(OllamaDeployment):
    """Configuration and connectivity for one Ollama deployment."""

    available: bool | None = None
    version: str | None = None
    model_count: int | None = None
    error: str | None = None


class OllamaOperationResult(BaseModel):
    """Outcome of an import or pull against one named deployment."""

    target: str
    model: str
    status: Literal["exists", "created", "pulled", "failed"]
    error: str | None = None


class LocalModel(BaseModel):
    """A model currently installed in the Ollama daemon."""

    name: str
    model: str | None = None
    digest: str | None = None
    size: int = 0
    modified_at: datetime | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    capabilities: list[str] = Field(default_factory=list)

    @property
    def parameter_size(self) -> str | None:
        return self.details.get("parameter_size")

    @property
    def quantization(self) -> str | None:
        return self.details.get("quantization_level")

    @property
    def family(self) -> str | None:
        return self.details.get("family")


class OllamaDeploymentInventory(OllamaDeploymentStatus):
    """Connectivity and installed models for one Ollama deployment."""

    models: list[LocalModel] = Field(default_factory=list)


class MirrorBlob(BaseModel):
    digest: str
    size: int = 0
    media_type: str = ""


class MirrorModel(BaseModel):
    """A model tag stored in the local mirror."""

    key: str
    name: str
    namespace: str = "library"
    tag: str = "latest"
    registry: str = "registry.ollama.ai"
    manifest_digest: str
    manifest_path: str
    digest: str | None = None
    config_digest: str | None = None
    blobs: list[MirrorBlob] = Field(default_factory=list)
    size_bytes: int = 0
    pulled_at: datetime = Field(default_factory=utcnow)
    source: Literal["registry", "daemon", "import"] = "registry"
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def display_name(self) -> str:
        base = self.name if self.namespace == "library" else f"{self.namespace}/{self.name}"
        return f"{base}:{self.tag}"


class MirrorIndex(BaseModel):
    version: int = 1
    models: dict[str, MirrorModel] = Field(default_factory=dict)


class MirrorStats(BaseModel):
    model_count: int = 0
    blob_count: int = 0
    # Bytes used by unique blobs referenced by mirrored models.
    total_bytes: int = 0
    free_bytes: int | None = None
    total_disk_bytes: int | None = None
    # Used space on the filesystem containing the mirror.
    used_disk_bytes: int | None = None
    mirror_dir: str = ""
    # Optional Ollama model store and its filesystem usage.
    ollama_models_dir: str | None = None
    ollama_disk_total_bytes: int | None = None
    ollama_disk_free_bytes: int | None = None
    ollama_disk_used_bytes: int | None = None

    @property
    def used_by_mirror_bytes(self) -> int:
        return self.total_bytes


class BackupFile(BaseModel):
    """Integrity metadata for one file inside a backup archive."""

    path: str = Field(min_length=1)
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class BackupMetadata(BaseModel):
    """Metadata stored at the root of a portable mirror backup archive."""

    format_version: int = 1
    created_at: datetime = Field(default_factory=utcnow)
    tool_version: str = ""
    models: list[str] = Field(default_factory=list)
    # SHA-256/size inventory for index.json, manifests and blobs.  This is
    # corruption detection, not a signature; it does not prove authenticity.
    files: list[BackupFile] = Field(default_factory=list)


class TransferResult(BaseModel):
    """Outcome of restoring/copying one model tag."""

    key: str
    model: str
    reference: str = ""
    status: Literal["copied", "restored", "replaced", "skipped"]


class VerificationResult(BaseModel):
    key: str
    ok: bool
    manifest_ok: bool = True
    missing_blobs: list[str] = Field(default_factory=list)
    corrupt_blobs: list[str] = Field(default_factory=list)


class ModelQuery(BaseModel):
    """Filter/sort options for the model catalog."""

    text: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None
    only_mirrored: bool = False
    only_local: bool = False
    include_cloud: bool = False
    sort_by: Literal["name", "updated", "size", "pulls"] = "name"
    descending: bool = False
    limit: int | None = Field(default=None, ge=1)
    offset: int = Field(default=0, ge=0)


class JobStatus(StrEnum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


class Job(BaseModel):
    id: str
    kind: str
    status: JobStatus = JobStatus.pending
    models: list[str] = Field(default_factory=list)
    progress: float = 0.0
    completed_bytes: int = 0
    total_bytes: int = 0
    bytes_per_second: float | None = None
    eta_seconds: float | None = None
    message: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    error: str | None = None
    result: dict[str, Any] | None = None


class JobEvent(BaseModel):
    job_id: str
    status: JobStatus
    progress: float = 0.0
    completed_bytes: int = 0
    total_bytes: int = 0
    bytes_per_second: float | None = None
    eta_seconds: float | None = None
    message: str = ""
    timestamp: datetime = Field(default_factory=utcnow)
    data: dict[str, Any] = Field(default_factory=dict)


class ProgressEvent(BaseModel):
    """Progress emitted by long-running mirror operations."""

    model_config = ConfigDict(extra="allow")

    kind: Literal[
        "download",
        "upload",
        "verify",
        "pull",
        "create",
        "backup",
        "restore",
        "copy",
        "status",
    ] = "status"
    model: str | None = None
    target: str | None = None
    digest: str | None = None
    completed: int = 0
    total: int = 0
    message: str = ""

    @property
    def fraction(self) -> float:
        if self.total <= 0:
            return 0.0
        return min(1.0, self.completed / self.total)
