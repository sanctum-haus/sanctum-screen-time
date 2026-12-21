# What Sanctum Screen-Time enforces (and what it doesn't)

> Read this before you rely on it. A screen-time tool that quietly fails to
> control the one device your kid actually reaches for is worse than no tool —
> it gives you false confidence. This page is the honest boundary.

## The one-paragraph truth

Sanctum Screen-Time is a **network-layer curfew for the shared and stationary
screens in your house** — TVs, streaming boxes (Apple TV), game consoles,
gaming PCs, Steam Decks. For those devices it is genuinely strong: it blocks
them on schedule through your Firewalla, **verifies the block actually took**
(it re-reads the firewall rule, retries, and escalates rather than reporting a
silent success), reconciles intended-vs-actual state every 30 seconds, and
**fails closed** — if it can't confirm a device is blocked during curfew it
pauses harder, it doesn't pretend.

For a child's **iPhone or iPad**, Sanctum **network MAC-pauses Wi-Fi by
default** during curfew (same hard primitive as consoles). **Apple Screen
Time is an extra layer** for cellular and offline apps — not a substitute for
the network floor. Cellular/5G still escapes any network box; keep Screen Time
on for that. Opt out of the network floor with `enforce_personal: off` (see
*"Phones: pick a mode"* below).

## What it enforces (the hard layer)

| Device class | Mechanism | Guarantee |
|---|---|---|
| Game consoles, gaming PCs, Steam Decks, shared family computers | Firewalla **MAC pause** (the hard primitive) | Closed-loop: block → re-read the Firewalla ACL → retry once → escalate + return failure if unconfirmed. Reconciled every 30s. Fail-closed. |
| TVs / streaming boxes (Apple TV, Sonos) | DNS / "services" rules, with a fail-closed **full pause** escalation after a 20-min grace | Hard at a fixed curfew regardless of who's home. Drift → auto-pause. |
| An **unknown** device that joins **during** curfew | iptables **MAC pause** | Defeats encrypted DNS, iCloud Private Relay, and VPN — because the pause is at the MAC layer, below DNS. |

The HTTP surface is honest: it returns `200` only when **every** target
succeeded; otherwise `502` with a `failures` array. A bridge outage maps to
`unknown` (tri-state ground truth) and is **skipped**, not read as "unblocked" —
so it never over-blocks your family during an outage.

## What it does NOT enforce

- **A kid's phone/iPad, _by default_.** Out of the box these are presence-only
  (deferred to Apple Screen Time) and the status surface reports
  `personal_blocked: false`. This is a **default, not a hard limit** — you can
  opt in to network MAC-pause them on Wi-Fi (see *"Phones: pick a mode"*). What
  genuinely *can't* be reached is the phone on **cellular** (next bullet).
- **Anything on cellular / LTE / a phone hotspot / a neighbour's Wi-Fi.** A
  device that isn't behind your Firewalla is invisible to a MAC/policy model.
  There is no network-box answer to "my kid switched off Wi-Fi and used 5G."
- **The house if the brain is off.** Enforcement runs on your Mac. If a kid
  learns the Mac is the brain and powers it off (or it sleeps), curfew stops.
  See "Liveness" below.

## The honest coverage taxonomy

Every enrolled device falls into exactly one enforcement class. Ask for your
coverage report before you trust a curfew:

- **`hard-pause`** — Firewalla MAC pause. The real thing. (Consoles, PCs, the
  unknown-during-curfew case.)
- **`services-dns`** — DNS/services rule. **Best-effort**: defeatable on a
  device the kid fully controls (set a public DNS, enable Private Relay/encrypted
  DNS, or a VPN). Backstopped by a fail-closed pause after the grace window.
- **`presence-only`** — used to *detect* the kid (awake/asleep), not blocked.
  This is where the phones live.
- **`cellular-invisible`** — off your network; not enforceable here.

### `services-dns` reliability note (2026-07-26 incident)

