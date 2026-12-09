# photo-sessions

The life of one photo request, from `request_photo` to deletion (`app/sessions.py`, `app/server.py`).

## Flow

```mermaid
sequenceDiagram
  participant A as Agent
  participant S as Server (one process)
  participant P as Phone
  A->>S: request_photo(prompt) → Session(id, TTL 15 min)
  S-->>A: session_id, link /s/<id>, text QR + PNG QR
  P->>S: GET /api/session/<id> (prompt, expires_in)
  P->>S: POST /api/upload/<id> (raw image body)
  S->>S: normalize_photo → JPEG ≤1568px, no metadata; event.set()
  A->>S: get_photo(id, wait ≤240s) awaits the event
  S-->>A: [Image, text]; session popped
  P->>S: polls /api/session/<id> → 404 → shows "Delivered"
```

## Invariants

- **Memory only.** Photos live in `Session.photo` bytes; nothing is written to disk. This
  is why the service must run as **exactly one process**: a second worker would not see
  the session or wake the waiting `get_photo`.
- **Single use.** `store.take()` pops the session when the photo is delivered. A later
  `get_photo`, upload, or page load for that id gets "unknown/expired"/404. The phone
  page relies on that 404 to show "Delivered".
- **Re-upload replaces.** Until the agent fetches, a new upload overwrites the photo.
- **Expiry.** `SESSION_TTL` = 15 min from creation; expired sessions are purged lazily on
  `create` and `get`. At most `MAX_SESSIONS` (200); the oldest is evicted.
- **Long-poll bound.** `get_photo` waits at most `MAX_WAIT` = 240 s, which must stay below
  nginx `proxy_read_timeout` (300 s). The agent calls again to keep waiting.
- **No metadata leaves the server.** Uploads are decoded, EXIF-rotated, then re-encoded,
  which drops EXIF/GPS. Size is capped at 1568 px (the size Claude looks at).
- **Session ids are the only phone auth.** `secrets.token_urlsafe(16)`; never log them.
  nginx access logging is off for `/mobile-cam/` for that reason.

## Failure modes

- A restart drops all pending sessions. The agent sees "Unknown or expired session" and
  must call `request_photo` again.
- Upload limit is 20 MB both in the app (`MAX_UPLOAD`) and in nginx
  (`client_max_body_size`). Change both together.
- The text QR in the tool result only reaches the user if the agent copies it into its
  reply; the tool docstring and result text tell it to.
