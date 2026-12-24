from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ollama_mirror.api.app import create_app
from ollama_mirror.config import Settings


def test_health_and_mirror_endpoints(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        config = client.get("/api/v1/config")
        assert config.status_code == 200
        assert config.json()["mirror_dir"] == str(settings.mirror_dir)
        assert client.get("/api/v1/mirror/models").json() == []
        stats = client.get("/api/v1/mirror/stats").json()
        assert stats["model_count"] == 0
        assert client.get("/api/v1/jobs").json() == []
        assert client.get("/api/v1/jobs/missing").status_code == 404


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
    settings = settings.model_copy(
        update={"ollama_deployments": {"office": "http://office.test"}}
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/v1/ollama/deployments?check=false")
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
        assert client.get("/api/v1/config").json()["ollama_deployments"] == {
            "office": "http://office.test"
        }

        response = client.post(
            "/api/v1/mirror/import",
            json={"models": ["qwen3:4b"], "targets": ["missing"]},
        )
        assert response.status_code == 400
        assert "Unknown Ollama deployment" in response.json()["detail"]


def test_invalid_model_reference_returns_400(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post("/api/v1/mirror/pull", json={"models": ["bad name"]})
        assert response.status_code == 400
        assert "Invalid model name" in response.json()["detail"]


def test_unknown_job_websocket_is_closed(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDisconnect) as exc_info,
            client.websocket_connect("/api/v1/jobs/missing/events"),
        ):
            pass
        assert exc_info.value.code == 1008
