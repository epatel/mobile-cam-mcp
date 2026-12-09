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

The token is in `/home/epatel/mobile-cam/.env` on the server:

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
`app/static/` (phone page; `crop.js` is the straighten editor, adapted from
record-play-request).

## Server layout (first-time setup, already done)

- Code in `/home/epatel/mobile-cam`, venv in `venv/`, config in `.env`
  (`MOBILE_CAM_TOKEN`, `MOBILE_CAM_PUBLIC_URL`, `MOBILE_CAM_PORT=8097`).
- systemd unit `mobile-cam.service` (copied from `deploy/`). Runs a single
  process on purpose, because sessions live in memory.
- nginx: `include /home/epatel/mobile-cam/deploy/mobile-cam.nginx.conf;` in
  the 443 server block of `/etc/nginx/sites-enabled/ai.memention.net`
  (backup at `/home/epatel/ai.memention.net.bak-mobile-cam`).

## License

MIT, see [LICENSE](LICENSE).
