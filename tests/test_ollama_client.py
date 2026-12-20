from __future__ import annotations

import httpx
import pytest
import respx

from ollama_mirror.config import Settings
from ollama_mirror.ollama import OllamaClient
from ollama_mirror.service import MirrorService


@respx.mock
@pytest.mark.asyncio
async def test_version_and_list(settings: Settings) -> None:
    respx.get("http://ollama.test/api/version").respond(200, json={"version": "0.40.25"})
    respx.get("http://ollama.test/api/tags").respond(
        200,
        json={
            "models": [
                {
                    "name": "qwen3:4b",
                    "model": "qwen3:4b",
                    "size": 2_500_000_000,
                    "digest": "abc",
                    "details": {"parameter_size": "4.0B", "quantization_level": "Q4_K_M", "family": "qwen3"},
                    "capabilities": ["completion", "tools"],
                }
            ]
        },
    )
    async with OllamaClient(settings) as client:
        assert await client.version() == "0.40.25"
        models = await client.list_models()
    assert models[0].name == "qwen3:4b"
    assert models[0].parameter_size == "4.0B"


@respx.mock
@pytest.mark.asyncio
async def test_pull_stream(settings: Settings) -> None:
    respx.post("http://ollama.test/api/pull").respond(
        200,
        content=b'{"status":"pulling","completed":5,"total":10}\n{"status":"success"}\n',
    )
    events = []
    async with OllamaClient(settings) as client:
        await client.pull("qwen3:4b", progress=events.append)
    assert events[-1].message == "success"
    assert events[0].completed == 5


@respx.mock
@pytest.mark.asyncio
async def test_status_reports_unavailable_daemon(settings: Settings) -> None:
    respx.get("http://ollama.test/api/version").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    result = await MirrorService(settings).status()
    assert result["daemon"]["available"] is False
    assert "error" in result["daemon"]
