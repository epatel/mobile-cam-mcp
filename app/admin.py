"""Admin page: sign in with MOBILE_CAM_ADMIN_PASSWORD, then create, re-date
and revoke MCP access tokens (app/tokens.py).

Sign-in sessions are random ids kept in this process's memory (a restart signs
everyone out), sent as an HttpOnly, SameSite=Strict cookie scoped to the admin
path. Mutating API calls must also carry an `X-Admin: 1` header, which a
cross-site form cannot send. Failed sign-ins are slowed down and, past
MAX_FAILURES within FAILURE_WINDOW, refused altogether for a while.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from .tokens import TokenStore

log = logging.getLogger("mobile-cam.admin")

COOKIE = "mc_admin"
SESSION_TTL = 12 * 3600
MAX_FAILURES = 10
FAILURE_WINDOW = 15 * 60
MAX_EXPIRY = 10 * 365 * 86400

_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
}


def _json(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=_HEADERS)


def _error(code: str, status: int = 400) -> JSONResponse:
    return _json({"ok": False, "error": code}, status)


def _expiry(value) -> int | None:
    """None (never) or a unix time in the future, within MAX_EXPIRY."""
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("bad expires_at")
    now = time.time()
    if not now < value <= now + MAX_EXPIRY:
        raise ValueError("expires_at must be in the future")
    return int(value)


class Admin:
    def __init__(self, password: str, tokens: TokenStore, public_url: str, page: Path) -> None:
        self.password, self.tokens, self.page = password, tokens, page
        self.mcp_url = public_url.rstrip("/") + "/mcp"
        self.cookie_path = (urlparse(public_url).path.rstrip("/") or "") + "/admin"
        self.secure = public_url.startswith("https://")
        self.sessions: dict[str, float] = {}
        self.failures: deque[float] = deque()

    # ------------------------------------------------------------- sign-in

    def _signed_in(self, request: Request) -> bool:
        sid = request.cookies.get(COOKIE, "")
        exp = self.sessions.get(sid)
        if exp is None:
            return False
        if exp < time.time():
            del self.sessions[sid]
            return False
        return True

    def _locked(self) -> bool:
        cutoff = time.time() - FAILURE_WINDOW
        while self.failures and self.failures[0] < cutoff:
            self.failures.popleft()
        return len(self.failures) >= MAX_FAILURES

    async def login(self, request: Request) -> Response:
        if self._locked():
            return _error("too many attempts, try again later", 429)
        try:
            data = await request.json()
        except ValueError:
            data = {}
        given = data.get("password") if isinstance(data, dict) else None
        if not isinstance(given, str) or not secrets.compare_digest(given.encode(), self.password.encode()):
            self.failures.append(time.time())
            log.warning("admin sign-in failed")
            await asyncio.sleep(1)
            return _error("wrong password", 401)
        now = time.time()
        self.sessions = {s: e for s, e in self.sessions.items() if e > now}
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = now + SESSION_TTL
        log.info("admin signed in")
        resp = _json({"ok": True})
        resp.set_cookie(
            COOKIE, sid, max_age=SESSION_TTL, path=self.cookie_path,
            httponly=True, samesite="strict", secure=self.secure,
        )
        return resp

    async def logout(self, request: Request) -> Response:
        self.sessions.pop(request.cookies.get(COOKIE, ""), None)
        resp = _json({"ok": True})
        resp.delete_cookie(COOKIE, path=self.cookie_path, httponly=True, samesite="strict", secure=self.secure)
        return resp

    # --------------------------------------------------------------- pages

    async def page_view(self, request: Request) -> Response:
        return FileResponse(self.page, headers=_HEADERS)

    def guarded(self, handler):
        """Signed-in only; non-GET also needs the X-Admin header (CSRF)."""

        async def wrapper(request: Request) -> Response:
            if not self._signed_in(request):
                return _error("signed out", 401)
            if request.method != "GET" and request.headers.get("x-admin") != "1":
                return _error("missing X-Admin header", 403)
            return await handler(request)

        return wrapper

    # ----------------------------------------------------------------- api

    async def list_tokens(self, request: Request) -> Response:
        return _json({"ok": True, "mcp_url": self.mcp_url, "tokens": self.tokens.list()})

    async def create_token(self, request: Request) -> Response:
        data = await _body(request)
        name = data.get("name")
        try:
            expires_at = _expiry(data.get("expires_at"))
        except ValueError as e:
            return _error(str(e))
        token, entry = self.tokens.create(name if isinstance(name, str) else "", expires_at)
        log.info("token created")
        return _json({"ok": True, "token": token, "entry": entry})

    async def update_token(self, request: Request) -> Response:
        data = await _body(request)
        try:
            expires_at = _expiry(data.get("expires_at"))
        except ValueError as e:
            return _error(str(e))
        if not self.tokens.set_expiry(_id(request), expires_at):
            return _error("not found or revoked", 404)
        return _json({"ok": True, "entry": self.tokens.get(_id(request))})

    async def revoke_token(self, request: Request) -> Response:
        if not self.tokens.revoke(_id(request)):
            return _error("not found or already revoked", 404)
        log.info("token revoked")
        return _json({"ok": True, "entry": self.tokens.get(_id(request))})

    async def delete_token(self, request: Request) -> Response:
        if not self.tokens.delete(_id(request)):
            return _error("only revoked or expired tokens can be removed", 409)
        return _json({"ok": True})

    def routes(self) -> list[Route]:
        g = self.guarded
        return [
            Route("/admin", self.page_view, methods=["GET"]),
            Route("/admin/api/login", self.login, methods=["POST"]),
            Route("/admin/api/logout", self.logout, methods=["POST"]),
            Route("/admin/api/tokens", g(self.list_tokens), methods=["GET"]),
            Route("/admin/api/tokens", g(self.create_token), methods=["POST"]),
            Route("/admin/api/tokens/{id:int}", g(self.update_token), methods=["PATCH"]),
            Route("/admin/api/tokens/{id:int}", g(self.delete_token), methods=["DELETE"]),
            Route("/admin/api/tokens/{id:int}/revoke", g(self.revoke_token), methods=["POST"]),
        ]


def _id(request: Request) -> int:
    return request.path_params["id"]


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
