# photo-sessions

The life of one photo request, from `request_photo` to deletion (`app/sessions.py`, `app/server.py`, phone side `app/static/cam.js`).

## Flow

```mermaid
sequenceDiagram
  participant A as Agent
  participant S as Server (one process)
  participant P as Phone
  A->>S: request_photo(title, shots, max_photos) → Session(id, TTL 15 min)
  S-->>A: session_id, link /s/<id>, text QR + PNG QR
  P->>S: GET /api/session/<id> (title, slots, extras_allowed)
  loop each photo
    P->>S: POST /api/upload/<id>/<slot> (raw image; slot "new" = add an extra)
    S->>S: normalize_photo → JPEG ≤1568px, no metadata
  end
  P->>S: POST /api/finish/<id> {notes} → done, event.set()
  A->>S: get_photo(id, wait ≤240s) awaits the event
  S-->>A: header, then [label (+ note), Image] per photo; session popped
  P->>S: polls /api/session/<id> → 404 → shows "Delivered"
```

## Slots

- `s0..sN`: the named `shots`, in order. Without `shots` there is one slot, "Photo".
- `x0, x1, ...`: extras the user adds (`slot=new` on upload). Labelled "Extra 1, 2, ..."
  by position. Ids are never reused within a session, so a removed extra cannot collide.
- `max_photos` = clamp(max(max_photos, len(shots)), 1, 10). Extras allowed = max − shots.
  `max_photos == 1` is the single-photo mode: the phone shows a shutter, not the checklist,
  and "Send" uploads and finishes in one tap.
- Delivery order is `slots()`: shots first, then extras. Untaken shots are reported
  as "Not taken: …" in the header line, not silently dropped.

## Invariants

- **Memory only.** Photos live in `Session.photos`; nothing is written to disk. This is why
  the service must run as **exactly one process**: a second worker would not see the session
  or wake the waiting `get_photo`.
- **Upload ≠ delivery.** `get_photo` wakes only on `finish`. On timeout it reports progress
  ("2 taken so far (…)") and the agent calls again.
- **Single use.** `store.take()` pops a finished session. After `finish` the session is
  closed for changes (`already sent`, 409); after `take`, every endpoint gets 404, which the
  phone uses to show "Delivered".
- **Retake replaces** and keeps the slot's note. Notes are only sent with `finish`
  (phone keeps them in `sessionStorage` until then), capped at 300 chars.
- **Limits.** ≤10 photos per session (each costs the agent ~1.5k tokens), ≤200 sessions,
  ≤256 MB of photos across all sessions (`server busy`, 503, when full), 20 MB per upload.
- **Expiry.** `SESSION_TTL` = 15 min from creation; expired sessions are purged lazily on
  `create` and `get`.
- **Long-poll bound.** `get_photo` waits at most `MAX_WAIT` = 240 s, which must stay below
  nginx `proxy_read_timeout` (300 s).
- **No metadata leaves the server.** Uploads are decoded, EXIF-rotated, then re-encoded,
  which drops EXIF/GPS.
- **Session ids are the only phone auth** (`secrets.token_urlsafe(16)`), including for
  `GET /api/photo/<id>/<slot>` thumbnails. Never log them; nginx access logging is off.

## Failure modes

- A restart drops all pending sessions. The agent sees "Unknown or expired session" and must
  call `request_photo` again.
- The upload limit is 20 MB both in the app (`MAX_UPLOAD`) and in nginx
  (`client_max_body_size`). Change both together.
- The text QR in the tool result only reaches the user if the agent copies it into its reply;
  the tool docstring and the result text tell it to.
