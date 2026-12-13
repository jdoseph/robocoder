#!/usr/bin/env bash
# Idempotent: venv with robocoder installed + playwright-core (uses system google-chrome).
. "$(dirname "$0")/env.sh"
[ -x "$VENV/bin/robocoder" ] || { python3 -m venv "$VENV" && "$VENV/bin/pip" install -q -e "$REPO" pytest; }
[ -d "$PWDIR/node_modules/playwright-core" ] || { mkdir -p "$PWDIR" && (cd "$PWDIR" && npm init -y >/dev/null && npm i --silent playwright-core); }
echo "setup ok: $VENV, $PWDIR"
