#!/usr/bin/env bash
# Kills only the PID we recorded; never touches evidence.
. "$(dirname "$0")/env.sh"
f="$EVID_ROOT/viewer.pid"
[ -f "$f" ] || { echo "no pidfile; nothing to stop"; exit 0; }
pid=$(cat "$f")
if ps -p "$pid" -o args= | grep -q "web/server.mjs"; then kill "$pid" && echo "stopped $pid"; else echo "pid $pid is not our server; left alone"; fi
rm -f "$f"