Beyond being kid-defeatable, the DNS/services path has a **box-side failure
mode**: the Firewalla API can **ack a `policy:create` and then never persist
it** (no `policy:<pid>` key lands in the box's redis → no dnsmasq conf is ever
generated → the block silently doesn't exist). Restarting `firemain` does not
fix this — it compiles confs *from* redis, and nothing landed there (the
2026-07-26 incident burned 51 futile restarts learning that). The confgen
sentinel (`~/.sanctum/sentinels/firewalla-confgen-sentinel.py`) therefore
**verifies-after-create**: every canary `policy:create` is confirmed against
box redis (`EXISTS policy:<pid>`), retried once on a confirmed miss, then
reported honestly as *"DNS-mode policy did not persist"* — a WARN with a
4-hour re-page cooldown, never a "kid unprotected" page — because **curfew and
full-device blocks ride the `mac-block`/pause primitive** (`{type: mac}` /
`/host/<mac>/pause`), a separate path that is verified independently and was
proven live during the incident. Treat `services-dns` as best-effort twice
over: defeatable on-device *and* best-effort at the box API. Anything that
must hold belongs on `hard-pause`.

## Phones: pick a mode

Phones are the device a kid reaches for first, so you choose how Sanctum treats
them — per kid, even per device:

| Mode | What it does | Reaches cellular? | Needs an Apple account? |
|---|---|---|---|
| **Sanctum network MAC-pause** (**default for children**) | MAC-pauses phone/iPad Wi-Fi during curfew — same hard primitive as consoles | **No** (Wi-Fi only) | No |
| **Apple Screen Time** (extra layer) | On-device Downtime / app limits | **Yes** | Yes (Family Sharing) |
| **Both** (recommended) | Network floor + Apple covers cellular / offline / Family Sharing escape | Yes | Yes |

**Both** is the haus recommendation. Network pause is the floor the kid cannot
disable from the phone; Screen Time closes cellular. Opt out of network pause
only with `enforce_personal: off` (presence-only).

**Caveats of MAC-pausing a phone (be honest with yourself):**
- **Wi-Fi only** — cellular/5G/hotspot escapes; pair with Apple Screen Time or a
  pausable data plan for total coverage.
- **Private Wi-Fi Address** — iOS uses a *per-network* private MAC that's stable
  once the phone has joined your Wi-Fi, so you pin and block that MAC. If the kid
  toggles Private Address or iOS rotates it, the MAC changes — the existing
  *unknown-device-during-curfew* auto-pause is the backstop.
- It **kills all Wi-Fi** for that phone during curfew (the point, at bedtime).

### Implementation spec (small, additive, off by default)

Reuses the existing hard primitive — no new enforcement mechanism, no behaviour
change for current installs:

1. **Config (`devices.yaml`)** — opt in per child (or per device):
   ```yaml
   children:
     <kid>:
       enforce_personal: macpause      # default for children: macpause (network floor)
       personal_devices:
         - { name: "...'s iPhone", mac: "AA:BB:..", enforce: macpause }
   ```
2. **Curfew loop** — in the personal-device branch (today it only sets
   `_blocked_personal[...] = True` for presence), when `enforce_personal` is on
   and the child is in curfew, collect that child's personal-device MACs and run
   them through the existing `_apply_block_macs(session, macs, "personal-curfew")`
   — the same closed-loop, fail-closed path consoles use; unblock at wake via
   `_apply_unblock_macs`.
3. **Honesty surface** — the planned `/screen/coverage` endpoint reports each
   personal device as `hard-pause` when enforced, `presence-only` when not,
   replacing the hardcoded `personal_blocked: false`.
4. **Tests** — assert an enforced personal MAC is paused at curfew + unpaused at
   wake, and the default opt-out path is unchanged.

*Lands cleanly once `screen_time.py` is committed (it's mid-IP-migration on
another branch). No live-enforcement change is made by this doc.*

## Known bypasses, and what stops them

| A kid tries… | Result today | Mitigation |
|---|---|---|
| Use the phone on **5G / hotspot** | Unenforced (off-network) | Apple Screen Time on the phone (the only real fix) |
| Set device **DNS to 8.8.8.8** / enable Private Relay / VPN | Beats `services-dns` mode | Put kid-controllable screens on **hard-pause**, not services mode; the during-curfew unknown-pause catches it inside the window |
| **Rename** the phone + **Private Wi-Fi Address** (rotating MAC) | Off-curfew: classified `unknown`, not auto-attributed, not blocked | Curfew-window auto-pause catches it **while curfew is active**; off-curfew it's review-queue only — **assign it** so future curfews bind it |
| Join a **new/rotated** device mid-afternoon | Off-curfew: dashboard-review only, no enforcement, no alert | Enroll it (see device enrollment); consider an alert on new-device-during-day |
| **Power off the Mac** | Curfew silently stops | **Liveness heartbeat** (below) — alert the parent if enforcement stops ticking |

## What you (the parent) must do

1. **Enroll your devices** — map each kid to their MACs, mark which are
   shared/screens/consoles, and set per-kid schedules. (See device enrollment.)
2. **Set Apple Screen Time on every kid phone/iPad.** Sanctum will not do this.
   This is non-negotiable for honest "screen-time control."
3. **Put the screens that matter on `hard-pause`** where the device is
   kid-controllable; reserve `services-dns` for hub-class boxes (an Apple TV the
   kid can't reconfigure).
4. **Turn on the liveness heartbeat** so you're told if the brain stops.

## Liveness

Enforcement is only as alive as the Mac running it. A parent-facing heartbeat
(Force Flow writes a timestamp; a tiny check on another host alerts you if it
hasn't ticked in N minutes, or the Mac is unreachable) closes the
"kid-turned-off-the-Mac" gap. This mirrors the off-box dead-man's-switch pattern
already used elsewhere in Sanctum. *(Planned — track in the beta roadmap.)*

## Design principles (why you can trust the part that works)

- **Fail-closed** — uncertainty during curfew escalates to a harder block, never
  a silent allow.
- **Honest** — the API returns failure when a block isn't confirmed; state maps
  bridge-outage to `unknown`, not `unblocked`.
- **Bounded** — DNS blocks carry self-healing expiry tied to next wake; a nightly
  reaper sweeps residual rules.
- **Local** — your family's device/presence data stays on your hardware.

---

*Positioning note for the product team: this is honestly a **network curfew for
shared screens, consoles, and TVs** — not phone control. Whether the product is
marketed as "screen-time control" (which implies phones) or as exactly what it is
gates beta honesty. The phone gap (network-only + pair with Apple Screen Time,
vs. an on-device agent / MDM / Family-Sharing integration) is a product-direction
call, not a code fix.*
