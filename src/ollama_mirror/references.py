"""Parsing and validation of Ollama model references.

Accepted forms include ``qwen3``, ``qwen3:4b``, ``library/qwen3:4b``,
``user/model:tag`` and fully-qualified references such as
``registry.ollama.ai/library/qwen3:4b``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_HOST_RE = re.compile(
    r"^(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::\d{1,5})?$"
)


@dataclass(frozen=True, slots=True)
class ModelRef:
    host: str
    namespace: str
    model: str
    tag: str = "latest"
    digest: str | None = None

    @property
    def repository(self) -> str:
        return f"{self.namespace}/{self.model}"

    @property
    def key(self) -> str:
        base = f"{self.host}/{self.repository}:{self.tag}"
        return f"{base}@{self.digest}" if self.digest else base

    @property
    def display_name(self) -> str:
        base = self.model if self.namespace == "library" else f"{self.namespace}/{self.model}"
        return f"{base}:{self.tag}"

    @property
    def manifest_reference(self) -> str:
        return self.digest or self.tag

    def manifest_url(self, registry_url: str) -> str:
        return f"{registry_url}/v2/{self.repository}/manifests/{self.manifest_reference}"

    def blob_url(self, registry_url: str, digest: str) -> str:
        return f"{registry_url}/v2/{self.repository}/blobs/{digest}"

    def manifest_path(self, manifests_root: Path) -> Path:
        filename = f"{self.tag}.json"
        if self.digest:
            filename = f"{self.tag}@{self.digest.replace(':', '-')}.json"
        return manifests_root / self.host / self.namespace / self.model / filename


def _validate_component(value: str, what: str) -> str:
    if not value or value in {".", ".."} or not _NAME_RE.match(value):
        raise ValueError(f"Invalid {what}: {value!r}")
    return value


def parse_model_ref(value: str, default_host: str = "registry.ollama.ai") -> ModelRef:
    """Parse a user supplied model reference into a :class:`ModelRef`."""
    original = value
    value = value.strip()
    if not value:
        raise ValueError("Model reference cannot be empty")
    value = re.sub(r"^https?://", "", value)

    digest: str | None = None
    if "@" in value:
        value, digest = value.rsplit("@", 1)
        if not _DIGEST_RE.match(digest):
            raise ValueError(f"Invalid manifest digest in {original!r}")

    parts = value.split("/")
    host = default_host
    if len(parts) >= 2 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        host = parts.pop(0)

    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Invalid model reference: {original!r}")

    *namespace_parts, model_tag = parts
    namespace = "/".join(namespace_parts) if namespace_parts else "library"
    for component in namespace.split("/"):
        _validate_component(component, "namespace")

    if ":" in model_tag:
        model, tag = model_tag.rsplit(":", 1)
    else:
        model, tag = model_tag, "latest"

    _validate_component(model, "model name")
    _validate_component(tag, "tag")
    if not host or not _HOST_RE.match(host):
        raise ValueError(f"Invalid registry host: {host!r}")
    if ":" in host and not host.endswith("]"):
        port = host.rsplit(":", 1)[-1]
        if port.isdigit() and not 1 <= int(port) <= 65535:
            raise ValueError(f"Invalid registry port in {host!r}")

    return ModelRef(host=host, namespace=namespace, model=model, tag=tag, digest=digest)


def blob_filename(digest: str) -> str:
    """Return the Ollama-compatible on-disk filename for a digest."""
    if not _DIGEST_RE.match(digest):
        raise ValueError(f"Invalid blob digest: {digest!r}")
    return digest.replace(":", "-", 1)


def digest_from_filename(filename: str) -> str:
    if re.fullmatch(r"sha256-[0-9a-f]{64}", filename):
        return "sha256:" + filename.removeprefix("sha256-")
    raise ValueError(f"Not a blob filename: {filename!r}")


def short_digest(digest: str) -> str:
    return digest.removeprefix("sha256:")[:12]