"""End-to-end: real server process, real MCP client, simulated phone."""
from __future__ import annotations

import asyncio
import base64
import io
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-token"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


ADMIN_PASSWORD = "test-admin-password"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(
        os.environ, MOBILE_CAM_PORT=str(port), MOBILE_CAM_TOKEN=TOKEN, MOBILE_CAM_PUBLIC_URL=base,
        MOBILE_CAM_ADMIN_PASSWORD=ADMIN_PASSWORD,
        MOBILE_CAM_DB=str(tmp_path_factory.mktemp("db") / "test.db"),
    )
    proc = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=ROOT, env=env)
    for _ in range(100):
        try:
            httpx.get(base + "/", timeout=0.2)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield base
    proc.terminate()
    proc.wait(5)


def _jpeg_with_exif() -> bytes:
    img = Image.new("RGB", (3000, 2000), (200, 30, 30))
    exif = Image.Exif()
    exif[0x0112] = 6  # orientation: rotate 90° CW
    exif[0x010F] = "SecretPhoneMaker"
    out = io.BytesIO()
    img.save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_mcp_requires_token(server):
    r = httpx.post(server + "/mcp", json={})
    assert r.status_code == 401
    r = httpx.post(server + "/mcp?token=wrong", json={})
    assert r.status_code == 401


def _mcp(server):
    auth = httpx.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"})
    return streamable_http_client(server + "/mcp", http_client=auth)


def _sid(res) -> str:
    return re.search(r"session_id: (\S+)", res.content[0].text).group(1)


def _jpeg(color=(30, 90, 200), size=(800, 600)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "JPEG")
    return out.getvalue()


def test_single_photo_flow(server):
    async def run():
        async with _mcp(server) as (r, w, _):
            async with ClientSession(r, w) as mcp:
                await mcp.initialize()
                tools = {t.name for t in (await mcp.list_tools()).tools}
                assert {"request_photo", "get_photo"} <= tools

                # `prompt` is still accepted as the old name of `title`.
                res = await mcp.call_tool("request_photo", {"prompt": "Photo of the <whiteboard>"})
                text = res.content[0].text
                assert res.content[1].type == "image" and res.content[1].mimeType == "image/png"
                sid = _sid(res)
                link = re.search(r"link: (\S+)", text).group(1)
                assert link == f"{server}/s/{sid}"
                assert "█" in text  # text QR
                assert "shots:" not in text  # single photo: no checklist line

                async with httpx.AsyncClient(base_url=server) as http:
                    page = await http.get(f"/s/{sid}")
                    assert page.status_code == 200 and "cam.js" in page.text
                    info = (await http.get(f"/api/session/{sid}")).json()
                    assert info["title"] == "Photo of the <whiteboard>"
                    assert info["max_photos"] == 1 and info["extras_allowed"] == 0
                    assert info["slots"] == [{"slot": "s0", "label": "Photo", "extra": False, "taken": False}]
                    assert (await http.get("/static/crop.js")).status_code == 200

                    res = await mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 0})
                    assert "none taken yet" in res.content[0].text

                    # Agent waits while the phone uploads and sends.
                    waiter = asyncio.create_task(mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 30}))
                    await asyncio.sleep(0.3)
                    bad = await http.post(f"/api/upload/{sid}/s0", content=b"not an image")
                    assert bad.status_code == 400
                    assert (await http.post(f"/api/finish/{sid}", json={})).json()["error"] == "no photos"
                    up = await http.post(f"/api/upload/{sid}/s0", content=_jpeg_with_exif())
                    assert up.json() == {"ok": True, "slot": "s0", "width": 1045, "height": 1568}
                    # Extras are not allowed in a single-photo session.
                    assert (await http.post(f"/api/upload/{sid}/new", content=_jpeg())).status_code == 400
                    await asyncio.sleep(0.2)
                    assert not waiter.done()  # uploading alone does not deliver
                    assert (await http.post(f"/api/finish/{sid}", json={"notes": {"s0": "left side"}})).json()["ok"]
                    res = await asyncio.wait_for(waiter, 10)

                    head, label, img_part = res.content
                    assert head.text.startswith('1 photo for "Photo of the <whiteboard>"')
                    assert label.text == "Photo (1045x1568) — user's note: left side"
                    assert img_part.type == "image" and img_part.mimeType == "image/jpeg"
                    data = base64.b64decode(img_part.data)
                    assert Image.open(io.BytesIO(data)).size == (1045, 1568)  # EXIF rotation, capped
                    assert b"SecretPhoneMaker" not in data  # metadata stripped

                    # Single use: gone from the server now.
                    assert (await http.get(f"/api/session/{sid}")).status_code == 404
                    res = await mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 0})
                    assert "Unknown or expired" in res.content[0].text
                    assert (await http.post(f"/api/upload/{sid}/s0", content=_jpeg())).status_code == 404

    asyncio.run(run())


