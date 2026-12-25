# Security

This program decides what the devices of a family can do, and it knows their names. So a leak of private data counts as a security problem too.

## Report it in private

- [Write a private report](https://github.com/sanctum-haus/sanctum-screen-time/security/advisories/new) on GitHub.
- Or send an email to security@sanctum.run.

Please do not open a public issue.

Tell us the version (`sanctum-screen-time --version`) or the commit, your system, the steps, and what an attacker gets. Leave out the names and addresses of your own family.

## What happens then

The [security page of the organisation](https://github.com/sanctum-haus/.github/blob/main/SECURITY.md#what-happens-then) has our goals: an answer in 3 working days, an assessment in 7, and a repair in 90 days or less.

## Good to know

- The program listens only on your own computer, until you change `--host`.
- A call from another computer needs the token. After 6 wrong tries in 1 minute, each wrong try from that computer gets the answer `429` for 5 minutes. The right token still works.
- Keep `devices.yaml`, `holidays.yaml` and the token out of git. `.gitignore` already leaves them out.
