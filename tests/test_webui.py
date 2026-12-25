from __future__ import annotations

import asyncio
import hashlib
import io
import tarfile
import time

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
    TransferResult,
)
from ollama_mirror.service import MirrorService
from ollama_mirror.webui.state import WebUIState
from ollama_mirror.webui.tree import merge_webui_tree


def _login(client: TestClient, key: str) -> str:
    response = client.post("/api/v1/webui/auth/login", json={"username": "admin", "key": key})
    assert response.status_code == 200
    return response.json()["csrf_token"]


def _wait_for_job(client: TestClient, job_id: str) -> dict:
    for _ in range(100):
        jobs = client.get("/api/v1/webui/jobs").json()
        job = next(item for item in jobs if item["id"] == job_id)
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            assert job["status"] == "succeeded", job.get("error")
            return job
        time.sleep(0.01)
    raise AssertionError(f"Job {job_id} did not finish")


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


def test_webui_backup_streams_download_and_audits(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None
    payload = b"small-but-streamed-backup"

    async def fake_backup(self, output, refs=None, force: bool = False, verify: bool = False, progress=None):
        output.write_bytes(payload)
        if progress:
            progress(
                ProgressEvent(
                    kind="backup",
                    completed=len(payload),
                    total=len(payload),
                    message="backed up",
                )
            )
        return output

    monkeypatch.setattr(MirrorService, "backup_mirror", fake_backup)
    app = create_app(settings)
    with TestClient(app) as client:
        csrf = _login(client, key)
        response = client.post(
            "/api/v1/webui/backup",
            json={"models": [], "verify": True},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 200
        job = _wait_for_job(client, response.json()["id"])
        archive = job["result"]["archive"]
        assert archive["size_bytes"] == len(payload)

        download = client.get(archive["download_url"])
        assert download.status_code == 200
        assert download.content == payload
        assert download.headers["content-length"] == str(len(payload))
        assert "attachment" in download.headers["content-disposition"]
        partial = client.get(archive["download_url"], headers={"Range": "bytes=0-4"})
        assert partial.status_code == 206
        assert partial.content == payload[:5]
        assert partial.headers["content-range"].endswith(f"/{len(payload)}")
        actions = [item["action"] for item in client.get("/api/v1/webui/audit").json()]
        assert "backup.create" in actions
        assert "backup.download" in actions

        client.cookies.clear()
        assert client.get(archive["download_url"]).status_code == 401


def test_webui_restore_streams_upload_and_cleans_temporary_file(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None
    payload = b"large-restore-chunk" * 250_000  # 4.75 MB, multiple streamed chunks
    received = {}
    upload_path = None

    async def fake_restore(self, archive, refs=None, force: bool = False, progress=None):
        nonlocal upload_path
        upload_path = archive
        received["data"] = archive.read_bytes()
        return [
            TransferResult(
                key="registry.test/library/qwen3:4b",
                model="qwen3:4b",
                reference="registry.test/library/qwen3:4b",
                status="restored",
            )
        ]

    monkeypatch.setattr(MirrorService, "restore_mirror", fake_restore)
    app = create_app(settings)
    with TestClient(app) as client:
        csrf = _login(client, key)
        midpoint = len(payload) // 2
        response = client.post(
            "/api/v1/webui/restore?name=backup.tar",
            content=iter((payload[:midpoint], payload[midpoint:])),
            headers={"X-CSRF-Token": csrf, "Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200
        job = _wait_for_job(client, response.json()["id"])
        assert received["data"] == payload
        assert upload_path is not None and not upload_path.exists()
        assert job["result"]["upload"]["size_bytes"] == len(payload)
        assert job["result"]["upload"]["sha256"] == hashlib.sha256(payload).hexdigest()
        assert job["result"]["results"][0]["status"] == "restored"
        actions = [item["action"] for item in client.get("/api/v1/webui/audit").json()]
        assert "mirror.restore" in actions


def test_webui_restore_enforces_upload_limit(settings: Settings) -> None:
    settings = settings.model_copy(update={"webui_max_upload_bytes": 10})
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None
    app = create_app(settings)
    with TestClient(app) as client:
        csrf = _login(client, key)
        response = client.post(
            "/api/v1/webui/restore?name=too-large.tar",
            content=b"more-than-ten-bytes",
            headers={"X-CSRF-Token": csrf, "Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 413
        assert client.get("/api/v1/webui/jobs").json() == []


def test_webui_backup_restore_round_trip_with_real_store(settings: Settings) -> None:
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None
    app = create_app(settings)
    with TestClient(app) as client:
        csrf = _login(client, key)
        response = client.post(
            "/api/v1/webui/backup",
            json={"models": [], "verify": True},
            headers={"X-CSRF-Token": csrf},
        )
        backup = _wait_for_job(client, response.json()["id"])
        archive = backup["result"]["archive"]
        downloaded = client.get(archive["download_url"])
        assert downloaded.status_code == 200
        with tarfile.open(fileobj=io.BytesIO(downloaded.content)) as archive_file:
            assert {"backup.json", "index.json"} <= set(archive_file.getnames())

        response = client.post(
            "/api/v1/webui/restore?name=round-trip.tar",
            content=downloaded.content,
            headers={"X-CSRF-Token": csrf, "Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200
        restored = _wait_for_job(client, response.json()["id"])
        assert restored["result"]["results"] == []
        assert restored["result"]["upload"]["size_bytes"] == len(downloaded.content)


def test_webui_config_get_validate_save_and_audit(
    settings: Settings, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ollama_mirror.config import CONFIG_FILE_ENV
    from ollama_mirror.config_service import read_config_data

    config_path = tmp_path / "config.toml"
    monkeypatch.setenv(CONFIG_FILE_ENV, str(config_path))
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None
    app = create_app(settings)
    with TestClient(app) as client:
        csrf = _login(client, key)
        response = client.get("/api/v1/webui/config")
        assert response.status_code == 200
        payload = response.json()
        assert payload["path"] == str(config_path)
        assert any(field["name"] == "ollama_host" for field in payload["fields"])
        values = {field["name"]: field["value"] for field in payload["fields"]}
        assert values["ollama_host"] == "http://ollama.test"

        # Invalid port fails cleanly and is audited.
        values["api_port"] = "70000"
        invalid = client.post(
            "/api/v1/webui/config/validate?check_network=false",
            json={"values": values},
            headers={"X-CSRF-Token": csrf},
        )
        assert invalid.status_code == 200
        assert invalid.json()["valid"] is False

        # Save a valid complete editable set.
        values["api_port"] = "9000"
        saved = client.post(
            "/api/v1/webui/config",
            json={"values": values},
            headers={"X-CSRF-Token": csrf},
        )
        assert saved.status_code == 200
        assert saved.json()["restart_required"] is True
        assert read_config_data(config_path)["api_port"] == 9000

        valid = client.post(
            "/api/v1/webui/config/validate?check_network=false",
            json={"values": values},
            headers={"X-CSRF-Token": csrf},
        )
        assert valid.status_code == 200
        assert valid.json()["valid"] is True
        actions = [item["action"] for item in client.get("/api/v1/webui/audit").json()]
        assert {"config.view", "config.validate", "config.update"} <= set(actions)
