from __future__ import annotations

import hashlib
import json

import httpx
import pytest
import respx

from ollama_mirror.config import Settings
from ollama_mirror.mirror import MirrorStore
from ollama_mirror.references import parse_model_ref
from ollama_mirror.registry import RegistryClient

CONFIG = b'{"model_format":"gguf","model_family":"qwen3","model_type":"4.0B","file_type":"Q4_K_M"}'
MODEL = b"fake-gguf-model-data"
TEMPLATE = b"{{ .Prompt }}"
LICENSE = b"Apache-2.0"
PARAMS = b'{"temperature": 0.7}'
SYSTEM = b"You are a helpful assistant."


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _manifest() -> tuple[bytes, dict[str, bytes], dict[str, str]]:
    blobs = {
        _digest(CONFIG): CONFIG,
        _digest(MODEL): MODEL,
        _digest(TEMPLATE): TEMPLATE,
        _digest(LICENSE): LICENSE,
        _digest(PARAMS): PARAMS,
        _digest(SYSTEM): SYSTEM,
    }
    media = {
        _digest(CONFIG): "application/vnd.docker.container.image.v1+json",
        _digest(MODEL): "application/vnd.ollama.image.model",
        _digest(TEMPLATE): "application/vnd.ollama.image.template",
        _digest(LICENSE): "application/vnd.ollama.image.license",
        _digest(PARAMS): "application/vnd.ollama.image.params",
        _digest(SYSTEM): "application/vnd.ollama.image.system",
    }
    payload = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
        "config": {
            "mediaType": media[_digest(CONFIG)],
            "digest": _digest(CONFIG),
            "size": len(CONFIG),
        },
        "layers": [
            {"mediaType": media[digest], "digest": digest, "size": len(data)}
            for digest, data in blobs.items()
            if digest != _digest(CONFIG)
        ],
    }
    return json.dumps(payload, separators=(",", ":")).encode(), blobs, media


def _mock_registry(manifest: bytes, blobs: dict[str, bytes]) -> None:
    respx.get("https://registry.test/v2/library/qwen3/manifests/4b").respond(200, content=manifest)
    for digest, data in blobs.items():
        respx.get(f"https://registry.test/v2/library/qwen3/blobs/{digest}").respond(200, content=data)


@respx.mock
@pytest.mark.asyncio
async def test_pull_verify_and_remove(settings: Settings) -> None:
    manifest, blobs, _ = _manifest()
    _mock_registry(manifest, blobs)
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    store = MirrorStore(settings)

    async with RegistryClient(settings) as registry:
        entry = await store.pull(ref, registry)

    assert entry.display_name == "qwen3:4b"
    assert entry.manifest_digest == _digest(manifest)
    assert entry.size_bytes == sum(len(data) for data in blobs.values())
    assert entry.metadata["model_family"] == "qwen3"
    assert (settings.blobs_dir / f"sha256-{_digest(MODEL).removeprefix('sha256:')}").is_file()
    manifest_path = settings.manifests_dir / "registry.test" / "library" / "qwen3" / "4b.json"
    assert manifest_path.read_bytes() == manifest
    assert store.get(ref) is not None
    assert store.stats().model_count == 1

    results = store.verify()
    assert len(results) == 1
    assert results[0].ok

    assert store.remove(ref)
    assert store.list_models() == []
    # Recently written blobs are protected by the GC grace period.
    assert list(settings.blobs_dir.iterdir())
    store.garbage_collect(grace_seconds=0)
    assert list(settings.blobs_dir.iterdir()) == []


@respx.mock
@pytest.mark.asyncio
async def test_offline_import(settings: Settings) -> None:
    manifest, blobs, _ = _manifest()
    _mock_registry(manifest, blobs)
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    store = MirrorStore(settings)
    async with RegistryClient(settings) as registry:
        await store.pull(ref, registry)

    model_digest = _digest(MODEL)

    def head_blob(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(model_digest):
            return httpx.Response(404)
        return httpx.Response(200)

    respx.head(url__regex=r"http://ollama\.test/api/blobs/.*").mock(side_effect=head_blob)
    upload = respx.post(url__regex=r"http://ollama\.test/api/blobs/.*").respond(201)
    respx.post("http://ollama.test/api/show").respond(404, json={"error": "not found"})
    create = respx.post("http://ollama.test/api/create").respond(
        200, content=b'{"status":"success"}\n'
    )

    from ollama_mirror.ollama import OllamaClient

    async with OllamaClient(settings) as client:
        result = await store.import_model(ref, client)

    assert result == {"status": "created", "model": "qwen3:4b"}
    assert upload.called
    payload = json.loads(create.calls.last.request.content)
    assert payload["model"] == "qwen3:4b"
    assert payload["files"] == {"model.gguf": model_digest}
    assert payload["template"] == TEMPLATE.decode()
    assert payload["license"] == [LICENSE.decode()]
    assert payload["parameters"] == {"temperature": 0.7}
    assert payload["system"] == SYSTEM.decode()


@respx.mock
@pytest.mark.asyncio
async def test_import_missing_model(settings: Settings) -> None:
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    from ollama_mirror.ollama import OllamaClient

    async with OllamaClient(settings) as client:
        with pytest.raises(Exception, match="not in the mirror"):
            await MirrorStore(settings).import_model(ref, client)