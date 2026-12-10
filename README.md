# mobile-cam MCP

[![Code health](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/epatel/mobile-cam-mcp/badges/aihealth.json)](https://github.com/epatel/mobile-cam-mcp/actions/workflows/health.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

<a href="https://claude.ai"><img src="made-with-claude.png" height="32" alt="Made with Claude"></a>

Gives an agent a camera: your phone. The agent asks for a photo, shows a QR
code, you scan it, take (and optionally straighten) a photo, and the agent
gets the image. The server forgets it as soon as the agent has it.

Live at `https://ai.memention.net/mobile-cam/` (MCP endpoint `/mobile-cam/mcp`).

```mermaid
sequenceDiagram
  participant A as Agent
  participant S as mobile-cam server
  participant P as Phone
  A->>S: request_photo(title, shots, max_photos)
  S-->>A: session_id, link, QR (text + PNG)
  A-->>P: user scans QR shown in chat
  P->>S: GET /s/<id> (page), POST /api/upload/<id>/<slot> per photo
  P->>S: POST /api/finish/<id> (notes) — "Send"
  A->>S: get_photo(session_id) — long-polls ≤240s
  S-->>A: label + JPEG per photo (≤1568px, no EXIF) — then deleted
  P->>S: polls /api/session/<id> → 404 = "Delivered"
```

## Tools

| Tool | What it does |
|---|---|
| `request_photo(title="", shots=None, max_photos=1)` | Creates a 15-minute single-use session. `shots` names the photos to take (a checklist on the phone); `max_photos` above `len(shots)` lets the user add extra photos (at most 10 in all). Returns the link, a Unicode QR code to paste into the chat, and a PNG QR. `prompt` still works as the old name of `title`. |
| `get_photo(session_id, wait_seconds=120)` | Waits until the user taps Send (max 240s per call; call again to keep waiting, and it reports progress such as "2 taken so far"). Returns each photo after its label and the user's note, names any shot that was skipped, and deletes everything. |

```python
request_photo(title="The router", shots=["Front", "Back", "Serial label"], max_photos=5)
# get_photo → "4 photos for "The router". Not taken: Back."
#             "Front (1568x1176)", <image>, "Serial label (...)", <image>,
#             "Extra 1 (...) — user's note: the loose cable", <image>, ...
```

## Phone page

- **One photo** (the default): a shutter button, preview, Send.
- **Several photos**: a checklist of the named shots. Each photo is taken (rear camera, or
  from the library), previewed, optionally straightened, and uploaded right away.
  Retake replaces it; each photo can get a short note for the agent. **Add extra photo**
  adds photos the agent didn't ask for, up to `max_photos`. **Send** finishes; if a
  named shot is missing it asks once ("Send without Back?").
- **Straighten**: drag four corner knobs (offset from the corner so your finger
  doesn't hide it; a loupe magnifies the corner while dragging). The quad is
  warped to a rectangle whose **aspect ratio is recovered from the
  perspective** (Zhang & He's whiteboard method: the focal length is solved
  from the quad, then the true width/height), so a tilted A4 page comes out
  A4-shaped. It falls back to averaging edge lengths when the geometry is
  degenerate. Tested in `tests/aspect.test.js`.
- After sending, the page shows "Delivered" once the agent has fetched the photos.

## Privacy

- Photos are kept only in process memory, never on disk, and deleted on
  fetch or after 15 minutes.
- Uploads are re-encoded server-side (EXIF rotation applied, then all
  metadata including GPS is dropped) and capped at 1568px on the long edge,
  the size Claude actually looks at.
- nginx access logging is off for `/mobile-cam/` (URLs hold tokens and session ids).

## Connect a client

Get a token from the admin page, https://ai.memention.net/mobile-cam/admin
(sign in with the admin password): generate one per client, with an expiry,
and revoke it when that client is gone. The page shows the token once, with a
ready-made `mcpServers` JSON to copy. The shared token in the server's `.env`
also still works:

```sh
TOKEN=$(ssh ai 'grep ^MOBILE_CAM_TOKEN= /home/epatel/mobile-cam/.env | cut -d= -f2-')
claude mcp add --transport http mobile-cam https://ai.memention.net/mobile-cam/mcp \
  --header "Authorization: Bearer $TOKEN"
```

Or as JSON, in the `mcpServers` config that most clients read (`.mcp.json` in
a project, `~/.claude.json`, Cursor, VS Code, ...):

```json
{
  "mcpServers": {
    "mobile-cam": {
      "type": "http",
      "url": "https://ai.memention.net/mobile-cam/mcp",
      "headers": {
        "Authorization": "Bearer <token>"
      }
    }
  }
}
```

Clients that only start local (stdio) servers, such as Claude Desktop's
`claude_desktop_config.json`, can reach it via
[`mcp-remote`](https://www.npmjs.com/package/mcp-remote):

```json
{
  "mcpServers": {
    "mobile-cam": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote",
        "https://ai.memention.net/mobile-cam/mcp",
        "--header", "Authorization: Bearer <token>"
      ]
    }
  }
}
```

Clients that can't set headers (e.g. claude.ai custom connectors) can use
`https://ai.memention.net/mobile-cam/mcp?token=<token>`.

Keep the token out of files you commit: a `.mcp.json` with a real token
belongs in `.gitignore`, or use `${MOBILE_CAM_TOKEN}` (Claude Code expands
environment variables in `.mcp.json`).

## Development

```sh
make venv   # local venv with deps + test deps
make test   # aspect-ratio math (node) + end-to-end MCP flow (pytest)
make run    # local server on :8097 without auth
make deploy # rsync to ai, pip install, restart service
make logs
```

Code: `app/server.py` (FastMCP tools + phone routes + token gate),
`app/sessions.py` (in-memory sessions), `app/imaging.py` (re-encode, QR),
`app/admin.py` + `app/tokens.py` (admin page, tokens in SQLite),
`app/static/` (phone page; `crop.js` is the straighten editor, adapted from
record-play-request).

## Hosting it yourself

What an agent (or a person) needs to know to run it somewhere else:

- **Process:** Python 3.11+, `pip install -r requirements.txt` in a venv, then
  `python -m app.server`. It is one uvicorn process serving both the MCP endpoint
  (`/mcp`, Streamable HTTP, stateless) and the phone page (`/s/<id>`, `/api/...`,
  `/static/...`). Run **exactly one** process: photo sessions live in memory.
- **Config** (environment, e.g. an `.env` read by systemd):

  | Variable | Meaning |
  |---|---|
  | `MOBILE_CAM_TOKEN` | Shared secret for `/mcp` (Bearer header or `?token=`). Optional if the admin page is on. |
  | `MOBILE_CAM_ADMIN_PASSWORD` | Turns on the admin page at `/admin`, where you generate, re-date and revoke tokens. At least 12 characters. One of this and `MOBILE_CAM_TOKEN` is required. |
  | `MOBILE_CAM_DB` | SQLite file for the admin page's tokens (only hashes are stored), default `data/mobile-cam.db`. Keep it out of deploys that delete files. |
  | `MOBILE_CAM_PUBLIC_URL` | Public base URL, used to build the phone links in the QR codes, e.g. `https://example.org/mobile-cam`. |
  | `MOBILE_CAM_ALLOWED_HOSTS` | Host names accepted on `/mcp`. **Set it to your domain**: the default only allows `ai.memention.net`, so anything else gets `421 Misdirected Request`. |
  | `MOBILE_CAM_ALLOWED_ORIGINS` | Allowed `Origin` values, e.g. `https://example.org`. |
  | `MOBILE_CAM_HOST`, `MOBILE_CAM_PORT` | Bind address, default `127.0.0.1:8097`. |

- **Reverse proxy:** use HTTPS, because the token and the photos travel over it. The
  app works under any path prefix, so strip the prefix when you
  proxy to it. Also: a read timeout of at least 300 s (`get_photo` waits up to 240 s),
  a request body limit of 20 MB, no response buffering, and no access logging for the
  prefix, because URLs carry the token and photo session ids.
- **Examples:** `deploy/mobile-cam.nginx.conf` and `deploy/mobile-cam.service` are the
  files used for ai.memention.net, with that server's paths and user. `make deploy`
  (with `HOST=` and `REMOTE_DIR=`) rsyncs the code, installs the requirements and
  restarts the service.

## License

MIT, see [LICENSE](LICENSE).