def test_shots_and_extras(server):
    async def run():
        async with _mcp(server) as (r, w, _):
            async with ClientSession(r, w) as mcp:
                await mcp.initialize()
                res = await mcp.call_tool("request_photo", {
                    "title": "The router", "shots": ["Front", "Back", " ", "Serial label"], "max_photos": 5,
                })
                assert "shots: Front, Back, Serial label (+ up to 2 extra)" in res.content[0].text
                sid = _sid(res)
                async with httpx.AsyncClient(base_url=server) as http:
                    info = (await http.get(f"/api/session/{sid}")).json()
                    assert [s["label"] for s in info["slots"]] == ["Front", "Back", "Serial label"]
                    assert info["extras_allowed"] == 2

                    up = lambda slot, c: http.post(f"/api/upload/{sid}/{slot}", content=_jpeg(c))
                    assert (await up("s0", (255, 0, 0))).json()["slot"] == "s0"
                    assert (await up("s2", (0, 255, 0))).json()["slot"] == "s2"
                    assert (await up("s9", (0, 0, 0))).json()["error"] == "unknown slot"
                    x0 = (await up("new", (0, 0, 255))).json()["slot"]
                    x1 = (await up("new", (255, 255, 0))).json()["slot"]
                    assert (x0, x1) == ("x0", "x1")
                    assert (await up("new", (0, 0, 0))).json()["error"] == "no more photos allowed"
                    # Remove an extra: its place frees up, and numbering stays in order.
                    assert (await http.delete(f"/api/photo/{sid}/{x0}")).json()["ok"]
                    x2 = (await up("new", (255, 0, 255))).json()["slot"]
                    # Retake replaces.
                    await up("s0", (200, 0, 0))
                    thumb = await http.get(f"/api/photo/{sid}/s0")
                    assert thumb.headers["content-type"] == "image/jpeg"
                    assert Image.open(io.BytesIO(thumb.content)).getpixel((5, 5))[0] < 230

                    info = (await http.get(f"/api/session/{sid}")).json()
                    assert [(s["slot"], s["label"], s["taken"]) for s in info["slots"]] == [
                        ("s0", "Front", True), ("s1", "Back", False), ("s2", "Serial label", True),
                        (x1, "Extra 1", True), (x2, "Extra 2", True),
                    ]

                    res = await mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 0})
                    assert "4 taken so far (Front, Serial label, Extra 1, Extra 2)" in res.content[0].text

                    fin = await http.post(f"/api/finish/{sid}", json={"notes": {x2: "the loose cable", "s1": "ignored"}})
                    assert fin.json()["ok"]
                    assert (await up("s1", (0, 0, 0))).json()["error"] == "already sent"

                res = await mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 5})
                c = res.content
                assert c[0].text.startswith('4 photos for "The router". Not taken: Back.')
                labels = [p.text for p in c[1::2]]
                assert labels == [
                    "Front (800x600)", "Serial label (800x600)", "Extra 1 (800x600)",
                    "Extra 2 (800x600) — user's note: the loose cable",
                ]
                assert all(p.type == "image" for p in c[2::2])

    asyncio.run(run())


def test_limits():
    from app.sessions import MAX_PHOTOS, SessionStore

    store = SessionStore()
    s = store.create("x", [f"shot {i}" for i in range(20)], max_photos=99)
    assert len(s.shots) == MAX_PHOTOS and s.max_photos == MAX_PHOTOS and s.extras_allowed == 0
    s = store.create("x", None, max_photos=0)
    assert s.shots == ["Photo"] and s.max_photos == 1
    s = store.create("x", ["a"], max_photos=4)
    assert s.extras_allowed == 3


def test_token_in_query(server):
    async def run():
        async with streamable_http_client(f"{server}/mcp?token={TOKEN}") as (r, w, _):
            async with ClientSession(r, w) as mcp:
                await mcp.initialize()
                assert (await mcp.list_tools()).tools

    asyncio.run(run())


def _list_tools(server, token) -> int:
    """Status of an MCP request with this token: 200 if it is accepted."""
    r = httpx.post(
        server + "/mcp",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    return r.status_code


def test_admin_tokens(server):
    admin = httpx.Client(base_url=server + "/admin/api/", headers={"X-Admin": "1"})
    assert admin.get("tokens").status_code == 401
    assert admin.post("login", json={"password": "nope"}).status_code == 401
    r = admin.post("login", json={"password": ADMIN_PASSWORD})
    assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower()

    # CSRF guard: mutations need the X-Admin header
    assert admin.post("tokens", json={"name": "x"}, headers={"X-Admin": ""}).status_code == 403

    soon = int(time.time()) + 3600
    r = admin.post("tokens", json={"name": "laptop", "expires_at": soon}).json()
    token, tid = r["token"], r["entry"]["id"]
    assert r["entry"]["status"] == "active" and token.startswith(r["entry"]["prefix"])
    assert token not in admin.get("tokens").text  # only shown once
    assert _list_tools(server, token) == 200
    assert _list_tools(server, TOKEN) == 200  # the .env token still works

    assert admin.patch(f"tokens/{tid}", json={"expires_at": int(time.time()) - 5}).status_code == 400
    assert admin.patch(f"tokens/{tid}", json={"expires_at": None}).json()["entry"]["expires_at"] is None
    assert admin.delete(f"tokens/{tid}").status_code == 409  # still active

    assert admin.post(f"tokens/{tid}/revoke").json()["entry"]["status"] == "revoked"
    assert _list_tools(server, token) == 401
    assert admin.patch(f"tokens/{tid}", json={"expires_at": soon}).status_code == 404
    assert admin.delete(f"tokens/{tid}").status_code == 200
    assert admin.get("tokens").json()["tokens"] == []

    admin.post("logout")
    assert admin.get("tokens").status_code == 401


def test_token_expiry(tmp_path):
    from app.tokens import TokenStore

    store = TokenStore(tmp_path / "t.db")
    token, entry = store.create("old", int(time.time()) + 1)
    assert store.check(token) and not store.check(token + "x") and not store.check("")
    store.db.execute("UPDATE token SET expires_at = ? WHERE id = ?", (int(time.time()) - 1, entry["id"]))
    assert not store.check(token) and store.get(entry["id"])["status"] == "expired"
    assert TokenStore(tmp_path / "t.db").list()[0]["name"] == "old"  # reopening re-runs no migration
