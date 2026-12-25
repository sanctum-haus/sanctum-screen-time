# Off-box liveness pager

`screen_liveness_pager.py` is the **reader half** of the screen-time dead-man's
switch. The enforcement daemon runs on one Mac inside Force Flow
and writes a heartbeat every ~30s. When that Mac is off, no curfew is enforced.
This pager is the thing that notices.

It MUST run **on another host** — a pager that dies with the host it watches is no
pager at all.

## How it works

1. Polls the unauthenticated probe of that Mac: `GET :4077/screen/liveness`
   (added to `screen_time.py` alongside this; PII-free — last-tick, age, stale
   flag, active-curfew **count** only, so no secret is needed to read it).
2. Decides: `OK` / `STALE` (heartbeat too old) / `DOWN` (the Mac is unreachable —
   silence is the alarm) / `UNKNOWN` (answered but unparseable).
3. On anything but `OK`, POSTs a `critical` alert to the Force Flow `/notify`
   schema, with a re-alert cooldown so it doesn't spam while the Mac stays down.

Pure stdlib — drops onto any always-on host with a `python3`, no venv.

## Configuration (env vars)

| Var | Default | Meaning |
|---|---|---|
| `SCREEN_LIVENESS_URL` | `http://127.0.0.1:4077/screen/liveness` | probe URL. On another computer, set the address of your Mac <!-- ip-allow: loopback --> |
| `NOTIFY_URL` | `http://127.0.0.1:4077/notify` | alert sink (Force Flow schema). On another computer, set its address <!-- ip-allow: loopback --> |
| `STALE_AFTER_SECONDS` | `600` | page if heartbeat older than this (~20 missed ticks) |
| `REALERT_COOLDOWN_SECONDS` | `1800` | min gap between pages while still down |
| `HTTP_TIMEOUT_SECONDS` | `8` | per-request timeout |
| `STATE_PATH` | `~/.sanctum/screen-time/liveness-pager-state.json` | cooldown state |

Exit `0` = healthy or page sent/suppressed; exit `1` = a page was needed but the
notify send failed (surface that via the host's cron mail / launchd).

## What you choose: the host, and where the alert goes

You make 2 choices, because only you know your home:

- **Which host runs the pager.** Candidates: a Firewalla (always on;
  persist scripts only under a firmware-survivable dir), a secondary host, a Raspberry Pi,
  or a second Mac. Pick the host, then use the matching example below.
- **Where the page lands.** The default `NOTIFY_URL` is the Force Flow on the
  same Mac. That covers "loop wedged / process crashed but the Mac is still up." It
  does **not** cover a Mac that is off: Force Flow, iMessage (osascript) and
  signal-cli all live on it. For full coverage, point `NOTIFY_URL` at a sink on
  **another host** (a second Force Flow instance, or a webhook).

## Install examples

### launchd (a second Mac)
See `com.sanctum.screen-liveness-pager.plist.example`. Runs every 5 min:
```bash
cp com.sanctum.screen-liveness-pager.plist.example \
   ~/Library/LaunchAgents/com.sanctum.screen-liveness-pager.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.sanctum.screen-liveness-pager.plist
```

### cron (Firewalla / VM / Linux)
See `crontab.example`. Every 5 min:
```cron
*/5 * * * * SCREEN_LIVENESS_URL=http://REPLACE-WITH-YOUR-MAC:4077/screen/liveness NOTIFY_URL=http://REPLACE-WITH-YOUR-MAC:4077/notify /usr/bin/python3 /path/to/screen_liveness_pager.py >> /var/log/screen-liveness-pager.log 2>&1
```

## Test

```bash
.venv-test/bin/python -m pytest -q tests/test_liveness_pager.py
```
