#!/usr/bin/env bash
# sync-to-docs.sh — copy the deterministic docs screenshots (Task 8 pipeline
# output in out/) into the sanctum-docs Parents' Guide images tree.
#
# Usage:
#   ./sync-to-docs.sh                 # sync out/*.png -> sanctum-docs shots/
#   SANCTUM_DOCS_SHOTS_DIR=... ./sync-to-docs.sh   # override destination
#
# The destination is committed in sanctum-docs alongside the pages that embed
# the shots — this script only lands the files in the working tree and prints
# a manifest so the docs task can verify what it is about to commit.
#
# macOS /bin/bash is 3.2 — keep this POSIX-ish, no bash-4 features.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/out"
DEST_DIR="${SANCTUM_DOCS_SHOTS_DIR:-$SCRIPT_DIR/../../../sanctum-docs/src/content/docs/parents-guide/images/shots}"

if [ ! -d "$SRC_DIR" ]; then
  echo "ERROR: source dir not found: $SRC_DIR" >&2
  echo "Run the screenshot pipeline first: npm run docs:shots" >&2
  exit 1
fi

png_count=$(find "$SRC_DIR" -maxdepth 1 -name '*.png' | wc -l | tr -d ' ')
if [ "$png_count" -eq 0 ]; then
  echo "ERROR: no PNGs in $SRC_DIR — run: npm run docs:shots" >&2
  exit 1
fi

mkdir -p "$DEST_DIR"

rsync -a --include='*.png' --exclude='*' "$SRC_DIR/" "$DEST_DIR/"

echo "== sync-to-docs manifest =="
echo "source:      $SRC_DIR ($png_count png)"
echo "destination: $DEST_DIR"
echo "---"
total_bytes=0
for f in "$DEST_DIR"/*.png; do
  size=$(stat -f '%z' "$f")
  total_bytes=$((total_bytes + size))
  printf '%10d  %s\n' "$size" "$(basename "$f")"
done
dest_count=$(find "$DEST_DIR" -maxdepth 1 -name '*.png' | wc -l | tr -d ' ')
echo "---"
echo "synced: $dest_count png, $total_bytes bytes total"

if [ "$dest_count" -ne "$png_count" ]; then
  echo "ERROR: destination count ($dest_count) != source count ($png_count)" >&2
  exit 1
fi
