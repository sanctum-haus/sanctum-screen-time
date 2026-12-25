#!/usr/bin/env bash
# Repo-local pre-push gate. A pre-push hook of your own can start it.
set -euo pipefail
cd "$(dirname "$0")/.."
# git exports GIT_DIR and friends to a hook. Left set, every `git` the tests
# start acts on THIS clone instead of the throwaway repository it means.
# shellcheck disable=SC2046
unset $(git rev-parse --local-env-vars)
if [[ ! -x .venv-test/bin/python ]]; then
  echo "prepush_verify: .venv-test missing — run: make install-dev" >&2
  exit 1
fi
make prepush
