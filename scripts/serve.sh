#!/bin/sh
# Sprite service entrypoint: serve the read-only Nice List dashboard on port 8080.
set -e
cd "$(dirname "$0")/.."
HOME="${HOME:-/home/sprite}"
STATE="${HOHOHOLD_STATE_DIR:-$HOME/.hohohold}"
exec python3 -m hohohold serve --host 0.0.0.0 --port "${PORT:-8080}" --state-dir "$STATE"
