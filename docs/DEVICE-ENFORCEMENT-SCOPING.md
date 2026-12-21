# Device-enforcement layer — scoping (beta blocker #4)

**Status: roadmap, not started. This document is the scope; native per-platform backends (iOS FamilyControls, Windows agent, console APIs) extend the network floor.**

## Why network-only is not enough

Sanctum's screen control today is network-layer (Firewalla curfew/pause, DNS,
time-usage measurement). That is invisible-infrastructure-grade for the home
Wi-Fi, and structurally blind to LTE, hotspots, and other networks. The first
beta family will discover this in week one; the answer must be an architecture,
not an apology.

## Architecture: one policy brain, per-platform backends

Sanctum stays the single policy brain (schedules, budgets, app rules, family
model). Enforcement is delegated to per-platform backends that each translate
policy into what that platform can actually do:

| Platform | Backend | Mechanism | Reality check |
|----------|---------|-----------|---------------|
| iOS / iPadOS | MDM profile | Supervised device, app allow/deny, web filter | **No cloud API for native Screen Time / Family Sharing — MDM is the only programmable path.** Requires enrollment ceremony per device. |
| Windows | On-device agent | Local service enforcing app/time rules | No usable Family Safety API either; agent is ours. First target with iOS MDM. |
| macOS | MDM or agent | Same brain, either backend | Lower priority (kids' machines are mostly iOS/Windows/consoles here). |
| Android | Device-owner app / MDM | AppOps + VPN-scoped filtering | When a household needs it. |
| Consoles (Switch/Xbox/PS) | **Network-only, by design** | Firewalla pause/curfew | Vendor parental tools exist but no sane API; network layer stays the enforcement there. |

## Order of work

1. **Windows agent + iOS MDM first** — they cover the actual bypass paths
   (laptop at a friend's house, phone on LTE) for the current household mix.
2. Policy-brain contract: a backend-agnostic policy document (kid, app/category,
   schedule, budget) that each backend compiles down; the Firewalla backend
   already implicitly implements it — extract that contract rather than invent one.
3. Verification loop per backend (the EETISMAD "E"): every enforcement claims
   nothing until a measurement confirms it — redis time-usage for network,
   agent-reported usage for devices, and the two cross-checked.

## Non-goals

- No scraping/private-API automation of Apple Screen Time or Microsoft Family
  Safety — brittle, ToS-hostile, and breaks silently.
- No pretending consoles are device-enforced.
- No beta promise of "total control" — the honest pitch is layered: network
  always-on + device layer where enrolled + measurement everywhere.
