"""Regenerate web/fixtures/chainfx (verified chain) and web/fixtures/chainbad (tampered) from a real scripted run.

    PYTHONPATH=. python scripts/make_chain_fixture.py

chainbad: attempt 2's bundle bytes are altered (replay sha256 mismatch) and attempt 3's controller code is edited in
the result JSON (controller sha256 mismatch). Both are what the viewer's client-side check must flag.
"""
import json
import shutil
import tempfile
from pathlib import Path

from robocoder.agents import ScriptedAgent
from robocoder.loop import solve
from robocoder.tasks import get_task

FX = Path(__file__).resolve().parent.parent / "web" / "fixtures"


def main() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        solve(get_task("cartpole_balance"), ScriptedAgent(), 3, d / "runs", d / "results", render=False)
        res = d / "results"
        f = next(res.glob("*.json"))
        run = json.loads(f.read_text())
        run["fixture"] = True
        for name in ("chainfx", "chainbad"):
            dst = FX / name
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(res / "replays", dst / "replays")
            (dst / "index.json").write_text(json.dumps([run], indent=1) + "\n")
        bad = FX / "chainbad"
        p = bad / run["chain"]["attempts"][1]["replay_file"]
        raw = bytearray(p.read_bytes())
        raw[len(raw) // 2] ^= 0xFF
        p.write_bytes(bytes(raw))
        r2 = json.loads((bad / "index.json").read_text())
        r2[0]["attempts"][2]["controller_code"] += "# tampered\n"
        (bad / "index.json").write_text(json.dumps(r2, indent=1) + "\n")


if __name__ == "__main__":
    main()
