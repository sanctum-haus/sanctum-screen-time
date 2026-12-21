# Sanctum Device-Enforcement Layer — Design

**Status:** Design complete, adversarially red-teamed → **GO-WITH-CAVEATS**. Not yet built.
**Prepared:** overnight 2026-07-13 → 07-14, for Dan's review.
**Method:** 9-agent design workflow (per-platform research → architecture → MVP → 2 independent red-teams).

---

## Thesis

Screen control is sanctum's main feature, but today it enforces **only at the network plane** (Firewalla `:1984`). That plane physically **cannot**:
- block an app on **cellular** (Instagram on LTE never transits the box),
- survive **offline** (unplug the box → the 23:00 curfew is gone),
- stop a **purely local app** (TABS.exe — no DNS/MAC block can see a local process).

This adds a **device-enforcement layer**: on-device agents that **pull** a server-resolved policy, **enforce** locally / offline / on-cellular, and **report + heartbeat** back — while the sanctum brain (`devices.yaml` → `:4077`) stays the **single source of truth**. Agents are dumb applicators; the server still resolves schedule precedence, remaining minutes, winddown.

## The three gaps, concretely (Jordan)

| Need | Why the network plane can't | Who must own it |
|---|---|---|
| Instagram dead on **cellular** | LTE never touches Firewalla | Device (iOS Screen Time app / Windows WFP) |
| 23:00 curfew holds **offline** | box unplugged = no enforcement | Device (local-clock curfew) |
| Stop **TABS** (offline PC game) | local process, no network signature | Device (Windows proc-kill) |

## Architecture (brain stays put)

- **Policy contract** — new machine API `GET /policy/v1/member/{member}?platform=…` on `:4077`, **separate** from the human `/screen/*` operator surface. Server resolves everything; ETag/`generation` conditional polling (304 when unchanged); **Ed25519-signed** docs so a child can't MITM a fake "no restrictions" policy. Agent enforces last-known-good **offline** past `valid_until`, self-flagged "stale".
- **Backend interface (5 verbs)** — `register` (agent generates its **own** Ed25519 keypair, sends pubkey → **no shared secret in the binary**), `pull`, `enforce` (local), `report state`, `heartbeat`. One contract a Swift app, a .NET service, and a systemd unit all speak.
- **Two planes, explicit ownership, both fail-closed** — DEVICE plane owns offline/cellular/per-app/on-device-curfew; NETWORK plane (Firewalla) owns DNS/MAC-pause/consoles **and is the automatic floor** when an agent goes silent.
- **Deadman warden (`sanctum-agent-warden`)** — reuses your `silence ≠ success` doctrine. A missed heartbeat **during an active curfew** auto-promotes that device's pinned MAC to a full Firewalla pause + P1. **A kid who kills the agent gets the blunt network block, not freedom.**
- **Multi-tenant** — `devices.yaml` → `families/{family_id}/devices.yaml`; every call scoped by `family_id` derived from the authenticated credential, **never** a client-supplied param.

## Per-platform reality

