#!/bin/sh
# Sprite automation entrypoint: one guarded Morning Delivery pass.
set -e
cd "$(dirname "$0")/.."
HOME="${HOME:-/home/sprite}"
STATE="${HOHOHOLD_STATE_DIR:-$HOME/.hohohold}"
exec python3 -m hohohold run --clause clause.json --state-dir "$STATE"
