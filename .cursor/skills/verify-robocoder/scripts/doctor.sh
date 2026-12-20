#!/usr/bin/env bash
# Read-only health check. Exit 0 = all good. Viewer check is skipped (WARN) if not started.
. "$(dirname "$0")/env.sh"
fail=0; ok(){ echo "OK   $*"; }; bad(){ echo "FAIL $*"; fail=1; }
"$VENV/bin/python" -c "import mujoco;print(mujoco.__version__)" >/tmp/.vr_mj 2>&1 && ok "mujoco $(cat /tmp/.vr_mj)" || bad "venv cannot import mujoco (run scripts/setup.sh)"
n=$("$VENV/bin/robocoder" list 2>/dev/null | wc -l); [ "$n" = 11 ] && ok "robocoder list shows 11 tasks" || bad "robocoder list shows $n tasks (want 11)"
"$VENV/bin/python" - <<'PY' && ok "EGL render works" || bad "EGL render failed (MUJOCO_GL=$MUJOCO_GL)"
import mujoco, numpy as np
m = mujoco.MjModel.from_xml_string("<mujoco><worldbody><geom size='1'/></worldbody></mujoco>")
d = mujoco.MjData(m); mujoco.mj_forward(m, d)
r = mujoco.Renderer(m, 64, 64); r.update_scene(d); img = r.render(); r.close()
assert img.shape == (64, 64, 3)
PY
[ -d "$PWDIR/node_modules/playwright-core" ] && ok "playwright-core present" || bad "playwright-core missing (scripts/setup.sh)"
[ -x /usr/bin/google-chrome ] && ok "google-chrome present" || bad "no /usr/bin/google-chrome"
pidf="$EVID_ROOT/viewer.pid"
if [ -f "$pidf" ] && ps -p "$(cat $pidf)" -o args= | grep -q web/server.mjs; then
  owner=$(ss -ltnp 2>/dev/null | grep ":$PORT " | grep -o "pid=$(cat $pidf)")
  [ -n "$owner" ] && ok "port $PORT owned by our pid $(cat $pidf)" || bad "port $PORT not owned by our pid"
  curl -fs -o /dev/null "http://localhost:$PORT/web/index.html" && ok "viewer serves index.html" || bad "viewer not answering"
else
  echo "WARN viewer not started by us (scripts/start_viewer.sh)"
  curl -fs -o /dev/null "http://localhost:$PORT/web/index.html" && bad "port $PORT is served by something that is NOT ours"
fi
exit $fail
