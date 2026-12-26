# Sanctum Screen Time v4 — Windows Agent: Install & Enrollment

Enrollment + install guide for a Windows gaming PC (e.g. `gaming_pc`).
Everything here assumes the v4 engine (Force Flow) runs on your Mac
at `http://your-mac.your-tailnet.ts.net:4077` and the PC is on the tailnet.
Use that MagicDNS name, on the LAN as much as anywhere else: the engine is
published off-box by a host-keyed Tailscale Serve handler, so a raw tailnet IP
(`100.x.y.z`) gets a 404 from Serve before the engine sees it — which looks
exactly like a dead daemon. `enroll` refuses such a URL outright, and so does
the agent at config load — so an existing install still pointed at a tailnet IP
fails to start with that error instead of silently treating 404s as an outage.

> **Fail-safe doctrine (what this agent will and will not do)**
> - Engine unreachable ⇒ the agent keeps enforcing the LAST KNOWN policy
>   for 24 h from its fetch time, then RELEASES all enforcement. A dead
>   server never bricks the PC; the engine-side network rung (Firewalla)
>   remains the backstop.
> - Time decisions use `server_time` from the engine plus monotonic elapsed
>   time — rolling the Windows clock back (or forward) changes nothing.
> - No self-update, no remote code, no telemetry beyond the activity beat.
>   The agent token is only ever sent to the configured `engine_url`
>   (https anywhere; plain http only to loopback or a tailnet MagicDNS name —
>   a raw tailnet IP and anything else are refused at config load).

## 0. Build the binary (on the Mac, done for you by `build-check.sh`)

```sh
cd agents/windows
cargo build --release --target x86_64-pc-windows-gnu
# artifact: target/x86_64-pc-windows-gnu/release/sanctum-agent.exe
```

Copy `sanctum-agent.exe` to the PC, e.g. `C:\Program Files\Sanctum\sanctum-agent.exe`.

## 1. Parent: generate a pairing code

On the Mac that runs the engine, ask for a code for the device (`gaming_pc`):

```sh
curl -s http://localhost:4077/screen/agent/pairing \
  -H 'Content-Type: application/json' -d '{"device": "gaming_pc"}'
```

- The answer holds the `pairing_code` that you type on the PC.
- The code is **single-use** and **expires in 10 minutes**.
- From another computer the request also needs the parent token.

## 2. On the PC: enroll (writes agent.toml)

Open an **elevated** terminal (Admin — needed to write `%PROGRAMDATA%`) and run:

```bat
"C:\Program Files\Sanctum\sanctum-agent.exe" enroll --code 482913 --engine http://your-mac.your-tailnet.ts.net:4077 --device gaming_pc
```

What it does, in order:

1. Validates `--engine` against the token rule (https, or http to loopback
   or a tailnet MagicDNS name — a `100.x` literal is rejected with a message
   naming the name requirement) **before** spending the single-use code.
