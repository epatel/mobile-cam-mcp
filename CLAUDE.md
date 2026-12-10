# mobile-cam MCP

An MCP server that gives an agent a camera: `request_photo` returns a link + QR
code, the user opens it on their phone, takes (and optionally straightens) a
photo, and `get_photo` hands the image to the agent and deletes it. One Python
process serves both the MCP endpoint and the phone page; it runs on the `ai`
VPS behind nginx at `https://ai.memention.net/mobile-cam/`.

## Known stack — use what you already know

These are standard and used the standard way. There are no cards for them: read the code
and apply the usual idioms.

- **MCP Python SDK v1 FastMCP** (`mcp>=1.27,<2`; v2 renamed it to `MCPServer`), `stateless_http=True`, tools in `app/server.py`. Tools return a *list* of `str` / `Image` parts: a `list | str` return annotation makes FastMCP serialize the result to JSON text instead.
- **Starlette** (via FastMCP): phone routes are `@mcp.custom_route` in `app/server.py`; `/static` is mounted onto `mcp.streamable_http_app()` in `build_app()`.
- **Token auth** is a raw ASGI wrapper (`TokenGate`) on `/mcp` only, not FastMCP's OAuth support. Bearer header or `?token=`. It accepts `MOBILE_CAM_TOKEN` or an active token from the admin page (`app/admin.py`, `app/tokens.py`: stdlib `sqlite3`, hashes only).
- **uvicorn**, one process, started by `python -m app.server`.
- **Pillow** for decode/EXIF-rotate/re-encode, **qrcode** for QR (`app/imaging.py`).
- **Phone page**: plain HTML + vanilla ES5-style JS, no build step (`app/static/`). Paths are relative (`../api/`, `../static/`) so the app works under any prefix.
- **Tests**: pytest end-to-end against a real server subprocess with the MCP client (`tests/test_flow.py`), and a plain node script for the aspect math (`tests/aspect.test.js`).

## Commands

- Setup: `make venv` (uv venv in `venv/`, runtime + test deps)
- Test: `make test` (one test: `venv/bin/python -m pytest -q tests/test_flow.py::test_full_flow`)
- Run locally, no auth: `make run` (http://127.0.0.1:8097)
- Deploy: `make deploy`, logs: `make logs`
- Agent tools: `make tools` (ast status), `make tools_update`

## Cards

### Features
- [photo-sessions](cards/photo-sessions.md) — changing request_photo/get_photo, session lifetime, upload handling, or anything that could keep a photo around longer
- [straighten-editor](cards/straighten-editor.md) — touching the phone-side corner editor, the perspective warp, or the aspect-ratio estimate in `crop.js`

### Operations
- [deploy](cards/deploy.md) — deploying, changing nginx/systemd/env on the `ai` server, the admin page and MCP tokens, or debugging the live service

When you commit a change that adds non-obvious logic, settles an architectural choice,
or makes a card above wrong, update or add the card in that commit and keep this index
in sync. Proposed diffs and answers need no card edits. Cards stay self-contained: no
card links to another.

@CARDS.md
