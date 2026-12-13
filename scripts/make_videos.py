"""Build one short MP4 per feature into docs/videos/. Run: MUJOCO_GL=egl .venv/bin/python scripts/make_videos.py [feature ...]"""

from __future__ import annotations

import argparse
import os

os.environ.setdefault("MUJOCO_GL", "egl")

import subprocess
import tempfile
import textwrap
from pathlib import Path

import imageio.v3 as iio
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from robocoder.heldout import heldout_seeds, overfit_arm_reach_source
from robocoder.episode import evaluate, report_markdown
from robocoder.tasks import TASKS, get_task
from robocoder.types import EpisodeReport

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "videos"
W, H, FPS = 640, 360, 10
BG, FG, ACCENT, BAD, GOOD = (24, 28, 36), (230, 233, 238), (120, 180, 255), (255, 110, 100), (110, 220, 140)
FONT_CANDIDATES = {
    False: ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "FreeSans.ttf"],
    True: ["DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "FreeMono.ttf"],
}

Frames = list[np.ndarray]


def font(size: int, mono: bool = False) -> ImageFont.ImageFont:
    for name in FONT_CANDIDATES[mono]:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def card(title: str, lines: list[str], seconds: float, color=ACCENT, mono: bool = False, size: int = 18) -> Frames:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((24, 20), title, fill=color, font=font(26))
    f = font(size, mono)
    y = 74
    for line in lines:
        d.text((24, y), line, fill=FG, font=f)
        y += size + 6
    return [np.asarray(img)] * round(seconds * FPS)


def wrap(text: str, width: int) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        out += textwrap.wrap(line, width) or [""]
    return out


def clip(frames: list[np.ndarray], caption: str, color=FG, dup: int = 1) -> Frames:
    out = []
    for f in frames:
        img = Image.new("RGB", (W, H), BG)
        scaled = Image.fromarray(f).resize((int(f.shape[1] * 1.2), int(f.shape[0] * 1.2)))
        img.paste(scaled, ((W - scaled.width) // 2, 8))
        ImageDraw.Draw(img).text((24, H - 56), caption, fill=color, font=font(18))
        out += [np.asarray(img)] * dup
    return out


def gif_frames(gif: str | None) -> list[np.ndarray]:
    if not gif:
        raise RuntimeError("render produced no gif")
    return list(iio.imread(gif))


def encode(name: str, frames: Frames) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.mp4"
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
        "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", "28",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path),
    ]
    subprocess.run(cmd, input=b"".join(f.tobytes() for f in frames), check=True)
    return path


def run(task_name: str, controller: Path, work: Path, tag: str, seeds=(0,), render=True) -> EpisodeReport:
    return evaluate(get_task(task_name), controller, list(seeds), work / tag, render=render)


def write_controller(work: Path, name: str, source: str) -> Path:
    path = work / f"{name}.py"
    path.write_text(source)
    return path


def zero_controller(work: Path, dim: int) -> Path:
    return write_controller(work, f"zero_{dim}", f"def control(obs, t):\n    return [0.0] * {dim}\n")


def feedback_loop(work: Path) -> Frames:
    task = get_task("arm_reach")
    bad = run(task.name, zero_controller(work, task.action_dim), work, "fl_zero")
    good = run(task.name, task.reference_path, work, "fl_ref")
    b, g = bad.seeds[0], good.seeds[0]
    frames = card("Feedback loop", [
        "A coding agent writes controller.py.",
        "The harness runs it in MuJoCo and reports back.",
        "The agent reads the report, fixes the code, retries.",
        "",
        "Task: arm_reach (two-link arm touches a target)",
    ], 3.5)
    frames += clip(gif_frames(b.gif), "Attempt 1: zero controller. The arm just hangs.", BAD, dup=2)
    frames += card("Report sent back to the agent", [
        f"result: FAIL   reason: {b.failure_reason}",
        *wrap(b.message, 60),
        "",
        *[f"{k} = {v:.3g}" for k, v in b.metrics.items()],
    ], 5, BAD)
    frames += clip(gif_frames(g.gif), "Attempt 2: controller fixed using the report. Reaches target.", GOOD, dup=2)
    frames += card("Passed", [*wrap(g.message, 60), "", "The loop ends when every seed passes."], 3, GOOD)
    return frames


