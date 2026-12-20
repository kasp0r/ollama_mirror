from __future__ import annotations

import hashlib

import httpx
import pytest
import respx

from ollama_mirror.config import Settings
from ollama_mirror.references import blob_filename, parse_model_ref
from ollama_mirror.registry import ChecksumError, Descriptor, RegistryClient


@respx.mock
@pytest.mark.asyncio
async def test_download_resumes_partial_file(settings: Settings) -> None:
    data = b"0123456789"
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    ref = parse_model_ref("qwen3:4b", default_host="registry.test")
    destination = settings.blobs_dir / blob_filename(digest)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    part.write_bytes(data[:4])

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["Range"] == "bytes=4-"
        return httpx.Response(
            206,
            content=data[4:],
            headers={"Content-Range": f"bytes 4-{len(data) - 1}/{len(data)}"},
        )

    route = respx.get(
        f"https://registry.test/v2/library/qwen3/blobs/{digest}"
    ).mock(side_effect=respond)
    descriptor = Descriptor(
        media_type="application/vnd.ollama.image.model", digest=digest, size=len(data)
    )
    async with RegistryClient(settings) as client:
        await client.download_blob(ref, descriptor, destination)

    assert route.called
    assert destination.read_bytes() == data
    assert not part.exists()


@respx.mock
@pytest.mark.asyncio
async def test_manifest_digest_mismatch(settings: Settings) -> None:
    ref = parse_model_ref("qwen3@sha256:" + "a" * 64, default_host="registry.test")
    respx.get("https://registry.test/v2/library/qwen3/manifests/" + ref.manifest_reference).respond(
        200, content=b'{"schemaVersion": 2, "layers": []}'
    )
    async with RegistryClient(settings) as client:
        with pytest.raises(ChecksumError, match="Manifest digest mismatch"):
            await client.get_manifest(ref)
