# Contributing to sanctum-screen-time

Contributions are welcome across enforcement backends, console integrations, tests, and documentation.

## Before opening a pull request

1. **Follow the No-Leak Rule:** Never commit real MAC addresses (use `02:00:00:XX:XX:XX` or `FA:CE:DE:CA:CA:XX`), real LAN or Tailscale addresses outside RFC 5737 (`192.0.2.x`), real family names, real local home paths, SQLite databases (`*.db`), or credentials.
2. **Run local gates:** Run `make prepush` and `python3 scripts/public-leak-guard.py .` before pushing.
3. **Keep changes scoped:** One clear problem per pull request with hermetic unit tests.

## Licensing

This repository is licensed under `FSL-1.1-Apache-2.0` (`FSL-1.1-ALv2`). By submitting a pull request, you agree your contribution is licensed under [LICENSE](LICENSE).