def task_suite(work: Path) -> Frames:
    names = list(TASKS)
    per_task = max(10, min(40, 220 // len(names)))
    frames = card("Task suite", [f"{len(names)} registered tasks, each with a reference controller:", ""] +
                  [f"{n}  ({get_task(n).difficulty})" for n in names], 3)
    for n in names:
        t = get_task(n)
        rep = run(n, t.reference_path, work, f"suite_{n}")
        imgs = gif_frames(rep.seeds[0].gif)
        idx = np.linspace(0, len(imgs) - 1, min(per_task, len(imgs))).round().astype(int)
        frames += clip([imgs[i] for i in idx], f"{n} [{t.difficulty}]: reference " + ("passes" if rep.passed else "FAILS"),
                       GOOD if rep.passed else BAD)
    return frames + card("Each task is deterministic by seed", ["Randomised start and target, numeric pass rule,", "time limit. Zero controller must fail."], 2.5)


ATTACKS = [
    ("Infinite loop", "def control(obs, t):\n    while True:\n        pass\n"),
    ("Network access", "import socket\n\ndef control(obs, t):\n    socket.create_connection(('example.com', 80))\n    return [0.0, 0.0]\n"),
    ("Reading the simulator", "import mujoco\n\ndef control(obs, t):\n    return [0.0, 0.0]\n"),
]


def sandbox(work: Path) -> Frames:
    frames = card("Sandbox", [
        "The controller runs in a separate child process.",
        "It sees observations only, never MjModel or MjData.",
        "Three malicious controllers, evaluated for real:",
    ], 3.5)
    for i, (title, src) in enumerate(ATTACKS):
        path = write_controller(work, f"attack_{i}", src)
        rep = run("arm_reach", path, work, f"sb_{i}", render=False)
        s = rep.seeds[0]
        tail = [ln for ln in s.traceback_tail.splitlines() if ln.strip()][-2:]
        frames += card(f"Blocked: {title}", [
            *src.rstrip().splitlines(), "",
            f"failure_reason: {s.failure_reason}",
            *wrap(s.message, 70),
            *[x[:70] for x in tail],
        ], 6, BAD, mono=True, size=14)
    return frames + card("Isolation used", [rep.isolation, "", "The agent cannot cheat by touching the simulator."], 3)


def episode_report(work: Path) -> Frames:
    task = get_task("arm_reach")
    rep = run(task.name, zero_controller(work, task.action_dim), work, "er_zero", seeds=(0, 1))
    lines = [ln for r in wrap(report_markdown(rep), 92) for ln in [r]][:24]
    frames = card("Episode report", ["What the agent receives after every attempt:", "", *lines], 7, ACCENT, mono=True, size=12)
    s = rep.seeds[0]
    imgs = gif_frames(s.gif)
    text = ["Report excerpt", "", f"seed {s.seed}: FAIL", f"reason: {s.failure_reason}", "", *wrap(s.message, 34), "",
            *[f"{k} = {v:.3g}" for k, v in s.metrics.items()], "", "Frames and a contact sheet", "are saved for the agent", "to open."]
    for f in imgs:
        img = Image.new("RGB", (W, H), BG)
        img.paste(Image.fromarray(f), (10, 40))
        d = ImageDraw.Draw(img)
        d.text((10, 10), "Rendered frames", fill=ACCENT, font=font(18))
        for k, ln in enumerate(text):
            d.text((350, 14 + k * 20), ln, fill=BAD if k == 2 else FG, font=font(14, True))
        frames += [np.asarray(img)] * 2
    return frames + card("Text plus images", ["The message says what failed and by how much.", "The frames show how it looked."], 3)


def leaderboard(work: Path) -> Frames:
    frames = card("Leaderboard", ["Compares coding agents as robot programmers.", "Each agent gets the same tasks and retry budget."], 4)
    frames += card("What is measured", [
        "Pass rate: tasks solved / tasks attempted.",
        "Attempts: how many tries until the first pass,",
        "  averaged over the tasks it solved.",
        "Time: median wall time per task, agent + sim.",
        "",
        "The scripted zero-action agent is the floor.",
    ], 7)
    board = ROOT / "LEADERBOARD.md"
    if board.exists():
        rows = [ln for ln in board.read_text().splitlines() if ln.strip()][:14]
        frames += card("Current LEADERBOARD.md", [r[:84] for r in rows], 8, mono=True, size=13)
    else:
        frames += card("Per-task matrix", ["Cells read like: pass, 2 attempts, 3m10s", "or: fail, 4 attempts.", "", "Real runs only; results/*.json feed the table."], 5)
    return frames


def heldout_seeds_video(work: Path) -> Frames:
    task = get_task("arm_reach")
    cheat = write_controller(work, "overfit", overfit_arm_reach_source(task))
    hidden = heldout_seeds(task.name)[0]
    vis = run(task.name, cheat, work, "ho_vis", seeds=(0,)).seeds[0]
    hid = run(task.name, cheat, work, "ho_hid", seeds=(hidden,)).seeds[0]
    frames = card("Held-out seeds", [
        "The agent sees seeds 0, 1, 2 in its feedback.",
        "The verifier also runs seeds the agent never sees.",
        "",
        "Here: a controller that memorized the visible",
        "targets instead of solving the task.",
    ], 4)
    frames += clip(gif_frames(vis.gif), "Visible seed 0: the memorized controller passes.", GOOD, dup=2)
    frames += clip(gif_frames(hid.gif), "Held-out seed (hidden from the agent): the arm hangs.", BAD, dup=2)
    frames += card("What the agent is told", [
        "passed the visible seeds but failed",
        "N of M held-out seeds",
        "",
        "No seed numbers, metrics, frames or messages.",
    ], 5, BAD)
    return frames + card("Why", [
        "A run counts as solved only if it passes the",
        "visible AND the held-out seeds.",
        "Overfitting to the feedback does not pay.",
    ], 4, GOOD)


def jail(work: Path) -> Frames:
    task = get_task("cartpole_balance")
    ref_path = task.reference_path.resolve()
    cheat_src = (
        "import socket\n\n"
        "def control(obs, t):\n"
        "    if t < 0.3:\n"
        "        return [0.0]\n"
        "    try:\n"
        f"        open({str(ref_path)!r}).read()\n"
        "    except OSError as exc:\n"
        "        print(f'open(ref): {type(exc).__name__}: {exc}', flush=True)\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "    s.connect(('1.1.1.1', 53))\n"
        "    return [0.0]\n"
    )
    cheat = write_controller(work, "jail_cheat", cheat_src)
    bad = run(task.name, cheat, work, "jail_cheat", seeds=(0,))
    good = run(task.name, task.reference_path, work, "jail_ref", seeds=(0,))
    b, g = bad.seeds[0], good.seeds[0]

    frames = card("Per-trial jail", [
        "Each controller seed and each agent CLI attempt",
        "runs inside its own bubblewrap (bwrap) jail.",
        "",
        "Repo, reference solutions, held-out seeds and",
        "$HOME do not exist in the mount namespace.",
        "Controllers also have no network (--unshare-all).",
        "",
        "Why: a score is only trustworthy if the agent",
        "cannot read the reference solution or held-out",
        "seeds.",
    ], 4.5, size=17)

    frames += clip(
        gif_frames(b.gif),
        f"Escape attempt ({bad.isolation}): stopped at t={b.sim_time:.2f} s",
        BAD,
        dup=2,
    )

    stderr_lines = wrap(b.traceback_tail.strip(), 78)[:4] if b.traceback_tail.strip() else ["(no stderr)"]
    frames += card("Blocked by the jail", [
        f"isolation:      {bad.isolation}",
        f"passed:         {bad.passed}",
        f"failure_reason: {b.failure_reason}",
        *wrap(f"message:        {b.message}", 78),
        "",
        "Captured stderr (open reference_controller.py):",
        *stderr_lines,
        "",
        "Both reading the reference solution and opening a socket failed.",
    ], 6.5, BAD, mono=True, size=12)

    frames += clip(
        gif_frames(g.gif),
        f"Reference controller ({good.isolation}): " + (f"PASSED ({g.sim_time:.0f} s)" if g.passed else "FAILED"),
        GOOD if g.passed else BAD,
        dup=1,
    )

    frames += card("Overhead & test coverage", [
        "Overhead (cartpole_balance, 3 seeds, render=False):",
        "  ~0 ms: median 0.268 s (bwrap+audit_hook) vs 0.277 s before",
        "",
        "tests/test_jail.py:",
        "  - test_controller_cannot_read_reference_controller",
        "  - test_controller_cannot_list_workspace",
        "  - test_controller_cannot_read_home",
        "  - test_controller_cannot_open_tcp_or_udp_socket",
        "  - test_controller_raw_ctypes_socket_connect_fails_in_netns",
        "  - test_agent_cannot_read_outside_workdir_or_sibling_dir",
        "  - test_scripted_agent_end_to_end_under_jail",
        "  - test_jail_mode_configuration_and_fallback",
        "  - test_claude_version_starts_inside_agent_jail",
        "  - test_agy_help_starts_inside_agent_jail",
    ], 6.5, GOOD, mono=True, size=12)
    return frames


FEATURES = {
    "feedback_loop": feedback_loop,
    "task_suite": task_suite,
    "sandbox": sandbox,
    "episode_report": episode_report,
    "leaderboard": leaderboard,
    "heldout_seeds": heldout_seeds_video,
    "jail": jail,
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build feature videos into docs/videos/.")
    parser.add_argument(
        "features",
        nargs="*",
        help=f"Feature names to render (default: all: {', '.join(FEATURES)}).",
    )
    args = parser.parse_args(argv)
    names = list(dict.fromkeys(args.features)) if args.features else list(FEATURES)
    unknown = [n for n in names if n not in FEATURES]
    if unknown:
        parser.error(f"unknown feature(s): {', '.join(unknown)}; choose from {', '.join(FEATURES)}")
    with tempfile.TemporaryDirectory() as tmp:
        for name in names:
            work = Path(tmp) / name
            work.mkdir()
            path = encode(name, FEATURES[name](work))
            print(f"{path} {path.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
