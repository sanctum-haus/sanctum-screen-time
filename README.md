<p align="center">
  <a href="https://sanctum.haus">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/sanctum-haus/.github/main/assets/le-sanctum-banner-dark.png">
      <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/sanctum-haus/.github/main/assets/le-sanctum-banner-light.png">
      <img alt="Le Sanctum: Private Apple Silicon AI OS. Proved in Lean 4. Post-Quantum Across the Board. Conçu au Québec." src="https://raw.githubusercontent.com/sanctum-haus/.github/main/assets/le-sanctum-banner-dark.png" width="100%">
    </picture>
  </a>
</p>

<h1 align="center">sanctum-screen-time</h1>

<p align="center">
  <strong>Local-first family screen-time enforcement on hardware you own.</strong><br>
  Part of <a href="https://github.com/sanctum-haus">Le Sanctum</a> · Built in Québec · <a href="https://sanctum.haus">sanctum.haus</a> · <a href="https://sanctum.run">sanctum.run</a>
</p>

---

**`sanctum-screen-time`** enforces family curfews, school-holiday schedules, time budgets, and bounded extra-time grants across home network bridges (Firewalla), Apple Screen Time, PlayStation Family, Nintendo Switch, and Xbox Family Safety. Every rule is evaluated locally with fail-closed verification, zero cloud lock-in, and zero family telemetry leaving your home.

## Quick start

Requirements: Python 3.11 or newer.

```bash
git clone https://github.com/sanctum-haus/sanctum-screen-time.git
cd sanctum-screen-time
python3 -m venv .venv
.venv/bin/pip install -e ".[consoles]"
```

Create your local configuration from the starter templates (never commit `devices.yaml` or `holidays.yaml`):

```bash
.venv/bin/sanctum-screen-time --config-dir ./my-home --init --check
```

Edit `./my-home/devices.yaml` and `./my-home/holidays.yaml` with your household devices and school calendar, then start the control plane:

```bash
.venv/bin/sanctum-screen-time --config-dir ./my-home --host 127.0.0.1 --port 4077
```

Verify liveness in another terminal:

```bash
curl -fsSL http://127.0.0.1:4077/screen/liveness
```

## Architecture

| # | Component | Responsibility |
|---:|---|---|
| 1 | `screen_time.py`, `cli.py` | Async HTTP control plane (`:4077`), curfew reconciler, bearer auth, audit log, and standalone CLI. |
| 2 | `holds.py`, `budgets.py`, `house_schedule.py` | Pure, I/O-free policy core for manual holds, daily budgets, and weekday/weekend/holiday/exam layers (`>=90%` branch coverage gate). |
| 3 | `psn_family.py`, `nintendo_parental.py`, `xbox_family.py`, `console_grant.py` | PlayStation Family, Nintendo Switch, and Xbox Family Safety playtime readers and bounded extra-time grants. |
| 4 | `apple_screen.py`, `apple_push.py`, `ios/SanctumScreen/` | On-device iOS FamilyControls / ManagedSettings contract and zero-dependency APNs HTTP/2 sender with bounded fail-safe expiry. |
| 5 | `deployed/firewalla-bridge.js`, `firewalla_bridge_client.py`, `firewalla_baseline.py` | Closed-loop network MAC pause, DNS rules, baseline safety rules, and SSH fallback when the vendor cloud is unreachable. |

Read [docs/ENFORCEMENT-MODEL.md](docs/ENFORCEMENT-MODEL.md) for the honest enforcement boundary between network-layer curfews and on-device controls.

## Schedule priority and holidays

The policy engine evaluates layers in strict precedence order:

1. **Manual holds and overrides:** Parent-pinned blocks (`POST /screen/block`, `POST /screen/pause`) or bounded extensions (`POST /screen/override`, max 120 minutes or `until` clock time).
2. **Study mode:** Explicit study-mode restrictions per child.
3. **School holidays and exams:** Loaded from `holidays.yaml`. Standard holidays activate the `holiday` layer (including mirroring weekend console hours on PlayStation). Entries with `kind: "exam"` open afternoon wake without extending bedtime.
4. **Weekend vs. weekday:** Standing `weekend` and `weekday` curfew and wake windows.

## HTTP control plane (`:4077`)

Loopback callers are trusted on the local host. Remote callers must present `Authorization: Bearer <token>`. Only `GET /screen/liveness` is unauthenticated and returns a strict non-PII allowlist.

| # | Endpoint | Purpose |
|---:|---|---|
| 1 | `GET /screen/liveness` | Unauthenticated dead-man liveness probe (`enforcement_ready`, tick age). |
| 2 | `GET /screen/status` | Live device states, active holds, console playtime verdicts, and next curfew. |
| 3 | `POST /screen/override` | Grant extra minutes (`minutes`, max 120) or extend until a clock time (`until`, max 10 hours). |
| 4 | `POST /screen/block`, `POST /screen/unblock` | Manual parent-pinned block or release for a target. |
| 5 | `GET/POST/DELETE /screen/holidays` | List, add (`holiday` or `exam`), or remove school-calendar entries. |

## Optional console integrations

Console clients are optional; missing credentials or packages never interrupt network enforcement. Store tokens outside the repository with mode `0600` or `0640`:

- **PlayStation Family (`GET /screen/psn`):** Save an `npsso` cookie to `~/.sanctum/state/psn-family-npsso`. On the next poll, the engine exchanges and deletes the drop file, storing tokens in `~/.sanctum/state/psn-family.json`.
- **Nintendo Switch (`GET /screen/nintendo`):** Save a Nintendo Account parental-controls session token to `~/.sanctum/state/nintendo-parental-session`.
- **Xbox Family Safety (`GET /screen/xbox`):** Configure Microsoft Family Safety credentials via `xbox_family.py`. Overrides send bounded `AllowUntil` grants without rewriting weekly caps.
- **Home Assistant and iOS Shortcuts:** Starter templates live in [ha-screen-time.template.yaml](ha-screen-time.template.yaml), [ha-lovelace-screentime.example.yaml](ha-lovelace-screentime.example.yaml), and [ios-shortcuts-guide.md](ios-shortcuts-guide.md).

## Testing and verification

The repository ships with a hermetic test suite (no live router or network calls) and automated leak guards:

```bash
make install-dev
make prepush
make check
```

Every pull request runs:
- Full `pytest` suite (`1,280+` tests)
- `>=90%` branch coverage gate on pure enforcement modules (`holds.py`, `budgets.py`)
- Automated secret scanning (`gitleaks`) and structural PII guard (`scripts/public-leak-guard.py`)

## Security and licensing

- **License:** Functional Source License, Version 1.1, Apache 2.0 Future License (`FSL-1.1-ALv2`). See [LICENSE](LICENSE). Each release converts to Apache 2.0 two years after publication.
- **Security:** Report vulnerabilities privately via GitHub Security Advisories or `security@sanctum.run`. See [SECURITY.md](SECURITY.md).
- **Contributing:** See [CONTRIBUTING.md](CONTRIBUTING.md) and follow the No-Leak Rule before opening a pull request.
