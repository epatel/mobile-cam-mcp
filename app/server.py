"""Mobile Camera MCP.

Lets an agent ask the user for a photo taken with their phone:

  1. Agent calls `request_photo` -> gets a link + QR code to show the user.
  2. User scans it, takes (and optionally straightens) a photo, sends it.
  3. Agent calls `get_photo` -> receives the image; the server forgets it.

One process serves both the Streamable HTTP MCP endpoint (/mcp, token
protected) and the phone pages (/s/<id>, /api/..., /static/...). Behind nginx
everything lives under https://ai.memention.net/mobile-cam/.

FastMCP runs stateless, but photo sessions live in this process's memory, so
run exactly one worker.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.staticfiles import StaticFiles

from .admin import Admin
from .imaging import normalize_photo, qr_png, qr_text
from .sessions import SessionError, SessionStore
from .tokens import TokenStore

logging.basicConfig(
    level=os.environ.get("MOBILE_CAM_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("mobile-cam")

HOST = os.environ.get("MOBILE_CAM_HOST", "127.0.0.1")
PORT = int(os.environ.get("MOBILE_CAM_PORT", "8097"))
PUBLIC_URL = os.environ.get("MOBILE_CAM_PUBLIC_URL", f"http://{HOST}:{PORT}").rstrip("/")
TOKEN = os.environ.get("MOBILE_CAM_TOKEN", "")
ADMIN_PASSWORD = os.environ.get("MOBILE_CAM_ADMIN_PASSWORD", "")
DB_PATH = os.environ.get("MOBILE_CAM_DB", str(Path(__file__).parent.parent / "data" / "mobile-cam.db"))
MAX_UPLOAD = 20 * 1024 * 1024
MAX_WAIT = 240  # keep below nginx proxy_read_timeout (300s)
STATIC_DIR = Path(__file__).parent / "static"

store = SessionStore()

mcp = FastMCP(
    "mobile-cam",
    instructions=(
        "Take a photo with the user's mobile phone and look at it. Use when "
        "you need to see something physical: a whiteboard, a document, a "
        "screen, a label, a device, a room. Call `request_photo` (pass `shots` "
        "to ask for several named photos, `max_photos` to let the user add "
        "extras), show the user the returned QR code and link, then call "
        "`get_photo` to wait for the images."
    ),
    stateless_http=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=os.environ.get(
            "MOBILE_CAM_ALLOWED_HOSTS", "ai.memention.net,127.0.0.1:*,localhost:*"
        ).split(","),
        allowed_origins=os.environ.get(
            "MOBILE_CAM_ALLOWED_ORIGINS", "https://ai.memention.net"
        ).split(","),
    ),
)


# --------------------------------------------------------------------- tools


def _mins(seconds: int) -> int:
    return -(-seconds // 60)


@mcp.tool()
def request_photo(
    title: str = "",
    shots: list[str] | None = None,
    max_photos: int = 1,
    prompt: str = "",
) -> list:
    """Ask the user for one or more photos taken with their phone. Returns a
    link and a QR code that the user opens on their phone. ALWAYS show the
    user the QR code (copy the text block verbatim inside a ``` code block)
    and the link, then call `get_photo` with the returned session_id.

    Args:
        title: What you need, shown as the heading on the phone, e.g.
            "Photos of the router".
        shots: Optional named photos to take, shown as a checklist, e.g.
            ["Front", "Back", "Serial label"]. Omit for a single photo.
        max_photos: Total photos allowed (1-10). Above len(shots) the user can
            add extra photos with a note. Default 1 (just the one photo, or
            exactly the named shots).
        prompt: Old name for `title`.
    """
    s = store.create((title or prompt).strip()[:300], shots, max_photos)
    url = f"{PUBLIC_URL}/s/{s.id}"
    log.info("session created (%d shots, max %d)", len(s.shots), s.max_photos)
    if len(s.shots) > 1 or s.extras_allowed:
        what = f"shots: {', '.join(s.shots)}"
        if s.extras_allowed:
            what += f" (+ up to {s.extras_allowed} extra)"
        what += "\n"
    else:
        what = ""
    text = (
        f"session_id: {s.id}\n"
        f"link: {url}\n"
        f"{what}"
        f"expires in: {_mins(s.expires_in)} minutes\n\n"
        "Show the user this QR code (verbatim, in a code block) and the link, "
        "and ask them to scan it with their phone camera:\n\n"
        f"{qr_text(url)}\n\n"
        f"Then call get_photo(session_id=\"{s.id}\") to wait for the photos."
    )
    return [text, Image(data=qr_png(url), format="png")]


@mcp.tool()
async def get_photo(session_id: str, wait_seconds: int = 120) -> list:
    """Wait until the user sends the photos of a `request_photo` session and
    return them, each preceded by its label (and the user's note, if any).
    Photos are deleted from the server once returned, so they can be fetched
    only once. If the user is not done within wait_seconds, call again.

    Args:
        session_id: The session_id returned by request_photo.
        wait_seconds: How long to wait for the user (0-240, default 120).
    """
    s = store.get(session_id)
    if s is None:
        return ["Unknown or expired session (or the photos were already fetched). Call request_photo again."]
    if not s.done:
        await _wait(s.event, wait_seconds)
    done = store.take(session_id)
    return _deliver(done) if done else _progress(session_id)


async def _wait(event: asyncio.Event, seconds: int) -> None:
    try:
        await asyncio.wait_for(event.wait(), timeout=max(0, min(seconds, MAX_WAIT)))
    except asyncio.TimeoutError:
        pass


def _progress(session_id: str) -> list:
    """What get_photo says while the user is not done yet."""
    s = store.get(session_id)
    if s is None:
        return ["Session expired. Call request_photo again."]
    taken = [label for _, label, _ in s.taken()]
    progress = f"{len(taken)} taken so far ({', '.join(taken)})" if taken else "none taken yet"
    return [
        f"Not sent yet: {progress}; the user has not tapped Send. Session expires in "
        f"{_mins(s.expires_in)} min. Call get_photo again to keep waiting."
    ]


def _deliver(s) -> list:
    """A header line, then a label line and the image for each photo."""
    photos = s.taken()
    log.info("%d photo(s) delivered (%d bytes)", len(photos), s.size)
    head = f"{len(photos)} photo{'s' if len(photos) != 1 else ''}"
    if s.title:
        head += f" for \"{s.title}\""
    if s.missing():
        head += f". Not taken: {', '.join(s.missing())}"
    out: list = [head + ". They have now been deleted from the server."]
    for _, label, p in photos:
        note = f" — user's note: {p.note}" if p.note else ""
        out += [f"{label} ({p.width}x{p.height}){note}", Image(data=p.jpeg, format="jpeg")]
    return out


# --------------------------------------------------------------- phone pages


def _error(code: str, status: int = 400) -> Response:
    return JSONResponse({"ok": False, "error": code}, status_code=status)


_STATUS = {"expired": 404, "already sent": 409, "server busy": 503}


def _state(s) -> dict:
    return {
        "ok": True,
        "title": s.title,
        "expires_in": s.expires_in,
        "max_photos": s.max_photos,
        "extras_allowed": s.extras_allowed,
        "done": s.done,
        "slots": [
            {
                "slot": sid,
                "label": label,
                "extra": sid.startswith("x"),
                "taken": sid in s.photos,
                **({"width": s.photos[sid].width, "height": s.photos[sid].height} if sid in s.photos else {}),
            }
            for sid, label in s.slots()
        ],
    }


@mcp.custom_route("/s/{sid}", methods=["GET"])
async def phone_page(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/session/{sid}", methods=["GET"])
async def session_info(request: Request) -> Response:
    s = store.get(request.path_params["sid"])
    if s is None:
        return _error("expired", 404)
    return JSONResponse(_state(s), headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/photo/{sid}/{slot}", methods=["GET"])
async def photo_thumb(request: Request) -> Response:
    """Lets the phone show what it already uploaded, e.g. after a reload."""
    s = store.get(request.path_params["sid"])
    p = s.photos.get(request.path_params["slot"]) if s else None
    if p is None:
        return _error("not found", 404)
    return Response(p.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/upload/{sid}/{slot}", methods=["POST"])
async def upload(request: Request) -> Response:
    sid, slot = request.path_params["sid"], request.path_params["slot"]
    if store.get(sid) is None:
        return _error("expired", 404)
    if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
        return _error("too large", 413)
    body = await request.body()
    if len(body) > MAX_UPLOAD:
        return _error("too large", 413)
    try:
        jpeg, w, h = await asyncio.to_thread(normalize_photo, body)
    except ValueError:
        return _error("not an image")
    try:
        slot = store.put_photo(sid, slot, jpeg, w, h)
    except SessionError as e:
        return _error(e.code, _STATUS.get(e.code, 400))
    log.info("photo received (%dx%d)", w, h)
    return JSONResponse({"ok": True, "slot": slot, "width": w, "height": h})


@mcp.custom_route("/api/photo/{sid}/{slot}", methods=["DELETE"])
async def remove_photo(request: Request) -> Response:
    try:
        store.remove_photo(request.path_params["sid"], request.path_params["slot"])
    except SessionError as e:
        return _error(e.code, _STATUS.get(e.code, 400))
    return JSONResponse({"ok": True})


@mcp.custom_route("/api/finish/{sid}", methods=["POST"])
async def finish(request: Request) -> Response:
    try:
        data = await request.json()
    except ValueError:
        data = {}
    notes = data.get("notes") if isinstance(data, dict) else None
    try:
        store.finish(request.path_params["sid"], notes if isinstance(notes, dict) else None)
    except SessionError as e:
        return _error(e.code, _STATUS.get(e.code, 400))
    log.info("session finished")
    return JSONResponse({"ok": True})


@mcp.custom_route("/", methods=["GET"])
async def landing(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "landing.html")


# ---------------------------------------------------------------------- app


class TokenGate:
    """Require a token on /mcp: `Authorization: Bearer <token>` or
    `?token=<token>` (for clients that cannot set headers). Accepted: the
    MOBILE_CAM_TOKEN from the environment, or an active token from the admin
    page. With neither configured (local dev only) /mcp is open."""

    def __init__(self, app, token: str, tokens: TokenStore | None) -> None:
        self.app, self.token, self.tokens = app, token, tokens

    def valid(self, given: str) -> bool:
        if self.token and secrets.compare_digest(given.encode(), self.token.encode()):
            return True
        return self.tokens is not None and self.tokens.check(given)

    async def __call__(self, scope, receive, send):
        guarded = self.token or self.tokens is not None
        if scope["type"] == "http" and scope["path"].startswith("/mcp") and guarded:
            headers = dict(scope["headers"])
            auth = headers.get(b"authorization", b"").decode()
            given = auth[7:] if auth.lower().startswith("bearer ") else ""
            if not given:
                from urllib.parse import parse_qs

                given = (parse_qs(scope.get("query_string", b"").decode()).get("token") or [""])[0]
            if not self.valid(given):
                body = json.dumps({"error": "unauthorized"}).encode()
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b"Bearer"),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def build_app():
    app = mcp.streamable_http_app()
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    tokens = None
    if ADMIN_PASSWORD:
        tokens = TokenStore(DB_PATH)
        admin = Admin(ADMIN_PASSWORD, tokens, PUBLIC_URL, STATIC_DIR / "admin.html")
        app.router.routes[:0] = admin.routes()
    return TokenGate(app, TOKEN, tokens)


def main() -> None:
    if not (TOKEN or ADMIN_PASSWORD) and os.environ.get("MOBILE_CAM_ALLOW_NO_AUTH") != "1":
        raise SystemExit(
            "set MOBILE_CAM_TOKEN and/or MOBILE_CAM_ADMIN_PASSWORD "
            "(or MOBILE_CAM_ALLOW_NO_AUTH=1 for local dev)"
        )
    if ADMIN_PASSWORD and len(ADMIN_PASSWORD) < 12:
        log.warning("MOBILE_CAM_ADMIN_PASSWORD is shorter than 12 characters")
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
