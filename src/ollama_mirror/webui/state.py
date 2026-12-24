"""SQLite-backed credentials, browser sessions and audit history for the WebUI."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from ..config import Settings

PBKDF2_ITERATIONS = 600_000
LOGIN_WINDOW_SECONDS = 5 * 60
LOGIN_FAILURE_LIMIT = 10


@dataclass(frozen=True, slots=True)
class WebUISession:
    username: str
    csrf_token: str
    created_at: float
    expires_at: float


class WebUIState:
    """Persistent WebUI state.

    Connections are short-lived so the object can safely be used through
    ``asyncio.to_thread``. Admin keys and browser session tokens are never
    stored in plaintext.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.path = settings.webui_database
        self._api_key_cache: dict[tuple[str, str], float] = {}
        self._api_key_cache_lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.path.parent, 0o700)
        self._initialize()
        os.chmod(self.path, 0o600)
        self.prune()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._db() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    salt BLOB NOT NULL,
                    key_hash BLOB NOT NULL,
                    iterations INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                    csrf_token TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS sessions_expires_idx
                    ON sessions(expires_at);

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    success INTEGER NOT NULL,
                    ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS audit_timestamp_idx
                    ON audit_log(timestamp);
                CREATE INDEX IF NOT EXISTS audit_login_idx
                    ON audit_log(action, success, timestamp);
                """
            )

    @staticmethod
    def generate_admin_key() -> str:
        return "omr_" + secrets.token_urlsafe(32)

    @staticmethod
    def _hash_key(key: str, salt: bytes, iterations: int) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", key.encode("utf-8"), salt, iterations)

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def bootstrap_admin(self) -> str | None:
        """Create the admin user once and return its key only on creation."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users WHERE username = 'admin'").fetchone():
                return None
            key = self.generate_admin_key()
            self._store_key(db, "admin", key)
        return key

    def reset_admin_key(self) -> str:
        """Replace the admin key and revoke every existing admin session."""
        key = self.generate_admin_key()
        with self._api_key_cache_lock:
            self._api_key_cache.clear()
        with self._db() as db:
            self._store_key(db, "admin", key)
            db.execute("DELETE FROM sessions WHERE username = 'admin'")
            self._audit_db(
                db,
                username="admin",
                action="credential.reset",
                detail="Admin key replaced; all sessions revoked",
                success=True,
            )
        return key

    def _store_key(self, db: sqlite3.Connection, username: str, key: str) -> None:
        now = time.time()
        salt = secrets.token_bytes(16)
        key_hash = self._hash_key(key, salt, PBKDF2_ITERATIONS)
        db.execute(
            """
            INSERT INTO users (
                username, salt, key_hash, iterations, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                salt = excluded.salt,
                key_hash = excluded.key_hash,
                iterations = excluded.iterations,
                updated_at = excluded.updated_at
            """,
            (username, salt, key_hash, PBKDF2_ITERATIONS, now, now),
        )

    def authenticate(self, username: str, key: str) -> bool:
        with self._db() as db:
            row = db.execute(
                "SELECT salt, key_hash, iterations FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        if row is None:
            # Keep a missing-user attempt on the same expensive code path.
            self._hash_key(key, b"ollama-mirror", PBKDF2_ITERATIONS)
            return False
        candidate = self._hash_key(key, row["salt"], row["iterations"])
        return hmac.compare_digest(candidate, row["key_hash"])

    def authenticate_api_key(self, username: str, key: str) -> bool:
        """Verify a Bearer key, caching success only for the current key version.

        API polling should not repeatedly compute PBKDF2. The cache key is a
        SHA-256 digest of the presented key and is invalidated by the user's
        ``updated_at`` value when the key is reset, including by another process.
        """
        with self._db() as db:
            row = db.execute(
                "SELECT salt, key_hash, iterations, updated_at FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        if row is None:
            self._hash_key(key, b"ollama-mirror", PBKDF2_ITERATIONS)
            return False
        cache_key = (username, self._token_hash(key))
        with self._api_key_cache_lock:
            if self._api_key_cache.get(cache_key) == row["updated_at"]:
                return True
        candidate = self._hash_key(key, row["salt"], row["iterations"])
        valid = hmac.compare_digest(candidate, row["key_hash"])
        with self._api_key_cache_lock:
            if valid:
                self._api_key_cache[cache_key] = row["updated_at"]
            else:
                self._api_key_cache.pop(cache_key, None)
        return valid

    def create_session(self, username: str, ip: str = "", user_agent: str = "") -> tuple[str, WebUISession]:
        token = secrets.token_urlsafe(32)
        session = WebUISession(
            username=username,
            csrf_token=secrets.token_urlsafe(24),
            created_at=time.time(),
            expires_at=time.time() + self.settings.webui_session_ttl_hours * 3600,
        )
        with self._db() as db:
            db.execute(
                """
                INSERT INTO sessions (
                    token_hash, username, csrf_token, created_at, expires_at,
                    last_seen_at, ip, user_agent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self._token_hash(token),
                    session.username,
                    session.csrf_token,
                    session.created_at,
                    session.expires_at,
                    session.created_at,
                    ip[:255],
                    user_agent[:512],
                ),
            )
        return token, session

    def get_session(self, token: str) -> WebUISession | None:
        token_hash = self._token_hash(token)
        now = time.time()
        with self._db() as db:
            row = db.execute("SELECT * FROM sessions WHERE token_hash = ?", (token_hash,)).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= now:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                return None
            if now - row["last_seen_at"] >= 60:
                db.execute(
                    "UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                    (now, token_hash),
                )
            return WebUISession(
                username=row["username"],
                csrf_token=row["csrf_token"],
                created_at=row["created_at"],
                expires_at=row["expires_at"],
            )

    def delete_session(self, token: str) -> None:
        with self._db() as db:
            db.execute(
                "DELETE FROM sessions WHERE token_hash = ?",
                (self._token_hash(token),),
            )

    def login_blocked(self, username: str, ip: str) -> bool:
        cutoff = time.time() - LOGIN_WINDOW_SECONDS
        with self._db() as db:
            row = db.execute(
                """
                SELECT COUNT(*) AS count FROM audit_log
                WHERE action = 'auth.login' AND success = 0 AND timestamp >= ?
                  AND (username = ? OR ip = ?)
                """,
                (cutoff, username, ip),
            ).fetchone()
        return bool(row and row["count"] >= LOGIN_FAILURE_LIMIT)

    def audit(
        self,
        *,
        username: str,
        action: str,
        detail: str = "",
        success: bool = True,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        with self._db() as db:
            self._audit_db(
                db,
                username=username,
                action=action,
                detail=detail,
                success=success,
                ip=ip,
                user_agent=user_agent,
            )

    @staticmethod
    def _audit_db(
        db: sqlite3.Connection,
        *,
        username: str,
        action: str,
        detail: str,
        success: bool,
        ip: str = "",
        user_agent: str = "",
    ) -> None:
        db.execute(
            """
            INSERT INTO audit_log (
                timestamp, username, action, detail, success, ip, user_agent
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                time.time(),
                username[:255],
                action[:255],
                detail[:2000],
                int(success),
                ip[:255],
                user_agent[:512],
            ),
        )

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "timestamp": datetime.fromtimestamp(row["timestamp"], UTC).isoformat(),
                "username": row["username"],
                "action": row["action"],
                "detail": row["detail"],
                "success": bool(row["success"]),
                "ip": row["ip"],
                "user_agent": row["user_agent"],
            }
            for row in rows
        ]

    def prune(self) -> None:
        now = time.time()
        cutoff = now - self.settings.webui_audit_retention_days * 86400
        with self._db() as db:
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            db.execute("DELETE FROM audit_log WHERE timestamp < ?", (cutoff,))
