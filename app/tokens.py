"""MCP access tokens managed from the admin page, kept in SQLite.

Only a SHA-256 of each token is stored, plus a short prefix so the admin can
tell tokens apart; the token itself is shown once, when it is created. A token
is valid while it is neither revoked nor past its expiry (NULL = never).
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import time
from pathlib import Path

MIGRATIONS = [
    """CREATE TABLE token (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        prefix TEXT NOT NULL,
        hash TEXT NOT NULL UNIQUE,
        created_at INTEGER NOT NULL,
        expires_at INTEGER,
        revoked_at INTEGER,
        last_used_at INTEGER
    )""",
]

MAX_NAME = 80
LAST_USED_RESOLUTION = 60  # seconds; avoids a write on every MCP request


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError(
            f"token database schema is version {version}, but this code knows only "
            f"{len(MIGRATIONS)}: it was written by newer code"
        )
    for i, sql in enumerate(MIGRATIONS[version:], start=version):
        try:
            conn.executescript(f"BEGIN; {sql}; PRAGMA user_version = {i + 1}; COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _status(row: sqlite3.Row, now: int) -> str:
    if row["revoked_at"]:
        return "revoked"
    if row["expires_at"] is not None and row["expires_at"] <= now:
        return "expired"
    return "active"


class TokenStore:
    def __init__(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        os.chmod(path, 0o600)
        migrate(self.db)

    def create(self, name: str, expires_at: int | None) -> tuple[str, dict]:
        """Returns the new token (the only time it is available) and its entry."""
        token = "mc_" + secrets.token_urlsafe(32)
        cur = self.db.execute(
            "INSERT INTO token (name, prefix, hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (name.strip()[:MAX_NAME] or "unnamed", token[:7], _hash(token), int(time.time()), expires_at),
        )
        return token, self.get(cur.lastrowid)

    def get(self, token_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM token WHERE id = ?", (token_id,)).fetchone()
        return self._entry(row, int(time.time())) if row else None

    def list(self) -> list[dict]:
        now = int(time.time())
        rows = self.db.execute("SELECT * FROM token ORDER BY created_at DESC, id DESC")
        return [self._entry(r, now) for r in rows]

    def set_expiry(self, token_id: int, expires_at: int | None) -> bool:
        cur = self.db.execute(
            "UPDATE token SET expires_at = ? WHERE id = ? AND revoked_at IS NULL",
            (expires_at, token_id),
        )
        return cur.rowcount == 1

    def revoke(self, token_id: int) -> bool:
        cur = self.db.execute(
            "UPDATE token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (int(time.time()), token_id),
        )
        return cur.rowcount == 1

    def delete(self, token_id: int) -> bool:
        """Remove a token from the list; only once it no longer works."""
        cur = self.db.execute(
            "DELETE FROM token WHERE id = ? AND (revoked_at IS NOT NULL "
            "OR (expires_at IS NOT NULL AND expires_at <= ?))",
            (token_id, int(time.time())),
        )
        return cur.rowcount == 1

    def check(self, token: str) -> bool:
        if not token:
            return False
        now = int(time.time())
        row = self.db.execute("SELECT * FROM token WHERE hash = ?", (_hash(token),)).fetchone()
        if row is None or _status(row, now) != "active":
            return False
        if (row["last_used_at"] or 0) < now - LAST_USED_RESOLUTION:
            self.db.execute("UPDATE token SET last_used_at = ? WHERE id = ?", (now, row["id"]))
        return True

    @staticmethod
    def _entry(row: sqlite3.Row, now: int) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "prefix": row["prefix"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "revoked_at": row["revoked_at"],
            "last_used_at": row["last_used_at"],
            "status": _status(row, now),
        }
