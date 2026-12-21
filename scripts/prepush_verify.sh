#!/usr/bin/env bash
# Repo-local pre-push gate. Invoked by ~/.sanctum/git-hooks/pre-push when
# this file is executable at the repo root's scripts/prepush_verify.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
# git exports GIT_DIR and friends to a hook. Left set, every `git` the tests
# start acts on THIS clone instead of the throwaway repository it means
# (2026-12-11: core.bare flipped to true, a stray commit on the pushed branch).
# shellcheck disable=SC2046
unset $(git rev-parse --local-env-vars)
if [[ ! -x .venv-test/bin/python ]]; then
  echo "prepush_verify: .venv-test missing — run: make install-dev" >&2
  exit 1
fi
make prepush
