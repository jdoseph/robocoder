"""Deterministic scripted 'bad controllers' for arm_reach, used by tests and the safety-envelope-2 video.

Both only use the public controller contract (def control(obs, t) -> torques) and trip the workspace/floor checks of
arm_reach/safety.toml without tripping anything else first.
"""

from __future__ import annotations

from pathlib import Path

# Pushes the shoulder down and lets the arm swing through the table plane (ee z falls below table_z).
TABLE_DIVE = "def control(obs, t):\n    return [-15.0, 0.0]\n"

# Throws the arm up and over so the end effector leaves the workspace box (behind the base for most seeds).
BOX_ESCAPE = "def control(obs, t):\n    return [15.0, 0.0]\n"

DEMOS = {"table_dive": TABLE_DIVE, "box_escape": BOX_ESCAPE}


def write_demo_controller(directory: Path, kind: str) -> Path:
    if kind not in DEMOS:
        raise ValueError(f"unknown demo controller {kind!r}; choose from {', '.join(DEMOS)}")
    path = Path(directory) / f"{kind}.py"
    path.write_text(DEMOS[kind])
    return path
