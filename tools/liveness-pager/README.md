# Off-box liveness pager

`screen_liveness_pager.py` is the **reader half** of the screen-time dead-man's
switch. The enforcement daemon runs on the Mac Mini (haus) inside Force Flow
and writes a heartbeat every ~30s. The documented headline bypass is: **power
off the Mac and the curfew silently stops, with no signal.** This pager is the
thing that notices.

It MUST run **off the Mini** — a pager that dies with the host it watches is no
pager at all.

## How it works

1. Polls the Mini's unauthenticated probe: `GET :4077/screen/liveness`
   (added to `screen_time.py` alongside this; PII-free — last-tick, age, stale
   flag, active-curfew **count** only, so no secret is needed to read it).
2. Decides: `OK` / `STALE` (heartbeat too old) / `DOWN` (Mini unreachable —
   silence is the alarm) / `UNKNOWN` (answered but unparseable).
3. On anything but `OK`, POSTs a `critical` alert to the Force Flow `/notify`
   schema, with a re-alert cooldown so it doesn't spam while the Mini stays down.

Pure stdlib — drops onto any always-on host with a `python3`, no venv.

## Configuration (env vars)

| Var | Default | Meaning |
|---|---|---|
| `SCREEN_LIVENESS_URL` | `http://haus.haus.tailnet.ts.net:4077/screen/liveness` | probe URL <!-- ip-allow: stable MagicDNS anchor --> |
| `NOTIFY_URL` | `http://haus.haus.tailnet.ts.net:4077/notify` | alert sink (Force Flow schema) <!-- ip-allow: stable MagicDNS anchor --> |
| `STALE_AFTER_SECONDS` | `600` | page if heartbeat older than this (~20 missed ticks) |
| `REALERT_COOLDOWN_SECONDS` | `1800` | min gap between pages while still down |
| `HTTP_TIMEOUT_SECONDS` | `8` | per-request timeout |
| `STATE_PATH` | `~/.sanctum/screen-time/liveness-pager-state.json` | cooldown state |

Exit `0` = healthy or page sent/suppressed; exit `1` = a page was needed but the
notify send failed (surface that via the host's cron mail / launchd).

## Host & notify-sink choice  (needs a Dan infra decision)

Two deliberately-deferred choices, because both are infra decisions, not code:

- **Which host runs the pager.** Candidates: the Firewalla Gold Pro (always-on;
  persist scripts only under a firmware-survivable dir), a secondary host, a Raspberry Pi,
  or a second Mac. This slice did NOT deploy — pick the host, then drop in the
  matching example below.
- **Where the page lands.** The default `NOTIFY_URL` is the Mini's *own* Force
  Flow. That covers "loop wedged / process crashed but the Mini is still up." It
  does **not** cover a fully powered-off Mini — Force Flow, iMessage (osascript),
  and signal-cli all live on the Mini. For full coverage, point `NOTIFY_URL` at
  an **off-Mini** sink (an off-box Force Flow instance, or a webhook).

## Deploy examples (do not auto-deploy — Dan deploys)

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
*/5 * * * * /usr/bin/python3 /path/to/screen_liveness_pager.py >> /var/log/screen-liveness-pager.log 2>&1
```

## Test

```bash
~/Projects/sanctum-screen-time/.venv-test/bin/python -m pytest -q tests/test_liveness_pager.py
```
