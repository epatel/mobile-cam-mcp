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


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, MOBILE_CAM_PORT=str(port), MOBILE_CAM_TOKEN=TOKEN, MOBILE_CAM_PUBLIC_URL=base)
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


def test_full_flow(server):
    async def run():
        auth = httpx.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"})
        async with streamable_http_client(server + "/mcp", http_client=auth) as (r, w, _):
            async with ClientSession(r, w) as mcp:
                await mcp.initialize()
                tools = {t.name for t in (await mcp.list_tools()).tools}
                assert {"request_photo", "get_photo"} <= tools

                res = await mcp.call_tool("request_photo", {"prompt": "Photo of the <whiteboard>"})
                text = res.content[0].text
                assert res.content[1].type == "image" and res.content[1].mimeType == "image/png"
                sid = re.search(r"session_id: (\S+)", text).group(1)
                link = re.search(r"link: (\S+)", text).group(1)
                assert link == f"{server}/s/{sid}"
                assert "█" in text  # text QR

                async with httpx.AsyncClient(base_url=server) as http:
                    page = await http.get(f"/s/{sid}")
                    assert page.status_code == 200 and "cam.js" in page.text
                    info = (await http.get(f"/api/session/{sid}")).json()
                    assert info["prompt"] == "Photo of the <whiteboard>" and not info["sent"]
                    assert (await http.get("/static/crop.js")).status_code == 200

                    # Nothing yet: short wait returns a "not yet" text.
                    res = await mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 0})
                    assert "No photo yet" in res.content[0].text

                    # Agent waits while the phone uploads.
                    waiter = asyncio.create_task(mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 30}))
                    await asyncio.sleep(0.5)
                    bad = await http.post(f"/api/upload/{sid}", content=b"not an image")
                    assert bad.status_code == 400
                    up = await http.post(f"/api/upload/{sid}", content=_jpeg_with_exif())
                    assert up.json() == {"ok": True, "width": 1045, "height": 1568}
                    res = await asyncio.wait_for(waiter, 10)

                    img_part = res.content[0]
                    assert img_part.type == "image" and img_part.mimeType == "image/jpeg"
                    data = base64.b64decode(img_part.data)
                    img = Image.open(io.BytesIO(data))
                    assert img.size == (1045, 1568)  # EXIF rotation applied, capped at 1568
                    assert b"SecretPhoneMaker" not in data  # metadata stripped

                    # Single use: gone from the server now.
                    assert (await http.get(f"/api/session/{sid}")).status_code == 404
                    res = await mcp.call_tool("get_photo", {"session_id": sid, "wait_seconds": 0})
                    assert "Unknown or expired" in res.content[0].text
                    up = await http.post(f"/api/upload/{sid}", content=_jpeg_with_exif())
                    assert up.status_code == 404

    asyncio.run(run())


def test_token_in_query(server):
    async def run():
        async with streamable_http_client(f"{server}/mcp?token={TOKEN}") as (r, w, _):
            async with ClientSession(r, w) as mcp:
                await mcp.initialize()
                assert (await mcp.list_tools()).tools

    asyncio.run(run())
