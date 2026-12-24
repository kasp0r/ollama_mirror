from __future__ import annotations

import asyncio

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from ollama_mirror.api.app import create_app
from ollama_mirror.config import Settings
from ollama_mirror.models import (
    CatalogModel,
    LocalModel,
    MirrorModel,
    ModelTag,
    OllamaDeploymentInventory,
    ProgressEvent,
)
from ollama_mirror.service import MirrorService
from ollama_mirror.webui.state import WebUIState
from ollama_mirror.webui.tree import merge_webui_tree


def _login(client: TestClient, key: str) -> str:
    response = client.post("/api/v1/webui/auth/login", json={"username": "admin", "key": key})
    assert response.status_code == 200
    return response.json()["csrf_token"]


@respx.mock
def test_webui_authentication_tree_and_audit(settings: Settings) -> None:
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None
    respx.get("https://catalog.test/library?sort=popular").respond(200, text="")
    respx.get("http://ollama.test/api/version").mock(side_effect=httpx.ConnectError("connection refused"))
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/webui/").status_code == 200
        page = client.get("/webui/")
        assert "Ollama Mirror" in page.text
        assert page.headers["x-frame-options"] == "DENY"
        assert page.headers["cache-control"] == "no-store"
        assert "default-src 'self'" in page.headers["content-security-policy"]
        assert client.get("/api/v1/webui/tree").status_code == 401
        assert (
            client.post(
                "/api/v1/webui/auth/login",
                json={"username": "admin", "key": "wrong"},
            ).status_code
            == 401
        )
        csrf = _login(client, key)
        assert client.get("/api/v1/webui/auth/me").status_code == 200

        response = client.get("/api/v1/webui/tree")
        assert response.status_code == 200
        data = response.json()
        assert data["models"] == []
        assert data["deployments"][0]["available"] is False
        assert data["warnings"]

        # Cookie authentication alone is not sufficient for a mutation.
        assert client.post("/api/v1/webui/mirror", json={"models": ["qwen3:4b"]}).status_code == 403
        actions = [item["action"] for item in client.get("/api/v1/webui/audit").json()]
        assert "auth.login" in actions

        assert client.post("/api/v1/webui/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        assert client.get("/api/v1/webui/auth/me").status_code == 401


def test_webui_mirror_job_is_audited(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None

    async def fake_pull(
        self,
        refs,
        progress=None,
        force: bool = False,
    ):
        assert progress is not None
        progress(
            ProgressEvent(
                kind="download",
                digest="sha256:" + "a" * 64,
                completed=50,
                total=100,
                message="downloading",
            )
        )
        await asyncio.sleep(0.01)
        progress(
            ProgressEvent(
                kind="download",
                digest="sha256:" + "a" * 64,
                completed=100,
                total=100,
                message="downloaded",
            )
        )
        return []

    monkeypatch.setattr(MirrorService, "pull_to_mirror", fake_pull)
    app = create_app(settings)
    with TestClient(app) as client:
        csrf = _login(client, key)
        response = client.post(
            "/api/v1/webui/mirror",
            json={"models": ["qwen3:4b"]},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 200
        job_id = response.json()["id"]
        for _ in range(100):
            jobs = client.get("/api/v1/webui/jobs").json()
            if jobs[0]["status"] == "succeeded":
                break
        assert jobs[0]["id"] == job_id
        assert jobs[0]["completed_bytes"] == 100
        assert jobs[0]["total_bytes"] == 100
        assert jobs[0]["eta_seconds"] == 0
        entries = client.get("/api/v1/webui/audit").json()
        mirror_entries = [item for item in entries if item["action"] == "mirror.pull"]
        assert mirror_entries
        assert "qwen3:4b" in mirror_entries[0]["detail"]


def test_tree_merges_online_mirror_and_daemon_tags(settings: Settings) -> None:
    catalog = [
        CatalogModel(
            name="qwen3",
            description="test model",
            tags=[
                ModelTag(
                    name="qwen3:4b",
                    model="qwen3",
                    tag="4b",
                    size_bytes=100,
                    size_display="100 B",
                )
            ],
        )
    ]
    mirrored = [
        MirrorModel(
            key="registry.test/library/qwen3:4b",
            name="qwen3",
            tag="4b",
            registry="registry.test",
            manifest_digest="sha256:" + "a" * 64,
            manifest_path="manifests/registry.test/library/qwen3/4b.json",
            size_bytes=200,
        ),
        MirrorModel(
            key="registry.test/library/qwen3:8b",
            name="qwen3",
            tag="8b",
            registry="registry.test",
            manifest_digest="sha256:" + "b" * 64,
            manifest_path="manifests/registry.test/library/qwen3/8b.json",
            size_bytes=300,
        ),
    ]
    inventory = OllamaDeploymentInventory(
        name="default",
        host="http://ollama.test",
        is_default=True,
        available=True,
        model_count=1,
        models=[LocalModel(name="qwen3:4b")],
    )
    stats = MirrorService(settings).store.stats()
    result = merge_webui_tree(
        catalog=catalog,
        mirrored=mirrored,
        inventories=[inventory],
        stats=stats,
        warnings=[],
    )
    model = result.models[0]
    assert model.online and model.tags_loaded
    tags = {tag.tag: tag for tag in model.tags}
    assert set(tags) == {"4b", "8b"}
    assert tags["4b"].online
    assert tags["4b"].mirrored
    assert tags["4b"].deployments == {"default": True}
    assert tags["4b"].size_bytes == 200  # exact mirror size wins over catalog estimate
    assert not tags["8b"].online
    assert tags["8b"].mirrored
    assert tags["8b"].deployments == {"default": False}
