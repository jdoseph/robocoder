#!/usr/bin/env bash
# Starts `node web/server.mjs` detached; writes pid to $EVID_ROOT/viewer.pid and waits until HTTP 200.
. "$(dirname "$0")/env.sh"
mkdir -p "$EVID_ROOT"
if curl -fs -o /dev/null "http://localhost:$PORT/web/index.html"; then
  echo "port $PORT already serving (not ours; set PORT=<other>)"; exit 2
fi
cd "$REPO"
PORT=$PORT nohup node web/server.mjs >"$EVID_ROOT/viewer.log" 2>&1 &
echo $! >"$EVID_ROOT/viewer.pid"
for _ in $(seq 40); do
  curl -fs -o /dev/null "http://localhost:$PORT/web/index.html" && { echo "viewer ready pid=$(cat $EVID_ROOT/viewer.pid) http://localhost:$PORT/web/index.html"; exit 0; }
  sleep 0.25
done
echo "viewer did not come up; see $EVID_ROOT/viewer.log"; exit 1