2. Probe-writes the config location: creates `%PROGRAMDATA%\Sanctum\` and
   proves a real write succeeds there — still **before** spending the code
   (existence of a location is not writability; a write-protected
   directory must not burn the code).
3. `POST /screen/agent/register` `{pairing_code, device, platform}` →
   receives the `agent_token` (returned exactly once; the engine stores
   only its sha256).
4. Writes `%PROGRAMDATA%\Sanctum\agent.toml`:

   ```toml
   engine_url = "http://your-mac.your-tailnet.ts.net:4077"
   agent_token = "<issued token>"
   device = "gaming_pc"
   ```

5. Re-loads the file through the runtime loader and confirms
   (`enrolled — config written ... and verified`).

Exit codes (honest — they differ by whether the single-use code survived):

| Code | Meaning | Pairing code |
|------|---------|--------------|
| `0` | enrolled and verified | spent, as intended |
| `1` | engine refused (code expired / already used / invalid) | dead — mint a fresh one and re-run |
| `2` | local/usage error **before** the register call (bad flags, unwritable config location) | NOT spent — fix and re-run with the same code |
| `3` | local failure **after** the engine issued the token (config write or verify failed) | **spent, token lost** — fix the local problem, mint a fresh code, re-run |

The probe-write (step 2 above) exists precisely to make exit `3` a
disk-died-mid-command rarity instead of an ACL foot-gun.

Dev override: set `SANCTUM_AGENT_CONFIG=<path>` to relocate agent.toml
(used on non-Windows dev hosts; also honored by `enroll`).

## 3. Register the toast AppUserModelID (once, in the kid's account)

Winddown warnings are Windows toast notifications shown under the
AppUserModelID `Sanctum.ScreenTime.Agent`. Windows only displays toasts for
a **registered** AUMID, and the registration lives in the toasting user's
`HKCU` — so run this in a terminal **logged in as the account the kid
uses** (no admin needed):

```bat
reg add "HKCU\SOFTWARE\Classes\AppUserModelId\Sanctum.ScreenTime.Agent" /v DisplayName /t REG_SZ /d "Sanctum Screen Time" /f
```

If you skip this, everything still enforces — warns just fall back to the
agent's (invisible) stderr instead of an on-screen toast.

## 4. Run at logon (in the kid's interactive session)

**Why not SYSTEM-at-boot?** Everything this agent does is
per-interactive-session: `LockWorkStation` only locks the calling session
(and fails where there is none), toasts need a desktop to appear on, and
`GetLastInputInfo` reads the calling session's input queue. A task created
with `/RU SYSTEM /SC ONSTART` runs in **session 0**, which has no
interactive desktop — the agent would start fine and then silently do
nothing: no curfew lock, no winddown toast, and 0 active minutes forever.
It must run in the kid's session. (Before anyone logs on there is nothing
to lock, warn, or measure — and the engine-side network rung stays the
curfew backstop regardless.)

### Option A — logon-triggered Scheduled Task (the working path)

From a terminal **in the kid's session** (standard user is fine — no admin
needed to schedule a task that runs as yourself):

```bat
schtasks /Create /TN "SanctumAgent" /TR "\"C:\Program Files\Sanctum\sanctum-agent.exe\"" /SC ONLOGON /F
schtasks /Run /TN "SanctumAgent"
```

Created this way the task runs at that user's logon, with their interactive
token, in their session — lock, toast, and input tracking all work. To
create it from the parent's elevated terminal instead, add
`/RU <KidUser> /IT` (`/IT` = run with the interactive token, only while
that user is logged on; schtasks prompts for the kid account's password).

**Limit:** the agent runs in the account of the child, so it is not the only
rung. When it stops, the engine gets no more beats (`last_seen` in its table
`agent_devices` stands still), and the Firewalla rung keeps enforcing curfew
at the network layer.

### Option B — Windows service via `sc.exe` (recorded, NOT usable yet)

```bat
sc.exe create SanctumAgent binPath= "\"C:\Program Files\Sanctum\sanctum-agent.exe\"" start= auto obj= LocalSystem DisplayName= "Sanctum Screen Time Agent" && sc.exe start SanctumAgent
```

**Caveat (honest) — two independent blockers:**

1. The current binary is a plain console program — it does not speak the
   SCM protocol, so SCM reports error 1053 and kills it ~30 s after
   `sc.exe start`.
2. Even with a service dispatcher, a `LocalSystem` service lives in
   session 0 — the same no-interactive-desktop trap described above (no
   lock, no toast, no input measurement). A correct service build needs a
   per-session helper the service launches into the active console
   session; until that ships, **Option A is the only correct path**. The
   one-liner is recorded only so the eventual cutover is a single command.

(Note: `sc.exe` requires the space after each `option=` — that syntax is
correct, not a typo.)

## 5. Verify (closed loop — don't trust "it started")

1. Log the kid's account in (the task fires at logon), then on the PC:
   `tasklist /FI "IMAGENAME eq sanctum-agent.exe"` → exactly one process,
   and `schtasks /Query /TN "SanctumAgent" /V | findstr /I "status"` →
   `Running`.
2. On the Mac that runs the engine, look into the `usage.db` of its data
   folder (`--config-dir`, or `~/.sanctum/screen-time`):
   `sqlite3 usage.db "SELECT device, last_seen FROM agent_devices"`.
   `last_seen` for `gaming_pc` must move within ~60 s (the agent beats every
   cycle, even with 0 active minutes).
3. Activity smoke: use the PC (mouse/keyboard) for a couple of minutes.
   `sqlite3 usage.db "SELECT count(*) FROM category_activity WHERE source='agent'"`
   must grow. This proves the agent sees the interactive session's input,
   not an empty session-0 queue.
4. Optional enforcement smoke: `POST /screen/block` with
   `{"target": "<child or screen of this PC>", "minutes": 1}` → the
   workstation should lock on the next poll (≤ 60 s), then release when the
   minute is over. The block also stops the other devices of that target.

## 6. Process gating (Steam example)

Gating is configured **engine-side** — `agent.toml` never contains a
process list. The engine's policy response includes:

```json
"gated_processes": ["steam.exe"]
```

While a gate is active the agent terminates matching image names every
poll (case-insensitive match on the executable name, e.g. `steam.exe`).
Add or remove processes in the engine's device config (`devices.yaml`);
the agent picks the change up on its next 60 s poll — nothing to reinstall
on the PC.

## 7. Token rotation / re-enrollment

If the engine starts answering `401` (token rotated or revoked), the agent
re-reads `agent.toml` once per call — so re-enrolling in place is just:
run step 1 + step 2 again (writes a fresh token to the same file). No
service restart needed.

## 8. Uninstall

```bat
schtasks /End /TN "SanctumAgent" & schtasks /Delete /TN "SanctumAgent" /F
sc.exe stop SanctumAgent & sc.exe delete SanctumAgent
rmdir /S /Q "%PROGRAMDATA%\Sanctum"
del "C:\Program Files\Sanctum\sanctum-agent.exe"
```

And in the kid's account, drop the toast registration:

```bat
reg delete "HKCU\SOFTWARE\Classes\AppUserModelId\Sanctum.ScreenTime.Agent" /f
```

Then revoke the device's token engine-side (delete its `agent_devices`
row) so the stored sha256 can't be replayed.
