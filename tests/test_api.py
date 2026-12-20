from __future__ import annotations

from fastapi.testclient import TestClient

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


def test_invalid_model_reference_returns_400(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post("/api/v1/mirror/pull", json={"models": ["bad name"]})
        assert response.status_code == 400
        assert "Invalid model name" in response.json()["detail"]
