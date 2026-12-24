"""Test-only: `robocoder serve` on a temp root whose results/ holds one so101_reach run (the reference controller).

web/ is a symlink to the repo's, so the real page runs. Prints the served URL on one line.
"""
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from robocoder.serve import make_server  # noqa: E402
from robocoder.tasks import get_task  # noqa: E402

attempt = {"passed": True, "failure_reasons": [], "agent_seconds": 1.0, "eval_seconds": 1.0, "message": "", "diff_from_previous": "",
           "controller_code": get_task("so101_reach").reference_path.read_text(encoding="utf-8"), "attempt": 1}
run = {"agent": "fake", "model": "m", "solved": True, "attempts_used": 1, "attempts": [attempt], "total_wall_seconds": 2.0,
       "started_at": "2026-12-24T00:00:00+00:00", "harness_version": "0.1.0", "git_commit": None}
RUNS = [{**run, "task": "so101_reach", "run_id": "reach001"}, {**run, "task": "arm_reach", "run_id": "arm00001"}]

with tempfile.TemporaryDirectory(prefix="robocoder_export_serve_") as tmp:
    root = Path(tmp)
    (root / "web").symlink_to(REPO / "web")
    (root / "results").mkdir()
    for r in RUNS:
        (root / "results" / f"{r['run_id']}.json").write_text(json.dumps(r))
    (root / "results" / "index.json").write_text(json.dumps(RUNS))
    (root / "results" / "gate.json").write_text("{}")
    server = make_server(root=root, port=0)
    print(f"http://127.0.0.1:{server.server_address[1]}", flush=True)
    server.serve_forever(poll_interval=0.05)
