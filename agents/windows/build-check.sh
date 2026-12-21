#!/usr/bin/env bash
# build-check.sh — full local CI gate for the Windows agent crate.
# fmt + clippy(-D warnings) + tests + cross-build to x86_64-pc-windows-gnu.
set -euo pipefail
cd "$(dirname "$0")"

echo "== cargo fmt --check =="
cargo fmt --check

echo "== cargo clippy --all-targets -- -D warnings =="
cargo clippy --all-targets -- -D warnings

echo "== cargo test =="
cargo test

echo "== cargo build --target x86_64-pc-windows-gnu =="
cargo build --target x86_64-pc-windows-gnu

echo "== build-check: ALL GREEN =="
