"""In-memory photo sessions.

A session is created by the `request_photo` tool. The phone fills its slots
(the named shots the agent asked for, plus optional extras), then finishes
it. The agent's `get_photo` waits for that finish, takes every photo, and
the session is destroyed. Sessions also expire. Photos never touch disk.

Slot ids: "s0".."sN" for the requested shots, "x0", "x1", ... for extras.
"""
from __future__ import annotations

import asyncio
import itertools
import secrets
import time
from dataclasses import dataclass, field

SESSION_TTL = 15 * 60  # seconds a session (and its photos) may live
MAX_SESSIONS = 200
MAX_PHOTOS = 10  # per session (each costs the agent ~1.5k tokens)
MAX_TOTAL_BYTES = 256 * 1024 * 1024  # all photos of all sessions
MAX_LABEL = 80
MAX_NOTE = 300


class SessionError(Exception):
    """A request the session cannot accept. `code` is sent to the phone."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Photo:
    jpeg: bytes
    width: int
    height: int
    note: str = ""


@dataclass
class Session:
    id: str
    title: str
    shots: list[str]
    max_photos: int
    created: float = field(default_factory=time.time)
    photos: dict[str, Photo] = field(default_factory=dict)
    extras: list[str] = field(default_factory=list)  # extra slot ids, in order
    done: bool = False
    event: asyncio.Event = field(default_factory=asyncio.Event)
    _extra_ids: itertools.count = field(default_factory=itertools.count)

    @property
    def expired(self) -> bool:
        return time.time() - self.created > SESSION_TTL

    @property
    def expires_in(self) -> int:
        return max(0, int(SESSION_TTL - (time.time() - self.created)))

    @property
    def size(self) -> int:
        return sum(len(p.jpeg) for p in self.photos.values())

    @property
    def extras_allowed(self) -> int:
        return self.max_photos - len(self.shots)

    def slots(self) -> list[tuple[str, str]]:
        """(slot id, label) for every slot, in delivery order."""
        out = [(f"s{i}", label) for i, label in enumerate(self.shots)]
        out += [(sid, f"Extra {n}") for n, sid in enumerate(self.extras, start=1)]
        return out

    def missing(self) -> list[str]:
        return [label for sid, label in self.slots() if sid.startswith("s") and sid not in self.photos]

    def taken(self) -> list[tuple[str, str, Photo]]:
        return [(sid, label, self.photos[sid]) for sid, label in self.slots() if sid in self.photos]


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}

    def purge(self) -> None:
        for sid in [s.id for s in self._sessions.values() if s.expired]:
            self._sessions.pop(sid, None)

    def total_bytes(self) -> int:
        return sum(s.size for s in self._sessions.values())

    def create(self, title: str, shots: list[str] | None = None, max_photos: int = 1) -> Session:
        self.purge()
        if len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda s: s.created)
            self._sessions.pop(oldest.id, None)
        clean = [s.strip()[:MAX_LABEL] for s in (shots or []) if s and s.strip()][:MAX_PHOTOS]
        if not clean:
            clean = ["Photo"]
        limit = min(MAX_PHOTOS, max(max_photos, len(clean), 1))
        s = Session(id=secrets.token_urlsafe(16), title=title, shots=clean, max_photos=limit)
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

    def _open(self, sid: str) -> Session:
        s = self.get(sid)
        if s is None:
            raise SessionError("expired")
        if s.done:
            raise SessionError("already sent")
        return s

    def put_photo(self, sid: str, slot: str, jpeg: bytes, width: int, height: int) -> str:
        """Store a photo in `slot` (replacing what was there), or in a new
        extra slot when `slot` is "new". Returns the slot id used."""
        s = self._open(sid)
        old = s.photos.get(slot)
        if self.total_bytes() - (len(old.jpeg) if old else 0) + len(jpeg) > MAX_TOTAL_BYTES:
            raise SessionError("server busy")
        if slot == "new":
            if len(s.extras) >= s.extras_allowed:
                raise SessionError("no more photos allowed")
            slot = f"x{next(s._extra_ids)}"
            s.extras.append(slot)
        elif slot not in dict(s.slots()):
            raise SessionError("unknown slot")
        note = old.note if old else ""
        s.photos[slot] = Photo(jpeg, width, height, note)
        return slot

    def remove_photo(self, sid: str, slot: str) -> None:
        """Clear a shot slot, or drop an extra slot entirely."""
        s = self._open(sid)
        s.photos.pop(slot, None)
        if slot in s.extras:
            s.extras.remove(slot)

    def finish(self, sid: str, notes: dict[str, str] | None = None) -> Session:
        s = self._open(sid)
        if not s.photos:
            raise SessionError("no photos")
        for slot, text in (notes or {}).items():
            if slot in s.photos and isinstance(text, str):
                s.photos[slot].note = text.strip()[:MAX_NOTE]
        s.done = True
        s.event.set()
        return s

    def take(self, sid: str) -> Session | None:
        """Remove and return a finished session (single use)."""
        s = self.get(sid)
        if s is None or not s.done:
            return None
        return self._sessions.pop(sid, None)
