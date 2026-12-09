"""In-memory photo sessions.

A session is created by the `request_photo` tool, filled by the phone's upload,
and destroyed as soon as the agent fetches the photo (or when it expires).
Photos never touch disk.
"""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field

SESSION_TTL = 15 * 60  # seconds a session (and its photo) may live
MAX_SESSIONS = 200


@dataclass
class Session:
    id: str
    prompt: str
    created: float = field(default_factory=time.time)
    photo: bytes | None = None
    width: int = 0
    height: int = 0
    event: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def expired(self) -> bool:
        return time.time() - self.created > SESSION_TTL

    @property
    def expires_in(self) -> int:
        return max(0, int(SESSION_TTL - (time.time() - self.created)))


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def purge(self) -> None:
        for sid in [s.id for s in self._sessions.values() if s.expired]:
            self._sessions.pop(sid, None)

    def create(self, prompt: str) -> Session:
        self.purge()
        if len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda s: s.created)
            self._sessions.pop(oldest.id, None)
        s = Session(id=secrets.token_urlsafe(16), prompt=prompt)
        self._sessions[s.id] = s
        return s

    def get(self, sid: str) -> Session | None:
        s = self._sessions.get(sid)
        if s is None:
            return None
        if s.expired:
            self._sessions.pop(sid, None)
            return None
        return s

    def put_photo(self, sid: str, jpeg: bytes, width: int, height: int) -> bool:
        s = self.get(sid)
        if s is None:
            return False
        s.photo, s.width, s.height = jpeg, width, height
        s.event.set()
        return True

    def take(self, sid: str) -> Session | None:
        """Remove and return a session that has a photo (single use)."""
        s = self.get(sid)
        if s is None or s.photo is None:
            return None
        return self._sessions.pop(sid, None)

    def delete(self, sid: str) -> None:
        self._sessions.pop(sid, None)
