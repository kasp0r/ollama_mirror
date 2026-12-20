from __future__ import annotations

import hashlib
import json

CONFIG = b'{"model_format":"gguf","model_family":"qwen3","model_type":"4.0B","file_type":"Q4_K_M"}'
MODEL = b"fake-gguf-model-data"
TEMPLATE = b"{{ .Prompt }}"
LICENSE = b"Apache-2.0"
PARAMS = b'{"temperature": 0.7}'
SYSTEM = b"You are a helpful assistant."


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def manifest() -> tuple[bytes, dict[str, bytes], dict[str, str]]:
    blobs = {
        digest(CONFIG): CONFIG,
        digest(MODEL): MODEL,
        digest(TEMPLATE): TEMPLATE,
        digest(LICENSE): LICENSE,
        digest(PARAMS): PARAMS,
        digest(SYSTEM): SYSTEM,
    }
    media = {
        digest(CONFIG): "application/vnd.docker.container.image.v1+json",
        digest(MODEL): "application/vnd.ollama.image.model",
        digest(TEMPLATE): "application/vnd.ollama.image.template",
        digest(LICENSE): "application/vnd.ollama.image.license",
        digest(PARAMS): "application/vnd.ollama.image.params",
        digest(SYSTEM): "application/vnd.ollama.image.system",
    }
    payload = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
        "config": {
            "mediaType": media[digest(CONFIG)],
            "digest": digest(CONFIG),
            "size": len(CONFIG),
        },
        "layers": [
            {"mediaType": media[blob_digest], "digest": blob_digest, "size": len(data)}
            for blob_digest, data in blobs.items()
            if blob_digest != digest(CONFIG)
        ],
    }
    return json.dumps(payload, separators=(",", ":")).encode(), blobs, media


def mock_registry(manifest_bytes: bytes, blobs: dict[str, bytes]) -> None:
    import respx

    respx.get("https://registry.test/v2/library/qwen3/manifests/4b").respond(
        200, content=manifest_bytes
    )
    for blob_digest, data in blobs.items():
        respx.get(f"https://registry.test/v2/library/qwen3/blobs/{blob_digest}").respond(
            200, content=data
        )
