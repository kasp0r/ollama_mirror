from __future__ import annotations

import pytest
from textual.widgets import DataTable

from ollama_mirror.catalog import OllamaCatalog
from ollama_mirror.config import Settings
from ollama_mirror.service import MirrorService
from ollama_mirror.tui.app import MirrorApp


@pytest.mark.asyncio
async def test_tui_mounts(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return []

    async def fake_local(self) -> list:
        return []

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(MirrorService, "daemon_models", fake_local)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.query_one("#models", DataTable).row_count == 0
        assert app.title == "Ollama Mirror"