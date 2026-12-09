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

from .imaging import normalize_photo, qr_png, qr_text
from .sessions import SessionStore

logging.basicConfig(
    level=os.environ.get("MOBILE_CAM_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("mobile-cam")

HOST = os.environ.get("MOBILE_CAM_HOST", "127.0.0.1")
PORT = int(os.environ.get("MOBILE_CAM_PORT", "8097"))
PUBLIC_URL = os.environ.get("MOBILE_CAM_PUBLIC_URL", f"http://{HOST}:{PORT}").rstrip("/")
TOKEN = os.environ.get("MOBILE_CAM_TOKEN", "")
MAX_UPLOAD = 20 * 1024 * 1024
MAX_WAIT = 240  # keep below nginx proxy_read_timeout (300s)
STATIC_DIR = Path(__file__).parent / "static"

store = SessionStore()

mcp = FastMCP(
    "mobile-cam",
    instructions=(
        "Take a photo with the user's mobile phone and look at it. Use when "
        "you need to see something physical: a whiteboard, a document, a "
        "screen, a label, a device, a room. Call `request_photo`, show the "
        "user the returned QR code and link, then call `get_photo` to wait "
        "for the image."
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


@mcp.tool()
def request_photo(prompt: str = "") -> list:
    """Start a photo request. Returns a link and a QR code that the user opens
    on their phone to take a photo. ALWAYS show the user the QR code (copy the
    text block verbatim inside a ``` code block) and the link, then call
    `get_photo` with the returned session_id to wait for the photo.

    Args:
        prompt: Short instruction shown on the phone, e.g. "Photo of the
            whiteboard". Optional.
    """
    s = store.create(prompt.strip()[:300])
    url = f"{PUBLIC_URL}/s/{s.id}"
    log.info("session created")
    text = (
        f"session_id: {s.id}\n"
        f"link: {url}\n"
        f"expires in: {-(-s.expires_in // 60)} minutes\n\n"
        "Show the user this QR code (verbatim, in a code block) and the link, "
        "and ask them to scan it with their phone camera:\n\n"
        f"{qr_text(url)}\n\n"
        f"Then call get_photo(session_id=\"{s.id}\") to wait for the photo."
    )
    return [text, Image(data=qr_png(url), format="png")]


@mcp.tool()
async def get_photo(session_id: str, wait_seconds: int = 120) -> list:
    """Wait for the photo from a `request_photo` session and return it. The
    photo is deleted from the server once returned, so it can be fetched
    only once. If it is not ready within wait_seconds, call again.

    Args:
        session_id: The session_id returned by request_photo.
        wait_seconds: How long to wait for the user (0-240, default 120).
    """
    s = store.get(session_id)
    if s is None:
        return ["Unknown or expired session (or the photo was already fetched). Call request_photo again."]
    if s.photo is None:
        try:
            await asyncio.wait_for(s.event.wait(), timeout=max(0, min(wait_seconds, MAX_WAIT)))
        except asyncio.TimeoutError:
            pass
    s = store.take(session_id)
    if s is None:
        still = store.get(session_id)
        if still is None:
            return ["Session expired. Call request_photo again."]
        return [
            f"No photo yet (session expires in {-(-still.expires_in // 60)} min). "
            "The user may still be taking it; call get_photo again to keep waiting."
        ]
    log.info("photo delivered (%dx%d, %d bytes)", s.width, s.height, len(s.photo))
    return [
        Image(data=s.photo, format="jpeg"),
        f"Photo {s.width}x{s.height}. It has now been deleted from the server.",
    ]


# --------------------------------------------------------------- phone pages


@mcp.custom_route("/s/{sid}", methods=["GET"])
async def phone_page(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/session/{sid}", methods=["GET"])
async def session_info(request: Request) -> Response:
    s = store.get(request.path_params["sid"])
    if s is None:
        return JSONResponse({"ok": False}, status_code=404)
    return JSONResponse(
        {"ok": True, "prompt": s.prompt, "expires_in": s.expires_in, "sent": s.photo is not None},
        headers={"Cache-Control": "no-store"},
    )


@mcp.custom_route("/api/upload/{sid}", methods=["POST"])
async def upload(request: Request) -> Response:
    sid = request.path_params["sid"]
    if store.get(sid) is None:
        return JSONResponse({"ok": False, "error": "expired"}, status_code=404)
    if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
        return JSONResponse({"ok": False, "error": "too large"}, status_code=413)
    body = await request.body()
    if len(body) > MAX_UPLOAD:
        return JSONResponse({"ok": False, "error": "too large"}, status_code=413)
    try:
        jpeg, w, h = await asyncio.to_thread(normalize_photo, body)
    except ValueError:
        return JSONResponse({"ok": False, "error": "not an image"}, status_code=400)
    if not store.put_photo(sid, jpeg, w, h):
        return JSONResponse({"ok": False, "error": "expired"}, status_code=404)
    log.info("photo received (%dx%d)", w, h)
    return JSONResponse({"ok": True, "width": w, "height": h})


@mcp.custom_route("/", methods=["GET"])
async def landing(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "landing.html")


# ---------------------------------------------------------------------- app


class TokenGate:
    """Require the shared token on /mcp: `Authorization: Bearer <token>` or
    `?token=<token>` (for clients that cannot set headers)."""

    def __init__(self, app, token: str) -> None:
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp") and self.token:
            headers = dict(scope["headers"])
            auth = headers.get(b"authorization", b"").decode()
            given = auth[7:] if auth.lower().startswith("bearer ") else ""
            if not given:
                from urllib.parse import parse_qs

                given = (parse_qs(scope.get("query_string", b"").decode()).get("token") or [""])[0]
            if not secrets.compare_digest(given.encode(), self.token.encode()):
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
    return TokenGate(app, TOKEN)


def main() -> None:
    if not TOKEN and os.environ.get("MOBILE_CAM_ALLOW_NO_AUTH") != "1":
        raise SystemExit("MOBILE_CAM_TOKEN is not set (set MOBILE_CAM_ALLOW_NO_AUTH=1 for local dev)")
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
