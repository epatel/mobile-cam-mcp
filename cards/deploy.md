# deploy

How mobile-cam runs on the `ai` VPS (ai.memention.net) and how to change it. Reach the server with `ssh ai`.

## Layout on the server

| What | Where |
|---|---|
| Code (rsynced `app/`, `deploy/`, `requirements.txt`) | `/home/epatel/mobile-cam/` |
| venv | `/home/epatel/mobile-cam/venv/` (server's own; not synced) |
| Config | `/home/epatel/mobile-cam/.env` (mode 600; never synced, never commit) |
| Token database | `/home/epatel/mobile-cam/data/mobile-cam.db` (mode 600; outside the rsynced dirs, so `--delete` never touches it) |
| systemd unit | `/etc/systemd/system/mobile-cam.service` (copy of `deploy/mobile-cam.service`) |
| nginx | `include /home/epatel/mobile-cam/deploy/mobile-cam.nginx.conf;` inside the 443 server block of `/etc/nginx/sites-enabled/ai.memention.net`, after the sl-mcp include |
| Port | 127.0.0.1:8097 |
| nginx site backup (before the include was added) | `/home/epatel/ai.memention.net.bak-mobile-cam` |

`.env` keys: `MOBILE_CAM_HOST`, `MOBILE_CAM_PORT`, `MOBILE_CAM_PUBLIC_URL`
(`https://ai.memention.net/mobile-cam`, used to build phone links) and
`MOBILE_CAM_ADMIN_PASSWORD` (turns on `/admin`; optional `MOBILE_CAM_DB` moves the database).
There is no `MOBILE_CAM_TOKEN` on this server (removed 2026-12-10): every client uses an
admin-page token. Optional: `MOBILE_CAM_ALLOWED_HOSTS`, `MOBILE_CAM_ALLOWED_ORIGINS` (DNS-rebinding
protection) and `MOBILE_CAM_LOG_LEVEL`. The server refuses to start with neither
`MOBILE_CAM_TOKEN` nor `MOBILE_CAM_ADMIN_PASSWORD` unless `MOBILE_CAM_ALLOW_NO_AUTH=1`
(local `make run` only).

## Routine deploy

`make deploy` rsyncs, runs `pip install -r requirements.txt` in the server venv,
restarts the unit and prints `active`. Check from outside afterwards:
`curl -s -o /dev/null -w '%{http_code}' https://ai.memention.net/mobile-cam/` (200), and
`.../mobile-cam/mcp` must give 401 without a token.

## Changing nginx or systemd

- The nginx snippet is read from the server copy of `deploy/`, so `make deploy` first,
  then `ssh ai 'sudo nginx -t && sudo systemctl reload nginx'`. Never reload without `-t`;
  the site file serves many other apps.
- The unit file is a copy: after editing it, `sudo cp deploy/mobile-cam.service
  /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart mobile-cam`.
- Keep `proxy_read_timeout` above the app's `MAX_WAIT` (240 s) and `client_max_body_size`
  equal to the app's `MAX_UPLOAD` (20 MB). Keep `access_log off` (URLs hold tokens and
  session ids).
- Do not add workers or a second instance: sessions are in process memory.

## Tokens

`/mcp` accepts any active token from the admin page
(`https://ai.memention.net/mobile-cam/admin`). Admin tokens are stored as SHA-256 hashes
in SQLite (`app/tokens.py`, forward-only `MIGRATIONS` list with `PRAGMA user_version`);
revoked or expired ones fail at once, no restart. Admin sign-ins are in memory, so a
restart signs the admin out. Ten wrong passwords in 15 minutes lock sign-in for the rest
of that window (for everyone: there is no per-IP limit).

(It would also accept a `MOBILE_CAM_TOKEN` from `.env`, which never expires; this server
has none.) To replace a client's token: generate a new one on the admin page, update the
client (`claude mcp add --transport http mobile-cam https://ai.memention.net/mobile-cam/mcp
--header "Authorization: Bearer <token>"`), then revoke the old one. The admin password
is `MOBILE_CAM_ADMIN_PASSWORD` in the server `.env`; changing it needs a restart. Never
write a token or the password into the repo, a card or chat output.

## Debugging

`make logs` shows the journal. The app logs session creation, receipt and delivery,
but never ids or tokens. Port conflicts: `ssh ai 'ss -ltnp | grep 8097'`.
