from __future__ import annotations

import httpx
import pytest
import respx
from helpers import manifest, mock_registry

from ollama_mirror.config import Settings
from ollama_mirror.mirror import MirrorStore
from ollama_mirror.references import parse_model_ref
from ollama_mirror.registry import RegistryClient
from ollama_mirror.service import MirrorService


def test_named_deployments_and_target_resolution(settings: Settings) -> None:
    settings = settings.model_copy(
        update={
            "ollama_deployments": {
                "office": "http://office.test:11434",
                "edge": "https://edge.test",
            }
        }
    )
    service = MirrorService(settings)
    deployments = service.ollama_deployments()
    assert [item.name for item in deployments] == ["default", "office", "edge"]
    assert deployments[0].is_default
    assert service.ollama_host_for() == "http://ollama.test"
    assert service.ollama_host_for("office") == "http://office.test:11434"
    assert service.resolve_ollama_targets() == ["default"]
    assert service.resolve_ollama_targets(["edge", "default", "edge"]) == [
        "edge",
        "default",
    ]
    with pytest.raises(ValueError, match="Unknown Ollama deployment"):
        service.resolve_ollama_targets(["missing"])


@respx.mock
@pytest.mark.asyncio
async def test_deployment_statuses_isolate_offline_targets(settings: Settings) -> None:
    settings = settings.model_copy(
        update={"ollama_deployments": {"office": "http://office.test"}}
    )
    respx.get("http://ollama.test/api/version").respond(200, json={"version": "0.40.25"})
    respx.get("http://ollama.test/api/tags").respond(200, json={"models": []})
    respx.get("http://office.test/api/version").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    statuses = await MirrorService(settings).deployment_statuses()
    assert [item.name for item in statuses] == ["default", "office"]
    assert statuses[0].available is True
    assert statuses[0].model_count == 0
    assert statuses[1].available is False
    assert statuses[1].error is not None


@respx.mock
@pytest.mark.asyncio
async def test_import_continues_when_one_target_is_offline(settings: Settings) -> None:
    settings = settings.model_copy(
        update={"ollama_deployments": {"office": "http://office.test"}}
    )
    manifest_bytes, blobs, _ = manifest()
    mock_registry(manifest_bytes, blobs)
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    store = MirrorStore(settings)
    async with RegistryClient(settings) as registry:
        await store.pull(ref, registry)

    respx.post("http://office.test/api/show").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    respx.post("http://ollama.test/api/show").respond(404, json={"error": "not found"})
    respx.head(url__regex=r"http://ollama\.test/api/blobs/.*").respond(200)
    respx.post("http://ollama.test/api/create").respond(
        200, content=b'{"status":"success"}\n'
    )

    results = await MirrorService(settings).import_to_ollama(
        [ref], targets=["office", "default"]
    )
    assert [(item.target, item.status) for item in results] == [
        ("office", "failed"),
        ("default", "created"),
    ]
    assert results[0].error is not None
