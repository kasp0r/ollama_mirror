from __future__ import annotations

import sqlite3

from ollama_mirror.config import Settings
from ollama_mirror.webui.state import WebUIState


def test_admin_key_sessions_and_audit(settings: Settings) -> None:
    state = WebUIState(settings)
    key = state.bootstrap_admin()
    assert key is not None and key.startswith("omr_")
    assert state.bootstrap_admin() is None
    assert state.path.stat().st_mode & 0o777 == 0o600
    assert state.path.parent.stat().st_mode & 0o777 == 0o700

    with sqlite3.connect(state.path) as db:
        salt, key_hash = db.execute("SELECT salt, key_hash FROM users WHERE username = 'admin'").fetchone()
    assert key.encode() not in salt
    assert key.encode() not in key_hash
    assert state.authenticate("admin", key)
    assert state.authenticate_api_key("admin", key)
    assert state.authenticate_api_key("admin", key)  # cached for repeated polling
    assert not state.authenticate("admin", "wrong-key")
    assert not state.authenticate("nobody", key)

    token, session = state.create_session("admin", "127.0.0.1", "test-agent")
    assert state.get_session(token) == session
    assert state.get_session("not-a-session") is None

    state.audit(
        username="admin",
        action="test.change",
        detail="model=qwen3:4b",
        success=True,
        ip="127.0.0.1",
        user_agent="test-agent",
    )
    entries = state.list_audit()
    assert entries[0]["action"] == "test.change"
    assert entries[0]["user_agent"] == "test-agent"

    replacement = state.reset_admin_key()
    assert replacement != key
    assert state.get_session(token) is None
    assert not state.authenticate("admin", key)
    assert not state.authenticate_api_key("admin", key)
    assert state.authenticate("admin", replacement)
    assert state.authenticate_api_key("admin", replacement)

    # A second state object (another process) invalidates its success cache
    # through the credential version, not through an in-memory reset signal.
    other_process = WebUIState(settings)
    assert other_process.authenticate_api_key("admin", replacement)
    final_key = state.reset_admin_key()
    assert not other_process.authenticate_api_key("admin", replacement)
    assert other_process.authenticate_api_key("admin", final_key)
    assert any(item["action"] == "credential.reset" for item in state.list_audit())
