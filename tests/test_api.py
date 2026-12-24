from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ollama_mirror.api.app import create_app
from ollama_mirror.config import Settings
from ollama_mirror.webui.state import WebUIState


def _auth_headers(settings: Settings) -> dict[str, str]:
    key = WebUIState(settings).bootstrap_admin()
    assert key is not None
    return {"Authorization": f"Bearer {key}"}


def test_health_and_mirror_endpoints(settings: Settings) -> None:
    headers = _auth_headers(settings)
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        config = client.get("/api/v1/config", headers=headers)
        assert config.status_code == 200
        assert config.json()["mirror_dir"] == str(settings.mirror_dir)
        assert client.get("/api/v1/mirror/models", headers=headers).json() == []
        stats = client.get("/api/v1/mirror/stats", headers=headers).json()
        assert stats["model_count"] == 0
        assert client.get("/api/v1/jobs", headers=headers).json() == []
        assert client.get("/api/v1/jobs/missing", headers=headers).status_code == 404


def test_api_bearer_authentication(settings: Settings) -> None:
    headers = _auth_headers(settings)
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/v1/config").status_code == 401
        assert client.get("/api/v1/config", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/api/v1/config", headers=headers).status_code == 200


def test_api_auth_can_be_disabled_for_local_development(settings: Settings) -> None:
    settings = settings.model_copy(update={"api_auth_required": False})
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/v1/config").status_code == 200


def test_remote_bind_requires_auth_or_explicit_insecure_override(
    settings: Settings,
) -> None:
    insecure = settings.model_copy(update={"api_host": "0.0.0.0", "api_auth_required": False})
    with pytest.raises(RuntimeError, match="unauthenticated non-loopback"):
        create_app(insecure)
    allowed = insecure.model_copy(update={"api_allow_insecure_remote": True})
    assert create_app(allowed) is not None


def test_openapi(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/openapi.json")
        assert response.status_code == 200
        paths = response.json()["paths"]
        assert "/api/v1/mirror/pull" in paths
        assert "/api/v1/mirror/import" in paths
        assert "/api/v1/catalog/models" in paths
        assert "/api/v1/ollama/deployments" in paths


def test_named_deployments_endpoint(settings: Settings) -> None:
    settings = settings.model_copy(update={"ollama_deployments": {"office": "http://office.test"}})
    headers = _auth_headers(settings)
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/ollama/deployments?check=false", headers=headers)
        assert response.status_code == 200
        assert response.json() == [
            {
                "name": "default",
                "host": "http://ollama.test",
                "is_default": True,
                "available": None,
                "version": None,
                "model_count": None,
                "error": None,
            },
            {
                "name": "office",
                "host": "http://office.test",
                "is_default": False,
                "available": None,
                "version": None,
                "model_count": None,
                "error": None,
            },
        ]
        assert client.get("/api/v1/config", headers=headers).json()["ollama_deployments"] == {
            "office": "http://office.test"
        }

        response = client.post(
            "/api/v1/mirror/import",
            json={"models": ["qwen3:4b"], "targets": ["missing"]},
            headers=headers,
        )
        assert response.status_code == 400
        assert "Unknown Ollama deployment" in response.json()["detail"]


def test_invalid_model_reference_returns_400(settings: Settings) -> None:
    headers = _auth_headers(settings)
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post("/api/v1/mirror/pull", json={"models": ["bad name"]}, headers=headers)
        assert response.status_code == 400
        assert "Invalid model name" in response.json()["detail"]


def test_unknown_job_websocket_is_closed(settings: Settings) -> None:
    headers = _auth_headers(settings)
    app = create_app(settings)
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDisconnect) as exc_info,
            client.websocket_connect("/api/v1/jobs/missing/events", headers=headers),
        ):
            pass
        assert exc_info.value.code == 1008