| Platform | Mechanism | App-block on cellular | Offline curfew | Tamper ceiling | Gatekeeper |
|---|---|:--:|:--:|---|---|
| **Windows** ← FIRST | `sanctum-winagent` LocalSystem service: proc-kill + WFP IP filter + local-clock curfew | ✅ | ✅ | **Standard (non-admin) account** = the real lever; WDAC = admin-proof (XL) | **None** |
| **iOS/iPadOS** | `sanctum-ios` **companion app**, Screen Time API (`.child` in Family Sharing) | ✅ | ✅ | `.child` auth (parent-locked) | Apple Family Controls entitlement (approval delay) |
| **macOS** | `sanctum-guard` root LaunchDaemon (force_flow pattern) | ✅ | ✅ | non-admin account | notarization |
| **Android** (none yet) | Device Owner via AMAPI | ✅ | DIY (AlarmManager+lockNow) | factory-reset to enroll | Google AMAPI/FCM |
| **PS5 / Switch** | — | — | — | — | **No API → network-only** |
| **Steam Deck** | systemd unit (it's Linux) | — | ✅ | — | none |

**Key correction to my earlier suggestion:** the family-scale iOS path is a **Screen Time companion app**, *not* self-hosted MDM. MDM has **no Downtime payload at all**, and its app-block/web-filter need **supervision (a device wipe)** — see blocker #5.

## MVP + roadmap

- **Phase 0 (plumbing)** — `/policy/v1/*` module on `:4077` + `sanctum-enroll` (single-use family/member-scoped tokens, pubkey registry, revocation) + `sanctum-agent-warden`.
- **Phase 1 — FIRST BUILD: `sanctum-winagent`.** Closes **all three** of Jordan's gaps on the Asus/VRVANA PC and is the **least-gated path** (no Apple/Google gatekeeper). Signed MSI, LocalSystem, proc-kill (TABS/Steam/IG) + user-mode WFP Meta-IP filters + hosts null-route + local-clock 23:00 curfew + MAC pin; Ed25519 enrollment; fail-closed to Firewalla via the warden.
- **Phase 2 — `sanctum-ios`** Screen Time companion → Jordan's two network-impossible iPhone wins (IG on cellular + offline curfew), no supervision/MDM/wipe.
- **Phase 2b — supervised MDM: RECOMMEND CUT** (blocker #5).
- **Phase 3 macOS · Phase 4 Android · Phase 5 consoles.**

## ⚠️ Must-resolve BEFORE building (red-team blockers)

1. **[SECURITY · BLOCKER] `:4077` auth model.** Verified in code: `force_flow` binds `0.0.0.0` and `_screen_request_authorized` returns `True` for **any loopback peer, no token**. You cannot bolt a multi-tenant policy/enrollment/command plane (mint tokens, push commands, drive proc-kill/logoff) onto that. Land the per-agent Ed25519 auth **and** fix the loopback-full-trust assumption first.
2. **[SAFETY · BLOCKER] Curfew primitive is a child-lockout foot-gun.** `net user /active:no` + forced logoff + "stay locked on clock skew" can **permanently lock a child out** of the PC. Redesign: soft-lock with grace + an appeal/override path; the child must always be able to reach a parent / emergency. **Fail-SAFE for the human, fail-CLOSED for the fun.**
3. **[SECURITY] Auto-update = fleet-wide SYSTEM RCE channel.** Every Windows box runs a SYSTEM service that pulls+executes a signed MSI. Signing-key custody/rotation + a compromised-brain blast-radius plan are prerequisites, not add-ons.
4. **[PRIVACY] Minor's data.** State reports (per-app minutes, tamper signals) are a continuous behavioral log of a 13-year-old — minimize to what enforcement needs; decide hosted-vs-self-hosted (where the child's `usage.db` physically lives). MAC-randomization-off is a **roaming** privacy regression → scope strictly to the home SSID.
5. **[FEASIBILITY] Drop supervised iOS MDM.** The only self-hoster APNs push-cert path is the **Apple Developer Enterprise Program** — 100+ employees, D-U-N-S, and its terms **forbid family use**. Not available to you. Rely on the Screen Time companion app; accept residual gaps (can't lock Private-Wi-Fi MAC; a 13+ teen can phone Apple to reset a Screen Time passcode → use a passcode **distinct** from the device PIN).

## Decisions that need Dan

- **Standard (non-admin) accounts for the kids on Windows/macOS** — the single highest-leverage, zero-cost tamper control. Family-policy call, not code. *(Recommend: yes.)*
- **Hosted vs self-hosted brain** — privacy vs ops cost; determines where a child's usage/heartbeat data lives.
- **WDAC + code-signing custody** for true admin-proof Windows app-control — in or out of v1?
- **Console maintenance SLA** — reverse-engineered backends are fragile (`pynintendoparental` broke Mar 2026); PS5 likely stays permanently network-only.

## Recommended next step

Green-light **Phase 0 + Phase 1 (Windows agent)** — least-gated, closes the Asus/TABS gap for real, and forces the `/policy/v1` + enrollment + warden plumbing every later platform reuses — **but resolve blockers #1 and #2 first** (small, focused fixes, not big builds).

*Full raw workflow output (all 9 agents, per-platform detail, citations): `tasks/wndamwvyp.output`.*
