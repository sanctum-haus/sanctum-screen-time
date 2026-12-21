#!/bin/bash
# Named smoke for the PlayStation, Nintendo, and Xbox playtime reads.
# Hermetic: the verdict rules and the write refusals.
# Live (CONSOLE_PLAYTIME_LIVE=1): the engine's reads carry no token.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

if [[ -x "$root/.venv-test/bin/python" ]]; then
  py="$root/.venv-test/bin/python"
elif [[ -x "$HOME/Projects/sanctum-screen-time/.venv-test/bin/python" ]]; then
  py="$HOME/Projects/sanctum-screen-time/.venv-test/bin/python"
elif [[ -x "$HOME/.sanctum/force-flow/.venv/bin/python3" ]]; then
  py="$HOME/.sanctum/force-flow/.venv/bin/python3"
else
  py="$(command -v python3)"
fi

"$py" -m pytest tests/test_psn_family.py tests/test_nintendo_parental.py tests/test_xbox_family.py tests/test_console_grant.py -q --tb=line

if [[ "${CONSOLE_PLAYTIME_LIVE:-}" != "1" ]]; then
  exit 0
fi

if ! curl -fsS --max-time 3 http://127.0.0.1:4077/screen/liveness >/dev/null; then
  echo "console playtime live: engine is not on 127.0.0.1:4077" >&2
  exit 1
fi

for path in /screen/psn /screen/nintendo /screen/xbox; do
  body="$(curl -fsS --max-time 20 "http://127.0.0.1:4077${path}")"
  printf '%s' "$body" | jq -e \
    'has("blocked") and has("reason") and has("configured") and has("error")
     and (tostring | test("npsso|session_token|access_token|refresh_token";"i") | not)' \
    >/dev/null
  echo "console playtime live ${path}: ok"
done
