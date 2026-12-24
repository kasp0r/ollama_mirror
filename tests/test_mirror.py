from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
import respx
from helpers import LICENSE, MODEL, SYSTEM, TEMPLATE, digest, mock_registry
from helpers import manifest as make_manifest

from ollama_mirror.config import Settings
from ollama_mirror.mirror import MirrorStore
from ollama_mirror.references import blob_filename, parse_model_ref
from ollama_mirror.registry import Descriptor, RegistryClient


@respx.mock
@pytest.mark.asyncio
async def test_pull_verify_and_remove(settings: Settings) -> None:
    manifest, blobs, _ = make_manifest()
    mock_registry(manifest, blobs)
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    store = MirrorStore(settings)

    async with RegistryClient(settings) as registry:
        entry = await store.pull(ref, registry)

    assert entry.display_name == "qwen3:4b"
    assert entry.manifest_digest == digest(manifest)
    assert entry.size_bytes == sum(len(data) for data in blobs.values())
    assert entry.metadata["model_family"] == "qwen3"
    assert (settings.blobs_dir / f"sha256-{digest(MODEL).removeprefix('sha256:')}").is_file()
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
    manifest, blobs, _ = make_manifest()
    mock_registry(manifest, blobs)
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    store = MirrorStore(settings)
    async with RegistryClient(settings) as registry:
        await store.pull(ref, registry)

    model_digest = digest(MODEL)

    def head_blob(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(model_digest):
            return httpx.Response(404)
        return httpx.Response(200)

    respx.head(url__regex=r"http://ollama\.test/api/blobs/.*").mock(side_effect=head_blob)
    upload = respx.post(url__regex=r"http://ollama\.test/api/blobs/.*").respond(201)
    respx.post("http://ollama.test/api/show").respond(404, json={"error": "not found"})
    create = respx.post("http://ollama.test/api/create").respond(200, content=b'{"status":"success"}\n')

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


@respx.mock
@pytest.mark.asyncio
async def test_disk_preflight_runs_before_blob_downloads(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, blobs, _ = make_manifest()
    mock_registry(manifest, blobs)
    settings.disk_space_reserve_bytes = 0
    monkeypatch.setattr(
        "ollama_mirror.mirror.shutil.disk_usage",
        lambda _path: SimpleNamespace(free=1),
    )
    store = MirrorStore(settings)
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    async with RegistryClient(settings) as registry:
        with pytest.raises(Exception, match="Insufficient disk space"):
            await store.pull(ref, registry)
    assert not any("/blobs/" in call.request.url.path for call in respx.calls)


def test_disk_preflight_accounts_for_partial_downloads(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.disk_space_reserve_bytes = 10
    descriptor = Descriptor(digest=digest(MODEL), size=len(MODEL))
    part = settings.blobs_dir / f"{blob_filename(descriptor.digest)}.part"
    part.write_bytes(MODEL[:5])
    required = len(MODEL) - 5 + 10
    monkeypatch.setattr(
        "ollama_mirror.mirror.shutil.disk_usage",
        lambda _path: SimpleNamespace(free=required),
    )
    MirrorStore(settings)._preflight_disk_space([descriptor])
    monkeypatch.setattr(
        "ollama_mirror.mirror.shutil.disk_usage",
        lambda _path: SimpleNamespace(free=required - 1),
    )
    with pytest.raises(Exception, match="Insufficient disk space"):
        MirrorStore(settings)._preflight_disk_space([descriptor])
